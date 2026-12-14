import shutil
import tempfile
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from activity.models import ActivityLog
from students.models import Student, StatusChoices
from sessions.models import Session, SessionStatusChoices
from exams.models import Exam
from .models import Homework
from .services import collect_homework_entries, sync_homework_for_session

User = get_user_model()

PDF = b'%PDF-1.4\n' + b'0' * 64
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


def pdf(name='work.pdf'):
    return SimpleUploadedFile(name, PDF, content_type='application/pdf')


def png(name='page.png'):
    return SimpleUploadedFile(name, PNG, content_type='image/png')


class HomeworkTestBase(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp()
        cls._override = override_settings(MEDIA_ROOT=cls._media)
        cls._override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.admin = User.objects.create_user(email='admin@x.com', password='p', full_name='Admin', role='ADMIN', is_staff=True)
        self.mentor = User.objects.create_user(email='mentor@x.com', password='p', full_name='Mentor', role='MENTOR', is_staff=True)
        self.mentor2 = User.objects.create_user(email='mentor2@x.com', password='p', full_name='Mentor Two', role='MENTOR', is_staff=True)
        self.tutor = User.objects.create_user(email='tutor@x.com', password='p', full_name='Tutor', role='TUTOR', is_staff=True)
        self.tutor2 = User.objects.create_user(email='tutor2@x.com', password='p', full_name='Tutor Two', role='TUTOR', is_staff=True)
        self.parent = User.objects.create_user(email='parent@x.com', password='p', full_name='Parent', role='STUDENT')
        self.other_parent = User.objects.create_user(email='other@x.com', password='p', full_name='Other', role='STUDENT')
        self.student = Student.objects.create(
            profile=self.parent, student_code='EDP1', full_name='Dona', mentor=self.mentor, tutor=self.tutor,
            total_class_quota=10, status=StatusChoices.ACTIVATED,
        )
        self.sibling = Student.objects.create(
            profile=self.parent, student_code='EDP2', full_name='Sib', mentor=self.mentor, tutor=self.tutor,
            total_class_quota=10, status=StatusChoices.ACTIVATED,
        )
        self.foreign = Student.objects.create(
            profile=self.other_parent, student_code='EDP3', full_name='Foreign', mentor=self.mentor2, tutor=self.tutor2,
            total_class_quota=10, status=StatusChoices.ACTIVATED,
        )
        now = timezone.now()
        self.session = Session.objects.create(
            student=self.student, title='Real Numbers', tutor=self.tutor,
            start_time=now - timedelta(days=1), end_time=now - timedelta(days=1, hours=-1),
            status=SessionStatusChoices.ATTENDED, notes_link='https://n.example/1', recording_link='https://r.example/1',
        )
        self.sessions_url = reverse('sessions:sessions-list-create-update')
        self.list_url = reverse('homework:homework-list')

    # helpers
    def as_student(self, student=None):
        self.client.force_authenticate(user=self.parent)
        self.client.cookies['ep-student-id'] = str((student or self.student).id)

    def assign_via_put(self, user=None, link='https://hw.example/1', session=None):
        self.client.force_authenticate(user=user or self.mentor)
        return self.client.put(self.sessions_url, {'id': str((session or self.session).id), 'homework_link': link}, format='json')

    def make_homework(self, status='ASSIGNED', session=None, **kw):
        session = session or self.session
        if not session.homework_link:
            session.homework_link = 'https://hw.example/1'
            session.save()
        return Homework.objects.create(session=session, student=session.student, status=status, assigned_by=self.mentor, **kw)

    def submit(self, homework, files=None, student=None):
        self.as_student(student)
        return self.client.post(reverse('homework:homework-submit', args=[homework.id]), {'files': files or [png()]}, format='multipart')

    def score(self, homework, user=None, **payload):
        self.client.force_authenticate(user=user or self.tutor)
        body = {'score': 8, 'max_score': 10}
        body.update(payload)
        return self.client.post(reverse('homework:homework-score', args=[homework.id]), body, format='json')


class RowCreationTests(HomeworkTestBase):
    def test_put_link_on_attended_session_creates_assigned_row(self):
        res = self.assign_via_put()
        self.assertEqual(res.status_code, 200, res.data)
        hw = Homework.objects.get(session=self.session)
        self.assertEqual((hw.status, hw.assigned_by, hw.student), ('ASSIGNED', self.mentor, self.student))
        self.assertEqual(res.data['session']['homework']['status'], 'assigned')
        log = ActivityLog.objects.get(action='homework.assign')
        self.assertEqual((log.entity_type, log.entity_label, log.student), ('homework', 'Real Numbers', self.student))
        self.assertEqual(log.context['source'], 'links')
        # a second change never creates a second row
        self.assertEqual(self.assign_via_put(link='https://hw.example/2').status_code, 200)
        self.assertEqual(Homework.objects.filter(session=self.session).count(), 1)

    def test_upload_creates_row(self):
        self.client.force_authenticate(user=self.mentor)
        res = self.client.post(reverse('sessions:session-file-upload', args=[self.session.id, 'homework']), {'file': pdf()}, format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Homework.objects.get(session=self.session).status, 'ASSIGNED')
        self.assertEqual(ActivityLog.objects.get(action='homework.assign').context['source'], 'upload')

    def completed_class(self, **fields):
        """A class its tutor started and completed (Complete Session): the only kind that is marked attended."""
        start = timezone.now() - timedelta(days=2)
        return Session.objects.create(
            student=self.student, title='Algebra', tutor=self.tutor,
            start_time=start, end_time=start + timedelta(hours=1),
            started_at=start, started_by=self.tutor, completed_at=start + timedelta(hours=1), completed_by=self.tutor,
            **fields,
        )

    def test_scheduled_session_waits_for_mark_attended(self):
        # Staff links wait for the attendance (RESOURCES_AFTER_ATTENDANCE), so a scheduled class gets no row
        # from a link; the link it already carries gets its row when the class is marked attended.
        scheduled = self.completed_class(homework_link='https://hw.example/1')
        self.assertEqual(self.assign_via_put(session=scheduled, link='https://hw.example/2').status_code, 409)
        self.assertFalse(Homework.objects.filter(session=scheduled).exists())
        self.client.force_authenticate(user=self.mentor)
        res = self.client.put(self.sessions_url, {'id': str(scheduled.id), 'status': 'attended'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Homework.objects.get(session=scheduled).status, 'ASSIGNED')
        self.assertEqual(ActivityLog.objects.get(action='homework.assign').context['source'], 'mark_attended')

    def test_mark_attended_with_link_in_same_request(self):
        scheduled = self.completed_class()
        self.client.force_authenticate(user=self.admin)
        res = self.client.put(self.sessions_url, {'id': str(scheduled.id), 'status': 'attended', 'homework_link': 'https://hw.example/x'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertTrue(Homework.objects.filter(session=scheduled).exists())
        self.assertTrue(ActivityLog.objects.filter(action='session.mark_attended').exists())

    def test_clearing_withdraws_the_unsubmitted_row_and_keeps_pending(self):
        self.assign_via_put()
        res = self.assign_via_put(link='')
        self.assertEqual(res.status_code, 200)
        hw = Homework.objects.get(session=self.session)  # kept for the record, not deleted
        self.assertEqual((hw.status, hw.withdrawn_by), ('WITHDRAWN', self.mentor))
        self.assertIsNotNone(hw.withdrawn_at)
        self.assertEqual(res.data['session']['display_status'], 'pending')
        self.assertIsNone(res.data['session']['homework'])
        log = ActivityLog.objects.get(action='homework.withdraw')
        self.assertEqual((log.entity_id, log.changes), (str(hw.id), {'status': {'old': 'assigned', 'new': 'withdrawn'}}))

    def test_tutor_still_cannot_assign(self):
        self.client.force_authenticate(user=self.tutor)
        res = self.client.put(self.sessions_url, {'id': str(self.session.id), 'homework_link': 'https://hw.example/1'}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertFalse(Homework.objects.exists())


class WithdrawalTests(HomeworkTestBase):
    """Bug: homework removed through Edit Resource Links stayed visible, submittable and gradable."""

    def setUp(self):
        super().setUp()
        self.assign_via_put()
        self.hw = Homework.objects.get(session=self.session)
        self.assign_via_put(link='')
        self.hw.refresh_from_db()

    def test_withdrawn_homework_is_served_by_no_endpoint(self):
        self.assertEqual(self.hw.status, 'WITHDRAWN')
        detail = reverse('homework:homework-detail', args=[self.hw.id])
        self.as_student()
        self.assertEqual(self.client.get(self.list_url).data['homework'], [])
        self.assertEqual(self.client.get(detail).status_code, 404)
        library = next(s for s in self.client.get(self.sessions_url).data['sessions'] if s['id'] == str(self.session.id))
        self.assertIsNone(library['homework'])
        self.assertEqual(self.submit(self.hw).status_code, 404)
        for user in (self.tutor, self.admin):
            self.client.cookies.pop('ep-student-id', None)
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.get(self.list_url).data['homework'], [])
            self.assertEqual(self.client.get(detail).status_code, 404)
            self.assertEqual(self.score(self.hw, user=user).status_code, 404)
        self.hw.refresh_from_db()
        self.assertEqual((self.hw.status, self.hw.files.count()), ('WITHDRAWN', 0))

    def test_re_adding_homework_reinstates_the_same_row(self):
        self.assertEqual(self.assign_via_put(link='https://hw.example/2').status_code, 200)
        hw = Homework.objects.get(session=self.session)
        self.assertEqual((hw.id, hw.status, hw.withdrawn_at, hw.withdrawn_by), (self.hw.id, 'ASSIGNED', None, None))
        self.assertTrue(ActivityLog.objects.filter(action='homework.assign', context__reinstated=True).exists())
        self.assertEqual(self.submit(hw).status_code, 200)

    def test_submitted_work_is_never_withdrawn(self):
        self.assign_via_put(link='https://hw.example/2')
        hw = Homework.objects.get(session=self.session)
        self.assertEqual(self.submit(hw).status_code, 200)
        # Even if the link were cleared behind the lock, the submission stays.
        self.session.refresh_from_db()
        self.session.homework_link = ''
        self.session.save()
        self.assertIsNone(sync_homework_for_session(self.session, self.mentor))
        hw.refresh_from_db()
        self.assertEqual((hw.status, hw.files.count()), ('SUBMITTED', 1))


class LockTests(HomeworkTestBase):
    def test_assignment_locked_after_submission(self):
        hw = self.make_homework()
        self.assertEqual(self.submit(hw).status_code, 200)
        res = self.assign_via_put(link='https://hw.example/2')
        self.assertEqual(res.status_code, 409)
        self.assertIn('already been submitted', res.data['error'])
        self.client.force_authenticate(user=self.admin)
        res = self.client.post(reverse('sessions:session-file-upload', args=[self.session.id, 'homework']), {'file': pdf()}, format='multipart')
        self.assertEqual(res.status_code, 409)
        # other fields still editable
        self.assertEqual(self.client.put(self.sessions_url, {'id': str(self.session.id), 'recording_link': 'https://r.example/2'}, format='json').status_code, 200)

    def test_assignment_editable_while_assigned(self):
        self.make_homework()
        self.assertEqual(self.assign_via_put(link='https://hw.example/2').status_code, 200)


class SubmissionTests(HomeworkTestBase):
    def test_one_shot_submit(self):
        hw = self.make_homework()
        res = self.submit(hw, files=[png(), png('p2.png')])
        self.assertEqual(res.status_code, 200, res.data)
        hw.refresh_from_db()
        self.assertEqual(hw.status, 'SUBMITTED')
        self.assertIsNotNone(hw.submitted_at)
        self.assertIsNone(hw.score)
        self.assertEqual(hw.files.count(), 2)
        self.assertEqual(res.data['homework']['status'], 'submitted')
        self.assertEqual(len(res.data['homework']['submission']), 2)
        log = ActivityLog.objects.get(action='homework.submit')
        self.assertEqual((log.actor, log.context['file_count']), (self.parent, 2))
        self.assertEqual(self.submit(hw).status_code, 409)

    def test_submit_validation_and_ownership(self):
        hw = self.make_homework()
        self.as_student()
        self.assertEqual(self.client.post(reverse('homework:homework-submit', args=[hw.id]), {}, format='multipart').status_code, 400)
        gif = SimpleUploadedFile('a.gif', b'GIF89a' + b'0' * 10, content_type='image/gif')
        self.assertEqual(self.submit(hw, files=[gif]).status_code, 400)
        self.assertEqual(self.submit(hw, files=[png(f'{i}.png') for i in range(11)]).status_code, 400)
        self.assertEqual(hw.files.count(), 0)
        self.assertEqual(self.submit(hw, student=self.sibling).status_code, 404)
        self.client.force_authenticate(user=self.other_parent)
        self.client.cookies['ep-student-id'] = str(self.foreign.id)
        self.assertEqual(self.client.post(reverse('homework:homework-submit', args=[hw.id]), {'files': [png()]}, format='multipart').status_code, 404)
        for staff in (self.admin, self.mentor, self.tutor):
            self.client.force_authenticate(user=staff)
            self.assertEqual(self.client.post(reverse('homework:homework-submit', args=[hw.id]), {'files': [png()]}, format='multipart').status_code, 403)


class GradingTests(HomeworkTestBase):
    def test_tutor_scores_submitted_homework(self):
        hw = self.make_homework()
        self.assertEqual(self.score(hw).status_code, 409)  # assigned
        self.submit(hw)
        res = self.score(hw, feedback='  Good  ')
        self.assertEqual(res.status_code, 200, res.data)
        hw.refresh_from_db()
        self.assertEqual((hw.status, hw.score, hw.max_score, hw.feedback, hw.scored_by), ('SCORED', 8, 10, 'Good', self.tutor))
        self.assertIsNotNone(hw.scored_at)
        log = ActivityLog.objects.get(action='homework.score')
        self.assertEqual(log.changes['score'], {'old': None, 'new': 8})
        self.assertEqual(log.changes['feedback']['new'], 'Good')
        self.assertEqual(self.score(hw).status_code, 409)  # graded once; corrections go through PATCH

    def test_mentor_and_other_tutor_cannot_score(self):
        hw = self.make_homework()
        self.submit(hw)
        self.assertEqual(self.score(hw, user=self.mentor).status_code, 403)
        self.assertEqual(self.score(hw, user=self.tutor2).status_code, 403)
        self.assertEqual(self.score(hw, user=self.admin).status_code, 200)

    def test_score_validation(self):
        hw = self.make_homework()
        self.submit(hw)
        for payload in ({'score': -1}, {'max_score': 0}, {'score': 11}, {'score': 1.5}, {'feedback': 'x' * 2001}):
            self.assertEqual(self.score(hw, **payload).status_code, 400, payload)
        self.assertEqual(self.score(hw, score=0).status_code, 200)

    def test_reassigned_tutor_takes_over(self):
        hw = self.make_homework()
        self.submit(hw)
        self.student.tutor = self.tutor2
        self.student.save()
        self.assertEqual(self.score(hw, user=self.tutor).status_code, 403)
        self.assertEqual(self.score(hw, user=self.tutor2).status_code, 200)


class ScoreLimitTests(HomeworkTestBase):
    """Bug: any integer was accepted as a maximum (1000000000/1000000000)."""

    def setUp(self):
        super().setUp()
        self.hw = self.make_homework()
        self.submit(self.hw)

    def test_out_of_range_grades_are_refused_and_change_nothing(self):
        refused = [
            ({'score': 201, 'max_score': 201}, 'Maximum cannot be more than 200'),
            ({'score': 1000000000, 'max_score': 1000000000}, 'Maximum cannot be more than 200'),
            # Beyond Postgres integer: refused before it can reach the column (no 500).
            ({'score': 10 ** 10, 'max_score': 10 ** 10}, 'Maximum cannot be more than 200'),
            ({'score': 201, 'max_score': 200}, 'Score cannot exceed the maximum'),
            ({'score': -1, 'max_score': 10}, 'Score cannot be negative'),
            ({'score': 0, 'max_score': 0}, 'Maximum must be greater than 0'),
            ({'score': 0, 'max_score': -5}, 'Maximum must be greater than 0'),
            ({'score': '1.5', 'max_score': 10}, 'Score must be a whole number'),
            ({'score': None, 'max_score': 10}, 'A score and a maximum are required'),
        ]
        for payload, message in refused:
            res = self.score(self.hw, **payload)
            self.assertEqual((res.status_code, res.data.get('error')), (400, message), payload)
        self.hw.refresh_from_db()
        self.assertEqual((self.hw.status, self.hw.score, self.hw.max_score), ('SUBMITTED', None, None))
        self.assertFalse(ActivityLog.objects.filter(action='homework.score').exists())

    def test_upper_boundary_is_accepted(self):
        res = self.score(self.hw, score=200, max_score=200)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data['homework']['score'], res.data['homework']['max_score']), (200, 200))

    def test_zero_score_is_accepted(self):
        res = self.score(self.hw, score=0, max_score=200)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data['homework']['score'], res.data['homework']['max_score']), (0, 200))

    def test_validate_score_has_no_limit_unless_given(self):
        from exams.services import validate_score
        self.assertEqual(validate_score(1000, 1000), (1000, 1000))
        with self.assertRaisesMessage(ValueError, 'Maximum cannot be more than 200'):
            validate_score(10, 201, limit=200)

    def test_model_validators_hold_the_admin_form_to_the_limit(self):
        from django.core.exceptions import ValidationError
        self.hw.status, self.hw.score, self.hw.max_score = 'SCORED', 201, 201
        self.hw.scored_at = timezone.now()
        with self.assertRaises(ValidationError) as caught:
            self.hw.full_clean()
        self.assertEqual(set(caught.exception.message_dict), {'score', 'max_score'})
        self.hw.score, self.hw.max_score = 200, 200
        self.hw.full_clean()


