"""Convert to Ordinary Payment, and Add Payment on a converted AutoPay's EMIs.

Converting stops automatic collection for good, as cancelling does, voids every invoice a parent could still pay
at Stripe, and leaves the agreement CONVERTED (final). Each unpaid EMI is then collected with an ordinary payment --
a one-time Stripe link or a direct receipt -- earliest first, one at a time, for exactly its own amount and classes.
A payment Stripe takes for an EMI already paid is never credited: it is an issue filed against the agreement, beside
its status, until an administrator resolves it with a note.

Stripe transport is mocked (fixtures from tests_billing and tests_autopay_cancel); nothing reaches Stripe.
"""
import uuid
from datetime import timedelta
from decimal import Decimal as D
from importlib import import_module
from unittest import mock

import stripe
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from activity.models import ActivityLog
from students.models import Student
from . import (autopay, autopay_stripe, billing, review, tests_autopay as autopay_helpers, tests_autopay_cancel as cancel_helpers,
               tests_billing as billing_helpers, tests_payments as payment_helpers)
from .autopay_models import AutopayAgreement, AutopayChange
from .ledger_models import StripeReviewItem
from .payment_models import Payment, StripeEvent
from .tests_billing import page
from .tests_lifecycle import account
from .tests_quotes import QuoteTestCase

REASON = 'Parent asked to pay the remaining EMIs by bank transfer.'
PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 20
CANCEL_HELPERS = ('cancel', 'review', 'stripe_stops', 'terms', 'subscription_event', 'logged')
STARTS_OPEN = 'an AutoPay change starts open, after the first payment is verified, on an agreement it can still change'
EMI_MATCH = 'an EMI payment must match its own EMI of an AutoPay converted to ordinary payment'
PAID_ONCE = 'an EMI is paid once: by AutoPay or by one ordinary payment'
SETTLES = 'only a verified received payment can settle an installment'
IMMUTABLE = 'payment allocation, receipt and bound provider origin are immutable'
# The review an EMI invoice voided in Stripe raises (sales.billing), word for word: reviews raised before uncollectible
# invoices had their own text carry it too. Neither Cancel AutoPay nor Convert to Ordinary Payment clears it.
VOIDED_IN_STRIPE = 'An installment invoice is void or uncollectible. Its unpaid allocation remains visible for Admin review.'


@override_settings(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only',
    STRIPE_PUBLISHABLE_KEY='pk_test_unit_only', STRIPE_LIVE_MODE=False,
    AUTOPAY_TERMS_URL='https://eduport.test/autopay-terms', SALES_BILLING_TIMEZONE='Asia/Dubai',
    LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])
