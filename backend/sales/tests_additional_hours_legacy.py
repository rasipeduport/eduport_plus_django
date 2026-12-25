"""Additional hours for prefilled students, against their imported history (sales.additional_hours, sales.0029).

The students are imported the way the real import does it -- with the enrollment and recurring sales sheets
(students.tests_legacy_history's fixtures). A regular enrolled student stands beside them: their plan-based
additional hours must stay exactly as they were. Stripe is mocked; no request leaves the test process.
"""
import uuid
from decimal import Decimal as D
from io import StringIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from activity.models import ActivityLog
from students import tests_legacy_history as history_tests
from students.models import Student
from . import additional_hours
from . import tests_additional_hours as hours_tests
from . import tests_additional_hours_stripe as stripe_tests
from . import tests_payments as payment_helpers
from .account_models import StudentAccount
from .allocation_models import AdditionalHoursAllocation, AdditionalHoursCheckout, AdditionalHoursPayment
from .payment_models import Sale
from .student_accounts import next_reference
from .tests_additional_hours import PNG, SETTINGS, in_days
from .tests_lifecycle import account as user_account
from .tests_quotes import QuoteTestCase

COHORT = history_tests.COHORT
# EDP00051 paid 40 hours (six imported payments, AED 1400) and attended 94: 54 hours beyond, as the real EDP00039.
OWING = {**COHORT[1], 'attended_classes': 94, 'attended_beyond_paid_hours': 54, 'status': 'EXPIRED',
         'status_reason': 'Imported from verified One-on-One legacy student data. Original status: Expired.'}
HISTORY_PLAN = {'kind': 'HISTORICAL', 'kind_label': 'Imported history', 'quote_reference': None, 'syllabus': None,
                'plan_type': None, 'plan_type_label': None}


