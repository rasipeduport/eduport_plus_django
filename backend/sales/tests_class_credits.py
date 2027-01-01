"""One class-credit rule for every student: each verified tuition payment adds its own classes to the quota, once.

Stripe transport is mocked throughout; no request leaves the test process.
"""
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal as D
from io import StringIO
from threading import Barrier
from unittest import mock

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, transaction
from django.db.models import F
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from students.models import Student
from . import additional_hours, class_credits, payments, quotes, services, student_finance
from . import tests_additional_hours as hours_helpers, tests_student_finance as finance_helpers
from .allocation_models import AdditionalHoursAllocation
from .credit_models import PaymentClassCredit
from .payment_models import Payment, Sale, StripeEvent
from .tests_lifecycle import account as user_account
from .tests_quotes import QuoteTestCase, lead_of

SETTINGS = dict(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only', STRIPE_LIVE_MODE=False,
                LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])


def ledger(student):
    return [(row.source, row.hours) for row in PaymentClassCredit.objects.filter(student=student).order_by('created_at', 'id')]


def old_rules(payment, source, student_id=None):
    """The crediting before the ledger existed: enrollment and AutoPay instalments added classes, recorded nowhere;
    any other payment after enrollment recorded money only."""
    if source == 'PAYMENT':
        return None
    student_id = student_id or Sale.objects.values_list('student_id', flat=True).get(pk=payment.sale_id)
    Student.objects.filter(pk=student_id).update(total_class_quota=F('total_class_quota') + payment.classes)
    return None