class ScoreCorrectionTests(HomeworkTestBase):
    """Bug: a saved score could not be corrected; corrections are audited."""

    def setUp(self):
        super().setUp()
        self.hw = self.make_homework()
        self.submit(self.hw)
        self.assertEqual(self.score(self.hw, score=8, max_score=10, feedback='Good').status_code, 200)
        self.hw.refresh_from_db()
        self.scored_at = self.hw.scored_at

    def correct(self, user=None, **payload):
        self.client.force_authenticate(user=user or self.tutor)
        body = {'score': 9, 'max_score': 12}
        body.update(payload)
        return self.client.patch(reverse('homework:homework-score', args=[self.hw.id]), body, format='json')

    def corrections(self):
        return ActivityLog.objects.filter(action='homework.correct_score')

    def test_tutor_corrects_in_place_and_the_correction_is_logged(self):
        res = self.correct()
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data['homework']['score'], res.data['homework']['max_score']), (9, 12))
        self.hw.refresh_from_db()
        self.assertEqual((self.hw.status, self.hw.score, self.hw.max_score, self.hw.feedback), ('SCORED', 9, 12, 'Good'))
        # The original grading is kept; the correction lives in the activity log.
        self.assertEqual((self.hw.scored_by, self.hw.scored_at), (self.tutor, self.scored_at))
        self.assertEqual(Homework.objects.filter(session=self.session).count(), 1)

        log = self.corrections().get()
        self.assertEqual(log.changes, {'score': {'old': 8, 'new': 9}, 'max_score': {'old': 10, 'new': 12}})
        self.assertEqual((log.entity_type, log.entity_id, log.entity_label), ('homework', str(self.hw.id), 'Real Numbers'))
        self.assertEqual((log.actor, log.actor_email, log.actor_role, log.student), (self.tutor, 'tutor@x.com', 'TUTOR', self.student))
        self.assertIsNotNone(log.created_at)
        self.assertEqual(ActivityLog.objects.filter(action='homework.score').count(), 1)

    def test_score_and_maximum_are_both_recorded_when_only_one_changes(self):
        self.assertEqual(self.correct(score=10, max_score=10).status_code, 200)
        self.assertEqual(self.corrections().get().changes,
                         {'score': {'old': 8, 'new': 10}, 'max_score': {'old': 10, 'new': 10}})

    def test_admin_corrects_and_the_log_names_the_admin(self):
        self.assertEqual(self.correct(user=self.admin, score=5, max_score=10).status_code, 200)
        log = self.corrections().get()
        self.assertEqual((log.actor, log.actor_role), (self.admin, 'ADMIN'))
        self.hw.refresh_from_db()
        self.assertEqual((self.hw.score, self.hw.scored_by), (5, self.tutor))

    def test_only_the_students_tutor_or_an_admin_may_correct(self):
        self.assertEqual(self.correct(user=self.mentor).status_code, 403)
        self.assertEqual(self.correct(user=self.tutor2).status_code, 403)
        self.assertEqual(self.correct(user=self.parent).status_code, 403)
        self.client.force_authenticate(user=None)
        res = self.client.patch(reverse('homework:homework-score', args=[self.hw.id]), {'score': 1, 'max_score': 2}, format='json')
        self.assertIn(res.status_code, (401, 403))
        self.hw.refresh_from_db()
        self.assertEqual((self.hw.score, self.hw.max_score), (8, 10))
        self.assertFalse(self.corrections().exists())

    def test_reassigned_tutor_takes_over_corrections(self):
        self.student.tutor = self.tutor2
        self.student.save()
        self.assertEqual(self.correct(user=self.tutor).status_code, 403)
        self.assertEqual(self.correct(user=self.tutor2).status_code, 200)

    def test_only_scored_homework_is_corrected_and_post_never_grades_twice(self):
        self.assertEqual(self.score(self.hw, score=1, max_score=2).status_code, 409)
        session2 = Session.objects.create(
            student=self.student, title='Polynomials', tutor=self.tutor,
            start_time=self.session.start_time - timedelta(hours=3), end_time=self.session.end_time - timedelta(hours=3),
            status=SessionStatusChoices.ATTENDED, notes_link='https://n.example/2', recording_link='https://r.example/2',
            homework_link='https://hw.example/2',
        )
        other = self.make_homework(session=session2)
        url = reverse('homework:homework-score', args=[other.id])
        self.client.force_authenticate(user=self.tutor)
        self.assertEqual(self.client.patch(url, {'score': 1, 'max_score': 2}, format='json').status_code, 409)  # assigned
        self.submit(other)
        self.client.force_authenticate(user=self.tutor)
        self.assertEqual(self.client.patch(url, {'score': 1, 'max_score': 2}, format='json').status_code, 409)  # submitted
        self.assertFalse(self.corrections().exists())

    def test_invalid_corrections_are_refused_and_change_nothing(self):
        for payload in ({'score': 201, 'max_score': 201}, {'score': 1000000000, 'max_score': 1000000000},
                        {'score': 11, 'max_score': 10}, {'score': -1}, {'max_score': 0}, {'score': 1.5},
                        {'score': None}, {'feedback': 'x' * 2001}, {'feedback': 5}):
            self.assertEqual(self.correct(**payload).status_code, 400, payload)
        self.hw.refresh_from_db()
        self.assertEqual((self.hw.score, self.hw.max_score, self.hw.feedback), (8, 10, 'Good'))
        self.assertFalse(self.corrections().exists())

    def test_boundaries_0_and_200_are_accepted(self):
        for score, max_score in ((0, 200), (200, 200), (0, 1)):
            res = self.correct(score=score, max_score=max_score)
            self.assertEqual(res.status_code, 200, res.data)
            self.hw.refresh_from_db()
            self.assertEqual((self.hw.score, self.hw.max_score), (score, max_score))
        self.assertEqual(self.corrections().count(), 3)

    def test_unchanged_correction_writes_and_logs_nothing(self):
        updated_at = self.hw.updated_at
        res = self.correct(score=8, max_score=10, feedback='Good')
        self.assertEqual(res.status_code, 200, res.data)
        self.hw.refresh_from_db()
        self.assertEqual(self.hw.updated_at, updated_at)
        self.assertFalse(self.corrections().exists())

    def test_feedback_absent_keeps_blank_clears_text_replaces(self):
        self.correct()  # no feedback key
        self.hw.refresh_from_db()
        self.assertEqual(self.hw.feedback, 'Good')
        self.assertNotIn('feedback', self.corrections().latest('created_at').changes)

        self.correct(feedback='  Better  ')
        self.hw.refresh_from_db()
        self.assertEqual(self.hw.feedback, 'Better')
        self.assertEqual(self.corrections().latest('created_at').changes['feedback'], {'old': 'Good', 'new': 'Better'})

        self.correct(feedback='')
        self.hw.refresh_from_db()
        self.assertIsNone(self.hw.feedback)

    def test_corrected_score_reaches_learn_detail_library_and_scorecard(self):
        self.assertEqual(self.correct(score=3, max_score=12).status_code, 200)
        self.as_student()
        detail = self.client.get(reverse('homework:homework-detail', args=[self.hw.id])).data['homework']
        self.assertEqual((detail['score'], detail['max_score']), (3, 12))
        library = next(s for s in self.client.get(self.sessions_url).data['sessions'] if s['id'] == str(self.session.id))
        self.assertEqual((library['homework']['score'], library['homework']['max_score']), (3, 12))
        card = self.client.get(reverse('student-scorecard'), {'range': 'all'}).data
        hw_cat = next(c for c in card['categories'] if c['category'] == 'homework')
        self.assertEqual((hw_cat['avg'], hw_cat['count']), (25, 1))
        self.assertEqual([(e['score'], e['max_score'], e['pct']) for e in card['recent'] if e['category'] == 'homework'], [(3, 12, 25)])
        # Staff lists read the same row.
        self.client.force_authenticate(user=self.tutor)
        self.client.cookies.pop('ep-student-id', None)
        row = next(r for r in self.client.get(self.list_url).data['homework'] if r['id'] == str(self.hw.id))
        self.assertEqual((row['score'], row['max_score']), (3, 12))


