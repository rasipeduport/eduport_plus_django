"""
Start Session, the tutor's Complete Session, the tutor's notes and Mark
Attended (sessions.lifecycle), and the session edits that may no longer touch
a started, past or attended class (sessions.views, the reassignment views).

A class is started by its assigned tutor, the student's mentor or an
administrator, from 5 minutes before its scheduled start until its scheduled
end, by the server's clock; a start never completes it on its own. It is
completed only by its assigned tutor's Complete Session, any time once it has
been started -- before or after its scheduled end; the tutor's notes, staff
attendance, notes and recordings never complete it. It is marked attended
only once its tutor completed it -- never by the clock, so a class nobody
started or completed is cancelled, rescheduled or recorded as its outcome
instead; staff resource links wait for that attendance; and it always counts
as the class that was booked. A tutor whose student moved on keeps their own classes
to complete.
"""
import shutil
import tempfile
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from activity.models import ActivityLog
from activity.utils import log_activity
from homework.models import Homework
from students.models import StatusChoices, Student

from . import lifecycle
from .models import Session, SessionStatusChoices

User = get_user_model()

SCHEDULED = SessionStatusChoices.SCHEDULED
ATTENDED = SessionStatusChoices.ATTENDED
CANCELLED = SessionStatusChoices.CANCELLED

PDF_BYTES = b'%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n'
_MEDIA_TMP = tempfile.mkdtemp(prefix='session-lifecycle-media-')


