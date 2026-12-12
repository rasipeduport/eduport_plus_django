"""Student finance: every purchase on an enrolled student's account, for their mentor or an administrator.

After enrollment the student's purchases -- the initial sale and each additional
purchase -- are collected here, never from the enquiry (payments.enrolled_refusal).
Nothing here computes money of its own: amounts come from payments.allocation
(or, for Add Payment on an AutoPay converted to ordinary payment, from the EMI's
frozen amount and classes), direct receipts pass payments.check_receipt and
store_proof as the BDE's do, and payments.succeed settles them. Every verified payment adds its own classes to the
student's quota, once (sales.class_credits). A prefilled student's opening hours
(students.StudentOpeningBalance) count as purchased and paid classes; they have
no purchase or payment of their own.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import autopay, payments, quotes, review
from .additional_purchases import blockers, sale_summary, student_and_account
from .autopay_models import AutopayAgreement, AutopayAttempt, AutopayInstallment
from .ledger_models import Refund
from .payment_models import Payment, PaymentMethod, PaymentStatus, Purchase, Sale, SaleKind
from .pricing import plain
from .student_accounts import account_data, is_admin, lock_identity, refusal

ZERO = Decimal('0')
# Refunds still open or settled; until a refund policy is approved they change neither balances nor classes.
COUNTED_REFUNDS = ['succeeded', 'pending', 'requires_action']


def enrolled_sale(actor, sale_id, request=None, lock=False):
    """A sale of one of ``actor``'s enrolled students (any student's, for an administrator)."""
    sale = Sale.objects.select_related('student', 'account', 'created_by').filter(pk=sale_id, student__isnull=False).first()
    if sale is None:
        raise refusal('NOT_FOUND', 'No such purchase.', 404)
    student_and_account(actor, sale.student_id, request)
    if lock:
        from .stripe_gateway import lock_sale
        sale = lock_sale(sale)
    return sale


def _purchase(sale):
    purchase = Purchase.objects.select_related('quote').filter(sale=sale, is_initial=True).first()
    if purchase is None:
        raise refusal('NOT_FOUND', 'This sale has no purchase to collect.', 404)
    return purchase


def _installments(rows):
    return {row.payment_id: row for row in AutopayInstallment.objects.filter(payment__in=rows)}


def not_credited(rows):
    """Received tuition never added to the student's quota: payments recorded money only before every payment credited."""
    return sum((row.classes for row in rows if row.purpose == 'TUITION' and row.status == PaymentStatus.SUCCEEDED
                and not payments.classes_credited(row)), ZERO)


def payment_type(payment, installment):
    if payment.purpose == 'TOKEN':
        return 'TOKEN'
    if payment.method == PaymentMethod.IMPORTED:
        # The role the import gave it in the student's history: their first tuition, or a later one.
        record = getattr(payment, 'imported_record', None)
        return record.payment_role if record is not None else 'BALANCE'
    if installment is not None:
        return 'AUTOPAY_INSTALLMENT' if installment.position > 0 else 'AUTOPAY_INITIAL'
    if payment.sale.kind == SaleKind.ADDITIONAL:
        return 'ADDITIONAL'
    enrolled_at = payment.sale.enrolled_at
    return 'BALANCE' if enrolled_at and payment.created_at > enrolled_at else 'INITIAL'


def _imported_reference(payment):
    """An imported payment's place in the student's history, with the sheet's own sales type (EMI Payment, Renewal...)."""
    record = getattr(payment, 'imported_record', None)
    sales_type = record.cells.get('Sales Type', '').strip() if record is not None else ''
    return f'Imported history · {sales_type}' if sales_type else 'Imported history'


