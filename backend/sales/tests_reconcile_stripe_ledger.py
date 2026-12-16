"""Reconcile the Additional Hours ledger with mocked Stripe reads."""
from io import StringIO
from unittest import mock

import stripe
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APITestCase

from .allocation_models import AdditionalHoursCheckout, AdditionalHoursPayment
from .ledger_models import StripeReviewItem
from .payment_models import Payment
from .tests_additional_hours import SETTINGS
from . import tests_additional_hours_stripe as hours_fixtures
from .tests_billing import page
from .tests_quotes import QuoteTestCase


H = hours_fixtures.AdditionalHoursStripeTests
AGREES = 'Stripe and the Django ledger agree for this window.'


@override_settings(**SETTINGS)
class ReconcileStripeLedgerTests(QuoteTestCase, APITestCase):
    setUp = H.setUp
    payment_setup, new_lead, payload = H.payment_setup, H.new_lead, H.payload
    as_user, enroll, plan, add, added = H.as_user, H.enroll, H.plan, H.add, H.added
    link, linked, event, webhook = H.link, H.linked, H.event, H.webhook

    def reconcile(self, sessions=(), intents=(), client=None):
        client = client if client is not None else mock.Mock()
        client.v1.checkout.sessions.list.return_value = page(sessions)
        client.v1.payment_intents.list.return_value = page(intents)
        for resource in (client.v1.invoices, client.v1.invoice_payments, client.v1.refunds, client.v1.disputes):
            resource.list.return_value = page([])
        out = StringIO()
        with mock.patch('sales.management.commands.reconcile_stripe_ledger.stripe.StripeClient', return_value=client):
            call_command('reconcile_stripe_ledger', stdout=out)
        self.assertFalse(StripeReviewItem.objects.exists(), 'the default command does not queue findings')
        return out.getvalue()

    def paid_hours(self):
        checkout = self.linked()
        event = self.event(checkout)
        response = self.webhook(event)
        self.assertEqual((response.status_code, response.json()), (200, {'outcome': 'PROCESSED'}))
        receipt = AdditionalHoursPayment.objects.get(checkout=checkout)
        session = {**event['data']['object'], 'status': 'complete'}
        intent = {'id': receipt.stripe_payment_intent_id, 'status': 'succeeded', 'livemode': False,
                  'amount_received': int(receipt.amount) * 100, 'currency': 'aed'}
        return receipt, session, intent

    def test_recorded_hours_session_and_intent_match_without_extra_reads(self):
        receipt, session, intent = self.paid_hours()
        client = mock.Mock()
        self.assertIn(AGREES, self.reconcile([session], [intent], client))
        client.v1.checkout.sessions.retrieve.assert_not_called()
        client.v1.payment_intents.retrieve.assert_not_called()
        client.v1.invoice_payments.list.assert_not_called()
        receipt.refresh_from_db()
        self.assertIsNone(receipt.voided_at)
        self.assertEqual(receipt.checkout.status, 'PAID')
        self.student.refresh_from_db()
        self.assertEqual(self.student.total_class_quota, 13)

    def test_paid_checkout_without_receipt_is_mismatched(self):
        checkout = self.linked()
        session = self.event(checkout)['data']['object']
        output = self.reconcile([session])
        self.assertIn(f'MISMATCH INCONSISTENT: {session["id"]} · Paid Additional Hours Checkout has no Django payment receipt.', output)
        self.assertNotIn('UNMATCHED_CHECKOUT', output)
        self.assertFalse(AdditionalHoursPayment.objects.exists())
        checkout.refresh_from_db()
        self.assertEqual(checkout.status, 'OPEN')

    def test_unpaid_checkout_without_receipt_is_recognized(self):
        checkout = self.linked()
        session = self.event(checkout, payment_status='unpaid')['data']['object']
        self.assertIn(AGREES, self.reconcile([session]))

    def test_paid_session_for_an_unbound_checkout_is_mismatched_without_binding_it(self):
        self.gateway.v1.checkout.sessions.create.side_effect = stripe.APIConnectionError('Fixture timeout')
        self.assertEqual(self.link().status_code, 503)
        checkout = AdditionalHoursCheckout.objects.get()
        session = self.event(checkout, id='cs_unbound_hours', customer='cus_1')['data']['object']
        output = self.reconcile([session])
        self.assertIn('MISMATCH INCONSISTENT: cs_unbound_hours', output)
        self.assertIn('Paid Additional Hours Session does not match a bound Django Checkout.', output)
        self.assertFalse(AdditionalHoursPayment.objects.exists())
        checkout.refresh_from_db()
        self.assertEqual((checkout.status, checkout.stripe_checkout_id), ('UNKNOWN', None))

    def test_wrong_amount_or_currency_is_mismatched_for_both_objects(self):
        _, session, intent = self.paid_hours()
        for session_changes, intent_changes in (
            ({'amount_total': 14900}, {'amount_received': 14900}),
            ({'currency': 'usd'}, {'currency': 'usd'}),
        ):
            with self.subTest(session_changes=session_changes, intent_changes=intent_changes):
                output = self.reconcile([{**session, **session_changes}], [{**intent, **intent_changes}])
                self.assertIn(f'MISMATCH INCONSISTENT: {session["id"]}', output)
                self.assertIn(f'MISMATCH INCONSISTENT: {intent["id"]}', output)
                self.assertNotIn(AGREES, output)

    def test_paid_checkout_requires_its_receipts_intent(self):
        _, session, intent = self.paid_hours()
        output = self.reconcile([{**session, 'payment_intent': 'pi_different'}], [intent])
        self.assertIn('Additional Hours Checkout PaymentIntent differs from its Django payment receipt.', output)

    def test_receipt_for_a_payment_intent_that_has_not_succeeded_is_mismatched(self):
        _, session, intent = self.paid_hours()
        output = self.reconcile([session], [{**intent, 'status': 'processing'}])
        self.assertIn(f'MISMATCH INCONSISTENT: {intent["id"]}', output)
        self.assertIn('Stripe reports its PaymentIntent as processing.', output)

    def test_voided_receipt_still_identifies_the_stripe_payment(self):
        receipt, session, intent = self.paid_hours()
        response = self.as_user(self.admin).post(
            f'/api/sales/additional-hours/{receipt.allocation_id}/payments/{receipt.pk}/void/',
            {'kind': 'REFUNDED', 'reason': 'Fixture refund confirmed.'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn(AGREES, self.reconcile([session], [intent]))
        receipt.refresh_from_db()
        self.assertIsNotNone(receipt.voided_at)

    def test_unknown_checkout_and_intent_remain_unmatched(self):
        session = {'id': 'cs_unknown', 'livemode': False, 'payment_status': 'paid'}
        intent = {'id': 'pi_unknown', 'livemode': False, 'status': 'succeeded'}
        output = self.reconcile([session], [intent])
        self.assertIn('UNMATCHED UNMATCHED_CHECKOUT: cs_unknown', output)
        self.assertIn('UNMATCHED UNMATCHED_PAYMENT: pi_unknown', output)

    def test_checkout_intent_reference_without_receipt_does_not_match_the_intent(self):
        checkout = self.linked()
        intent_id = f'pi_{checkout.pk.hex}'
        checkout.stripe_payment_intent_id = intent_id
        checkout.save(update_fields=['stripe_payment_intent_id'])
        session = self.event(checkout)['data']['object']
        intent = {'id': intent_id, 'status': 'succeeded', 'livemode': False,
                  'amount_received': int(checkout.amount) * 100, 'currency': 'aed'}
        output = self.reconcile([session], [intent])
        self.assertIn(f'MISMATCH INCONSISTENT: {session["id"]}', output)
        self.assertIn(f'UNMATCHED UNMATCHED_PAYMENT: {intent_id}', output)

    def test_test_mode_receipt_does_not_match_live_objects(self):
        _, session, intent = self.paid_hours()
        client = mock.Mock()
        with override_settings(STRIPE_LIVE_MODE=True, STRIPE_SECRET_KEY='sk_live_fixture_only'):
            output = self.reconcile([{**session, 'livemode': True}], [{**intent, 'livemode': True}], client)
        self.assertIn(f'UNMATCHED UNMATCHED_CHECKOUT: {session["id"]}', output)
        self.assertIn(f'UNMATCHED UNMATCHED_PAYMENT: {intent["id"]}', output)
        client.v1.checkout.sessions.retrieve.assert_not_called()
        client.v1.payment_intents.retrieve.assert_not_called()

    def test_forward_matching_also_checks_remote_mode(self):
        _, session, intent = self.paid_hours()
        client = mock.Mock()
        client.v1.checkout.sessions.retrieve.return_value = session
        client.v1.payment_intents.retrieve.return_value = intent
        output = self.reconcile([{**session, 'livemode': True}], [{**intent, 'livemode': True}], client)
        self.assertIn(f'MISMATCH INCONSISTENT: {session["id"]}', output)
        self.assertIn(f'MISMATCH INCONSISTENT: {intent["id"]}', output)

    def test_reverse_check_reports_a_missing_session_and_intent(self):
        receipt, session, intent = self.paid_hours()
        client = mock.Mock()
        for resource in (client.v1.checkout.sessions, client.v1.payment_intents):
            resource.retrieve.side_effect = stripe.InvalidRequestError('Missing fixture', 'id', code='resource_missing')
        output = self.reconcile(client=client)
        for stripe_id in (session['id'], intent['id']):
            self.assertIn(f'MISSING AT STRIPE: Django Additional Hours Checkout {receipt.checkout_id} references {stripe_id}.', output)
        client.v1.checkout.sessions.retrieve.assert_called_once_with(session['id'])
        client.v1.payment_intents.retrieve.assert_called_once_with(intent['id'])

    def test_reverse_check_recognizes_references_outside_the_listing_window(self):
        _, session, intent = self.paid_hours()
        client = mock.Mock()
        client.v1.checkout.sessions.retrieve.return_value = session
        client.v1.payment_intents.retrieve.return_value = intent
        self.assertIn(AGREES, self.reconcile(client=client))
        client.v1.checkout.sessions.retrieve.assert_called_once_with(session['id'])
        client.v1.payment_intents.retrieve.assert_called_once_with(intent['id'])

    def test_normal_tuition_session_and_intent_still_match(self):
        lead = self.new_lead(collection_mode='FULL')
        staff = self.as_user(self.bde)
        sale = f'/api/sales/enquiries/{lead.pk}/sale/'
        self.assertEqual(staff.post(sale, {'kind': 'NEW'}, format='json').status_code, 201)
        response = staff.post(f'{sale}payments/', self.payload(method='STRIPE', collection_mode='FULL', classes='10'),
                              format='multipart')
        self.assertEqual(response.status_code, 201, response.content)
        payment = Payment.objects.get(pk=response.json()['payment']['id'])
        session = {**self.sessions[-1][0], 'id': payment.stripe_checkout_id, 'amount_total': 50000,
                   'livemode': False, 'currency': 'aed', 'payment_status': 'paid', 'payment_intent': 'pi_tuition'}
        event = {'id': 'evt_tuition_reconcile', 'type': 'checkout.session.completed', 'livemode': False,
                 'data': {'object': session}}
        self.assertEqual(self.webhook(event).json()['outcome'], 'PROCESSED')
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'SUCCEEDED')
        intent = {'id': payment.stripe_payment_intent, 'status': 'succeeded', 'livemode': False,
                  'amount_received': 50000, 'currency': 'aed'}
        client = mock.Mock()
        client.v1.payment_intents.retrieve.return_value = intent
        self.assertIn(AGREES, self.reconcile([session], [intent], client))
        client.v1.payment_intents.retrieve.assert_called_once_with(intent['id'])
