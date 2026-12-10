"""
Tutor Earnings activation and eligibility (earnings.eligibility).

A normal session counts only when someone started it and its assigned
tutor's own notes completed it after its scheduled end -- however long after:
there is no deadline and no approval -- and only when it was scheduled to end
at or after the activation that migration 0001 records. Nothing from before
the activation is backfilled; a start alone, staff attendance and a recorded
No-show / Not Conducted never count. (Diagnostic and Demo bookings:
tests_bookings.)
"""
import importlib
from datetime import timedelta

from django.apps import apps as django_apps
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework import status

from sessions.models import Session
from sessions.tests_session_lifecycle import ATTENDED, CANCELLED, SessionLifecycleWorld

from . import eligibility
from .models import TutorEarningsActivation


class EarningsWorld(SessionLifecycleWorld):
    def activate(self, at):
        TutorEarningsActivation.objects.update_or_create(id=1, defaults={'activated_at': at})

    def eligible(self):
        return set(eligibility.eligible_sessions().values_list('pk', flat=True))

    def assert_counts(self, session, expected):
        session.refresh_from_db()
        self.assertEqual(session.pk in self.eligible(), expected)
        self.assertEqual(eligibility.is_eligible(session), expected)

    def taught(self, session, tutor=None, attended_by=None, notes=True):
        """SessionLifecycleWorld.taught, then (``notes``) its tutor's notes: a class counts only with its notes in."""
        session = super().taught(session, tutor=tutor, attended_by=attended_by)
        if notes:
            res = self.notes(tutor or session.tutor, session)
            self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
            session.refresh_from_db()
        return session

    def record_outcome(self, user, session, reason, note=None):
        self.client.force_authenticate(user=user)
        return self.client.post(
            reverse('sessions:session-outcome', args=[session.id]), {'reason': reason, 'note': note}, format='json',
        )


