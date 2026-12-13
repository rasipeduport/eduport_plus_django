"""
The student account lifecycle (students.lifecycle): Pending -> Activated on the
first completed sign-in; an administrator's Activate, Inactivate, Expire,
Reactivate and Restore, with a reason and an audit entry; Reactivate/Restore
returning to the status before the block; the Learn sign-in and every request
of an existing session refused for an Inactive or Expired account; nothing but
the student's status ever written; and the students.0007 data migration.
"""
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session as DjangoSession
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from activity.models import ActivityLog
from exams.models import Exam
from homework.models import Homework
from invitations.models import Invitation
from sales import tests_payments as fixtures
from sales.tests_quotes import QuoteTestCase
from sessions.models import Session, SessionStatusChoices
from students.models import Student, StudentNote

User = get_user_model()

PASSWORD = 'Temporary-Pass-2026-xyz'
OWN_PASSWORD = 'My-Own-Secret-2026!'
DASHBOARD = '/api/student/dashboard/'
ME = '/api/auth/me/'
LEARN_LOGIN = '/api/auth/learn/login/'
CHANGE = '/api/auth/change-password/'
LOGOUT = '/api/auth/logout/'
ALL_ACTIONS = ('activate', 'inactivate', 'expire', 'reactivate', 'restore')
# What each status offers an administrator.
ALLOWED = {
    'PENDING': {'activate': 'ACTIVATED', 'inactivate': 'INACTIVE', 'expire': 'EXPIRED'},
    'ACTIVATED': {'inactivate': 'INACTIVE', 'expire': 'EXPIRED'},
    'INACTIVE': {'reactivate': None, 'expire': 'EXPIRED'},
    'EXPIRED': {'restore': None},
}


def status_url(student):
    return f'/api/students/{student.pk}/status/'


def status_entries(student):
    return ActivityLog.objects.filter(action='student.update_status', student_id=student.pk).order_by('created_at')


class LifecycleTestCase(APITestCase):
    def setUp(self):
        # The sign-in throttle counts in the cache; each test starts afresh.
        cache.clear()
        self.addCleanup(cache.clear)
        self.admin = User.objects.create_user(email='lc_admin@eduport.com', password='pw', full_name='LC Admin',
                                              role='ADMIN')
        self.mentor = User.objects.create_user(email='lc_mentor@eduport.com', password='pw', full_name='LC Mentor',
                                               role='MENTOR')
        self.tutor = User.objects.create_user(email='lc_tutor@eduport.com', password='pw', full_name='LC Tutor',
                                              role='TUTOR')
        self.counter = 0

    def make_student(self, status='PENDING', invitation='PENDING', must_change=True, restore_status=None, **extra):
        """A student with their own Learn account and invitation, as enrollment creates them."""
        self.counter += 1
        code = f'LC{self.counter:03d}'
        account = User.objects.create_user(username=code.lower(), password=PASSWORD, full_name=f'Student {code}',
                                           role='STUDENT', must_change_password=must_change)
        student = Student.objects.create(profile=account, student_code=code, full_name=f'Student {code}',
                                         mentor=self.mentor, tutor=self.tutor, status=status,
                                         restore_status=restore_status, **extra)
        Invitation.objects.create(student=student, account=account, role='STUDENT', status=invitation,
                                  activated_at=timezone.now() if invitation == 'ACCEPTED' else None)
        return student

    def act(self, student, action, reason='A reason', current=None, user=None):
        self.client.force_authenticate(user=user or self.admin)
        body = {'action': action, 'current_status': current or Student.objects.get(pk=student.pk).status.lower()}
        if reason is not None:
            body['reason'] = reason
        return self.client.post(status_url(student), body, format='json')

    def status_of(self, student):
        return Student.objects.get(pk=student.pk).status

    def learn_client(self, student, password=PASSWORD):
        """A real Learn session (session cookie + CSRF), signed in as the student's account."""
        client = APIClient(enforce_csrf_checks=True)
        token = client.get('/api/auth/csrf/').json()['csrf_token']
        response = client.post(LEARN_LOGIN, {'username': student.profile.username, 'password': password},
                               format='json', HTTP_X_CSRFTOKEN=token)
        return client, response

    def change_password(self, client, response, current=PASSWORD, new=OWN_PASSWORD):
        return client.post(CHANGE, {'current_password': current, 'new_password': new}, format='json',
                           HTTP_X_CSRFTOKEN=response.json()['csrf_token'])


