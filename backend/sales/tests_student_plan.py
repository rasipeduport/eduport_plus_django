"""A student's tuition plan PDF for whoever schedules their sessions (sales.student_plan, StudentPlanPdfView).

The PDF is the quote of the plan in the student's quota, drawn by the quote's own renderer: one test draws it for
real, the rest stand the renderer in to see which quote it was asked for. Stripe is never reached.
"""
from unittest import mock

from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from students.models import Student
from . import tests_class_credits as credit_helpers, tests_student_finance as finance_helpers
from .payment_models import Purchase, Sale
from .tests_lifecycle import account as user_account
from .tests_quotes import QuoteTestCase


def plan_url(student):
    return f'/api/sales/students/{student.pk}/plan/pdf/?disposition=inline'


@override_settings(**credit_helpers.SETTINGS)
class StudentPlanPdfTests(QuoteTestCase, APITestCase):
    """Bridge Course plans (10 classes, AED 500), enrolled through a verified Stripe payment and given to self.mentor."""

    setUp = credit_helpers.ClassCreditTests.setUp
    new_lead = finance_helpers.StudentFinanceTests.new_lead
    url = finance_helpers.StudentFinanceTests.url
    start = finance_helpers.StudentFinanceTests.start
    stripe_transport = finance_helpers.StudentFinanceTests.stripe_transport
    event = finance_helpers.StudentFinanceTests.event
    webhook = finance_helpers.StudentFinanceTests.webhook
    link_for = finance_helpers.StudentFinanceTests.link_for
    transport = finance_helpers.StudentFinanceTests.transport
    paid = finance_helpers.StudentFinanceTests.paid
    enrolled = finance_helpers.StudentFinanceTests.enrolled
    as_user = finance_helpers.StudentFinanceTests.as_user
    purchase = finance_helpers.StudentFinanceTests.purchase
    receipt = finance_helpers.StudentFinanceTests.receipt

    def second_student(self):
        """Another child, enrolled the same way through their own quote, and given to the same mentor."""
        self.lead = self.new_lead(collection_mode='FULL')
        self.assertEqual(self.start().status_code, 201)
        payment = self.link_for(self.lead, self.gateway, classes='10', mode='FULL')
        self.assertEqual(self.paid(payment, self.gateway).status_code, 200)
        student = Sale.objects.get(enquiry=self.lead).student
        Student.objects.filter(pk=student.pk).update(mentor=self.mentor)
        return student

    def drawn(self, student, client=None):
        """The response, and the quote reference the stood-in renderer was asked to draw (None when it drew nothing)."""
        with mock.patch('sales.downloads.quote_pdf', return_value=b'%PDF-plan') as draw:
            response = (client or self.as_user()).get(plan_url(student))
        return response, (draw.call_args.args[4]['reference'] if draw.called else None)

    @staticmethod
    def initial_quote(student):
        return Purchase.objects.get(sale__student=student, is_initial=True).quote

    def test_the_mentor_sees_the_quote_of_the_plan_that_created_the_quota_drawn_for_real(self):
        self.enrolled()
        quote = self.initial_quote(self.student)
        response = self.as_user().get(plan_url(self.student))
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertTrue(response['Content-Disposition'].startswith(f'inline; filename="{quote.reference}-'), response['Content-Disposition'])
        self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_each_student_opens_their_own_plan(self):
        self.enrolled()
        first = self.student
        second = self.second_student()
        first_quote, second_quote = self.initial_quote(first), self.initial_quote(second)
        self.assertNotEqual(first_quote.pk, second_quote.pk)
        self.assertEqual(self.drawn(first)[1], first_quote.reference)
        self.assertEqual(self.drawn(second)[1], second_quote.reference)
        # The quote the enquiry shows last is not what decides: the plan in the student's quota is.
        self.assertEqual(self.drawn(first)[1], first_quote.reference)

    def test_an_additional_purchase_becomes_the_plan_only_once_its_classes_are_in_the_quota(self):
        self.enrolled()
        initial = self.initial_quote(self.student)
        sale_id = self.purchase(collection_mode='PARTIAL').json()['sale']['id']
        additional = Purchase.objects.get(sale_id=sale_id).quote
        # Bought but unpaid: nothing of it is in the quota, so the plan is still the initial one.
        self.assertEqual(self.drawn(self.student)[1], initial.reference)
        received = self.receipt(sale_id, classes='6', amount='300')
        self.assertEqual(received.status_code, 201, received.content)
        self.assertEqual(self.drawn(self.student)[1], additional.reference)

    def test_a_student_with_no_quoted_plan_gets_an_empty_answer_never_another_pdf(self):
        self.enrolled()
        sheet = Student.objects.create(profile=user_account('sheet_plan_learner', 'STUDENT'), student_code='EDP09101',
                                       full_name='Sheet Student', mentor=self.mentor, quota_source='SHEET', total_class_quota=12)
        response, drawn = self.drawn(sheet)
        self.assertEqual((response.status_code, response.json()['error'], drawn), (404, 'NO_PLAN_PDF', None))

    def test_only_whoever_schedules_the_students_sessions_may_open_it(self):
        self.enrolled()
        admin = user_account('plan_admin', 'ADMIN')
        tutor = user_account('plan_tutor', 'TUTOR')
        quote = self.initial_quote(self.student)
        self.assertEqual(self.drawn(self.student, self.as_user(admin))[1], quote.reference)
        # Another mentor's student does not exist for them; nothing is drawn.
        response, drawn = self.drawn(self.student, self.as_user(self.other_mentor))
        self.assertEqual((response.status_code, response.json()['error'], drawn), (404, 'NOT_FOUND', None))
        # Neither the BDE who sold the plan nor a tutor schedules sessions.
        for user in (self.bde, tutor):
            response, drawn = self.drawn(self.student, self.as_user(user))
            self.assertEqual((response.status_code, drawn), (403, None), user.role)
        response, drawn = self.drawn(self.student, APIClient())
        self.assertIn(response.status_code, (401, 403))
        self.assertIsNone(drawn)
