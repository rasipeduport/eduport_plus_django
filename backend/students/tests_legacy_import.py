"""Prefilled students (students.legacy_import): their history, then the same workflow as every other student.

The four records carry the real class figures of the cohort, with made-up names
and phone numbers: the real file stays outside Git.
"""
import json
import os
import tempfile
import uuid
from datetime import timedelta
from decimal import Decimal as D
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import DatabaseError, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from activity.models import ActivityLog
from invitations.models import Invitation
from sales import additional_hours
from sales.account_models import Guardian, StudentAccount, StudentGuardian
from sales.allocation_models import AdditionalHoursAllocation
from sales.credit_models import PaymentClassCredit
from sales.models import Quote
from sales.payment_models import Payment, Purchase, Sale, StripeCustomer
from sales.pricing import plain
from sales.tests_lifecycle import account as user_account
from sales import tests_payments as payment_helpers
from sales.tests_quotes import QuoteTestCase
from sessions.models import Session
from students.legacy_import import ImportRefused, run
from students.models import Student, StudentOpeningBalance

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 20
COHORT = [
    {'student_code': 'EDP00016', 'full_name': 'Legacy Student A', 'mobile': '971500000016', 'grade': 'Grade 10',
     'country': 'UAE', 'curriculum': 'CBSE', 'joined_date': '2026-01-29', 'tutor': 'Abhiram', 'mentor': 'Rahina',
     'paid_classes': 72, 'attended_classes': 62},
    {'student_code': 'EDP00051', 'full_name': 'Legacy Student B', 'mobile': '96890000051', 'grade': 'Grade 9',
     'country': 'Oman', 'curriculum': 'CBSE', 'joined_date': '2026-03-19', 'tutor': 'Abhiram', 'mentor': 'Rahina',
     'paid_classes': 40, 'attended_classes': 37},
    {'student_code': 'EDP00077', 'full_name': 'Legacy Student C', 'mobile': '97330000077', 'grade': 'Grade 8',
     'country': 'Bahrain', 'curriculum': 'CBSE', 'joined_date': '2026-04-18', 'tutor': 'Alena', 'mentor': 'Rahina',
     'paid_classes': 43, 'attended_classes': 34},
    {'student_code': 'EDP00101', 'full_name': 'Legacy Student D', 'mobile': '96890000101', 'grade': 'Grade 9',
     'country': 'Oman', 'curriculum': 'CBSE', 'joined_date': '2026-05-05', 'tutor': 'Sahida', 'mentor': 'Rahina',
     'paid_classes': 79, 'attended_classes': '61.5'},
]
EXPECTED = {  # code: (country, timezone, mobile, quota, attended, available)
    'EDP00016': ('United Arab Emirates', 'Asia/Dubai', '+971500000016', D(72), D(62), 10.0),
    'EDP00051': ('Oman', 'Asia/Muscat', '+96890000051', D(40), D(37), 3.0),
    'EDP00077': ('Bahrain', 'Asia/Bahrain', '+97330000077', D(43), D(34), 9.0),
    'EDP00101': ('Oman', 'Asia/Muscat', '+96890000101', D(79), D('61.5'), 17.5),
}


def staff(username, role, name):
    user = user_account(username, role)
    user.full_name = name
    user.save(update_fields=['full_name'])
    return user


@override_settings(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only', STRIPE_LIVE_MODE=False,
                   LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])