@override_settings(MEDIA_ROOT=_MEDIA_TMP)
class SessionLifecycleWorld(APITestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA_TMP, ignore_errors=True)

    def setUp(self):
        def staff(email, name, role):
            return User.objects.create_user(email=email, password='x', full_name=name, role=role, is_staff=role != 'STUDENT')

        self.admin = staff('lc_admin@eduport.com', 'Lc Admin', 'ADMIN')
        self.mentor = staff('lc_mentor@eduport.com', 'Lc Mentor', 'MENTOR')
        self.other_mentor = staff('lc_mentor2@eduport.com', 'Lc Mentor Two', 'MENTOR')
        self.tutor = staff('lc_tutor@eduport.com', 'Lc Tutor', 'TUTOR')
        self.other_tutor = staff('lc_tutor2@eduport.com', 'Lc Tutor Two', 'TUTOR')
        self.bde = staff('lc_bde@eduport.com', 'Lc Bde', 'BDE')
        self.student_user = staff('lc_student@eduport.com', 'Lc Stu', 'STUDENT')
        self.student = Student.objects.create(
            profile=self.student_user, student_code='EDPLC1', full_name='Lc Stu',
            mentor=self.mentor, tutor=self.tutor, total_class_quota=40, status=StatusChoices.ACTIVATED,
        )
        self.sessions_url = reverse('sessions:sessions-list-create-update')
        self.now = timezone.now().replace(microsecond=0)

    # -- helpers ---------------------------------------------------------

    def make(self, starts_in, hours=1, status_value=SCHEDULED, tutor=None, started=False, starter=None, **fields):
        """
        A class starting ``starts_in`` from now (negative = in the past),
        optionally started at its scheduled time by ``starter`` (its tutor by default).
        """
        start = self.now + starts_in
        tutor = tutor or self.tutor
        if started:
            fields.setdefault('started_at', start)
            fields.setdefault('started_by', starter or tutor)
        return Session.objects.create(
            student=self.student, tutor=tutor, title='Algebra',
            start_time=start, end_time=start + timedelta(hours=hours), status=status_value, **fields,
        )

    def start(self, user, session):
        self.client.force_authenticate(user=user)
        return self.client.post(reverse('sessions:session-start', args=[session.id]), format='json')

    def put(self, user, payload):
        self.client.force_authenticate(user=user)
        return self.client.put(self.sessions_url, payload, format='json')

    def notes(self, user, session, link='https://example.com/notes'):
        return self.put(user, {'id': str(session.id), 'notes_link': link})

    def upload_notes(self, user, session):
        self.client.force_authenticate(user=user)
        url = reverse('sessions:session-file-upload', args=[session.id, 'notes'])
        payload = {'file': SimpleUploadedFile('notes.pdf', PDF_BYTES, content_type='application/pdf')}
        return self.client.post(url, payload, format='multipart')

    def complete(self, user, session):
        """Complete Session (POST /api/sessions/<id>/complete/) as ``user``."""
        self.client.force_authenticate(user=user)
        return self.client.post(reverse('sessions:session-complete', args=[session.id]), format='json')

    def attend(self, user, session, **extra):
        """Mark Attended (PUT status ATTENDED) as ``user``."""
        return self.put(user, {'id': str(session.id), 'status': 'ATTENDED', **extra})

    def taught(self, session, tutor=None, attended_by=None):
        """``session`` completed by its tutor (Complete Session) and then marked attended by the student's mentor."""
        res = self.complete(tutor or session.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertTrue(res.data['completed'], res.data)
        res = self.attend(attended_by or self.mentor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        return session

    def logs(self, session, action):
        return ActivityLog.objects.filter(entity_id=str(session.id), action=action)


class StartSessionTests(SessionLifecycleWorld):
    def test_start_opens_exactly_five_minutes_before_the_scheduled_start(self):
        session = self.make(timedelta(days=1))
        opens = session.start_time - timedelta(minutes=5)
        with self.assertRaises(lifecycle.SessionStateError) as refused:
            with transaction.atomic():
                lifecycle.start_session(session, self.tutor, now=opens - timedelta(seconds=1))
        self.assertEqual(refused.exception.code, lifecycle.START_TOO_EARLY)
        with transaction.atomic():
            started, changed = lifecycle.start_session(session, self.tutor, now=opens)
        self.assertTrue(changed)
        self.assertEqual(started.started_at, opens)

    def test_the_api_tells_each_session_when_its_start_opens(self):
        session = self.make(timedelta(days=1))
        self.client.force_authenticate(user=self.tutor)
        row = next(r for r in self.client.get(self.sessions_url).data['sessions'] if r['id'] == str(session.id))
        self.assertEqual(row['start_opens_at'], (session.start_time - timedelta(minutes=5)).isoformat())
        self.assertIsNone(row['started_at'])
        self.assertIsNone(row['completed_at'])
        self.assertEqual(row['duration_hours'], 1.0)

    def test_starting_before_the_window_is_refused_by_the_backend(self):
        session = self.make(timedelta(minutes=10))
        res = self.start(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT, res.data)
        self.assertEqual(res.data['code'], lifecycle.START_TOO_EARLY)
        self.assertEqual(res.data['opens_at'], (session.start_time - timedelta(minutes=5)).isoformat())
        session.refresh_from_db()
        self.assertIsNone(session.started_at)
        self.assertFalse(self.logs(session, 'session.start').exists())

    def test_the_assigned_tutor_starts_it_by_the_server_clock(self):
        session = self.make(timedelta(minutes=3))
        before = timezone.now()
        self.client.force_authenticate(user=self.tutor)
        res = self.client.post(
            reverse('sessions:session-start', args=[session.id]),
            {'started_at': '2020-01-01T00:00:00Z'},  # ignored: the server's clock decides
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertTrue(res.data['changed'])
        session.refresh_from_db()
        self.assertGreaterEqual(session.started_at, before)
        self.assertLessEqual(session.started_at, timezone.now())
        self.assertEqual(session.started_by, self.tutor)
        self.assertEqual(session.status, SCHEDULED)
        self.assertEqual(res.data['session']['started_by_profile']['id'], str(self.tutor.id))
        log = self.logs(session, 'session.start').get()
        self.assertEqual(log.actor_role, 'TUTOR')
        self.assertEqual(log.context['duration_hours'], 1.0)

    def test_a_class_under_way_can_still_be_started_until_its_scheduled_end(self):
        session = self.make(-timedelta(minutes=50))
        self.assertEqual(self.start(self.tutor, session).status_code, status.HTTP_200_OK)

    def test_a_class_whose_time_has_passed_cannot_be_started(self):
        session = self.make(-timedelta(hours=2))
        res = self.start(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], lifecycle.START_WINDOW_CLOSED)

    def test_repeated_starts_change_nothing(self):
        session = self.make(timedelta(minutes=2))
        first = self.start(self.tutor, session)
        session.refresh_from_db()
        started_at = session.started_at
        second = self.start(self.tutor, session)
        self.assertEqual(second.status_code, status.HTTP_200_OK, second.data)
        self.assertFalse(second.data['changed'])
        session.refresh_from_db()
        self.assertTrue(first.data['changed'])
        self.assertEqual(session.started_at, started_at)
        self.assertEqual(self.logs(session, 'session.start').count(), 1)

    def test_another_tutor_cannot_start_it(self):
        session = self.make(timedelta(minutes=2))
        res = self.start(self.other_tutor, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(res.data['code'], lifecycle.NOT_ASSIGNED)
        session.refresh_from_db()
        self.assertIsNone(session.started_at)

    def test_the_students_tutor_cannot_start_a_class_assigned_to_someone_else(self):
        session = self.make(timedelta(minutes=2), tutor=self.other_tutor)
        res = self.start(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.start(self.other_tutor, session).status_code, status.HTTP_200_OK)

    def test_the_students_mentor_and_an_administrator_can_start_it(self):
        for user in (self.mentor, self.admin):
            with self.subTest(role=user.role):
                session = self.make(timedelta(minutes=2, days=1 if user is self.admin else 0))
                if user is self.admin:
                    # The same window holds for them: not before 5 minutes ahead.
                    self.assertEqual(self.start(user, session).data['code'], lifecycle.START_TOO_EARLY)
                    session.start_time = self.now + timedelta(minutes=4)
                    session.end_time = session.start_time + timedelta(hours=1)
                    session.save(update_fields=['start_time', 'end_time'])
                res = self.start(user, session)
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                self.assertTrue(res.data['changed'])
                session.refresh_from_db()
                self.assertEqual(session.started_by, user)
                self.assertIsNotNone(session.started_at)
                # A start is operational: it never completes the class.
                self.assertEqual(session.status, SCHEDULED)
                self.assertIsNone(session.completed_at)
                self.assertEqual(self.logs(session, 'session.start').get().actor_role, user.role)

    def test_a_mentor_of_another_student_cannot_start_it(self):
        session = self.make(timedelta(minutes=2))
        res = self.start(self.other_mentor, session)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(res.data['code'], lifecycle.NOT_ASSIGNED)

    def test_bde_and_student_cannot_start_it(self):
        session = self.make(timedelta(minutes=2))
        for user in (self.bde, self.student_user):
            with self.subTest(role=user.role):
                self.assertEqual(self.start(user, session).status_code, status.HTTP_403_FORBIDDEN)
        session.refresh_from_db()
        self.assertIsNone(session.started_at)

    def test_the_first_start_is_kept_whoever_starts_again(self):
        session = self.make(timedelta(minutes=2))
        self.assertTrue(self.start(self.mentor, session).data['changed'])
        for user in (self.tutor, self.admin, self.mentor):
            with self.subTest(role=user.role):
                res = self.start(user, session)
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                self.assertFalse(res.data['changed'])
        session.refresh_from_db()
        self.assertEqual(session.started_by, self.mentor)
        self.assertEqual(self.logs(session, 'session.start').count(), 1)

    def test_a_cancelled_session_cannot_be_started(self):
        session = self.make(timedelta(minutes=2), status_value=CANCELLED, cancellation_reason='Sick')
        res = self.start(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], lifecycle.SESSION_CANCELLED)

    def test_an_attended_session_cannot_be_started(self):
        session = self.make(-timedelta(minutes=30), status_value=ATTENDED)
        res = self.start(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], lifecycle.SESSION_ATTENDED)

    def test_an_unknown_session_is_404(self):
        self.client.force_authenticate(user=self.tutor)
        res = self.client.post(reverse('sessions:session-start', args=['00000000-0000-0000-0000-000000000000']))
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)


