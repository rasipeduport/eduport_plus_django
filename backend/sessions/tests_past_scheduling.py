"""
A class is only scheduled for a time still to come (sessions.services.START_IN_PAST): its start strictly later than
now, compared as instants, on every path that sets a class's time -- New Session (single, series, the legacy UTC
``start_time`` shape), Reschedule (PUT) and the make-up class of a series cancellation. Administrators and mentors
alike; one class in the past refuses a whole series and writes nothing.

The clock is held at Tue 8 Dec 2026, 4:09 AM IST (Mon 7 Dec, 5:39 PM in New York).
"""
import uuid
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.urls import reverse
from rest_framework import status

from . import lifecycle
from .models import Session
from .services import START_IN_PAST
from .tests_session_lifecycle import ATTENDED, CANCELLED, SCHEDULED, SessionLifecycleWorld

IST = ZoneInfo('Asia/Kolkata')
NEW_YORK = 'America/New_York'
NOW = datetime(2026, 12, 8, 4, 9, tzinfo=IST)


class PastSchedulingWorld(SessionLifecycleWorld):
    def setUp(self):
        clock = mock.patch('django.utils.timezone.now', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        super().setUp()  # self.now is NOW

    def create(self, user, items, zone='Asia/Kolkata', series=False):
        self.client.force_authenticate(user=user)
        payload = {'student_id': str(self.student.id), 'base_title': 'Algebra', 'series': series, 'items': items}
        if zone is not None:
            payload['timezone'] = zone
        return self.client.post(self.sessions_url, payload, format='json')

    @staticmethod
    def wall(date, at, hours=1):
        return {'local_date': date, 'local_time': at, 'duration_hours': hours}

    @staticmethod
    def utc(instant, hours=1):
        return {'start_time': instant.isoformat(), 'duration_hours': hours}

    def reschedule(self, user, session, start):
        return self.put(user, {'id': str(session.id), 'start_time': start.isoformat(), 'duration_hours': 1})

    def assert_in_past(self, res, *fragments):
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
        self.assertEqual(res.data['code'], START_IN_PAST, res.data)
        self.assertIn('Choose a date and time later than now.', res.data['error'])
        for fragment in fragments:
            self.assertIn(fragment, res.data['error'])

    def classes(self):
        return Session.objects.filter(student=self.student).count()


class NewSessionTests(PastSchedulingWorld):
    def test_the_start_must_be_strictly_later_than_now(self):
        cases = [
            ('2026-12-07', '17:00', False),  # yesterday
            ('2026-12-08', '03:00', False),  # earlier today
            ('2026-12-08', '04:00', False),
            ('2026-12-08', '04:09', False),  # exactly now
            ('2026-12-08', '04:10', True),   # one minute ahead
            ('2026-12-08', '05:00', True),
            ('2026-12-09', '10:00', True),   # tomorrow
        ]
        for date, at, allowed in cases:
            with self.subTest(date=date, at=at):
                res = self.create(self.mentor, [self.wall(date, at)])
                if allowed:
                    self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                    Session.objects.filter(id=res.data['sessions'][0]['id']).delete()
                else:
                    self.assert_in_past(res, 'This session cannot start in the past')
                    self.assertEqual(self.classes(), 0)

    def test_the_message_names_the_start_in_the_zone_it_was_entered_in(self):
        res = self.create(self.mentor, [self.wall('2026-12-08', '03:00')])
        self.assert_in_past(res, '3:00 AM IST on Tue 8 Dec 2026 has already passed')
        self.assertEqual(datetime.fromisoformat(res.data['start_time']), datetime(2026, 12, 8, 3, 0, tzinfo=IST))

    def test_the_legacy_utc_shape_is_held_to_the_same_rule(self):
        self.assert_in_past(self.create(self.mentor, [self.utc(NOW - timedelta(days=1))], zone=None))
        self.assert_in_past(self.create(self.mentor, [self.utc(NOW)], zone=None))
        self.assertEqual(self.classes(), 0)
        res = self.create(self.mentor, [self.utc(NOW + timedelta(minutes=1))], zone=None)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)

    def test_one_class_in_the_past_refuses_the_whole_series_and_creates_nothing(self):
        for items in (
            [self.wall('2026-12-09', '10:00'), self.wall('2026-12-08', '03:00'), self.wall('2026-12-10', '10:00')],
            [self.utc(NOW + timedelta(days=1)), self.utc(NOW - timedelta(hours=1)), self.utc(NOW + timedelta(days=2))],
        ):
            with self.subTest(shape='local' if 'local_date' in items[0] else 'utc'):
                res = self.create(self.mentor, items, series=True, zone='Asia/Kolkata' if 'local_date' in items[0] else None)
                self.assert_in_past(res, 'Class 2 cannot start in the past')
                self.assertEqual(self.classes(), 0)

    def test_a_series_entirely_still_to_come_is_created(self):
        res = self.create(self.mentor, [self.wall('2026-12-08', '04:10'), self.wall('2026-12-09', '10:00')], series=True)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(self.classes(), 2)

    def test_a_new_york_student_books_a_time_still_to_come_there(self):
        # 4:09 AM IST on 8 Dec is 5:39 PM on 7 Dec in New York: that evening is still ahead there.
        self.student.timezone = NEW_YORK
        self.student.save(update_fields=['timezone'])
        res = self.create(self.mentor, [self.wall('2026-12-07', '18:00')], zone=NEW_YORK)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        booked = Session.objects.get(id=res.data['sessions'][0]['id'])
        self.assertEqual(booked.start_time, datetime(2026, 12, 7, 23, 0, tzinfo=ZoneInfo('UTC')))
        booked.delete()  # so the next class does not overlap it
        res = self.create(self.mentor, [self.wall('2026-12-07', '17:40')], zone=NEW_YORK)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        # ...while 5:30 PM there has already gone, and so has 6 PM on 7 Dec read in India.
        self.assert_in_past(self.create(self.mentor, [self.wall('2026-12-07', '17:30')], zone=NEW_YORK),
                            '5:30 PM EST on Mon 7 Dec 2026 has already passed')
        self.assert_in_past(self.create(self.mentor, [self.wall('2026-12-07', '18:00')], zone='Asia/Kolkata'))

    def test_administrators_follow_the_same_rule(self):
        self.assert_in_past(self.create(self.admin, [self.wall('2026-12-07', '17:00')]))
        self.assertEqual(self.classes(), 0)

    def test_permission_checks_still_come_first(self):
        for user in (self.tutor, self.other_mentor):
            with self.subTest(user=user.email):
                res = self.create(user, [self.wall('2026-12-07', '17:00')])
                self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)