class AdminStatusActionTests(LifecycleTestCase):
    """POST /api/students/<id>/status/: the transitions, their refusals and their permission."""

    def blocked(self, status, restore='ACTIVATED'):
        return self.make_student(status=status, invitation='ACCEPTED', restore_status=restore,
                                 status_note='Earlier reason')

    def test_every_allowed_action(self):
        for start, actions in ALLOWED.items():
            for action, expected in actions.items():
                with self.subTest(start=start, action=action):
                    student = self.blocked(start) if start in ('INACTIVE', 'EXPIRED') else self.make_student(status=start)
                    res = self.act(student, action, reason='  Because  ')
                    self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
                    student.refresh_from_db()
                    self.assertEqual(student.status, expected or 'ACTIVATED')
                    self.assertEqual(res.data['student']['status'], student.status.lower())
                    self.assertTrue(res.data['message'].startswith(student.full_name))
                    if student.status in ('INACTIVE', 'EXPIRED'):
                        self.assertEqual(student.status_note, 'Because')
                        self.assertIn(res.data['student']['restores_to'], ('pending', 'activated'))
                    else:
                        self.assertIsNone(student.status_note)
                        self.assertIsNone(student.restore_status)
                        self.assertIsNone(res.data['student']['restores_to'])

    def test_every_other_action_is_refused_and_changes_nothing(self):
        for start, actions in ALLOWED.items():
            for action in set(ALL_ACTIONS) - set(actions):
                with self.subTest(start=start, action=action):
                    student = self.blocked(start) if start in ('INACTIVE', 'EXPIRED') else self.make_student(status=start)
                    res = self.act(student, action)
                    self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
                    self.assertEqual((res.data['error'], res.data['status']), ('TRANSITION_NOT_ALLOWED', start.lower()))
                    self.assertEqual(self.status_of(student), start)
                    self.assertFalse(status_entries(student).exists())

    def test_a_reason_is_required_and_bounded(self):
        student = self.make_student()
        for reason, code in ((None, 'REASON_REQUIRED'), ('', 'REASON_REQUIRED'), ('   ', 'REASON_REQUIRED'),
                             (['list'], 'REASON_REQUIRED'), ('x' * 501, 'REASON_TOO_LONG')):
            with self.subTest(reason=reason):
                res = self.act(student, 'inactivate', reason=reason)
                self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual((res.data['error'], res.data['fields']), (code, ['reason']))
        self.assertEqual(self.status_of(student), 'PENDING')
        self.assertEqual(self.act(student, 'inactivate', reason='x' * 500).status_code, status.HTTP_200_OK)

    def test_activation_and_restoring_need_a_reason_too(self):
        student = self.make_student()
        self.assertEqual(self.act(student, 'activate', reason='').status_code, status.HTTP_400_BAD_REQUEST)
        expired = self.blocked('EXPIRED')
        self.assertEqual(self.act(expired, 'restore', reason=None).status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual((self.status_of(student), self.status_of(expired)), ('PENDING', 'EXPIRED'))

    def test_a_status_changed_meanwhile_is_not_overwritten(self):
        student = self.make_student(status='ACTIVATED')
        self.assertEqual(self.act(student, 'inactivate', current='activated').status_code, status.HTTP_200_OK)
        # A second administrator still looking at "Activated" chooses Expire.
        res = self.act(student, 'expire', current='activated')
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual((res.data['error'], res.data['status']), ('STATUS_CHANGED', 'inactive'))
        self.assertEqual(self.status_of(student), 'INACTIVE')
        self.assertEqual(status_entries(student).count(), 1)

    def test_malformed_requests(self):
        student = self.make_student()
        self.client.force_authenticate(user=self.admin)
        for body, code in (({'action': 'delete', 'reason': 'r', 'current_status': 'pending'}, 'INVALID_ACTION'),
                           ({'action': ['expire'], 'reason': 'r', 'current_status': 'pending'}, 'INVALID_ACTION'),
                           ({'action': 'expire', 'reason': 'r'}, 'INVALID_INPUT'),
                           ({'action': 'expire', 'reason': 'r', 'current_status': 'active'}, 'INVALID_INPUT')):
            with self.subTest(body=body):
                res = self.client.post(status_url(student), body, format='json')
                self.assertEqual((res.status_code, res.data['error']), (400, code))
        self.assertEqual(self.status_of(student), 'PENDING')

    def test_only_administrators_change_a_status(self):
        student = self.make_student(status='ACTIVATED')
        for user in (self.mentor, self.tutor, student.profile):
            with self.subTest(role=user.role):
                self.assertEqual(self.act(student, 'inactivate', user=user).status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(user=None)
        res = self.client.post(status_url(student), {'action': 'expire', 'reason': 'r', 'current_status': 'activated'},
                               format='json')
        self.assertIn(res.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))
        self.assertEqual(self.status_of(student), 'ACTIVATED')
        self.assertFalse(status_entries(student).exists())

    def test_an_unknown_student_is_not_found(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/students/00000000-0000-4000-8000-000000000000/status/',
                               {'action': 'expire', 'reason': 'r', 'current_status': 'pending'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_each_change_is_audited_with_both_statuses_the_admin_the_time_and_the_reason(self):
        student = self.make_student(status='ACTIVATED')
        before = timezone.now()
        self.assertEqual(self.act(student, 'inactivate', reason='Fees pending').status_code, 200)
        self.assertEqual(self.act(student, 'reactivate', reason='Fees paid').status_code, 200)
        first, second = status_entries(student)
        self.assertEqual((first.actor_id, first.actor_role, first.entity_type, first.entity_id),
                         (self.admin.pk, 'ADMIN', 'student', str(student.pk)))
        self.assertGreaterEqual(first.created_at, before)
        self.assertEqual(first.changes, {'status': {'old': 'activated', 'new': 'inactive'},
                                         'reason': {'new': 'Fees pending'}})
        self.assertEqual((first.context['action'], first.context['restores_to']), ('inactivate', 'activated'))
        self.assertEqual(second.changes, {'status': {'old': 'inactive', 'new': 'activated'}, 'reason': {'new': 'Fees paid'}})
        self.assertEqual(second.context['action'], 'reactivate')

    def test_no_change_without_its_audit_entry(self):
        student = self.make_student(status='ACTIVATED')
        with mock.patch('students.lifecycle.log_activity', return_value=None):
            res = self.act(student, 'expire')
        self.assertEqual((res.status_code, res.data['error']), (503, 'AUDIT_FAILED'))
        student.refresh_from_db()
        self.assertEqual((student.status, student.status_note, student.restore_status), ('ACTIVATED', None, None))

    def test_the_put_no_longer_changes_it(self):
        student = self.make_student(status='ACTIVATED')
        self.client.force_authenticate(user=self.admin)
        res = self.client.put('/api/students/', {'id': str(student.pk), 'status': 'expired', 'status_note': 'r'},
                              format='json')
        self.assertEqual((res.status_code, res.data['error']), (400, 'STATUS_READ_ONLY'))
        self.assertEqual(self.status_of(student), 'ACTIVATED')


class RestorationTests(LifecycleTestCase):
    """Reactivate and Restore return the student to what they were before the block: never Activated unearned."""

    def run_chain(self, student, *actions):
        for action in actions:
            res = self.act(student, action)
            self.assertEqual(res.status_code, status.HTTP_200_OK, (action, res.data))
        student.refresh_from_db()
        return student

    def test_restoring_returns_to_the_status_before_the_block(self):
        cases = (
            ('PENDING', ('expire', 'restore'), 'PENDING'),
            ('ACTIVATED', ('expire', 'restore'), 'ACTIVATED'),
            ('PENDING', ('inactivate', 'reactivate'), 'PENDING'),
            ('ACTIVATED', ('inactivate', 'reactivate'), 'ACTIVATED'),
            # Inactive -> Expired keeps what the student was before the pause.
            ('PENDING', ('inactivate', 'expire', 'restore'), 'PENDING'),
            ('ACTIVATED', ('inactivate', 'expire', 'restore'), 'ACTIVATED'),
            # An administrator's activation counts as Activated.
            ('PENDING', ('activate', 'expire', 'restore'), 'ACTIVATED'),
            # Restored and blocked again: the same rule each time.
            ('PENDING', ('expire', 'restore', 'inactivate', 'reactivate'), 'PENDING'),
        )
        for start, actions, expected in cases:
            with self.subTest(start=start, actions=actions):
                student = self.run_chain(self.make_student(status=start), *actions)
                self.assertEqual(student.status, expected)
                self.assertEqual((student.restore_status, student.status_note), (None, None))

    def test_the_restore_target_is_kept_while_blocked(self):
        student = self.run_chain(self.make_student(), 'inactivate')
        self.assertEqual((student.status, student.restore_status), ('INACTIVE', 'PENDING'))
        student = self.run_chain(student, 'expire')
        self.assertEqual((student.status, student.restore_status), ('EXPIRED', 'PENDING'))

    def test_a_pending_student_restored_still_completes_their_own_first_sign_in(self):
        student = self.run_chain(self.make_student(), 'expire', 'restore')
        self.assertEqual(student.status, 'PENDING')
        client, response = self.learn_client(student)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.status_of(student), 'PENDING')
        self.assertEqual(self.change_password(client, response).status_code, 200)
        self.assertEqual(self.status_of(student), 'ACTIVATED')

    def test_blocked_before_the_target_was_kept_follows_their_own_sign_in(self):
        # Rows blocked before students.0007 or written without restore_status.
        signed_in = self.make_student(status='EXPIRED', invitation='ACCEPTED', must_change=False)
        never = self.make_student(status='INACTIVE', invitation='PENDING')
        self.assertEqual(self.run_chain(signed_in, 'restore').status, 'ACTIVATED')
        self.assertEqual(self.run_chain(never, 'reactivate').status, 'PENDING')

    def test_restoring_creates_nothing(self):
        student = self.make_student(status='ACTIVATED')
        counts = (Student.objects.count(), User.objects.count(), Invitation.objects.count())
        self.run_chain(student, 'expire', 'restore', 'inactivate', 'reactivate')
        self.assertEqual((Student.objects.count(), User.objects.count(), Invitation.objects.count()), counts)

    def test_the_database_refuses_an_unknown_status_or_a_stray_restore_target(self):
        student = self.make_student()
        for values in ({'status': 'ACTIVE'}, {'restore_status': 'ACTIVATED'},
                       {'status': 'EXPIRED', 'restore_status': 'INACTIVE'}):
            with self.subTest(values=values):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Student.objects.filter(pk=student.pk).update(**values)


class FirstSignInTests(LifecycleTestCase):
    """Pending -> Activated when the student completes the first sign-in: setting their own password."""

    def test_signing_in_with_the_temporary_password_keeps_them_pending(self):
        student = self.make_student()
        _client, response = self.learn_client(student)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['must_change_password'])
        self.assertEqual(self.status_of(student), 'PENDING')
        self.assertFalse(status_entries(student).exists())

    def test_setting_their_own_password_activates_them_and_accepts_the_invitation_separately(self):
        student = self.make_student()
        client, response = self.learn_client(student)
        self.assertEqual(self.change_password(client, response).status_code, 200)
        self.assertEqual(self.status_of(student), 'ACTIVATED')
        self.assertEqual(Invitation.objects.get(student=student).status, 'ACCEPTED')
        entry = status_entries(student).get()
        self.assertEqual((entry.actor_id, entry.changes), (student.profile.pk, {'status': {'old': 'pending', 'new': 'activated'}}))
        self.assertEqual(entry.context['action'], 'first_sign_in')
        self.assertTrue(entry.context['automatic'])
        # A later change of password moves nothing.
        self.assertEqual(self.change_password(client, response, OWN_PASSWORD, 'Yet-Another-Secret-77').status_code, 200)
        self.assertEqual(status_entries(student).count(), 1)

    def test_a_sign_in_without_a_temporary_password_completes_it(self):
        student = self.make_student(must_change=False)
        _client, response = self.learn_client(student)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.status_of(student), 'ACTIVATED')

    def test_an_administrators_activation_is_kept_apart_from_the_invitation(self):
        student = self.make_student()
        self.assertEqual(self.act(student, 'activate').status_code, 200)
        invitation = Invitation.objects.get(student=student)
        self.assertEqual(invitation.status, 'PENDING', 'the login details are still the temporary ones')
        client, response = self.learn_client(student)
        self.assertTrue(response.json()['must_change_password'])
        self.change_password(client, response)
        self.assertEqual(self.status_of(student), 'ACTIVATED')
        self.assertEqual(status_entries(student).count(), 1, 'no automatic entry for an already Activated student')

    def test_a_blocked_pending_student_cannot_complete_it(self):
        for state in ('INACTIVE', 'EXPIRED'):
            with self.subTest(status=state):
                student = self.make_student(status=state, restore_status='PENDING', status_note='r')
                _client, response = self.learn_client(student)
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.status_of(student), state)


