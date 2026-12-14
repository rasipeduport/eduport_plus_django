"""manage.py seed_dev_bookings (bookings.dev_seed): DEV test bookings made through the application's own paths."""
import json
import os
import tempfile
from collections import Counter
from datetime import date, time, timedelta
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from communications.models import CommunicationTask, Message, Step

from . import dev_seed
from .booking_service import (
    BookingRequest,
    DateOutOfWindow,
    LeadAlreadyBooked,
    SlotEnded,
    SlotFull,
    TutorUnavailable,
    assign_tutor,
    create_booking,
)
from .lifecycle import ActivityState, activity_state
from .models import (
    BookingLink,
    BookingStatus,
    BookingType,
    DemoBooking,
    DiagnosticBooking,
    Lead,
    SLOT_CAPACITY,
    ReferralStatus,
    SlotTime,
)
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


class SeedCase(TestCase):
    """The schedule, an administrator and a BDE; ``target`` is tomorrow (the normal mode's), ``past`` yesterday."""

    def setUp(self):
        for booking_type in dev_seed.TYPES:
            for moment in dev_seed.SLOT_TIMES:
                SlotTime.objects.create(booking_type=booking_type, start_time=moment)
        self.admin = self.account('seed_admin', 'ADMIN')
        self.bde = self.account('seed_bde', 'BDE')
        self.target = booking_window(DEMO)[0]
        self.past = indian_today() - timedelta(days=1)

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

    def parsed(self, historical=False, **changes):
        with open(self.config(**changes), encoding='utf-8') as handle:
            return dev_seed.parse_config(json.load(handle), historical=historical)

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


@override_settings(**DEV_SETTINGS)
class SeedDevBookingsTests(SeedCase):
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


SERVICE_KEY = 'k' * 40