@override_settings(**SETTINGS)
class LegacyAdditionalHoursTests(QuoteTestCase, APITestCase):
    # The fixtures, borrowed through their modules: a test class bound to a name here would run its tests again.
    _imported, _regular = history_tests.LegacyHistoryTests, hours_tests.AdditionalHoursTests
    payment_setup, new_lead, payload = _imported.payment_setup, _imported.new_lead, _regular.payload
    setUp, file, as_user, counts, student = _imported.setUp, _imported.file, _imported.as_user, _imported.counts, _imported.student
    sheet, sheets, command = _imported.sheet, _imported.sheets, _imported.command
    enroll, plan, pay, quota = _regular.enroll, _regular.plan, _regular.pay, _regular.quota
    webhook = payment_helpers.InitialPaymentTests.webhook

    def history(self, student):
        return Sale.objects.get(student=student, kind='HISTORICAL')

    def url(self, student):
        return f'/api/sales/students/{student.pk}/additional-hours/'

    def add(self, student, user=None, **extra):
        history = extra.pop('imported_history', None) or str(self.history(student).pk)
        body = {'request_id': str(uuid.uuid4()), 'imported_history': history, 'hours': '54', 'amount': '1890',
                'due_date': in_days(14), 'reason': 'Hours attended beyond those paid, before Eduport Plus.', **extra}
        return self.as_user(user or self.admin).post(self.url(student), body, format='json')

    def regular_add(self, student, **extra):
        """Hours against the regular student's plan, exactly as the plan-based tests add them."""
        return hours_tests.AdditionalHoursTests.add(self, student, **extra)

    def added(self, student, **extra):
        response = self.add(student, **extra)
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def remaining(self, student):
        return self.as_user(self.mentor).get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']['remaining_hours']

    def allocate(self, student, hours=D(1), **fields):
        """Written straight to the database, past every workflow: only the database's own rules apply."""
        quota = Student.objects.get(pk=student.pk).total_class_quota
        Student.objects.filter(pk=student.pk).update(total_class_quota=quota + hours)
        return AdditionalHoursAllocation.objects.create(
            reference=f'AH-9{uuid.uuid4().int % 100000:05d}', request_id=uuid.uuid4(), student_id=student.pk, hours=hours,
            amount=D(10), due_date=timezone.localdate(), reason='Written directly.', quota_before=quota, created_by=self.admin,
            **fields)

    def refused_by_database(self, student, **fields):
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.allocate(student, **fields)

    # --- adding hours ----------------------------------------------------------

    def test_a_prefilled_student_has_hours_added_against_their_imported_history_whatever_their_status(self):
        self.command([COHORT[0], OWING], '--apply')
        student = self.student('EDP00051')
        history = self.history(student)
        self.assertEqual((student.status, student.total_class_quota, self.remaining(student)), ('EXPIRED', D(40), -54.0))
        found = self.as_user(self.admin).get(f'{self.url(student)}eligibility/').json()
        self.assertEqual((found['eligible'], found['problems'], len(found['plans'])), (True, [], 1))
        plan = found['plans'][0]
        self.assertEqual({key: plan[key] for key in HISTORY_PLAN}, HISTORY_PLAN)
        self.assertEqual((plan['id'], plan['chapters'], plan['rate_per_class'], plan['max_hours'], plan['paid_classes'],
                          plan['imported_payments'], plan['package_amount'], plan['additional_hours']),
                         (str(history.pk), [], None, '200', '40', 6, '1400', '0'))
        self.assertEqual(found['quota'], {'quota': '40', 'credited_plan_classes': '40', 'additional_hours': '0',
                                          'expected_quota': '40', 'reconciles': True})
        # Whatever the status: an expired student is charged for hours already attended too.
        for status in ('PENDING', 'ACTIVATED', 'INACTIVE', 'EXPIRED'):
            Student.objects.filter(pk=student.pk).update(status=status, restore_status=None)
            with self.subTest(status=status):
                self.assertTrue(additional_hours.eligibility(Student.objects.get(pk=student.pk))['eligible'])

        allocation = self.added(student)
        self.assertEqual((allocation['hours'], allocation['amount'], allocation['status'], allocation['outstanding_amount'],
                          allocation['quota_before'], allocation['quota_after'], allocation['chapter']),
                         ('54', '1890', 'PENDING', '1890', '40', '94', None))
        self.assertEqual(allocation['plan'], {'purchase_id': None, 'sale_id': str(history.pk), **HISTORY_PLAN})
        # In the quota at once: the hours attended beyond those paid are no longer owed as quota, only as money.
        self.assertEqual((self.quota(student), self.remaining(student)), (D(94), 0.0))
        quota = additional_hours.reconciliation(Student.objects.get(pk=student.pk))
        self.assertEqual((quota['credited_plan_classes'], quota['additional_hours'], quota['reconciles']), ('40', '54', True))
        out = StringIO()
        call_command('check_class_quota', '--student', 'EDP00051', stdout=out)
        self.assertIn('1 payment-managed student(s) checked, 0 mismatch(es).', out.getvalue())
        log = ActivityLog.objects.get(action='additional_hours.create')
        self.assertEqual((log.changes, log.context['imported_history'], log.context['purchase'], log.context['quote'],
                          log.context['hours'], log.actor_id), ({'total_class_quota': {'old': '40', 'new': '94'}}, str(history.pk),
                                                                 None, None, '54', self.admin.pk))
        # Listed with every other student's additional hours, with what is owed.
        overview = self.as_user(self.mentor).get(self.url(student)).json()
        self.assertEqual((overview['can_create'], overview['summary']['payment_pending_hours'], overview['allocations'][0]['plan']['kind']),
                         (False, '54', 'HISTORICAL'))
        register = self.as_user(self.admin).get('/api/sales/additional-hours/', {'status': 'OPEN'}).json()
        self.assertEqual([(row['reference'], row['plan']['kind']) for row in register['results']],
                         [(allocation['reference'], 'HISTORICAL')])
        # The same hours again within a week ask for confirmation, as for any additional hours.
        twice = self.add(student)
        self.assertEqual((twice.status_code, twice.json()['error']), (409, 'POSSIBLE_DUPLICATE'))
        self.assertIn('54 hrs were already added against the imported history', twice.json()['message'])
        self.assertEqual(self.quota(student), D(94))

    def test_hours_owed_are_paid_later_or_at_once_and_never_reach_the_quota_twice(self):
        self.command([OWING], '--apply')
        student = self.student('EDP00051')
        owed = self.added(student)
        self.assertEqual(self.quota(student), D(94))
        # Already attended, so not withdrawn: what is owed is collected, or waived.
        refused = self.as_user(self.admin).post(f'/api/sales/additional-hours/{owed["id"]}/withdraw/', {'reason': 'Try.'}, format='json')
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'HOURS_IN_USE'))
        # The payment's due date moves, with a reason.
        changed = self.as_user(self.admin).patch(f'/api/sales/additional-hours/{owed["id"]}/', {
            'due_date': in_days(30), 'change_reason': 'The parent pays at the end of the month.'}, format='json')
        self.assertEqual((changed.status_code, changed.json()['due_date']), (200, in_days(30)))
        # Paid later, in two parts, by the student's mentor: the quota stays where adding the hours put it.
        first = self.pay(owed['id'], amount='890')
        self.assertEqual((first.status_code, first.json()['allocation']['status']), (201, 'PARTIALLY_PAID'))
        self.assertEqual(self.quota(student), D(94))
        request_id = str(uuid.uuid4())
        second = self.pay(owed['id'], amount='1000', request_id=request_id)
        self.assertEqual((second.json()['allocation']['status'], second.json()['allocation']['outstanding_amount']), ('PAID', '0'))
        self.assertEqual(self.quota(student), D(94))
        # The same payment request again records nothing more.
        again = self.pay(owed['id'], amount='1000', request_id=request_id)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(AdditionalHoursPayment.objects.filter(allocation_id=owed['id']).count(), 2)
        # Hours already paid for: added, then their payment recorded straight away -- in the quota once.
        paid = self.added(student, hours='10', amount='350', reason='Ten more hours, paid by transfer today.')
        self.assertEqual(self.quota(student), D(104))
        settled = self.pay(paid['id'], user=self.admin, amount='350')
        self.assertEqual((settled.status_code, settled.json()['allocation']['status']), (201, 'PAID'))
        self.assertEqual((self.quota(student), self.remaining(student)), (D(104), 10.0))
        quota = additional_hours.reconciliation(Student.objects.get(pk=student.pk))
        self.assertEqual((quota['quota'], quota['credited_plan_classes'], quota['additional_hours'], quota['reconciles']),
                         ('104', '40', '64', True))
        # Unused hours with nothing paid can still be withdrawn, as for any additional hours.
        spare = self.added(student, hours='2', amount='70', reason='Two further hours.')
        withdrawn = self.as_user(self.admin).post(f'/api/sales/additional-hours/{spare["id"]}/withdraw/',
                                                  {'reason': 'Not needed after all.'}, format='json')
        self.assertEqual(withdrawn.status_code, 200, withdrawn.content)
        self.assertEqual(self.quota(student), D(104))
        self.assertEqual(sorted(ActivityLog.objects.filter(entity_type='additional_hours').values_list('action', flat=True)),
                         ['additional_hours.create'] * 3 + ['additional_hours.payment_record'] * 3
                         + ['additional_hours.update', 'additional_hours.withdraw'])

    def test_free_hours_join_the_quota_with_their_amount_waived_and_only_the_charged_hours_are_owed(self):
        self.command([OWING], '--apply')
        student = self.student('EDP00051')
        # Of the 54 hours attended beyond those paid, 52 are charged and 2 were free: both join the quota.
        charged = self.added(student, hours='52', amount='1820')
        free = self.added(student, hours='2', amount='70', reason='Two free classes: sibling offer.')
        self.assertEqual((self.quota(student), self.remaining(student)), (D(94), 0.0))
        waived = self.as_user(self.admin).post(f'/api/sales/additional-hours/{free["id"]}/waive/',
                                               {'reason': 'Free classes agreed with the parent.'}, format='json')
        self.assertEqual(waived.status_code, 200, waived.content)
        self.assertEqual((waived.json()['status'], waived.json()['waived_amount'], waived.json()['outstanding_amount'],
                          waived.json()['hours_status'], waived.json()['plan']['kind']), ('WAIVED', '70', '0', 'ACTIVE', 'HISTORICAL'))
        # Waiving closes the amount only: the hours stay in the quota, which still reconciles.
        self.assertEqual((self.quota(student), self.remaining(student)), (D(94), 0.0))
        quota = additional_hours.reconciliation(Student.objects.get(pk=student.pk))
        self.assertEqual((quota['credited_plan_classes'], quota['additional_hours'], quota['reconciles']), ('40', '54', True))
        overview = self.as_user(self.admin).get(self.url(student)).json()
        self.assertEqual(overview['summary']['payment_pending_hours'], '52')
        self.assertEqual(self.pay(charged['id'], amount='1820').json()['allocation']['status'], 'PAID')
        self.assertEqual(self.quota(student), D(94))
        log = ActivityLog.objects.get(action='additional_hours.waive')
        self.assertEqual((log.context['waived_amount'], log.context['reason'], log.actor_id),
                         ('70', 'Free classes agreed with the parent.', self.admin.pk))

    def test_more_than_fifty_hours_only_against_an_imported_history(self):
        self.command([OWING], '--apply')
        student = self.student('EDP00051')
        for hours in ('200.5', '201', '0', '1.25'):
            with self.subTest(hours=hours):
                self.assertEqual(self.add(student, hours=hours).status_code, 400)
        self.assertEqual(self.quota(student), D(40))
        self.assertEqual(self.added(student, hours='200')['hours'], '200')
        self.assertEqual(self.quota(student), D(240))
        regular = self.enroll()
        self.assertEqual(self.regular_add(regular, hours='50.5').status_code, 400)
        self.assertEqual(self.regular_add(regular, hours='50').status_code, 201)
        # The database keeps both limits, whatever calls it: 200 against a history, 50 against a plan.
        self.refused_by_database(student, hours=D('200.5'), imported_history=self.history(student))
        self.refused_by_database(regular, hours=D('50.5'), purchase=self.plan(regular))

    def test_the_imported_history_is_only_a_prefilled_students_own_and_only_while_they_have_no_purchase(self):
        self.command([COHORT[0], OWING], '--apply')
        legacy, other = self.student('EDP00051'), self.student('EDP00016')
        regular = self.enroll()
        # Another student's history, a plan beside it, or a chapter: refused before anything is written.
        refused = self.add(legacy, imported_history=str(self.history(other).pk))
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'PLAN_NOT_STUDENTS'))
        refused = self.add(regular, imported_history=str(self.history(legacy).pk), hours='3')
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'PLAN_NOT_STUDENTS'))
        for field, value in (('purchase', str(self.plan(regular).pk)), ('chapter', str(self.days[0]))):
            with self.subTest(field=field):
                refused = self.add(legacy, **{field: value})
                self.assertEqual((refused.status_code, refused.json()['error'], list(refused.json()['fields'])),
                                 (400, 'VALIDATION_ERROR', [field]))
        refused = self.as_user(self.admin).post(self.url(legacy), {
            'request_id': str(uuid.uuid4()), 'purchase': str(self.plan(regular).pk), 'hours': '3', 'amount': '150',
            'due_date': in_days(14), 'reason': 'Against a plan that is not theirs.'}, format='json')
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'PLAN_NOT_STUDENTS'))
        self.assertEqual((self.quota(legacy), self.quota(other), self.quota(regular)), (D(40), D(72), D(10)))

        # The database refuses the same, whatever calls it.
        self.refused_by_database(legacy, imported_history=self.history(other))
        self.refused_by_database(legacy, imported_history=self.history(legacy), chapter_id=self.days[0])
        self.refused_by_database(legacy, imported_history=self.history(legacy), purchase=self.plan(regular))
        self.refused_by_database(legacy)
        self.refused_by_database(regular, imported_history=self.history(legacy))
        # A history on a student who was never prefilled is no imported history to add hours against.
        bare = Student.objects.create(profile=user_account('bare_child', 'STUDENT'), student_code='EDP09002',
                                      full_name='Bare Child', quota_source='PAYMENTS', total_class_quota=D(0))
        account = StudentAccount.objects.create(reference=next_reference(), student=bare, student_name='Bare Child',
                                                created_by=self.admin)
        sale = Sale.objects.create(account=account, created_by=self.admin, kind='HISTORICAL', student=bare)
        self.assertIsNone(additional_hours.legacy_history(bare))
        self.refused_by_database(bare, imported_history=sale)

        # Once a prefilled student buys a plan, their hours go against a plan, as every student's; those added stay.
        kept = self.added(other, hours='5', amount='175', reason='Five hours before the new plan.')
        mentor = self.as_user(self.mentor)
        created = mentor.post(f'/api/sales/students/{other.pk}/purchases/', {
            'syllabus': str(self.bridge.pk), 'revision': 1, 'plan_type': 'BRIDGE_COURSE', 'collection_mode': 'FULL',
            'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(created.status_code, 201, created.content)
        paid = mentor.post(f'/api/sales/purchases/{created.json()["sale"]["id"]}/payments/', {
            'request_id': str(uuid.uuid4()), 'method': 'TRANSFER', 'classes': '10', 'amount': '500', 'received_confirmed': True,
            'transaction_reference': 'UTR-LEGACY-AH', 'proof': SimpleUploadedFile('receipt.png', PNG, content_type='image/png')},
            format='multipart')
        self.assertEqual(paid.status_code, 201, paid.content)
        other = Student.objects.get(pk=other.pk)
        self.assertIsNone(additional_hours.legacy_history(other))
        self.assertEqual([plan['kind'] for plan in additional_hours.eligibility(other)['plans']], ['ADDITIONAL'])
        refused = self.add(other, hours='3', amount='105')
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'PLAN_NOT_STUDENTS'))
        self.refused_by_database(other, imported_history=self.history(other))
        self.assertEqual(self.as_user(self.admin).get(f'/api/sales/additional-hours/{kept["id"]}/').json()['plan']['kind'], 'HISTORICAL')
        quota = additional_hours.reconciliation(other)
        self.assertEqual((quota['quota'], quota['additional_hours'], quota['reconciles']), ('87', '5', True))

    def test_an_allocation_keeps_its_origin(self):
        self.command([COHORT[0], OWING], '--apply')
        legacy, other = self.student('EDP00051'), self.student('EDP00016')
        allocation = AdditionalHoursAllocation.objects.get(pk=self.added(legacy)['id'])
        regular = self.enroll()
        for change in ({'imported_history': self.history(other)}, {'purchase': self.plan(regular)}, {'hours': D(60)}):
            with self.subTest(change=sorted(change)), self.assertRaises(DatabaseError), transaction.atomic():
                AdditionalHoursAllocation.objects.filter(pk=allocation.pk).update(**change)
        allocation.refresh_from_db()
        self.assertEqual((allocation.imported_history_id, allocation.purchase_id, allocation.hours),
                         (self.history(legacy).pk, None, D(54)))

    def test_a_stripe_link_pays_the_hours_owed_without_the_quota_changing(self):
        gateway = mock.MagicMock()
        payment_helpers.stripe_catalogue(gateway)
        gateway.v1.customers.create.side_effect = lambda params, options: {'id': 'cus_legacy', 'livemode': False, **params}
        gateway.v1.checkout.sessions.create.side_effect = lambda params, options: {
            'id': 'cs_test_legacy_hours', 'object': 'checkout.session', 'livemode': False, 'currency': 'aed',
            'url': 'https://checkout.stripe.com/c/pay/legacy', 'amount_total': params['line_items'][0]['price_data']['unit_amount'],
            **params}
        gateway.v1.payment_intents.retrieve.return_value = {'id': 'pi_x', 'latest_charge': {
            'id': 'ch_legacy', 'billing_details': {'name': 'A Parent'}, 'payment_method_details': {'card': {'brand': 'visa', 'last4': '4242'}}}}
        patcher = mock.patch('sales.stripe_gateway.client', return_value=gateway)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.command([OWING], '--apply')
        student = self.student('EDP00051')
        allocation = self.added(student)
        link = self.as_user(self.mentor).post(f'/api/sales/additional-hours/{allocation["id"]}/stripe-links/',
                                              {'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(link.status_code, 201, link.content)
        checkout = AdditionalHoursCheckout.objects.get()
        self.assertEqual((checkout.status, checkout.amount), ('OPEN', D(1890)))
        response = self.webhook(stripe_tests.AdditionalHoursStripeTests.event(self, checkout))
        self.assertEqual((response.status_code, response.json()['outcome']), (200, 'PROCESSED'))
        state = self.as_user(self.admin).get(f'/api/sales/additional-hours/{allocation["id"]}/').json()
        self.assertEqual((state['status'], state['paid_amount'], state['payments'][0]['source']), ('PAID', '1890', 'STRIPE'))
        self.assertEqual(self.quota(student), D(94), 'a payment never changes the quota')

    # --- beside them, a regular student -------------------------------------------

    def test_a_regular_students_plan_based_hours_stay_as_they_were(self):
        self.command([OWING], '--apply')
        regular = self.enroll()
        found = additional_hours.eligibility(regular)
        self.assertEqual((found['eligible'], [plan['kind'] for plan in found['plans']], 'max_hours' in found['plans'][0],
                          found['plans'][0]['rate_per_class']), (True, ['NEW'], False, '50'))
        self.assertIsNone(additional_hours.legacy_history(regular))
        added = self.regular_add(regular, chapter=str(self.days[0]))
        self.assertEqual(added.status_code, 201, added.content)
        allocation = added.json()
        self.assertEqual(self.quota(regular), D(13))
        self.assertEqual(sorted(allocation['plan']), ['kind', 'plan_type', 'plan_type_label', 'purchase_id', 'quote_reference',
                                                      'sale_id', 'syllabus'])
        self.assertEqual((allocation['plan']['purchase_id'], allocation['plan']['kind'], allocation['chapter']['id']),
                         (str(self.plan(regular).pk), 'NEW', str(self.days[0])))
        log = ActivityLog.objects.get(action='additional_hours.create', entity_id=allocation['id'])
        self.assertEqual(sorted(set(log.context) - {'ip', 'user_agent'}),
                         ['amount', 'chapter', 'due_date', 'hours', 'purchase', 'quote', 'reason'])
        self.assertEqual(self.pay(allocation['id'], amount='150').json()['allocation']['status'], 'PAID')
        self.assertEqual(self.quota(regular), D(13))
        Student.objects.filter(pk=regular.pk).update(status='EXPIRED')
        refused = self.regular_add(regular, hours='2')
        self.assertEqual((refused.status_code, refused.json()['error']), (409, 'NOT_ELIGIBLE'))