def history_rows(rows):
    """Payments as the Finance tab lists them: the payment itself, which purchase it paid, and its receipt."""
    installments = _installments(rows)
    references = {purchase.sale_id: purchase.quote.reference for purchase in Purchase.objects.select_related('quote')
                  .filter(sale__in={row.sale_id for row in rows}, is_initial=True)}
    data = []
    for row in rows:
        data.append({
            **payments.payment_data(row),
            'sale_id': str(row.sale_id), 'purchase_kind': row.sale.kind,
            'purchase_reference': (references.get(row.sale_id) or row.sale.reservation_reference
                                   or (_imported_reference(row) if row.sale.kind == SaleKind.HISTORICAL else None)),
            'payment_type': payment_type(row, installments.get(row.pk)),
            'created_at': row.created_at.isoformat(),
            # The student's mentor reads receipts here; the enquiry's route stays the BDE's.
            'proof_url': f'/api/sales/purchases/{row.sale_id}/payments/{row.pk}/proof/' if row.proof else None,
        })
    return data


def schedule_row(row, installment, ordinary=None, collectible=False):
    """One payment of an agreement's frozen schedule (autopay.agreement_data): the first payment, then each EMI.

    ``ordinary`` is the payment Add Payment recorded for this EMI after conversion (open or received), and
    ``collectible`` whether Add Payment may collect this EMI now (emi_refusal).
    """
    paid_ordinarily = ordinary is not None and ordinary.status == PaymentStatus.SUCCEEDED
    payment = ordinary if paid_ordinarily else installment.payment
    failed = [attempt for attempt in row['attempts'] if attempt['error_code']]
    if paid_ordinarily:
        method_label = payment.get_method_display()
        reference = payment.transaction_reference or payment.stripe_payment_intent or None
    else:
        method_label = ('Stripe · Autopay' if row['position'] else payment.get_method_display()) if payment else None
        reference = row['stripe_invoice_number'] or (payment.stripe_payment_intent if payment else None) or None
    return {
        'id': row['id'], 'position': row['position'], 'classes': row['classes'], 'amount': row['amount'],
        'due_at': row['due_at'], 'paid_at': row['paid_at'], 'status': row['status'],
        'method_label': method_label, 'reference': reference,
        'failure_code': failed[-1]['error_code'] if failed else None,
        'failure_message': (installment.payment.failure_message or None) if installment.payment else None,
        # A paid invoice is the instalment's receipt. An unpaid one is the parent's
        # payment page, which stays with administrators on the enquiry (payments.sale_data).
        # An EMI paid with Add Payment has its payment as the receipt: its voided invoice never is.
        'invoice_url': (installment.stripe_invoice_url or None) if row['status'] == 'PAID' and not paid_ordinarily else None,
        'stripe_invoice_status': row['stripe_invoice_status'] or None,
        'awaiting_manual_payment': row['awaiting_manual_payment'],
        'paid_at_stripe': row['paid_at_stripe'],
        # Add Payment (a converted AutoPay): the payment for this EMI, and whether it may be collected now.
        'ordinary_payment': {'id': str(ordinary.pk), 'status': ordinary.status, 'method': ordinary.method} if ordinary else None,
        'link_pending': ordinary is not None and ordinary.status == PaymentStatus.PENDING,
        'can_add_payment': collectible,
    }


def emi_refusal(sale, agreement, installment):
    """Why Add Payment cannot collect this EMI now (a SalesError), or None.

    Only a converted AutoPay is collected this way: EMIs in order, one at a time, each for exactly its own amount and
    classes. Never one Stripe reported paid on its invoice, one whose invoice a parent can still pay, or one whose
    automatic card charge (older agreements) has no final result yet. The caller holds the sale lock to act on it.
    """
    from .billing import LIVE_ATTEMPTS
    if agreement.status != 'CONVERTED':
        return refusal('NOT_CONVERTED', 'Add Payment collects the EMIs of an AutoPay converted to ordinary payment. '
                       'Convert this AutoPay first.', 409)
    if installment.status == 'PAID':
        return refusal('EMI_PAID', 'This EMI is already paid.', 409)
    earliest = agreement.installments.filter(position__gt=0).exclude(status='PAID').order_by('position').first()
    if earliest.pk != installment.pk:
        return refusal('EARLIER_EMI_UNPAID', f'Collect EMI {earliest.position} first: EMIs are collected in order, one at a time.', 409)
    if installment.position in autopay.paid_at_stripe(agreement):
        return refusal('PAID_AT_STRIPE', 'Stripe reported this EMI paid on its invoice. It is credited once Stripe confirms the '
                       'payment; no other payment is needed.', 409)
    if installment.stripe_invoice_status in autopay.PAYABLE_INVOICES:
        return refusal('INVOICE_PAYABLE', 'This EMI’s Stripe invoice can still be paid by the parent. It must be voided before '
                       'another payment is taken.', 409)
    if agreement.collection_engine == 'LEGACY_PI' and AutopayAttempt.objects.filter(
            installment=installment, status__in=[*LIVE_ATTEMPTS, 'REQUIRES_RECONCILIATION']).exists():
        return refusal('PAYMENT_IN_PROGRESS', 'An automatic card charge for this EMI has no final result yet. Wait until it is '
                       'resolved, then add the payment.', 409)
    if sale.payments.filter(status=PaymentStatus.PENDING).exists():
        return refusal('PAYMENT_PENDING', 'A payment link is still pending. Let it complete or expire it first.', 409)
    return None