class LoginRestrictionTests(LifecycleTestCase):
    """The Learn sign-in refuses an Inactive or Expired account, saying so only after the right password."""

    def test_inactive_and_expired_accounts_cannot_sign_in(self):
        for state in ('INACTIVE', 'EXPIRED'):
            with self.subTest(status=state):
                student = self.make_student(status=state, invitation='ACCEPTED', must_change=False,
                                            restore_status='ACTIVATED', status_note='r')
                sessions = DjangoSession.objects.count()
                client, response = self.learn_client(student)
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                body = response.json()
                self.assertEqual((body['error'], body['status']), ('STUDENT_ACCESS_ENDED', state.lower()))
                self.assertIn('contact your mentor', body['message'])
                self.assertEqual(DjangoSession.objects.count(), sessions, 'no session started')
                self.assertEqual(client.get(ME).status_code, status.HTTP_403_FORBIDDEN, 'not signed in')
                refusal = ActivityLog.objects.filter(action='user.sign_in_failed', actor=student.profile).get()
                self.assertEqual(refusal.context['reason'], f'student_{state.lower()}')

    def test_a_wrong_password_says_nothing_about_the_status(self):
        student = self.make_student(status='EXPIRED', invitation='ACCEPTED', restore_status='ACTIVATED')
        _client, response = self.learn_client(student, password='not-the-password')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.json()['error'], 'INVALID_CREDENTIALS')
        self.assertNotIn('status', response.json())

    def test_pending_and_activated_accounts_sign_in(self):
        for state in ('PENDING', 'ACTIVATED'):
            with self.subTest(status=state):
                _client, response = self.learn_client(self.make_student(status=state))
                self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_one_blocked_sibling_does_not_block_the_account(self):
        student = self.make_student(status='ACTIVATED', must_change=False)
        Student.objects.create(profile=student.profile, student_code='LCSIB', full_name='Sibling', status='EXPIRED')
        client, response = self.learn_client(student)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(client.get(DASHBOARD).status_code, status.HTTP_200_OK)