class ActivationTests(EarningsWorld):
    def test_the_migration_activated_earnings_once_when_it_was_applied(self):
        activation = TutorEarningsActivation.objects.get()
        self.assertEqual(activation.id, 1)
        self.assertLessEqual(activation.activated_at, timezone.now())
        self.assertEqual(eligibility.activated_at(), activation.activated_at)
        # Applying it again keeps the first moment.
        migration = importlib.import_module('earnings.migrations.0001_initial')
        migration.record_activation(django_apps, None)
        self.assertEqual(TutorEarningsActivation.objects.get().activated_at, activation.activated_at)

    def test_there_is_only_ever_one_activation(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            TutorEarningsActivation.objects.create(id=2, activated_at=self.now)

    def test_without_an_activation_nothing_counts_and_tutors_still_complete_classes(self):
        TutorEarningsActivation.objects.all().delete()
        session = self.taught(self.make(-timedelta(hours=2), started=True))
        self.assertIsNone(eligibility.activated_at())
        self.assert_counts(session, False)


class EligibilityTests(EarningsWorld):
    def test_classes_that_ended_before_the_activation_are_never_backfilled(self):
        # Rows that exist when earnings is activated: completed by the tutor,
        # attended by staff, never closed, days old.
        completed = self.make(
            -timedelta(days=5), status_value=ATTENDED, started=True,
            completed_at=self.now - timedelta(days=4), completed_by=self.tutor,
        )
        staff_attended = self.make(-timedelta(hours=30), status_value=ATTENDED, started=True)
        open_past = self.make(-timedelta(hours=26), started=True)
        late = self.make(-timedelta(days=4), started=True)
        self.activate(self.now - timedelta(hours=1))
        # The tutor still completes the older classes after the activation, however late, and they are attended...
        self.assertTrue(self.complete(self.tutor, staff_attended).data['completed'])
        for session in (open_past, late):
            self.taught(session)
        # ...but none of them ever counts.
        for session in (completed, staff_attended, open_past, late):
            with self.subTest(start_time=session.start_time):
                self.assert_counts(session, False)
        self.assertEqual(self.eligible(), set())

    def test_a_class_ending_exactly_at_the_activation_counts(self):
        session = self.make(-timedelta(hours=2), started=True)
        self.activate(session.end_time)
        self.taught(session)
        self.assert_counts(session, True)
        self.activate(session.end_time + timedelta(seconds=1))
        self.assert_counts(session, False)

    def test_after_the_activation_only_the_tutors_completion_of_a_started_class_once_attended_makes_it_count(self):
        self.activate(self.now - timedelta(days=7))
        started_by_mentor = self.make(-timedelta(hours=2), started=True, starter=self.mentor)
        started_by_tutor = self.make(-timedelta(hours=3), started=True)
        unstarted = self.make(-timedelta(hours=4))
        # Attended without the tutor's completion: rows from before attendance required it.
        staff_attended = self.make(-timedelta(hours=5), started=True, status_value=ATTENDED)
        staff_notes = self.make(-timedelta(hours=6), started=True, status_value=ATTENDED)
        started_only = self.make(-timedelta(hours=7), started=True, starter=self.admin)
        no_show = self.make(-timedelta(hours=8), started=True)
        cancelled = self.make(-timedelta(hours=9), status_value=CANCELLED)
        upcoming = self.make(timedelta(days=1))
        completed_only = self.make(-timedelta(hours=10), started=True)
        tutor_notes_only = self.make(-timedelta(hours=11), started=True)
        for session in (started_by_mentor, started_by_tutor):
            self.taught(session)
        # Nobody started it: its tutor cannot complete it, so it never counts.
        self.assertEqual(self.complete(self.tutor, unstarted).status_code, status.HTTP_409_CONFLICT)
        # Attendance without the tutor's completion never counts -- nor can it be given any more:
        # Mark Attended waits for the completion.
        res = self.attend(self.mentor, self.make(-timedelta(hours=12), started=True))
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, 'SESSION_NOT_COMPLETED'), res.data)
        # Nor do staff notes on an attended class.
        res = self.put(self.admin, {'id': str(staff_notes.id), 'notes_link': 'https://example.com/staff'})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(self.record_outcome(self.mentor, no_show, 'STUDENT_NO_SHOW').status_code, status.HTTP_200_OK)
        # The tutor's completion alone, before its attendance, does not count yet.
        self.assertTrue(self.complete(self.tutor, completed_only).data['completed'])
        # Nor do the tutor's notes alone: they never complete a class.
        res = self.notes(self.tutor, tutor_notes_only)
        self.assertEqual((res.status_code, res.data['completed']), (status.HTTP_200_OK, False))

        counted = {started_by_mentor.pk, started_by_tutor.pk}
        self.assertEqual(self.eligible(), counted)
        for session in (started_by_mentor, started_by_tutor, unstarted, staff_attended, staff_notes, started_only,
                        no_show, cancelled, upcoming, completed_only, tutor_notes_only):
            with self.subTest(start_time=session.start_time):
                self.assert_counts(session, session.pk in counted)

    def test_a_taught_class_counts_only_with_its_notes_in(self):
        self.activate(self.now - timedelta(days=7))
        # Completed by its tutor and attended, with no notes: it does not count.
        session = self.taught(self.make(-timedelta(hours=2), started=True), notes=False)
        self.assertIsNone(session.notes_link)
        self.assert_counts(session, False)
        # Its tutor's notes, whenever they come in, make it count.
        self.assertEqual(self.notes(self.tutor, session).status_code, status.HTTP_200_OK)
        self.assert_counts(session, True)
        # Blank notes are no notes.
        Session.objects.filter(pk=session.pk).update(notes_link='')
        self.assert_counts(session, False)
        # A file uploaded as its notes is its notes.
        self.assertEqual(self.upload_notes(self.tutor, session).status_code, status.HTTP_200_OK)
        self.assert_counts(session, True)

    def test_a_counted_class_counts_as_booked_however_late_its_completion(self):
        self.activate(self.now - timedelta(days=30))
        session = self.taught(self.make(-timedelta(days=12), hours=1.5, started=True))
        self.assert_counts(session, True)
        self.assertEqual(session.duration_hours, 1.5)

    def test_a_completion_days_after_the_class_counts_with_no_approval_and_a_recorded_no_show_never(self):
        self.activate(self.now - timedelta(days=7))
        noted = self.make(-timedelta(days=4), started=True)
        recorded = self.make(-timedelta(days=3), started=True)
        self.taught(noted)
        self.assert_counts(noted, True)
        self.assertEqual(self.record_outcome(self.mentor, recorded, 'TUTOR_ABSENT').status_code, status.HTTP_200_OK)
        # Its tutor's completion and notes are refused once its outcome is recorded: it never counts.
        self.assertEqual(self.complete(self.tutor, recorded).status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(self.notes(self.tutor, recorded).status_code, status.HTTP_409_CONFLICT)
        self.assert_counts(recorded, False)

    def test_a_completion_is_dated_by_the_tutors_complete_session(self):
        self.activate(self.now - timedelta(days=7))
        session = self.make(-timedelta(days=4), started=True)
        before = timezone.now()
        self.complete(self.tutor, session)
        session.refresh_from_db()
        self.assertGreaterEqual(session.completed_at, before)
        self.assertEqual(session.completed_by, self.tutor)

    def test_a_completion_before_the_scheduled_end_counts_once_attended(self):
        # Complete Session may come before the scheduled end: the class counts once attended, as booked.
        self.activate(self.now - timedelta(days=1))
        session = self.make(-timedelta(minutes=30), hours=1, started=True)
        self.taught(session)
        self.assertLess(session.completed_at, session.end_time)
        self.assert_counts(session, True)
        self.assertEqual(session.duration_hours, 1.0)

    def test_a_completion_no_longer_matching_the_assigned_tutor_never_counts(self):
        # A tutor swapped on a completed row outside the API (the Django admin) takes it out.
        self.activate(self.now - timedelta(days=1))
        session = self.taught(self.make(-timedelta(hours=2), started=True))
        self.assert_counts(session, True)
        Session.objects.filter(pk=session.pk).update(tutor=self.other_tutor)
        self.assert_counts(session, False)

    def test_a_former_tutors_completion_counts_from_the_activation(self):
        # Attended without the tutor's completion (rows from before attendance required it): nothing counts yet.
        old = self.make(-timedelta(days=10), started=True, status_value=ATTENDED)
        recent = self.make(-timedelta(hours=30), started=True, status_value=ATTENDED)
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/students/reassign/', {
            'id': str(self.student.id), 'mentor': str(self.mentor.id), 'tutor': str(self.other_tutor.id),
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.activate(self.now - timedelta(days=5))
        self.assertEqual(self.eligible(), set())
        # Its former tutor completes the attended class later, explicitly, and adds its notes: then it counts.
        self.assertTrue(self.complete(self.tutor, recent).data['completed'])
        # The old one is completed too, days later -- but it ended before the activation.
        self.assertTrue(self.complete(self.tutor, old).data['completed'])
        for session in (recent, old):
            self.assertEqual(self.notes(self.tutor, session).status_code, status.HTTP_200_OK)
        self.assertEqual(self.eligible(), {recent.pk})
        self.assert_counts(old, False)
        self.assert_counts(recent, True)