def autopay_brief(agreement):
    """An Autopay agreement and its schedule, the same for the student's mentor and an administrator.

    Whether Cancel AutoPay and Convert to Ordinary Payment suit its state now is here; who may use them is
    finance()'s can_manage_autopay. After conversion, each unpaid EMI shows whether Add Payment may collect it.
    Its issues (sales.review) sit beside its status, never in its place: open until an administrator resolves
    them, then kept with who resolved them, when and why.
    """
    from .billing import stop_allowed
    data = autopay.agreement_data(agreement)
    rows = data['installments']
    installments = {str(row.pk): row for row in agreement.installments.select_related('payment')}
    ordinary = {str(row.emi_id): row for row in Payment.objects.filter(
        emi__agreement=agreement, status__in=[PaymentStatus.PENDING, PaymentStatus.SUCCEEDED])}
    earliest = next((row for row in rows if row['position'] > 0 and row['status'] != 'PAID'), None)
    collectible = earliest is not None and emi_refusal(agreement.purchase.sale, agreement, installments[earliest['id']]) is None
    # Flagged for review in Stripe Billing (autopay.attention_status is then the flag itself): its message says why.
    flagged = data['collection_engine'] == 'STRIPE_BILLING' and data['attention_status'] == data['billing_status']
    return {'id': data['id'], 'sale_id': str(agreement.purchase.sale_id), 'purchase_kind': agreement.purchase.sale.kind,
            'reference': agreement.purchase.quote.reference,
            'status': data['status'], 'attention_status': data['attention_status'], 'billing_timezone': data['billing_timezone'],
            'review_reason': (data['billing_message'] or None) if flagged else None,
            'issues': review.agreement_issues(agreement),
            'next_collection_at': data['next_collection_at'],
            # Stripe's next recovery attempt of a failed EMI; none once collection has stopped (cancelled or converted).
            'next_retry_at': None if data['cancelled_at'] else data['next_retry_at'],
            'package_amount': data['package_amount'],
            'paid_amount': plain(Decimal(data['package_amount']) - Decimal(data['remaining_amount'])),
            'remaining_amount': data['remaining_amount'], 'installments_total': len(rows),
            'installments_paid': sum(1 for row in rows if row['status'] == 'PAID'),
            'card_brand': data['card_brand'], 'card_last4': data['card_last4'], 'cancelled_at': data['cancelled_at'],
            'cancelled_by': data['cancelled_by'], 'cancellation_source': data['cancellation_source'],
            'cancellation_reason': data['cancellation_reason'], 'cancellation': data['cancellation'],
            'conversion': data['conversion'],
            'cancel_allowed': stop_allowed(agreement, 'CANCEL'), 'convert_allowed': stop_allowed(agreement, 'CONVERT'),
            'manual_payment': data['manual_payment'], 'unpaid_installments': data['unpaid_installments'],
            'unpaid_amount': data['unpaid_amount'],
            'schedule': [schedule_row(row, installments[row['id']], ordinary.get(row['id']),
                                      collectible and row is earliest) for row in rows]}