class ExistingSessionTests(LifecycleTestCase):
    """A student signed in before an administrator blocked them is refused on their very next request."""

    def signed_in(self, **extra):
        student = self.make_student(status='ACTIVATED', invitation='ACCEPTED', must_change=False, **extra)
        client, response = self.learn_client(student)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.get(DASHBOARD).status_code, status.HTTP_200_OK)
        return student, client, response

    def assert_cut_off(self, client, response, state):
        for method, url in (('get', DASHBOARD), ('get', '/api/sessions/'), ('get', '/api/exams/'),
                            ('get', '/api/student/scorecard/'), ('get', '/api/homework/')):
            with self.subTest(url=url):
                res = getattr(client, method)(url)
                self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, url)
                self.assertEqual((res.json()['error'], res.json()['status']), ('STUDENT_ACCESS_ENDED', state))
        res = client.post(CHANGE, {'current_password': PASSWORD, 'new_password': 'Something-Else-2026'},
                          format='json', HTTP_X_CSRFTOKEN=response.json()['csrf_token'])
        self.assertEqual((res.status_code, res.json()['error']), (403, 'STUDENT_ACCESS_ENDED'))
        me = client.get(ME)
        self.assertEqual(me.status_code, status.HTTP_200_OK)
        self.assertEqual(me.json()['access_ended'], state)

    def test_inactivating_cuts_the_session_off_and_reactivating_lets_it_back(self):
        student, client, response = self.signed_in()
        self.assertEqual(self.act(student, 'inactivate').status_code, 200)
        self.assert_cut_off(client, response, 'inactive')
        self.assertEqual(self.act(student, 'reactivate').status_code, 200)
        self.assertEqual(client.get(DASHBOARD).status_code, status.HTTP_200_OK)
        self.assertIsNone(client.get(ME).json()['access_ended'])

    def test_expiring_cuts_the_session_off_and_restoring_lets_it_back(self):
        student, client, response = self.signed_in()
        self.assertEqual(self.act(student, 'expire').status_code, 200)
        self.assert_cut_off(client, response, 'expired')
        self.assertEqual(client.post(LOGOUT, {}, format='json',
                                     HTTP_X_CSRFTOKEN=client.get(ME).json()['csrf_token']).status_code, 200)
        self.assertEqual(self.act(student, 'restore').status_code, 200)
        self.assertEqual(self.learn_client(student)[1].status_code, status.HTTP_200_OK)

    def test_a_temporary_password_session_is_told_its_access_ended_not_asked_for_a_password(self):
        student = self.make_student()
        client, response = self.learn_client(student)
        self.assertEqual(client.get('/api/sessions/').json()['error'], 'PASSWORD_CHANGE_REQUIRED')
        self.assertEqual(self.act(student, 'expire').status_code, 200)
        self.assertEqual(client.get('/api/sessions/').json()['error'], 'STUDENT_ACCESS_ENDED')
        me = client.get(ME).json()
        self.assertEqual((me['access_ended'], me['must_change_password']), ('expired', True))
        self.assertEqual(self.change_password(client, response).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.status_of(student), 'EXPIRED')


