"""
Cancel Session on a class nobody started (sessions.views): by an administrator
or the student's mentor holding accounts.cancel_session, before or after its
scheduled end -- a Not Started class included -- with a reason, once.

A class that never took place gives the student its hours back. The quota is
derived from the status (sessions.services.CREDIT_RETURNED, never a stored
count), so a cancellation returns the hours exactly once, a repeat changes
nothing, and a class whose hours were already given back -- cancelled, or not
conducted for a reason other than the student's no-show -- is never credited
again. Started, completed, attended and recorded classes are not cancelled, and
nobody outside the student's staff is.
"""
import uuid
from datetime import timedelta

from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework import status

from accounts.models import RoleGroup
from activity.models import ActivityLog
from students.services import build_profile_stats

from . import lifecycle
from .lifecycle import ClassState
from .models import Session
from .services import calculate_credits_used, state_q
from .tests_session_lifecycle import ATTENDED, CANCELLED, SCHEDULED
from .tests_session_outcomes import NOT_CONDUCTED, NO_SHOW, TUTOR_ABSENT, OutcomeWorld

REASON = 'Tutor unavailable'


def permission(name):
    app_label, codename = name.split('.', 1)
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


def role_group(role):
    return RoleGroup.objects.select_related('group').get(role=role).group


class CancelWorld(OutcomeWorld):
    def cancel(self, user, session, reason=REASON):
        """Cancel Session as the Hub sends it: PUT status CANCELLED with its reason (None leaves the reason out)."""
        payload = {'id': str(session.id), 'status': 'CANCELLED'}
        if reason is not None:
            payload['cancellation_reason'] = reason
        return self.put(user, payload)

    def cancel_series(self, user, session, reason=REASON, **extra):
        """The series cancellation (POST /api/sessions/cancel-series/) as ``user``."""
        self.client.force_authenticate(user=user)
        payload = {'session_id': str(session.id), **extra}
        if reason is not None:
            payload['cancellation_reason'] = reason
        return self.client.post(reverse('sessions:cancel-series'), payload, format='json')

    def used(self):
        """Hours of the student's quota used, as the booking check and the Hub read it."""
        return calculate_credits_used(self.student)

    def cancel_logs(self, session):
        return ActivityLog.objects.filter(
            entity_type='session', entity_id=str(session.id), action__in=['session.cancel', 'session.cancel_series'],
        )

    def not_started(self, **fields):
        """A class that ended three hours ago with nobody having started it: Not Started."""
        session = self.make(-timedelta(hours=3), **fields)
        self.assertEqual(lifecycle.class_state(session, self.now), ClassState.NOT_STARTED)
        return session