def _imported_summary(sale, payments_received, classes, amount):
    """The imported history as the Finance tab lists it beside the purchases: what was paid, when, and from where."""
    dates = sorted(row.payment_date for row in payments_received)
    return {
        'sale_id': str(sale.pk), 'payments': len(payments_received),
        'tuition_payments': sum(1 for row in payments_received if row.purpose == 'TUITION'),
        'classes': plain(classes), 'amount': plain(amount),
        'token_amount': plain(sum((row.amount for row in payments_received if row.purpose == 'TOKEN'), ZERO)),
        'first_payment_date': dates[0].isoformat() if dates else None,
        'last_payment_date': dates[-1].isoformat() if dates else None,
    }


def finance(actor, student_id, request=None):
    """The student's purchases, balances and Autopay, all from the purchase and payment records."""
    student, account = student_and_account(actor, student_id, request)
    sales = list(account.sales.order_by('created_at'))
    # A prefilled student's imported history is payments only: no purchase to list or collect.
    history = [sale for sale in sales if sale.kind == SaleKind.HISTORICAL]
    rows = [sale_summary(sale) for sale in sales if sale.kind != SaleKind.HISTORICAL]
    bought = [row for row in rows if row['package_amount'] is not None]

    def total(key):
        return sum((Decimal(row[key]) for row in bought), ZERO)

    received = list(Payment.objects.filter(sale__account=account, status=PaymentStatus.SUCCEEDED).select_related('sale'))
    refunded = Refund.objects.filter(payment__sale__account=account, status__in=COUNTED_REFUNDS).aggregate(n=Sum('amount'))['n'] or ZERO
    agreements = AutopayAgreement.objects.filter(purchase__sale__account=account).select_related(
        'purchase__quote', 'purchase__sale', 'created_by').order_by('created_at')
    found = blockers(account)
    from students.models import StudentOpeningBalance
    opening = StudentOpeningBalance.objects.filter(student=student).first()
    # Paid hours from before Eduport Plus: the opening balance's (those no payment record stands behind)
    # and each imported payment's own classes, which it credited once at import.
    imported = [row for row in received if row.sale.kind == SaleKind.HISTORICAL]
    imported_classes = sum((row.classes for row in imported if row.purpose == 'TUITION'), ZERO)
    imported_amount = sum((row.amount for row in imported), ZERO)
    earlier_paid = (opening.paid_hours if opening else ZERO) + imported_classes
    return {
        'student': {'id': str(student.pk), 'student_code': student.student_code, 'full_name': student.full_name},
        'account': account_data(account, actor, request),
        # A prefilled student's history: paid hours (in the classes below) and hours already attended.
        **({'opening_balance': {'paid_hours': plain(opening.paid_hours), 'attended_hours': plain(opening.attended_hours)}}
           if opening else {}),
        # Read-only: the payments imported from the source sheets, on the student's one imported-history sale. Not a
        # purchase -- no quote or plan ever existed for them -- so it is never among `purchases` and is never collected.
        **({'imported_history': _imported_summary(history[0], imported, imported_classes, imported_amount)} if history else {}),
        'summary': {
            'purchased_classes': plain(total('classes') + earlier_paid), 'paid_classes': plain(total('paid_classes') + earlier_paid),
            'pending_classes': plain(total('outstanding_classes')), 'total_amount': plain(total('package_amount') + imported_amount),
            'paid_amount': plain(total('paid_amount') + imported_amount), 'pending_amount': plain(total('outstanding_amount')),
            # What may be collected now; the rest is on Autopay or awaiting an open link.
            'collectible_amount': plain(sum((Decimal(row['outstanding_amount']) for row in bought if row['can_collect']), ZERO)),
            'autopay_amount': plain(sum((Decimal(row['outstanding_amount']) for row in bought if row['payment_status'] == 'AUTOPAY'), ZERO)),
            'class_quota': plain(student.total_class_quota), 'classes_not_credited': plain(not_credited(received)),
            'refunded_amount': plain(refunded),
        },
        'purchases': rows,
        'autopay': [autopay_brief(agreement) for agreement in agreements],
        # Cancel AutoPay and Convert to Ordinary Payment are an administrator's; Add Payment is the mentor's too.
        'can_manage_autopay': is_admin(actor, request),
        'blockers': found, 'can_add': not found,
        'can_collect': any(row['can_collect'] for row in rows),
        'stripe_configured': payments.stripe_configured(),
    }