class RescheduleTests(PastSchedulingWorld):
    def test_a_class_is_only_moved_to_a_time_still_to_come(self):
        upcoming = self.make(timedelta(days=2))
        booked = upcoming.start_time
        for start in (NOW - timedelta(days=1), NOW - timedelta(minutes=5), NOW):
            with self.subTest(start=start.isoformat()):
                self.assert_in_past(self.reschedule(self.mentor, upcoming, start), 'This session cannot start in the past')
                upcoming.refresh_from_db()
                self.assertEqual(upcoming.start_time, booked)
        res = self.reschedule(self.mentor, upcoming, NOW + timedelta(minutes=1))
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        upcoming.refresh_from_db()
        self.assertEqual(upcoming.start_time, NOW + timedelta(minutes=1))

    def test_an_ended_class_nobody_started_is_moved_to_a_future_time(self):
        ended = self.make(-timedelta(days=1))
        self.assert_in_past(self.reschedule(self.mentor, ended, NOW - timedelta(hours=2)))
        res = self.reschedule(self.mentor, ended, NOW + timedelta(days=1))
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        ended.refresh_from_db()
        self.assertEqual((ended.start_time, ended.status, ended.started_at), (NOW + timedelta(days=1), SCHEDULED, None))
        self.assertEqual(lifecycle.class_state(ended, NOW), lifecycle.ClassState.UPCOMING)

    def test_administrators_follow_the_same_rule(self):
        upcoming = self.make(timedelta(days=2))
        self.assert_in_past(self.reschedule(self.admin, upcoming, NOW - timedelta(hours=1)))

    def test_the_existing_refusals_keep_their_precedence(self):
        started = self.make(-timedelta(minutes=10), started=True)
        res = self.reschedule(self.mentor, started, NOW - timedelta(hours=1))
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_STARTED))
        attended = self.make(-timedelta(days=2), status_value=ATTENDED)
        res = self.reschedule(self.mentor, attended, NOW - timedelta(hours=1))
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_ATTENDED))
        ended = self.make(-timedelta(hours=3))
        res = self.put(self.mentor, {'id': str(ended.id), 'status': 'ATTENDED',
                                     'start_time': (NOW - timedelta(hours=1)).isoformat(), 'duration_hours': 1})
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res.data['error'], 'Reschedule a session and mark it attended separately.')


class MakeUpClassTests(PastSchedulingWorld):
    def setUp(self):
        super().setUp()
        series_id = uuid.uuid4()
        self.series = [
            Session.objects.create(
                student=self.student, tutor=self.tutor, title=f'Algebra - Class {day}', series_id=series_id,
                class_number=day, start_time=NOW + timedelta(days=day), end_time=NOW + timedelta(days=day, hours=1),
            )
            for day in (1, 2, 3)
        ]

    def cancel(self, user, makeup_start, url_name='cancel-series'):
        self.client.force_authenticate(user=user)
        return self.client.post(reverse(f'sessions:{url_name}'), {
            'session_id': str(self.series[0].id), 'cancellation_reason': 'Student unwell',
            'new_last_start_time': makeup_start.isoformat(), 'new_last_duration_hours': 1,
        }, format='json')

    def assert_untouched(self):
        rows = list(Session.objects.filter(student=self.student).order_by('start_time')
                    .values_list('id', 'status', 'class_number', 'cancellation_reason'))
        self.assertEqual(rows, [(s.id, SCHEDULED, s.class_number, None) for s in self.series])

    def test_a_make_up_class_in_the_past_cancels_nothing(self):
        for url_name in ('cancel-series', 'cancel-series-alias'):
            for start in (NOW - timedelta(days=4), NOW):
                with self.subTest(url=url_name, start=start.isoformat()):
                    self.assert_in_past(self.cancel(self.mentor, start, url_name), 'The make-up class cannot start in the past')
                    self.assert_untouched()

    def test_administrators_follow_the_same_rule(self):
        self.assert_in_past(self.cancel(self.admin, NOW - timedelta(hours=1)))
        self.assert_untouched()

    def test_a_make_up_class_still_to_come_is_booked(self):
        res = self.cancel(self.mentor, NOW + timedelta(days=4))
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.series[0].refresh_from_db()
        self.assertEqual(self.series[0].status, CANCELLED)
        self.assertTrue(Session.objects.filter(student=self.student, start_time=NOW + timedelta(days=4),
                                               status=SCHEDULED).exists())