class CancelNotStartedTests(CancelWorld):
    def test_an_administrator_cancels_a_class_nobody_started_after_its_end(self):
        session = self.not_started()
        res = self.cancel(self.admin, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual((res.data['session']['status'], res.data['session']['class_state']), ('cancelled', 'cancelled'))
        session.refresh_from_db()
        self.assertEqual((session.status, session.cancellation_reason, session.started_at), (CANCELLED, REASON, None))
        # The cancellation, who made it and why are in the activity log.
        log = self.cancel_logs(session).get()
        self.assertEqual((log.action, log.actor, log.student), ('session.cancel', self.admin, self.student))
        self.assertEqual(log.changes['status'], {'old': SCHEDULED, 'new': CANCELLED})
        self.assertEqual(log.context['reason'], REASON)

    def test_the_students_mentor_cancels_it_too_and_another_mentor_does_not(self):
        session = self.not_started()
        res = self.cancel(self.other_mentor, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)
        self.assertEqual(Session.objects.get(pk=session.pk).status, SCHEDULED)
        res = self.cancel(self.mentor, session, 'Public holiday')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        self.assertEqual((session.status, session.cancellation_reason), (CANCELLED, 'Public holiday'))
        self.assertEqual(self.cancel_logs(session).get().actor, self.mentor)

    def test_a_cancellation_reason_is_required(self):
        session = self.not_started()
        for reason in (None, '', '   '):
            with self.subTest(reason=reason):
                res = self.cancel(self.admin, session, reason)
                self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
                self.assertIn('reason is required', res.data['error'])
                res = self.cancel_series(self.admin, session, reason)
                self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
                self.assertIn('reason is required', res.data['error'])
        self.assertEqual(Session.objects.get(pk=session.pk).status, SCHEDULED)
        self.assertFalse(self.cancel_logs(session).exists())

    def test_a_cancelled_class_moves_from_not_started_to_cancelled(self):
        session = self.not_started()
        self.assertIsNotNone(self.row(self.mentor, session, state='not_started'))
        self.assertIsNone(self.row(self.mentor, session, state='cancelled'))
        self.assertEqual(self.cancel(self.mentor, session).status_code, status.HTTP_200_OK)
        self.assertIsNone(self.row(self.mentor, session, state='not_started'))
        row = self.row(self.mentor, session, state='cancelled')
        self.assertEqual(
            (row['status'], row['class_state'], row['cancellation_reason'], row['consumes_credit']),
            ('cancelled', 'cancelled', REASON, False),
        )
        self.assertTrue(Session.objects.filter(state_q(ClassState.CANCELLED, self.now), pk=session.pk).exists())
        self.assertFalse(Session.objects.filter(state_q(ClassState.NOT_STARTED, self.now), pk=session.pk).exists())
        counts = build_profile_stats(self.student, self.admin)['sessions']
        self.assertEqual((counts['not_started'], counts['cancelled']), (0, 1))


class CancelledClassQuotaTests(CancelWorld):
    def test_the_hours_of_a_class_nobody_started_come_back_exactly_once(self):
        kept = self.make(-timedelta(days=1), hours=1.5, started=True)  # Awaiting its tutor's completion: still used.
        session = self.not_started(hours=2)
        self.assertEqual(self.used(), 3.5)
        res = self.cancel(self.mentor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(self.used(), 1.5)
        self.assertEqual(build_profile_stats(self.student, self.admin)['quota']['used_hours'], 1.5)
        self.assertFalse(self.row(self.mentor, session)['consumes_credit'])
        self.assertTrue(self.row(self.mentor, kept)['consumes_credit'])
        # The hours are back in the booking check too: with a quota of 40, 38.5 remain.
        res = self.client.post(self.sessions_url, {
            'student_id': str(self.student.id), 'base_title': 'Algebra', 'series': False,
            'items': [{'start_time': (self.now + timedelta(days=5)).isoformat(), 'duration_hours': 2}],
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(self.used(), 3.5)

    def test_repeating_the_cancellation_changes_nothing(self):
        session = self.not_started(hours=2)
        self.assertEqual(self.cancel(self.mentor, session).status_code, status.HTTP_200_OK)
        self.assertEqual(self.used(), 0.0)
        res = self.cancel(self.admin, session, 'Second attempt')
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_CANCELLED), res.data)
        res = self.cancel_series(self.admin, session, 'Second attempt')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
        session.refresh_from_db()
        self.assertEqual((session.status, session.cancellation_reason), (CANCELLED, REASON))
        self.assertEqual(self.used(), 0.0)
        self.assertEqual(self.cancel_logs(session).count(), 1)

    def test_a_class_whose_hours_were_already_given_back_is_not_credited_again(self):
        kept = self.make(-timedelta(days=2), hours=1, started=True)
        # Not conducted for the tutor's absence: its hours already back.
        returned = self.make(-timedelta(hours=5), hours=2)
        self.assertEqual(self.record(self.mentor, returned, TUTOR_ABSENT).status_code, status.HTTP_200_OK)
        # The student's own no-show: its hours stay used, and only an administrator's correction changes that.
        no_show = self.make(-timedelta(hours=8), hours=1.5)
        self.assertEqual(self.record(self.mentor, no_show, NO_SHOW).status_code, status.HTTP_200_OK)
        self.assertEqual(self.used(), 2.5)
        for session in (returned, no_show):
            with self.subTest(reason=session.outcome_reason):
                res = self.cancel(self.admin, session)
                self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.OUTCOME_RECORDED), res.data)
                res = self.cancel_series(self.admin, session)
                self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
                self.assertEqual(Session.objects.get(pk=session.pk).status, NOT_CONDUCTED)
        self.assertEqual(self.used(), 2.5)
        self.assertTrue(self.row(self.mentor, kept)['consumes_credit'])
        self.assertFalse(self.cancel_logs(returned).exists() or self.cancel_logs(no_show).exists())


class CancelRefusalTests(CancelWorld):
    def test_completed_attended_and_started_classes_are_not_cancelled(self):
        completed = self.make(-timedelta(hours=3), started=True, completed_at=self.now - timedelta(hours=2), completed_by=self.tutor)
        taught = self.taught(self.make(-timedelta(hours=6), started=True))
        fallback_attended = self.make(-timedelta(hours=9), status_value=ATTENDED)  # attended, nobody started it
        started = self.make(-timedelta(minutes=10), started=True)
        before = self.used()
        cases = (
            (completed, lifecycle.SESSION_STARTED), (taught, lifecycle.SESSION_ATTENDED),
            (fallback_attended, lifecycle.SESSION_ATTENDED), (started, lifecycle.SESSION_STARTED),
        )
        for session, code in cases:
            with self.subTest(code=code, status=session.status):
                res = self.cancel(self.admin, session)
                self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, code), res.data)
                res = self.cancel_series(self.admin, session)
                if session.status == SCHEDULED:
                    self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_STARTED), res.data)
                else:
                    self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
                current = Session.objects.get(pk=session.pk)
                self.assertEqual((current.status, current.cancellation_reason), (session.status, None))
                self.assertFalse(self.cancel_logs(session).exists())
        self.assertEqual(self.used(), before)

    def test_nobody_else_cancels_it(self):
        session = self.not_started()
        # Tutors, another mentor, a BDE: refused on both paths.
        for user in (self.tutor, self.other_tutor, self.other_mentor, self.bde):
            with self.subTest(user=user.email):
                res = self.cancel(user, session)
                self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)
                res = self.cancel_series(user, session)
                self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)
        # The student's own account may only rate a class through PUT, and reaches no cancellation at all.
        res = self.cancel(self.student_user, session)
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, res.data)
        res = self.cancel_series(self.student_user, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)
        # Signed out: refused.
        self.client.force_authenticate(user=None)
        res = self.client.put(self.sessions_url, {'id': str(session.id), 'status': 'CANCELLED', 'cancellation_reason': REASON}, format='json')
        self.assertIn(res.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))
        # A mentor whose role no longer carries cancel_session manages the class but does not cancel it.
        role_group('MENTOR').permissions.remove(permission('accounts.cancel_session'))
        res = self.cancel(self.mentor, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)
        res = self.cancel_series(self.mentor, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, res.data)
        current = Session.objects.get(pk=session.pk)
        self.assertEqual((current.status, current.cancellation_reason), (SCHEDULED, None))
        self.assertFalse(self.cancel_logs(session).exists())
        self.assertEqual(self.used(), 1.0)


