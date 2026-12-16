"""The Product cutover, exercised with fake provider responses and signed local webhooks."""
import copy
import uuid
from unittest import mock

import stripe
from django.conf import settings
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from students.models import Student

from . import additional_hours_stripe, billing, checkout, customers
from . import tests_additional_hours as hours_fixtures
from . import tests_autopay as autopay_fixtures
from . import tests_checkout_compatibility as checkout_fixtures
from . import tests_payments as payment_fixtures
from .allocation_models import AdditionalHoursCheckout, AdditionalHoursPayment
from .autopay_models import AutopayAgreement
from .payment_models import Payment, Purchase, StripeCheckoutOperation
from .services import SalesError
from .tests_billing import page
from .tests_quotes import QuoteTestCase


LIVE_PRODUCT = 'prod_TcrgLvF1WVHUYL'
TEST_PRODUCTS = {'TUITION': 'eduport_plus_tuition', 'TOKEN': 'eduport_plus_token'}


def missing_product():
    return stripe.InvalidRequestError('Fixture Product missing', 'id', code='resource_missing', http_status=404)


def product_response(**fields):
    return {'id': LIVE_PRODUCT, 'active': True, 'livemode': True, 'metadata': {}, **fields}


class StripeProductValidationTests(SimpleTestCase):
    @override_settings(STRIPE_LIVE_MODE=True)
    def test_shared_live_product_is_retrieve_only_for_both_purposes(self):
        for purpose in TEST_PRODUCTS:
            for metadata in ({}, None, {'eduport_product': 'TUITION'}):
                with self.subTest(purpose=purpose, metadata=metadata):
                    gateway = mock.Mock()
                    gateway.v1.products.retrieve.return_value = product_response(metadata=metadata)
                    self.assertEqual(customers.product_for(purpose), LIVE_PRODUCT)
                    self.assertEqual(customers.ensure_product(gateway, purpose), LIVE_PRODUCT)
                    gateway.v1.products.retrieve.assert_called_once_with(LIVE_PRODUCT)
                    gateway.v1.products.create.assert_not_called()

    @override_settings(STRIPE_LIVE_MODE=True)
    def test_legacy_live_products_are_retrieve_only_and_keep_purpose_validation(self):
        for purpose, product_id in TEST_PRODUCTS.items():
            with self.subTest(purpose=purpose):
                gateway = mock.Mock()
                gateway.v1.products.retrieve.return_value = product_response(id=product_id)
                with self.assertRaises(ValueError):
                    customers.ensure_product(gateway, purpose, product_id=product_id)
                gateway.v1.products.retrieve.side_effect = missing_product()
                with self.assertRaises(stripe.InvalidRequestError):
                    customers.ensure_product(gateway, purpose, product_id=product_id)
                gateway.v1.products.create.assert_not_called()

    @override_settings(STRIPE_LIVE_MODE=False)
    def test_test_mode_preserves_separate_products_and_creation_keys(self):
        for purpose, product_id in TEST_PRODUCTS.items():
            with self.subTest(purpose=purpose):
                gateway = mock.Mock()
                remote = product_response(id=product_id, livemode=False, metadata={'eduport_product': purpose})
                gateway.v1.products.retrieve.return_value = remote
                self.assertEqual(customers.product_for(purpose), product_id)
                self.assertEqual(customers.ensure_product(gateway, purpose), product_id)
                gateway.v1.products.create.assert_not_called()
                gateway.v1.products.retrieve.return_value = {**remote, 'metadata': {}}
                with self.assertRaises(ValueError):
                    customers.ensure_product(gateway, purpose)
                gateway.v1.products.retrieve.side_effect = missing_product()
                gateway.v1.products.create.return_value = remote
                self.assertEqual(customers.ensure_product(gateway, purpose), product_id)
                gateway.v1.products.create.assert_called_once_with(
                    {'id': product_id, 'name': customers.PRODUCTS[purpose][1], 'metadata': {'eduport_product': purpose}},
                    options={'idempotency_key': f'eduport-product-{product_id}'})
                with self.assertRaises(ValueError):
                    customers.ensure_product(gateway, purpose, product_id=LIVE_PRODUCT)


