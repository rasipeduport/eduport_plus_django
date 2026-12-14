"""Cancel AutoPay: Stripe first, every installment kept, every open invoice voided, nothing collects again, and the
change recorded for good. What is unpaid stays not collected until an administrator converts it (tests_autopay_convert).

Stripe transport is mocked (fixtures from tests_billing); nothing reaches Stripe.
"""
import uuid
from datetime import timedelta
from decimal import Decimal as D
from importlib import import_module
from unittest import mock

import stripe
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from activity.models import ActivityLog
from students.models import Student
from students.services import serialize_student
from . import autopay, billing, dashboard, tests_autopay as autopay_helpers, tests_billing as billing_helpers
from .autopay_models import AutopayAgreement, AutopayChange
from .payment_models import Payment
from .tests_billing import page
from .tests_quotes import QuoteTestCase

HELPERS = ('setUp', 'new_lead', 'url', 'start', 'webhook', 'schedule', 'preview', 'begin', 'checkout_event', 'initial_paid',
           'ready', 'provisioned', 'invoice', 'deliver')
REASON = 'Parent asked to stop AutoPay after this term.'
# Another review sales.billing raises, word for word: an invoice whose terms differ from its frozen installment.
TERMS_DIFFER = 'Stripe invoice terms differ from the frozen installment. Collection requires review.'


@override_settings(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only',
    STRIPE_PUBLISHABLE_KEY='pk_test_unit_only', STRIPE_LIVE_MODE=False,
    AUTOPAY_TERMS_URL='https://eduport.test/autopay-terms', SALES_BILLING_TIMEZONE='Asia/Dubai',
    LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])