class AutopayConversionTests(QuoteTestCase, APITestCase):
    """The Billing fixtures: AED 500 for 10 classes, a first payment of 2 classes, then EMIs of 150, 150 and 100
    (3, 3 and 2 classes). The client starts as the selling BDE."""
    locals().update({name: getattr(billing_helpers.BillingTests, name) for name in (*cancel_helpers.HELPERS, 'reconcile')})
    locals().update({name: getattr(cancel_helpers.AutopayCancellationTests, name) for name in CANCEL_HELPERS})

    def convert(self, agreement, gateway, client=None, **data):
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            return (client or self.client).post(f'/api/sales/autopay/{agreement.pk}/convert/', data, format='json')

    def convert_review(self, agreement, gateway, client=None):
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            return (client or self.client).get(f'/api/sales/autopay/{agreement.pk}/convert/')

    def converted(self):
        """A provisioned Billing agreement with nothing open at Stripe, converted by the administrator."""
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        response = self.convert(agreement, gateway, reason=REASON)
        self.assertEqual(response.status_code, 200, response.content)
        agreement.refresh_from_db()
        self.assertEqual(agreement.status, 'CONVERTED')
        return agreement, gateway, subscription

    def emis(self, agreement):
        return list(agreement.installments.filter(position__gt=0).order_by('position'))

    def user_client(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def assign_mentor(self):
        mentor = account('emi_mentor', 'MENTOR')
        Student.objects.update(mentor=mentor)
        return mentor

    def payments_url(self, agreement):
        return f'/api/sales/purchases/{agreement.purchase.sale_id}/payments/'

    def link(self, agreement, gateway, emi, client=None, request_id=None):
        """Add Payment by a one-time Stripe link for ``emi``."""
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            return (client or self.client).post(self.payments_url(agreement), {
                'request_id': str(request_id or uuid.uuid4()), 'installment_id': str(emi.pk)}, format='json')

    def receipt(self, agreement, emi, client=None, **extra):
        """Add Payment by a direct receipt for ``emi``: its whole amount, confirmed, with its proof."""
        body = {'request_id': str(uuid.uuid4()), 'installment_id': str(emi.pk), 'method': 'TRANSFER',
                'amount': str(int(emi.amount)), 'received_confirmed': True, 'transaction_reference': f'UTR-EMI-{emi.position}',
                'proof': SimpleUploadedFile('receipt.png', PNG, content_type='image/png'), **extra}
        body = {key: value for key, value in body.items() if value is not None}
        return (client or self.client).post(self.payments_url(agreement), body, format='multipart')

    def finance(self, client=None):
        response = (client or self.client).get(f'/api/sales/students/{Student.objects.get().pk}/finance/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def brief(self, client=None):
        return self.finance(client)['autopay'][0]

    def checkout_paid(self, gateway, payment, status=200):
        """Stripe's verified event for a paid Add Payment link. An event Django refuses to credit is answered 400
        (REJECTED), as every refused Stripe event is."""
        event = payment_helpers.InitialPaymentTests.event(self, payment)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(event).status_code, status)
        return event

    def invoice_paid_refused(self, agreement, gateway, row):
        """Stripe reports ``row``'s invoice paid and Django refuses to credit it: answered 400, recorded REJECTED."""
        invoice = {**self.invoice(agreement, row, 'paid'), 'object': 'invoice', 'amount_paid': int(row.amount) * 100}
        gateway.v1.invoices.retrieve.return_value = invoice
        event = {'id': f'evt_{uuid.uuid4().hex}', 'livemode': False, 'type': 'invoice.paid', 'data': {'object': invoice}}
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            response = self.webhook(event)
        self.assertEqual((response.status_code, response.json()), (400, {'outcome': 'REJECTED'}))
        return event

    def emi_payment(self, agreement, emi, **extra):
        """An ordinary payment row for ``emi`` written straight to the database, past every service check."""
        return Payment.objects.create(**{
            'request_id': uuid.uuid4(), 'sale': agreement.purchase.sale, 'purchase': agreement.purchase, 'purpose': 'TUITION',
            'method': 'STRIPE', 'collection_mode': agreement.purchase.collection_mode, 'amount': emi.amount, 'classes': emi.classes,
            'recorded_by': self.admin, 'emi': emi, **extra})

    def checked_now(self):
        """Run the checks a commit would (the test's transaction never commits), then defer them again."""
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            cursor.execute('SET CONSTRAINTS ALL DEFERRED')

    def refused(self, action, message):
        with self.assertRaisesMessage(DatabaseError, message), transaction.atomic():
            action()

    def filed(self, event):
        """The one review item filed for a refused event's Stripe object: its kind, event, agreement, summary and status."""
        [item] = StripeReviewItem.objects.filter(object_id=event['data']['object']['id'])
        return item.kind, item.event_id, item.agreement_id, item.summary, item.status

    def invoice_paid_twice(self):
        """EMI 1, paid with Add Payment once AutoPay was converted, then also reported paid on its old Stripe invoice."""
        agreement, gateway, subscription = self.provisioned()
        first = self.emis(agreement)[0]
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        open_invoice = self.invoice(agreement, first, 'open')
        gateway.v1.invoices.list.return_value = page([open_invoice])
        gateway.v1.invoices.void_invoice.return_value = {**open_invoice, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.convert(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1']).status_code, 200)
        self.assertEqual(self.receipt(agreement, first).status_code, 201)
        return agreement, gateway, first, self.invoice_paid_refused(agreement, gateway, first)

    def resolve(self, item, client=None, **data):
        """Mark an issue resolved, as Finance does: the review queue's dismissal, with the administrator's note."""
        return (client or self.client).post(f'/api/sales/stripe-review/{item.pk}/resolve/', {'action': 'DISMISS', **data}, format='json')

    def ledger(self, agreement):
        """What resolving an issue leaves as it is: the EMIs, every payment, the classes, the agreement and the balance."""
        agreement.refresh_from_db()
        return ([(row.status, row.paid_at, row.payment_id) for row in agreement.installments.order_by('position')],
                sorted((str(row.pk), row.status, row.amount, row.classes, row.failure_code) for row in Payment.objects.all()),
                Student.objects.get().total_class_quota, (agreement.status, agreement.billing_status, agreement.billing_message),
                self.finance()['summary'])

    # --- Convert to Ordinary Payment -------------------------------------------------------------------------------

    def test_converting_stops_stripe_voids_every_open_invoice_and_opens_add_payment(self):
        agreement, gateway, subscription = self.provisioned()
        first = agreement.installments.get(position=1)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        open_invoice = self.invoice(agreement, first, 'open')
        gateway.v1.invoices.list.return_value = page([open_invoice])
        gateway.v1.invoices.void_invoice.return_value = {**open_invoice, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        before = self.terms(agreement)
        self.client.force_authenticate(self.admin)
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['kind'], facts['can_convert'], facts['refusal'], facts['unpaid_count'], facts['outstanding_amount']),
                         ('CONVERT', True, None, 3, '400'))
        self.assertNotIn('can_cancel', facts)
        self.assertEqual([row['id'] for row in facts['stripe']['open_invoices']], ['in_native_1'])
        gateway.v1.subscription_schedules.cancel.assert_not_called()  # Reading changes nothing.
        response = self.convert(agreement, gateway, reason=REASON, source='PARENT_REQUEST', void_invoice_ids=['in_native_1'])
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.subscription_schedules.cancel.assert_called_once_with('sub_sched_native', {'invoice_now': False, 'prorate': False})
        gateway.v1.invoices.void_invoice.assert_called_once_with('in_native_1')
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_by, agreement.cancellation_source, agreement.cancellation_reason),
                         ('CONVERTED', self.admin, 'PARENT_REQUEST', REASON))
        self.assertEqual((agreement.stripe_schedule_status, agreement.stripe_subscription_status), ('canceled', 'canceled'))
        # Every EMI keeps its amount, classes and date; the voided invoice shows on its EMI; nothing credited or removed.
        after = self.terms(agreement)
        self.assertEqual([row[2:5] for row in after], [row[2:5] for row in before])
        self.assertEqual([row[1] for row in after], ['PAID', 'VOID', 'SCHEDULED', 'SCHEDULED'])
        self.assertEqual((Payment.objects.filter(status='SUCCEEDED').count(), Student.objects.get().total_class_quota), (1, D(2)))
        change = AutopayChange.objects.get()
        self.assertEqual((change.kind, change.status, change.requested_by, change.source, change.result['via']),
                         ('CONVERT', 'APPLIED', self.admin, 'PARENT_REQUEST', 'REQUEST'))
        self.assertEqual([row['id'] for row in change.result['voided']], ['in_native_1'])
        self.assertEqual([row.actor_id for row in self.logged('autopay.convert_requested')], [self.admin.pk])
        [converted] = self.logged('autopay.converted')
        self.assertEqual((converted.actor_id, converted.changes), (self.admin.pk, {'status': {'old': 'ACTIVE', 'new': 'CONVERTED'}}))
        self.assertEqual((len(self.logged('autopay.invoice_voided')), self.logged('autopay.cancelled')), (1, []))
        data = response.json()['autopay']
        self.assertEqual((data['status'], data['manual_payment'], data['unpaid_installments'], data['unpaid_amount'],
                          data['next_collection_at']), ('CONVERTED', True, 3, '400', None))
        self.assertEqual([row['awaiting_manual_payment'] for row in data['installments']], [False, True, True, True])
        self.assertEqual((data['conversion']['kind'], data['conversion']['status'], data['cancellation']), ('CONVERT', 'APPLIED', None))
        # Finance: Add Payment on the earliest unpaid EMI only, and neither Cancel nor Convert any more.
        finance = self.finance()
        brief = finance['autopay'][0]
        self.assertEqual((brief['status'], brief['cancel_allowed'], brief['convert_allowed'], brief['next_retry_at'],
                          finance['can_manage_autopay']), ('CONVERTED', False, False, None, True))
        self.assertEqual([row['can_add_payment'] for row in brief['schedule']], [False, True, False, False])
        self.assertEqual(brief['conversion']['requested_by'], self.admin.full_name)
        self.assertEqual(finance['purchases'][0]['payment_status'], 'PARTIALLY_PAID')
        # Sending it again is safe and asks Stripe nothing more. Converted is final: it is not cancelled afterwards.
        self.assertEqual(self.convert(agreement, gateway, reason='A second attempt to convert.').status_code, 200)
        self.assertEqual((gateway.v1.subscription_schedules.cancel.call_count, AutopayChange.objects.count()), (1, 1))
        refused = self.cancel(agreement, gateway, reason='A cancellation after the conversion.')
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'ALREADY_CONVERTED'))
        for facts, allowed in ((self.review(agreement, gateway).json(), 'can_cancel'), (self.convert_review(agreement, gateway).json(), 'can_convert')):
            self.assertEqual((facts[allowed], facts['refusal']['error']), (False, 'ALREADY_CONVERTED'))
        # Stripe's own void event is expected, and no background job collects automatically again.
        self.deliver(agreement, gateway, first, 'invoice.voided', 'void')
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            autopay.collect_due()
            billing.provision(agreement.pk)
            billing.provision_ready()
            billing.resume_cancellations(now=timezone.now() + timedelta(minutes=6))
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.billing_status, gateway.v1.subscription_schedules.create.call_count),
                         ('CONVERTED', 'PROVISIONED', 1))

    def test_converting_clears_the_review_an_uncollectible_invoice_raised_and_keeps_every_emi(self):
        agreement, gateway, subscription = self.provisioned()
        first = self.emis(agreement)[0]
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        # Its retries exhausted, Stripe marks the invoice uncollectible (its retry settings): the agreement needs review.
        self.deliver(agreement, gateway, first, 'invoice.marked_uncollectible', 'uncollectible', intent_status='requires_payment_method')
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message),
                         ('REQUIRES_REVIEW', 'RECONCILIATION', billing.INVOICE_UNCOLLECTIBLE))
        self.client.force_authenticate(self.admin)
        brief = self.brief()
        self.assertEqual((brief['status'], brief['attention_status'], brief['review_reason']),
                         ('ACTIVE', 'REQUIRES_REVIEW', billing.INVOICE_UNCOLLECTIBLE))
        uncollectible = self.invoice(agreement, first, 'uncollectible')
        gateway.v1.invoices.list.return_value = page([uncollectible])
        gateway.v1.invoices.void_invoice.return_value = {**uncollectible, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        before = self.terms(agreement)
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['can_convert'], [row['id'] for row in facts['stripe']['open_invoices']]), (True, ['in_native_1']))
        response = self.convert(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1'])
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.invoices.void_invoice.assert_called_once_with('in_native_1')
        agreement.refresh_from_db()
        # Converting is the administrator's decision on it: that review is cleared, and the agreement reads Converted.
        self.assertEqual((agreement.status, agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message),
                         ('CONVERTED', 'PROVISIONED', '', ''))
        brief = self.brief()
        self.assertEqual((brief['status'], brief['attention_status'], brief['review_reason']), ('CONVERTED', None, None))
        # Every EMI keeps its amount, classes and date, and nothing is credited. The failed EMI, its invoice voided, is
        # the one Add Payment collects first.
        after = self.terms(agreement)
        self.assertEqual([row[2:5] for row in after], [row[2:5] for row in before])
        self.assertEqual(([row[1] for row in before], [row[1] for row in after]),
                         (['PAID', 'UNCOLLECTIBLE', 'SCHEDULED', 'SCHEDULED'], ['PAID', 'VOID', 'SCHEDULED', 'SCHEDULED']))
        self.assertEqual((Payment.objects.filter(status='SUCCEEDED').count(), Student.objects.get().total_class_quota), (1, D(2)))
        self.assertEqual([row['can_add_payment'] for row in brief['schedule']], [False, True, False, False])
        # Stripe's own void event that follows is expected: nothing is flagged again.
        self.deliver(agreement, gateway, first, 'invoice.voided', 'void')
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, self.brief()['attention_status']), ('PROVISIONED', None))

    def test_converting_keeps_a_review_raised_for_another_reason(self):
        agreement, gateway, subscription = self.provisioned()
        first = self.emis(agreement)[0]
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        # The invoice is voided in Stripe's Dashboard, not by an administrator's change here: a review of its own.
        self.deliver(agreement, gateway, first, 'invoice.voided', 'void')
        flag = ('REQUIRES_REVIEW', 'RECONCILIATION', VOIDED_IN_STRIPE)
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message), flag)
        gateway.v1.invoices.list.return_value = page([])  # Nothing left to void.
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.convert(agreement, gateway, reason=REASON).status_code, 200)
        agreement.refresh_from_db()
        # Converting decides nothing about that void: its review stays, and Finance still says why.
        self.assertEqual((agreement.status, agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message),
                         ('CONVERTED', *flag))
        brief = self.brief()
        self.assertEqual((brief['status'], brief['attention_status'], brief['review_reason']), ('CONVERTED', 'REQUIRES_REVIEW', VOIDED_IN_STRIPE))

    def test_a_cancelled_agreement_is_converted_later_and_keeps_its_cancellation(self):
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.cancel(agreement, gateway, reason='Family paused AutoPay for this term.').status_code, 200)
        agreement.refresh_from_db()
        cancelled_at = agreement.cancelled_at
        brief = self.brief()
        self.assertEqual((brief['status'], brief['cancel_allowed'], brief['convert_allowed'], [row['can_add_payment'] for row in brief['schedule']]),
                         ('CANCELLED', False, True, [False] * 4))
        add = self.receipt(agreement, agreement.installments.get(position=1))
        self.assertEqual((add.status_code, add.json()['error']), (409, 'NOT_CONVERTED'))  # Cancelled is not collected by hand.
        response = self.convert(agreement, gateway, reason=REASON)
        self.assertEqual(response.status_code, 200, response.content)
        # Already stopped at Stripe: read back, never cancelled twice.
        self.assertEqual((gateway.v1.subscription_schedules.cancel.call_count, gateway.v1.subscriptions.cancel.call_count), (1, 0))
        agreement.refresh_from_db()
        # The stop stays recorded as it happened; the conversion is a change of its own.
        self.assertEqual((agreement.status, agreement.cancelled_at, agreement.cancellation_reason),
                         ('CONVERTED', cancelled_at, 'Family paused AutoPay for this term.'))
        self.assertEqual(list(AutopayChange.objects.order_by('created_at').values_list('kind', 'status')),
                         [('CANCEL', 'APPLIED'), ('CONVERT', 'APPLIED')])
        [converted] = self.logged('autopay.converted')
        self.assertEqual(converted.changes, {'status': {'old': 'CANCELLED', 'new': 'CONVERTED'}})
        brief = self.brief()
        self.assertEqual((brief['status'], brief['manual_payment'], brief['cancellation']['kind'], brief['conversion']['kind'],
                          brief['cancel_allowed'], brief['convert_allowed']), ('CONVERTED', True, 'CANCEL', 'CONVERT', False, False))
        self.assertEqual([row['can_add_payment'] for row in brief['schedule']], [False, True, False, False])

    def test_conversion_waits_for_every_open_invoice_to_be_confirmed_and_for_payments_in_flight(self):
        agreement, gateway, subscription = self.provisioned()
        first, second, _third = self.emis(agreement)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        self.deliver(agreement, gateway, second, 'invoice.finalized', 'open')
        gateway.v1.invoices.list.return_value = page([self.invoice(agreement, first, 'open'), self.invoice(agreement, second, 'open')])
        self.stripe_stops(gateway, subscription)
        both = ['in_native_1', 'in_native_2']
        # Only an administrator converts: the selling BDE and the student's own mentor are refused.
        mentor = self.user_client(self.assign_mentor())
        for client in (self.client, mentor):
            self.assertEqual(self.convert_review(agreement, gateway, client).status_code, 403)
            self.assertEqual(self.convert(agreement, gateway, client, reason=REASON, void_invoice_ids=both).status_code, 403)
        self.client.force_authenticate(self.admin)
        for reason, error in (('', 'VALIDATION_ERROR'), ('Too short', 'REASON_REQUIRED')):
            response = self.convert(agreement, gateway, reason=reason, void_invoice_ids=both)
            self.assertEqual((response.status_code, response.json()['error']), (400, error))
        # Every open invoice is confirmed and voided, or nothing changes.
        for confirmed in ([], ['in_native_1'], ['in_native_1', 'in_native_2', 'in_native_9']):
            response = self.convert(agreement, gateway, reason=REASON, void_invoice_ids=confirmed)
            self.assertEqual((response.status_code, response.json()['error'], [row['id'] for row in response.json()['open_invoices']]),
                             (409, 'OPEN_INVOICES_CHANGED', both))
        # A payment Stripe is still processing may yet succeed: nothing converts until it settles.
        processing = {'id': 'pi_processing', 'status': 'processing'}
        gateway.v1.invoice_payments.list.return_value = page([{'id': 'inpay_processing', 'status': 'open',
                                                               'payment': {'type': 'payment_intent', 'payment_intent': processing}}])
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['can_convert'], facts['refusal']['error']), (False, 'PAYMENT_PROCESSING'))
        response = self.convert(agreement, gateway, reason=REASON, void_invoice_ids=both)
        self.assertEqual((response.status_code, response.json()['error']), (409, 'PAYMENT_PROCESSING'))
        self.assertFalse(AutopayChange.objects.exists())
        gateway.v1.subscription_schedules.cancel.assert_not_called()
        gateway.v1.invoices.void_invoice.assert_not_called()
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_at), ('ACTIVE', None))

    def test_conversion_needs_a_verified_first_payment(self):
        self.assertEqual(self.start().status_code, 201)
        gateway, _, _ = autopay_helpers.AutopayTests.transport(self)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.begin().status_code, 201)
        agreement = AutopayAgreement.objects.get()
        self.client.force_authenticate(self.admin)
        refused = self.convert(agreement, gateway, reason=REASON)
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'INITIAL_NOT_VERIFIED'))
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['can_convert'], facts['refusal']['error'], facts['stripe']), (False, 'INITIAL_NOT_VERIFIED', None))
        self.assertFalse(AutopayChange.objects.exists())

    def test_nothing_to_convert_once_every_emi_is_paid(self):
        agreement, gateway, _ = self.provisioned()
        for row in self.emis(agreement):
            self.deliver(agreement, gateway, row)
        agreement.refresh_from_db()
        self.assertEqual(agreement.status, 'COMPLETED')
        self.client.force_authenticate(self.admin)
        response = self.convert(agreement, gateway, reason=REASON)
        self.assertEqual((response.status_code, response.json()['error']), (409, 'NOTHING_TO_CANCEL'))
        brief = self.brief()
        self.assertEqual((brief['status'], brief['cancel_allowed'], brief['convert_allowed'], brief['manual_payment']),
                         ('COMPLETED', False, False, False))

    def test_a_conversion_stripe_confirms_late_is_finished_by_its_event_and_the_background_job(self):
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        schedule = gateway.v1.subscription_schedules.retrieve.return_value

        def lost(schedule_id, params):
            schedule['status'] = subscription['status'] = 'canceled'
            raise stripe.APIConnectionError('fixture: Stripe stopped it, the answer was lost')
        gateway.v1.subscription_schedules.cancel.side_effect = lost
        self.client.force_authenticate(self.admin)
        body = {'reason': REASON, 'request_id': str(uuid.uuid4())}
        response = self.convert(agreement, gateway, **body)
        self.assertEqual((response.status_code, response.json()['error']), (503, 'STRIPE_UNAVAILABLE'))
        change = AutopayChange.objects.get()
        self.assertEqual((change.kind, change.status, change.message),
                         ('CONVERT', 'SUBMITTING', 'Stripe did not respond; the conversion will be retried.'))
        # Meanwhile nothing else changes the agreement, and Finance offers neither action.
        for attempt in (self.convert(agreement, gateway, reason='Another conversion meanwhile.'),
                        self.cancel(agreement, gateway, reason='A cancellation meanwhile.')):
            self.assertEqual((attempt.status_code, attempt.json()['error'], attempt.json()['request_id']),
                             (409, 'CONVERT_IN_PROGRESS', body['request_id']))
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['can_convert'], facts['refusal']['error'], facts['in_progress']['kind']), (False, 'CONVERT_IN_PROGRESS', 'CONVERT'))
        brief = self.brief()
        self.assertEqual((brief['cancel_allowed'], brief['convert_allowed'], brief['conversion']['status']), (False, False, 'SUBMITTING'))
        # Stripe's own event: the administrator's stop, not an unexplained one to review.
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(self.subscription_event(subscription)).status_code, 200)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancellation_source, agreement.cancelled_by, agreement.billing_status),
                         ('CANCELLED', 'ADMIN', self.admin, 'PROVISIONED'))
        add = self.receipt(agreement, agreement.installments.get(position=1))
        self.assertEqual((add.status_code, add.json()['error']), (409, 'NOT_CONVERTED'))  # Not until the conversion applies.
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            billing.resume_cancellations()  # Too recent: the request itself may still be finishing it.
            self.assertEqual(AutopayChange.objects.get().status, 'SUBMITTING')
            billing.resume_cancellations(now=timezone.now() + timedelta(minutes=6))
        change.refresh_from_db()
        agreement.refresh_from_db()
        self.assertEqual((change.status, change.result['via'], agreement.status), ('APPLIED', 'BACKGROUND', 'CONVERTED'))
        self.assertEqual(gateway.v1.subscription_schedules.cancel.call_count, 1)  # Read back as stopped, not cancelled twice.
        self.assertEqual([row.actor_id for row in self.logged('autopay.converted')], [self.admin.pk])
        self.assertEqual(self.convert(agreement, gateway, **body).status_code, 200)  # The same request now just returns it.

    # --- Add Payment ------------------------------------------------------------------------------------------------

    def test_add_payment_collects_the_earliest_emi_by_receipt_for_exactly_its_amount_and_classes(self):
        agreement, _gateway, _ = self.converted()
        first, second, third = self.emis(agreement)
        mentor = self.assign_mentor()
        collector = self.user_client(mentor)
        later = self.receipt(agreement, second, collector)
        self.assertEqual((later.status_code, later.json()['error'], later.json()['message']),
                         (409, 'EARLIER_EMI_UNPAID', 'Collect EMI 1 first: EMIs are collected in order, one at a time.'))
        for extra, error in (({'amount': '149'}, 'AMOUNT_MISMATCH'), ({'received_confirmed': False}, 'RECEIPT_NOT_CONFIRMED'),
                             ({'proof': None}, 'PROOF_REQUIRED'), ({'classes': '3'}, 'VALIDATION_ERROR')):
            with self.subTest(error=error):
                response = self.receipt(agreement, first, collector, **extra)
                self.assertEqual((response.status_code, response.json()['error']), (400, error))
        neither = collector.post(self.payments_url(agreement), {'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual((neither.status_code, neither.json()['error'], list(neither.json()['fields'])), (400, 'VALIDATION_ERROR', ['classes']))
        self.assertFalse(Payment.objects.filter(emi__isnull=False).exists())
        request_id = str(uuid.uuid4())
        response = self.receipt(agreement, first, collector, request_id=request_id)
        self.assertEqual(response.status_code, 201, response.content)
        payment = Payment.objects.get(pk=response.json()['payment']['id'])
        self.assertEqual((payment.status, payment.method, payment.amount, payment.classes, payment.emi_id, payment.recorded_by_id,
                          payment.transaction_reference), ('SUCCEEDED', 'TRANSFER', D(150), D(3), first.pk, mentor.pk, 'UTR-EMI-1'))
        self.assertEqual(response.json()['payment']['emi'], {'id': str(first.pk), 'position': 1})
        first.refresh_from_db()
        self.assertEqual((first.status, first.paid_at, first.payment_id), ('PAID', payment.verified_at, None))
        self.assertEqual(Student.objects.get().total_class_quota, D(5))  # Its 3 classes, once.
        self.checked_now()  # The ledger's own rules accept it.
        # The same request returns the same payment; a changed one is a conflict; the EMI is never paid twice.
        self.assertEqual(self.receipt(agreement, first, collector, request_id=request_id).json()['payment']['id'], str(payment.pk))
        self.assertEqual(self.receipt(agreement, first, collector, request_id=request_id, amount='100').status_code, 409)
        again = self.receipt(agreement, first, collector)
        self.assertEqual((again.status_code, again.json()['error']), (409, 'EMI_PAID'))
        # Finance shows it paid by its receipt (never its old invoice), and offers the next EMI.
        brief = self.brief(collector)
        row = brief['schedule'][1]
        self.assertEqual((row['status'], row['method_label'], row['reference'], row['invoice_url'], row['ordinary_payment'], row['can_add_payment']),
                         ('PAID', 'Account Transfer', 'UTR-EMI-1', None, {'id': str(payment.pk), 'status': 'SUCCEEDED', 'method': 'TRANSFER'}, False))
        self.assertEqual([row['can_add_payment'] for row in brief['schedule']], [False, False, True, False])
        self.assertEqual((brief['remaining_amount'], brief['installments_paid'], brief['unpaid_installments']), ('250', 2, 2))
        [latest, _initial] = collector.get(f'/api/sales/students/{Student.objects.get().pk}/payments/').json()['results']
        self.assertEqual((latest['id'], latest['payment_type'], latest['emi']), (str(payment.pk), 'BALANCE', {'id': str(first.pk), 'position': 1}))
        # The rest, one at a time by the other receipt methods: the purchase is paid off and the agreement stays converted.
        for emi, method in ((second, 'AJAS_UAE'), (third, 'AJAS_INDIA')):
            response = self.receipt(agreement, emi, collector, method=method)
            self.assertEqual(response.status_code, 201, response.content)
            self.checked_now()
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, Student.objects.get().total_class_quota), ('CONVERTED', D(10)))
        state = collector.get(f'/api/sales/purchases/{agreement.purchase.sale_id}/').json()
        self.assertEqual((state['totals']['outstanding_amount'], state['totals']['fully_paid'], state['payment_status']), ('0', True, 'PAID'))
        brief = self.brief(collector)
        self.assertEqual((brief['status'], brief['manual_payment'], brief['unpaid_installments'], [row['status'] for row in brief['schedule']]),
                         ('CONVERTED', False, 0, ['PAID'] * 4))
        [created] = [row for row in self.logged('payment.create') if row.context.get('emi') == str(first.pk)]
        self.assertEqual((created.actor_id, created.context['emi_position'], created.context['amount']), (mentor.pk, 1, '150'))
        self.assertEqual(len([row for row in self.logged('payment.received') if row.context.get('emi')]), 3)

    def test_add_payment_by_stripe_link_is_credited_by_its_webhook_one_link_at_a_time(self):
        agreement, gateway, _ = self.converted()
        first, second, _third = self.emis(agreement)
        request_id = uuid.uuid4()
        response = self.link(agreement, gateway, first, request_id=request_id)
        self.assertEqual(response.status_code, 201, response.content)
        payment = Payment.objects.get(pk=response.json()['payment']['id'])
        self.assertEqual((payment.status, payment.method, payment.amount, payment.classes, payment.emi_id, payment.recorded_by_id),
                         ('PENDING', 'STRIPE', D(150), D(3), first.pk, self.admin.pk))
        params = gateway.v1.checkout.sessions.create.call_args.args[0]
        # A one-time payment of exactly this EMI: no saved card, no AutoPay consent, no AutoPay reference.
        self.assertEqual((params['mode'], params['line_items'][0]['price_data']['unit_amount']), ('payment', 15000))
        self.assertNotIn('setup_future_usage', params['payment_intent_data'])
        self.assertNotIn('consent_collection', params)
        self.assertNotIn('autopay_id', params['metadata'])
        # The same request returns the same link; while it is open nothing else is collected.
        self.assertEqual(self.link(agreement, gateway, first, request_id=request_id).json()['payment']['id'], str(payment.pk))
        for response, error in ((self.link(agreement, gateway, first), 'PAYMENT_PENDING'), (self.receipt(agreement, first), 'PAYMENT_PENDING'),
                                (self.link(agreement, gateway, second), 'EARLIER_EMI_UNPAID')):
            self.assertEqual((response.status_code, response.json()['error']), (409, error))
        row = self.brief()['schedule'][1]
        self.assertEqual((row['link_pending'], row['ordinary_payment']['status'], row['can_add_payment']), (True, 'PENDING', False))
        # An expired link frees the EMI for another payment.
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            expired = self.client.post(f'{self.payments_url(agreement)}{payment.pk}/expire/', {}, format='json')
        self.assertEqual(expired.status_code, 200, expired.content)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'EXPIRED')
        row = self.brief()['schedule'][1]
        self.assertEqual((row['link_pending'], row['ordinary_payment'], row['can_add_payment']), (False, None, True))
        response = self.link(agreement, gateway, first)
        self.assertEqual(response.status_code, 201, response.content)
        link = Payment.objects.get(pk=response.json()['payment']['id'])
        # The parent pays: Stripe's verified event settles the EMI, once.
        event = self.checkout_paid(gateway, link)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(event).status_code, 200)  # Delivered again: nothing changes.
        link.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual((link.status, first.status, first.paid_at, Student.objects.get().total_class_quota),
                         ('SUCCEEDED', 'PAID', link.verified_at, D(5)))
        self.checked_now()
        brief = self.brief()
        self.assertEqual((brief['schedule'][1]['method_label'], [row['can_add_payment'] for row in brief['schedule']]),
                         ('Stripe', [False, False, True, False]))
        # Ordinary Checkout only: no subscription, schedule, invoice or saved-card charge was asked of Stripe.
        self.assertEqual(gateway.v1.subscription_schedules.create.call_count, 1)  # Provisioning's, before the conversion.
        for api in (gateway.v1.subscriptions.create, gateway.v1.invoices.create, gateway.v1.invoices.pay, gateway.v1.payment_intents.create):
            api.assert_not_called()

    def test_add_payment_belongs_to_an_administrator_and_the_students_own_mentor(self):
        agreement, gateway, _ = self.converted()
        first = agreement.installments.get(position=1)
        mentor = self.user_client(self.assign_mentor())
        other, tutor = account('emi_other_mentor', 'MENTOR'), account('emi_tutor', 'TUTOR')
        for client, code in ((self.user_client(self.bde), 403), (self.user_client(tutor), 403), (self.user_client(other), 404),
                             (APIClient(), 403)):
            with self.subTest(code=code):
                self.assertEqual(self.receipt(agreement, first, client).status_code, code)
                self.assertEqual(self.link(agreement, gateway, first, client).status_code, code)
        self.assertFalse(Payment.objects.filter(emi__isnull=False).exists())
        # The mentor reads the same AutoPay an administrator does; only an administrator cancels or converts.
        admin_view, mentor_view = self.finance(), self.finance(mentor)
        self.assertEqual(admin_view['autopay'], mentor_view['autopay'], 'the assigned mentor reads what an administrator reads')
        self.assertEqual((admin_view['can_manage_autopay'], mentor_view['can_manage_autopay']), (True, False))
        for url in (f'/api/sales/autopay/{agreement.pk}/convert/', f'/api/sales/autopay/{agreement.pk}/cancel/'):
            self.assertEqual(mentor.get(url).status_code, 403)
            self.assertEqual(mentor.post(url, {'reason': REASON}, format='json').status_code, 403)
        # The student's own mentor collects it.
        response = self.link(agreement, gateway, first, mentor)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Payment.objects.get(emi=first).recorded_by.username, 'emi_mentor')

    def test_add_payment_needs_a_converted_agreement_and_one_of_its_own_emis(self):
        agreement, _gateway, _ = self.provisioned()
        first = agreement.installments.get(position=1)
        self.client.force_authenticate(self.admin)
        # While AutoPay collects, neither an EMI nor classes are collected by hand.
        refused = self.receipt(agreement, first)
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'NOT_CONVERTED'))
        classes = self.client.post(self.payments_url(agreement), {'request_id': str(uuid.uuid4()), 'classes': '3'}, format='json')
        self.assertEqual((classes.status_code, classes.json()['error']), (409, 'AUTOPAY_EXISTS'))
        # Only this purchase's EMIs: never its first payment, and never an unknown one.
        for installment_id in (agreement.installments.get(position=0).pk, uuid.uuid4()):
            response = self.client.post(self.payments_url(agreement), {'request_id': str(uuid.uuid4()), 'installment_id': str(installment_id)},
                                        format='json')
            self.assertEqual((response.status_code, response.json()['error']), (404, 'NOT_FOUND'))
        # The database refuses an EMI payment on an agreement that is not converted, whatever path writes it.
        self.checked_now()

        def active_emi_payment():
            self.emi_payment(agreement, first)
            self.checked_now()
        self.refused(active_emi_payment, EMI_MATCH)
        self.assertFalse(Payment.objects.filter(emi__isnull=False).exists())

    def test_an_emi_stripe_reports_paid_during_conversion_is_held_until_its_event_credits_it(self):
        agreement, gateway, subscription = self.provisioned()
        first, second, _third = self.emis(agreement)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        gateway.v1.invoices.list.return_value = page([self.invoice(agreement, first, 'open')])
        self.stripe_stops(gateway, subscription)
        # The parent pays it on its Stripe page a moment before the void: Stripe refuses the void, and reads back paid.
        gateway.v1.invoices.void_invoice.side_effect = stripe.InvalidRequestError('fixture: this invoice is paid', None)
        gateway.v1.invoices.retrieve.return_value = self.invoice(agreement, first, 'paid')
        self.client.force_authenticate(self.admin)
        response = self.convert(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1'])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([row['id'] for row in AutopayChange.objects.get().result['already_paid']], ['in_native_1'])
        brief = self.brief()
        held = brief['schedule'][1]
        self.assertEqual((held['status'], held['paid_at_stripe'], held['awaiting_manual_payment'], held['can_add_payment']),
                         ('FAILED', True, False, False))
        self.assertEqual([row['can_add_payment'] for row in brief['schedule']], [False] * 4)
        for emi, error in ((first, 'PAID_AT_STRIPE'), (second, 'EARLIER_EMI_UNPAID')):
            response = self.receipt(agreement, emi)
            self.assertEqual((response.status_code, response.json()['error']), (409, error))
        # Its own event credits it, once; the next EMI is then offered.
        self.deliver(agreement, gateway, first)
        first.refresh_from_db()
        self.assertEqual((first.status, Student.objects.get().total_class_quota), ('PAID', D(5)))
        brief = self.brief()
        self.assertEqual(([row['paid_at_stripe'] for row in brief['schedule']], [row['can_add_payment'] for row in brief['schedule']]),
                         ([False] * 4, [False, False, True, False]))
        self.checked_now()

        # The database never lets an ordinary payment pay that EMI a second time.
        def paid_twice():
            self.emi_payment(agreement, first, status='SUCCEEDED', verified_at=timezone.now(), stripe_payment_intent='pi_paid_twice')
            self.checked_now()
        self.refused(paid_twice, PAID_ONCE)
        self.assertEqual(self.receipt(agreement, second).status_code, 201)

    def test_an_emi_stripe_already_charged_whose_event_is_late_is_held_from_add_payment_until_credited(self):
        agreement, gateway, subscription = self.provisioned()
        first, second, third = self.emis(agreement)
        self.deliver(agreement, gateway, first)  # EMI 1 paid and credited as usual.
        # Stripe then charged EMI 2's invoice, but none of its events has reached Django yet (an outage, say).
        gateway.v1.invoices.list.return_value = page([self.invoice(agreement, first, 'paid'), self.invoice(agreement, second, 'paid')])
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['can_convert'], facts['stripe']['open_invoices']), (True, []))  # Nothing is left to void.
        self.assertEqual(self.convert(agreement, gateway, reason=REASON).status_code, 200)
        second.refresh_from_db()
        self.assertEqual((second.status, second.stripe_invoice_status), ('SCHEDULED', ''))  # Django has not heard of it.
        # Held as one paid while voiding is: only the EMI Django has not credited yet.
        result = AutopayChange.objects.get().result
        self.assertEqual(([(row['id'], row['position']) for row in result['already_paid']], result['voided']), ([('in_native_2', 2)], []))
        brief = self.brief()
        self.assertEqual(([row['paid_at_stripe'] for row in brief['schedule']], [row['can_add_payment'] for row in brief['schedule']]),
                         ([False, False, True, False], [False] * 4))
        # Add Payment never collects it a second time, by receipt or by link; the next EMI waits for it.
        for response, error in ((self.receipt(agreement, second), 'PAID_AT_STRIPE'), (self.link(agreement, gateway, second), 'PAID_AT_STRIPE'),
                                (self.receipt(agreement, third), 'EARLIER_EMI_UNPAID')):
            self.assertEqual((response.status_code, response.json()['error']), (409, error))
        self.assertFalse(Payment.objects.filter(emi__isnull=False).exists())
        # Its late event credits it, once; the agreement stays converted and the next EMI is collected.
        self.deliver(agreement, gateway, second)
        second.refresh_from_db()
        agreement.refresh_from_db()
        self.assertEqual((second.status, agreement.status, Student.objects.get().total_class_quota), ('PAID', 'CONVERTED', D(8)))
        self.assertEqual(self.receipt(agreement, third).status_code, 201)
        self.assertEqual(Student.objects.get().total_class_quota, D(10))
        self.checked_now()

    def test_stripe_events_after_add_payment_never_credit_an_emi_twice(self):
        agreement, gateway, subscription = self.provisioned()
        first, second, _third = self.emis(agreement)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        open_invoice = self.invoice(agreement, first, 'open')
        gateway.v1.invoices.list.return_value = page([open_invoice])
        gateway.v1.invoices.void_invoice.return_value = {**open_invoice, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.convert(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1']).status_code, 200)
        self.assertEqual(self.receipt(agreement, first).status_code, 201)
        self.assertEqual(Student.objects.get().total_class_quota, D(5))
        # Stripe's own void event for that EMI's old invoice: expected and quiet; the EMI stays paid by its receipt.
        voided = self.deliver(agreement, gateway, first, 'invoice.voided', 'void')
        agreement.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual((StripeEvent.objects.get(event_id=voided['id']).outcome, agreement.billing_status, first.status),
                         ('DUPLICATE', 'PROVISIONED', 'PAID'))
        # Its old invoice reported paid at Stripe after all: never credited again. It is an issue filed against the
        # agreement; the agreement itself is not flagged.
        paid = self.invoice_paid_refused(agreement, gateway, first)
        agreement.refresh_from_db()
        self.assertEqual((StripeEvent.objects.get(event_id=paid['id']).outcome, agreement.billing_status, agreement.billing_message),
                         ('REJECTED', 'PROVISIONED', ''))
        self.assertEqual(self.filed(paid), ('EMI_PAID_TWICE', paid['id'], agreement.pk, review.PAID_TWICE['INVOICE'].format(position=1), 'OPEN'))
        self.assertEqual((Student.objects.get().total_class_quota, Payment.objects.filter(status='SUCCEEDED').count()), (D(5), 2))
        # A link is open for the next EMI when Stripe reports that EMI paid on an invoice of its own: the invoice is
        # credited, and the link's payment never on top of it.
        response = self.link(agreement, gateway, second)
        self.assertEqual(response.status_code, 201, response.content)
        link = Payment.objects.get(pk=response.json()['payment']['id'])
        self.deliver(agreement, gateway, second)
        event = self.checkout_paid(gateway, link, status=400)
        link.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((second.status, link.status, link.failure_code, StripeEvent.objects.get(event_id=event['id']).outcome),
                         ('PAID', 'FAILED', 'EMI_ALREADY_PAID', 'REJECTED'))
        self.assertEqual(self.filed(event), ('EMI_PAID_TWICE', event['id'], agreement.pk, review.PAID_TWICE['LINK'].format(position=2), 'OPEN'))
        self.assertEqual(Student.objects.get().total_class_quota, D(8))  # EMI 2's 3 classes, once.
        self.checked_now()

    def test_a_link_paid_for_an_emi_already_paid_keeps_its_stripe_payment_for_tracing_and_refund(self):
        agreement, gateway, _subscription = self.converted()
        first = self.emis(agreement)[0]
        response = self.link(agreement, gateway, first)
        self.assertEqual(response.status_code, 201, response.content)
        link = Payment.objects.get(pk=response.json()['payment']['id'])
        self.deliver(agreement, gateway, first)  # That EMI is paid meanwhile on its own Stripe invoice, and credited.
        event = self.checkout_paid(gateway, link, status=400)
        intent = event['data']['object']['payment_intent']
        link.refresh_from_db()
        # Refused and never credited, but it keeps Stripe's PaymentIntent: the money it holds is traceable.
        self.assertEqual((link.status, link.failure_code, link.stripe_payment_intent), ('FAILED', 'EMI_ALREADY_PAID', intent))
        self.assertEqual(self.filed(event), ('EMI_PAID_TWICE', event['id'], agreement.pk, review.PAID_TWICE['LINK'].format(position=1), 'OPEN'))
        # The PaymentIntent's own event then names its charge, the one to refund in Stripe.
        succeeded = {'id': f'evt_{uuid.uuid4().hex}', 'object': 'event', 'type': 'payment_intent.succeeded', 'livemode': False,
                     'data': {'object': {'id': intent, 'object': 'payment_intent', 'status': 'succeeded', 'currency': 'aed',
                                         'customer': link.stripe_customer_id, 'amount': int(link.amount) * 100,
                                         'amount_received': int(link.amount) * 100, 'latest_charge': 'ch_link_duplicate',
                                         'metadata': {'payment_id': str(link.pk)}}}}
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(succeeded).status_code, 200)
        # The Finance history shows it with both references, still not received.
        history = self.client.get(f'/api/sales/purchases/{agreement.purchase.sale_id}/').json()['payments']
        shown = next(row for row in history if row['id'] == str(link.pk))
        self.assertEqual((shown['status'], shown['failure_code'], shown['stripe_payment_intent'], shown['stripe_charge_id']),
                         ('FAILED', 'EMI_ALREADY_PAID', intent, 'ch_link_duplicate'))
        self.assertEqual((Student.objects.get().total_class_quota, Payment.objects.filter(status='SUCCEEDED').count()), (D(5), 2))
        # With its issue, open until an administrator resolves it; no other payment carries one.
        item = StripeReviewItem.objects.get()
        self.assertEqual((shown['issue']['id'], shown['issue']['status'], shown['issue']['object_id']), (str(item.pk), 'OPEN', link.stripe_checkout_id))
        self.assertEqual([row['id'] for row in history if 'issue' in row], [str(link.pk)])
        self.assertEqual(self.resolve(item, note='Refunded the link payment in Stripe.').status_code, 200)
        student = Student.objects.get()
        for rows in (self.client.get(f'/api/sales/purchases/{agreement.purchase.sale_id}/').json()['payments'],
                     self.client.get(f'/api/sales/students/{student.pk}/payments/').json()['results']):
            shown = next(row for row in rows if row['id'] == str(link.pk))
            self.assertEqual((shown['status'], shown['issue']['status'], shown['issue']['resolution_note']),
                             ('FAILED', 'DISMISSED', 'Refunded the link payment in Stripe.'))
        self.checked_now()

    def test_reconciliation_expects_the_old_invoice_of_an_emi_paid_with_add_payment_to_be_void(self):
        agreement, gateway, subscription = self.provisioned()
        first = agreement.installments.get(position=1)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        open_invoice = self.invoice(agreement, first, 'open')
        gateway.v1.invoices.list.return_value = page([open_invoice])
        gateway.v1.invoices.void_invoice.return_value = {**open_invoice, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.convert(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1']).status_code, 200)
        self.assertEqual(self.receipt(agreement, first).status_code, 201)
        self.assertNotIn('in_native_1', self.reconcile(gateway, [self.invoice(agreement, first, 'void')]))
        paid = {**self.invoice(agreement, first, 'paid'), 'amount_paid': 15000}
        self.assertIn('MISMATCH INCONSISTENT: in_native_1 · Stripe invoice is paid; Django records installment 1 paid with Add Payment.',
                      self.reconcile(gateway, [paid]))

    # --- Payment issues: a payment Stripe took for an EMI already paid ----------------------------------------------

    def test_an_emi_paid_twice_is_an_open_issue_beside_the_agreement_status_for_its_mentor_too(self):
        agreement, gateway, first, paid = self.invoice_paid_twice()
        item = StripeReviewItem.objects.get()
        mentor = self.assign_mentor()
        briefs = [self.brief(), self.brief(self.user_client(mentor))]
        self.assertEqual(briefs[0], briefs[1], 'the assigned mentor reads what an administrator reads')
        brief = briefs[0]
        # The agreement keeps its own status: the issue sits beside it, never in its place.
        self.assertEqual((brief['status'], brief['attention_status'], brief['review_reason']), ('CONVERTED', None, None))
        self.assertEqual(brief['issues'], [{
            'id': str(item.pk), 'kind': 'EMI_PAID_TWICE', 'kind_label': 'EMI paid twice: the second payment was not credited',
            'summary': 'EMI 1 was paid with Add Payment, then also on its Stripe invoice. The invoice payment was not credited.',
            'object_type': 'invoice', 'object_id': 'in_native_1', 'amount': '150', 'currency': 'AED', 'status': 'OPEN',
            'created_at': item.created_at.isoformat(), 'resolution_note': None, 'resolved_by': None, 'resolved_at': None}])
        # Reported again, by its next event or by the ledger reconciliation: still one issue, and nothing queued beside it.
        self.invoice_paid_refused(agreement, gateway, first)
        out = self.reconcile(gateway, [{**self.invoice(agreement, first, 'paid'), 'amount_paid': 15000}], '--record-review')
        self.assertIn('Queued 0 new review item(s).', out)
        self.assertEqual(list(StripeReviewItem.objects.values_list('kind', 'event_id', 'status')), [('EMI_PAID_TWICE', paid['id'], 'OPEN')])
        # Only the student's mentor and an administrator read Finance.
        self.client.force_authenticate(self.bde)
        self.assertEqual(self.client.get(f'/api/sales/students/{Student.objects.get().pk}/finance/').status_code, 403)

    def test_an_administrator_resolves_an_issue_with_a_note_and_nothing_else_changes(self):
        agreement, _gateway, _first, _paid = self.invoice_paid_twice()
        item = StripeReviewItem.objects.get()
        mentor = self.assign_mentor()
        before = self.ledger(agreement)
        # The student's mentor sees it but cannot resolve it; nor can the BDE.
        for user in (mentor, self.bde):
            self.assertEqual(self.resolve(item, self.user_client(user), note='Refunded in Stripe.').status_code, 403)
        # A note is required: what the administrator found or did.
        for note, error in (('', 'VALIDATION_ERROR'), ('ok', 'NOTE_REQUIRED')):
            response = self.resolve(item, note=note)
            self.assertEqual((response.status_code, response.json()['error']), (400, error))
        note = 'Refunded the invoice payment in Stripe (re_123); the parent was told.'
        response = self.resolve(item, note=f'  {note}  ')
        self.assertEqual(response.status_code, 200, response.content)
        item.refresh_from_db()
        self.assertEqual((item.status, item.resolved_by, item.resolution_note), ('DISMISSED', self.admin, note))
        response = self.resolve(item, note='A second resolution.')
        self.assertEqual((response.status_code, response.json()['error']), (409, 'ALREADY_RESOLVED'))
        # Kept on the agreement with who resolved it, when and why, for its mentor as for an administrator.
        briefs = [self.brief(), self.brief(self.user_client(mentor))]
        self.assertEqual(briefs[0], briefs[1])
        self.assertEqual(briefs[0]['status'], 'CONVERTED')
        [shown] = briefs[0]['issues']
        self.assertEqual({key: shown[key] for key in ('id', 'status', 'resolved_by', 'resolved_at', 'resolution_note')},
                         {'id': str(item.pk), 'status': 'DISMISSED', 'resolved_by': self.admin.full_name or self.admin.username,
                          'resolved_at': item.resolved_at.isoformat(), 'resolution_note': note})
        self.assertTrue(ActivityLog.objects.filter(action='stripe_review.resolve', entity_id=str(item.pk), actor=self.admin).exists())
        # Resolving records the decision only: no EMI, payment, class, agreement or balance changes.
        self.assertEqual(self.ledger(agreement), before)
        self.checked_now()

    def test_open_issues_come_first_and_each_payment_taken_twice_is_its_own_issue(self):
        agreement, gateway, first, _paid = self.invoice_paid_twice()
        older = StripeReviewItem.objects.get()
        self.assertEqual(self.resolve(older, note='Refunded in Stripe on the same day.').status_code, 200)
        second = self.emis(agreement)[1]
        response = self.link(agreement, gateway, second)
        self.assertEqual(response.status_code, 201, response.content)
        link = Payment.objects.get(pk=response.json()['payment']['id'])
        self.deliver(agreement, gateway, second)
        event = self.checkout_paid(gateway, link, status=400)
        newer = StripeReviewItem.objects.get(event_id=event['id'])
        self.assertEqual([(row['id'], row['status']) for row in self.brief()['issues']], [(str(newer.pk), 'OPEN'), (str(older.pk), 'DISMISSED')])

    def test_the_database_keeps_an_issue_to_its_agreement_and_its_evidence_as_filed(self):
        agreement, _gateway, _first, _paid = self.invoice_paid_twice()
        item = StripeReviewItem.objects.get()
        rows = StripeReviewItem.objects.filter(pk=item.pk)
        evidence = 'a review item is resolved once and its Stripe evidence is immutable'
        for change in ({'agreement': None}, {'summary': 'Edited.'}, {'amount': D(1)}):
            self.refused(lambda: rows.update(**change), evidence)
        self.refused(lambda: rows.delete(), 'Stripe review history cannot be deleted')
        # A payment taken twice is never filed without its agreement.
        self.refused(lambda: StripeReviewItem.objects.create(kind='EMI_PAID_TWICE', object_id='in_elsewhere', summary='Elsewhere.'),
                     'sales_review_paid_twice_agreement')
        # Resolved once: never reopened.
        self.assertEqual(self.resolve(item, note='Checked in Stripe: refunded.').status_code, 200)
        self.refused(lambda: rows.update(status='OPEN', resolved_at=None, resolved_by=None, resolution_note=''), evidence)
        # Nor is 0028 reversed over an issue filed against an agreement.
        migration = import_module('sales.migrations.0028_review_item_agreement')
        self.refused(lambda: connection.cursor().execute(migration.REVERSE), 'Review items filed against AutoPay agreements exist')
        self.assertEqual(StripeReviewItem.objects.get().agreement_id, agreement.pk)

    # --- Safeguards ------------------------------------------------------------------------------------------------

    def test_nothing_reactivates_a_converted_agreement_or_collects_it_automatically(self):
        agreement, gateway, subscription = self.converted()

        def stop(subscription_id, params):
            subscription['status'] = 'canceled'
            return dict(subscription)
        gateway.v1.subscriptions.cancel.side_effect = stop
        # Its current card read back at Stripe, by any path: the agreement stays converted.
        with transaction.atomic():
            locked, _ = autopay.lock_installment(agreement.installments.get(position=0).pk)
            self.assertTrue(billing.refresh_current_method(locked, gateway))
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            autopay_stripe.refresh_setup(agreement.pk)
            detached = {'id': f'evt_{uuid.uuid4().hex}', 'type': 'payment_method.detached', 'livemode': False,
                        'data': {'object': {'id': 'pm_autopay', 'metadata': {}}}}
            self.assertEqual(self.webhook(detached).status_code, 200)
            # Its subscription live again at Stripe (resumed in the Dashboard, say): stopped again, never followed.
            subscription['status'] = 'active'
            self.assertEqual(self.webhook(self.subscription_event(subscription, 'customer.subscription.updated')).status_code, 200)
            autopay.collect_due()
            billing.provision(agreement.pk)
            billing.provision_ready()
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.setup_status), ('CONVERTED', 'READY'))
        self.assertEqual((gateway.v1.subscriptions.cancel.call_count, gateway.v1.subscription_schedules.create.call_count), (1, 1))
        self.assertEqual(self.logged('autopay.late_collection_stopped')[0].context['stripe_ids'], ['sub_native'])

    def test_a_legacy_agreement_converts_without_stripe_and_collects_its_emis_in_order(self):
        agreement, gateway = self.ready(engine='LEGACY_PI')
        self.client.force_authenticate(self.admin)
        facts = self.convert_review(agreement, gateway).json()
        self.assertEqual((facts['can_convert'], facts['collection_engine'], facts['stripe']), (True, 'LEGACY_PI', None))
        stale = self.convert(agreement, gateway, reason=REASON, void_invoice_ids=['in_unknown'])
        self.assertEqual((stale.status_code, stale.json()['error']), (409, 'OPEN_INVOICES_CHANGED'))
        response = self.convert(agreement, gateway, reason=REASON)
        self.assertEqual(response.status_code, 200, response.content)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, AutopayChange.objects.get().result['via']), ('CONVERTED', 'REQUEST'))
        gateway.v1.subscription_schedules.cancel.assert_not_called()
        gateway.v1.invoices.void_invoice.assert_not_called()
        # Django never charges the saved card again, even once every EMI is due.
        last = agreement.installments.get(position=3)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway), \
                mock.patch('sales.autopay.timezone.now', return_value=last.due_at + timedelta(seconds=1)):
            autopay.collect_due()
        gateway.v1.payment_intents.create.assert_not_called()
        # Each EMI by hand, earliest first, for its frozen amount: the legacy rounding rule holds at every step.
        for emi in self.emis(agreement):
            response = self.receipt(agreement, emi)
            self.assertEqual(response.status_code, 201, response.content)
            self.checked_now()
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, Student.objects.get().total_class_quota), ('CONVERTED', D(10)))

    def test_a_legacy_charge_waiting_for_the_parent_holds_conversion_and_its_link_closes_once_autopay_stops(self):
        agreement, gateway = self.ready(engine='LEGACY_PI')
        row = agreement.installments.get(position=1)
        created, charge = [], gateway.v1.payment_intents.create.side_effect

        def capture(params, options):
            created.append(charge(params, options))
            return created[-1]
        gateway.v1.payment_intents.create.side_effect = capture
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            with mock.patch('sales.autopay.timezone.now', return_value=row.due_at + timedelta(seconds=1)):
                autopay.collect_due()
            event = autopay_helpers.AutopayTests.future_event(self, created[0], kind='payment_intent.requires_action',
                                                             status='requires_action', amount_received=0)
            self.assertEqual(self.webhook(event).status_code, 200)
            gateway.v1.payment_intents.retrieve.return_value = {**event['data']['object'], 'client_secret': 'pi_unit_secret'}
            token = autopay.action_token(row.attempts.get())
            self.assertTrue(APIClient().get(f'/api/sales/autopay/actions/{token}/').json()['needs_action'])
            # The charge may still complete: conversion waits for it.
            self.client.force_authenticate(self.admin)
            refused = self.convert(agreement, gateway, reason=REASON)
            self.assertEqual((refused.status_code, refused.json()['error']), (409, 'PAYMENT_IN_PROGRESS'))
            # Were collection ever recorded stopped meanwhile, the parent's authentication link would no longer charge.
            AutopayAgreement.objects.filter(pk=agreement.pk).update(status='CANCELLED', cancelled_at=timezone.now(),
                cancellation_source='ADMIN', cancellation_reason='Recorded directly for this check.')
            closed = APIClient().get(f'/api/sales/autopay/actions/{token}/').json()
        self.assertEqual((closed['needs_action'], closed.get('client_secret')), (False, None))

    def test_a_legacy_charge_stripe_reports_after_add_payment_is_answered_cleanly_and_never_credited(self):
        agreement, gateway = self.ready(engine='LEGACY_PI')
        row = agreement.installments.get(position=1)
        created, charge = [], gateway.v1.payment_intents.create.side_effect

        def capture(params, options):
            created.append(charge(params, options))
            return created[-1]
        gateway.v1.payment_intents.create.side_effect = capture
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            with mock.patch('sales.autopay.timezone.now', return_value=row.due_at + timedelta(seconds=1)):
                autopay.collect_due()
            declined = autopay_helpers.AutopayTests.future_event(self, created[0], kind='payment_intent.payment_failed',
                                                                status='requires_payment_method', amount_received=0)
            self.assertEqual(self.webhook(declined).status_code, 200)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.convert(agreement, gateway, reason=REASON).status_code, 200)
        self.assertEqual(self.receipt(agreement, row).status_code, 201)
        # That old charge's events arrive after all: each is answered (never a server error), none changes the EMI.
        late = [autopay_helpers.AutopayTests.future_event(self, created[0], kind='payment_intent.payment_failed',
                                                          status='requires_payment_method', amount_received=0),
                autopay_helpers.AutopayTests.future_event(self, created[0])]
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            answers = [self.webhook(event) for event in late]
        self.assertEqual([(answer.status_code, answer.json()) for answer in answers],
                         [(200, {'outcome': 'DUPLICATE'}), (400, {'outcome': 'REJECTED'})])
        # Had it succeeded, it is refused for review and a refund, never credited.
        self.assertEqual(StripeEvent.objects.get(event_id=late[1]['id']).error,
                         'EMI already paid by an ordinary payment; AutoPay charge not credited. Refund required.')
        self.assertEqual(self.filed(late[1]), ('EMI_PAID_TWICE', late[1]['id'], agreement.pk,
                                               review.PAID_TWICE['CHARGE'].format(position=1), 'OPEN'))
        row.refresh_from_db()
        agreement.refresh_from_db()
        self.assertEqual((row.status, row.payment.status, agreement.status), ('PAID', 'FAILED', 'CONVERTED'))
        self.assertEqual((Student.objects.get().total_class_quota, Payment.objects.filter(status='SUCCEEDED').count()), (D(5), 2))
        self.checked_now()

    def test_the_database_keeps_a_conversion_final_and_each_emi_to_one_payment_of_its_own_terms(self):
        agreement, gateway, subscription = self.provisioned()
        first, second, _third = self.emis(agreement)

        def change(kind='CONVERT', **extra):
            return AutopayChange(id=uuid.uuid4(), agreement=agreement, kind=kind, requested_by=self.admin, source='ADMIN',
                                 reason='Trigger check reason.', **extra)
        opened = change()
        opened.save(force_insert=True)  # A conversion starts open while AutoPay collects.
        rows = AutopayChange.objects.filter(pk=opened.pk)
        self.refused(lambda: rows.update(status='APPLIED', completed_at=timezone.now()), 'an applied conversion needs its agreement converted')
        gateway.v1.invoices.list.return_value = page([])
        self.stripe_stops(gateway, subscription)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            billing.carry_out(opened.pk)
        agreement.refresh_from_db()
        self.assertEqual(agreement.status, 'CONVERTED')
        # Final: no further conversion or cancellation starts on it, and 0027 will not reverse over it.
        for kind in ('CONVERT', 'CANCEL'):
            self.refused(lambda: change(kind).save(force_insert=True), STARTS_OPEN)
        migration = import_module('sales.migrations.0027_convert_to_ordinary_payment')
        self.refused(lambda: connection.cursor().execute(migration.REVERSE), 'AutoPay conversions or EMI payments exist')
        # An EMI is settled only by a received payment of its own.
        self.refused(lambda: type(first).objects.filter(pk=first.pk).update(status='PAID', paid_at=timezone.now()), SETTLES)
        self.client.force_authenticate(self.admin)
        response = self.link(agreement, gateway, first)
        self.assertEqual(response.status_code, 201, response.content)
        link = Payment.objects.get(pk=response.json()['payment']['id'])
        self.refused(lambda: type(first).objects.filter(pk=first.pk).update(status='PAID', paid_at=timezone.now()), SETTLES)  # Open, not received.
        self.refused(lambda: Payment.objects.filter(pk=link.pk).update(emi=second), IMMUTABLE)  # Bound to its EMI for good.
        self.checked_now()

        def wrong_amount():
            # The open link expired first, so only the amount rule can refuse it.
            Payment.objects.filter(pk=link.pk).update(status='EXPIRED')
            self.emi_payment(agreement, first, amount=first.amount - 1)
            self.checked_now()
        self.refused(wrong_amount, EMI_MATCH)
        self.refused(lambda: self.emi_payment(agreement, second, collection_scope='BILLING_INSTALLMENT'), 'sales_emi_payment_shape')
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.client.post(f'{self.payments_url(agreement)}{link.pk}/expire/', {}, format='json').status_code, 200)
        self.assertEqual(self.receipt(agreement, first).status_code, 201)
        self.refused(lambda: self.emi_payment(agreement, first), 'sales_one_live_emi_payment')  # Paid: no second live payment.
        self.checked_now()