class StripeProductPayloadTests(SimpleTestCase):
    setUp = checkout_fixtures.CheckoutCompatibilityTests.setUp

    def test_new_checkout_bodies_differ_only_by_product(self):
        for purpose, agreement, attempt_id in (
            ('TOKEN', None, None), ('TUITION', None, None), ('TUITION', self.agreement, None),
            ('TUITION', self.agreement, uuid.uuid4()),
        ):
            with self.subTest(purpose=purpose, autopay=bool(agreement), restart=bool(attempt_id)), mock.patch(
                'django.core.signing.time.time', return_value=1800000000,
            ):
                self.payment.purpose = purpose
                with override_settings(STRIPE_LIVE_MODE=False):
                    test = checkout.prepare(self.payment, agreement, attempt_id)
                with override_settings(STRIPE_LIVE_MODE=True):
                    live = checkout.prepare(self.payment, agreement, attempt_id)
                expected = copy.deepcopy(test.request)
                self.assertEqual(expected['line_items'][0]['price_data']['product'], TEST_PRODUCTS[purpose])
                expected['line_items'][0]['price_data']['product'] = LIVE_PRODUCT
                self.assertEqual(live.request, expected)
                self.assertEqual(live.idempotency_key, test.idempotency_key)


@override_settings(STRIPE_LIVE_MODE=True, STRIPE_SECRET_KEY='sk_live_unit_only',
    STRIPE_PUBLISHABLE_KEY='pk_live_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only',
    AUTOPAY_TERMS_URL='https://eduport.test/autopay-terms', SALES_BILLING_TIMEZONE='Asia/Dubai',
    LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])
