"""Stripe-owned recurring invoices. No local charge or business-retry scheduler.

Initial Checkout remains in autopay_stripe. This adapter provisions a finite
native schedule and reconciles its invoices into the existing payment ledger.
"""
import calendar
import logging
import uuid
from datetime import datetime, timedelta, timezone as utc_timezone
from decimal import Decimal

import stripe
from django.conf import settings
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from . import autopay, payments
from .autopay_models import AutopayAgreement, AutopayAttempt, AutopayChange, AutopayInstallment
from .payment_models import Payment, StripeCustomer
from .pricing import plain
from .services import SalesError

ENGINE = 'STRIPE_BILLING'
logger = logging.getLogger(__name__)
# Stripe statuses after which a schedule or subscription no longer collects. A released schedule hands its
# subscription over to run alone, so that subscription is checked separately.
STOPPED_SCHEDULES = ('canceled', 'completed', 'released', 'aborted')
STOPPED_SUBSCRIPTIONS = ('canceled', 'incomplete_expired')
STOPPED_IN_STRIPE = 'The Stripe schedule was stopped or released. Review outstanding installments; historical terms were preserved.'
SUBSCRIPTION_STOPPED = 'Stripe subscription collection is stopped. Review its status and recovery settings; outstanding installments were preserved.'
LATE_COLLECTION = ('Stripe is still collecting for an AutoPay an administrator cancelled. Cancel its schedule in Stripe; '
                   'no classes are credited for it automatically.')
# An EMI's invoice Stripe marked uncollectible once its payment kept failing (its retry settings). Cancel AutoPay and
# Convert to Ordinary Payment void that invoice and are the administrator's decision on it, so either clears this
# review once applied (_apply). Kept apart from the review a void made in Stripe raises, which they never clear.
INVOICE_UNCOLLECTIBLE = ('An installment invoice was marked uncollectible in Stripe. Its unpaid allocation remains visible '
                         'for Admin review.')
INVOICE_EVENTS = {'invoice.created', 'invoice.finalized', 'invoice.updated', 'invoice.finalization_failed',
                  'invoice.payment_failed', 'invoice.payment_action_required', 'invoice.paid',
                  'invoice.voided', 'invoice.marked_uncollectible', 'invoice.payment_succeeded'}
SUBSCRIPTION_EVENTS = {'customer.subscription.created', 'customer.subscription.updated', 'customer.subscription.deleted',
                       'customer.subscription.paused', 'customer.subscription.resumed'}
SCHEDULE_EVENTS = {'subscription_schedule.created', 'subscription_schedule.updated', 'subscription_schedule.completed',
                   'subscription_schedule.canceled', 'subscription_schedule.released', 'subscription_schedule.aborted'}
EVENTS = INVOICE_EVENTS | SUBSCRIPTION_EVENTS | SCHEDULE_EVENTS


def data(obj):
    return obj if isinstance(obj, dict) else obj.to_dict()


def identifier(obj):
    return obj.get('id') if isinstance(obj, dict) else obj