class ConvertMigrationTests(TransactionTestCase):
    """Sales 0027 and 0028 on the disposable test database: reversed while empty, then applied again."""

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def function(self, name):
        with connection.cursor() as cursor:
            cursor.execute('SELECT prosrc FROM pg_proc WHERE proname = %s', [name])
            return cursor.fetchone()[0]

    def payment_columns(self, table='sales_payment'):
        with connection.cursor() as cursor:
            return [column.name for column in connection.introspection.get_table_description(cursor, table)]

    def test_0028_reverses_while_no_item_is_filed_against_an_agreement_and_applies_again(self):
        self.migrate([('sales', '0027_convert_to_ordinary_payment')])
        self.assertNotIn('agreement_id', self.payment_columns('sales_stripereviewitem'))
        self.migrate([('sales', '0028_review_item_agreement')])
        self.assertIn('agreement_id', self.payment_columns('sales_stripereviewitem'))

    def test_0027_reverses_while_empty_and_applies_again(self):
        self.migrate([('sales', '0026_autopay_change')])
        self.assertNotIn('emi_id', self.payment_columns())
        for name in ('sales_payment_balances', 'sales_autopay_installment_fixed'):
            self.assertNotIn('emi_id', self.function(name))
        self.assertIn('on an agreement not cancelled yet', self.function('sales_autopay_change_fixed'))
        self.migrate([('sales', '0027_convert_to_ordinary_payment')])
        self.assertIn('emi_id', self.payment_columns())
        for name in ('sales_payment_balances', 'sales_autopay_installment_fixed'):
            self.assertIn('emi_id', self.function(name))
        self.assertIn('an applied conversion needs its agreement converted', self.function('sales_autopay_change_fixed'))