@override_settings(**SETTINGS)
class ClassCreditTests(QuoteTestCase, APITestCase):
    """Bridge Course plans (10 classes, AED 500), enrolled through a verified Stripe payment and given to self.mentor."""

    def setUp(self):
        finance_helpers.StudentFinanceTests.setUp(self)
        # Nothing here may reach Stripe: a webhook's charge lookup fails at once, as an unreachable Stripe would, and
        # the helpers that need a client patch their own (self.transport) over this one.
        patcher = mock.patch('sales.stripe_gateway.client', side_effect=RuntimeError('Stripe is not reachable from these tests'))
        patcher.start()
        self.addCleanup(patcher.stop)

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
    finance = finance_helpers.StudentFinanceTests.finance
    link = finance_helpers.StudentFinanceTests.link
    receipt = finance_helpers.StudentFinanceTests.receipt

    def quota(self):
        return Student.objects.get(pk=self.student.pk).total_class_quota

    def summary(self):
        return self.finance().json()['summary']

    def link_payment(self, sale_id, classes):
        response = self.link(sale_id, classes)
        self.assertEqual(response.status_code, 201, response.content)
        return Payment.objects.get(pk=response.json()['payment']['id'])

    # --- normal enrollment and the initial plan --------------------------------

    def test_the_enrolling_payment_credits_its_classes_once_with_a_ledger_row(self):
        from invitations.models import Invitation
        first = self.enrolled(mode='PARTIAL', classes='6')
        row = PaymentClassCredit.objects.get()
        self.assertEqual((row.payment_id, row.student_id, row.source, row.hours, row.quota_before, row.quota_after),
                         (first.pk, self.student.pk, 'ENROLLMENT', D(6), D(0), D(6)))
        self.assertEqual(self.quota(), D(6))
        # Stripe delivers the success again under another event: nothing more is credited.
        self.assertEqual(self.paid(first, self.gateway).status_code, 200)
        self.assertEqual((self.quota(), PaymentClassCredit.objects.count()), (D(6), 1))
        # Enrollment still issues the Learn login and its invitation.
        invitation = Invitation.objects.get(student=self.student)
        self.assertEqual((invitation.status, invitation.account_id, self.student.profile.role), ('PENDING', self.student.profile_id, 'STUDENT'))

    def test_balance_payments_after_enrollment_credit_exactly_their_classes(self):
        self.enrolled(mode='PARTIAL', classes='6')
        sale = Sale.objects.get(kind='NEW')
        link = self.link_payment(sale.pk, '2')
        # An open link credits nothing.
        self.assertEqual((self.quota(), class_credits.is_credited(link)), (D(6), False))
        self.assertEqual(self.paid(link, self.gateway).status_code, 200)
        self.assertEqual(self.quota(), D(8))
        receipt = self.receipt(sale.pk, classes='2', amount='100')
        self.assertEqual(receipt.status_code, 201, receipt.content)
        self.assertEqual(self.quota(), D(10))
        self.assertEqual(ledger(self.student), [('ENROLLMENT', D(6)), ('PAYMENT', D(2)), ('PAYMENT', D(2))])
        summary = self.summary()
        self.assertEqual((summary['purchased_classes'], summary['paid_classes'], summary['pending_classes'], summary['class_quota'],
                          summary['classes_not_credited']), ('10', '10', '0', '10', '0'))
        state = self.as_user().get(f'/api/sales/purchases/{sale.pk}/').json()
        self.assertEqual([row['classes_credited'] for row in state['payments']], [True, True, True])

    # --- New Purchase ----------------------------------------------------------

    def test_a_new_purchase_paid_in_parts_credits_each_part_when_it_succeeds(self):
        self.enrolled()
        sale_id = self.purchase(collection_mode='PARTIAL').json()['sale']['id']
        summary = self.summary()
        self.assertEqual((summary['purchased_classes'], summary['paid_classes'], summary['pending_classes'], summary['class_quota']),
                         ('20', '10', '10', '10'))
        first = self.receipt(sale_id, classes='6', amount='300')
        self.assertEqual(first.status_code, 201, first.content)
        summary = self.summary()
        self.assertEqual((summary['paid_classes'], summary['pending_classes'], summary['class_quota'], summary['classes_not_credited']),
                         ('16', '4', '16', '0'))
        second = self.link_payment(sale_id, '4')
        self.assertEqual(second.amount, D(200))  # The stored allocation: 4 classes, priced by the purchase.
        self.assertEqual(self.quota(), D(16))
        event = self.event(second)
        self.assertEqual(self.webhook(event).status_code, 200)
        self.assertEqual(self.quota(), D(20))
        # The same event again, and another event for the same Checkout: no second credit.
        self.assertEqual(self.webhook(event).status_code, 200)
        self.assertEqual(self.paid(second, self.gateway).status_code, 200)
        self.assertEqual(self.quota(), D(20))
        self.assertEqual(ledger(self.student), [('ENROLLMENT', D(10)), ('PAYMENT', D(6)), ('PAYMENT', D(4))])
        summary = self.summary()
        self.assertEqual((summary['purchased_classes'], summary['paid_classes'], summary['pending_classes'], summary['class_quota']),
                         ('20', '20', '0', '20'))
        history = self.as_user().get(f'/api/sales/students/{self.student.pk}/payments/').json()['results']
        self.assertEqual([(row['payment_type'], row['classes_credited']) for row in history],
                         [('ADDITIONAL', True), ('ADDITIONAL', True), ('INITIAL', True)])

    def test_failed_expired_and_unverified_payments_credit_nothing_and_a_later_success_does(self):
        self.enrolled()
        sale_id = self.purchase(collection_mode='PARTIAL').json()['sale']['id']
        expired = self.link_payment(sale_id, '4')
        self.assertEqual(self.webhook(self.event(expired, event_type='checkout.session.expired')).status_code, 200)
        expired.refresh_from_db()
        self.assertEqual((expired.status, self.quota()), ('EXPIRED', D(10)))
        failed = self.link_payment(sale_id, '4')
        self.assertEqual(self.webhook(self.event(failed, event_type='checkout.session.async_payment_failed')).status_code, 200)
        failed.refresh_from_db()
        self.assertEqual((failed.status, self.quota()), ('FAILED', D(10)))
        # Completed but not paid, and an unsigned delivery: still nothing.
        self.webhook(self.event(failed, payment_status='unpaid'))
        self.webhook(self.event(failed, event_type='checkout.session.async_payment_succeeded'), valid=False)
        failed.refresh_from_db()
        self.assertEqual((failed.status, self.quota(), PaymentClassCredit.objects.count()), ('FAILED', D(10), 1))
        # Paid after all: credited at that point, once.
        self.assertEqual(self.webhook(self.event(failed, event_type='checkout.session.async_payment_succeeded')).status_code, 200)
        failed.refresh_from_db()
        self.assertEqual((failed.status, self.quota()), ('SUCCEEDED', D(14)))
        self.assertEqual(ledger(self.student), [('ENROLLMENT', D(10)), ('PAYMENT', D(4))])

    def test_a_payment_intent_already_credited_never_credits_another_payment(self):
        self.enrolled()
        sale_id = self.purchase(collection_mode='PARTIAL').json()['sale']['id']
        first = self.link_payment(sale_id, '4')
        self.assertEqual(self.paid(first, self.gateway).status_code, 200)
        first.refresh_from_db()
        second = self.link_payment(sale_id, '6')
        self.webhook(self.event(second, payment_intent=first.stripe_payment_intent))
        second.refresh_from_db()
        self.assertEqual((second.status, self.quota(), PaymentClassCredit.objects.count()), ('PENDING', D(14), 2))
        self.assertEqual(StripeEvent.objects.filter(error='PaymentIntent was already credited.').count(), 1)

    def test_the_ledger_is_history_and_always_matches_its_payment(self):
        first = self.enrolled()
        row = PaymentClassCredit.objects.get()
        with self.assertRaises(DatabaseError), transaction.atomic():
            PaymentClassCredit.objects.filter(pk=row.pk).update(hours=D(9))
        with self.assertRaises(DatabaseError), transaction.atomic():
            PaymentClassCredit.objects.filter(pk=row.pk).delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            PaymentClassCredit.objects.create(payment=first, student=self.student, hours=D(10), source='PAYMENT',
                                              quota_before=D(10), quota_after=D(20))
        pending = self.link_payment(self.purchase().json()['sale']['id'], '10')
        with self.assertRaises(DatabaseError), transaction.atomic():
            PaymentClassCredit.objects.create(payment=pending, student=self.student, hours=D(10), source='PAYMENT',
                                              quota_before=D(10), quota_after=D(20))
        self.assertEqual((PaymentClassCredit.objects.count(), self.quota()), (1, D(10)))

    def test_a_profile_edit_never_writes_back_a_quota_credited_meanwhile(self):
        self.enrolled()
        from students import views as student_views
        real_scope, calls = student_views.scope_students, []

        def credit_meanwhile(queryset, user, request=None, **kwargs):
            # A payment credits 4 classes after the edit read the student and before it saves.
            if not calls:
                Student.objects.filter(pk=self.student.pk).update(total_class_quota=F('total_class_quota') + 4)
            calls.append(1)
            return real_scope(queryset, user, request, **kwargs)
        with mock.patch('students.views.scope_students', side_effect=credit_meanwhile):
            response = self.as_user(self.admin).put('/api/students/', {'id': str(self.student.pk), 'school_name': 'Riverside School'},
                                                    format='json')
        self.assertEqual(response.status_code, 200, response.content)
        student = Student.objects.get(pk=self.student.pk)
        self.assertEqual((student.school_name, student.total_class_quota, len(calls)), ('Riverside School', D(14), 1))

    def test_a_verified_checkout_takes_the_parent_email_before_the_classes(self):
        # The enquiry (Lead) is locked before the Student, as an identity correction locks them.
        from . import student_accounts
        self.enrolled()
        payment = self.link_payment(self.purchase().json()['sale']['id'], '10')
        order, real_capture, real_credit = [], student_accounts.capture_checkout_email, class_credits.credit

        def capture(*args, **kwargs):
            order.append('email')
            return real_capture(*args, **kwargs)

        def credit(*args, **kwargs):
            order.append('credit')
            return real_credit(*args, **kwargs)
        with mock.patch('sales.student_accounts.capture_checkout_email', side_effect=capture), \
                mock.patch('sales.class_credits.credit', side_effect=credit):
            self.assertEqual(self.paid(payment, self.gateway).status_code, 200)
        self.assertEqual((order, self.quota()), (['email', 'credit'], D(20)))

    def test_an_ordinary_students_row_carries_no_historical_hours(self):
        self.enrolled()
        rows = self.as_user().get('/api/students/').json()
        row = next(row for row in rows if row['id'] == str(self.student.pk))
        self.assertNotIn('historical_attended_hours', row)
        self.assertNotIn('historical_attended_hours', self.as_user().get(f'/api/students/{self.student.pk}/profile/').json()['stats']['quota'])

    # --- payments verified before the ledger ------------------------------------

    def test_payments_recorded_money_only_before_the_ledger_stay_uncredited_until_reconciled(self):
        # History made under the earlier rules: enrollment credited, a balance and an additional purchase money only.
        with mock.patch('sales.class_credits.credit', side_effect=old_rules):
            self.enrolled(mode='PARTIAL', classes='6')
            sale = Sale.objects.get(kind='NEW')
            self.assertEqual(self.receipt(sale.pk, classes='4', amount='200').status_code, 201)
            additional = self.purchase().json()['sale']['id']
            self.assertEqual(self.paid(self.link_payment(additional, '10'), self.gateway).status_code, 200)
        self.assertEqual((self.quota(), PaymentClassCredit.objects.count()), (D(6), 0))

        missing = class_credits.backfill_rows(apps)
        self.assertEqual([(Payment.objects.get(pk=row.payment_id).sale.kind, row.hours) for row in missing], [('NEW', D(6))])
        self.assertEqual(sorted((payment.sale.kind, payment.classes) for payment in class_credits.uncredited_payments()),
                         [('ADDITIONAL', D(10)), ('NEW', D(4))])
        out, err = StringIO(), StringIO()
        call_command('report_uncredited_payments', stdout=out, stderr=err)
        self.assertIn('2 payment(s) recorded money only, 14 classes in all.', out.getvalue())
        self.assertIn('BALANCE (NEW) 4 classes', out.getvalue())
        self.assertIn('ADDITIONAL (ADDITIONAL) 10 classes', out.getvalue())
        self.assertIn('1 payment(s) credited by the earlier rules have no ledger row', err.getvalue())
        csv_out = StringIO()
        call_command('report_uncredited_payments', '--csv', stdout=csv_out, stderr=StringIO())
        self.assertEqual(len(csv_out.getvalue().strip().splitlines()), 3)

        # Recording what the earlier rules credited changes no quota, and only once.
        call_command('backfill_payment_class_credits', stdout=StringIO())
        self.assertEqual(PaymentClassCredit.objects.count(), 0)
        call_command('backfill_payment_class_credits', '--apply', stdout=StringIO())
        call_command('backfill_payment_class_credits', '--apply', stdout=StringIO())
        self.assertEqual((ledger(self.student), self.quota()), ([('BACKFILL', D(6))], D(6)))
        row = PaymentClassCredit.objects.get()
        self.assertEqual((row.quota_before, row.quota_after), (None, None))

        # The money-only payments stay uncredited and visible; nothing credits them automatically.
        summary = self.summary()
        self.assertEqual((summary['paid_classes'], summary['class_quota'], summary['classes_not_credited']), ('20', '6', '14'))
        eligibility = additional_hours.eligibility(Student.objects.get(pk=self.student.pk))
        self.assertIn('PAID_CLASSES_NOT_CREDITED', [problem['code'] for problem in eligibility['problems']])
        # A payment verified now credits as every payment does.
        new = self.purchase(collection_mode='PARTIAL').json()['sale']['id']
        self.assertEqual(self.receipt(new, classes='6', amount='300').status_code, 201)
        self.assertEqual(self.quota(), D(12))
        self.assertEqual(self.summary()['classes_not_credited'], '14')
        self.assertEqual(len(class_credits.uncredited_payments()), 2)