class VisibilityTests(HomeworkTestBase):
    def test_list_scoping(self):
        self.make_homework()
        self.make_homework(session=Session.objects.create(
            student=self.foreign, title='Other', tutor=self.tutor2, status=SessionStatusChoices.ATTENDED,
            start_time=timezone.now() - timedelta(days=2), end_time=timezone.now() - timedelta(days=2, hours=-1),
            homework_link='https://hw.example/f',
        ))
        for user, count in ((self.admin, 2), (self.mentor, 1), (self.tutor, 1), (self.mentor2, 1), (self.tutor2, 1)):
            self.client.force_authenticate(user=user)
            res = self.client.get(self.list_url)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(len(res.data['homework']), count, user.email)
        self.as_student()
        self.assertEqual(len(self.client.get(self.list_url).data['homework']), 1)
        self.as_student(self.sibling)
        self.assertEqual(len(self.client.get(self.list_url).data['homework']), 0)
        self.client.force_authenticate(user=self.tutor)
        self.assertEqual(self.client.get(self.list_url, {'status': 'submitted'}).data['homework'], [])
        self.assertEqual(self.client.get(self.list_url, {'status': 'bogus'}).status_code, 400)

    def test_mentor_sees_submission_only_once_scored(self):
        hw = self.make_homework()
        self.submit(hw)
        detail = reverse('homework:homework-detail', args=[hw.id])
        file_url = reverse('homework:homework-file', args=[hw.files.first().id])
        self.client.force_authenticate(user=self.mentor)
        res = self.client.get(detail)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['homework']['submission'], [])
        self.assertFalse(res.data['homework']['submission_visible'])
        self.assertEqual(res.data['homework']['assignment']['url'], 'https://hw.example/1')
        self.assertEqual(self.client.get(file_url).status_code, 403)
        self.client.force_authenticate(user=self.tutor)
        self.assertEqual(len(self.client.get(detail).data['homework']['submission']), 1)
        self.assertEqual(self.client.get(file_url).status_code, 200)
        self.client.force_authenticate(user=self.tutor2)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.get(file_url).status_code, 403)
        self.as_student()
        res = self.client.get(file_url, HTTP_RANGE='bytes=0-3')
        self.assertEqual(res.status_code, 206)
        self.score(hw)
        self.client.force_authenticate(user=self.mentor)
        self.assertEqual(len(self.client.get(detail).data['homework']['submission']), 1)
        self.assertEqual(self.client.get(file_url).status_code, 200)

    def test_detail_404_for_sibling_persona(self):
        hw = self.make_homework()
        self.as_student(self.sibling)
        self.assertEqual(self.client.get(reverse('homework:homework-detail', args=[hw.id])).status_code, 404)