class CompleteSessionTests(SessionLifecycleWorld):
    """Complete Session: the assigned tutor's explicit completion, once the class has been started."""

    def test_the_tutor_completes_the_class_before_its_end_whoever_started_it(self):
        for starter in (self.tutor, self.mentor, self.admin):
            with self.subTest(started_by=starter.role):
                session = self.make(-timedelta(minutes=20))
                # Started by the tutor, the mentor or an administrator, through the real Start.
                with transaction.atomic():
                    lifecycle.start_session(session, starter, now=session.start_time)
                res = self.complete(self.tutor, session)
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                self.assertTrue(res.data['completed'])
                session.refresh_from_db()
                self.assertEqual((session.started_by, session.completed_by), (starter, self.tutor))
                self.assertLess(session.completed_at, session.end_time)
                # Awaiting its attendance: still SCHEDULED, with the time and length it was booked for.
                self.assertEqual(session.status, SCHEDULED)
                self.assertEqual(session.duration_hours, 1.0)
                self.assertEqual(lifecycle.class_state(session, timezone.now()), lifecycle.ClassState.COMPLETED)
                self.assertEqual(res.data['session']['class_state'], 'completed')
                log = self.logs(session, 'session.complete').get()
                self.assertEqual((log.actor_role, log.changes), ('TUTOR', {}))

    def test_the_five_minute_early_start_still_holds_and_completion_follows_it_at_once(self):
        session = self.make(timedelta(minutes=4))
        res = self.start(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        res = self.complete(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        # No scheduled-start or scheduled-end restriction beyond the start itself.
        self.assertLess(session.completed_at, session.start_time)
        self.assertGreaterEqual(session.completed_at, session.started_at)
        too_early = self.make(timedelta(minutes=30))
        self.assertEqual(self.start(self.tutor, too_early).data['code'], lifecycle.START_TOO_EARLY)

    def test_a_class_nobody_started_is_not_completed(self):
        for label, session in {
            'tomorrow': self.make(timedelta(days=1)),
            'under way, not started': self.make(-timedelta(minutes=20)),
            'over, not started': self.make(-timedelta(hours=3)),
        }.items():
            with self.subTest(label):
                res = self.complete(self.tutor, session)
                self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_NOT_STARTED))
                session.refresh_from_db()
                self.assertIsNone(session.completed_at)

    def test_only_its_assigned_tutor_completes_it(self):
        session = self.make(-timedelta(minutes=20), started=True)
        res = self.complete(self.other_tutor, session)
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_403_FORBIDDEN, lifecycle.NOT_ASSIGNED))
        # Staff hold no tutor completion: the endpoint is the tutor's (accounts.edit_session_notes).
        for user in (self.mentor, self.admin, self.bde, self.student_user):
            with self.subTest(role=user.role):
                self.assertEqual(self.complete(user, session).status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.post(reverse('sessions:session-complete', args=[session.id])).status_code, (401, 403))
        session.refresh_from_db()
        self.assertIsNone(session.completed_at)

    def test_a_cancelled_or_not_conducted_class_is_not_completed(self):
        cancelled = self.make(-timedelta(hours=2), started=True, status_value=CANCELLED, cancellation_reason='Sick')
        recorded = self.make(-timedelta(hours=4), started=True)
        self.client.force_authenticate(user=self.mentor)
        self.client.post(reverse('sessions:session-outcome', args=[recorded.id]), {'reason': 'STUDENT_NO_SHOW'}, format='json')
        for session, code in ((cancelled, lifecycle.SESSION_CANCELLED), (recorded, lifecycle.OUTCOME_RECORDED)):
            with self.subTest(code=code):
                res = self.complete(self.tutor, session)
                self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, code))
                session.refresh_from_db()
                self.assertIsNone(session.completed_at)

    def test_repeated_completion_changes_nothing(self):
        session = self.make(-timedelta(minutes=20), started=True)
        first = self.complete(self.tutor, session)
        session.refresh_from_db()
        completed_at = session.completed_at
        again = [self.complete(self.tutor, session) for _ in range(2)]
        self.assertEqual([first.data['completed']] + [r.data['completed'] for r in again], [True, False, False])
        self.assertTrue(all(r.status_code == status.HTTP_200_OK for r in again))
        session.refresh_from_db()
        self.assertEqual(session.completed_at, completed_at)
        self.assertEqual(self.logs(session, 'session.complete').count(), 1)
        self.assertEqual(self.complete(self.tutor, self.make(timedelta(days=9))).status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(self.complete(self.tutor, Session(pk=uuid.uuid4())).status_code, status.HTTP_404_NOT_FOUND)

    def test_a_class_attended_without_its_tutors_completion_is_completed_later(self):
        # A row attended without its tutor's completion, from before attendance required one (Mark Attended no
        # longer writes such a row): the tutor may still complete the class they started.
        session = self.make(-timedelta(hours=3), started=True, status_value=ATTENDED)
        self.assertEqual((session.status, session.completed_at, session.completed_by), (ATTENDED, None, None))
        self.assertFalse(self.logs(session, 'session.complete').exists())
        res = self.complete(self.tutor, session)
        self.assertTrue(res.data['completed'])
        session.refresh_from_db()
        self.assertEqual((session.status, session.completed_by), (ATTENDED, self.tutor))
        self.assertEqual(self.logs(session, 'session.complete').get().changes, {})

    def test_completion_keeps_the_booked_time_slot_and_the_quota(self):
        # Completed early, the class still holds its booked slot until it is attended (only SCHEDULED classes do,
        # as before), and neither the completion nor the attendance changes the hours it uses.
        from .services import calculate_credits_used, find_conflict
        half = self.make(-timedelta(minutes=10), hours=0.5, started=True)
        whole = self.make(-timedelta(minutes=10) + timedelta(hours=2), hours=1)
        used = calculate_credits_used(self.student)
        self.assertEqual(used, 1.5)
        self.assertTrue(self.complete(self.tutor, half).data['completed'])
        half.refresh_from_db()
        self.assertEqual((half.start_time, half.end_time, half.duration_hours), (self.now - timedelta(minutes=10),
                                                                                 self.now + timedelta(minutes=20), 0.5))
        self.assertEqual(calculate_credits_used(self.student), used)
        rest = (self.now + timedelta(minutes=5), half.end_time)
        self.assertEqual(find_conflict(self.student, self.tutor, *rest), half)
        self.assertEqual(find_conflict(self.student, self.other_tutor, *rest), half)
        # Attended: the quota stays as it was, and the class stops holding its time, as an attended class always has.
        self.assertEqual(self.attend(self.mentor, half).status_code, status.HTTP_200_OK)
        self.assertEqual(calculate_credits_used(self.student), used)
        self.assertIsNone(find_conflict(self.student, self.other_tutor, *rest))
        self.assertEqual(whole.duration_hours, 1.0)

    def test_a_completed_class_is_no_longer_the_students_next_class_though_it_holds_its_time(self):
        from students.services import profile_highlights
        from .services import find_conflict
        in_progress = self.make(-timedelta(minutes=10), started=True)
        later = self.make(timedelta(hours=3))
        self.client.force_authenticate(user=self.student_user)
        self.assertEqual(self.client.get('/api/student/dashboard/').data['next_session']['id'], str(in_progress.id))
        self.assertEqual(profile_highlights(self.student, self.admin)['next_session']['id'], str(in_progress.id))
        self.complete(self.tutor, in_progress)
        self.client.force_authenticate(user=self.student_user)
        self.assertEqual(self.client.get('/api/student/dashboard/').data['next_session']['id'], str(later.id))
        self.assertEqual(profile_highlights(self.student, self.admin)['next_session']['id'], str(later.id))
        # ...while it still holds the rest of its booked time.
        in_progress.refresh_from_db()
        self.assertEqual(find_conflict(self.student, None, self.now + timedelta(minutes=5), in_progress.end_time), in_progress)


class TutorNotesTests(SessionLifecycleWorld):
    """The tutor's notes: theirs once the class has been started -- never a completion, never attendance."""

    def test_notes_after_a_start_are_saved_and_never_complete_the_class(self):
        for label, session in {
            'in progress': self.make(-timedelta(minutes=20), started=True),
            'over': self.make(-timedelta(hours=2), started=True),
        }.items():
            with self.subTest(label):
                res = self.notes(self.tutor, session)
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                self.assertFalse(res.data['completed'])
                session.refresh_from_db()
                self.assertEqual(session.notes_link, 'https://example.com/notes')
                self.assertEqual((session.status, session.completed_at, session.completed_by), (SCHEDULED, None, None))
                self.assertFalse(self.logs(session, 'session.complete').exists())
                self.assertTrue(self.logs(session, 'session.update_links').exists())

    def test_uploaded_notes_never_complete_the_class_either(self):
        session = self.make(-timedelta(minutes=20), started=True)
        res = self.upload_notes(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertFalse(res.data['completed'])
        session.refresh_from_db()
        self.assertEqual((session.status, session.completed_at), (SCHEDULED, None))
        self.assertEqual(session.files.count(), 1)

    def test_notes_are_updated_after_completion_and_after_attendance_without_touching_either(self):
        session = self.make(-timedelta(minutes=20), started=True)
        self.complete(self.tutor, session)
        session.refresh_from_db()
        completed_at = session.completed_at
        res = self.notes(self.tutor, session, link='https://example.com/notes-v1')
        self.assertEqual((res.status_code, res.data['completed']), (status.HTTP_200_OK, False))
        self.assertEqual(self.attend(self.mentor, session).status_code, status.HTTP_200_OK)
        res = self.notes(self.tutor, session, link='https://example.com/notes-v2')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        res = self.upload_notes(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        self.assertEqual((session.status, session.completed_at), (ATTENDED, completed_at))
        self.assertEqual(self.logs(session, 'session.complete').count(), 1)

    def test_pending_notes_never_block_attendance(self):
        session = self.make(-timedelta(minutes=20), started=True)
        self.complete(self.tutor, session)
        res = self.attend(self.mentor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(res.data['session']['display_status'], 'pending')
        self.assertIn('notes', res.data['session']['missing_content'])

    def test_notes_on_a_class_nobody_started_are_refused_and_nothing_is_stored(self):
        cases = {
            'scheduled': self.make(-timedelta(hours=3)),
            'staff marked attended': self.make(-timedelta(hours=5), status_value=ATTENDED),
            'staff notes already on it': self.make(-timedelta(hours=7), notes_link='https://example.com/staff'),
            'tomorrow': self.make(timedelta(days=1)),
        }
        for label, session in cases.items():
            with self.subTest(label):
                before = (session.status, session.notes_link)
                for send in (self.notes, lambda user, s: self.upload_notes(user, s)):
                    res = send(self.tutor, session)
                    self.assertEqual(res.status_code, status.HTTP_409_CONFLICT, res.data)
                    self.assertEqual(res.data['code'], lifecycle.SESSION_NOT_STARTED)
                session.refresh_from_db()
                self.assertEqual((session.status, session.notes_link), before)
                self.assertIsNone(session.completed_at)
                self.assertEqual(session.files.count(), 0)
                self.assertFalse(self.logs(session, 'session.update_links').exists())

    def test_another_tutor_cannot_write_its_notes(self):
        session = self.make(-timedelta(hours=2), started=True)
        self.assertEqual(self.notes(self.other_tutor, session).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.upload_notes(self.other_tutor, session).status_code, status.HTTP_403_FORBIDDEN)
        session.refresh_from_db()
        self.assertIsNone(session.notes_link)

    def test_a_cancelled_session_takes_no_notes(self):
        session = self.make(-timedelta(hours=2), started=True, status_value=CANCELLED, cancellation_reason='No-show')
        self.assertEqual(self.notes(self.tutor, session).status_code, status.HTTP_400_BAD_REQUEST)
        session.refresh_from_db()
        self.assertEqual((session.status, session.notes_link, session.completed_at), (CANCELLED, None, None))

    def test_staff_notes_wait_for_attendance_and_never_complete_the_class(self):
        for user in (self.admin, self.mentor):
            with self.subTest(role=user.role):
                session = self.make(-timedelta(hours=3), started=True)
                res = self.notes(user, session)
                self.assertEqual((res.status_code, res.data['code']),
                                 (status.HTTP_409_CONFLICT, lifecycle.RESOURCES_AFTER_ATTENDANCE))
                self.assertTrue(self.complete(self.tutor, session).data['completed'])
                completed_at = Session.objects.get(pk=session.pk).completed_at
                res = self.attend(user, session, notes_link='https://example.com/staff-notes')
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                session.refresh_from_db()
                self.assertEqual(session.notes_link, 'https://example.com/staff-notes')
                # The completion stays the tutor's: staff notes and attendance never touch it.
                self.assertEqual((session.status, session.completed_at, session.completed_by), (ATTENDED, completed_at, self.tutor))
                # Staff edits never touch the tutor's start either.
                self.assertEqual(session.started_by, self.tutor)

    def test_every_allowed_duration_counts_as_booked(self):
        for hours in (0.5, 1, 1.5, 2):
            with self.subTest(hours=hours):
                session = self.make(-timedelta(days=1, hours=hours * 3), hours=hours, started=True)
                self.taught(session)
                self.assertEqual(session.duration_hours, hours)
                self.assertEqual(self.logs(session, 'session.complete').get().context['duration_hours'], hours)

    def test_attendance_gives_assigned_homework_its_row(self):
        session = self.make(-timedelta(minutes=20), started=True, homework_link='https://hw.example/1')
        self.complete(self.tutor, session)
        self.assertFalse(Homework.objects.filter(session=session).exists())
        self.attend(self.mentor, session)
        self.assertEqual(Homework.objects.get(session=session).status, 'ASSIGNED')
        self.assertEqual(ActivityLog.objects.get(action='homework.assign').context['source'], 'mark_attended')

    def test_a_started_class_stays_with_its_tutor_through_a_reassignment(self):
        session = self.make(-timedelta(minutes=30), started=True)
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/students/reassign/', {
            'id': str(self.student.id), 'mentor': str(self.mentor.id), 'tutor': str(self.other_tutor.id),
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        self.assertEqual(session.tutor, self.tutor)
        # The tutor still sees it to complete it; the new tutor cannot.
        self.client.force_authenticate(user=self.tutor)
        self.assertIn(str(session.id), {r['id'] for r in self.client.get(self.sessions_url).data['sessions']})
        self.assertEqual(self.complete(self.other_tutor, session).status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(self.complete(self.tutor, session).data['completed'])
        # Completed, it stays in the former tutor's list: it is their class.
        self.client.force_authenticate(user=self.tutor)
        self.assertIn(str(session.id), {r['id'] for r in self.client.get(self.sessions_url).data['sessions']})


class SessionIntegrityTests(SessionLifecycleWorld):
    def test_without_its_tutors_completion_a_class_is_never_marked_attended(self):
        # Neither the scheduled end nor any time after it opens Mark Attended: only the tutor's completion does.
        cases = {
            'tomorrow': self.make(timedelta(days=1)),
            'under way': self.make(-timedelta(minutes=30), started=True),
            'ended 59 minutes ago': self.make(-timedelta(minutes=119), started=True),
            'ended 61 minutes ago': self.make(-timedelta(minutes=121), started=True),
            'ended three days ago, started, never completed': self.make(-timedelta(days=3), started=True),
            'ended three days ago, nobody started it': self.make(-timedelta(days=3)),
            'ended a month ago, nobody started it': self.make(-timedelta(days=30)),
        }
        for label, session in cases.items():
            with self.subTest(label):
                for user in (self.mentor, self.admin):
                    res = self.attend(user, session)
                    self.assertEqual((res.status_code, res.data['code']),
                                     (status.HTTP_409_CONFLICT, lifecycle.SESSION_NOT_COMPLETED), res.data)
                    self.assertEqual(res.data['error'], 'This session can be marked attended once its tutor completes it.')
                self.assertFalse(lifecycle.may_mark_attended(session))
                session.refresh_from_db()
                self.assertEqual((session.status, session.completed_at), (SCHEDULED, None))
                self.assertFalse(self.logs(session, 'session.mark_attended').exists())
        # Completed by its tutor, however long after the class: marked attended at once.
        late = cases['ended three days ago, started, never completed']
        self.assertTrue(self.complete(self.tutor, late).data['completed'])
        late.refresh_from_db()
        self.assertTrue(lifecycle.may_mark_attended(late))
        self.assertEqual(self.attend(self.mentor, late).status_code, status.HTTP_200_OK)
        # A class nobody started can never be completed, so it can never be attended -- it is cancelled,
        # rescheduled or recorded as its outcome instead (CancelNotStartedTests, record_outcome).
        never = cases['ended a month ago, nobody started it']
        self.assertEqual(self.complete(self.tutor, never).data['code'], lifecycle.SESSION_NOT_STARTED)
        self.assertEqual(self.attend(self.admin, never).data['code'], lifecycle.SESSION_NOT_COMPLETED)
        self.assertEqual(lifecycle.class_state(never, self.now), lifecycle.ClassState.NOT_STARTED)

    def test_a_class_nobody_started_keeps_its_other_actions_but_never_attendance(self):
        # Not Started: Record Outcome, Cancel and Reschedule stay available; Mark Attended never is.
        recorded, cancelled, moved = (self.make(-timedelta(hours=3)) for _ in range(3))
        self.client.force_authenticate(user=self.mentor)
        res = self.client.post(reverse('sessions:session-outcome', args=[recorded.id]), {'reason': 'TUTOR_ABSENT'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        res = self.put(self.mentor, {'id': str(cancelled.id), 'status': 'CANCELLED', 'cancellation_reason': 'Tutor unavailable'})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        res = self.put(self.mentor, {'id': str(moved.id), 'start_time': (self.now + timedelta(days=2)).isoformat(), 'duration_hours': 1})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        for session in (recorded, cancelled, moved):
            res = self.attend(self.mentor, session)
            self.assertEqual(res.status_code, status.HTTP_409_CONFLICT, res.data)
            self.assertNotEqual(Session.objects.get(pk=session.pk).status, ATTENDED)

    def test_a_class_its_tutor_completed_is_marked_attended_at_once_keeping_the_completion(self):
        session = self.make(-timedelta(minutes=20), started=True)
        self.assertEqual(self.attend(self.mentor, session).status_code, status.HTTP_409_CONFLICT)
        self.complete(self.tutor, session)
        session.refresh_from_db()
        completed = (session.completed_at, session.completed_by)
        self.assertTrue(lifecycle.may_mark_attended(session))
        res = self.attend(self.mentor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        self.assertEqual(session.status, ATTENDED)
        self.assertEqual((session.completed_at, session.completed_by), completed)
        self.assertLess(timezone.now(), session.end_time)
        # Mark Attended keeps its own permissions: never the tutor, another mentor or a BDE.
        other = self.make(-timedelta(minutes=5), started=True)
        self.complete(self.tutor, other)
        for user in (self.tutor, self.other_mentor, self.bde):
            with self.subTest(role=user.role):
                self.assertEqual(self.attend(user, other).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Session.objects.get(pk=other.pk).status, SCHEDULED)

    def test_staff_marking_attended_records_attendance_only(self):
        session = self.make(-timedelta(hours=2), started=True)
        self.assertTrue(self.complete(self.tutor, session).data['completed'])
        session.refresh_from_db()
        before = (session.started_at, session.started_by, session.completed_at, session.completed_by)
        self.assertEqual(self.attend(self.mentor, session).status_code, status.HTTP_200_OK)
        session.refresh_from_db()
        self.assertEqual(session.status, ATTENDED)
        # The attendance is the mentor's record alone: the start and the completion stay the tutor's, untouched.
        self.assertEqual((session.started_at, session.started_by, session.completed_at, session.completed_by), before)
        self.assertEqual(self.logs(session, 'session.mark_attended').get().actor, self.mentor)
        self.assertEqual(self.logs(session, 'session.complete').count(), 1)

    def test_reschedule_and_attendance_go_separately(self):
        session = self.make(-timedelta(hours=2))
        res = self.put(self.mentor, {
            'id': str(session.id), 'status': 'ATTENDED',
            'start_time': (self.now - timedelta(hours=5)).isoformat(), 'duration_hours': 2,
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_an_attended_status_is_final(self):
        session = self.make(-timedelta(hours=2), status_value=ATTENDED)
        for payload in ({'status': 'SCHEDULED'}, {'status': 'CANCELLED', 'cancellation_reason': 'Oops'}):
            with self.subTest(payload=payload):
                res = self.put(self.admin, {'id': str(session.id), **payload})
                self.assertEqual(res.status_code, status.HTTP_409_CONFLICT, res.data)
                self.assertEqual(res.data['code'], lifecycle.SESSION_ATTENDED)
        session.refresh_from_db()
        self.assertEqual(session.status, ATTENDED)

    def test_a_cancelled_class_is_never_marked_attended(self):
        session = self.make(-timedelta(hours=2), status_value=CANCELLED, cancellation_reason='Sick')
        res = self.put(self.mentor, {'id': str(session.id), 'status': 'ATTENDED'})
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], lifecycle.SESSION_CANCELLED)

    def test_a_started_class_is_not_cancelled_and_one_cancelled_before_is_not_reinstated(self):
        session = self.make(-timedelta(minutes=30), started=True)
        res = self.put(self.mentor, {'id': str(session.id), 'status': 'CANCELLED', 'cancellation_reason': 'No-show'})
        self.assertEqual((res.status_code, res.data['code']), (status.HTTP_409_CONFLICT, lifecycle.SESSION_STARTED))
        session.refresh_from_db()
        self.assertEqual((session.status, session.started_by), (SCHEDULED, self.tutor))
        # One cancelled after its start before this rule keeps its start and stays cancelled.
        cancelled = self.make(-timedelta(minutes=30) + timedelta(hours=3), started=True, status_value=CANCELLED,
                              cancellation_reason='No-show')
        res = self.put(self.mentor, {'id': str(cancelled.id), 'status': 'SCHEDULED'})
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], lifecycle.SESSION_STARTED)

    def test_a_cancelled_class_nobody_started_can_still_be_reinstated(self):
        session = self.make(timedelta(days=3), status_value=CANCELLED, cancellation_reason='Sick')
        res = self.put(self.mentor, {'id': str(session.id), 'status': 'SCHEDULED'})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)

    def test_started_and_attended_classes_cannot_be_rescheduled(self):
        started = self.make(-timedelta(minutes=10), started=True)
        attended = self.make(-timedelta(days=1), status_value=ATTENDED)
        new_time = (self.now + timedelta(days=5)).isoformat()
        for session, code in ((started, lifecycle.SESSION_STARTED), (attended, lifecycle.SESSION_ATTENDED)):
            with self.subTest(code=code):
                res = self.put(self.mentor, {'id': str(session.id), 'start_time': new_time, 'duration_hours': 2})
                self.assertEqual(res.status_code, status.HTTP_409_CONFLICT, res.data)
                self.assertEqual(res.data['code'], code)
                before = (session.start_time, session.end_time)
                session.refresh_from_db()
                self.assertEqual((session.start_time, session.end_time), before)

    def test_rescheduling_a_class_still_to_come_works_as_before(self):
        session = self.make(timedelta(days=1))
        new_start = self.now + timedelta(days=4)
        res = self.put(self.mentor, {'id': str(session.id), 'start_time': new_start.isoformat(), 'duration_hours': 1.5})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        session.refresh_from_db()
        self.assertEqual((session.start_time, session.duration_hours), (new_start, 1.5))

    def test_the_tutor_of_a_started_or_past_class_cannot_change(self):
        started = self.make(-timedelta(minutes=10), started=True)
        past = self.make(-timedelta(days=1))
        for session, code in ((started, lifecycle.SESSION_STARTED), (past, lifecycle.SESSION_ENDED)):
            with self.subTest(code=code):
                res = self.put(self.admin, {'id': str(session.id), 'tutor': str(self.other_tutor.id)})
                self.assertEqual(res.status_code, status.HTTP_409_CONFLICT, res.data)
                self.assertEqual(res.data['code'], code)
                session.refresh_from_db()
                self.assertEqual(session.tutor, self.tutor)

    def test_the_tutor_of_a_class_still_to_come_can_change(self):
        session = self.make(timedelta(days=2))
        res = self.put(self.admin, {'id': str(session.id), 'tutor': str(self.other_tutor.id)})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)

    def test_student_reassignment_hands_over_only_classes_to_come_nobody_started(self):
        upcoming = self.make(timedelta(days=2))
        past = self.make(-timedelta(days=2))
        started = self.make(-timedelta(minutes=15), started=True)
        attended = self.make(-timedelta(days=3), status_value=ATTENDED)
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/students/reassign/', {
            'id': str(self.student.id), 'mentor': str(self.mentor.id), 'tutor': str(self.other_tutor.id),
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(res.data['result']['sessions_repointed'], 1)
        self.assertEqual(Session.objects.get(pk=upcoming.pk).tutor, self.other_tutor)
        for session in (past, started, attended):
            self.assertEqual(Session.objects.get(pk=session.pk).tutor, self.tutor)

    def test_staff_handover_hands_over_only_classes_to_come_nobody_started(self):
        upcoming = self.make(timedelta(days=2))
        past = self.make(-timedelta(days=2))
        started = self.make(-timedelta(minutes=15), started=True)
        self.client.force_authenticate(user=self.admin)
        res = self.client.post(f'/api/users/{self.tutor.id}/reassign/', {'new_tutor': str(self.other_tutor.id)}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.assertEqual(Session.objects.get(pk=upcoming.pk).tutor, self.other_tutor)
        self.assertEqual(Session.objects.get(pk=past.pk).tutor, self.tutor)
        self.assertEqual(Session.objects.get(pk=started.pk).tutor, self.tutor)

    def test_past_classes_never_complete_or_change_on_their_own(self):
        session = self.make(-timedelta(days=5))
        # Its time passed, it was read and offered for Start: still not completed,
        # never marked anything by the clock -- Not Started until someone records its outcome.
        self.client.force_authenticate(user=self.mentor)
        row = next(r for r in self.client.get(self.sessions_url).data['sessions'] if r['id'] == str(session.id))
        self.assertEqual((row['status'], row['class_state']), ('scheduled', 'not_started'))
        self.assertEqual(self.start(self.tutor, session).data['code'], lifecycle.START_WINDOW_CLOSED)
        self.assertEqual(self.notes(self.tutor, session).data['code'], lifecycle.SESSION_NOT_STARTED)
        session.refresh_from_db()
        self.assertEqual(session.status, SCHEDULED)
        self.assertIsNone(session.completed_at)

    def test_a_past_started_class_stays_with_its_tutor_who_still_completes_it(self):
        session = self.make(-timedelta(days=1), started=True)
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/students/reassign/', {
            'id': str(self.student.id), 'mentor': str(self.mentor.id), 'tutor': str(self.other_tutor.id),
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.client.force_authenticate(user=self.tutor)
        self.assertIn(str(session.id), {r['id'] for r in self.client.get(self.sessions_url).data['sessions']})
        self.assertEqual(self.complete(self.other_tutor, session).status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(self.complete(self.tutor, session).data['completed'])

    def test_cancellation_and_series_cancellation_still_work(self):
        session = self.make(timedelta(days=1))
        res = self.put(self.mentor, {'id': str(session.id), 'status': 'CANCELLED', 'cancellation_reason': 'Sick'})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        other = self.make(timedelta(days=2))
        self.client.force_authenticate(user=self.mentor)
        res = self.client.post(reverse('sessions:cancel-series'), {'session_id': str(other.id), 'cancellation_reason': 'Sick'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)

    def test_recording_and_homework_stay_with_staff_and_wait_for_attendance(self):
        session = self.make(-timedelta(minutes=10), started=True)
        links = {'recording_link': 'https://rec.example/1', 'homework_link': 'https://hw.example/1'}
        # Started, and even completed by its tutor: not yet.
        for step in ('started', 'completed'):
            with self.subTest(step):
                if step == 'completed':
                    self.complete(self.tutor, session)
                res = self.put(self.mentor, {'id': str(session.id), **links})
                self.assertEqual((res.status_code, res.data['code']),
                                 (status.HTTP_409_CONFLICT, lifecycle.RESOURCES_AFTER_ATTENDANCE))
                self.client.force_authenticate(user=self.mentor)
                upload = self.client.post(reverse('sessions:session-file-upload', args=[session.id, 'recording']),
                                          {'file': SimpleUploadedFile('rec.pdf', PDF_BYTES, content_type='application/pdf')},
                                          format='multipart')
                self.assertEqual((upload.status_code, upload.data['code']),
                                 (status.HTTP_409_CONFLICT, lifecycle.RESOURCES_AFTER_ATTENDANCE))
                session.refresh_from_db()
                self.assertEqual((session.recording_link, session.homework_link, session.files.count()), (None, None, 0))
        # Attended: the links and files come in, also with the attendance itself.
        res = self.attend(self.mentor, session, recording_link='https://rec.example/0')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        res = self.put(self.mentor, {'id': str(session.id), **links})
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.client.force_authenticate(user=self.mentor)
        upload = self.client.post(reverse('sessions:session-file-upload', args=[session.id, 'recording']),
                                  {'file': SimpleUploadedFile('rec.pdf', PDF_BYTES, content_type='application/pdf')},
                                  format='multipart')
        self.assertEqual(upload.status_code, status.HTTP_200_OK, upload.data)
        session.refresh_from_db()
        self.assertEqual(session.homework_link, 'https://hw.example/1')
        self.assertEqual(session.files.count(), 1)
        self.assertEqual(session.started_by, self.tutor)

    def test_the_database_holds_a_completion_to_its_start_on_a_scheduled_or_attended_class(self):
        # Never without a start.
        for status_value in (SCHEDULED, ATTENDED):
            unstarted = self.make(-timedelta(hours=2), status_value=status_value)
            unstarted.completed_at = self.now
            with self.assertRaises(IntegrityError), transaction.atomic():
                unstarted.save(update_fields=['completed_at'])
        # Never before its start.
        started = self.make(-timedelta(minutes=10), started=True)
        started.completed_at = started.started_at - timedelta(seconds=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            started.save(update_fields=['completed_at'])
        # Never on a cancelled class.
        cancelled = self.make(-timedelta(minutes=20), started=True, status_value=CANCELLED, cancellation_reason='Sick')
        cancelled.completed_at = self.now
        with self.assertRaises(IntegrityError), transaction.atomic():
            cancelled.save(update_fields=['completed_at'])
        # Never a completer without its moment.
        nobody = self.make(-timedelta(minutes=30), started=True)
        nobody.completed_by = self.tutor
        with self.assertRaises(IntegrityError), transaction.atomic():
            nobody.save(update_fields=['completed_by'])
        # Held: before its scheduled end while still SCHEDULED (awaiting its attendance), and on an attended class
        # however long after its end -- there is no deadline.
        early = self.make(-timedelta(minutes=10), started=True)
        early.completed_at = self.now
        early.save(update_fields=['completed_at'])
        self.assertLess(early.completed_at, early.end_time)
        for ago in (timedelta(hours=2), timedelta(days=3), timedelta(days=60)):
            held = self.make(-ago, status_value=ATTENDED, started=True)
            held.completed_at = self.now
            held.save(update_fields=['completed_at'])


class FormerTutorTests(SessionLifecycleWorld):
    """
    A tutor whose student moved to another tutor keeps their own classes, so
    they can still complete the started ones (Complete Session) and submit
    their notes, even after staff marked them attended.
    """

    def reassign(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/students/reassign/', {
            'id': str(self.student.id), 'mentor': str(self.mentor.id), 'tutor': str(self.other_tutor.id),
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.tutor, self.other_tutor)

    def listed(self, user):
        self.client.force_authenticate(user=user)
        return {r['id'] for r in self.client.get(self.sessions_url).data['sessions']}

    def mark_attended(self, session):
        """
        ``session`` as a row the mentor marked attended without its tutor's completion -- from before
        attendance required one, since Mark Attended no longer writes such a row: the status and the
        mentor's attendance entry, written as they stand in the data.
        """
        Session.objects.filter(pk=session.pk).update(status=ATTENDED)
        log_activity(action='session.mark_attended', entity_type='session', entity_id=str(session.id),
                     entity_label=session.title, student=session.student,
                     changes={'status': {'old': SCHEDULED, 'new': ATTENDED}}, actor=self.mentor)
        session.refresh_from_db()

    def test_a_class_staff_marked_attended_stays_the_former_tutors_to_complete(self):
        before = self.make(-timedelta(hours=36), started=True)
        after = self.make(-timedelta(days=1), started=True)
        self.mark_attended(before)
        self.reassign()
        self.mark_attended(after)
        for label, session in (('attended before the change', before), ('attended after it', after)):
            with self.subTest(label):
                session.refresh_from_db()
                # Staff attendance is recorded on its own: not the tutor's completion.
                self.assertEqual((session.status, session.tutor), (ATTENDED, self.tutor))
                self.assertIsNone(session.completed_at)
                self.assertIn(str(session.id), self.listed(self.tutor))
                # The new tutor has the student's history but cannot complete the former tutor's class.
                self.assertIn(str(session.id), self.listed(self.other_tutor))
                self.assertEqual(self.complete(self.other_tutor, session).status_code, status.HTTP_403_FORBIDDEN)

                res = self.complete(self.tutor, session)
                self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                self.assertTrue(res.data['completed'])
                session.refresh_from_db()
                self.assertEqual((session.status, session.completed_by), (ATTENDED, self.tutor))
                # Both records stand: the mentor's attendance and the tutor's completion.
                self.assertEqual(self.logs(session, 'session.mark_attended').get().actor, self.mentor)
                completion = self.logs(session, 'session.complete').get()
                self.assertEqual((completion.actor, completion.changes), (self.tutor, {}))

    def test_a_former_tutor_uploads_notes_to_a_staff_attended_class_and_can_open_them(self):
        session = self.make(-timedelta(days=1), started=True)
        self.mark_attended(session)
        self.reassign()
        self.assertEqual(self.upload_notes(self.other_tutor, session).status_code, status.HTTP_403_FORBIDDEN)
        res = self.upload_notes(self.tutor, session)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        # Their notes never complete it: that is their Complete Session.
        self.assertFalse(res.data['completed'])
        session.refresh_from_db()
        self.assertEqual((session.status, session.completed_by), (ATTENDED, None))
        self.client.force_authenticate(user=self.tutor)
        res = self.client.get(reverse('sessions:session-file', args=[session.files.get().id]))
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_a_former_tutor_keeps_only_their_own_classes_that_were_not_cancelled(self):
        past = self.make(-timedelta(days=3))
        attended = self.make(-timedelta(days=2))
        self.mark_attended(attended)
        completed = self.make(-timedelta(days=1), started=True)
        self.complete(self.tutor, completed)
        cancelled = self.make(-timedelta(days=4), status_value=CANCELLED)
        upcoming = self.make(timedelta(days=2))
        someone_elses = self.make(-timedelta(days=5), tutor=self.other_tutor)
        self.reassign()
        self.assertEqual(Session.objects.get(pk=upcoming.pk).tutor, self.other_tutor)

        mine = self.listed(self.tutor)
        self.assertLessEqual({str(s.id) for s in (past, attended, completed)}, mine)
        self.assertFalse({str(s.id) for s in (cancelled, upcoming, someone_elses)} & mine)
        everything = {str(s.id) for s in (past, attended, completed, cancelled, upcoming, someone_elses)}
        self.assertLessEqual(everything, self.listed(self.other_tutor))
        # A completed class stays an edit for its tutor: never completed twice.
        res = self.notes(self.tutor, completed, link='https://example.com/notes-v2')
        self.assertFalse(res.data['completed'])
        self.assertEqual(self.logs(completed, 'session.complete').count(), 1)
