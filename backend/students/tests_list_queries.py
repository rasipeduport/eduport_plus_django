"""
GET /api/students/ reads what its rows show from other tables for every student
at once (students.services.row_details). It once read them student by student,
about 950 queries for 310 students.
"""
from decimal import Decimal as D
from unittest import mock

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from sales import tests_additional_hours as hours_helpers
from sales import tests_autopay as autopay_helpers
from sales.payment_models import Payment
from sales.tests_lifecycle import account
from sales.tests_quotes import QuoteTestCase

from .models import Student, StudentOpeningBalance

STUDENTS = '/api/students/'


@override_settings(**hours_helpers.SETTINGS, STRIPE_PUBLISHABLE_KEY='pk_test_unit_only',
                   AUTOPAY_TERMS_URL='https://eduport.test/autopay-terms', SALES_BILLING_TIMEZONE='Asia/Dubai')
class StudentListQueryTests(QuoteTestCase, APITestCase):
    # Bridge Course plans (10 classes, AED 500), sold as the sales tests sell them.
    _hours = hours_helpers.AdditionalHoursTests
    _autopay = autopay_helpers.AutopayTests
    payment_setup, new_lead, payload = _hours.payment_setup, _hours.new_lead, _hours.payload
    as_user, enroll, plan, add, added, pay = _hours.as_user, _hours.enroll, _hours.plan, _hours.add, _hours.added, _hours.pay
    url, start, webhook = _autopay.url, _autopay.start, _autopay.webhook
    schedule, preview, begin, transport = _autopay.schedule, _autopay.preview, _autopay.begin, _autopay.transport
    checkout_event = _autopay.checkout_event

    def setUp(self):
        engine = mock.patch('sales.autopay.DEFAULT_COLLECTION_ENGINE', 'LEGACY_PI')
        engine.start()
        self.addCleanup(engine.stop)
        self.payment_setup()
        self.mentor = account('list_mentor', 'MENTOR')
        self.tutor = account('list_tutor', 'TUTOR')
        self.gateway, _, _ = self.transport()
        # Every family is a Stripe Customer of its own.
        self.customers = 0

        def customer(params, options):
            self.customers += 1
            return {'id': f'cus_list_{self.customers}', 'livemode': False, **params}
        self.gateway.v1.customers.create.side_effect = customer

    # --- one student of each kind ---------------------------------------------

    def prefilled(self, number, hours):
        """Imported with hours attended before Eduport Plus; Expired with no restore_status, so their sign-in decides it."""
        student = Student.objects.create(
            profile=account(f'list_prefilled_{number}', 'STUDENT'), student_code=f'OLD{number:03d}', full_name=f'Prefilled {number}',
            quota_source='PAYMENTS', status='EXPIRED', mentor=self.mentor, tutor=self.tutor)
        StudentOpeningBalance.objects.create(student=student, paid_hours=D(0), attended_hours=D(hours), source='LEGACY_PREFILL')
        return student

    def with_additional_hours(self, hours, paid=False):
        student = self.enroll()
        allocation = self.added(student, hours=hours, amount='150')
        if paid:
            self.assertEqual(self.pay(allocation['id'], amount='150').status_code, 201)
        return student

    def on_autopay(self, first, second):
        """Enrolled by paying the first of four collections: ``first`` classes now, then ``second``, 3 and 2."""
        self.lead = self.new_lead(collection_mode='AUTOPAY')
        self.assertEqual(self.start().status_code, 201)
        data = self.schedule()
        data['initial_classes'], data['installments'][0]['classes'] = first, second
        with mock.patch('sales.stripe_gateway.client', return_value=self.gateway):
            response = self.begin(data)
            self.assertEqual(response.status_code, 201, response.content)
            payment = Payment.objects.get(sale__enquiry=self.lead)
            event = self.checkout_event(payment)
            self.gateway.v1.payment_methods.retrieve.return_value = {
                'id': 'pm_autopay', 'type': 'card', 'customer': payment.stripe_customer_id, 'livemode': False,
                'card': {'brand': 'visa', 'last4': '4242'}}
            self.gateway.v1.payment_intents.retrieve.return_value = {
                'id': event['data']['object']['payment_intent'], 'status': 'succeeded', 'customer': payment.stripe_customer_id,
                'currency': 'aed', 'amount_received': int(payment.amount) * 100, 'setup_future_usage': 'off_session',
                'payment_method': 'pm_autopay', 'livemode': False}
            self.assertEqual(self.webhook(event).status_code, 200)
        return Student.objects.get(sales__enquiry=self.lead)

    # --- reading the list -----------------------------------------------------

    def listed(self, user=None, query=''):
        """(rows by student id, the number of queries they took)."""
        client = self.as_user(user or self.admin)
        with CaptureQueriesContext(connection) as captured:
            response = client.get(STUDENTS + query)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        return {row['id']: row for row in (body['results'] if query else body)}, len(captured)

    def test_more_students_cost_no_more_queries(self):
        self.prefilled(1, '4')
        self.with_additional_hours('3')
        self.on_autopay('2', '3')
        _, few = self.listed()
        _, few_paged = self.listed(query='?page=1&page_size=50')
        for number in (2, 3, 4):
            self.prefilled(number, '6')
        self.with_additional_hours('2', paid=True)
        self.on_autopay('1.5', '3.5')
        rows, many = self.listed()
        self.assertEqual(len(rows), 8)
        self.assertEqual(many, few)
        self.assertEqual(self.listed(query='?page=1&page_size=50')[1], few_paged)

    def test_each_row_carries_its_own_students_details(self):
        first, second = self.prefilled(1, '4'), self.prefilled(2, '61.5')
        owed, paid = self.with_additional_hours('3'), self.with_additional_hours('2', paid=True)
        slow, slower = self.on_autopay('2', '3'), self.on_autopay('1.5', '3.5')
        plain = self.enroll()
        sheet = Student.objects.create(profile=account('list_sheet', 'STUDENT'), student_code='SHEET001', full_name='Sheet')
        rows, _ = self.listed()

        def shown(key):
            return {pk: row[key] for pk, row in rows.items() if key in row}

        self.assertEqual(shown('historical_attended_hours'), {str(first.pk): 4, str(second.pk): 61.5})
        self.assertEqual(shown('additional_hours'), {
            str(owed.pk): {'active_hours': '3', 'payment_pending_hours': '3'},
            str(paid.pk): {'active_hours': '2', 'payment_pending_hours': '0'}})
        # AED 500, less the 2 classes (AED 100) and the 1.5 (AED 75) each has paid; the first EMI is next.
        self.assertEqual({pk: (plan['status'], plan['remaining_amount'], plan['next_collection_at'])
                          for pk, plan in shown('autopay').items()}, {
            str(student.pk): ('ACTIVE', remaining, self.plan(student).autopay.installments.get(position=1).due_at.isoformat())
            for student, remaining in ((slow, '400'), (slower, '425'))})
        self.assertEqual({pk: (plan['plan_type'], plan['purchased_classes'], plan['paid_classes'])
                          for pk, plan in shown('learning_plan').items()}, {
            str(owed.pk): ('BRIDGE_COURSE', '10', '13'), str(paid.pk): ('BRIDGE_COURSE', '10', '12'),
            str(slow.pk): ('BRIDGE_COURSE', '10', '2'), str(slower.pk): ('BRIDGE_COURSE', '10', '1.5'),
            str(plain.pk): ('BRIDGE_COURSE', '10', '10')})
        positions = [chapter['position'] for chapter in rows[str(plain.pk)]['learning_plan']['chapters']]
        self.assertEqual((len(positions), positions), (10, sorted(positions)))
        self.assertIn(str(sheet.pk), rows)

        # The profile shows the same row.
        for pk, row in rows.items():
            self.assertEqual(self.as_user(self.admin).get(f'{STUDENTS}{pk}/profile/').json()['student'], row)