class CancelSeriesNotStartedTests(CancelWorld):
    def series(self):
        """A three-class series whose first class ended with nobody having started it."""
        series_id = uuid.uuid4()
        classes = []
        for number, starts_in in enumerate((-timedelta(hours=3), timedelta(days=1), timedelta(days=2)), start=1):
            session = self.make(starts_in, series_id=series_id, class_number=number)
            Session.objects.filter(pk=session.pk).update(title=f'Algebra - Class {number}')
            session.refresh_from_db()
            classes.append(session)
        first, second, third = classes
        self.assertEqual(lifecycle.class_state(first, self.now), ClassState.NOT_STARTED)
        return series_id, first, second, third

    def test_a_series_class_nobody_started_is_cancelled_with_a_make_up_class_and_the_quota_adds_up(self):
        series_id, first, second, third = self.series()
        self.assertEqual(self.used(), 3.0)
        makeup_start = self.now + timedelta(days=3)
        res = self.cancel_series(self.mentor, first, new_last_start_time=makeup_start.isoformat(), new_last_duration_hours=1)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(res.data['renumberedCount'], 2)
        first.refresh_from_db()
        self.assertEqual((first.status, first.cancellation_reason), (CANCELLED, REASON))
        self.assertEqual(Session.objects.get(pk=second.pk).class_number, 1)
        self.assertEqual(Session.objects.get(pk=third.pk).class_number, 2)
        makeup = Session.objects.get(series_id=series_id, class_number=3)
        self.assertEqual((makeup.start_time, makeup.status, makeup.title), (makeup_start, SCHEDULED, 'Algebra - Class 3'))
        # The cancelled class's hour came back and the make-up class took one: 3 hours used, as before.
        self.assertEqual(self.used(), 3.0)
        log = self.cancel_logs(first).get()
        self.assertEqual((log.action, log.context['reason'], log.context['renumbered_count']), ('session.cancel_series', REASON, 2))

    def test_a_series_class_nobody_started_with_no_later_class_is_simply_cancelled(self):
        series_id, first, second, third = self.series()
        res = self.cancel_series(self.mentor, third)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual((res.data['renumberedCount'], res.data['newSession']), (0, None))
        # Cancelling the earlier Not Started class without a make-up needs none either when the Hub sends a plain PUT.
        res = self.cancel(self.mentor, first)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(self.used(), 1.0)
        self.assertEqual(Session.objects.filter(series_id=series_id).count(), 3)
        self.assertEqual(Session.objects.get(pk=second.pk).class_number, 2)


class OtherWorkflowsUnchangedTests(CancelWorld):
    def test_upcoming_and_under_way_classes_are_cancelled_as_before(self):
        for session in (self.make(timedelta(days=2)), self.make(-timedelta(minutes=10))):
            with self.subTest(start=session.start_time):
                res = self.cancel(self.mentor, session)
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                self.assertEqual(Session.objects.get(pk=session.pk).status, CANCELLED)

    def test_a_not_started_class_still_takes_its_outcome_and_a_cancelled_one_takes_none(self):
        session = self.not_started()
        other = self.not_started()
        self.assertEqual(self.record(self.mentor, session, NO_SHOW).status_code, status.HTTP_200_OK)
        self.assertEqual(self.cancel(self.mentor, other).status_code, status.HTTP_200_OK)
        res = self.record(self.mentor, other, NO_SHOW)
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_CANCELLED), res.data)
        self.assertEqual(self.used(), 1.0)

    def test_start_completion_and_reschedule_are_as_before(self):
        upcoming = self.make(timedelta(days=1))
        new_start = self.now + timedelta(days=4)
        res = self.put(self.mentor, {'id': str(upcoming.id), 'start_time': new_start.isoformat(), 'duration_hours': 1.5})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        live = self.make(timedelta(minutes=2))
        self.assertEqual(self.start(self.tutor, live).status_code, status.HTTP_200_OK)
        res = self.complete(self.tutor, live)
        self.assertEqual((res.status_code, res.data['completed']), (status.HTTP_200_OK, True), res.data)
        res = self.cancel(self.mentor, live)
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_STARTED), res.data)
        self.assertEqual(self.used(), 2.5)