def payment_history(actor, student_id, request=None, sale_id=None, status=None, method=None):
    """Every payment on the student's account, newest first, optionally of one purchase, status or method."""
    _student, account = student_and_account(actor, student_id, request)
    rows = (Payment.objects.filter(sale__account=account).select_related('sale', 'recorded_by', 'imported_record', 'emi')
            .order_by('-created_at', '-pk'))
    if sale_id:
        rows = rows.filter(sale_id=sale_id)
    if status:
        rows = rows.filter(status=status)
    if method:
        rows = rows.filter(method=method)
    return rows


def state(actor, sale_id, request=None):
    """One purchase of the student's: its plan, totals, payments and whether it can be collected now."""
    sale = enrolled_sale(actor, sale_id, request)
    purchase = _purchase(sale)
    paid = payments.received(sale)
    summary = sale_summary(sale)
    rows = list(sale.payments.select_related('recorded_by', 'sale', 'emi').order_by('created_at', 'pk'))
    agreement = AutopayAgreement.objects.select_related('purchase__quote', 'purchase__sale', 'created_by').filter(purchase=purchase).first()
    return {
        'sale': {'id': str(sale.pk), 'kind': sale.kind, 'created_at': sale.created_at.isoformat(),
                 'enrolled_at': sale.enrolled_at.isoformat() if sale.enrolled_at else None,
                 'created_by': {'id': str(sale.created_by_id), 'name': sale.created_by.full_name or sale.created_by.username}},
        'student': {'id': str(sale.student_id), 'student_code': sale.student.student_code, 'full_name': sale.student.full_name},
        'account': account_data(sale.account, actor, request),
        'quote': quotes.quote_data(purchase.quote),
        'purchase': {'id': str(purchase.pk), 'collection_mode': purchase.collection_mode},
        'totals': {'purchased_classes': plain(purchase.classes), 'paid_classes': plain(paid['classes']),
                   'unpaid_classes': plain(purchase.classes - paid['classes']), 'package_amount': plain(purchase.amount),
                   'paid_amount': plain(paid['amount']), 'outstanding_amount': plain(purchase.amount - paid['amount']),
                   'fully_paid': paid['amount'] >= purchase.amount, 'classes_not_credited': plain(not_credited(rows))},
        'payments': history_rows(rows),
        'payment_status': summary['payment_status'],
        'autopay': autopay_brief(agreement) if agreement else None,
        'can_collect': summary['can_collect'],
        'stripe_configured': payments.stripe_configured(),
    }


def amount(actor, sale_id, data, request=None):
    sale = enrolled_sale(actor, sale_id, request)
    purchase = _purchase(sale)
    paid = payments.received(sale)
    due, classes = payments.allocation(purchase.amount, purchase.classes, paid, data['classes'], purchase.collection_mode)
    return {'amount': plain(due), 'classes': plain(classes), 'currency': 'AED', 'package_amount': plain(purchase.amount),
            'remaining_amount': plain(purchase.amount - paid['amount'] - due),
            'remaining_classes': plain(purchase.classes - paid['classes'] - classes)}


def collect(actor, sale_id, data, request=None):
    """A one-time Stripe link, or a direct receipt with its proof, for some or all of a purchase's unpaid classes --
    or, with ``installment_id`` (Add Payment on an AutoPay converted to ordinary payment), for that one EMI.

    The amount is always calculated here, from the purchase or the EMI; a receipt must state exactly that amount.
    """
    enrolled_sale(actor, sale_id, request)  # Refuse before opening the transaction; checked again under the lock.
    if data['method'] != PaymentMethod.STRIPE:
        return _record(actor, sale_id, data, request)
    # No provider call may run before its immutable local origin commits.
    with transaction.atomic(durable=True):
        payment = _record(actor, sale_id, data, request)
    from .stripe_gateway import create_checkout
    create_checkout(payment)
    payment.refresh_from_db()
    return payment