class ListAndScopeTests(LifecycleTestCase):
    """The Students list carries the four statuses; who sees which is unchanged."""

    def setUp(self):
        super().setUp()
        self.pending = self.make_student()
        self.activated = self.make_student(status='ACTIVATED', invitation='ACCEPTED')
        self.inactive = self.make_student(status='INACTIVE', restore_status='PENDING', status_note='Paused')
        self.expired = self.make_student(status='EXPIRED', restore_status='ACTIVATED', status_note='Left')

    def listed(self, user):
        self.client.force_authenticate(user=user)
        res = self.client.get('/api/students/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        return {row['student_code']: row for row in res.data}

    def test_the_admin_list_reports_every_status_and_where_a_blocked_student_returns(self):
        rows = self.listed(self.admin)
        self.assertEqual({code: row['status'] for code, row in rows.items()},
                         {'LC001': 'pending', 'LC002': 'activated', 'LC003': 'inactive', 'LC004': 'expired'})
        self.assertEqual({code: row['restores_to'] for code, row in rows.items()},
                         {'LC001': None, 'LC002': None, 'LC003': 'pending', 'LC004': 'activated'})
        self.assertEqual((rows['LC003']['status_note'], rows['LC004']['status_note']), ('Paused', 'Left'))

    def test_a_mentor_still_sees_all_four_and_a_tutor_all_but_the_expired(self):
        self.assertEqual(set(self.listed(self.mentor)), {'LC001', 'LC002', 'LC003', 'LC004'})
        rows = self.listed(self.tutor)
        self.assertEqual(set(rows), {'LC001', 'LC002', 'LC003'})
        self.assertNotIn('restores_to', rows['LC003'], 'tutors get the cut-down row')

    def test_the_profile_carries_the_status(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.get(f'/api/students/{self.inactive.pk}/profile/')
        self.assertEqual((res.data['student']['status'], res.data['student']['restores_to']), ('inactive', 'pending'))


@override_settings(LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='],
                   STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only',
                   STRIPE_LIVE_MODE=False)
class DataPreservationTests(QuoteTestCase, APITestCase):
    """
    Pausing, expiring and bringing back a student enrolled through a real paid
    sale writes nothing but the student's status: every financial, academic,
    booking and session row stays as it was, upcoming classes stay scheduled,
    and nothing is created twice.
    """

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)
        fixtures.InitialPaymentTests.setUp(self)
    new_lead = fixtures.InitialPaymentTests.new_lead
    url = fixtures.InitialPaymentTests.url
    start = fixtures.InitialPaymentTests.start
    token_sale = fixtures.InitialPaymentTests.token_sale
    reserve_token = fixtures.InitialPaymentTests.reserve_token
    payload = fixtures.InitialPaymentTests.payload
    collect = fixtures.InitialPaymentTests.collect
    stripe_transport = fixtures.InitialPaymentTests.stripe_transport
    event = fixtures.InitialPaymentTests.event
    webhook = fixtures.InitialPaymentTests.webhook

    def enrolled_student(self):
        self.assertEqual(self.start().status_code, 201)
        self.assertEqual(self.collect().status_code, 201)
        student = Student.objects.select_related('profile').get()
        tutor = User.objects.create_user(email='keep_tutor@eduport.com', password='pw', full_name='Keep Tutor',
                                         role='TUTOR')
        mentor = User.objects.create_user(email='keep_mentor@eduport.com', password='pw', full_name='Keep Mentor',
                                          role='MENTOR')
        Student.objects.filter(pk=student.pk).update(tutor=tutor, mentor=mentor)
        now = timezone.now()
        past = Session.objects.create(student=student, tutor=tutor, title='Past class',
                                      start_time=now - timedelta(days=2), end_time=now - timedelta(days=2, hours=-1),
                                      status=SessionStatusChoices.ATTENDED)
        Session.objects.create(student=student, tutor=tutor, title='Next class', start_time=now + timedelta(days=2),
                               end_time=now + timedelta(days=2, hours=1), status=SessionStatusChoices.SCHEDULED)
        Exam.objects.create(student=student, mentor=mentor, chapter_name='Algebra', start_time=now + timedelta(days=3),
                            end_time=now + timedelta(days=3, hours=1))
        Homework.objects.create(session=past, student=student, assigned_by=mentor)
        StudentNote.objects.create(student=student, body='Kept', author=mentor)
        return Student.objects.get(pk=student.pk)

    @staticmethod
    def snapshot(student):
        """Every row in the database (by model), and every field of every row pointing at the student."""
        counts, related = {}, {}
        for model in apps.get_models():
            if not model._meta.managed or model._meta.proxy or model is ActivityLog or model is DjangoSession:
                continue
            counts[model._meta.label] = model.objects.count()
            for field in model._meta.concrete_fields:
                if field.is_relation and field.related_model is Student:
                    related[f'{model._meta.label}.{field.name}'] = sorted(
                        model.objects.filter(**{field.name: student}).values(), key=lambda row: str(row['id']))
        return counts, related

    def test_every_record_survives_unchanged_and_nothing_is_duplicated(self):
        student = self.enrolled_student()
        counts, related = self.snapshot(student)
        self.assertGreater(sum(len(rows) for rows in related.values()), 5, related.keys())
        before = Student.objects.filter(pk=student.pk).values().get()

        self.client.force_authenticate(user=self.admin)
        for action in ('inactivate', 'reactivate', 'expire', 'restore', 'expire'):
            current = Student.objects.get(pk=student.pk).status.lower()
            res = self.client.post(status_url(student), {'action': action, 'reason': f'{action} for the test',
                                                          'current_status': current}, format='json')
            self.assertEqual(res.status_code, status.HTTP_200_OK, (action, res.data))
            with self.subTest(after=action):
                self.assertEqual(self.snapshot(student), (counts, related))

        # Expired: the student and their history are all there for staff.
        after = Student.objects.filter(pk=student.pk).values().get()
        changed = {key for key in before if before[key] != after[key]}
        self.assertEqual(changed, {'status', 'status_note', 'restore_status', 'updated_at'})
        self.assertEqual(Session.objects.get(student=student, title='Next class').status, SessionStatusChoices.SCHEDULED)
        self.assertEqual(after['total_class_quota'], before['total_class_quota'])

        self.assertEqual(self.client.post(status_url(student), {'action': 'restore', 'reason': 'Back',
                                                                 'current_status': 'expired'},
                                          format='json').status_code, 200)
        restored = Student.objects.filter(pk=student.pk).values().get()
        self.assertEqual({key for key in before if before[key] != restored[key]}, {'updated_at'})


class LifecycleMigrationTests(TransactionTestCase):
    """students.0007 splits ACTIVE by the first sign-in, keeps blocked students blocked, and reverses."""

    migrate_from = [('students', '0006_student_opening_balance')]

    def state_apps(self, executor, students_node):
        nodes = [node for node in executor.loader.graph.leaf_nodes() if node[0] != 'students'] + [students_node]
        return executor.loader.project_state(nodes).apps

    def test_forward_and_back(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old = self.state_apps(executor, self.migrate_from[0])
        OldUser, OldStudent = old.get_model('accounts', 'User'), old.get_model('students', 'Student')
        OldInvitation = old.get_model('invitations', 'Invitation')
        now = timezone.now()

        def row(code, status, invitation=None, last_login=None, must_change=True, note=None):
            account = OldUser.objects.create(username=f'mig-{code.lower()}', role='STUDENT', password='!',
                                             last_login=last_login, must_change_password=must_change)
            student = OldStudent.objects.create(profile=account, student_code=code, full_name=code, status=status,
                                                status_note=note)
            if invitation:
                OldInvitation.objects.create(student=student, account=account, role='STUDENT', status=invitation,
                                             activated_at=now if invitation == 'ACCEPTED' else None)
            return student.pk

        ids = {
            'accepted': row('MIG1', 'ACTIVE', 'ACCEPTED', last_login=now, must_change=False),
            'temp_signin': row('MIG2', 'ACTIVE', 'PENDING', last_login=now),
            'legacy_signed_in': row('MIG3', 'ACTIVE', last_login=now, must_change=False),
            'never': row('MIG4', 'ACTIVE'),
            'inactive_accepted': row('MIG5', 'INACTIVE', 'ACCEPTED', last_login=now, must_change=False, note='Paused'),
            'expired_pending': row('MIG6', 'EXPIRED', 'PENDING', note='Left'),
        }

        executor = MigrationExecutor(connection)
        executor.migrate([('students', '0007_student_account_lifecycle')])
        new = self.state_apps(executor, ('students', '0007_student_account_lifecycle')).get_model('students', 'Student')
        found = {key: new.objects.filter(pk=pk).values('status', 'restore_status', 'status_note').get()
                 for key, pk in ids.items()}
        self.assertEqual(found, {
            'accepted': {'status': 'ACTIVATED', 'restore_status': None, 'status_note': None},
            'temp_signin': {'status': 'PENDING', 'restore_status': None, 'status_note': None},
            'legacy_signed_in': {'status': 'ACTIVATED', 'restore_status': None, 'status_note': None},
            'never': {'status': 'PENDING', 'restore_status': None, 'status_note': None},
            'inactive_accepted': {'status': 'INACTIVE', 'restore_status': 'ACTIVATED', 'status_note': 'Paused'},
            'expired_pending': {'status': 'EXPIRED', 'restore_status': 'PENDING', 'status_note': 'Left'},
        })

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old = self.state_apps(executor, self.migrate_from[0]).get_model('students', 'Student')
        self.assertEqual({key: old.objects.get(pk=pk).status for key, pk in ids.items()}, {
            'accepted': 'ACTIVE', 'temp_signin': 'ACTIVE', 'legacy_signed_in': 'ACTIVE', 'never': 'ACTIVE',
            'inactive_accepted': 'INACTIVE', 'expired_pending': 'EXPIRED',
        })

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