@override_settings(**DEV_SETTINGS)
class HistoricalSeedTests(SeedCase):
    """--historical: yesterday's 90 bookings, made as of noon the day before, beside the normal run's tomorrow."""

    def historical(self, *flags, **changes):
        return self.seed('--historical', *flags, **{'target_date': self.past.isoformat(), **changes})

    @staticmethod
    def on(local_date):
        """Every column of the bookings on ``local_date``, and of their tasks and messages."""
        rows = {}
        for model, field in ((DemoBooking, 'demo_booking'), (DiagnosticBooking, 'diagnostic_booking')):
            bookings = model.objects.filter(slot__local_date=local_date)
            for name, queryset in (
                (model.__name__, bookings),
                (f'{model.__name__} tasks', CommunicationTask.objects.filter(**{f'{field}__in': bookings})),
                (f'{model.__name__} messages', Message.objects.filter(**{f'{field}__in': bookings})),
            ):
                rows[name] = sorted(queryset.values(), key=lambda row: str(row['id']))
        return rows

    @staticmethod
    def everyone():
        return (
            sorted(User.objects.filter(role='TUTOR').values(), key=lambda row: row['username']),
            sorted(Lead.objects.values(), key=lambda row: str(row['id'])),
        )

    # ------------------------------------------------------------ the run

    @override_settings(COMMUNICATIONS_OUTBOX_INLINE=True)
    def test_yesterday_reuses_the_tutors_and_students_and_leaves_tomorrow_alone(self):
        self.seed('--apply')
        everyone, tomorrow = self.everyone(), self.on(self.target)
        self.assertEqual(len(tomorrow['DemoBooking']), 45)
        self.assertTrue(tomorrow['DemoBooking tasks'])  # planned: the outbox applies inline here

        output = self.historical('--apply')

        # The tutors (their Meet links too), the students' leads, and tomorrow's bookings with their
        # tasks and messages: every column as it was.
        self.assertEqual(self.everyone(), everyone)
        self.assertEqual(self.on(self.target), tomorrow)

        tutors = {spec.key: User.objects.get(username=spec.username) for spec in dev_seed.TUTORS}
        now = timezone.now()
        for model, booking_type in ((DemoBooking, DEMO), (DiagnosticBooking, DIAGNOSTIC)):
            bookings = model.objects.filter(slot__local_date=self.past)
            self.assertEqual(bookings.count(), 45)
            expected = {tutors[spec.key].pk for spec in dev_seed.TUTORS if spec.booking_type == booking_type}
            for moment in dev_seed.SLOT_TIMES:
                rows = list(bookings.filter(slot__local_time=moment).select_related('assigned_tutor', 'slot'))
                self.assertEqual(len(rows), 3)
                self.assertEqual({row.assigned_tutor_id for row in rows}, expected)
                for row in rows:
                    self.assertEqual(row.tutor_meet_link, row.assigned_tutor.tutor_meet_link)
                    self.assertEqual((row.referral_status, row.attributed_bde_id), (ReferralStatus.ATTRIBUTED, self.bde.pk))
                    self.assertEqual(row.status, BookingStatus.BOOKED)
                    # Over, and nobody started it: the application's own lifecycle reads it so.
                    self.assertEqual(activity_state(row, now), ActivityState.NOT_STARTED)

        # Each child now holds one booking of each type: one on each date.
        for lead in Lead.objects.all():
            held = sorted(
                (booking.booking_type, booking.slot.local_date)
                for model in (DemoBooking, DiagnosticBooking)
                for booking in model.objects.filter(lead=lead).select_related('slot')
            )
            self.assertEqual(len(held), 2)
            self.assertEqual({kind for kind, _day in held}, {DEMO, DIAGNOSTIC})
            self.assertEqual({day for _kind, day in held}, {self.past, self.target})

        # Planned as of noon the day before; every message due before its slot started, so none can go now.
        booking = DemoBooking.objects.filter(slot__local_date=self.past).select_related('slot').first()
        self.assertEqual(CommunicationTask.objects.get(demo_booking=booking, step=Step.ACKNOWLEDGEMENT).active_from,
                         dev_seed.historical_as_of(self.past))
        due = list(Message.objects.filter(demo_booking=booking).values_list('send_before', flat=True))
        self.assertTrue(due)
        self.assertTrue(all(moment is not None and moment <= booking.slot.starts_at for moment in due))

        self.assertIn('Historical mode: booked and assigned as of', output)
        self.assertIn('Tutors: 6 reused as they are (none created, no Meet link changed).', output)
        self.assertIn('Students and parents (one lead each): 0 created, 90 reused.', output)
        self.assertIn('Demo bookings: 45 created, 0 already there.', output)
        self.assertIn('Diagnostic bookings: 45 created, 0 already there.', output)
        self.assertIn('Tutor assignments: 90 made, 0 already in place.', output)
        self.assertIn('30 of 30', output)
        self.assertIn('90 bookings of these students on other dates, 90 reused leads.', output)

    def test_the_historical_plan_books_each_child_for_the_other_type(self):
        config = self.parsed(historical=True, target_date=self.past.isoformat())
        standard, historical = dev_seed.build_plan(config), dev_seed.build_historical_plan(config)
        held = {(spec.phone_key, spec.student_key): spec.booking_type for spec in standard}
        self.assertEqual(len(historical), 90)
        self.assertEqual({(spec.phone_key, spec.student_key) for spec in historical}, set(held))
        for spec in historical:
            self.assertNotEqual(spec.booking_type, held[(spec.phone_key, spec.student_key)])
            self.assertEqual(spec.tutor.booking_type, spec.booking_type)
            if spec.booking_type == DEMO:
                self.assertEqual(spec.syllabus, 'CBSE')
        for booking_type in dev_seed.TYPES:
            for moment in dev_seed.SLOT_TIMES:
                tutors = [spec.tutor.key for spec in historical if (spec.booking_type, spec.local_time) == (booking_type, moment)]
                self.assertEqual(len(tutors), 3)
                self.assertEqual(len(set(tutors)), 3)

    def test_a_second_historical_run_creates_nothing(self):
        self.seed('--apply')
        self.historical('--apply')
        counts, yesterday = self.counts(), self.on(self.past)
        output = self.historical('--apply')
        self.assertEqual((self.counts(), self.on(self.past)), (counts, yesterday))
        self.assertIn('Demo bookings: 0 created, 45 already there.', output)
        self.assertIn('Diagnostic bookings: 0 created, 45 already there.', output)
        self.assertIn('Tutor assignments: 0 made, 90 already in place.', output)
        self.assertIn('30 of 30', output)

    def test_an_interrupted_historical_run_resumes_without_duplicates(self):
        self.seed('--apply')
        real = dev_seed.create_booking
        calls = []

        def interrupted(request, now=None):
            calls.append(request)
            if len(calls) == 20:
                raise RuntimeError('connection lost')
            return real(request, now=now)

        with mock.patch.object(dev_seed, 'create_booking', side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.historical('--apply')
        self.assertEqual(DemoBooking.objects.filter(slot__local_date=self.past).count(), 19)

        output = self.historical('--apply')
        self.assertEqual(
            (DemoBooking.objects.filter(slot__local_date=self.past).count(),
             DiagnosticBooking.objects.filter(slot__local_date=self.past).count()),
            (45, 45),
        )
        self.assertEqual(Lead.objects.count(), 90)
        self.assertIn('Demo bookings: 26 created, 19 already there.', output)
        self.assertIn('30 of 30', output)

    # ------------------------------------------------------------ the rules it keeps

    def test_a_child_cannot_take_a_second_live_booking_of_the_same_type(self):
        """Why historical mode books each child for the other type: the application refuses the same type."""
        self.seed('--apply')
        spec = dev_seed.build_plan(self.parsed())[0]
        self.assertEqual(spec.booking_type, DEMO)
        with self.assertRaises(LeadAlreadyBooked):
            create_booking(BookingRequest(
                booking_type=DEMO, date=self.past, time=spec.local_time, parent_name=spec.parent_name,
                phone_dial_code=spec.region.dial_code, phone_number=spec.phone_number, student_name=spec.student_name,
                school=spec.school, student_class=spec.student_class, syllabus='CBSE',
            ), now=dev_seed.historical_as_of(self.past))

    def test_capacity_and_tutor_conflicts_still_hold_as_of_the_day_before(self):
        self.seed('--apply')
        self.historical('--apply')
        as_of = dev_seed.historical_as_of(self.past)
        with self.assertRaises(SlotFull):
            create_booking(BookingRequest(
                booking_type=DEMO, date=self.past, time=time(7, 30), parent_name='Another Parent',
                phone_dial_code='+971', phone_number='501111111', student_name='Another Child',
                school='Another School', student_class='Class 7', syllabus='CBSE',
            ), now=as_of)
        # Demo Tutor 1 teaches yesterday's 07:30 Demo, so cannot take its 07:30 Diagnostic too.
        busy = User.objects.get(username='devseed_demo_tutor_1')
        diagnostic = DiagnosticBooking.objects.filter(slot__local_date=self.past, slot__local_time=time(7, 30)).first()
        with self.assertRaises(TutorUnavailable):
            assign_tutor(diagnostic, busy, actor=self.admin, now=as_of)
        # With the real clock its slot is over, so the Hub's Assign would refuse any tutor change at all.
        with self.assertRaises(SlotEnded):
            assign_tutor(diagnostic, busy, actor=self.admin)

    @override_settings(BOOKING_SERVICE_API_KEYS=[SERVICE_KEY])
    def test_the_booking_pages_still_refuse_the_date(self):
        self.seed('--apply')
        self.historical('--apply')
        cache.clear()
        self.addCleanup(cache.clear)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {SERVICE_KEY}', HTTP_X_BOOKING_CLIENT_IP='203.0.113.7')
        for day in (self.past, indian_today()):
            response = client.post('/api/public/bookings/demo/', {
                'date': day.isoformat(), 'time': '19:30', 'parent_name': 'Another Parent',
                'student_name': 'Another Child', 'phone': {'dial_code': '+971', 'number': '501111111'},
                'school': 'Another School', 'student_class': 'Class 7', 'syllabus': 'CBSE',
            }, format='json')
            self.assertEqual((response.status_code, response.json()['error']), (400, 'DATE_OUT_OF_WINDOW'))
        with self.assertRaises(DateOutOfWindow):
            create_booking(BookingRequest(
                booking_type=DEMO, date=self.past, time=time(19, 30), parent_name='Another Parent',
                phone_dial_code='+971', phone_number='501111111', student_name='Another Child',
                school='Another School', student_class='Class 7', syllabus='CBSE',
            ))

    # ------------------------------------------------------------ refusals

    def test_historical_mode_is_refused_in_production(self):
        self.seed('--apply')
        cases = (
            (dict(STRIPE_LIVE_MODE=True), 'STRIPE_LIVE_MODE is on'),
            (dict(COMMUNICATIONS_SENDING_ENABLED=True), 'COMMUNICATIONS_SENDING_ENABLED is on'),
            (dict(CELERY_BROKER_URL='redis://:secret@eduplus-prod-redis:6379/0'), 'production Redis'),
            (dict(HUB_URL='https://hub.eduportplus.com'), 'is not expected_hub_host'),
        )
        for overrides, message in cases:
            with self.subTest(overrides=overrides), override_settings(**overrides):
                self.assertRefused('--historical', message=message, target_date=self.past.isoformat())
        with override_settings(HUB_URL='https://hub.eduportplus.com'):
            self.assertRefused('--historical', message='does not name a DEV environment',
                               target_date=self.past.isoformat(), expected_hub_host='hub.eduportplus.com')
        path = self.config(target_date=self.past.isoformat())
        with mock.patch.dict(settings.DATABASES['default'], {'HOST': 'eduplus-prod-db'}):
            with self.assertRaises(CommandError) as caught:
                call_command('seed_dev_bookings', '--config', path, '--historical', '--apply', stdout=StringIO())
        self.assertIn('DB_HOST (eduplus-prod-db) names a production database.', str(caught.exception))
        self.assertFalse(DemoBooking.objects.filter(slot__local_date=self.past).exists())
        self.assertFalse(DiagnosticBooking.objects.filter(slot__local_date=self.past).exists())

    def test_the_runs_refuse_production_even_when_called_directly(self):
        self.seed('--apply')
        config = self.parsed(historical=True, target_date=self.past.isoformat())
        plan = dev_seed.build_historical_plan(config)
        checked = dev_seed.preflight(config, plan, historical=True)
        self.assertEqual(checked.problems, [])
        normal = self.parsed()
        normal_plan = dev_seed.build_plan(normal)
        normal_checked = dev_seed.preflight(normal, normal_plan)
        with override_settings(STRIPE_LIVE_MODE=True):
            with self.assertRaises(dev_seed.SeedRefused) as caught:
                dev_seed.seed_historical(config, plan, checked)
            self.assertIn('STRIPE_LIVE_MODE is on: that is the production configuration.', caught.exception.problems)
            with self.assertRaises(dev_seed.SeedRefused):
                dev_seed.seed(normal, normal_plan, normal_checked)
        # Nor does a normal preflight (which refuses a past date) let a historical run start.
        with self.assertRaises(dev_seed.SeedRefused):
            dev_seed.seed_historical(config, plan, dev_seed.preflight(config, plan))
        self.assertFalse(DemoBooking.objects.filter(slot__local_date=self.past).exists())

    def test_historical_mode_is_only_for_dates_the_pages_no_longer_offer(self):
        self.seed('--apply')
        self.assertRefused('--historical', message='has not come yet', target_date=self.target.isoformat())
        too_old = indian_today() - timedelta(days=dev_seed.HISTORICAL_MAX_AGE_DAYS + 1)
        self.assertRefused('--historical', message='more than 30 days ago', target_date=too_old.isoformat())
        self.assertIn('Dry run', self.historical(target_date=indian_today().isoformat()))

    def test_historical_mode_needs_the_seeded_tutors(self):
        self.assertRefused('--historical', message='does not exist. Historical mode reuses the tutors',
                           target_date=self.past.isoformat())

    def test_historical_mode_never_changes_a_meet_link(self):
        self.seed('--apply')
        changed = {**MEET_LINKS, 'demo_tutor_1': 'https://meet.google.com/zzz-zzzz-zzz'}
        self.assertRefused('--historical', message="is not devseed_demo_tutor_1's current Meet link",
                           target_date=self.past.isoformat(), meet_links=changed)
        self.assertIn('Dry run', self.historical(meet_links=None))

    def test_a_historical_dry_run_writes_nothing(self):
        self.seed('--apply')
        before = (self.counts(), self.everyone(), self.on(self.target))
        output = self.historical()
        self.assertEqual((self.counts(), self.everyone(), self.on(self.target)), before)
        self.assertIn('Historical mode: booked and assigned as of', output)
        self.assertIn('Demo: 45 bookings (22 India, 23 UAE)', output)
        self.assertIn('Diagnostic: 45 bookings (23 India, 22 UAE)', output)
        self.assertIn('Dry run', output)

    def test_the_historical_default_date_is_sunday_29_november_2026(self):
        config = self.parsed(historical=True, target_date=None)
        self.assertEqual(config.target_date, date(2026, 11, 29))
        self.assertEqual(config.target_date.strftime('%A'), 'Sunday')
        self.assertEqual(dev_seed.historical_as_of(config.target_date).isoformat(), '2026-11-28T12:00:00+05:30')
        # The normal mode's default stays Sunday 6 December.
        self.assertEqual(self.parsed(target_date=None).target_date, date(2026, 12, 6))


# A batch's controlled numbers in the tests, apart from the first seed's (9000000100..., 500000100...).
BATCH_NUMBERS = {
    'india': {'first': '9100000100'},
    'uae': {'first': '551000100'},
    'oman': {'first': '91000100'},
    'bahrain': {'first': '36000100'},
}
# 09:30 to 19:30: eleven slots per type, and the bookings the rotation puts in each.
BATCH_TIMES = tuple(time(hour, 30) for hour in range(9, 20))
BATCH_DEMO_OCCUPANCY = (1, 2, 3, 1, 2, 3, 1, 2, 3, 1, 2)
BATCH_DIAGNOSTIC_OCCUPANCY = (2, 3, 1, 2, 3, 1, 2, 3, 1, 2, 3)
# The batch's four countries as its leads must hold them: name, zone, national digits.
BATCH_COUNTRIES = {
    '+91': ('India', 'Asia/Kolkata', 10),
    '+971': ('United Arab Emirates', 'Asia/Dubai', 9),
    '+968': ('Oman', 'Asia/Muscat', 8),
    '+973': ('Bahrain', 'Asia/Bahrain', 8),
}


@override_settings(**DEV_SETTINGS)
class BatchSeedTests(SeedCase):
    """A batch: fresh four-country students, one to three bookings a slot, beside the first seed's data."""

    def setUp(self):
        super().setUp()
        self.account('batch_admin', 'ADMIN')
        self.batch_bde = self.account('batch_bde', 'BDE')
        self.batch_day = booking_window(DEMO)[1]

    def batch_config(self, **changes):
        return {
            'batch': 'test-batch',
            'target_date': self.batch_day.isoformat(),
            'slot_range': {'from': '09:30', 'to': '19:30'},
            'admin_email': 'batch_admin@seed.test',
            'bde_email': 'batch_bde@seed.test',
            'phone_numbers': BATCH_NUMBERS,
            'meet_links': None,
            **changes,
        }

    def batch(self, *flags, **changes):
        return self.seed(*flags, **self.batch_config(**changes))

    def batch_plan(self, **changes):
        with open(self.config(**self.batch_config(**changes)), encoding='utf-8') as handle:
            return dev_seed.build_batch_plan(dev_seed.parse_config(json.load(handle)))

    def assertBatchRefused(self, *flags, message, **changes):
        self.assertRefused(*flags, message=message, **self.batch_config(**changes))

    @staticmethod
    def batch_leads(batch='test-batch'):
        return [lead for lead in Lead.objects.all() if dev_seed.lead_batch(lead) == batch]

    def everything_else(self):
        """Every column of every lead, booking and account that is not the batch's own."""
        own = {lead.pk for lead in self.batch_leads()}

        def rows(queryset, owner):
            return sorted((row for row in queryset.values() if row[owner] not in own), key=lambda row: str(row['id']))

        return (
            rows(Lead.objects.all(), 'id'), rows(DemoBooking.objects.all(), 'lead_id'),
            rows(DiagnosticBooking.objects.all(), 'lead_id'), sorted(User.objects.values(), key=lambda row: str(row['id'])),
        )

    def fingerprint(self):
        out = StringIO()
        call_command('seed_dev_bookings', '--fingerprint', stdout=out)
        return out.getvalue()

    # ------------------------------------------------------------ the run

    def test_a_batch_books_four_countries_with_one_to_three_bookings_a_slot(self):
        self.seed('--apply')
        before = self.everything_else()

        output = self.batch('--apply')

        # The first seed's leads and bookings, the tutors and every other account: every column as it was.
        self.assertEqual(self.everything_else(), before)

        tutors = {account.pk: account for account in User.objects.filter(username__startswith='devseed_')}
        for model, booking_type, occupancy in (
            (DemoBooking, DEMO, BATCH_DEMO_OCCUPANCY), (DiagnosticBooking, DIAGNOSTIC, BATCH_DIAGNOSTIC_OCCUPANCY),
        ):
            day = list(model.objects.filter(slot__local_date=self.batch_day).select_related('slot'))
            self.assertEqual(sorted({row.slot.local_time for row in day}), list(BATCH_TIMES))
            for moment, planned in zip(BATCH_TIMES, occupancy):
                rows = [row for row in day if row.slot.local_time == moment]
                self.assertEqual(len(rows), planned)
                self.assertLessEqual(len(rows), SLOT_CAPACITY)
                # A different tutor for each booking of the slot, of the booking's type, with their own Meet link.
                self.assertEqual(len({row.assigned_tutor_id for row in rows}), len(rows))
                for row in rows:
                    tutor = tutors[row.assigned_tutor_id]
                    self.assertTrue(tutor.username.startswith(f'devseed_{booking_type.lower()}_tutor_'))
                    self.assertEqual(row.tutor_meet_link, tutor.tutor_meet_link)
                    self.assertEqual(
                        (row.status, row.referral_status, row.attributed_bde_id),
                        (BookingStatus.BOOKED, ReferralStatus.ATTRIBUTED, self.batch_bde.pk),
                    )
                    # The slot as the student's own page shows it, in their zone.
                    zone = ZoneInfo(row.details['student_timezone'])
                    shown = ' - '.join(
                        moment_.astimezone(zone).strftime('%I:%M %p').lower()
                        for moment_ in (row.slot.starts_at, row.slot.ends_at)
                    )
                    self.assertEqual(row.details['display_time'], shown)

        leads = self.batch_leads()
        self.assertEqual(len(leads), 44)
        self.assertEqual(len({lead.phone_key for lead in leads}), 44)
        self.assertEqual(
            sorted(int(lead.student_name.removeprefix('Test Student ')) for lead in leads), list(range(1, 45)),
        )
        for lead in leads:
            number = lead.student_name.removeprefix('Test Student ')
            self.assertEqual((lead.parent_name, lead.school_name), (f'Test Parent {number}', f'Test School {number}'))
            self.assertEqual(lead.owner_bde_id, self.batch_bde.pk)
            country, zone, digits = BATCH_COUNTRIES[lead.phone_dial_code]
            self.assertEqual((lead.country, lead.student_timezone, len(lead.phone_number)), (country, zone, digits))
        self.assertEqual(Counter(lead.phone_dial_code for lead in leads), {code: 11 for code in BATCH_COUNTRIES})

        # Known times: 10:30 India is 09:00 in Muscat; 11:30 India is 09:00 in Bahrain.
        oman = DemoBooking.objects.get(slot__local_date=self.batch_day, slot__local_time=time(10, 30),
                                       lead__phone_dial_code='+968')
        bahrain = DemoBooking.objects.get(slot__local_date=self.batch_day, slot__local_time=time(11, 30),
                                          lead__phone_dial_code='+973')
        self.assertEqual((oman.details['display_time'], bahrain.details['display_time']),
                         ('09:00 am - 10:00 am', '09:00 am - 10:00 am'))

        self.assertIn('Batch: test-batch. Fresh students and parents: Test Student 1 to Test Student 44.', output)
        self.assertIn('Tutors: 6 reused as they are (none created, no Meet link changed).', output)
        self.assertIn('Students and parents (one lead each): 44 created, 0 already there.', output)
        self.assertIn('Demo bookings: 21 created, 0 already there.', output)
        self.assertIn('Diagnostic bookings: 23 created, 0 already there.', output)
        self.assertIn('Tutor assignments: 44 made, 0 already in place.', output)
        self.assertIn('Slot groups complete (the planned bookings, a different tutor each): 22 of 22.', output)
        self.assertIn('Other seed data compared before and after the run (any change is listed below): '
                      '90 bookings, 90 leads, 6 tutors.', output)

    def test_the_batch_plan_is_fixed_by_its_configuration(self):
        plan = self.batch_plan()
        self.assertEqual(plan, self.batch_plan())
        groups = dev_seed.slot_groups(plan)
        self.assertEqual([len(groups[(DEMO, moment)]) for moment in BATCH_TIMES], list(BATCH_DEMO_OCCUPANCY))
        self.assertEqual([len(groups[(DIAGNOSTIC, moment)]) for moment in BATCH_TIMES], list(BATCH_DIAGNOSTIC_OCCUPANCY))
        for (booking_type, _moment), specs in groups.items():
            self.assertLessEqual(len(specs), SLOT_CAPACITY)
            self.assertEqual(len({spec.tutor.key for spec in specs}), len(specs))
            self.assertTrue(all(spec.tutor.booking_type == booking_type for spec in specs))
        # The rotation shares the day between the three tutors of each type.
        self.assertEqual(Counter(spec.tutor.key for spec in plan if spec.booking_type == DEMO),
                         {'demo_tutor_1': 7, 'demo_tutor_2': 7, 'demo_tutor_3': 7})
        self.assertEqual(Counter(spec.tutor.key for spec in plan if spec.booking_type == DIAGNOSTIC),
                         {'diagnostic_tutor_1': 8, 'diagnostic_tutor_2': 8, 'diagnostic_tutor_3': 7})
        self.assertEqual([spec.student_name for spec in plan], [f'Test Student {number}' for number in range(1, 45)])
        self.assertEqual([spec.region.label for spec in plan[:5]], ['India', 'UAE', 'Oman', 'Bahrain', 'India'])
        self.assertEqual(Counter(spec.region.code for spec in plan), {'IN': 11, 'AE': 11, 'OM': 11, 'BH': 11})
        self.assertEqual(len({spec.phone_key for spec in plan}), 44)
        self.assertEqual({spec.syllabus for spec in plan if spec.booking_type == DEMO}, {'CBSE'})

    def test_only_active_slots_inside_the_range_are_booked(self):
        SlotTime.objects.filter(booking_type=DEMO, start_time=time(12, 30)).update(is_active=False)
        plan = self.batch_plan()
        self.assertEqual([moment for kind, moment in dev_seed.slot_groups(plan) if kind == DEMO],
                         [moment for moment in BATCH_TIMES if moment != time(12, 30)])
        self.assertTrue(all(time(9, 30) <= spec.local_time <= time(19, 30) for spec in plan))
        with self.assertRaises(dev_seed.ConfigInvalid) as caught:
            self.batch_plan(slot_range={'from': '22:30', 'to': '23:30'})
        self.assertIn('No active Demo slot time from 22:30 to 23:30', str(caught.exception))

    def test_a_second_batch_run_creates_nothing(self):
        self.seed('--apply')
        self.batch('--apply')
        before = (self.counts(), self.everything_else(), sorted(Lead.objects.values(), key=lambda row: str(row['id'])))
        output = self.batch('--apply')
        self.assertEqual(
            (self.counts(), self.everything_else(), sorted(Lead.objects.values(), key=lambda row: str(row['id']))),
            before,
        )
        self.assertIn('Students and parents (one lead each): 0 created, 44 already there.', output)
        self.assertIn('Demo bookings: 0 created, 21 already there.', output)
        self.assertIn('Diagnostic bookings: 0 created, 23 already there.', output)
        self.assertIn('Tutor assignments: 0 made, 44 already in place.', output)
        self.assertIn('22 of 22', output)

    def test_an_interrupted_batch_run_resumes_without_duplicates(self):
        self.seed('--apply')
        real = dev_seed.create_booking
        calls = []

        def interrupted(request, now=None):
            calls.append(request)
            if len(calls) == 10:
                raise RuntimeError('connection lost')
            return real(request, now=now)

        with mock.patch.object(dev_seed, 'create_booking', side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.batch('--apply')
        self.assertEqual(DemoBooking.objects.filter(slot__local_date=self.batch_day).count(), 9)

        output = self.batch('--apply')
        self.assertEqual(
            (DemoBooking.objects.filter(slot__local_date=self.batch_day).count(),
             DiagnosticBooking.objects.filter(slot__local_date=self.batch_day).count(), len(self.batch_leads())),
            (21, 23, 44),
        )
        self.assertIn('Demo bookings: 12 created, 9 already there.', output)
        self.assertIn('22 of 22', output)

    def test_a_batch_on_a_date_already_come_is_booked_as_of_the_day_before(self):
        self.seed('--apply')
        output = self.batch('--historical', '--apply', target_date=self.past.isoformat())
        self.assertIn('Historical mode: booked and assigned as of', output)
        self.assertEqual(
            (DemoBooking.objects.filter(slot__local_date=self.past).count(),
             DiagnosticBooking.objects.filter(slot__local_date=self.past).count()),
            (21, 23),
        )
        self.assertFalse(DemoBooking.objects.filter(slot__local_date=self.past, assigned_tutor__isnull=True).exists())
        self.assertIn('22 of 22', output)
        # By the real clock the date is gone: without --historical the batch refuses it.
        self.assertBatchRefused(message='is outside the Demo booking window', target_date=self.past.isoformat())

    # ------------------------------------------------------------ what it keeps apart

    def test_a_batch_never_takes_over_another_seed_s_students(self):
        self.seed('--apply')
        # The first seed's numbers: their leads are the first seed's.
        self.assertBatchRefused(message='already belong to leads that are not batch test-batch',
                                phone_numbers={**BATCH_NUMBERS, 'india': {'first': '9000000100'}})
        # Nor another batch's, though its students are Test Student 1, 2, ... too.
        self.batch('--apply')
        self.assertBatchRefused(message='already belong to leads that are not batch other-batch', batch='other-batch')

    def test_the_fingerprint_only_reads_and_shows_what_a_batch_left_alone(self):
        self.seed('--apply')
        self.seed('--historical', '--apply', target_date=self.past.isoformat())
        counts = self.counts()
        before = self.fingerprint()
        self.assertEqual(self.counts(), counts)
        self.assertIn('  tutors: 6 rows, sha256 ', before)
        self.assertIn(f'  bookings [default] Demo {self.past}: 45 rows, sha256 ', before)
        self.assertIn(f'  bookings [default] Diagnostic {self.target}: 45 rows, sha256 ', before)
        self.assertIn('  leads [default]: 90 rows, sha256 ', before)

        self.batch('--apply')
        after = self.fingerprint()
        earlier, later = set(before.splitlines()[1:]), set(after.splitlines()[1:])
        self.assertLessEqual(earlier, later)
        added = sorted(line.split(', sha256')[0] for line in later - earlier)
        self.assertEqual(added, [
            f'  bookings [test-batch] Demo {self.batch_day}: 21 rows',
            f'  bookings [test-batch] Diagnostic {self.batch_day}: 23 rows',
            '  leads [test-batch]: 44 rows',
        ])

    # ------------------------------------------------------------ refusals

    def test_a_slot_without_the_seats_the_plan_needs_stops_the_batch(self):
        self.seed('--apply')

        def another(moment, phone_number):
            create_booking(BookingRequest(
                booking_type=DEMO, date=self.batch_day, time=moment, parent_name='Another Parent',
                phone_dial_code='+971', phone_number=phone_number, student_name='Another Child',
                school='Another School', student_class='Class 7', syllabus='CBSE',
            ))

        # 09:30 gets one booking from the batch: two others leave it the one seat it needs.
        another(time(9, 30), '502222221')
        another(time(9, 30), '502222222')
        self.assertIn('Dry run', self.batch())
        # 11:30 gets three: one other booking leaves two.
        another(time(11, 30), '502222223')
        self.assertBatchRefused(message=f'Demo {self.batch_day} 11:30: 1 other booking(s) already hold its seats, '
                                        'leaving 2 of the 3 this seed books there.')

    def test_a_tutor_busy_at_a_planned_time_stops_the_batch_before_it_writes(self):
        self.seed('--apply')
        booking, _created = create_booking(BookingRequest(
            booking_type=DEMO, date=self.batch_day, time=time(9, 30), parent_name='Another Parent',
            phone_dial_code='+971', phone_number='502222224', student_name='Another Child',
            school='Another School', student_class='Class 7', syllabus='CBSE',
        ))
        assign_tutor(booking, User.objects.get(username='devseed_demo_tutor_1'), actor=self.admin)
        self.assertBatchRefused(message='the Hub would refuse these assignments: Demo Tutor 1 at Demo 09:30.')

    def test_a_batch_reuses_the_tutors_as_they_are(self):
        self.assertBatchRefused(message='does not exist. A batch reuses the tutors')
        self.seed('--apply')
        changed = {**MEET_LINKS, 'demo_tutor_1': 'https://meet.google.com/zzz-zzzz-zzz'}
        self.assertBatchRefused(message="is not devseed_demo_tutor_1's current Meet link. A batch never changes",
                                meet_links=changed)
        self.assertIn('Dry run', self.batch(meet_links=MEET_LINKS))

    def test_each_country_takes_its_own_number_format(self):
        cases = (
            ({'oman': {'first': '51234567'}},
             'phone_numbers.oman: +968 numbers here are national numbers of 8 digits starting with 7 or 9'),
            ({'bahrain': {'first': '17123456'}},
             'phone_numbers.bahrain: +973 numbers here are national numbers of 8 digits starting with 3, 63 or 66'),
            ({'uae': {'first': '5510001'}},
             'phone_numbers.uae: +971 numbers here are national numbers of 9 digits starting with 5'),
            ({'india': {'first': '5100000100'}},
             'phone_numbers.india: +91 numbers here are national numbers of 10 digits starting with 6-9'),
            ({'oman': {'numbers': ['91000100', '91000101']}},
             'phone_numbers.oman.numbers lists 2 numbers; this batch needs 11'),
            ({'oman': {'first': '99999995'}}, 'run out of 8 digits starting with 7 or 9'),
        )
        for change, message in cases:
            with self.subTest(change=change):
                self.assertBatchRefused(message=message, phone_numbers={**BATCH_NUMBERS, **change})
        without_bahrain = {key: value for key, value in BATCH_NUMBERS.items() if key != 'bahrain'}
        self.assertBatchRefused(message='phone_numbers.bahrain must be', phone_numbers=without_bahrain)

    def test_a_batch_names_its_own_date_and_slot_range(self):
        self.assertBatchRefused(message='A batch names its own target_date', target_date=None)
        self.assertBatchRefused(message='A batch needs slot_range', slot_range=None)
        self.assertBatchRefused(message='slot_range.from must not be later',
                                slot_range={'from': '19:30', 'to': '09:30'})
        self.assertBatchRefused(message='batch must be an id', batch='Dec 3!')
        self.assertBatchRefused(message='batch must be an id', batch='default')
        self.assertRefused(message='slot_range belongs to a batch', slot_range={'from': '09:30', 'to': '19:30'})

    def test_a_batch_is_refused_in_production(self):
        self.seed('--apply')
        cases = (
            (dict(STRIPE_LIVE_MODE=True), 'STRIPE_LIVE_MODE is on'),
            (dict(COMMUNICATIONS_SENDING_ENABLED=True), 'COMMUNICATIONS_SENDING_ENABLED is on'),
            (dict(CELERY_BROKER_URL='redis://:secret@eduplus-prod-redis:6379/0'), 'production Redis'),
            (dict(HUB_URL='https://hub.eduportplus.com'), 'is not expected_hub_host'),
        )
        for overrides, message in cases:
            with self.subTest(overrides=overrides), override_settings(**overrides):
                self.assertBatchRefused(message=message)
        # And seed_batch refuses by itself, whoever calls it.
        with open(self.config(**self.batch_config()), encoding='utf-8') as handle:
            config = dev_seed.parse_config(json.load(handle))
        plan = dev_seed.build_batch_plan(config)
        checked = dev_seed.preflight(config, plan)
        self.assertEqual(checked.problems, [])
        with override_settings(STRIPE_LIVE_MODE=True), self.assertRaises(dev_seed.SeedRefused):
            dev_seed.seed_batch(config, plan, checked)
        self.assertFalse(DemoBooking.objects.filter(slot__local_date=self.batch_day).exists())

    def test_a_lead_no_seed_marked_is_never_taken_over(self):
        """Someone's own "Test Student 1" on a configured number is not the batch's, so the batch refuses."""
        self.seed('--apply')
        spec = self.batch_plan()[0]
        Lead.objects.create(
            parent_name='Their Parent', phone_dial_code=spec.region.dial_code, phone_number=spec.phone_number,
            phone_key=spec.phone_key, student_name=spec.student_name, student_name_key=spec.student_key,
            school_name='Their School', grade='Class 9', syllabus='CBSE',
        )
        leads = sorted(Lead.objects.values(), key=lambda row: str(row['id']))
        self.assertBatchRefused(message='already belong to leads that are not batch test-batch')
        self.assertEqual(sorted(Lead.objects.values(), key=lambda row: str(row['id'])), leads)

    def test_a_batch_lead_is_marked_in_the_transaction_that_books_it(self):
        self.seed('--apply')
        with mock.patch.object(dev_seed, 'mark_lead', side_effect=RuntimeError('connection lost')):
            with self.assertRaises(RuntimeError):
                self.batch('--apply')
        # The failed marking took its booking with it: nothing of the batch is left, unmarked or otherwise.
        self.assertFalse(Lead.objects.filter(student_name='Test Student 1').exists())
        self.assertFalse(DemoBooking.objects.filter(slot__local_date=self.batch_day).exists())
        output = self.batch('--apply')
        self.assertIn('Students and parents (one lead each): 44 created, 0 already there.', output)
        self.assertIn('22 of 22', output)
