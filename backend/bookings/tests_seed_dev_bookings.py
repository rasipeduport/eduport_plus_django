"""manage.py seed_dev_bookings (bookings.dev_seed): DEV test bookings made through the application's own paths."""
import json
import os
import tempfile
from datetime import date, time
from io import StringIO
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from . import dev_seed
from .booking_service import BookingRequest, create_booking
from .models import BookingLink, BookingType, DemoBooking, DiagnosticBooking, Lead, ReferralStatus, SlotTime
from .scheduling import booking_window, indian_today

User = get_user_model()
DEMO, DIAGNOSTIC = BookingType.DEMO, BookingType.DIAGNOSTIC
DEV_SETTINGS = dict(
    HUB_URL='https://hub-dev.eduportplus.com',
    STRIPE_LIVE_MODE=False,
    COMMUNICATIONS_SENDING_ENABLED=False,
    CELERY_BROKER_URL='redis://:secret@eduplus-dev-redis:6379/0',
)
# Test-only rooms in the stored form the validator accepts; a real run takes real ones from its operator.
MEET_LINKS = {tutor.key: f'https://meet.google.com/abc-defg-hi{letter}' for tutor, letter in zip(dev_seed.TUTORS, 'abcdef')}


@override_settings(**DEV_SETTINGS)
class SeedDevBookingsTests(TestCase):
    def setUp(self):
        for booking_type in dev_seed.TYPES:
            for moment in dev_seed.SLOT_TIMES:
                SlotTime.objects.create(booking_type=booking_type, start_time=moment)
        self.admin = self.account('seed_admin', 'ADMIN')
        self.bde = self.account('seed_bde', 'BDE')
        self.target = booking_window(DEMO)[0]

    @staticmethod
    def account(username, role):
        return User.objects.create_user(
            email=f'{username}@seed.test', username=username, password=None, full_name=username, role=role,
        )

    def config(self, **changes):
        values = {
            'target_date': self.target.isoformat(),
            'expected_hub_host': 'hub-dev.eduportplus.com',
            'admin_email': 'seed_admin@seed.test',
            'bde_email': 'seed_bde@seed.test',
            'phone_numbers': {'india': {'first': '9000000100'}, 'uae': {'first': '500000100'}},
            'meet_links': MEET_LINKS,
            **changes,
        }
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
        json.dump({key: value for key, value in values.items() if value is not None}, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def seed(self, *flags, **changes):
        out = StringIO()
        call_command('seed_dev_bookings', '--config', self.config(**changes), *flags, stdout=out)
        return out.getvalue()

    def counts(self):
        return (
            User.objects.filter(role='TUTOR').count(), Lead.objects.count(), DemoBooking.objects.count(),
            DiagnosticBooking.objects.count(), BookingLink.objects.count(),
        )

    def assertRefused(self, *flags, message, **changes):
        before = self.counts()
        with self.assertRaises(CommandError) as caught:
            self.seed('--apply', *flags, **changes)
        self.assertIn(message, str(caught.exception))
        self.assertIn('Nothing was written', str(caught.exception))
        self.assertEqual(self.counts(), before)

    # ------------------------------------------------------------ a full run

    def test_apply_makes_90_bookings_with_three_tutors_in_every_slot(self):
        output = self.seed('--apply')

        tutors = {spec.key: User.objects.get(username=spec.username) for spec in dev_seed.TUTORS}
        for spec in dev_seed.TUTORS:
            tutor = tutors[spec.key]
            self.assertEqual((tutor.role, tutor.full_name, tutor.tutor_meet_link),
                             ('TUTOR', spec.full_name, MEET_LINKS[spec.key]))
            # Created by the Team API: a temporary password, an issued Tutor ID.
            self.assertTrue(tutor.must_change_password)
            self.assertTrue(tutor.tutor_code)

        leads = Lead.objects.filter(source_details__dev_seed=dev_seed.SEED_MARKER)
        self.assertEqual(leads.count(), 90)
        self.assertEqual(len({lead.phone_key for lead in leads}), 90)
        self.assertEqual(len({(lead.student_name, lead.parent_name) for lead in leads}), 90)
        self.assertEqual(leads.filter(
            phone_dial_code='+91', country='India', student_timezone='Asia/Kolkata').count(), 45)
        self.assertEqual(leads.filter(
            phone_dial_code='+971', country='United Arab Emirates', student_timezone='Asia/Dubai').count(), 45)
        self.assertEqual(leads.filter(owner_bde=self.bde).count(), 90)

        for model, booking_type in ((DemoBooking, DEMO), (DiagnosticBooking, DIAGNOSTIC)):
            bookings = model.objects.filter(slot__local_date=self.target)
            self.assertEqual(bookings.count(), 45)
            # Both regions in both types.
            self.assertEqual({booking.lead.phone_dial_code for booking in bookings}, {'+91', '+971'})
            expected = {tutors[spec.key].pk for spec in dev_seed.TUTORS if spec.booking_type == booking_type}
            for moment in dev_seed.SLOT_TIMES:
                rows = list(bookings.filter(slot__local_time=moment).select_related('assigned_tutor'))
                self.assertEqual(len(rows), 3)
                self.assertEqual({row.assigned_tutor_id for row in rows}, expected)
                for row in rows:
                    self.assertEqual(row.tutor_meet_link, row.assigned_tutor.tutor_meet_link)
                    self.assertEqual((row.referral_status, row.attributed_bde_id), (ReferralStatus.ATTRIBUTED, self.bde.pk))
                    self.assertEqual(row.lead.student_name, row.details['student_name'])

        dubai = DemoBooking.objects.get(slot__local_date=self.target, slot__local_time=time(7, 30), lead__phone_dial_code='+971')
        self.assertEqual(dubai.details['display_time'], '06:00 am - 07:00 am')
        self.assertEqual(dubai.details['student_timezone'], 'Asia/Dubai')
        self.assertIn('Demo bookings: 45 created, 0 already there.', output)
        self.assertIn('Diagnostic bookings: 45 created, 0 already there.', output)
        self.assertIn('Slot groups complete (3 bookings, 3 different tutors): 30 of 30.', output)

    def test_a_second_run_creates_nothing(self):
        self.seed('--apply')
        counts = self.counts()
        output = self.seed('--apply')
        self.assertEqual(self.counts(), counts)
        self.assertIn('Tutors: 0 created, 6 already there.', output)
        self.assertIn('Meet links: 0 set, 6 already set', output)
        self.assertIn('Students and parents (one lead each): 0 created, 90 already there.', output)
        self.assertIn('Demo bookings: 0 created, 45 already there.', output)
        self.assertIn('Tutor assignments: 0 made, 90 already in place.', output)
        self.assertIn('30 of 30', output)

    def test_an_interrupted_run_resumes_without_duplicates(self):
        real = dev_seed.create_booking
        calls = []

        def interrupted(request, now=None):
            calls.append(request)
            if len(calls) == 20:
                raise RuntimeError('connection lost')
            return real(request, now=now)

        with mock.patch.object(dev_seed, 'create_booking', side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.seed('--apply')
        self.assertEqual(DemoBooking.objects.count(), 19)

        output = self.seed('--apply')
        self.assertEqual((DemoBooking.objects.count(), DiagnosticBooking.objects.count()), (45, 45))
        self.assertEqual(Lead.objects.count(), 90)
        self.assertIn('Demo bookings: 26 created, 19 already there.', output)
        self.assertIn('30 of 30', output)

    def test_without_apply_nothing_is_written(self):
        before = self.counts()
        output = self.seed()
        self.assertEqual(self.counts(), before)
        self.assertIn('Demo: 45 bookings (23 India, 22 UAE), taught by Demo Tutor 1, Demo Tutor 2, Demo Tutor 3.', output)
        self.assertIn('Diagnostic: 45 bookings (22 India, 23 UAE)', output)
        self.assertIn('Dry run', output)

    # ------------------------------------------------------------ refusals

    def test_production_settings_are_refused(self):
        cases = (
            (dict(STRIPE_LIVE_MODE=True), 'STRIPE_LIVE_MODE is on'),
            (dict(COMMUNICATIONS_SENDING_ENABLED=True), 'COMMUNICATIONS_SENDING_ENABLED is on'),
            (dict(CELERY_BROKER_URL='redis://:secret@eduplus-prod-redis:6379/0'), 'production Redis'),
            (dict(HUB_URL='https://hub.eduportplus.com'), 'is not expected_hub_host'),
        )
        for overrides, message in cases:
            with self.subTest(overrides=overrides), override_settings(**overrides):
                self.assertRefused(message=message)

    def test_the_default_date_is_sunday_6_december_2026(self):
        with open(self.config(target_date=None), encoding='utf-8') as handle:
            raw = json.load(handle)
        self.assertNotIn('target_date', raw)
        config = dev_seed.parse_config(raw)
        self.assertEqual(config.target_date, date(2026, 12, 6))
        self.assertEqual(config.target_date.strftime('%A'), 'Sunday')
        self.assertTrue(all(spec.local_date == date(2026, 12, 6) for spec in dev_seed.build_plan(config)))

    def test_a_production_database_is_refused(self):
        with open(self.config(), encoding='utf-8') as handle:
            config = dev_seed.parse_config(json.load(handle))
        with mock.patch.dict(settings.DATABASES['default'], {'HOST': 'eduplus-prod-db'}):
            problems = dev_seed.environment_problems(config)
        self.assertIn('DB_HOST (eduplus-prod-db) names a production database.', problems)

    def test_a_host_that_names_no_dev_stack_is_refused(self):
        with override_settings(HUB_URL='https://hub.eduportplus.com'):
            self.assertRefused(message='does not name a DEV environment', expected_hub_host='hub.eduportplus.com')

    def test_a_local_stack_needs_allow_local(self):
        with override_settings(HUB_URL='http://localhost:3000'):
            self.assertRefused(message='pass --allow-local', expected_hub_host='localhost')
            self.assertIn('Dry run', self.seed('--allow-local', expected_hub_host='localhost'))

    def test_meet_links_are_never_invented(self):
        self.assertRefused(message='meet_links is required', meet_links=None)
        partial = {key: link for key, link in MEET_LINKS.items() if key != 'diagnostic_tutor_3'}
        self.assertRefused(message='missing a link for: diagnostic_tutor_3', meet_links=partial)
        self.assertRefused(message='Enter a Google Meet link',
                           meet_links={**MEET_LINKS, 'demo_tutor_1': 'https://meet.google.com/new'})
        self.assertRefused(message='a Meet link of their own',
                           meet_links={**MEET_LINKS, 'demo_tutor_2': MEET_LINKS['demo_tutor_1']})

    def test_phone_numbers_come_from_the_configuration(self):
        self.assertRefused(message='phone_numbers is required', phone_numbers=None)
        self.assertRefused(message='10 digits starting with 6-9',
                           phone_numbers={'india': {'first': '1234'}, 'uae': {'first': '500000100'}})
        self.assertRefused(message='must list exactly 45 numbers',
                           phone_numbers={'india': {'numbers': ['9000000100']}, 'uae': {'first': '500000100'}})

    def test_a_number_another_lead_holds_stops_the_run(self):
        Lead.objects.create(
            parent_name='Another Parent', phone_dial_code='+91', phone_number='9000000100', phone_key='+919000000100',
            student_name='Another Child', student_name_key='another child', school_name='Another School',
            grade='Class 6', syllabus='CBSE',
        )
        self.assertRefused(message='already belong to leads that are not this seed')

    def test_a_slot_other_bookings_hold_stops_the_run(self):
        create_booking(BookingRequest(
            booking_type=DEMO, date=self.target, time=time(12, 30), parent_name='Another Parent',
            phone_dial_code='+971', phone_number='501111111', student_name='Another Child', school='Another School',
            student_class='Class 7', syllabus='CBSE',
        ))
        self.assertRefused(message='1 other booking(s) already hold its seats')

    def test_a_date_outside_the_booking_window_is_refused(self):
        self.assertRefused(message='outside the Demo booking window', target_date=indian_today().isoformat())

    def test_missing_slot_times_are_reported(self):
        SlotTime.objects.filter(booking_type=DIAGNOSTIC, start_time=time(21, 30)).update(is_active=False)
        self.assertRefused(message='Diagnostic slot times not offered: 21:30')

    def test_an_admin_without_team_rights_is_refused(self):
        self.assertRefused(message='lacks accounts.manage_team', admin_email='seed_bde@seed.test')
