"""Compare Stripe money movements with the Django ledger for a recent window.

An invoice Django already links to an installment must also have the same
outcome in both: paid, void or uncollectible at Stripe exactly when Django
records it so (a missed webhook leaves Django behind). An EMI paid with Add
Payment after conversion expects its invoice void, or a draft never finalized.

Stripe access is GET-only: the HTTP client refuses every other method, so this
command cannot create, change or cancel anything in Stripe. Without
--record-review it writes nothing to the database either.
"""
import time

import stripe
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sales import review
from sales.additional_hours_stripe import METADATA_KEY
from sales.allocation_models import AdditionalHoursCheckout
from sales.autopay_models import AutopayAttempt, AutopayInstallment
from sales.ledger_models import Dispute, Refund, ReviewKind
from sales.payment_models import Payment, StripeCheckoutOperation


class GetOnlyClient(stripe.RequestsClient):
    def _request_internal(self, method, url, headers, post_data, is_streaming):
        if method.lower() != 'get':
            raise RuntimeError(f'Reconciliation is read-only; refused {method.upper()}.')
        return super()._request_internal(method, url, headers, post_data, is_streaming)


# A Stripe invoice outcome and the installment status that records it.
SETTLED = {'paid': 'PAID', 'void': 'VOID', 'uncollectible': 'UNCOLLECTIBLE'}


def data(value):
    return value if isinstance(value, dict) else value.to_dict()


def matches_hours_terms(remote, amount, local, livemode):
    return (remote.get('livemode') is livemode
            and (remote.get('currency') or '').upper() == local.currency
            and amount == local.amount * 100)


def hours_session_mismatch(session, checkout):
    if not matches_hours_terms(session, session.get('amount_total'), checkout, checkout.livemode):
        return 'Additional Hours Checkout amount, currency or environment differs from Django.'
    receipt = getattr(checkout, 'payment', None)
    if session.get('payment_status') == 'paid':
        if receipt is None:
            return 'Paid Additional Hours Checkout has no Django payment receipt.'
        if session.get('payment_intent') != receipt.stripe_payment_intent_id:
            return 'Additional Hours Checkout PaymentIntent differs from its Django payment receipt.'
    elif receipt is not None:
        return 'Additional Hours Checkout has a Django payment receipt but Stripe reports it unpaid.'
    return None