def _record(actor, sale_id, data, request=None):
    stored_proof = None
    direct = data['method'] != PaymentMethod.STRIPE
    try:
        with transaction.atomic():
            sale = enrolled_sale(actor, sale_id, request, lock=True)
            existing = Payment.objects.filter(request_id=data['request_id']).first()
            if existing is not None:
                if not payments.same_collection(existing, sale, actor, data):
                    raise refusal('IDEMPOTENCY_CONFLICT', 'That request ID was already used for a different collection.', 409)
                return existing
            purchase = _purchase(sale)
            agreement = AutopayAgreement.objects.filter(purchase=purchase).first()
            emi = None
            if data.get('installment_id'):
                # Add Payment: one EMI of a converted AutoPay, earliest first, for exactly its own amount and classes.
                found = agreement and agreement.installments.filter(pk=data['installment_id'], position__gt=0).first()
                if not found:
                    raise refusal('NOT_FOUND', 'No such EMI on this purchase.', 404)
                agreement, emi = autopay.lock_installment(found.pk)
                refused = emi_refusal(sale, agreement, emi)
                if refused:
                    raise refused
            elif agreement is not None:
                raise refusal('AUTOPAY_EXISTS', 'This purchase is collected by its Autopay agreement.', 409)
            if sale.payments.filter(status=PaymentStatus.PENDING).exists():
                raise refusal('PAYMENT_PENDING', 'A payment link is still pending. Let it complete or expire it first.', 409)
            if not direct and not payments.stripe_configured():
                raise refusal('STRIPE_NOT_CONFIGURED', 'Configure matching Stripe credentials before collecting through Stripe.', 503)
            if emi is not None:
                due, classes = emi.amount, emi.classes
            else:
                due, classes = payments.allocation(purchase.amount, purchase.classes, payments.received(sale), data['classes'],
                                                   purchase.collection_mode)
            if direct:
                payments.check_receipt(data, due)
            payment = Payment(id=data['request_id'], request_id=data['request_id'], sale=sale, purchase=purchase, purpose='TUITION',
                              method=data['method'], collection_mode=purchase.collection_mode, amount=due, classes=classes,
                              recorded_by=actor, payment_date=data.get('payment_date') or timezone.localdate(),
                              received_confirmed=data.get('received_confirmed', False) if direct else False,
                              transaction_reference=data.get('transaction_reference', '') if direct else '', emi=emi)
            if direct:
                stored_proof = payments.store_proof(payment, data['proof'])
            payment.save(force_insert=True)
            lock_identity(sale.account)
            if direct:
                # Received money is final at once, and its classes are credited with it.
                payments.succeed(payment, actor, request)
            else:
                from .checkout import prepare
                prepare(payment)
            payments.audit('payment.create', sale, actor, request, payment=str(payment.pk), amount=plain(due),
                           classes=plain(classes), method=payment.method,
                           **({'emi': str(emi.pk), 'emi_position': emi.position} if emi is not None else {}))
            return payment
    except Exception:
        if stored_proof:
            stored_proof.storage.delete(stored_proof.name)
        raise


def expire(actor, sale_id, payment_id, request=None):
    """Expire a purchase's unpaid link: its student's mentor or an administrator."""
    from .stripe_gateway import expire_locked
    with transaction.atomic():
        sale = enrolled_sale(actor, sale_id, request, lock=True)
        payment = Payment.objects.select_for_update().select_related('sale').filter(pk=payment_id, sale=sale).first()
        if payment is None:
            raise refusal('NOT_FOUND', 'No such payment.', 404)
        return expire_locked(actor, payment, request)


def proof(actor, sale_id, payment_id, request=None):
    """A payment's receipt, for the student's mentor or an administrator."""
    sale = enrolled_sale(actor, sale_id, request)
    payment = Payment.objects.filter(pk=payment_id, sale=sale).exclude(proof='').first()
    if payment is None:
        raise refusal('NOT_FOUND', 'No such receipt.', 404)
    return payment