class AutopayCancellationTests(QuoteTestCase, APITestCase):
    locals().update({name: getattr(billing_helpers.BillingTests, name) for name in HELPERS})

    def cancel(self, agreement, gateway, **data):
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            return self.client.post(f'/api/sales/autopay/{agreement.pk}/cancel/', data, format='json')

    def review(self, agreement, gateway):
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            return self.client.get(f'/api/sales/autopay/{agreement.pk}/cancel/')

    def stripe_stops(self, gateway, subscription):
        """Stripe as it behaves: cancelling a schedule cancels its subscription, and both read back stopped."""
        schedule = gateway.v1.subscription_schedules.retrieve.return_value

        def cancel(schedule_id, params):
            schedule['status'] = subscription['status'] = 'canceled'
            return dict(schedule)
        gateway.v1.subscription_schedules.cancel.side_effect = cancel

    def terms(self, agreement):
        """Every installment's frozen terms and state, which cancelling never changes."""
        return list(agreement.installments.order_by('position').values_list(
            'position', 'status', 'amount', 'classes', 'due_at', 'payment_id', 'stripe_invoice_id', 'paid_at'))

    def subscription_event(self, subscription, kind='customer.subscription.deleted'):
        return {'id': f'evt_{uuid.uuid4().hex}', 'livemode': False, 'type': kind, 'data': {'object': subscription}}

    def logged(self, action):
        return list(ActivityLog.objects.filter(action=action).order_by('created_at'))

    def test_cancelling_keeps_every_installment_and_records_who_why_and_what_stripe_confirmed(self):
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        before = self.terms(agreement)
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        response = self.cancel(agreement, gateway, reason=REASON, source='PARENT_REQUEST')
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.subscription_schedules.cancel.assert_called_once_with('sub_sched_native', {'invoice_now': False, 'prorate': False})
        gateway.v1.subscriptions.cancel.assert_not_called()  # Stripe stopped it with its schedule.
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_by, agreement.cancellation_source, agreement.cancellation_reason),
                         ('CANCELLED', self.admin, 'PARENT_REQUEST', REASON))
        self.assertEqual((agreement.stripe_schedule_status, agreement.stripe_subscription_status), ('canceled', 'canceled'))
        # Amounts, classes, dates, payments and statuses exactly as they were; nothing credited or removed.
        self.assertEqual(self.terms(agreement), before)
        self.assertEqual([row[1] for row in before], ['PAID', 'SCHEDULED', 'SCHEDULED', 'SCHEDULED'])
        self.assertEqual((Payment.objects.count(), Student.objects.get().total_class_quota), (1, D(2)))
        change = AutopayChange.objects.get()
        self.assertEqual((change.status, change.requested_by, change.source, change.reason, change.result['via']),
                         ('APPLIED', self.admin, 'PARENT_REQUEST', REASON, 'REQUEST'))
        self.assertEqual(change.previous_state['status'], 'ACTIVE')
        self.assertEqual([row['position'] for row in change.previous_state['unpaid_installments']], [1, 2, 3])
        self.assertEqual(change.result['schedules'], [{'id': 'sub_sched_native', 'status': 'canceled'}])
        self.assertEqual([(row.actor_id, row.context['change']) for row in self.logged('autopay.cancel_requested')], [(self.admin.pk, str(change.pk))])
        [cancelled] = self.logged('autopay.cancelled')
        self.assertEqual((cancelled.actor_id, cancelled.changes, cancelled.context['reason'], cancelled.context['source']),
                         (self.admin.pk, {'status': {'old': 'ACTIVE', 'new': 'CANCELLED'}}, REASON, 'PARENT_REQUEST'))
        data = response.json()
        self.assertFalse(data['can_cancel_autopay'])
        autopay_data = data['autopay']
        # Cancelled is not converted: nothing is collected by hand until an administrator converts it.
        self.assertEqual((autopay_data['status'], autopay_data['manual_payment'], autopay_data['unpaid_installments'],
                          autopay_data['unpaid_amount'], autopay_data['next_collection_at']), ('CANCELLED', False, 3, '400', None))
        self.assertEqual([row['awaiting_manual_payment'] for row in autopay_data['installments']], [False, False, False, False])
        self.assertEqual((autopay_data['cancellation']['status'], autopay_data['cancellation']['requested_by'],
                          autopay_data['cancellation']['kind'], autopay_data['conversion']), ('APPLIED', self.admin.full_name, 'CANCEL', None))
        # Stripe then reports the stop: expected, so no review flag and no change.
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(self.subscription_event(subscription)).status_code, 200)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.billing_status, agreement.cancellation_source), ('CANCELLED', 'PROVISIONED', 'PARENT_REQUEST'))
        # Repeating is safe and asks Stripe nothing more.
        self.assertEqual(self.cancel(agreement, gateway, reason='A second attempt to cancel.').status_code, 200)
        self.assertEqual((gateway.v1.subscription_schedules.cancel.call_count, AutopayChange.objects.count()), (1, 1))

    def test_stripe_must_confirm_first_and_the_same_request_finishes_the_cancellation(self):
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        before = self.terms(agreement)
        self.client.force_authenticate(self.admin)
        gateway.v1.subscription_schedules.cancel.side_effect = stripe.APIConnectionError('fixture: no response')
        body = {'reason': REASON, 'request_id': str(uuid.uuid4())}
        response = self.cancel(agreement, gateway, **body)
        self.assertEqual((response.status_code, response.json()['error']), (503, 'STRIPE_UNAVAILABLE'))
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_at, agreement.billing_status), ('ACTIVE', None, 'PROVISIONED'))
        self.assertEqual(self.terms(agreement), before)
        change = AutopayChange.objects.get()
        self.assertEqual((str(change.pk), change.status, change.message),
                         (body['request_id'], 'SUBMITTING', 'Stripe did not respond; the cancellation will be retried.'))
        self.assertEqual(self.logged('autopay.cancelled'), [])
        # Another cancellation meanwhile is refused, and a request ID always carries the same request.
        other = self.cancel(agreement, gateway, reason='A different administrator decision.')
        self.assertEqual((other.status_code, other.json()['error'], other.json()['request_id']), (409, 'CANCEL_IN_PROGRESS', body['request_id']))
        reworded = self.cancel(agreement, gateway, **{**body, 'reason': 'Another reason under the same ID.'})
        self.assertEqual((reworded.status_code, reworded.json()['error']), (409, 'IDEMPOTENCY_CONFLICT'))
        preview = self.review(agreement, gateway).json()
        self.assertEqual((preview['can_cancel'], preview['refusal']['error'], preview['in_progress']['request_id']),
                         (False, 'CANCEL_IN_PROGRESS', body['request_id']))
        # Stripe answers again: the same request finishes the same cancellation.
        self.stripe_stops(gateway, subscription)
        retried = self.cancel(agreement, gateway, **body)
        self.assertEqual(retried.status_code, 200, retried.content)
        change.refresh_from_db()
        agreement.refresh_from_db()
        self.assertEqual((change.status, change.result['via'], change.message), ('APPLIED', 'RETRY', ''))
        self.assertEqual((agreement.status, agreement.cancelled_by, agreement.cancellation_reason), ('CANCELLED', self.admin, REASON))
        self.assertEqual(self.terms(agreement), before)

    def test_a_stop_stripe_does_not_confirm_is_not_recorded_as_cancelled(self):
        agreement, gateway, _ = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        gateway.v1.subscription_schedules.cancel.return_value = {'id': 'sub_sched_native', 'status': 'active'}
        self.client.force_authenticate(self.admin)
        response = self.cancel(agreement, gateway, reason=REASON)
        self.assertEqual((response.status_code, response.json()['error']), (503, 'STRIPE_UNAVAILABLE'))
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_at), ('ACTIVE', None))
        self.assertEqual(AutopayChange.objects.get().message, 'Stripe did not confirm that the AutoPay schedule stopped.')

    def test_stripes_stop_event_and_the_background_job_finish_it_as_the_administrators(self):
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        schedule = gateway.v1.subscription_schedules.retrieve.return_value

        def lost(schedule_id, params):
            schedule['status'] = subscription['status'] = 'canceled'
            raise stripe.APIConnectionError('fixture: Stripe stopped it, the answer was lost')
        gateway.v1.subscription_schedules.cancel.side_effect = lost
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.cancel(agreement, gateway, reason='Family moving abroad next month.').status_code, 503)
        # Stripe's own event: the administrator's cancellation, not an unexplained stop to review.
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(self.subscription_event(subscription)).status_code, 200)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancellation_source, agreement.cancelled_by, agreement.billing_status),
                         ('CANCELLED', 'ADMIN', self.admin, 'PROVISIONED'))
        self.assertEqual(agreement.cancellation_reason, 'Family moving abroad next month.')
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            billing.resume_cancellations()  # Too recent: the request itself may still be finishing it.
            self.assertEqual(AutopayChange.objects.get().status, 'SUBMITTING')
            billing.resume_cancellations(now=timezone.now() + timedelta(minutes=6))
        change = AutopayChange.objects.get()
        self.assertEqual((change.status, change.result['via']), ('APPLIED', 'BACKGROUND'))
        self.assertEqual(gateway.v1.subscription_schedules.cancel.call_count, 1)  # Read back as stopped, not cancelled twice.
        self.assertEqual([row.actor_id for row in self.logged('autopay.cancelled')], [self.admin.pk])

    def test_a_schedule_django_never_recorded_is_found_and_cancelled(self):
        agreement, gateway = self.ready()
        lost = {'id': 'sub_sched_lost', 'status': 'not_started', 'customer': agreement.stripe_customer_id,
                'metadata': billing.metadata(agreement), 'subscription': None}
        others = {'id': 'sub_sched_other', 'status': 'active', 'customer': agreement.stripe_customer_id,
                  'metadata': {'autopay_id': str(uuid.uuid4())}, 'subscription': 'sub_other'}
        gateway.v1.subscription_schedules.list.return_value = page([lost, others])
        gateway.v1.subscription_schedules.cancel.return_value = {**lost, 'status': 'canceled'}
        self.client.force_authenticate(self.admin)
        response = self.cancel(agreement, gateway, reason='Provisioning answer was lost; stop it anyway.')
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.subscription_schedules.cancel.assert_called_once_with('sub_sched_lost', {'invoice_now': False, 'prorate': False})
        gateway.v1.subscriptions.cancel.assert_not_called()  # Another agreement's subscription is never touched.
        self.assertEqual(AutopayChange.objects.get().result['schedules'], [{'id': 'sub_sched_lost', 'status': 'canceled'}])
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.stripe_schedule_id), ('CANCELLED', None))

    def test_open_invoices_are_shown_and_every_one_is_voided_once_confirmed(self):
        agreement, gateway, subscription = self.provisioned()
        first = agreement.installments.get(position=1)
        agreed = (first.amount, first.classes, first.due_at)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        open_invoice = self.invoice(agreement, first, 'open')
        gateway.v1.invoices.list.return_value = page([open_invoice])
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        preview = self.review(agreement, gateway)
        self.assertEqual(preview.status_code, 200, preview.content)
        facts = preview.json()
        self.assertEqual((facts['kind'], facts['can_cancel'], facts['unpaid_count'], facts['outstanding_amount']), ('CANCEL', True, 3, '400'))
        self.assertEqual(facts['stripe']['open_invoices'], [{'id': 'in_native_1', 'number': 'EDP-1', 'status': 'open',
            'amount': '150', 'position': 1, 'hosted_invoice_url': 'https://invoice.stripe.com/i/native', 'processing': False}])
        gateway.v1.subscription_schedules.cancel.assert_not_called()  # Reading changes nothing.
        stale = self.cancel(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_9'])
        self.assertEqual((stale.status_code, stale.json()['error'], [row['id'] for row in stale.json()['open_invoices']]),
                         (409, 'OPEN_INVOICES_CHANGED', ['in_native_1']))
        # Every open invoice is voided: a request that would leave one payable is refused before anything changes.
        unconfirmed = self.cancel(agreement, gateway, reason=REASON)
        self.assertEqual((unconfirmed.status_code, unconfirmed.json()['error'], [row['id'] for row in unconfirmed.json()['open_invoices']]),
                         (409, 'OPEN_INVOICES_CHANGED', ['in_native_1']))
        self.assertFalse(AutopayChange.objects.exists())
        gateway.v1.subscription_schedules.cancel.assert_not_called()
        gateway.v1.invoices.void_invoice.return_value = {**open_invoice, 'status': 'void'}
        response = self.cancel(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1'])
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.invoices.void_invoice.assert_called_once_with('in_native_1')
        first.refresh_from_db()
        self.assertEqual((first.status, first.stripe_invoice_status), ('VOID', 'void'))
        self.assertEqual((first.amount, first.classes, first.due_at), agreed)  # The agreed terms stay.
        self.assertEqual(first.payment.status, 'FAILED')
        self.assertEqual(AutopayChange.objects.get().result['voided'][0]['id'], 'in_native_1')
        [voided] = self.logged('autopay.invoice_voided')
        self.assertEqual((voided.actor_id, voided.context['invoice'], voided.context['amount'], voided.context['position']),
                         (self.admin.pk, 'in_native_1', '150', 1))
        # Voided, it is not collected by hand either until an administrator converts the agreement.
        self.assertFalse(response.json()['autopay']['installments'][1]['awaiting_manual_payment'])
        # Stripe's own void event is expected: no review.
        self.deliver(agreement, gateway, first, 'invoice.voided', 'void')
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.billing_status), ('CANCELLED', 'PROVISIONED'))

    def test_an_invoice_paid_as_it_is_voided_is_credited_once_and_a_paid_off_agreement_stays_cancelled(self):
        agreement, gateway, subscription = self.provisioned()
        rows = list(agreement.installments.filter(position__gt=0))
        self.deliver(agreement, gateway, rows[0], 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        gateway.v1.invoices.list.return_value = page([self.invoice(agreement, rows[0], 'open')])
        self.stripe_stops(gateway, subscription)
        # The parent pays it on its Stripe page a moment before the void: Stripe refuses the void, and reads back paid.
        gateway.v1.invoices.void_invoice.side_effect = stripe.InvalidRequestError('fixture: this invoice is paid', None)
        gateway.v1.invoices.retrieve.return_value = self.invoice(agreement, rows[0], 'paid')
        self.client.force_authenticate(self.admin)
        response = self.cancel(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1'])
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.invoices.void_invoice.assert_called_once_with('in_native_1')
        change = AutopayChange.objects.get()
        self.assertEqual(([row['id'] for row in change.result['already_paid']], change.result['voided'], change.result['left_open']),
                         (['in_native_1'], [], []))
        # Until its own event credits it, that EMI shows as paid at Stripe; nothing is left payable.
        installments = response.json()['autopay']['installments']
        self.assertEqual([row['paid_at_stripe'] for row in installments], [False, True, False, False])
        self.assertEqual([row['awaiting_manual_payment'] for row in installments], [False, False, False, False])
        cancellation = response.json()['autopay']['cancellation']
        self.assertEqual((cancellation['already_paid_invoices'], cancellation['left_open_invoices']),
                         ([{'id': 'in_native_1', 'number': 'EDP-1', 'status': 'paid', 'amount': '150', 'position': 1}], []))
        # Stripe's events credit each paid invoice once, and AutoPay stays cancelled even once everything is paid.
        for row in rows:
            self.deliver(agreement, gateway, row)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, Student.objects.get().total_class_quota), ('CANCELLED', D(10)))
        self.assertEqual([row['paid_at_stripe'] for row in autopay.agreement_data(agreement)['installments']], [False] * 4)

    def test_a_payment_stripe_is_still_processing_refuses_cancellation(self):
        agreement, gateway, _ = self.provisioned()
        first = agreement.installments.get(position=1)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='processing')
        gateway.v1.invoices.list.return_value = page([self.invoice(agreement, first, 'open')])
        self.client.force_authenticate(self.admin)
        facts = self.review(agreement, gateway).json()
        self.assertEqual((facts['can_cancel'], facts['refusal']['error'], facts['stripe']['open_invoices'][0]['processing']),
                         (False, 'PAYMENT_PROCESSING', True))
        response = self.cancel(agreement, gateway, reason=REASON)
        self.assertEqual((response.status_code, response.json()['error']), (409, 'PAYMENT_PROCESSING'))
        self.assertFalse(AutopayChange.objects.exists())
        gateway.v1.subscription_schedules.cancel.assert_not_called()

    def test_draft_invoices_are_paused_so_stripe_never_charges_them(self):
        agreement, gateway, subscription = self.provisioned()
        rows = list(agreement.installments.filter(position__gt=0))
        draft = {**self.invoice(agreement, rows[0], 'draft'), 'auto_advance': True}
        gateway.v1.invoices.list.return_value = page([draft])

        def update(invoice_id, params):
            draft.update(params)
            return dict(draft)
        gateway.v1.invoices.update.side_effect = update
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.cancel(agreement, gateway, reason=REASON).status_code, 200)
        gateway.v1.invoices.update.assert_called_once_with('in_native_1', {'auto_advance': False})
        self.assertEqual([row['id'] for row in AutopayChange.objects.get().result['paused_drafts']], ['in_native_1'])
        # A draft whose event arrives afterwards is paused as it is recorded.
        later = {**self.invoice(agreement, rows[1], 'draft'), 'auto_advance': True}
        gateway.v1.invoices.retrieve.return_value = later
        event = {'id': f'evt_{uuid.uuid4().hex}', 'livemode': False, 'type': 'invoice.created', 'data': {'object': later}}
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(event).status_code, 200)
        gateway.v1.invoices.update.assert_called_with('in_native_2', {'auto_advance': False})

    def test_only_an_administrator_cancels_and_only_after_the_first_payment_is_verified(self):
        self.assertEqual(self.start().status_code, 201)
        gateway, _, _ = autopay_helpers.AutopayTests.transport(self)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.begin().status_code, 201)
        agreement = AutopayAgreement.objects.get()
        self.assertEqual(self.cancel(agreement, gateway, reason=REASON).status_code, 403)  # The BDE.
        self.assertEqual(self.review(agreement, gateway).status_code, 403)
        self.client.force_authenticate(self.admin)
        refused = self.cancel(agreement, gateway, reason=REASON)
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'INITIAL_NOT_VERIFIED'))
        facts = self.review(agreement, gateway).json()
        self.assertEqual((facts['can_cancel'], facts['refusal']['error'], facts['stripe']), (False, 'INITIAL_NOT_VERIFIED', None))
        self.assertFalse(AutopayChange.objects.exists())
        gateway.v1.subscription_schedules.list.assert_not_called()

    def test_nothing_to_cancel_once_every_installment_is_paid(self):
        agreement, gateway, _ = self.provisioned()
        for row in agreement.installments.filter(position__gt=0):
            self.deliver(agreement, gateway, row)
        self.client.force_authenticate(self.admin)
        response = self.cancel(agreement, gateway, reason=REASON)
        self.assertEqual((response.status_code, response.json()['error']), (409, 'NOTHING_TO_CANCEL'))
        agreement.refresh_from_db()
        self.assertEqual(agreement.status, 'COMPLETED')

    def test_provisioning_waits_while_a_cancellation_is_being_confirmed(self):
        agreement, gateway = self.ready()
        listing = gateway.v1.subscription_schedules.list
        listing.side_effect = [page([]), stripe.APIConnectionError('fixture: no response')]
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.cancel(agreement, gateway, reason=REASON).status_code, 503)
        self.assertEqual(AutopayChange.objects.get().status, 'SUBMITTING')
        listing.side_effect, listing.return_value = None, page([])
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            billing.provision(agreement.pk)
            billing.provision_ready()
            autopay.collect_due()  # The change is too recent for the job; provisioning skips the agreement.
        gateway.v1.subscription_schedules.create.assert_not_called()
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_at, agreement.billing_status), ('ACTIVE', None, 'NOT_PROVISIONED'))

    def test_nothing_restarts_collection_for_a_cancelled_agreement(self):
        agreement, gateway = self.ready()
        create = gateway.v1.subscription_schedules.create.side_effect

        def racing(request, options):
            # The administrator's cancellation lands while Stripe is still creating the schedule.
            remote = create(request, options)
            self.client.force_authenticate(self.admin)
            self.assertEqual(self.cancel(agreement, gateway, reason=REASON).status_code, 200)
            gateway.v1.subscription_schedules.cancel.return_value = {**remote, 'status': 'canceled'}
            return remote
        gateway.v1.subscription_schedules.create.side_effect = racing
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            billing.provision(agreement.pk)
        # The schedule created meanwhile is stopped as soon as it is recorded, and nothing is reviewed.
        gateway.v1.subscription_schedules.cancel.assert_called_once_with('sub_sched_native', {'invoice_now': False, 'prorate': False})
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancelled_by, agreement.stripe_schedule_id), ('CANCELLED', self.admin, 'sub_sched_native'))
        self.assertEqual(autopay.agreement_data(agreement)['attention_status'], None)
        self.assertEqual(self.logged('autopay.late_collection_stopped')[0].context['stripe_ids'], ['sub_sched_native'])
        # Background jobs, a detached card and repeated provisioning change nothing.
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            autopay.collect_due()
            billing.provision(agreement.pk)
            detached = {'id': f'evt_{uuid.uuid4().hex}', 'type': 'payment_method.detached', 'livemode': False,
                        'data': {'object': {'id': 'pm_autopay', 'metadata': {}}}}
            self.assertEqual(self.webhook(detached).status_code, 200)
        self.assertEqual(gateway.v1.subscription_schedules.create.call_count, 1)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.setup_status), ('CANCELLED', 'READY'))

    def test_finance_dashboard_and_student_list_show_the_cancelled_balance_as_not_collected(self):
        agreement, gateway, subscription = self.provisioned()
        gateway.v1.invoices.list.return_value = page([])
        self.stripe_stops(gateway, subscription)
        student = Student.objects.get()
        self.client.force_authenticate(self.admin)
        finance = self.client.get(f'/api/sales/students/{student.pk}/finance/').json()
        self.assertEqual((finance['purchases'][0]['payment_status'], finance['summary']['autopay_amount']), ('AUTOPAY', '400'))
        self.assertEqual(dashboard._autopay(timezone.now(), [])['due']['count'], 3)
        # While it collects, an administrator may cancel or convert it (who may is can_manage_autopay's).
        brief = finance['autopay'][0]
        self.assertEqual((brief['cancel_allowed'], brief['convert_allowed'], finance['can_manage_autopay']), (True, True, True))
        self.assertEqual(self.cancel(agreement, gateway, reason=REASON).status_code, 200)
        finance = self.client.get(f'/api/sales/students/{student.pk}/finance/').json()
        purchase = finance['purchases'][0]
        self.assertEqual((purchase['payment_status'], purchase['autopay_status'], purchase['outstanding_amount']),
                         ('PARTIALLY_PAID', 'CANCELLED', '400'))
        self.assertEqual((finance['summary']['autopay_amount'], finance['summary']['pending_amount']), ('0', '400'))
        brief = finance['autopay'][0]
        self.assertEqual((brief['status'], brief['manual_payment'], brief['unpaid_installments'], brief['unpaid_amount'],
                          brief['next_collection_at'], brief['next_retry_at'], brief['cancelled_by'], brief['cancellation_source']),
                         ('CANCELLED', False, 3, '400', None, None, self.admin.full_name, 'ADMIN'))
        # Not collected, and not offered for Add Payment: the administrator may convert it, not cancel it again.
        self.assertEqual([row['awaiting_manual_payment'] for row in brief['schedule']], [False, False, False, False])
        self.assertEqual([row['can_add_payment'] for row in brief['schedule']], [False, False, False, False])
        self.assertEqual((brief['cancel_allowed'], brief['convert_allowed'], brief['conversion']), (False, True, None))
        self.assertEqual([row['status'] for row in brief['schedule']], ['PAID', 'SCHEDULED', 'SCHEDULED', 'SCHEDULED'])
        [row] = dashboard._purchases()
        self.assertEqual((row['plan'], row['status']), ('AUTOPAY', 'PARTIALLY_PAID'))
        self.assertEqual(dashboard._autopay(timezone.now(), [])['due']['count'], 0)
        summary = serialize_student(student)['autopay']
        self.assertEqual((summary['status'], summary['next_collection_at'], summary['attention_status']), ('CANCELLED', None, None))

    def test_after_cancellation_only_payment_reviews_need_attention(self):
        agreement, gateway, subscription = self.provisioned()
        first = agreement.installments.get(position=1)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        agreement.refresh_from_db()
        self.assertEqual(autopay.agreement_data(agreement)['attention_status'], 'FAILED')
        gateway.v1.invoices.list.return_value = page([])
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.cancel(agreement, gateway, reason=REASON).status_code, 200)
        agreement.refresh_from_db()
        self.assertIsNone(autopay.agreement_data(agreement)['attention_status'])  # Paid by hand from now on.
        for scope, expected in (('PROVISIONING', None), ('PAYMENT_METHOD', None), ('RECONCILIATION', 'REQUIRES_REVIEW'), ('', 'REQUIRES_REVIEW')):
            AutopayAgreement.objects.filter(pk=agreement.pk).update(billing_status='REQUIRES_REVIEW', billing_issue_scope=scope)
            agreement.refresh_from_db()
            with self.subTest(scope=scope):
                self.assertEqual(autopay.agreement_data(agreement)['attention_status'], expected)
                self.assertEqual(serialize_student(Student.objects.get())['autopay']['attention_status'], expected)

    def test_cancelling_clears_the_review_an_uncollectible_invoice_raised_and_keeps_every_installment(self):
        agreement, gateway, subscription = self.provisioned()
        first = agreement.installments.get(position=1)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        # Its retries exhausted, Stripe marks the invoice uncollectible (its retry settings): the agreement needs review.
        self.deliver(agreement, gateway, first, 'invoice.marked_uncollectible', 'uncollectible', intent_status='requires_payment_method')
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message),
                         ('REQUIRES_REVIEW', 'RECONCILIATION', billing.INVOICE_UNCOLLECTIBLE))
        self.assertEqual(autopay.agreement_data(agreement)['attention_status'], 'REQUIRES_REVIEW')
        uncollectible = self.invoice(agreement, first, 'uncollectible')
        gateway.v1.invoices.list.return_value = page([uncollectible])
        gateway.v1.invoices.void_invoice.return_value = {**uncollectible, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        before = self.terms(agreement)
        self.client.force_authenticate(self.admin)
        response = self.cancel(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1'])
        self.assertEqual(response.status_code, 200, response.content)
        gateway.v1.invoices.void_invoice.assert_called_once_with('in_native_1')
        agreement.refresh_from_db()
        # Cancelling is the administrator's decision on it: that review is cleared, and the agreement reads Cancelled.
        self.assertEqual((agreement.status, agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message),
                         ('CANCELLED', 'PROVISIONED', '', ''))
        self.assertIsNone(autopay.agreement_data(agreement)['attention_status'])
        self.assertIsNone(serialize_student(Student.objects.get())['autopay']['attention_status'])
        brief = self.client.get(f'/api/sales/students/{Student.objects.get().pk}/finance/').json()['autopay'][0]
        self.assertEqual((brief['status'], brief['attention_status'], brief['review_reason']), ('CANCELLED', None, None))
        # Every installment keeps its amount, classes and date, and nothing is credited; the EMI shows its invoice voided.
        after = self.terms(agreement)
        self.assertEqual([row[2:5] for row in after], [row[2:5] for row in before])
        self.assertEqual(([row[1] for row in before], [row[1] for row in after]),
                         (['PAID', 'UNCOLLECTIBLE', 'SCHEDULED', 'SCHEDULED'], ['PAID', 'VOID', 'SCHEDULED', 'SCHEDULED']))
        self.assertEqual((Payment.objects.filter(status='SUCCEEDED').count(), Student.objects.get().total_class_quota), (1, D(2)))

    def test_cancelling_keeps_a_review_raised_for_another_reason(self):
        agreement, gateway, subscription = self.provisioned()
        first = agreement.installments.get(position=1)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        self.deliver(agreement, gateway, first, 'invoice.marked_uncollectible', 'uncollectible', intent_status='requires_payment_method')
        # Another review is raised afterwards, so the agreement now needs review for that one.
        billing.problem(agreement.pk, TERMS_DIFFER)
        flag = ('REQUIRES_REVIEW', 'RECONCILIATION', TERMS_DIFFER)
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message), flag)
        uncollectible = self.invoice(agreement, first, 'uncollectible')
        gateway.v1.invoices.list.return_value = page([uncollectible])
        gateway.v1.invoices.void_invoice.return_value = {**uncollectible, 'status': 'void'}
        self.stripe_stops(gateway, subscription)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.cancel(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1']).status_code, 200)
        agreement.refresh_from_db()
        # The uncollectible invoice is voided, but that other review is not this decision's to clear: it stays.
        self.assertEqual((agreement.status, agreement.billing_status, agreement.billing_issue_scope, agreement.billing_message),
                         ('CANCELLED', *flag))
        self.assertEqual(autopay.agreement_data(agreement)['attention_status'], 'REQUIRES_REVIEW')

    def test_the_database_keeps_each_change_as_it_was_requested(self):
        agreement, gateway, subscription = self.provisioned()

        def change(**extra):
            return AutopayChange(id=uuid.uuid4(), agreement=agreement, kind='CANCEL', requested_by=self.admin, source='ADMIN',
                                 reason='Trigger check reason.', **extra)

        def refused(action, message):
            with self.assertRaisesMessage(DatabaseError, message), transaction.atomic():
                action()
        starts_open = 'an AutoPay change starts open, after the first payment is verified, on an agreement it can still change'
        keeps_request = 'an AutoPay change keeps its request, and is final once applied'
        refused(lambda: change(status='APPLIED', completed_at=timezone.now()).save(force_insert=True), starts_open)
        opened = change()
        opened.save(force_insert=True)
        rows = AutopayChange.objects.filter(pk=opened.pk)
        refused(lambda: change().save(force_insert=True), 'autopay_one_open_change')  # One open change per agreement.
        refused(lambda: rows.update(reason='Rewritten afterwards.'), keeps_request)
        refused(lambda: rows.update(void_invoice_ids=['in_other']), keeps_request)
        refused(lambda: rows.update(status='APPLIED', completed_at=timezone.now()), 'an applied cancellation needs its agreement cancelled')
        refused(lambda: rows.delete(), 'AutoPay change history cannot be deleted')
        rows.update(message='Waiting for Stripe.')  # Its note may change while it is open.
        migration = import_module('sales.migrations.0026_autopay_change')
        refused(lambda: connection.cursor().execute(migration.REVERSE), 'AutoPay change history exists')  # 0026 will not reverse.
        gateway.v1.invoices.list.return_value = page([])
        self.stripe_stops(gateway, subscription)
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            billing.carry_out(opened.pk)
        opened.refresh_from_db()
        self.assertEqual((opened.status, opened.message), ('APPLIED', ''))
        refused(lambda: rows.update(message='Edited after applying.'), keeps_request)  # Final once applied.
        refused(lambda: change().save(force_insert=True), starts_open)  # A cancelled agreement is not cancelled again.

    def test_a_stop_stripe_made_on_its_own_waits_for_the_administrators_cancellation_which_voids_what_is_left(self):
        agreement, gateway, subscription = self.provisioned()
        first, second, third = agreement.installments.filter(position__gt=0)
        self.deliver(agreement, gateway, first, 'invoice.payment_failed', 'open', intent_status='requires_payment_method')
        # Stripe cancels the subscription itself (its retry settings, or someone in its Dashboard): Django follows and
        # flags it, and voids nothing -- no administrator confirmed that.
        subscription['status'] = gateway.v1.subscription_schedules.retrieve.return_value['status'] = 'canceled'
        with mock.patch('sales.stripe_gateway.client', return_value=gateway):
            self.assertEqual(self.webhook(self.subscription_event(subscription)).status_code, 200)
        agreement.refresh_from_db()
        self.assertEqual((agreement.status, agreement.cancellation_source, agreement.cancelled_by, agreement.billing_status,
                          agreement.billing_message), ('CANCELLED', 'STRIPE', None, 'REQUIRES_REVIEW', billing.SUBSCRIPTION_STOPPED))
        self.deliver(agreement, gateway, second, 'invoice.finalized', 'open')  # Finalized in the Dashboard meanwhile.
        gateway.v1.invoices.void_invoice.assert_not_called()
        second.refresh_from_db()
        self.assertEqual(second.stripe_invoice_status, 'open')
        # The administrator decides: Cancel AutoPay is still offered, and every invoice still payable is listed.
        payable = [self.invoice(agreement, first, 'open'), self.invoice(agreement, second, 'open')]
        gateway.v1.invoices.list.return_value = page(payable)
        self.client.force_authenticate(self.admin)
        facts = self.review(agreement, gateway).json()
        self.assertEqual((facts['can_cancel'], facts['refusal'], [row['id'] for row in facts['stripe']['open_invoices']]),
                         (True, None, ['in_native_1', 'in_native_2']))
        status = self.client.get(f'/api/sales/students/{Student.objects.get().pk}/finance/').json()['autopay'][0]
        self.assertEqual((status['cancel_allowed'], status['convert_allowed']), (True, True))

        def void(invoice_id):
            row = agreement.installments.get(stripe_invoice_id=invoice_id)
            return self.invoice(agreement, row, 'void')
        gateway.v1.invoices.void_invoice.side_effect = void
        response = self.cancel(agreement, gateway, reason=REASON, void_invoice_ids=['in_native_1', 'in_native_2'])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(sorted(call.args[0] for call in gateway.v1.invoices.void_invoice.call_args_list), ['in_native_1', 'in_native_2'])
        # Already stopped at Stripe: read back as stopped, never cancelled twice.
        gateway.v1.subscription_schedules.cancel.assert_not_called()
        gateway.v1.subscriptions.cancel.assert_not_called()
        agreement.refresh_from_db()
        # Stripe's stop stays recorded as it happened; the decision is the administrator's change, and the flag is cleared.
        self.assertEqual((agreement.status, agreement.cancellation_source, agreement.billing_status, agreement.billing_message),
                         ('CANCELLED', 'STRIPE', 'PROVISIONED', ''))
        change = AutopayChange.objects.get()
        self.assertEqual((change.kind, change.status, change.requested_by, change.reason, change.previous_state['status']),
                         ('CANCEL', 'APPLIED', self.admin, REASON, 'CANCELLED'))
        self.assertEqual([row['id'] for row in change.result['voided']], ['in_native_1', 'in_native_2'])
        self.assertEqual(list(agreement.installments.filter(position__gt=0).values_list('status', flat=True)), ['VOID', 'VOID', 'SCHEDULED'])
        [cancelled] = self.logged('autopay.cancelled')
        self.assertEqual((cancelled.actor_id, cancelled.changes), (self.admin.pk, {'status': {'old': 'CANCELLED', 'new': 'CANCELLED'}}))
        # Decided: Cancel is not offered again (sending it again is safe); conversion still is.
        facts = self.review(agreement, gateway).json()
        self.assertEqual((facts['can_cancel'], facts['refusal']['error']), (False, 'ALREADY_CANCELLED'))
        self.assertEqual(self.cancel(agreement, gateway, reason='A second attempt to cancel.').status_code, 200)
        self.assertEqual(AutopayChange.objects.count(), 1)
        # An invoice someone finalizes afterwards is voided at once: the administrator confirmed voiding every one.
        gateway.v1.invoices.void_invoice.reset_mock()
        gateway.v1.invoices.void_invoice.side_effect = lambda invoice_id: self.invoice(agreement, third, 'void')
        self.deliver(agreement, gateway, third, 'invoice.finalized', 'open')
        gateway.v1.invoices.void_invoice.assert_called_once_with('in_native_3')
        third.refresh_from_db()
        agreement.refresh_from_db()
        self.assertEqual((third.status, third.stripe_invoice_status, agreement.billing_status), ('VOID', 'void', 'PROVISIONED'))
        [late] = self.logged('autopay.late_invoice_voided')
        self.assertEqual((late.actor_id, late.context['invoice'], late.context['position'], late.context['amount']),
                         (None, 'in_native_3', 3, '100'))


class AutopayChangeMigrationTests(TransactionTestCase):
    """Sales 0026 on the disposable test database: reversed while empty, then applied again."""

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def trigger_count(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_trigger WHERE tgname = 'sales_autopay_change_fixed'")
            return cursor.fetchone()[0]

    def test_0026_reverses_while_empty_and_applies_again(self):
        self.migrate([('sales', '0025_imported_payment_history')])
        self.assertNotIn('sales_autopaychange', connection.introspection.table_names())
        self.assertEqual(self.trigger_count(), 0)
        self.migrate([('sales', '0026_autopay_change')])
        self.assertIn('sales_autopaychange', connection.introspection.table_names())
        self.assertEqual(self.trigger_count(), 1)