class LegacyImportTests(QuoteTestCase, APITestCase):
    payment_setup = payment_helpers.InitialPaymentTests.setUp
    new_lead = payment_helpers.InitialPaymentTests.new_lead

    def setUp(self):
        self.payment_setup()  # Pricing and the Bridge Course (10 classes, AED 500) for later purchases.
        self.mentor = staff('rahinaa', 'MENTOR', 'Rahina')
        self.tutors = {name: staff(username, 'TUTOR', name)
                       for username, name in (('abhiramm', 'Abhiram'), ('alena', 'Alena'), ('sahida', 'Sahida'))}

    def file(self, records):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
        json.dump({'students': records}, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def command(self, records=COHORT, *args):
        out = StringIO()
        call_command('import_legacy_students', self.file(records), '--actor', self.admin.username, '--without-payment-history', *args,
                     stdout=out, stderr=StringIO())
        return out.getvalue()

    def as_user(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def learn(self, student):
        """The student in Learn once their first sign-in changed the issued password."""
        type(student.profile).objects.filter(pk=student.profile_id).update(must_change_password=False)
        student.profile.refresh_from_db()
        return self.as_user(student.profile)

    def counts(self):
        from django.contrib.auth import get_user_model
        return {model.__name__: model.objects.count() for model in (
            get_user_model(), Student, StudentOpeningBalance, StudentAccount, Invitation, ActivityLog, Guardian,
            StudentGuardian, Quote, Sale, Purchase, Payment, PaymentClassCredit, StripeCustomer, Session)}

    def student(self, code):
        return Student.objects.select_related('profile', 'opening_balance', 'account', 'mentor', 'tutor').get(student_code=code)

    # --- the import ---------------------------------------------------------------

    def test_a_check_run_rehearses_every_write_and_keeps_none(self):
        before = self.counts()
        out = self.command()
        self.assertEqual(self.counts(), before)
        self.assertIn('Check only: 4 student(s) would be created, 0 already imported. Nothing was written', out)
        self.assertIn('WOULD_CREATE     EDP00101 Legacy Student D | Grade 9, CBSE | Oman (Asia/Muscat) +96890000101 | '
                      'joined 2026-05-05 | paid 79.0 h, attended 61.5 h, available 17.5 h | mentor Rahina, tutor Sahida', out)

    def test_each_student_is_an_ordinary_payment_managed_student_with_its_history_and_nothing_invented(self):
        before = self.counts()
        out = self.command(COHORT, '--apply')
        self.assertIn('4 student(s) created, 0 already imported.', out)
        after = self.counts()
        added = {name: after[name] - before[name] for name in after}
        self.assertEqual(added, {'User': 4, 'Student': 4, 'StudentOpeningBalance': 4, 'StudentAccount': 4, 'Invitation': 4,
                                 'ActivityLog': 16, 'Guardian': 0, 'StudentGuardian': 0, 'Quote': 0, 'Sale': 0, 'Purchase': 0,
                                 'Payment': 0, 'PaymentClassCredit': 0, 'StripeCustomer': 0, 'Session': 0})
        for record in COHORT:
            code = record['student_code']
            country, zone, mobile, quota, attended, available = EXPECTED[code]
            with self.subTest(code=code):
                student = self.student(code)
                self.assertEqual((student.full_name, student.grade, student.syllabus, student.country, student.timezone,
                                  student.mobile_number, student.quota_source, student.total_class_quota, student.status),
                                 # Imported with a temporary password: Pending until their first sign-in.
                                 (record['full_name'], record['grade'], 'CBSE', country, zone, mobile, 'PAYMENTS', quota, 'PENDING'))
                joined = timezone.datetime.fromisoformat(record['joined_date']).date()
                self.assertEqual((student.admission_date, student.created_at.astimezone(ZoneInfo('Asia/Kolkata')).date()),
                                 (joined, joined))
                self.assertEqual((student.opening_balance.paid_hours, student.opening_balance.attended_hours,
                                  student.opening_balance.recorded_by_id), (quota, attended, self.admin.pk))
                self.assertEqual((student.mentor, student.tutor), (self.mentor, self.tutors[record['tutor']]))
                account = student.account
                self.assertRegex(account.reference, r'^SA-[0-9]{6}$')
                self.assertEqual((account.origin_lead_id, account.student_name, account.guardian_links.count()),
                                 (None, record['full_name'], 0))
                self.assertIsNotNone(account.identity_locked_at)  # Money is attached: names change only by correction.
                invitation = Invitation.objects.get(student=student)
                self.assertEqual((invitation.status, invitation.account_id, invitation.extra_data['source']),
                                 ('PENDING', student.profile_id, 'LEGACY_PREFILL'))
                self.assertEqual((student.profile.role, student.profile.username, student.profile.must_change_password),
                                 ('STUDENT', code.lower(), True))
                self.assertEqual(sorted(ActivityLog.objects.filter(entity_id=str(student.pk)).values_list('action', flat=True)),
                                 ['student.opening_balance_recorded', 'student.reassign_mentor', 'student.reassign_tutor'])
                # Hub Overview: the paid hours, the attended ones used, the rest to book.
                stats = self.as_user(self.mentor).get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']
                self.assertEqual((D(str(stats['purchased'])), stats['used_hours'], stats['remaining_hours']),
                                 (quota, float(attended), available))
                # Finance: the opening hours, and no payment invented for them.
                finance = self.as_user(self.mentor).get(f'/api/sales/students/{student.pk}/finance/').json()
                self.assertEqual((finance['summary']['purchased_classes'], finance['summary']['paid_classes'],
                                  finance['summary']['pending_classes'], finance['summary']['class_quota'],
                                  finance['summary']['paid_amount'], finance['purchases'], finance['can_add']),
                                 (plain(quota), plain(quota), '0', plain(quota), '0', [], True))
                self.assertEqual(finance['opening_balance'], {'paid_hours': plain(quota), 'attended_hours': plain(attended)})
                history = self.as_user(self.mentor).get(f'/api/sales/students/{student.pk}/payments/').json()
                self.assertEqual(history['count'], 0)
                # Learn (after the first sign-in's password change): purchased is the quota; attended, the historical hours.
                learn = self.learn(student)
                self.assertEqual(D(learn.get('/api/auth/me/').json()['student_profile']['total_class_quota']), quota)
                dashboard = learn.get('/api/student/dashboard/').json()
                # Classes attended in Eduport Plus (a count) and the hours before it, each on its own.
                self.assertEqual((dashboard['attended_count'], dashboard['historical_attended_hours'], 'attended_sessions' in dashboard),
                                 (0, float(attended), False))
        # The next ordinary enrollment numbers after the highest imported ID.
        from sales.enrollment import next_number
        with transaction.atomic():
            self.assertEqual(next_number('EDP'), 102)

    def test_a_repeated_run_creates_nothing_twice(self):
        self.command(COHORT, '--apply')
        before = self.counts()
        out = self.command(COHORT, '--apply')
        self.assertIn('0 student(s) created, 4 already imported.', out)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.student('EDP00016').total_class_quota, D(72))

    def test_one_bad_record_stops_the_whole_import(self):
        broken = [*COHORT[:3], {**COHORT[3], 'attended_classes': 80}]
        before = self.counts()
        with self.assertRaisesMessage(CommandError, 'Nothing was written: 1 problem(s) in the file.'):
            self.command(broken, '--apply')
        self.assertEqual(self.counts(), before)

    def test_every_problem_is_named(self):
        staff('rahina2', 'MENTOR', 'Rahina')  # A second mentor of that name: ambiguous.
        records = [
            {**COHORT[0], 'country': 'Atlantis'},
            {**COHORT[1], 'mobile': '441234567051'},
            {**COHORT[2], 'paid_classes': '43.25', 'tutor': 'Nobody'},
            {**COHORT[3], 'joined_date': (timezone.localdate() + timedelta(days=1)).isoformat(), 'notes': 'x'},
            {**COHORT[3]},
        ]
        with self.assertRaises(ImportRefused) as refused:
            run(records, self.admin)
        text = '\n'.join(refused.exception.problems)
        for expected in ('EDP00016: country "Atlantis" is not one this import knows',
                         'EDP00051: mobile must start with the country code +968, or with the code of another country this '
                         'import knows (+91, +965, +966, +968, +971, +973, +974).',
                         'EDP00077: paid_classes must be zero or more, in whole or half hours',
                         'EDP00077: no active tutor is named "Nobody"',
                         'Record 4: unknown fields notes', 'EDP00101: joined_date is in the future',
                         'more than one active mentor is named "Rahina"', 'EDP00101: appears more than once in the file'):
            self.assertIn(expected, text)
        with self.assertRaises(ImportRefused) as refused:
            run(COHORT, self.mentor)
        self.assertIn('The actor must be an active administrator', refused.exception.problems[0])
        self.assertEqual(Student.objects.count(), 0)

    def test_a_float_mobile_is_refused_rather_than_stored_with_a_digit_too_many(self):
        with self.assertRaises(ImportRefused) as refused:
            run([{**COHORT[0], 'mobile': 971500000016.0}], self.admin)
        self.assertIn('EDP00016: mobile must be text', refused.exception.problems[0])
        self.command([{**COHORT[0], 'mobile': 971500000016}], '--apply')  # A whole number is fine.
        self.assertEqual(self.student('EDP00016').mobile_number, '+971500000016')

    def test_a_mobile_of_another_known_country_is_accepted_and_one_of_no_known_country_is_not(self):
        # A parent's number from another Gulf country: the student's country still decides the zone.
        self.command([{**COHORT[1], 'mobile': '971500000051'}], '--apply')
        student = self.student('EDP00051')
        self.assertEqual((student.mobile_number, student.country, student.timezone), ('+971500000051', 'Oman', 'Asia/Muscat'))
        with self.assertRaises(ImportRefused) as refused:
            run([{**COHORT[2], 'mobile': '441234567890'}], self.admin)
        self.assertEqual(refused.exception.problems, [
            'EDP00077: mobile must start with the country code +973, or with the code of another country this import knows '
            '(+91, +965, +966, +968, +971, +973, +974).'])

    def test_a_student_without_a_named_tutor_or_mentor_is_created_unassigned(self):
        bare = {key: value for key, value in COHORT[2].items() if key not in ('tutor', 'mentor')}
        records = [{**COHORT[0], 'tutor': None},                       # mentor only
                   {**COHORT[1], 'mentor': ''},                        # tutor only (a blank name is no name)
                   bare,                                               # neither key at all
                   {**COHORT[3], 'tutor': '  ', 'mentor': None}]       # blanks
        out = self.command(records, '--apply')
        self.assertIn('4 student(s) created, 0 already imported.', out)
        self.assertIn('mentor Rahina, tutor unassigned', out)
        self.assertIn('mentor unassigned, tutor Abhiram', out)
        self.assertIn('mentor unassigned, tutor unassigned', out)
        self.assertEqual([(self.student(code).mentor, self.student(code).tutor) for code in ('EDP00016', 'EDP00051', 'EDP00077', 'EDP00101')],
                         [(self.mentor, None), (None, self.tutors['Abhiram']), (None, None), (None, None)])
        # Only what was named is recorded: the reassign entries follow the assignment, and none is invented.
        actions = lambda code: sorted(ActivityLog.objects.filter(entity_id=str(self.student(code).pk)).values_list('action', flat=True))
        self.assertEqual(actions('EDP00016'), ['student.opening_balance_recorded', 'student.reassign_mentor'])
        self.assertEqual(actions('EDP00051'), ['student.opening_balance_recorded', 'student.reassign_tutor'])
        self.assertEqual(actions('EDP00077'), ['student.opening_balance_recorded'])
        # A name that matches no account is still a mistake, never "none"; so is something that is not a name.
        with self.assertRaises(ImportRefused) as refused:
            run([{**COHORT[0], 'student_code': 'EDP00017', 'tutor': 'Nobody'}, {**COHORT[1], 'student_code': 'EDP00018', 'mentor': 5}],
                self.admin)
        self.assertEqual(refused.exception.problems, ['EDP00017: no active tutor is named "Nobody".',
                                                      'EDP00018: mentor must be a name, or left out to leave it unassigned.'])

    def test_a_status_other_than_pending_is_the_administrators_own_status_change(self):
        from students.lifecycle import change_status
        inactive = 'Imported from verified One-on-One legacy student data. Original status: In Active.'
        expired = 'Imported from verified One-on-One legacy student data. Original status: Expired.'
        records = [{**COHORT[0], 'status': 'Inactive', 'status_reason': inactive}, {**COHORT[1], 'status': 'EXPIRED', 'status_reason': expired},
                   {**COHORT[2], 'status': 'PENDING'}, COHORT[3]]
        out = self.command(records, '--apply')
        self.assertIn('| status INACTIVE', out)
        self.assertIn('| status EXPIRED', out)
        got = {code: self.student(code) for code in ('EDP00016', 'EDP00051', 'EDP00077', 'EDP00101')}
        self.assertEqual([(s.status, s.status_note, s.restore_status) for s in got.values()],
                         [('INACTIVE', inactive, 'PENDING'), ('EXPIRED', expired, 'PENDING'), ('PENDING', None, None), ('PENDING', None, None)])
        entry = ActivityLog.objects.get(entity_id=str(got['EDP00016'].pk), action='student.update_status')
        self.assertEqual((entry.changes['status'], entry.changes['reason'], entry.context['action'], entry.actor_id),
                         ({'old': 'pending', 'new': 'inactive'}, {'new': inactive}, 'inactivate', self.admin.pk))
        self.assertEqual(ActivityLog.objects.filter(entity_id=str(got['EDP00077'].pk), action='student.update_status').count(), 0)
        # Nothing else moved with the status: the opening balance, the quota and the assignment are as for any import.
        self.assertEqual((got['EDP00051'].total_class_quota, got['EDP00051'].opening_balance.attended_hours, got['EDP00051'].tutor),
                         (D(40), D(37), self.tutors['Abhiram']))
        # A repeated run recognises the students whatever their status is now, and a restore brings Pending back.
        self.assertIn('0 student(s) created, 4 already imported.', self.command(records, '--apply'))
        self.assertEqual(change_status(got['EDP00051'].pk, 'restore', 'Back', 'EXPIRED', self.admin).status, 'PENDING')
        self.assertIn('0 student(s) created, 4 already imported.', self.command(records, '--apply'))

    def test_a_status_needs_its_reason_and_nothing_else(self):
        reason = 'Imported from verified One-on-One legacy student data. Original status: Expired.'
        with self.assertRaises(ImportRefused) as refused:
            run([{**COHORT[0], 'status': 'ACTIVATED', 'status_reason': reason},
                 {**COHORT[1], 'status': 'EXPIRED'},
                 {**COHORT[2], 'status': 'INACTIVE', 'status_reason': 'x' * 501},
                 {**COHORT[3], 'status_reason': reason}], self.admin)
        self.assertEqual(refused.exception.problems, [
            'EDP00016: status must be one of PENDING, INACTIVE, EXPIRED (or left out for Pending).',
            'EDP00051: status_reason is required for an Expired student.',
            'EDP00077: status_reason is longer than 500 characters.',
            'EDP00101: status_reason is only for an Inactive or Expired student.'])
        self.assertEqual(Student.objects.count(), 0)

    def test_every_tutors_schedule_is_locked_before_any_student_is_created(self):
        import sessions.services as session_services
        real, calls = session_services.lock_tutor_schedule, []

        def lock(tutor_id):
            calls.append((tutor_id, Student.objects.count()))
            return real(tutor_id)
        with mock.patch('sessions.services.lock_tutor_schedule', side_effect=lock):
            self.command(COHORT, '--apply')
        self.assertEqual(calls, [(tutor, 0) for tutor in sorted({str(user.pk) for user in self.tutors.values()})])

    def test_an_imported_name_is_protected_like_any_paying_students(self):
        self.command(COHORT[:1], '--apply')
        student = self.student('EDP00016')
        renamed = self.as_user(self.mentor).put('/api/students/', {'id': str(student.pk), 'full_name': 'Another Name'}, format='json')
        self.assertEqual((renamed.status_code, renamed.json()['error']), (409, 'IDENTITY_LOCKED'))
        self.assertEqual(self.student('EDP00016').full_name, 'Legacy Student A')

    def test_an_id_already_in_use_is_never_overwritten(self):
        Student.objects.create(profile=user_account('someone', 'STUDENT'), student_code='EDP00016', full_name='Someone Else')
        with self.assertRaises(ImportRefused) as refused:
            run(COHORT, self.admin, apply=True)
        self.assertIn('EDP00016: a student with this ID already exists without an opening balance', refused.exception.problems[0])
        self.assertEqual(Student.objects.count(), 1)
        Student.objects.all().delete()
        self.command(COHORT, '--apply')
        changed = [{**COHORT[0], 'paid_classes': 70}]
        with self.assertRaises(ImportRefused) as refused:
            run(changed, self.admin, apply=True)
        self.assertIn('EDP00016: a student with this ID already exists with other figures', refused.exception.problems[0])
        self.assertEqual(self.student('EDP00016').total_class_quota, D(72))

    # --- hours attended beyond those paid, and attended hours given as a fraction ---------------

    def test_a_student_who_attended_more_than_was_paid_is_imported_owing_those_hours_and_nothing_is_charged(self):
        over = {**COHORT[1], 'attended_classes': 45, 'attended_beyond_paid_hours': 5, 'status': 'EXPIRED',
                'status_reason': 'Imported from verified One-on-One legacy student data. Original status: Expired.'}
        before = self.counts()
        out = self.command([COHORT[0], over], '--apply')
        self.assertIn('2 student(s) created, 0 already imported.', out)
        self.assertIn('paid 40.0 h, attended 45.0 h, available -5.0 h | mentor Rahina, tutor Abhiram | status EXPIRED | '
                      'attended beyond paid 5.0 h', out)
        after = self.counts()
        added = {name: after[name] - before[name] for name in after}
        # Nothing is charged, credited or added for the extra hours: no quote, sale, payment, credit or additional hours.
        self.assertEqual({name: added[name] for name in ('Quote', 'Sale', 'Purchase', 'Payment', 'PaymentClassCredit')},
                         dict.fromkeys(('Quote', 'Sale', 'Purchase', 'Payment', 'PaymentClassCredit'), 0))
        self.assertEqual(AdditionalHoursAllocation.objects.count(), 0)
        student = self.student('EDP00051')
        opening = student.opening_balance
        self.assertEqual((student.total_class_quota, opening.paid_hours, opening.attended_hours, student.status),
                         (D(40), D(40), D(45), 'EXPIRED'))
        self.assertEqual(opening.details, {'attended_beyond_paid_hours': '5.0'})
        entry = ActivityLog.objects.get(action='student.opening_balance_recorded', entity_id=str(student.pk))
        self.assertEqual((entry.context['paid_hours'], entry.context['attended_hours'], entry.context['available_hours'],
                          entry.context['attended_beyond_paid_hours']), ('40.0', '45.0', '-5.0', '5.0'))
        self.assertNotIn('attended_beyond_paid_hours', self.student('EDP00016').opening_balance.details)
        # The Hub shows the hours owed; the quota still reconciles, with nothing added for them.
        stats = self.as_user(self.mentor).get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']
        self.assertEqual((D(str(stats['purchased'])), stats['used_hours'], stats['remaining_hours']), (D(40), 45.0, -5.0))
        self.assertTrue(additional_hours.reconciliation(student)['reconciles'])
        # A repeated run finds both imported as they are.
        again = self.counts()
        self.assertIn('0 student(s) created, 2 already imported.', self.command([COHORT[0], over], '--apply'))
        self.assertEqual(self.counts(), again)

    def test_hours_attended_beyond_those_paid_are_stated_exactly_or_the_student_is_refused(self):
        over = {**COHORT[1], 'attended_classes': 45}  # 40 paid.
        cases = [
            (over, 'EDP00051: attended_classes (45.0) is more than paid_classes (40.0). To import the hours attended beyond '
                   'those paid, state them as attended_beyond_paid_hours: 5.0.'),
            ({**over, 'attended_beyond_paid_hours': 4},
             'EDP00051: attended_beyond_paid_hours (4.0) must be attended_classes minus paid_classes (5.0).'),
            ({**over, 'attended_beyond_paid_hours': '5.25'},
             'EDP00051: attended_beyond_paid_hours must be zero or more, in whole or half hours.'),
            ({**COHORT[1], 'attended_beyond_paid_hours': 0},
             'EDP00051: attended_beyond_paid_hours is only for a student who attended more than was paid; attended_classes '
             '(37.0) is not more than paid_classes (40.0).'),
            ({**over, 'paid_classes': 45, 'attended_beyond_paid_hours': 0},
             'EDP00051: attended_beyond_paid_hours is only for a student who attended more than was paid; attended_classes '
             '(45.0) is not more than paid_classes (45.0).'),
        ]
        for record, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(ImportRefused) as refused:
                    run([record], self.admin, apply=True)
                self.assertEqual(refused.exception.problems, [expected])
        # A blank cell is no figure at all, as for any optional field.
        self.assertEqual(len(run([{**COHORT[1], 'attended_beyond_paid_hours': ' '}], self.admin)), 1)
        self.assertEqual(Student.objects.count(), 0)

    def test_attended_hours_rounded_to_the_nearest_half_hour_keep_the_source_figure_and_no_other_rounding_passes(self):
        records = [
            {**COHORT[0], 'attended_classes': '68.5', 'attended_classes_unrounded': '68.4'},
            # An exact quarter rounds up, here past the paid hours.
            {**COHORT[1], 'paid_classes': 8, 'attended_classes': '9.5', 'attended_classes_unrounded': '9.25',
             'attended_beyond_paid_hours': '1.5'},
        ]
        out = self.command(records, '--apply')
        self.assertIn('2 student(s) created, 0 already imported.', out)
        self.assertIn('available 3.5 h | mentor Rahina, tutor Abhiram | attended 68.4 h in the source, rounded to 68.5 h', out)
        rounded, both = self.student('EDP00016'), self.student('EDP00051')
        self.assertEqual((rounded.total_class_quota, rounded.opening_balance.attended_hours, rounded.opening_balance.details),
                         (D(72), D('68.5'), {'attended_classes_unrounded': '68.4'}))
        self.assertEqual((both.total_class_quota, both.opening_balance.attended_hours, both.opening_balance.details),
                         (D(8), D('9.5'), {'attended_beyond_paid_hours': '1.5', 'attended_classes_unrounded': '9.25'}))
        self.assertIn('0 student(s) created, 2 already imported.', self.command(records, '--apply'))
        # Any other rounding (down, or truncated), an unneeded source figure, or no source figure for a fraction: refused.
        cases = [
            ({**COHORT[2], 'attended_classes': '12', 'attended_classes_unrounded': '12.5714'},
             'EDP00077: attended_classes (12.0) must be attended_classes_unrounded (12.5714) rounded to the nearest half hour: 12.5.'),
            ({**COHORT[2], 'attended_classes': '9', 'attended_classes_unrounded': '9.25'},
             'EDP00077: attended_classes (9.0) must be attended_classes_unrounded (9.25) rounded to the nearest half hour: 9.5.'),
            ({**COHORT[2], 'attended_classes': '12.5', 'attended_classes_unrounded': '12.5'},
             'EDP00077: attended_classes_unrounded is only for attended hours that are not whole or half hours; give whole and '
             'half hours as attended_classes alone.'),
            ({**COHORT[2], 'attended_classes': '0', 'attended_classes_unrounded': '-0.2'},
             'EDP00077: attended_classes_unrounded must be zero or more.'),
            ({**COHORT[2], 'attended_classes': '12.5', 'attended_classes_unrounded': 'about 12'},
             'EDP00077: attended_classes_unrounded must be a number of class hours.'),
            ({**COHORT[2], 'attended_classes': '12.57'}, 'EDP00077: attended_classes must be zero or more, in whole or half hours.'),
        ]
        for record, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(ImportRefused) as refused:
                    run([record], self.admin, apply=True)
                self.assertEqual(refused.exception.problems, [expected])
        self.assertEqual(Student.objects.count(), 2)

    def test_the_opening_balance_is_history(self):
        self.command(COHORT[:1], '--apply')
        opening = self.student('EDP00016').opening_balance
        with self.assertRaises(DatabaseError), transaction.atomic():
            StudentOpeningBalance.objects.filter(pk=opening.pk).update(attended_hours=D(10))
        with self.assertRaises(DatabaseError), transaction.atomic():
            StudentOpeningBalance.objects.filter(pk=opening.pk).delete()

    # --- afterwards: the same workflow as everyone ---------------------------------------

    def test_a_prefilled_student_buys_books_and_gets_additional_hours_like_any_student(self):
        self.command(COHORT[:1], '--apply')
        student = self.student('EDP00016')
        mentor = self.as_user(self.mentor)
        # Additional Hours are given against a plan; with none bought yet there is none to add them to.
        self.assertIn('NO_PLAN', [problem['code'] for problem in additional_hours.eligibility(student)['problems']])
        # Finance -> New Purchase -> quote -> payment, as for any enrolled student.
        created = mentor.post(f'/api/sales/students/{student.pk}/purchases/', {
            'syllabus': str(self.bridge.pk), 'revision': 1, 'plan_type': 'BRIDGE_COURSE', 'collection_mode': 'FULL',
            'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(created.status_code, 201, created.content)
        sale_id = created.json()['sale']['id']
        self.assertEqual(Student.objects.get(pk=student.pk).total_class_quota, D(72))  # Bought, not yet paid.
        paid = mentor.post(f'/api/sales/purchases/{sale_id}/payments/', {
            'request_id': str(uuid.uuid4()), 'method': 'TRANSFER', 'classes': '10', 'amount': '500', 'received_confirmed': True,
            'transaction_reference': 'UTR-LEGACY', 'proof': SimpleUploadedFile('receipt.png', PNG, content_type='image/png')},
            format='multipart')
        self.assertEqual(paid.status_code, 201, paid.content)
        self.assertEqual(Student.objects.get(pk=student.pk).total_class_quota, D(82))
        self.assertEqual(list(PaymentClassCredit.objects.values_list('source', 'hours')), [('PAYMENT', D(10))])
        finance = mentor.get(f'/api/sales/students/{student.pk}/finance/').json()['summary']
        self.assertEqual((finance['purchased_classes'], finance['paid_classes'], finance['pending_classes'], finance['class_quota'],
                          finance['paid_amount'], finance['classes_not_credited']), ('82', '82', '0', '82', '500', '0'))
        history = mentor.get(f'/api/sales/students/{student.pk}/payments/').json()
        self.assertEqual((history['count'], history['results'][0]['payment_type'], history['results'][0]['classes_credited']),
                         (1, 'ADDITIONAL', True))
        stats = mentor.get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']
        self.assertEqual((stats['used_hours'], stats['remaining_hours']), (62.0, 20.0))
        learn = self.learn(student)
        self.assertEqual(D(learn.get('/api/auth/me/').json()['student_profile']['total_class_quota']), D(82))
        dashboard = learn.get('/api/student/dashboard/').json()
        self.assertEqual((dashboard['attended_count'], dashboard['historical_attended_hours']), (0, 62.0))

        # Additional Hours, now there is a plan: added at once, reconciled with the opening hours.
        hours = self.as_user(self.admin).post(f'/api/sales/students/{student.pk}/additional-hours/', {
            'request_id': str(uuid.uuid4()), 'purchase': str(Purchase.objects.get(sale_id=sale_id).pk), 'hours': '5',
            'amount': '250', 'due_date': (timezone.localdate() + timedelta(days=14)).isoformat(),
            'reason': 'Extra practice before the final exams.'}, format='json')
        self.assertEqual(hours.status_code, 201, hours.content)
        quota = additional_hours.reconciliation(Student.objects.get(pk=student.pk))
        self.assertEqual((quota['quota'], quota['opening_paid_hours'], quota['credited_plan_classes'], quota['additional_hours'],
                          quota['reconciles']), ('87', '72', '10', '5', True))
        # A quota out of step (changed outside every workflow) is explained with the opening hours it includes.
        Student.objects.filter(pk=student.pk).update(total_class_quota=D(90))
        mismatch = next(problem for problem in additional_hours.eligibility(Student.objects.get(pk=student.pk))['problems']
                        if problem['code'] == 'QUOTA_MISMATCH')
        self.assertIn('opening hours, credited plan classes and additional hours add up to 87 hrs', mismatch['message'])
        Student.objects.filter(pk=student.pk).update(total_class_quota=D(87))
        # The Hub's booking drawer reads the historical hours from the student row.
        row = next(row for row in mentor.get('/api/students/').json() if row['id'] == str(student.pk))
        self.assertEqual((row['historical_attended_hours'], D(str(row['total_class_quota']))), (62.0, D(87)))

        # Booking: 87 - 62 = 25 hours left; 24 booked, then 2 more refused.
        start = timezone.now() + timedelta(days=2)
        items = [{'start_time': (start + timedelta(days=day)).isoformat(), 'duration_hours': 2} for day in range(12)]
        booked = mentor.post('/api/sessions/', {'student_id': str(student.pk), 'base_title': 'Algebra', 'series': True,
                                                'items': items}, format='json')
        self.assertEqual(booked.status_code, 200)
        refused = mentor.post('/api/sessions/', {'student_id': str(student.pk), 'base_title': 'Algebra', 'series': False,
                                                 'items': [{'start_time': (start + timedelta(days=40)).isoformat(), 'duration_hours': 2}]},
                              format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn('only 1.00 remain', refused.json()['error'])
        # A class attended now is counted among the classes attended in Eduport Plus; the earlier hours stay apart.
        session = Session.objects.filter(student=student).order_by('start_time').first()
        Session.objects.filter(pk=session.pk).update(status='ATTENDED')
        dashboard = learn.get('/api/student/dashboard/').json()
        self.assertEqual((dashboard['attended_count'], dashboard['historical_attended_hours']), (1, 62.0))
        stats = mentor.get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']
        self.assertEqual((stats['used_hours'], stats['remaining_hours']), (86.0, 1.0))

    def test_the_enrolment_sheet_never_overwrites_a_prefilled_quota(self):
        from students import quota_sync
        from students.tests import _sheet_row
        self.command(COHORT[3:], '--apply')
        with mock.patch.object(quota_sync.GoogleSheetsService, 'fetch_enrollment_rows',
                               return_value=[_sheet_row('EDP00101', paid='5')]):
            quota_sync.sync_student_quotas_from_sheet()
            self.assertEqual(quota_sync.sync_one_student_quota('EDP00101'), quota_sync.TARGETED_PAYMENT_MANAGED)
        self.assertEqual(self.student('EDP00101').total_class_quota, D('17.5') + D('61.5'))