@override_settings(**SETTINGS)
class AdditionalHoursQuotaTests(QuoteTestCase, APITestCase):
    """Additional Hours keep their own ledger: added at once, collected later, never credited again."""
    setUp = hours_helpers.AdditionalHoursTests.setUp
    payment_setup = hours_helpers.AdditionalHoursTests.payment_setup
    new_lead = hours_helpers.AdditionalHoursTests.new_lead
    payload = hours_helpers.AdditionalHoursTests.payload
    as_user = hours_helpers.AdditionalHoursTests.as_user
    enroll = hours_helpers.AdditionalHoursTests.enroll
    plan = hours_helpers.AdditionalHoursTests.plan
    add = hours_helpers.AdditionalHoursTests.add
    added = hours_helpers.AdditionalHoursTests.added
    pay = hours_helpers.AdditionalHoursTests.pay
    quota = hours_helpers.AdditionalHoursTests.quota

    def book(self, student, hours, start):
        """A series of two-hour classes (a last one of ``hours % 2``), booked by the student's mentor."""
        lengths = [2] * int(hours // 2) + ([float(hours % 2)] if hours % 2 else [])
        items = [{'start_time': (start + timedelta(days=index)).isoformat(), 'duration_hours': length}
                 for index, length in enumerate(lengths)]
        return self.as_user(self.mentor).post('/api/sessions/', {
            'student_id': str(student.pk), 'base_title': 'Algebra', 'series': len(items) > 1, 'items': items}, format='json')

    def test_added_hours_are_usable_at_once_and_collecting_them_never_credits_again(self):
        student = self.enroll()
        Student.objects.filter(pk=student.pk).update(tutor=self.tutor)
        allocation = self.added(student, hours='5', amount='250')
        self.assertEqual(self.quota(student), D(15))
        quota = additional_hours.reconciliation(Student.objects.get(pk=student.pk))
        self.assertEqual((quota['quota'], quota['credited_plan_classes'], quota['additional_hours'], quota['expected_quota'],
                          quota['reconciles']), ('15', '10', '5', '15', True))
        profile = self.as_user(self.mentor).get(f'/api/students/{student.pk}/profile/').json()
        self.assertEqual((profile['student']['additional_hours'], profile['stats']['quota']['remaining_hours']),
                         ({'active_hours': '5', 'payment_pending_hours': '5'}, 15.0))
        # The hours are usable before anything is paid: 14 of the 15 hours booked, then 2 more refused.
        start = timezone.now() + timedelta(days=2)
        self.assertEqual(self.book(student, 14, start).status_code, 200)
        refused = self.book(student, 2, start + timedelta(days=30))
        self.assertEqual(refused.status_code, 400)
        self.assertIn('only 1.00 remain', refused.json()['error'])
        # Past its due date with nothing paid (set directly: the API only takes today or later): overdue, the hours stay.
        AdditionalHoursAllocation.objects.filter(pk=allocation['id']).update(due_date=timezone.localdate() - timedelta(days=3))
        state = self.as_user(self.mentor).get(f'/api/sales/additional-hours/{allocation["id"]}/').json()
        self.assertEqual((state['status'], state['overdue'], state['outstanding_amount'], self.quota(student)),
                         ('PENDING', True, '250', D(15)))
        # Collected: the amount is received and nothing is owed; the quota does not move.
        self.assertEqual(self.pay(allocation['id'], amount='250').status_code, 201)
        state = self.as_user(self.mentor).get(f'/api/sales/additional-hours/{allocation["id"]}/').json()
        self.assertEqual((state['status'], state['overdue'], state['outstanding_amount'], self.quota(student)),
                         ('PAID', False, '0', D(15)))
        profile = self.as_user(self.mentor).get(f'/api/students/{student.pk}/profile/').json()
        self.assertEqual(profile['student']['additional_hours'], {'active_hours': '5', 'payment_pending_hours': '0'})
        self.assertTrue(additional_hours.reconciliation(Student.objects.get(pk=student.pk))['reconciles'])
        # Finance keeps them apart: plan classes only, and no tuition credit for them.
        summary = self.as_user(self.mentor).get(f'/api/sales/students/{student.pk}/finance/').json()['summary']
        self.assertEqual((summary['purchased_classes'], summary['paid_classes'], summary['class_quota']), ('10', '10', '15'))
        self.assertEqual(ledger(student), [('ENROLLMENT', D(10))])
        out = StringIO()
        call_command('check_class_quota', '--strict', stdout=out)
        self.assertIn('0 mismatch(es)', out.getvalue())


@override_settings(LEARN_INVITATION_KEYS=SETTINGS['LEARN_INVITATION_KEYS'])
class ClassCreditConcurrencyTests(QuoteTestCase, TransactionTestCase):
    """Two requests for the same payment at once: one credit."""

    def setUp(self):
        self.make_world()
        from django.contrib.auth.models import Group, Permission
        from accounts.models import RoleGroup
        for role, codenames in (('BDE', ['manage_initial_sales']), ('MENTOR', ['create_additional_purchases'])):
            group, _ = Group.objects.get_or_create(name=f'class-credit-{role.lower()}s')
            RoleGroup.objects.update_or_create(role=role, defaults={'group': group})
            group.permissions.add(*Permission.objects.filter(content_type__app_label='accounts', codename__in=codenames))
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = override_settings(MEDIA_ROOT=self.tmp.name)
        self.storage.enable(); self.addCleanup(self.storage.disable); self.addCleanup(self.tmp.cleanup)
        services.create_pricing_version(self.admin, {'currency': 'AED', 'standard_fee': D(60), 'offer_fee': D(50),
                                                    'single_payment_percent': D(0), 'single_payment_plan_types': [], 'note': ''})
        lead = lead_of(self.bde, 'Concurrent Credit', '507100001')
        lead.parent_email = 'credit-parent@phase1.test'; lead.save(update_fields=['parent_email'])
        quotes.create_quote(self.bde, {'collection_mode': 'FULL', 'syllabus': self.bridge.pk, 'revision': 1,
                                       'plan_type': 'BRIDGE_COURSE', 'lead': lead.pk})
        payments.start_sale(self.bde, lead.pk, {'kind': 'NEW'})
        payments.collect(self.bde, lead.pk, self.receipt(D(10), D(500)))
        self.mentor = user_account('credit_mentor', 'MENTOR')
        self.student = Student.objects.get()
        Student.objects.filter(pk=self.student.pk).update(mentor=self.mentor)
        from . import additional_purchases
        self.sale = additional_purchases.create(self.mentor, self.student.pk, {
            'syllabus': self.bridge.pk, 'revision': 1, 'plan_type': 'BRIDGE_COURSE', 'collection_mode': 'PARTIAL',
            'request_id': uuid.uuid4()})

    def receipt(self, classes, amount, request_id=None):
        return {'request_id': request_id or uuid.uuid4(), 'purpose': 'TUITION', 'method': 'TRANSFER', 'classes': classes,
                'amount': amount, 'collection_mode': 'FULL', 'payment_date': timezone.localdate(), 'received_confirmed': True,
                'proof': SimpleUploadedFile('receipt.png', b'\x89PNG\r\n\x1a\n' + b'0' * 20)}

    def parallel(self, *calls):
        barrier = Barrier(len(calls))

        def run(call):
            close_old_connections()
            try:
                barrier.wait(timeout=15)
                return str(call().pk)
            except services.SalesError as exc:
                return exc.code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            return list(pool.map(run, calls))

    def test_the_same_receipt_sent_twice_at_once_is_one_payment_and_one_credit(self):
        request_id = uuid.uuid4()
        data = lambda: {**self.receipt(D(6), D(300), request_id), 'collection_mode': 'PARTIAL'}  # noqa: E731
        results = self.parallel(lambda: student_finance.collect(self.mentor, self.sale.pk, data()),
                                lambda: student_finance.collect(self.mentor, self.sale.pk, data()))
        self.assertEqual(len(set(results)), 1, results)
        self.assertEqual((Payment.objects.filter(sale=self.sale).count(), PaymentClassCredit.objects.filter(source='PAYMENT').count()), (1, 1))
        self.assertEqual(Student.objects.get().total_class_quota, D(16))

    def test_two_different_receipts_at_once_credit_their_own_classes_once_each(self):
        results = self.parallel(lambda: student_finance.collect(self.mentor, self.sale.pk, {**self.receipt(D(6), D(300)), 'collection_mode': 'PARTIAL'}),
                                lambda: student_finance.collect(self.mentor, self.sale.pk, {**self.receipt(D(6), D(300)), 'collection_mode': 'PARTIAL'}))
        # The second waits for the first, then finds only 4 classes left to collect.
        self.assertEqual(sorted(len(value) > 30 for value in results), [False, True], results)
        self.assertEqual(Student.objects.get().total_class_quota, D(16))
        self.assertEqual(sorted(PaymentClassCredit.objects.values_list('source', 'hours')), [('ENROLLMENT', D(10)), ('PAYMENT', D(6))])