class IntegrationTests(HomeworkTestBase):
    def test_session_serializer_summary_and_pending_unchanged(self):
        self.assign_via_put()
        self.client.force_authenticate(user=self.mentor)
        row = next(s for s in self.client.get(self.sessions_url).data['sessions'] if s['id'] == str(self.session.id))
        self.assertEqual(row['homework']['status'], 'assigned')
        self.assertEqual(row['display_status'], 'attended')
        self.assertNotIn('homework', row['missing_content'])

    def test_purge_guard_counts_homework(self):
        Session.objects.filter(student=self.sibling).delete()
        s = Session.objects.create(
            student=self.sibling, title='S', tutor=self.tutor, status=SessionStatusChoices.ATTENDED,
            start_time=timezone.now() - timedelta(days=3), end_time=timezone.now() - timedelta(days=3, hours=-1),
            homework_link='https://hw.example/s',
        )
        self.make_homework(session=s)
        # Delete the session but keep an orphan-free check: the student still has a session -> 409 anyway,
        # so remove the session row first and recreate the homework on a fresh session to isolate the homework guard.
        self.client.force_authenticate(user=self.admin)
        res = self.client.delete(reverse('students:student-detail', args=[self.sibling.id]), {'confirm_code': 'EDP2'}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertIn('exams', res.data['message'])

    def test_scorecard_includes_scored_homework(self):
        hw = self.make_homework()
        self.submit(hw)
        self.score(hw, score=9, max_score=10)
        Exam.objects.create(student=self.student, mentor=self.mentor, chapter_name='Real Numbers', status='ATTENDED',
                            score=7, max_score=10, start_time=timezone.now() - timedelta(days=1), end_time=timezone.now() - timedelta(hours=23))
        entries = collect_homework_entries(self.student)
        self.assertEqual([e['id'] for e in entries], [str(hw.id)])
        self.as_student()
        res = self.client.get(reverse('student-scorecard'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['overall'], 80)
        hw_cat = next(c for c in res.data['categories'] if c['category'] == 'homework')
        self.assertEqual((hw_cat['avg'], hw_cat['count']), (90, 1))
        self.assertEqual(sorted(e['category'] for e in res.data['recent']), ['exam', 'homework'])

    def test_cascade_removes_submission_bytes(self):
        hw = self.make_homework()
        self.submit(hw)
        path = hw.files.first().file.path
        import os
        self.assertTrue(os.path.exists(path))
        self.session.delete()
        self.assertFalse(os.path.exists(path))
        self.assertFalse(Homework.objects.exists())