class LiveStripeProductTests(QuoteTestCase, APITestCase):
    new_lead = payment_fixtures.InitialPaymentTests.new_lead
    url = payment_fixtures.InitialPaymentTests.url
    start = payment_fixtures.InitialPaymentTests.start
    token_sale = payment_fixtures.InitialPaymentTests.token_sale
    reserve_token = payment_fixtures.InitialPaymentTests.reserve_token
    collect = payment_fixtures.InitialPaymentTests.collect
    payload = payment_fixtures.InitialPaymentTests.payload
    webhook = payment_fixtures.InitialPaymentTests.webhook
    schedule = autopay_fixtures.AutopayTests.schedule
    preview = autopay_fixtures.AutopayTests.preview
    begin = autopay_fixtures.AutopayTests.begin
    as_user = hours_fixtures.AdditionalHoursTests.as_user
    plan = hours_fixtures.AdditionalHoursTests.plan
    added = hours_fixtures.AdditionalHoursTests.added
    add = hours_fixtures.AdditionalHoursTests.add

    def setUp(self):
        payment_fixtures.InitialPaymentTests.setUp(self)
        self.gateway = mock.MagicMock()
        self.sessions = self.gateway.v1.checkout.sessions
        self.schedules = self.gateway.v1.subscription_schedules
        self.gateway.v1.accounts.retrieve_current.return_value = {'id': 'acct_products_fixture'}
        self.gateway.v1.products.retrieve.side_effect = self.retrieve_product
        self.gateway.v1.customers.create.side_effect = lambda params, options: {
            **params, 'id': f'cus_{uuid.uuid4().hex}', 'livemode': settings.STRIPE_LIVE_MODE}
        self.gateway.v1.invoices.list.return_value = page([])
        self.gateway.v1.payment_intents.retrieve.return_value = {'latest_charge': {'id': 'ch_fixture'}}
        self.sessions.list.return_value = page([])
        self.sessions.create.side_effect = self.session_response
        self.schedules.list.return_value = page([])
        self.enterContext(mock.patch('sales.stripe_gateway.client', return_value=self.gateway))
        self.enterContext(mock.patch('sales.tasks.provision_billing_subscription.delay'))
        self.addCleanup(self.gateway.v1.products.create.assert_not_called)
        self.addCleanup(self.gateway.v1.prices.create.assert_not_called)
        self.addCleanup(self.gateway.v1.prices.update.assert_not_called)

    def retrieve_product(self, product_id):
        if product_id == LIVE_PRODUCT:
            return product_response()
        purpose = {value: key for key, value in TEST_PRODUCTS.items()}[product_id]
        return product_response(id=product_id, metadata={'eduport_product': purpose})

    def session_response(self, params, options=None):
        mode = 'live' if settings.STRIPE_LIVE_MODE else 'test'
        session_id = f'cs_{mode}_{uuid.uuid4().hex}'
        return {**params, 'id': session_id, 'livemode': settings.STRIPE_LIVE_MODE, 'currency': 'aed',
                'url': f'https://checkout.stripe.com/c/pay/{session_id}',
                'amount_total': params['line_items'][0]['price_data']['unit_amount']}

    def assert_checkout(self, operation, customer_id, amount, product=LIVE_PRODUCT):
        request = operation.request
        self.assertEqual(request['line_items'], [{'price_data': {'currency': 'aed', 'unit_amount': amount,
                                                                  'product': product}, 'quantity': 1}])
        self.sessions.create.assert_called_with({**request, 'customer': customer_id},
                                                options={'idempotency_key': operation.idempotency_key})

    def stripe_payment(self, amount, **fields):
        response = self.collect(method='STRIPE', **fields)
        self.assertEqual(response.status_code, 201, response.content)
        payment = Payment.objects.get(pk=response.json()['payment']['id'])
        self.assert_checkout(payment.checkout_operations.get(), payment.stripe_customer_id, amount)
        return payment

    def settle(self, operation, intent_id=None, **details):
        operation.refresh_from_db()
        event = {'id': f'evt_{uuid.uuid4().hex}', 'type': 'checkout.session.completed', 'livemode': True,
                 'data': {'object': {'id': operation.stripe_checkout_id, 'mode': 'payment', 'livemode': True,
                                    'currency': 'aed', 'amount_total': operation.request['line_items'][0]['price_data']['unit_amount'],
                                    'client_reference_id': operation.request['client_reference_id'],
                                    'metadata': operation.request['metadata'], 'payment_status': 'paid',
                                    'payment_intent': intent_id or f'pi_{operation.pk.hex}', **details}}}
        for _ in range(2):
            response = self.webhook(event)
            self.assertEqual((response.status_code, response.json()), (200, {'outcome': 'PROCESSED'}))

    def settle_payment(self, payment):
        self.settle(payment.checkout_operations.last(), customer=payment.stripe_customer_id)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'SUCCEEDED')

    def test_admission_token_and_tuition_balance_share_the_product(self):
        self.assertEqual(self.reserve_token().status_code, 201)
        token = self.stripe_payment(10000, purpose='TOKEN', classes='0', collection_mode='FULL')
        self.assertEqual((token.amount, token.classes, token.purchase_id), (100, 0, None))
        self.assertIn('admission token', token.checkout_operations.get().request['payment_intent_data']['description'])
        self.settle_payment(token)
        self.assertFalse(Student.objects.exists())
        self.assertFalse(Purchase.objects.exists())
        self.assertEqual(Payment.objects.filter(purpose='TOKEN', status='SUCCEEDED').count(), 1)
        balance = self.stripe_payment(40000, collection_mode='FULL', classes='10')
        self.settle_payment(balance)
        self.assertEqual(Student.objects.get().total_class_quota, 10)
        self.assertEqual(balance.stripe_customer_id, token.stripe_customer_id)
        self.assertNotEqual(balance.stripe_payment_intent, token.stripe_payment_intent)

    def test_full_tuition_uses_the_shared_product(self):
        self.lead = self.new_lead(collection_mode='FULL')
        self.assertEqual(self.start().status_code, 201)
        self.settle_payment(self.stripe_payment(50000, collection_mode='FULL', classes='10'))
        self.assertEqual(Student.objects.get().total_class_quota, 10)

    def test_partial_tuition_and_remaining_balance_use_the_shared_product(self):
        self.assertEqual(self.start().status_code, 201)
        first = self.stripe_payment(30000)
        self.settle_payment(first)
        self.assertEqual(Student.objects.get().total_class_quota, 6)
        response = self.as_user(self.admin).post(f'/api/sales/purchases/{first.sale_id}/payments/', {
            'request_id': str(uuid.uuid4()), 'classes': '4'}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        balance = Payment.objects.get(pk=response.json()['payment']['id'])
        self.assert_checkout(balance.checkout_operations.get(), balance.stripe_customer_id, 20000)
        self.settle_payment(balance)
        self.assertEqual(Student.objects.get().total_class_quota, 10)

    def start_autopay(self, restart=False):
        self.lead = self.new_lead(collection_mode='AUTOPAY')
        self.assertEqual(self.start().status_code, 201)
        response = self.begin()
        self.assertEqual(response.status_code, 201, response.content)
        agreement = AutopayAgreement.objects.get(purchase__sale__enquiry=self.lead)
        payment = agreement.installments.get(position=0).payment
        initial = payment.checkout_operations.get()
        self.assert_checkout(initial, payment.stripe_customer_id, 10000)
        if restart:
            self.assertEqual(self.client.post(f'/api/sales/payments/{payment.pk}/expire/').status_code, 200)
            attempt_id = uuid.uuid4()
            response = self.client.post(f'/api/sales/autopay/{agreement.pk}/initial-checkout/',
                                        {'request_id': str(attempt_id)}, format='json')
            self.assertEqual(response.status_code, 200, response.content)
            initial = payment.checkout_operations.get(pk=attempt_id)
            self.assert_checkout(initial, payment.stripe_customer_id, 10000)
        self.assertEqual(initial.request['payment_intent_data']['setup_future_usage'], 'off_session')
        self.assertEqual(initial.request['consent_collection']['terms_of_service'], 'required')
        self.gateway.v1.payment_methods.retrieve.return_value = {'id': 'pm_fixture', 'type': 'card',
            'customer': payment.stripe_customer_id, 'livemode': True, 'card': {'brand': 'visa', 'last4': '4242'}}
        self.gateway.v1.payment_intents.retrieve.return_value = {'id': f'pi_{initial.pk.hex}', 'status': 'succeeded',
            'customer': payment.stripe_customer_id, 'livemode': True, 'amount_received': 10000, 'currency': 'aed',
            'payment_method': 'pm_fixture', 'setup_future_usage': 'off_session'}
        self.settle(initial, customer=payment.stripe_customer_id, consent={'terms_of_service': 'accepted'})
        agreement.refresh_from_db()
        self.assertEqual((agreement.collection_engine, agreement.setup_status), (billing.ENGINE, 'READY'))
        self.assertEqual(Student.objects.get(pk=agreement.purchase.sale.student_id).total_class_quota, 2)
        self.schedules.create.side_effect = lambda request, options: self.remote_schedule(agreement, request)
        return agreement

    def remote_schedule(self, agreement, request):
        phases = copy.deepcopy(request['phases'])
        for index, phase in enumerate(phases):
            phase['start_date'] = phases[index - 1]['end_date'] if index else request['start_date']
            item = phase['items'][0]
            item['price'] = item.pop('price_data')
        remote = {'id': f'sub_sched_{agreement.pk.hex}', 'subscription': None, 'customer': agreement.stripe_customer_id,
                  'livemode': True, 'status': 'not_started', 'metadata': request['metadata'], 'end_behavior': 'cancel',
                  'phases': phases, 'default_settings': request['default_settings']}
        self.schedules.retrieve.return_value = remote
        return remote

    def test_new_autopay_checkout_restart_and_all_schedule_phases(self):
        agreement = self.start_autopay(restart=True)
        old_terms = copy.copy(agreement)
        old_terms.stripe_product_id = TEST_PRODUCTS['TUITION']
        rows = list(agreement.installments.filter(position__gt=0).values('id', 'position', 'amount', 'due_at'))
        expected = billing.schedule_request(old_terms, rows)
        for phase in expected['phases']:
            phase['items'][0]['price_data']['product'] = LIVE_PRODUCT
        billing.provision(agreement.pk)
        billing.provision(agreement.pk)
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, agreement.stripe_product_id), ('PROVISIONED', LIVE_PRODUCT))
        self.assertEqual(agreement.billing_request, expected)
        self.schedules.create.assert_called_once_with(expected, options={'idempotency_key': f'eduport-billing-schedule-{agreement.pk}'})
        self.gateway.v1.payment_intents.create.assert_not_called()

    def test_manual_emi_checkout_uses_the_shared_product(self):
        agreement = self.start_autopay()
        admin = self.as_user(self.admin)
        response = admin.post(f'/api/sales/autopay/{agreement.pk}/convert/',
                              {'reason': 'Collect the remaining installments manually.'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        emi = agreement.installments.get(position=1)
        response = admin.post(f'/api/sales/purchases/{agreement.purchase.sale_id}/payments/',
                              {'request_id': str(uuid.uuid4()), 'installment_id': str(emi.pk)}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        payment = Payment.objects.get(emi=emi)
        operation = payment.checkout_operations.get()
        self.assert_checkout(operation, payment.stripe_customer_id, 15000)
        self.assertNotIn('setup_future_usage', operation.request['payment_intent_data'])
        self.settle_payment(payment)
        emi.refresh_from_db()
        self.assertEqual((emi.status, Student.objects.get().total_class_quota), ('PAID', 5))

    def hours_link(self):
        self.lead = self.new_lead(collection_mode='FULL')
        self.assertEqual(self.start().status_code, 201)
        response = self.collect(collection_mode='FULL', classes='10', amount='500')
        self.assertEqual(response.status_code, 201, response.content)
        student = Student.objects.get(sales__enquiry=self.lead)
        allocation = self.added(student)
        return student, f'/api/sales/additional-hours/{allocation["id"]}/stripe-links/'

    def test_new_additional_hours_uses_shared_product_and_its_own_ledger(self):
        student, url = self.hours_link()
        response = self.as_user(self.admin).post(url, {'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        operation = AdditionalHoursCheckout.objects.get()
        self.assert_checkout(operation, operation.stripe_customer_id, 15000)
        with override_settings(STRIPE_LIVE_MODE=False):
            baseline = additional_hours_stripe._request(operation.pk, operation.allocation, student.account, operation.amount)
        self.assertEqual(baseline['line_items'][0]['price_data']['product'], TEST_PRODUCTS['TUITION'])
        baseline['line_items'][0]['price_data']['product'] = LIVE_PRODUCT
        self.assertEqual(operation.request, baseline)
        self.settle(operation, customer=operation.stripe_customer_id)
        self.assertEqual(AdditionalHoursPayment.objects.get().amount, 150)
        student.refresh_from_db()
        self.assertEqual(student.total_class_quota, 13)

    def test_frozen_additional_hours_replays_or_adopts_the_original_request(self):
        for adopt in (False, True):
            with self.subTest(adopt=adopt):
                _, url = self.hours_link()
                request_id = uuid.uuid4()
                with mock.patch('sales.customers.product_for', return_value=TEST_PRODUCTS['TUITION']), mock.patch.object(
                    self.sessions, 'create', side_effect=stripe.APIConnectionError('Fixture response lost'),
                ) as create:
                    response = self.as_user(self.admin).post(url, {'request_id': str(request_id)}, format='json')
                self.assertEqual(response.status_code, 503, response.content)
                operation = AdditionalHoursCheckout.objects.get(pk=request_id)
                request, options = create.call_args.args[0], create.call_args.kwargs['options']
                self.assertEqual(request['line_items'][0]['price_data']['product'], TEST_PRODUCTS['TUITION'])
                remote = self.session_response(request)
                self.sessions.list.return_value = page([remote] if adopt else [])
                self.sessions.create.reset_mock()
                recovered = additional_hours_stripe.fulfill(request_id)
                if adopt:
                    self.sessions.create.assert_not_called()
                    self.assertEqual(recovered.stripe_checkout_id, remote['id'])
                else:
                    self.sessions.create.assert_called_once_with(request, options=options)
                self.assertEqual(recovered.request, operation.request)
                self.assertEqual(recovered.idempotency_key, operation.idempotency_key)
                self.sessions.list.return_value = page([])

    def lost_checkout(self, purpose):
        self.lead = self.new_lead()
        if purpose == 'TOKEN':
            self.assertEqual(self.reserve_token().status_code, 201)
            fields = {'purpose': 'TOKEN', 'classes': '0', 'collection_mode': 'FULL'}
        else:
            self.assertEqual(self.start().status_code, 201)
            fields = {}
        request_id = uuid.uuid4()
        with mock.patch('sales.customers.product_for', return_value=TEST_PRODUCTS[purpose]), mock.patch.object(
            self.sessions, 'create', side_effect=stripe.APIConnectionError('Fixture response lost'),
        ) as create:
            response = self.collect(method='STRIPE', request_id=str(request_id), **fields)
        self.assertEqual(response.status_code, 503, response.content)
        return StripeCheckoutOperation.objects.get(pk=request_id), create.call_args

    def test_frozen_tuition_and_token_checkouts_replay_or_adopt_without_rewriting(self):
        for purpose in TEST_PRODUCTS:
            for adopt in (False, True):
                with self.subTest(purpose=purpose, adopt=adopt):
                    operation, attempted = self.lost_checkout(purpose)
                    request, options = attempted.args[0], attempted.kwargs['options']
                    self.assertEqual(request['line_items'][0]['price_data']['product'], TEST_PRODUCTS[purpose])
                    remote = self.session_response(request)
                    self.sessions.list.return_value = page([remote] if adopt else [])
                    self.sessions.create.reset_mock()
                    bound = checkout.fulfill(operation.pk)
                    if adopt:
                        self.sessions.create.assert_not_called()
                        self.assertEqual(bound.stripe_checkout_id, remote['id'])
                    else:
                        self.sessions.create.assert_called_once_with(request, options=options)
                    self.assertEqual((bound.request, bound.idempotency_key), (operation.request, operation.idempotency_key))
                    self.gateway.v1.products.retrieve.assert_called_with(TEST_PRODUCTS[purpose])
                    self.sessions.list.return_value = page([])

    def pending_inline_token(self):
        # Freeze a request before fulfillment, as an earlier version could have done.
        self.lead = self.new_lead()
        self.assertEqual(self.reserve_token().status_code, 201)
        freeze = StripeCheckoutOperation.objects.create

        def freeze_legacy(**values):
            item = values['request']['line_items'][0]['price_data']
            item.pop('product')
            item['product_data'] = {'name': 'Historical token fixture'}
            return freeze(**values)

        with mock.patch.object(StripeCheckoutOperation.objects, 'create', side_effect=freeze_legacy), mock.patch.object(
            checkout, 'fulfill', side_effect=SalesError('STRIPE_UNAVAILABLE', 'Fixture cutover', 503),
        ):
            response = self.collect(method='STRIPE', purpose='TOKEN', classes='0', collection_mode='FULL')
        self.assertEqual(response.status_code, 503, response.content)
        return StripeCheckoutOperation.objects.get(payment__sale__enquiry=self.lead)

    def test_historical_inline_product_is_adopted_or_reviewed_without_a_create(self):
        for adopt in (False, True):
            with self.subTest(adopt=adopt):
                operation = self.pending_inline_token()
                if adopt:
                    customer_id = 'cus_historical_fixture'
                    # Keep the request marker emitted by the real Customer preparation.
                    self.gateway.v1.customers.create.side_effect = lambda params, options: {
                        **params, 'id': customer_id, 'livemode': True}
                    remote = self.session_response({**operation.request, 'customer': customer_id})
                    self.sessions.list.return_value = page([remote])
                    self.assertEqual(checkout.fulfill(operation.pk).stripe_checkout_id, remote['id'])
                    self.sessions.list.return_value = page([])
                else:
                    frozen = operation.request
                    with self.assertRaisesMessage(SalesError, 'could create a live Product'):
                        checkout.fulfill(operation.pk)
                    operation.refresh_from_db()
                    self.assertEqual(operation.status, 'REQUIRES_REVIEW')
                    self.assertEqual(operation.request, frozen)
                saved = StripeCheckoutOperation.objects.get(pk=operation.pk)
                self.assertEqual((saved.request, saved.idempotency_key), (operation.request, operation.idempotency_key))
                self.sessions.create.assert_not_called()

    @override_settings(STRIPE_LIVE_MODE=False, STRIPE_SECRET_KEY='sk_test_historical_inline_only')
    def test_historical_sandbox_inline_product_keeps_its_retry_behavior(self):
        operation = self.pending_inline_token()
        bound = checkout.fulfill(operation.pk)
        self.assertEqual((bound.status, bound.request), ('BOUND', operation.request))
        self.sessions.create.assert_called_once_with({**operation.request, 'customer': bound.payment.stripe_customer_id},
                                                    options={'idempotency_key': operation.idempotency_key})

    def test_frozen_billing_replays_or_adopts_with_the_original_product(self):
        for agreement_product, adopt in ((False, False), (True, False), (True, True)):
            with self.subTest(agreement_product=agreement_product, adopt=adopt):
                agreement = self.start_autopay()
                product_id = f'eduport_autopay_{agreement.pk.hex}' if agreement_product else TEST_PRODUCTS['TUITION']
                agreement.stripe_product_id = product_id
                rows = list(agreement.installments.filter(position__gt=0).values('id', 'position', 'amount', 'due_at'))
                agreement.billing_request = billing.schedule_request(agreement, rows)
                agreement.save(update_fields=['stripe_product_id', 'billing_request'])
                key = {'idempotency_key': f'eduport-billing-schedule-{agreement.pk}'}
                with mock.patch.object(self.schedules, 'create', side_effect=stripe.APIConnectionError('Fixture response lost')) as first:
                    billing.provision(agreement.pk)
                first.assert_called_once_with(agreement.billing_request, options=key)
                self.assertEqual(AutopayAgreement.objects.get(pk=agreement.pk).billing_status, 'UNKNOWN')
                self.schedules.create.reset_mock()
                remote = self.remote_schedule(agreement, agreement.billing_request)
                self.schedules.list.return_value = page([remote] if adopt else [])
                self.gateway.v1.products.retrieve.reset_mock()
                billing.provision(agreement.pk)
                saved = AutopayAgreement.objects.get(pk=agreement.pk)
                self.assertEqual((saved.billing_status, saved.stripe_product_id), ('PROVISIONED', product_id))
                self.assertEqual(saved.billing_request, agreement.billing_request)
                self.gateway.v1.products.retrieve.assert_not_called()
                if adopt:
                    self.schedules.create.assert_not_called()
                    self.assertEqual(saved.stripe_schedule_id, remote['id'])
                else:
                    self.assertEqual(self.schedules.create.call_args, first.call_args)

    def test_invalid_live_products_block_new_checkout_before_submission(self):
        for fields in ({'id': 'prod_wrong'}, {'active': False}, {'deleted': True}, {'livemode': False},
                       {'metadata': {'eduport_product': 'TOKEN'}}, None):
            with self.subTest(fields=fields):
                self.lead = self.new_lead()
                self.assertEqual(self.reserve_token().status_code, 201)
                retrieve = self.gateway.v1.products.retrieve
                retrieve.side_effect = missing_product() if fields is None else None
                if fields is not None:
                    retrieve.return_value = product_response(**fields)
                response = self.collect(method='STRIPE', purpose='TOKEN', classes='0', collection_mode='FULL')
                self.assertEqual(response.status_code, 409, response.content)
                self.assertEqual(response.json()['error'], 'STRIPE_CHECKOUT_REJECTED' if fields is None else 'CHECKOUT_REVIEW_REQUIRED')
                self.sessions.create.assert_not_called()

    def test_invalid_live_product_blocks_new_schedule_before_submission(self):
        agreement = self.start_autopay()
        self.gateway.v1.products.retrieve.side_effect = missing_product()
        billing.provision(agreement.pk)
        agreement.refresh_from_db()
        self.assertEqual((agreement.billing_status, agreement.stripe_product_id, agreement.billing_request), ('ERROR', '', {}))
        self.schedules.create.assert_not_called()