def internal_id(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def month_after(instant, count):
    month = instant.year * 12 + instant.month - 1 + count
    year, month = divmod(month, 12)
    month += 1
    return instant.replace(year=year, month=month, day=min(instant.day, calendar.monthrange(year, month)[1]))


def phase_terms(rows):
    """Exactly one full-price invoice per phase, including irregular dates.

    Each price's recurring interval covers the entire phase. At the next agreed
    date Stripe resets the anchor with no proration; it cannot renew the old
    price inside that phase. The final phase lasts one interval and cancels.
    """
    if not 1 <= len(rows) <= 10:
        raise payments.refusal('STRIPE_SCHEDULE_UNSUPPORTED', 'Stripe Billing supports at most 10 future installment phases. Review the schedule before collecting the initial payment.')
    terms = []
    for index, row in enumerate(rows):
        due = row['due_at']
        due = datetime.fromisoformat(due) if isinstance(due, str) else due
        if due.tzinfo is None:
            raise payments.refusal('STRIPE_SCHEDULE_UNSUPPORTED', 'A collection instant must include the configured billing timezone.')
        due = due.astimezone(utc_timezone.utc).replace(microsecond=0)
        end = rows[index + 1]['due_at'] if index + 1 < len(rows) else month_after(due, 1)
        end = datetime.fromisoformat(end) if isinstance(end, str) else end
        end = end.astimezone(utc_timezone.utc).replace(microsecond=0)
        amount = Decimal(str(row['amount']))
        if amount < 2 or amount != amount.to_integral_value() or end <= due:
            raise payments.refusal('STRIPE_SCHEDULE_UNSUPPORTED', 'Every Stripe installment must be at least AED 2 in whole AED, with distinct increasing collection dates.')
        interval = next((n for n in range(1, 37) if month_after(due, n) >= end), None)
        if interval is None:
            raise payments.refusal('STRIPE_SCHEDULE_UNSUPPORTED', 'A Stripe phase cannot span more than 36 months. Review the agreed dates before collecting payment.')
        terms.append({'start': int(due.timestamp()), 'end': int(end.timestamp()), 'months': interval,
                      'amount': int(amount) * 100, 'id': str(row.get('id', '')), 'position': row['position']})
    return terms


def metadata(agreement):
    return {'autopay_id': str(agreement.pk), 'purchase_id': str(agreement.purchase_id),
            'quote_id': str(agreement.purchase.quote_id), 'schedule_digest': agreement.schedule_digest,
            'collection_engine': ENGINE}


def descriptive(agreement):
    """Student and account references for people reading Stripe. Never used to validate."""
    sale = agreement.purchase.sale
    account = sale.account
    meta = {'eduport_account_id': str(account.pk), 'eduport_account_ref': account.reference,
            'enquiry_id': str(sale.enquiry_id), 'sale_id': str(sale.pk)}
    if account.student_id:
        meta.update(student_id=str(account.student_id), edp_student_id=account.student.student_code)
    return meta


def schedule_request(agreement, rows):
    # metadata() is what every validator checks and stays unchanged; the student
    # references are added beside it and frozen with the request.
    common = {**metadata(agreement), **descriptive(agreement)}
    account = agreement.purchase.sale.account
    refs = account.reference + (f' · {account.student.student_code}' if account.student_id else '')
    phases = []
    terms = phase_terms(rows)
    for term in terms:
        # Create uses one top-level start_date; each following phase starts at
        # the preceding end_date. Per-phase start_date is an update-only field.
        phases.append({'end_date': term['end'],
            'billing_cycle_anchor': 'phase_start', 'proration_behavior': 'none',
            'collection_method': 'charge_automatically',
            'automatic_tax': {'enabled': False}, 'default_tax_rates': '', 'discounts': '',
            'metadata': {**common, 'installment_id': term['id'], 'installment_position': str(term['position'])},
            'description': f'{account.student_name} ({refs}) — Eduport Plus installment {term["position"]} of {len(terms)}'[:500],
            'items': [{'quantity': 1, 'price_data': {'currency': 'aed', 'product': agreement.stripe_product_id,
                'unit_amount': term['amount'], 'tax_behavior': 'inclusive',
                'recurring': {'interval': 'month', 'interval_count': term['months']}}}]})
    return {'customer': agreement.stripe_customer_id, 'start_date': terms[0]['start'],
            'end_behavior': 'cancel', 'billing_mode': {'type': 'classic'}, 'metadata': common,
            'default_settings': {'collection_method': 'charge_automatically',
                                 'default_payment_method': agreement.stripe_payment_method_id,
                                 'automatic_tax': {'enabled': False}}, 'phases': phases}


def problem(agreement_id, message, status='REQUIRES_REVIEW', scope='RECONCILIATION', generation=None, unbound=False, rejected=False):
    rows = AutopayAgreement.objects.filter(pk=agreement_id, collection_engine=ENGINE)
    if generation is not None:
        rows = rows.filter(provisioning_generation=generation, billing_issue_scope__in=['', 'PROVISIONING'])
    if unbound:
        rows = rows.filter(stripe_schedule_id__isnull=True)
    fields = {'billing_status': status, 'billing_message': message[:255], 'billing_issue_scope': scope}
    if generation is not None:
        fields['provisioning_rejection_verified'] = rejected
    rows.update(**fields)


def refresh_current_method(agreement, gateway=None, subscription=None):
    """Reconcile the CURRENT native configuration, never the original Checkout card.

    Caller holds the enquiry/agreement locks. No payment is created or confirmed.
    Only this agreement's future schedule defaults may follow its verified current
    subscription card; Customer-wide defaults and other agreements are untouched.
    """
    from .stripe_gateway import client
    try:
        gateway = gateway or client()
        mapping = StripeCustomer.objects.get(account_id=agreement.purchase.sale.account_id, customer_id=agreement.stripe_customer_id)
        if mapping.customer_id != agreement.stripe_customer_id or mapping.livemode != agreement.livemode or agreement.livemode != settings.STRIPE_LIVE_MODE:
            raise ValueError('Billing Customer and environment require review.')
        schedule = data(gateway.v1.subscription_schedules.retrieve(agreement.stripe_schedule_id)) if agreement.stripe_schedule_id else None
        if schedule and (identifier(schedule.get('customer')) != agreement.stripe_customer_id
                or bool(schedule.get('livemode')) != agreement.livemode
                or any(schedule.get('metadata', {}).get(k) != v for k, v in metadata(agreement).items())):
            raise ValueError('The current schedule does not match the agreed Customer and environment.')
        subscription_id = identifier((schedule or {}).get('subscription') or (schedule or {}).get('released_subscription')) or agreement.stripe_subscription_id
        if subscription_id:
            # Read after acquiring the agreement lock. An event's earlier
            # snapshot must not restore an older card over a newer update.
            subscription = data(gateway.v1.subscriptions.retrieve(subscription_id))
            if (subscription.get('id') != subscription_id
                    or (agreement.stripe_subscription_id and agreement.stripe_subscription_id != subscription_id)
                    or identifier(subscription.get('customer')) != agreement.stripe_customer_id
                    or bool(subscription.get('livemode')) != agreement.livemode
                    or any(subscription.get('metadata', {}).get(k) != v for k, v in metadata(agreement).items())):
                raise ValueError('The current subscription does not match this agreement.')
            method_id = identifier(subscription.get('default_payment_method'))
            if not method_id and subscription.get('default_source'):
                raise ValueError('The current subscription uses an unsupported legacy source. No old card was restored.')
        elif schedule and schedule.get('status') == 'not_started':
            phase = (schedule.get('phases') or [{}])[0]
            method_id = identifier(phase.get('default_payment_method') or schedule.get('default_settings', {}).get('default_payment_method'))
        else:
            raise ValueError('The provisioned agreement has no verifiable current subscription configuration.')
        if not method_id:
            customer = data(gateway.v1.customers.retrieve(agreement.stripe_customer_id))
            if (customer.get('deleted') or bool(customer.get('livemode')) != agreement.livemode
                    or customer.get('id') != agreement.stripe_customer_id):
                raise ValueError('The current Billing Customer is unavailable.')
            method_id = identifier((customer.get('invoice_settings') or {}).get('default_payment_method'))
        if not method_id:
            raise ValueError('Stripe has no current default payment method. The original Checkout card was not substituted.')
        method = data(gateway.v1.payment_methods.retrieve(method_id))
        if (method.get('id') != method_id or method.get('customer') != agreement.stripe_customer_id
                or bool(method.get('livemode')) != agreement.livemode):
            raise ValueError('The current default payment method is detached or belongs to another Customer or environment.')
        if method.get('type') != 'card' or method.get('card', {}).get('country') == 'IN':
            agreement.setup_status = 'UNSUPPORTED'
            raise ValueError('The current default payment method is unsupported for this Billing setup flow.')
        if schedule and schedule.get('status') in ('active', 'not_started'):
            boundary = (schedule.get('current_phase') or {}).get('start_date', 0)
            if any(phase.get('start_date', 0) >= boundary and phase.get('default_payment_method')
                   and identifier(phase['default_payment_method']) != method_id for phase in schedule.get('phases', [])):
                raise ValueError('A remaining phase explicitly uses another card. Review the native configuration; no old card or phase terms were substituted.')
        # Do not replay a card-specific idempotency key across A→B→A transitions.
        # Setting this one field is intrinsically idempotent and never collects.
        if (subscription_id and identifier(subscription.get('default_payment_method')) == method_id
                and schedule and schedule.get('status') in ('active', 'not_started')
                and identifier(schedule.get('default_settings', {}).get('default_payment_method')) != method_id):
            gateway.v1.subscription_schedules.update(schedule['id'], {'default_settings': {'default_payment_method': method_id}})
        agreement.stripe_payment_method_id = method_id
        agreement.card_brand, agreement.card_last4 = method.get('card', {}).get('brand', ''), method.get('card', {}).get('last4', '')
        agreement.setup_status, agreement.setup_message = 'READY', ''
        agreement.ready_at = agreement.ready_at or timezone.now()
        if agreement.status not in ('COMPLETED', 'CANCELLED', 'CONVERTED'):
            agreement.status = 'ACTIVE'
        if subscription_id:
            agreement.stripe_subscription_id = subscription_id
        if agreement.billing_issue_scope == 'PAYMENT_METHOD':
            agreement.billing_status, agreement.billing_message, agreement.billing_issue_scope = 'PROVISIONED', '', ''
    except (stripe.StripeError, ValueError, payments.SalesError, StripeCustomer.DoesNotExist) as exc:
        agreement.setup_status = 'UNSUPPORTED' if agreement.setup_status == 'UNSUPPORTED' else 'INCOMPLETE'
        if agreement.status not in ('COMPLETED', 'CANCELLED', 'CONVERTED'):
            agreement.status = 'SETUP_INCOMPLETE'
        agreement.setup_message = str(exc)[:255] if isinstance(exc, ValueError) else 'Current Billing payment-method verification is incomplete. Admin follow-up is required.'
    agreement.save(update_fields=['stripe_subscription_id', 'stripe_payment_method_id', 'card_brand', 'card_last4',
        'setup_status', 'setup_message', 'ready_at', 'status', 'billing_status', 'billing_message', 'billing_issue_scope'])
    return agreement.setup_status == 'READY'


def mark_current_method_problem(agreement):
    # Setup information has its own fields. Do not erase an unrelated or
    # historical unclassified financial review just to flag card readiness.
    if (agreement.billing_issue_scope in ('', 'PROVISIONING', 'PAYMENT_METHOD')
            and not (agreement.billing_status == 'REQUIRES_REVIEW' and not agreement.billing_issue_scope)):
        problem(agreement.pk, agreement.setup_message, scope='PAYMENT_METHOD')


SCHEDULE_DATES_DIFFER = 'Stripe schedule dates or installment references do not match the agreed schedule.'


def _running_since(request, remote):
    """Stripe's current phase, or {'start_date': when the schedule stopped}; None before it starts.

    The current phase must be one of the frozen phases: it is found by its end date, which never moves.
    """
    current = remote.get('current_phase') or {}
    if current:
        if current.get('end_date') not in [phase['end_date'] for phase in request['phases']]:
            raise ValueError(SCHEDULE_DATES_DIFFER)
        return current
    stopped = remote.get('canceled_at') or remote.get('completed_at') or remote.get('released_at')
    return {'start_date': stopped} if stopped else None


def _started_later(actual_start, start, end, running):
    """Stripe restarts a running phase when its subscription is updated, as Django does once to set
    the new subscription's card options. So a phase that had already started may start later than
    agreed, inside its own window. Its end, and every phase yet to start, stay exact."""
    return (running is not None and isinstance(actual_start, int) and start < actual_start < end
            and actual_start <= running['start_date'])


def _validate_schedule(agreement, remote):
    if (identifier(remote.get('customer')) != agreement.stripe_customer_id or bool(remote.get('livemode')) != agreement.livemode
            or any(remote.get('metadata', {}).get(k) != v for k, v in metadata(agreement).items())):
        raise ValueError('Stripe schedule does not match this agreement, Customer and environment.')
    request = agreement.billing_request
    if not request:
        raise ValueError('No frozen provisioning request exists. A remote schedule cannot be adopted by metadata alone.')
    phases = remote.get('phases', [])
    if request and (len(phases) != len(request['phases']) or remote.get('end_behavior') != 'cancel'):
        raise ValueError('Stripe schedule phases do not match the frozen provisioning request.')
    running = _running_since(request, remote)
    for index, (actual, expected) in enumerate(zip(phases, request.get('phases', []))):
        start = request['start_date'] if index == 0 else request['phases'][index - 1]['end_date']
        if ((actual.get('start_date') != start and not _started_later(actual.get('start_date'), start, expected['end_date'], running))
                or actual.get('end_date') != expected['end_date']
                or any(actual.get('metadata', {}).get(k) != v for k, v in expected['metadata'].items())):
            raise ValueError(SCHEDULE_DATES_DIFFER)
        # Stripe's current phase is this one only with this phase's own start.
        if running and running.get('end_date') == expected['end_date'] and actual.get('start_date') != running.get('start_date'):
            raise ValueError(SCHEDULE_DATES_DIFFER)
        items = actual.get('items') or []
        if len(items) != 1 or items[0].get('quantity') != 1:
            raise ValueError('Stripe schedule has an unexpected item allocation.')
        from .stripe_gateway import client
        price = items[0].get('price')
        price = price if isinstance(price, dict) else data(client().v1.prices.retrieve(price))
        frozen = expected['items'][0]['price_data']
        recurring = price.get('recurring') or {}
        if (price.get('currency') != 'aed' or price.get('unit_amount') != frozen['unit_amount']
                or identifier(price.get('product')) != frozen['product']
                or recurring.get('interval') != 'month' or recurring.get('interval_count') != frozen['recurring']['interval_count']
                or actual.get('billing_cycle_anchor') != 'phase_start'
                or actual.get('proration_behavior') != 'none' or actual.get('discounts')
                or actual.get('default_tax_rates') or (actual.get('automatic_tax') or {}).get('enabled')):
            raise ValueError('Stripe phase pricing differs from the frozen installment.')


@transaction.atomic
def _adopt_schedule(agreement_id, remote):
    initial = AutopayInstallment.objects.get(agreement_id=agreement_id, position=0)
    agreement, _ = autopay.lock_installment(initial.pk)
    _validate_schedule(agreement, remote)
    first_binding = not agreement.stripe_schedule_id
    if agreement.stripe_schedule_id and agreement.stripe_schedule_id != remote['id']:
        raise ValueError('Another Stripe schedule is already bound to this agreement.')
    subscription_id = identifier(remote.get('subscription') or remote.get('released_subscription'))
    if agreement.stripe_subscription_id and subscription_id and agreement.stripe_subscription_id != subscription_id:
        raise ValueError('Another Stripe subscription is already bound to this agreement.')
    agreement.stripe_schedule_id = remote['id']
    agreement.stripe_schedule_status = remote.get('status', '')
    if subscription_id:
        agreement.stripe_subscription_id = subscription_id
    clear_provisioning = ((agreement.billing_status not in ('REQUIRES_REVIEW', 'ERROR') and agreement.billing_issue_scope in ('', 'PROVISIONING'))
            or agreement.billing_issue_scope == 'PROVISIONING'
            or (agreement.billing_status == 'ERROR' and not agreement.billing_issue_scope))
    agreement.save(update_fields=['stripe_schedule_id', 'stripe_schedule_status', 'stripe_subscription_id'])
    if first_binding:
        payments.audit('autopay.billing_provisioned', agreement.purchase.sale, None,
                       agreement=str(agreement.pk), schedule=remote['id'], subscription=subscription_id)
    if agreement.cancelled_at or cancelling(agreement):
        # AutoPay is cancelled, or an administrator's cancellation is being confirmed: nothing may keep
        # collecting, and the card no longer matters. A schedule created meanwhile is stopped here.
        if _stop_late_collection(agreement, remote):
            agreement.refresh_from_db()
            stopped_in_stripe(agreement, STOPPED_IN_STRIPE)
        agreement.refresh_from_db()
        return agreement
    if not refresh_current_method(agreement):
        mark_current_method_problem(agreement)
        agreement.refresh_from_db()
        return agreement
    if clear_provisioning:
        agreement.billing_status, agreement.billing_message, agreement.billing_issue_scope = 'PROVISIONED', '', ''
        agreement.save(update_fields=['billing_status', 'billing_message', 'billing_issue_scope'])
    if remote.get('status') in ('canceled', 'aborted', 'released'):
        stopped_in_stripe(agreement, STOPPED_IN_STRIPE)
    return agreement


def provision(agreement_id, reconcile_only=False, recover=False):
    """Idempotent provisioning/transport reconciliation, never a payment retry."""
    from .stripe_gateway import client
    initial = AutopayInstallment.objects.get(agreement_id=agreement_id, position=0)
    with transaction.atomic():
        agreement, _ = autopay.lock_installment(initial.pk)
        if (agreement.collection_engine != ENGINE or not agreement.initial_paid_at or agreement.setup_status != 'READY'
                or agreement.cancelled_at or cancelling(agreement)):
            return
        if agreement.livemode != settings.STRIPE_LIVE_MODE or not agreement.purchase.sale.student_id:
            raise payments.refusal('BILLING_NOT_READY', 'Verified enrollment and matching Stripe mode are required.', 409)
        prior_status, prior_scope = agreement.billing_status, agreement.billing_issue_scope
        if recover and reconcile_only:
            raise payments.refusal('INVALID_RECOVERY', 'Choose recovery or adoption-only reconciliation, not both.', 409)
        if agreement.stripe_schedule_id and not (recover or reconcile_only):
            return
        if recover:
            if prior_scope not in ('', 'PROVISIONING') and prior_status in ('ERROR', 'REQUIRES_REVIEW'):
                raise payments.refusal('UNRELATED_REVIEW', 'This review concerns payment/invoice reconciliation, not provisioning. Its flag cannot be cleared by reprovisioning.', 409)
            if prior_status == 'REQUIRES_REVIEW' and not prior_scope and (
                    agreement.stripe_schedule_id or agreement.installments.filter(position__gt=0).filter(
                        Q(stripe_invoice_id__isnull=False) | Q(payment__isnull=False) | Q(attempts__isnull=False)).exists()):
                raise payments.refusal('UNCLASSIFIED_REVIEW', 'Historical review has collection history. An operator must establish its cause before provisioning recovery.', 409)
        key_started = agreement.provisioning_key_started_at or agreement.provisioning_started_at
        if (agreement.billing_status == 'SUBMITTING' and key_started
                and key_started > timezone.now() - timedelta(minutes=2) and not reconcile_only):
            return
        if agreement.billing_status not in ('NOT_PROVISIONED', 'SUBMITTING', 'UNKNOWN') and not (reconcile_only or recover):
            return
        rejected_recovery = (recover and prior_status == 'ERROR' and prior_scope in ('', 'PROVISIONING')
                             and agreement.provisioning_rejection_verified)
        if rejected_recovery:
            # A cached provider rejection cannot be repaired by replaying its
            # old key. Allocate a new, durable generation only on explicit
            # recovery of a definitive rejection, never an unknown outcome.
            agreement.provisioning_generation += 1
            agreement.provisioning_key_started_at = timezone.now()
            agreement.provisioning_rejection_verified = False
        started = agreement.provisioning_key_started_at or agreement.provisioning_started_at
        if not reconcile_only:
            agreement.billing_status = 'SUBMITTING'
        if recover:
            agreement.billing_issue_scope = 'PROVISIONING'
            payments.audit('autopay.billing_recovery_requested', agreement.purchase.sale, None,
                           agreement=str(agreement.pk), previous_status=prior_status)
        if not reconcile_only:
            agreement.provisioning_started_at = agreement.provisioning_started_at or timezone.now()
            agreement.provisioning_key_started_at = agreement.provisioning_key_started_at or agreement.provisioning_started_at
        agreement.save(update_fields=['billing_status', 'provisioning_started_at', 'billing_issue_scope',
                                      'provisioning_generation', 'provisioning_key_started_at', 'provisioning_rejection_verified'])
        attempt_generation = agreement.provisioning_generation
        attempt_unbound = not agreement.stripe_schedule_id
    submitted = False
    try:
        gateway = client()
        # Reconcile remote success before attempting creation, including lost responses.
        matches = [data(row) for row in gateway.v1.subscription_schedules.list(
            {'customer': agreement.stripe_customer_id, 'limit': 100}).auto_paging_iter()
            if data(row).get('metadata', {}).get('autopay_id') == str(agreement.pk)]
        if len(matches) > 1:
            raise ValueError('Multiple remote schedules exist. Review them before any further collection.')
        if matches:
            return _adopt_schedule(agreement.pk, matches[0])
        if agreement.stripe_schedule_id:
            raise ValueError('The bound schedule was not found in the Customer’s remote history. No replacement may be created.')
        if reconcile_only or (started and started < timezone.now() - timedelta(hours=23)):
            raise ValueError('No matching schedule found. Provisioning needs review; an expired idempotency window is never retried blindly.')
        rows = list(agreement.installments.filter(position__gt=0).exclude(status='PAID').values('id', 'position', 'amount', 'due_at'))
        phase_terms(rows)
        if rows[0]['due_at'] <= timezone.now():
            raise ValueError('An agreed collection date has passed. The schedule cannot be silently backdated.')
        if agreement.installments.filter(position__gt=0).exclude(status='PAID').filter(Q(payment__isnull=False) | Q(attempts__isnull=False)).exists():
            raise ValueError('A future installment already has collection history. Reconcile it before provisioning Billing.')
        mapping = StripeCustomer.objects.get(account_id=agreement.purchase.sale.account_id, customer_id=agreement.stripe_customer_id)
        method = data(gateway.v1.payment_methods.retrieve(agreement.stripe_payment_method_id))
        if (mapping.customer_id != agreement.stripe_customer_id or mapping.livemode != agreement.livemode
                or method.get('customer') != mapping.customer_id or bool(method.get('livemode')) != agreement.livemode
                or method.get('type') != 'card' or method.get('card', {}).get('country') == 'IN'):
            raise ValueError('The saved card must be reusable for this Customer and environment; India-specific recurring mandates need a separate supported setup flow.')
        from .customers import ensure_product, product_for
        product_id = agreement.stripe_product_id
        # Frozen requests already identify their Product. Keep the sandbox catalogue's first-use behavior.
        if not (product_id or agreement.billing_request) or (not agreement.livemode and product_id == product_for('TUITION')):
            product_id = ensure_product(gateway, 'TUITION', product_id=product_id or None)
        with transaction.atomic():
            agreement = AutopayAgreement.objects.select_for_update().select_related('purchase__sale').get(pk=agreement.pk)
            if agreement.provisioning_generation != attempt_generation or agreement.stripe_schedule_id:
                return  # A newer recovery or verified adoption already owns this origin.
            if agreement.cancelled_at or cancelling(agreement):
                return  # Cancelled meanwhile: nothing may start collecting.
            if not agreement.billing_request:
                agreement.stripe_product_id = agreement.stripe_product_id or product_id
                agreement.billing_request = schedule_request(agreement, rows)
                agreement.save(update_fields=['stripe_product_id', 'billing_request'])
        key = f'eduport-billing-schedule-{agreement.pk}'
        if agreement.provisioning_generation:
            key += f'-recovery-{agreement.provisioning_generation}'
        submitted = True
        remote = data(gateway.v1.subscription_schedules.create(agreement.billing_request,
            options={'idempotency_key': key}))
        return _adopt_schedule(agreement.pk, remote)
    except (ValueError, payments.SalesError, StripeCustomer.DoesNotExist) as exc:
        problem(agreement.pk, str(exc), scope='PROVISIONING', generation=attempt_generation, unbound=attempt_unbound)
    except stripe.InvalidRequestError as exc:
        from .stripe_gateway import is_definitive_rejection
        definitive = is_definitive_rejection(exc)
        problem(agreement.pk, 'Stripe rejected provisioning. Correct its configuration before explicit recovery.' if definitive
                else 'Stripe provisioning is unconfirmed. No new key will be issued for an ambiguous operation.',
                'ERROR' if definitive else 'UNKNOWN', scope='PROVISIONING', generation=attempt_generation,
                unbound=attempt_unbound, rejected=submitted and definitive)
    except stripe.StripeError:
        problem(agreement.pk, 'Stripe provisioning response is unconfirmed. The same operation will be reconciled.', 'UNKNOWN', scope='PROVISIONING', generation=attempt_generation, unbound=attempt_unbound)


def provision_ready():
    ids = AutopayAgreement.objects.filter(collection_engine=ENGINE, initial_paid_at__isnull=False,
        setup_status='READY', stripe_schedule_id__isnull=True, cancelled_at__isnull=True,
        billing_status__in=['NOT_PROVISIONED', 'SUBMITTING', 'UNKNOWN']).exclude(
        pk__in=AutopayChange.objects.filter(kind__in=STOP_KINDS, status='SUBMITTING').values('agreement_id')).values_list('pk', flat=True)
    for agreement_id in list(ids):
        try:
            provision(agreement_id)
        except Exception:
            logger.exception('Stripe Billing provisioning requires reconciliation for agreement %s', agreement_id)


@transaction.atomic
def migrate_legacy(agreement_id):
    initial = AutopayInstallment.objects.get(agreement_id=agreement_id, position=0)
    agreement, _ = autopay.lock_installment(initial.pk)
    if agreement.collection_engine == ENGINE:
        return agreement
    if not agreement.initial_paid_at or agreement.setup_status != 'READY' or not agreement.purchase.sale.student_id:
        raise payments.refusal('BILLING_NOT_READY', 'The original initial payment, enrollment and saved card must be verified.', 409)
    rows = agreement.installments.filter(position__gt=0).exclude(status='PAID')
    if rows.filter(Q(payment__isnull=False) | Q(attempts__isnull=False)).exists():
        raise payments.refusal('LEGACY_COLLECTION_EXISTS', 'An unpaid installment has existing provider history. It cannot be automatically migrated.', 409)
    phase_terms(list(rows.values('id', 'position', 'amount', 'due_at')))
    if rows.filter(due_at__lte=timezone.now()).exists():
        raise payments.refusal('SCHEDULE_OVERDUE', 'A collection date has passed. Review the original agreement; do not silently backdate it.', 409)
    agreement.collection_engine = ENGINE
    agreement.save(update_fields=['collection_engine'])
    payments.audit('autopay.billing_migration', agreement.purchase.sale, None, agreement=str(agreement.pk))
    return agreement


def _subscription_agreement(subscription):
    meta = subscription.get('metadata') or {}
    agreement_id = internal_id(meta.get('autopay_id'))
    agreement = AutopayAgreement.objects.select_related('purchase__sale').filter(
        pk=agreement_id, collection_engine=ENGINE).first() if agreement_id else None
    if not agreement:
        return None
    if (subscription.get('customer') != agreement.stripe_customer_id
            or bool(subscription.get('livemode')) != agreement.livemode
            or agreement.livemode != settings.STRIPE_LIVE_MODE
            or any(meta.get(k) != v for k, v in metadata(agreement).items())):
        raise ValueError('Subscription Customer, mode or agreement references do not match.')
    schedule_id = identifier(subscription.get('schedule'))
    if agreement.stripe_subscription_id and agreement.stripe_subscription_id != subscription['id']:
        raise ValueError('The agreement already belongs to another Stripe subscription.')
    if not agreement.stripe_schedule_id or (schedule_id and schedule_id != agreement.stripe_schedule_id):
        if not schedule_id or agreement.stripe_schedule_id:
            raise ValueError('The subscription does not belong to the provisioned schedule.')
        from .stripe_gateway import client
        agreement = _adopt_schedule(agreement.pk, data(client().v1.subscription_schedules.retrieve(schedule_id)))
    return agreement


def _invoice_context(invoice):
    parent = invoice.get('parent') or {}
    details = parent.get('subscription_details') or invoice.get('subscription_details') or {}
    return identifier(details.get('subscription') or invoice.get('subscription')), details.get('metadata') or {}


def _validate_invoice(agreement, installment, invoice):
    expected = int(installment.amount) * 100
    subscription_id, meta = _invoice_context(invoice)
    lines = invoice.get('lines') or {}
    rows = lines.get('data', [])
    if (subscription_id != agreement.stripe_subscription_id or invoice.get('customer') != agreement.stripe_customer_id
            or invoice.get('currency') != 'aed' or bool(invoice.get('livemode')) != agreement.livemode
            or invoice.get('total') != expected or invoice.get('subtotal') != expected
            or invoice.get('amount_due') != expected or invoice.get('starting_balance', 0) != 0
            or any(meta.get(k) != v for k, v in metadata(agreement).items())
            or str(installment.pk) != meta.get('installment_id')
            or installment.position == 0 or lines.get('has_more') or len(rows) != 1):
        raise ValueError('Invoice amount, currency, balance, subscription or installment references differ from the frozen agreement.')
    line = rows[0]
    if (line.get('amount') != expected or line.get('quantity') != 1
            or (line.get('period') or {}).get('start') != int(installment.due_at.timestamp())
            or (line.get('parent', {}).get('subscription_item_details') or {}).get('proration')):
        raise ValueError('Invoice line allocation or billing period does not match the agreed installment.')
    if installment.stripe_invoice_id and installment.stripe_invoice_id != invoice['id']:
        raise ValueError('Another invoice is already assigned to this installment. No duplicate invoice may be collected.')


def _invoice_payment(invoice, gateway):
    rows = [data(row) for row in gateway.v1.invoice_payments.list({'invoice': invoice['id'], 'status': 'paid', 'limit': 100,
        'expand': ['data.payment.payment_intent.latest_charge']}).auto_paging_iter()]
    if len(rows) != 1 or rows[0].get('amount_paid') != invoice['total']:
        raise ValueError('Invoice settlement needs reconciliation: exactly one full Stripe payment is required.')
    paid = rows[0]; reference = paid.get('payment') or {}
    if reference.get('type') != 'payment_intent':
        raise ValueError('An out-of-band or credit settlement requires manual reconciliation; no classes were credited.')
    intent = reference.get('payment_intent')
    intent = intent if isinstance(intent, dict) else data(gateway.v1.payment_intents.retrieve(intent))
    if (intent.get('status') != 'succeeded' or intent.get('amount_received') != invoice['total']
            or intent.get('customer') != invoice['customer'] or intent.get('currency') != 'aed'
            or bool(intent.get('livemode')) != bool(invoice.get('livemode'))):
        raise ValueError('Stripe has not verified the full invoice payment for this Customer and environment.')
    return paid, intent


def _attempt(installment, event, intent=None, invoice_payment=None, occurred_at=None):
    obj = event['data']['object']; error = (intent or {}).get('last_payment_error') or {}
    charge = identifier((intent or {}).get('latest_charge')) or identifier(error.get('charge'))
    key = charge or f'{installment.stripe_invoice_id}:{event["type"]}:{obj.get("attempt_count", 0)}:{error.get("code", "")}'
    existing = AutopayAttempt.objects.filter(provider_attempt_key=key).first()
    if existing:
        if existing.installment_id != installment.pk:
            raise ValueError('Provider attempt belongs to a different installment.')
        return existing
    return AutopayAttempt.objects.create(installment=installment,
        number=(installment.attempts.aggregate(n=Max('number'))['n'] or 0) + 1,
        provider_attempt_key=key, stripe_payment_intent_id=(intent or {}).get('id', ''),
        stripe_charge_id=charge or '', stripe_invoice_payment_id=(invoice_payment or {}).get('id', ''),
        created_at=datetime.fromtimestamp(occurred_at or event.get('created') or timezone.now().timestamp(), utc_timezone.utc))


def _failed_charge_history(installment, event, intent, gateway):
    """Recover failed attempts even when invoice webhooks arrive out of order.

    Stripe may reuse an invoice's PaymentIntent across retries. Charge IDs,
    rather than that PaymentIntent ID, identify the separate executed attempts.
    """
    if not intent.get('id'):
        return
    charges = [data(row) for row in gateway.v1.charges.list(
        {'payment_intent': intent['id'], 'limit': 100}).auto_paging_iter()]
    for charge in sorted(charges, key=lambda row: row.get('created', 0)):
        if charge.get('status') != 'failed':
            continue
        if (charge.get('customer') != installment.agreement.stripe_customer_id
                or charge.get('currency') != 'aed' or charge.get('amount') != int(installment.amount) * 100
                or bool(charge.get('livemode')) != installment.agreement.livemode):
            raise ValueError('Invoice attempt Customer, currency or amount does not match.')
        attempt = _attempt(installment, event, {**intent, 'latest_charge': charge['id']}, occurred_at=charge.get('created'))
        if attempt.status != 'FAILED':
            autopay.attempt_state(attempt, 'FAILED', charge.get('failure_code') or '')


def _reconcile_invoice(event, record):
    from .stripe_gateway import client
    gateway = client()
    invoice = data(gateway.v1.invoices.retrieve(event['data']['object']['id']))
    subscription_id, meta = _invoice_context(invoice)
    agreement = None
    if subscription_id:
        subscription = data(gateway.v1.subscriptions.retrieve(subscription_id))
        agreement = _subscription_agreement(subscription)
    if agreement is None:
        if invoice.get('status') == 'paid' and invoice.get('amount_paid'):
            from . import review
            from .ledger_models import ReviewKind
            review.record(ReviewKind.UNMATCHED_INVOICE, invoice, record, 'A paid invoice outside any Django agreement was not credited.')
        record.outcome = 'IGNORED'; return
    installment = agreement.installments.filter(pk=internal_id(meta.get('installment_id')), position__gt=0).first()
    if not installment:
        if invoice.get('status') in ('draft', 'open'):
            gateway.v1.invoices.update(invoice['id'], {'auto_advance': False})
        problem(agreement.pk, 'An invoice on this subscription has no matching frozen installment. Collection requires review.')
        raise ValueError('Invoice has no matching frozen installment.')
    agreement, installment = autopay.lock_installment(installment.pk)
    if not agreement.initial_paid_at or not agreement.purchase.sale.student_id:
        raise ValueError('A recurring invoice cannot replace verified initial tuition payment and enrollment.')
    if not agreement.stripe_subscription_id:
        agreement.stripe_subscription_id = subscription_id
        agreement.save(update_fields=['stripe_subscription_id'])
    try:
        _validate_invoice(agreement, installment, invoice)
    except ValueError:
        # Stop collection of an unexpected invoice; never alter its amount or the quote.
        if invoice.get('status') in ('draft', 'open'):
            gateway.v1.invoices.update(invoice['id'], {'auto_advance': False})
        problem(agreement.pk, 'Stripe invoice terms differ from the frozen installment. Collection requires review.')
        raise
    agreement.stripe_subscription_status = subscription.get('status', '')
    agreement.save(update_fields=['stripe_subscription_status'])
    if invoice.get('status') in autopay.PAYABLE_INVOICES and stopped_by_admin(agreement):
        # Finalized after an administrator's Cancel or Convert was applied: they confirmed voiding every payable
        # invoice of this agreement, so this one is voided too and never left payable.
        invoice = _void_late(gateway, agreement, installment, invoice)
    if installment.status == 'PAID':
        ordinary = installment.ordinary_payments.filter(status='SUCCEEDED').exists()
        if ordinary and invoice.get('status') == 'paid':
            # Paid twice: with Add Payment after conversion, then on its old Stripe invoice. Never credited again: an
            # issue on the agreement, shown on the student's Finance tab until an administrator resolves it.
            from . import review
            review.paid_twice('INVOICE', agreement, installment, invoice, record)
            record.outcome, record.error = 'REJECTED', 'EMI already paid by an ordinary payment; invoice payment not credited. Refund required.'
            return
        if invoice.get('status') != 'paid' and not ordinary:
            problem(agreement.pk, 'A previously settled invoice changed at Stripe. Review its history; no automatic quota reversal was made.')
        record.outcome = 'DUPLICATE'; return
    installment.stripe_invoice_id = invoice['id']
    installment.stripe_invoice_status = invoice.get('status', '')
    installment.stripe_invoice_number = invoice.get('number') or ''
    installment.stripe_invoice_url = invoice.get('hosted_invoice_url') or ''
    next_attempt = invoice.get('next_payment_attempt')
    installment.stripe_next_payment_attempt = datetime.fromtimestamp(next_attempt, utc_timezone.utc) if next_attempt else None
    installment.save(update_fields=['stripe_invoice_id', 'stripe_invoice_status', 'stripe_invoice_number', 'stripe_invoice_url', 'stripe_next_payment_attempt'])
    if invoice.get('status') == 'draft':
        installment.status = 'INVOICE_DRAFT'; installment.save(update_fields=['status'])
        if invoice.get('auto_advance') and (agreement.cancelled_at or cancelling(agreement)):
            # AutoPay is cancelled: a draft still on its way is paused so Stripe never finalizes and charges it.
            gateway.v1.invoices.update(invoice['id'], {'auto_advance': False})
        if event['type'] == 'invoice.finalization_failed' or invoice.get('last_finalization_error'):
            problem(agreement.pk, 'Stripe could not finalize an installment invoice. Review the invoice in Stripe; no classes were credited.')
        record.outcome = 'PROCESSED'; return
    if not installment.payment_id:
        payment_id = uuid.uuid5(installment.pk, 'payment')
        payment = Payment.objects.create(id=payment_id, request_id=payment_id, sale=agreement.purchase.sale,
            purchase=agreement.purchase, purpose='TUITION', method='STRIPE', collection_mode='PARTIAL',
            collection_scope='BILLING_INSTALLMENT', amount=installment.amount, classes=installment.classes,
            recorded_by=agreement.created_by, stripe_customer_id=agreement.stripe_customer_id)
        installment.payment = payment
        installment.save(update_fields=['payment'])
    payment = Payment.objects.select_for_update().get(pk=installment.payment_id)
    status = invoice.get('status')
    if status == 'paid':
        paid, intent = _invoice_payment(invoice, gateway)
        if Payment.objects.filter(stripe_payment_intent=intent['id']).exclude(pk=payment.pk).exists():
            raise ValueError('This Stripe payment has already credited another allocation.')
        _failed_charge_history(installment, event, intent, gateway)
        attempt = _attempt(installment, event, intent, paid)
        from .stripe_gateway import card_evidence
        charge_id, card = card_evidence(intent.get('latest_charge'))
        payments.succeed(payment, provider_id=intent['id'], charge_id=charge_id if charge_id.startswith('ch_') else '', payer=card)
        installment.status, installment.paid_at = 'PAID', payment.verified_at
        installment.save(update_fields=['status', 'paid_at'])
        autopay.attempt_state(attempt, 'SUCCEEDED')
        # A cancelled agreement stays cancelled, even once its last installment is paid.
        if not agreement.cancelled_at and not agreement.installments.exclude(status='PAID').exists():
            agreement.status = 'COMPLETED'; agreement.save(update_fields=['status'])
    elif status in ('void', 'uncollectible'):
        installment.status = 'VOID' if status == 'void' else 'UNCOLLECTIBLE'
        payment.status = 'FAILED'; payment.save(update_fields=['status'])
        installment.save(update_fields=['status'])
        if status == 'uncollectible':
            problem(agreement.pk, INVOICE_UNCOLLECTIBLE)
        elif not requested_void(agreement):
            problem(agreement.pk, 'An installment invoice is void or uncollectible. Its unpaid allocation remains visible for Admin review.')
    elif event['type'] in ('invoice.payment_failed', 'invoice.payment_action_required'):
        # Retrieve current intent for accurate failure/SCA details; do not create or confirm one.
        candidates = [data(row) for row in gateway.v1.invoice_payments.list(
            {'invoice': invoice['id'], 'status': 'open', 'limit': 100}).auto_paging_iter()]
        candidates.sort(key=lambda row: (bool(row.get('is_default')), row.get('created', 0)), reverse=True)
        intent_id = next((identifier(row.get('payment', {}).get('payment_intent')) for row in candidates
                          if row.get('payment', {}).get('type') == 'payment_intent'), None)
        intent = data(gateway.v1.payment_intents.retrieve(intent_id)) if intent_id else {}
        _failed_charge_history(installment, event, intent, gateway)
        error = intent.get('last_payment_error') or {}
        state = 'REQUIRES_CUSTOMER_ACTION' if (intent.get('status') == 'requires_action' or error.get('code') == 'authentication_required'
            or (not intent and event['type'] == 'invoice.payment_action_required')) else 'PENDING' if intent.get('status') in ('processing', 'succeeded') else 'FAILED'
        attempt = _attempt(installment, event, intent)
        autopay.attempt_state(attempt, state, error.get('decline_code') or error.get('code', ''))
        installment.status = state; installment.save(update_fields=['status'])
        payment.status = 'PENDING' if state in ('PENDING', 'REQUIRES_CUSTOMER_ACTION') else 'FAILED'
        payment.save(update_fields=['status'])
    elif installment.status not in ('FAILED', 'REQUIRES_CUSTOMER_ACTION'):
        installment.status = 'PENDING'; installment.save(update_fields=['status'])
    record.outcome = 'PROCESSED'


def process_event(event, record):
    """Called only from the signature-verified, transaction-safe event router."""
    from .stripe_gateway import client
    obj = event['data']['object']
    try:
        if event['type'] in INVOICE_EVENTS:
            _reconcile_invoice(event, record)
        elif event['type'] in SUBSCRIPTION_EVENTS:
            subscription = data(client().v1.subscriptions.retrieve(obj['id']))
            agreement = _subscription_agreement(subscription)
            if not agreement:
                if event['type'] == 'customer.subscription.created':
                    from . import review
                    from .ledger_models import ReviewKind
                    review.record(ReviewKind.UNMATCHED_SUBSCRIPTION, subscription, record, 'A subscription Django did not create.')
                record.outcome = 'IGNORED'; return
            agreement, _ = autopay.lock_installment(agreement.installments.get(position=0).pk)
            agreement.stripe_subscription_id = subscription['id']
            agreement.stripe_subscription_status = subscription.get('status', '')
            agreement.save(update_fields=['stripe_subscription_id', 'stripe_subscription_status'])
            if agreement.cancelled_at or cancelling(agreement):
                # AutoPay is cancelled or being cancelled: the card no longer matters and nothing may collect.
                # Stripe's stop is the administrator's; a subscription still live after cancellation is stopped.
                if subscription.get('status') in STOPPED_SUBSCRIPTIONS:
                    stopped_in_stripe(agreement, SUBSCRIPTION_STOPPED)
                elif agreement.cancelled_at:
                    _stop_late_collection(agreement)
                record.outcome = 'PROCESSED'; return
            gateway = client()
            if subscription.get('status') not in ('canceled', 'incomplete_expired') and (
                    subscription.get('payment_settings') or {}).get('save_default_payment_method') != 'on_subscription':
                gateway.v1.subscriptions.update(subscription['id'], {'payment_settings': {
                    'save_default_payment_method': 'on_subscription', 'payment_method_types': ['card']},
                    'proration_behavior': 'none'}, options={'idempotency_key': f'eduport-billing-card-settings-{subscription["id"]}'})
            if not refresh_current_method(agreement, gateway, subscription):
                mark_current_method_problem(agreement)
            if subscription.get('status') in ('canceled', 'incomplete_expired'):
                agreement.refresh_from_db()
                stopped_in_stripe(agreement, SUBSCRIPTION_STOPPED)
            elif subscription.get('status') in ('unpaid', 'paused') and agreement.installments.exclude(status='PAID').exists():
                problem(agreement.pk, SUBSCRIPTION_STOPPED)
            elif subscription.get('pause_collection'):
                problem(agreement.pk, 'Stripe invoice collection is paused. Review the native subscription settings; no unpaid classes were credited.')
            record.outcome = 'PROCESSED'
        else:
            remote = data(client().v1.subscription_schedules.retrieve(obj['id']))
            agreement_id = internal_id(remote.get('metadata', {}).get('autopay_id'))
            if not AutopayAgreement.objects.filter(pk=agreement_id, collection_engine=ENGINE).exists():
                record.outcome = 'IGNORED'; return
            _adopt_schedule(agreement_id, remote)
            record.outcome = 'PROCESSED'
    except (ValueError, AutopayInstallment.DoesNotExist) as exc:
        agreement_id = internal_id(obj.get('metadata', {}).get('autopay_id') or _invoice_context(obj)[1].get('autopay_id'))
        if agreement_id and AutopayAgreement.objects.filter(pk=agreement_id, collection_engine=ENGINE).exists():
            problem(agreement_id, str(exc))
        record.outcome, record.error = 'REJECTED', str(exc)[:255]


def stopped_in_stripe(agreement, message):
    """Keep Django in step when collection stops at Stripe.

    While an administrator's cancellation or conversion is being confirmed, the stop is theirs: it is recorded with
    their name, reason and requester, and raises no review (a conversion becomes CONVERTED once it is applied, after
    every payable invoice is voided). Any other stop is recorded as Stripe's and flagged: the administrator then
    decides, with Cancel AutoPay or Convert to Ordinary Payment. Nothing is voided without that decision.
    """
    if agreement.cancelled_at or not agreement.installments.exclude(status='PAID').exists():
        return
    change = cancelling(agreement)
    if change:
        AutopayAgreement.objects.filter(pk=agreement.pk, cancelled_at__isnull=True).update(
            status='CANCELLED', cancelled_at=timezone.now(), cancelled_by_id=change.requested_by_id,
            cancellation_source=change.source, cancellation_reason=change.reason)
        return
    AutopayAgreement.objects.filter(pk=agreement.pk, cancelled_at__isnull=True).update(
        status='CANCELLED', cancelled_at=timezone.now(), cancellation_source='STRIPE',
        cancellation_reason='Collection was stopped in Stripe, not through Eduport Plus.')
    problem(agreement.pk, message)


# ---------------------------------------------------------------- Cancel AutoPay and Convert to Ordinary Payment
#
# Both stop collection for good, and void every invoice a parent could still pay at Stripe, after the administrator
# confirms them. Every installment keeps its amount, classes, date and status; paid ones, their payments and the
# classes they credited stay as they are. CANCEL leaves what is unpaid for a later decision (it can be converted);
# CONVERT (final) opens Add Payment for it: one ordinary payment per EMI, earliest first (sales.student_finance).

# The administrator's changes that stop collection: Cancel AutoPay, and Convert to Ordinary Payment.
STOP_KINDS = ('CANCEL', 'CONVERT')
# Older agreements charge cards from Django: a charge in one of these states could still complete.
LIVE_ATTEMPTS = ('SUBMITTING', 'PENDING', 'UNKNOWN', 'REQUIRES_CUSTOMER_ACTION')


def cancelling(agreement):
    """The administrator's cancellation or conversion of this agreement still being confirmed with Stripe, if any."""
    return AutopayChange.objects.filter(agreement=agreement, kind__in=STOP_KINDS, status='SUBMITTING').first()


def requested_void(agreement):
    """Whether an administrator asked to stop this agreement (Cancel or Convert), which voids every payable invoice:
    a void is then expected, not a problem."""
    return AutopayChange.objects.filter(agreement=agreement, kind__in=STOP_KINDS).exists()


def stopped_by_admin(agreement):
    """Whether an administrator's Cancel or Convert of this agreement is applied: Stripe confirmed it stopped."""
    return AutopayChange.objects.filter(agreement=agreement, kind__in=STOP_KINDS, status='APPLIED').exists()


def _stripe_stopped(agreement):
    """Stopped by Stripe on its own and not yet decided: an administrator may still cancel it (or convert it)."""
    return (agreement.cancellation_source == 'STRIPE'
            and not AutopayChange.objects.filter(agreement=agreement, kind='CANCEL', status='APPLIED').exists())


def _void_late(gateway, agreement, installment, invoice):
    """Void an invoice Stripe finalized after the administrator's stop was applied, and record it. Returns Stripe's invoice."""
    try:
        invoice = data(gateway.v1.invoices.void_invoice(invoice['id']))
    except stripe.InvalidRequestError:
        invoice = data(gateway.v1.invoices.retrieve(invoice['id']))  # Voided or paid meanwhile: read back, never assumed.
    if invoice.get('status') == 'void':
        payments.audit('autopay.late_invoice_voided', agreement.purchase.sale, None, agreement=str(agreement.pk),
                       invoice=invoice['id'], number=invoice.get('number') or None, position=installment.position,
                       amount=plain(installment.amount))
    return invoice


def _already(agreement, kind):
    """Whether the agreement already is what ``kind`` makes it: sending the request again changes nothing."""
    if kind == 'CONVERT':
        return agreement.status == 'CONVERTED'
    return agreement.status != 'CONVERTED' and bool(agreement.cancelled_at) and not _stripe_stopped(agreement)


def stop_refusal(agreement, kind):
    """Why an administrator cannot cancel (CANCEL) or convert (CONVERT) this agreement now (a SalesError), or None."""
    if _already(agreement, kind):
        return (payments.refusal('ALREADY_CONVERTED', 'AutoPay is already converted to ordinary payment.', 409) if kind == 'CONVERT'
                else payments.refusal('ALREADY_CANCELLED', 'AutoPay is already cancelled.', 409))
    if agreement.status == 'CONVERTED':
        return payments.refusal('ALREADY_CONVERTED', 'AutoPay is already converted to ordinary payment. Its EMIs are '
                                'collected with Add Payment; it cannot be cancelled.', 409)
    return cancel_refusal(agreement)


def stop_allowed(agreement, kind):
    """Whether this agreement's state lets an administrator cancel (CANCEL) or convert (CONVERT) it now, before Stripe
    is checked. The same for every reader: who may act is checked separately (student_accounts.is_admin)."""
    return not cancelling(agreement) and stop_refusal(agreement, kind) is None


def cancel_refusal(agreement):
    """Why this agreement's AutoPay cannot be cancelled now (a SalesError to raise), or None."""
    if not agreement.initial_paid_at:
        return payments.refusal('INITIAL_NOT_VERIFIED', 'The first payment is not verified yet, so AutoPay has not started. '
                                'It can be cancelled once the first payment is confirmed.', 409)
    if agreement.status == 'COMPLETED' or not agreement.installments.filter(position__gt=0).exclude(status='PAID').exists():
        return payments.refusal('NOTHING_TO_CANCEL', 'Every installment is already paid.', 409)
    if agreement.collection_engine != ENGINE and AutopayAttempt.objects.filter(
            installment__agreement=agreement, installment__position__gt=0, status__in=LIVE_ATTEMPTS).exists():
        return payments.refusal('PAYMENT_IN_PROGRESS', 'An installment payment is still in progress. Wait for its result, '
                                'then cancel AutoPay.', 409)
    return None


def can_cancel(actor, agreement, request=None):
    """Whether this user may cancel the agreement's AutoPay now: the Hub's Cancel AutoPay action."""
    from .student_accounts import is_admin
    return bool(agreement) and is_admin(actor, request) and stop_allowed(agreement, 'CANCEL')


def _in_progress(change):
    if change.kind == 'CONVERT':
        return SalesError('CONVERT_IN_PROGRESS', 'A conversion of this AutoPay to ordinary payment is already being confirmed '
                          'with Stripe. It finishes automatically.', 409, request_id=str(change.pk))
    return SalesError('CANCEL_IN_PROGRESS', 'A cancellation of this AutoPay is already being confirmed with Stripe. '
                      'It finishes automatically.', 409, request_id=str(change.pk))


def _admin_agreement(actor, agreement_id, request):
    from .student_accounts import is_admin
    if not is_admin(actor, request):
        raise payments.refusal('FORBIDDEN', 'Only an administrator can cancel Autopay or convert it to ordinary payment.', 403)
    agreement = AutopayAgreement.objects.select_related('purchase__sale').filter(pk=agreement_id).first()
    if agreement is None:
        raise payments.refusal('NOT_FOUND', 'No such Autopay agreement.', 404)
    return agreement


def _schedules(gateway, agreement):
    """Every Stripe schedule of this agreement: each on its Customer that carries its ID, including one Django never
    recorded (a lost provisioning response), and the one it is bound to."""
    found = {}
    for row in gateway.v1.subscription_schedules.list({'customer': agreement.stripe_customer_id, 'limit': 100}).auto_paging_iter():
        row = data(row)
        if (row.get('metadata') or {}).get('autopay_id') == str(agreement.pk):
            found[row['id']] = row
    if agreement.stripe_schedule_id and agreement.stripe_schedule_id not in found:
        found[agreement.stripe_schedule_id] = data(gateway.v1.subscription_schedules.retrieve(agreement.stripe_schedule_id))
    return list(found.values())


def _subscription_ids(agreement, schedules):
    ids = [agreement.stripe_subscription_id] if agreement.stripe_subscription_id else []
    for schedule in schedules:
        for key in ('subscription', 'released_subscription'):
            value = identifier(schedule.get(key))
            if value and value not in ids:
                ids.append(value)
    return ids


def _invoices(gateway, agreement, subscription_ids, paid=False):
    """The agreement's invoices Stripe has not settled: drafts, and open or uncollectible ones a parent can still pay.
    With ``paid``, its paid invoices as well."""
    statuses = ('draft', *autopay.PAYABLE_INVOICES, *(('paid',) if paid else ()))
    rows = []
    for subscription_id in subscription_ids:
        for invoice in gateway.v1.invoices.list({'subscription': subscription_id, 'limit': 100}).auto_paging_iter():
            invoice = data(invoice)
            if (invoice.get('status') in statuses
                    and identifier(invoice.get('customer')) == agreement.stripe_customer_id):
                rows.append(invoice)
    return rows


def _processing(gateway, invoice):
    """Whether a payment of this invoice is still being processed at Stripe: it may yet succeed."""
    for row in gateway.v1.invoice_payments.list({'invoice': invoice['id'], 'status': 'open', 'limit': 100}).auto_paging_iter():
        reference = data(row).get('payment') or {}
        intent = reference.get('payment_intent') if reference.get('type') == 'payment_intent' else None
        if intent:
            intent = intent if isinstance(intent, dict) else data(gateway.v1.payment_intents.retrieve(intent))
            if intent.get('status') == 'processing':
                return True
    return False


def _invoice_row(agreement, invoice):
    """An invoice as the administrator reviews it: its installment, amount, status and payment page."""
    _subscription, meta = _invoice_context(invoice)
    installment = (agreement.installments.filter(stripe_invoice_id=invoice['id']).first()
                   or agreement.installments.filter(pk=internal_id(meta.get('installment_id')), position__gt=0).first())
    return {'id': invoice['id'], 'number': invoice.get('number') or None, 'status': invoice.get('status'),
            'amount': plain(Decimal(invoice.get('amount_due') or 0) / 100),
            'position': installment.position if installment else None,
            'hosted_invoice_url': invoice.get('hosted_invoice_url') or None}


def _pause_drafts(gateway, agreement, invoices):
    """Stop Stripe finalizing and charging any draft on its own. A subscription's draft cannot be deleted; paused, it stays put."""
    paused = []
    for invoice in invoices:
        if invoice.get('status') == 'draft':
            if invoice.get('auto_advance'):
                gateway.v1.invoices.update(invoice['id'], {'auto_advance': False})
            paused.append(_invoice_row(agreement, invoice))
    return paused


def _stop_collection(gateway, agreement, schedules):
    """Cancel each live schedule, then each subscription still live, confirming every stop with Stripe.

    Cancelling a schedule cancels its subscription; a released schedule's subscription runs on alone, so every
    subscription is read back. No final invoice and no proration. Returns Stripe's confirmed schedules and
    subscriptions, and the IDs this call cancelled.
    """
    stopped, subscriptions, cancelled = [], [], []
    for schedule in schedules:
        if schedule.get('status') not in STOPPED_SCHEDULES:
            try:
                schedule = data(gateway.v1.subscription_schedules.cancel(schedule['id'], {'invoice_now': False, 'prorate': False}))
            except stripe.InvalidRequestError:
                # Already stopped, for example by a concurrent request: confirm it, never assume.
                schedule = data(gateway.v1.subscription_schedules.retrieve(schedule['id']))
            if schedule.get('status') not in STOPPED_SCHEDULES:
                raise ValueError('Stripe did not confirm that the AutoPay schedule stopped.')
            cancelled.append(schedule['id'])
        stopped.append(schedule)
    for subscription_id in _subscription_ids(agreement, [*schedules, *stopped]):
        subscription = data(gateway.v1.subscriptions.retrieve(subscription_id))
        if identifier(subscription.get('customer')) != agreement.stripe_customer_id:
            raise ValueError('A Stripe subscription of this agreement belongs to another Customer. Nothing was cancelled on it.')
        if subscription.get('status') not in STOPPED_SUBSCRIPTIONS:
            try:
                subscription = data(gateway.v1.subscriptions.cancel(subscription_id, {'invoice_now': False, 'prorate': False}))
            except stripe.InvalidRequestError:
                subscription = data(gateway.v1.subscriptions.retrieve(subscription_id))
            if subscription.get('status') not in STOPPED_SUBSCRIPTIONS:
                raise ValueError('Stripe did not confirm that the AutoPay subscription stopped.')
            cancelled.append(subscription_id)
        subscriptions.append(subscription)
    return stopped, subscriptions, cancelled


def _stop_late_collection(agreement, remote=None):
    """Stop collection found live for an agreement whose AutoPay is cancelled or being cancelled -- a schedule
    provisioning created while the cancellation ran, say. True once Stripe confirms nothing collects; otherwise
    the agreement is flagged for review and nothing else changes."""
    from .stripe_gateway import client
    if remote and remote.get('status') in ('canceled', 'completed', 'aborted'):
        return True  # Stripe stopped this schedule, and its subscription with it.
    try:
        gateway = client()
        schedules = _schedules(gateway, agreement)
        if remote and remote['id'] not in [row['id'] for row in schedules]:
            schedules.append(remote)
        _stopped, _subscriptions, cancelled = _stop_collection(gateway, agreement, schedules)
    except (stripe.StripeError, ValueError):
        problem(agreement.pk, LATE_COLLECTION)
        return False
    if cancelled:
        payments.audit('autopay.late_collection_stopped', agreement.purchase.sale, None,
                       agreement=str(agreement.pk), stripe_ids=cancelled)
    return True


def _check_invoices(agreement, void_ids):
    """Before anything changes: no invoice payment is in flight, and the invoices confirmed for voiding are exactly
    the ones a parent can still pay on this agreement -- every one is voided, none is left payable."""
    from .stripe_gateway import client
    try:
        gateway = client()
        invoices = _invoices(gateway, agreement, _subscription_ids(agreement, _schedules(gateway, agreement)))
        payable = [row for row in invoices if row.get('status') in autopay.PAYABLE_INVOICES]
        busy = any(_processing(gateway, row) for row in payable)
    except stripe.StripeError as exc:
        raise payments.refusal('STRIPE_UNAVAILABLE', 'Stripe could not be reached to check open invoices. Nothing changed; try again.', 503) from exc
    if busy:
        raise payments.refusal('PAYMENT_PROCESSING', 'Stripe is still processing a payment of an open invoice. Wait for its '
                               'result, then try again.', 409)
    if set(void_ids) != {row['id'] for row in payable}:
        raise SalesError('OPEN_INVOICES_CHANGED', 'The open invoices changed since you reviewed them. Review them again: every '
                         'open invoice is voided.', 409, open_invoices=[_invoice_row(agreement, row) for row in payable])


def _snapshot(agreement):
    """The agreement and its unpaid installments as they stood when cancellation was requested."""
    return {'status': agreement.status, 'setup_status': agreement.setup_status, 'billing_status': agreement.billing_status,
            'billing_issue_scope': agreement.billing_issue_scope, 'collection_engine': agreement.collection_engine,
            'stripe_schedule_id': agreement.stripe_schedule_id, 'stripe_schedule_status': agreement.stripe_schedule_status,
            'stripe_subscription_id': agreement.stripe_subscription_id,
            'stripe_subscription_status': agreement.stripe_subscription_status,
            'unpaid_installments': [{'id': str(row.pk), 'position': row.position, 'amount': plain(row.amount),
                                     'classes': plain(row.classes), 'due_at': row.due_at.isoformat(), 'status': row.status,
                                     'stripe_invoice_id': row.stripe_invoice_id, 'stripe_invoice_status': row.stripe_invoice_status}
                                    for row in agreement.installments.filter(position__gt=0).exclude(status='PAID')]}


def cancel_preview(actor, agreement_id, request=None, kind='CANCEL'):
    """What cancelling (or, kind CONVERT, converting to ordinary payment) would do, read from Django and Stripe without
    changing either: the confirmation dialog's facts, with every open invoice that will be voided."""
    from .stripe_gateway import client
    agreement = _admin_agreement(actor, agreement_id, request)
    unpaid = list(agreement.installments.filter(position__gt=0).exclude(status='PAID'))
    change = cancelling(agreement)
    refusal = stop_refusal(agreement, kind)
    if change and not _already(agreement, kind):
        refusal = _in_progress(change)
    allowed = 'can_convert' if kind == 'CONVERT' else 'can_cancel'
    result = {
        'agreement_id': str(agreement.pk), 'kind': kind, 'status': agreement.status, 'collection_engine': agreement.collection_engine,
        'billing_timezone': agreement.billing_timezone,
        'unpaid_installments': [{'id': str(row.pk), 'position': row.position, 'amount': plain(row.amount),
                                 'classes': plain(row.classes), 'due_at': row.due_at.isoformat(), 'status': row.status,
                                 'stripe_invoice_status': row.stripe_invoice_status or None} for row in unpaid],
        'unpaid_count': len(unpaid), 'outstanding_amount': plain(sum((row.amount for row in unpaid), Decimal(0))),
        allowed: refusal is None, 'refusal': {'error': refusal.code, 'message': refusal.message} if refusal else None,
        'in_progress': autopay.change_data(change), 'stripe': None,
    }
    if refusal is None and agreement.collection_engine == ENGINE:
        try:
            gateway = client()
            schedules = _schedules(gateway, agreement)
            subscription_ids = _subscription_ids(agreement, schedules)
            subscriptions = [data(gateway.v1.subscriptions.retrieve(value)) for value in subscription_ids]
            invoices = _invoices(gateway, agreement, subscription_ids)
            payable = [{**_invoice_row(agreement, row), 'processing': _processing(gateway, row)}
                       for row in invoices if row.get('status') in autopay.PAYABLE_INVOICES]
        except stripe.StripeError as exc:
            raise payments.refusal('STRIPE_UNAVAILABLE', 'Stripe could not be reached to check this AutoPay. Nothing changed; try again.', 503) from exc
        result['stripe'] = {
            'schedules': [{'id': row['id'], 'status': row.get('status')} for row in schedules],
            'subscriptions': [{'id': row['id'], 'status': row.get('status')} for row in subscriptions],
            'open_invoices': payable,
            'draft_invoices': [_invoice_row(agreement, row) for row in invoices if row.get('status') == 'draft'],
        }
        if any(row['processing'] for row in payable):
            result[allowed] = False
            result['refusal'] = {'error': 'PAYMENT_PROCESSING', 'message': 'Stripe is still processing a payment of an open '
                                 'invoice. Wait for its result, then try again.'}
    return result


def convert_preview(actor, agreement_id, request=None):
    """What converting to ordinary payment would do: cancel_preview's facts for a conversion."""
    return cancel_preview(actor, agreement_id, request, kind='CONVERT')


def _done_or_refused(agreement, kind):
    """True when the agreement already is what ``kind`` makes it (repeating the request is safe); raises when it cannot
    be changed now. The caller holds the agreement lock."""
    change = cancelling(agreement)
    if change:
        raise _in_progress(change)
    if _already(agreement, kind):
        return True
    refusal = stop_refusal(agreement, kind)
    if refusal:
        raise refusal
    return False


def cancel_agreement(actor, agreement_id, values, request=None, kind='CANCEL'):
    """Administrator cancellation, or (kind CONVERT) conversion to ordinary payment, on their own decision or the parent's request.

    The request is recorded first (an AutopayChange). Stripe is then asked to stop every schedule and subscription
    of the agreement, to pause draft invoices and to void every open one: the administrator confirms them all, as
    reviewed. Django records the change only once Stripe confirms it; until then it stays open and is finished
    by the same request sent again, by Stripe's own "stopped" event or by the background job. Installments are
    never changed by it, except that an invoice voided here is shown as void.
    """
    agreement = _admin_agreement(actor, agreement_id, request)
    what = 'conversion' if kind == 'CONVERT' else 'cancellation'
    reason = ' '.join((values.get('reason') or '').split())
    source = values.get('source') or 'ADMIN'
    if len(reason) < 10:
        raise payments.refusal('REASON_REQUIRED', f'Explain the {what} (at least 10 characters).')
    if source not in ('ADMIN', 'PARENT_REQUEST'):
        raise payments.refusal('INVALID_SOURCE', f'Choose who asked for the {what}.')
    request_id = values.get('request_id') or uuid.uuid4()
    void_ids = sorted({str(value) for value in values.get('void_invoice_ids') or []})
    previous = AutopayChange.objects.filter(pk=request_id).first()
    if previous:
        if (previous.agreement_id != agreement.pk or previous.kind != kind or previous.reason != reason
                or previous.source != source or sorted(previous.void_invoice_ids) != void_ids):
            raise payments.refusal('IDEMPOTENCY_CONFLICT', 'That request ID was already used for a different change.', 409)
        if previous.status == 'SUBMITTING':
            return carry_out(previous.pk, 'RETRY', request)
        agreement.refresh_from_db()
        return agreement
    initial = agreement.installments.get(position=0)
    with transaction.atomic():
        agreement, _ = autopay.lock_installment(initial.pk)
        if _done_or_refused(agreement, kind):
            return agreement
    # Read-only checks at Stripe before anything is recorded or changed.
    if agreement.collection_engine == ENGINE:
        _check_invoices(agreement, void_ids)
    elif void_ids:
        raise SalesError('OPEN_INVOICES_CHANGED', 'This AutoPay has no Stripe invoices to void.', 409, open_invoices=[])
    with transaction.atomic():
        agreement, _ = autopay.lock_installment(initial.pk)
        if _done_or_refused(agreement, kind):
            return agreement
        snapshot = _snapshot(agreement)
        change = AutopayChange.objects.create(id=request_id, agreement=agreement, kind=kind, requested_by=actor,
                                              source=source, reason=reason, void_invoice_ids=void_ids, previous_state=snapshot)
        payments.audit('autopay.convert_requested' if kind == 'CONVERT' else 'autopay.cancel_requested', agreement.purchase.sale,
                       actor, request, agreement=str(agreement.pk),
                       change=str(change.pk), source=source, reason=reason, void_invoices=void_ids,
                       unpaid_installments=len(snapshot['unpaid_installments']),
                       outstanding_amount=plain(sum((Decimal(row['amount']) for row in snapshot['unpaid_installments']), Decimal(0))))
    return carry_out(change.pk, 'REQUEST', request)


def convert_agreement(actor, agreement_id, values, request=None):
    """Administrator conversion to ordinary payment: cancel_agreement's steps, then Add Payment for the unpaid EMIs."""
    return cancel_agreement(actor, agreement_id, values, request, kind='CONVERT')


def carry_out(change_id, via='BACKGROUND', request=None):
    """Do at Stripe what an open cancellation or conversion asks, confirm each step, then record it. Safe to repeat at any point."""
    from .stripe_gateway import client
    change = AutopayChange.objects.select_related('agreement__purchase__sale').get(pk=change_id)
    agreement = change.agreement
    if change.status != 'SUBMITTING':
        return agreement
    # Nothing is left open: every payable invoice is voided (left_open stays empty, kept for the change's history).
    outcome = {'via': via, 'schedules': [], 'subscriptions': [], 'paused_drafts': [], 'voided': [], 'already_paid': [],
               'left_open': []}
    if agreement.collection_engine == ENGINE:
        try:
            gateway = client()
            schedules = _schedules(gateway, agreement)
            # Drafts first: a paused draft is never finalized or charged on its own.
            _pause_drafts(gateway, agreement, _invoices(gateway, agreement, _subscription_ids(agreement, schedules)))
            schedules, subscriptions, _cancelled = _stop_collection(gateway, agreement, schedules)
            outcome['schedules'] = [{'id': row['id'], 'status': row.get('status')} for row in schedules]
            outcome['subscriptions'] = [{'id': row['id'], 'status': row.get('status')} for row in subscriptions]
            invoices = _invoices(gateway, agreement, [row['id'] for row in subscriptions], paid=True)
            outcome['paused_drafts'] = _pause_drafts(gateway, agreement, invoices)
            payable = {row['id']: row for row in invoices if row.get('status') in autopay.PAYABLE_INVOICES}
            # The invoices the administrator confirmed, and any that became payable since: every one is voided.
            for invoice_id in sorted({*change.void_invoice_ids, *payable}):
                # One voided by an earlier try of this change is no longer open: read back, never voided twice.
                invoice = payable.get(invoice_id) or data(gateway.v1.invoices.retrieve(invoice_id))
                if identifier(invoice.get('customer')) != agreement.stripe_customer_id:
                    raise ValueError('An invoice to void belongs to another Customer. Nothing was voided.')
                if invoice.get('status') in autopay.PAYABLE_INVOICES:
                    try:
                        invoice = data(gateway.v1.invoices.void_invoice(invoice_id))
                    except stripe.InvalidRequestError:
                        invoice = data(gateway.v1.invoices.retrieve(invoice_id))
                if invoice.get('status') == 'void':
                    outcome['voided'].append(_invoice_row(agreement, invoice))
                elif invoice.get('status') == 'paid':
                    outcome['already_paid'].append(_invoice_row(agreement, invoice))  # Credited by its own webhook.
                else:
                    raise ValueError(f'Stripe did not confirm that invoice {invoice.get("number") or invoice_id} was voided.')
            # Paid at Stripe before this stop, but not credited in Django yet (its event is late): held from Add Payment,
            # as one paid while voiding is, until its own event credits it. Its EMI is never collected a second time.
            held = {row['id'] for row in outcome['already_paid']}
            for invoice in invoices:
                if invoice.get('status') == 'paid' and invoice['id'] not in held:
                    row = _invoice_row(agreement, invoice)
                    if row['position'] and agreement.installments.filter(position=row['position']).exclude(status='PAID').exists():
                        outcome['already_paid'].append(row)
        except (stripe.StripeError, ValueError) as exc:
            what = 'conversion' if change.kind == 'CONVERT' else 'cancellation'
            note = str(exc) if isinstance(exc, ValueError) else f'Stripe did not respond; the {what} will be retried.'
            AutopayChange.objects.filter(pk=change.pk, status='SUBMITTING').update(message=note[:255])
            raise payments.refusal('STRIPE_UNAVAILABLE', f'Stripe has not confirmed the {what} yet. It stays in progress and '
                                   'is retried automatically; you can also try again.', 503) from exc
    return _apply(change.pk, outcome, request)


def _mirror_void(agreement, invoice_id):
    """Show a voided invoice on its installment, as its own webhook will: VOID, its pending payment failed."""
    installment = agreement.installments.select_related('payment').filter(stripe_invoice_id=invoice_id).exclude(status='PAID').first()
    if installment is None:
        return  # Not recorded yet: its invoice.voided event records it.
    installment.stripe_invoice_status, installment.status = 'void', 'VOID'
    installment.save(update_fields=['stripe_invoice_status', 'status'])
    if installment.payment_id and installment.payment.status != 'SUCCEEDED':
        installment.payment.status = 'FAILED'
        installment.payment.save(update_fields=['status'])


@transaction.atomic
def _apply(change_id, outcome, request=None):
    """Record a cancellation or conversion Stripe confirmed: the agreement is CANCELLED or CONVERTED as the administrator
    decided, voided invoices are shown on their installments, and the change becomes history."""
    change = AutopayChange.objects.get(pk=change_id)
    agreement, _ = autopay.lock_installment(change.agreement.installments.get(position=0).pk)
    change = AutopayChange.objects.select_for_update().select_related('requested_by').get(pk=change_id)
    if change.status != 'SUBMITTING':
        return agreement
    fields = ['status']
    agreement.status = 'CONVERTED' if change.kind == 'CONVERT' else 'CANCELLED'
    if not agreement.cancelled_at:
        agreement.cancelled_at, agreement.cancelled_by = timezone.now(), change.requested_by
        agreement.cancellation_reason, agreement.cancellation_source = change.reason, change.source
        fields += ['cancelled_at', 'cancelled_by', 'cancellation_reason', 'cancellation_source']
    elif (agreement.cancellation_source == 'STRIPE' and agreement.billing_status == 'REQUIRES_REVIEW'
          and agreement.billing_issue_scope == 'RECONCILIATION' and agreement.billing_message in (STOPPED_IN_STRIPE, SUBSCRIPTION_STOPPED)):
        # Stripe stopped collection on its own and the agreement was flagged for the administrator's decision: this is it.
        agreement.billing_status, agreement.billing_message, agreement.billing_issue_scope = 'PROVISIONED', '', ''
        fields += ['billing_status', 'billing_message', 'billing_issue_scope']
    if (agreement.billing_status == 'REQUIRES_REVIEW' and agreement.billing_issue_scope == 'RECONCILIATION'
            and agreement.billing_message == INVOICE_UNCOLLECTIBLE):
        # Flagged because Stripe marked an EMI's invoice uncollectible: this cancellation or conversion is the decision
        # on it. That invoice was voided with it, or found paid at Stripe and held until its own event credits it
        # (carry_out applies nothing until every payable invoice is one or the other). Any other review stays.
        agreement.billing_status, agreement.billing_message, agreement.billing_issue_scope = 'PROVISIONED', '', ''
        fields += ['billing_status', 'billing_message', 'billing_issue_scope']
    for key, field in (('schedules', 'stripe_schedule'), ('subscriptions', 'stripe_subscription')):
        row = next((row for row in outcome[key] if row['id'] == getattr(agreement, f'{field}_id')), None)
        if row:
            setattr(agreement, f'{field}_status', row['status'] or '')
            fields.append(f'{field}_status')
    agreement.save(update_fields=fields)
    for row in outcome['voided']:
        _mirror_void(agreement, row['id'])
    change.status, change.completed_at, change.result, change.message = 'APPLIED', timezone.now(), outcome, ''
    change.save(update_fields=['status', 'completed_at', 'result', 'message'])
    sale, actor = agreement.purchase.sale, change.requested_by
    payments.audit('autopay.converted' if change.kind == 'CONVERT' else 'autopay.cancelled', sale, actor, request,
                   changes={'status': {'old': change.previous_state.get('status'), 'new': agreement.status}},
                   agreement=str(agreement.pk), change=str(change.pk), source=change.source, reason=change.reason,
                   completed_via=outcome['via'], unpaid_installments=len(change.previous_state.get('unpaid_installments', [])),
                   schedules=outcome['schedules'], subscriptions=outcome['subscriptions'],
                   paused_drafts=[row['id'] for row in outcome['paused_drafts']],
                   left_open=[row['id'] for row in outcome['left_open']], already_paid=[row['id'] for row in outcome['already_paid']])
    for row in outcome['voided']:
        payments.audit('autopay.invoice_voided', sale, actor, request, agreement=str(agreement.pk), change=str(change.pk),
                       invoice=row['id'], number=row['number'], amount=row['amount'], position=row['position'])
    return agreement


def resume_cancellations(now=None):
    """Finish cancellations and conversions Stripe did not confirm at the time (the background job). Never starts one."""
    cutoff = (now or timezone.now()) - timedelta(minutes=5)
    for change_id in list(AutopayChange.objects.filter(kind__in=STOP_KINDS, status='SUBMITTING', created_at__lt=cutoff)
                          .values_list('pk', flat=True)):
        try:
            carry_out(change_id)
        except Exception:
            logger.warning('AutoPay change %s is not confirmed by Stripe yet', change_id, exc_info=True)