class Command(BaseCommand):
    help = ('Report Stripe payments, invoices, refunds and disputes that the Django ledger does not account for, '
            'or records with a different outcome.')

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=30)
        parser.add_argument('--record-review', action='store_true', help='Queue unmatched objects for Admin review.')

    def handle(self, *args, **options):
        from sales.payments import stripe_configured
        if not stripe_configured():
            raise CommandError('Stripe is not configured for this environment.')
        gateway = stripe.StripeClient(settings.STRIPE_SECRET_KEY, http_client=GetOnlyClient(timeout=30), max_network_retries=2)
        since = {'gte': int(time.time()) - options['days'] * 86400}

        def every(resource, params):
            return [data(row) for row in resource.list({'limit': 100, 'created': since, **params}).auto_paging_iter()]

        known_sessions = (set(Payment.objects.exclude(stripe_checkout_id=None).values_list('stripe_checkout_id', flat=True))
                          | set(StripeCheckoutOperation.objects.exclude(stripe_checkout_id=None).values_list('stripe_checkout_id', flat=True))
                          | set(AutopayAttempt.objects.exclude(stripe_checkout_id=None).values_list('stripe_checkout_id', flat=True)))
        known_intents = set(Payment.objects.exclude(stripe_payment_intent=None).values_list('stripe_payment_intent', flat=True))
        linked_installments = {row.stripe_invoice_id: row for row in AutopayInstallment.objects.exclude(stripe_invoice_id=None)}
        # EMIs paid with Add Payment after conversion: their invoice was voided then (or stayed a paused draft).
        paid_ordinarily = set(Payment.objects.filter(emi__isnull=False, status='SUCCEEDED').values_list('emi_id', flat=True))
        known_refunds = set(Refund.objects.values_list('stripe_refund_id', flat=True))
        known_disputes = set(Dispute.objects.values_list('stripe_dispute_id', flat=True))
        livemode = settings.STRIPE_LIVE_MODE
        hours_attempts = list(AdditionalHoursCheckout.objects.filter(livemode=livemode).select_related('payment'))
        hours_checkouts = {row.stripe_checkout_id: row for row in hours_attempts if row.stripe_checkout_id}
        hours_attempt_ids = {str(row.pk) for row in hours_attempts}
        # Voided receipts still identify the Stripe transaction that took the payment.
        hours_receipts = {row.payment.stripe_payment_intent_id: row.payment for row in hours_checkouts.values()
                          if hasattr(row, 'payment')}

        findings = []
        seen_sessions = set()
        for session in every(gateway.v1.checkout.sessions, {'status': 'complete'}):
            if session.get('livemode') is livemode:
                seen_sessions.add(session['id'])
            if session['id'] in known_sessions:
                continue
            hours_checkout = hours_checkouts.get(session['id'])
            if hours_checkout is not None:
                mismatch = hours_session_mismatch(session, hours_checkout)
                if mismatch:
                    findings.append((ReviewKind.INCONSISTENT, session, mismatch))
            elif (session.get('livemode') is livemode and session.get('payment_status') == 'paid'
                  and (session.get('metadata') or {}).get(METADATA_KEY) in hours_attempt_ids):
                # Metadata can explain a missing binding, but it cannot establish a match.
                findings.append((ReviewKind.INCONSISTENT, session,
                                 'Paid Additional Hours Session does not match a bound Django Checkout.'))
            else:
                findings.append((review.checkout_kind(session), session, 'Completed Checkout not in the Django ledger.'))
        for invoice in every(gateway.v1.invoices, {}):
            installment = linked_installments.get(invoice['id'])
            if installment is None:
                if invoice.get('status') == 'paid' and invoice.get('amount_paid'):
                    findings.append((ReviewKind.UNMATCHED_INVOICE, invoice, 'Paid invoice not linked to a Django installment.'))
            elif installment.pk in paid_ordinarily:
                if invoice.get('status') not in ('void', 'draft'):
                    findings.append((ReviewKind.INCONSISTENT, invoice, f'Stripe invoice is {invoice.get("status")}; Django records '
                                     f'installment {installment.position} paid with Add Payment. Nothing was credited or changed.'))
            elif SETTLED.get(invoice.get('status')) != (installment.status if installment.status in SETTLED.values() else None):
                findings.append((ReviewKind.INCONSISTENT, invoice, f'Stripe invoice is {invoice.get("status")}; Django records '
                                 f'installment {installment.position} as {installment.status}. Nothing was credited or changed.'))
        seen_intents = set()
        for intent in every(gateway.v1.payment_intents, {}):
            if intent.get('livemode') is livemode:
                seen_intents.add(intent['id'])
            if intent['id'] in known_intents:
                continue
            receipt = hours_receipts.get(intent['id'])
            if receipt is not None:
                if intent.get('status') != 'succeeded':
                    findings.append((ReviewKind.INCONSISTENT, intent,
                                     'Additional Hours has a Django payment receipt but Stripe reports its PaymentIntent '
                                     f'as {intent.get("status") or "unknown"}.'))
                elif not matches_hours_terms(intent, intent.get('amount_received'), receipt, livemode):
                    findings.append((ReviewKind.INCONSISTENT, intent,
                                     'Additional Hours PaymentIntent amount, currency or environment differs from its Django receipt.'))
                continue
            if intent.get('status') != 'succeeded':
                continue
            paid_invoices = [row for row in gateway.v1.invoice_payments.list(
                {'payment': {'type': 'payment_intent', 'payment_intent': intent['id']}, 'limit': 10}).auto_paging_iter()]
            if not paid_invoices:
                findings.append((ReviewKind.UNMATCHED_PAYMENT, intent, 'Succeeded payment with no Django payment or invoice.'))
        for refund in every(gateway.v1.refunds, {}):
            if refund['id'] not in known_refunds:
                findings.append((ReviewKind.UNMATCHED_REFUND, refund, 'Refund not recorded in Django.'))
        for dispute in every(gateway.v1.disputes, {}):
            if dispute['id'] not in known_disputes:
                findings.append((ReviewKind.UNMATCHED_DISPUTE, dispute, 'Dispute not recorded in Django.'))

        missing = [payment for payment in Payment.objects.filter(method='STRIPE', status='SUCCEEDED')
                   .exclude(stripe_payment_intent=None).order_by('-verified_at')[:200]
                   if not self._exists(gateway.v1.payment_intents, payment.stripe_payment_intent)]

        missing_hours = []
        for checkout in list(hours_checkouts.values())[:200]:
            # The Checkout retains the same references as its receipt, including after a void.
            for resource, stripe_id, seen in (
                (gateway.v1.checkout.sessions, checkout.stripe_checkout_id, seen_sessions),
                (gateway.v1.payment_intents, checkout.stripe_payment_intent_id, seen_intents),
            ):
                if stripe_id and stripe_id not in seen and not self._exists(resource, stripe_id, livemode=livemode):
                    missing_hours.append((checkout.pk, stripe_id))

        self.stdout.write(f"Stripe {'live' if livemode else 'test'} mode, last {options['days']} days.")
        for kind, obj, summary in findings:
            label = 'MISMATCH' if kind == ReviewKind.INCONSISTENT else 'UNMATCHED'
            self.stdout.write(f'{label} {kind}: {obj["id"]} · {summary}')
        for payment in missing:
            self.stdout.write(self.style.ERROR(f'MISSING AT STRIPE: Django payment {payment.pk} references {payment.stripe_payment_intent}.'))
        for checkout_id, stripe_id in missing_hours:
            self.stdout.write(self.style.ERROR(f'MISSING AT STRIPE: Django Additional Hours Checkout {checkout_id} references {stripe_id}.'))
        if options['record_review']:
            queued = sum(1 for kind, obj, summary in findings if review.record(kind, obj, None, summary, source='RECONCILIATION'))
            self.stdout.write(f'Queued {queued} new review item(s).')
        if not findings and not missing and not missing_hours:
            self.stdout.write(self.style.SUCCESS('Stripe and the Django ledger agree for this window.'))

    def _exists(self, resource, stripe_id, *, livemode=None):
        try:
            remote = resource.retrieve(stripe_id)
            return livemode is None or data(remote).get('livemode') is livemode
        except stripe.InvalidRequestError as exc:
            if exc.code == 'resource_missing':
                return False
            raise
