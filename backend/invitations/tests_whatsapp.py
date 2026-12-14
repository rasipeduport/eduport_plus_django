"""Learn login details on WhatsApp (invitations.whatsapp): preview, manual send, triggers, duplicates, failures."""
import json
from datetime import timedelta
from importlib import import_module
from unittest import mock

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from activity.models import ActivityLog
from communications.providers import interakt, meta_templates
from communications.providers.base import OutgoingMessage, SendResult
from communications.tests_meta import Answer
from communications.tests_providers import FakeProvider, use_fake_provider
from students.models import Student

from . import whatsapp
from .credentials import create_invitation, issue_existing_student, new_account, reveal_credentials
from .models import (
    Invitation,
    InvitationMessage,
    InvitationMessageStatus,
    InvitationMessageTemplate,
    InvitationMessageTrigger,
    MessageEvent,
)
from .tests_credentials import TEST_KEYS

User = get_user_model()
ALLOWED = '+971501234567'
OPEN = dict(
    LEARN_INVITATION_KEYS=TEST_KEYS, LEARN_URL='https://learn.example.test',
    COMMUNICATIONS_SENDING_ENABLED=True, COMMUNICATIONS_WHATSAPP_PROVIDER='fake',
    COMMUNICATIONS_RECIPIENT_ALLOWLIST=[ALLOWED], COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False,
    COMMUNICATIONS_PROVIDER_TIMEOUT=10,
)
# A password with every character a WhatsApp format could take for its own.
PASSWORD = 'Ab_cd-EF_gh-ij_KL_mn-op_QR_st-uv'


def refused(retryable=False, code='HTTP_400'):
    return SendResult(accepted=False, error_code=code, error_message='Refused by the provider.', retryable=retryable)


@override_settings(**OPEN)
class WhatsAppTestCase(APITestCase):
    def setUp(self):
        patcher = use_fake_provider()
        patcher.start()
        self.addCleanup(patcher.stop)
        FakeProvider.reset()
        self.admin = User.objects.create_user(username='wa.admin', email='wa.admin@example.test', role='ADMIN',
                                              full_name='Wa Admin', password='Wa-Admin-Pass-2026')
        self.client.force_authenticate(self.admin)

    def invitation(self, code='EDP70001', name='Aarav Menon', mobile=ALLOWED, source=None):
        """A Learn account and its pending invitation -- an enrollment's (source INITIAL_SALE) when ``source`` says so."""
        if source:
            account, password = new_account(code, name, self.admin)
            student = Student.objects.create(profile=account, student_code=code, full_name=name, mobile_number=mobile)
            create_invitation(student, account, password, self.admin, extra_data={'source': source})
            return Invitation.objects.select_related('account', 'student').get(student=student)
        parent = User.objects.create_user(username=f'parent-{code}', email=f'{code}@example.test', role='STUDENT')
        student = Student.objects.create(profile=parent, student_code=code, full_name=name, mobile_number=mobile)
        issue_existing_student(student.pk, self.admin)
        return Invitation.objects.select_related('account', 'student').get(student=student)

    def url(self, inv):
        return f'/api/invitations/{inv.pk}/whatsapp/'

    def send(self, inv, **data):
        return self.client.post(self.url(inv), data, format='json')

    def listed(self, inv):
        return next(row for row in self.client.get('/api/invitations/').json() if row['id'] == str(inv.pk))

    def trigger(self, event, on=True):
        InvitationMessageTrigger.objects.filter(event=event).update(auto_send=on)

    def regenerate(self, inv):
        inv.refresh_from_db()
        seen = inv.password_reset_at.isoformat() if inv.password_reset_at else None
        response = self.client.post(f'/api/invitations/{inv.pk}/credentials/regenerate/', {'last_password_reset_at': seen},
                                    format='json')
        self.assertEqual(response.status_code, 200, response.content)
        inv.refresh_from_db()
        return reveal_credentials(inv)

    def activate(self, inv):
        """The student signs in and sets their own password (accounts.views.ChangePasswordView's effect)."""
        account = inv.account
        account.set_password('Own-Student-Password-2026!')
        account.must_change_password = False
        account.save()
        Invitation.objects.filter(pk=inv.pk).update(status='ACCEPTED', activated_at=timezone.now(), credential_ciphertext='')
        inv.refresh_from_db()

    def assert_no_password_anywhere(self, password, *responses):
        for response in responses:
            self.assertNotIn(password, response.content.decode())
        for message in InvitationMessage.objects.all():
            self.assertNotIn(password, json.dumps([message.body, message.failure_reason, message.recipient_phone]))
        for log in ActivityLog.objects.all():
            self.assertNotIn(password, json.dumps([log.changes, log.context], default=str))


class TemplateTests(WhatsAppTestCase):
    def test_the_two_templates_and_three_triggers_are_seeded_switched_off(self):
        self.assertEqual(sorted(InvitationMessageTemplate.objects.values_list('key', flat=True)),
                         ['STUDENT_INVITATION', 'STUDENT_PASSWORD_RESET'])
        triggers = {t.event: (t.template_id, t.auto_send) for t in InvitationMessageTrigger.objects.all()}
        self.assertEqual(triggers, {
            'INVITATION_CREATED': ('STUDENT_INVITATION', False),
            'CREDENTIALS_REGENERATED': ('STUDENT_INVITATION', False),
            'PASSWORD_RESET': ('STUDENT_PASSWORD_RESET', False),
        })
        for template in InvitationMessageTemplate.objects.all():
            self.assertEqual(whatsapp.template_problems(template.body), [], template.key)

    def test_seeding_never_overwrites_an_edit(self):
        InvitationMessageTemplate.objects.filter(pk='STUDENT_INVITATION').update(body='Hi {{student_name}}, edited.')
        InvitationMessageTrigger.objects.filter(pk='PASSWORD_RESET').update(auto_send=True)
        whatsapp.ensure_defaults()
        self.assertEqual(InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION').body, 'Hi {{student_name}}, edited.')
        self.assertTrue(InvitationMessageTrigger.objects.get(pk='PASSWORD_RESET').auto_send)

    def test_validation_names_every_problem(self):
        self.assertEqual(whatsapp.template_problems('  '), ['The message is empty.'])
        problems = whatsapp.template_problems('Hi {{student_name}}, your code {{otp}} and {{ bad-name }}.')
        self.assertTrue(any('Unknown placeholders: otp' in problem for problem in problems))
        self.assertTrue(any('Not a placeholder: {{ bad-name }}' in problem for problem in problems))
        self.assertTrue(whatsapp.template_problems('{{student_name}}, welcome'))
        self.assertTrue(whatsapp.template_problems('Welcome {{student_name}}'))
        self.assertTrue(whatsapp.template_problems('Hi {{student_name}}. ' + 'x' * 1100))

    def test_rendering_keeps_password_username_and_link_exact_and_cleans_the_name(self):
        text = whatsapp.render('Hi {{student_name}}! **Login:** {{username}} / {{temporary_password}} at {{learn_url}}.',
                               {'student_name': 'A *bold*\nname', 'username': 'edp00001-ab12', 'temporary_password': PASSWORD,
                                'learn_url': 'https://learn.example.test/x_y'})
        self.assertIn(f'edp00001-ab12 / {PASSWORD} at https://learn.example.test/x_y.', text)
        self.assertIn('*Login:*', text)
        self.assertNotIn('*bold*', text)  # A value never turns formatting on.
        with self.assertRaises(whatsapp.MissingValue):
            whatsapp.render('Hi {{student_name}}.', {'student_name': ' '})

    def test_the_admin_checks_the_wording_and_a_new_wording_drops_the_old_approved_template(self):
        from django.contrib.admin.sites import site
        from .admin import InvitationMessageTemplateForm
        template = InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION')
        bad = InvitationMessageTemplateForm(instance=template, data={
            'key': template.key, 'name': template.name, 'body': 'Hi {{student_name}} {{otp}} end.', 'provider_refs': '{}'})
        self.assertFalse(bad.is_valid())
        self.assertIn('otp', str(bad.errors['body']))
        template.provider_refs = {'interakt': {'name': 'student_invitation'}}
        template.save()
        form = InvitationMessageTemplateForm(instance=template, data={
            'key': template.key, 'name': template.name, 'body': template.body + ' See you soon.',
            'provider_refs': json.dumps(template.provider_refs)})
        self.assertTrue(form.is_valid(), form.errors)
        request = mock.Mock(user=self.admin)
        site._registry[InvitationMessageTemplate].save_model(request, form.save(commit=False), form, change=True)
        template.refresh_from_db()
        self.assertEqual((template.version, template.provider_refs, template.updated_by), (2, {}, self.admin))


class PreviewTests(WhatsAppTestCase):
    def test_preview_fills_the_template_and_masks_the_password_without_revealing_it(self):
        inv = self.invitation()
        password = reveal_credentials(inv)
        response = self.client.get(self.url(inv))
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual((data['event'], data['template']['key'], data['template']['version']),
                         ('INVITATION_CREATED', 'STUDENT_INVITATION', 1))
        self.assertEqual((data['recipient'], data['problem'], data['duplicate']), (ALLOWED, None, None))
        self.assertIn(f'👤 Username: {inv.account.username}\n', data['preview'])
        self.assertIn(f'🔑 Password: {whatsapp.PASSWORD_MASK}\n', data['preview'])
        self.assertIn('🌐 *Login Here:* https://learn.example.test\n', data['preview'])
        self.assertEqual(data['whatsapp'], {'status': 'NOT_SENT', 'sent_count': 0, 'queued_count': 0,
                                            'last_sent_at': None, 'failure_reason': None})
        self.assertNotIn(password, response.content.decode())
        self.assertFalse(ActivityLog.objects.filter(action__startswith='invitation.credentials_re').exists())
        self.assertEqual((FakeProvider.outbox, InvitationMessage.objects.count()), ([], 0))

    def test_the_template_follows_the_credentials(self):
        inv = self.invitation()
        self.regenerate(inv)
        self.assertEqual(self.client.get(self.url(inv)).json()['event'], 'CREDENTIALS_REGENERATED')
        self.activate(inv)
        data = self.client.get(self.url(inv)).json()
        self.assertEqual(data['problem']['code'], 'CREDENTIALS_ACTIVATED')
        reset = self.client.post(f'/api/invitations/{inv.pk}/credentials/reset/', {'last_password_reset_at':
                                 inv.password_reset_at.isoformat()}, format='json')
        self.assertEqual(reset.status_code, 200, reset.content)
        data = self.client.get(self.url(inv)).json()
        self.assertEqual((data['event'], data['template']['key'], data['problem']), ('PASSWORD_RESET', 'STUDENT_PASSWORD_RESET', None))
        self.assertIn('has been reset', data['preview'])

    def test_problems_name_what_stops_the_send(self):
        self.assertEqual(self.client.get(self.url(self.invitation('EDP70002', mobile=''))).json()['problem']['code'],
                         'NO_MOBILE_NUMBER')
        self.assertEqual(self.client.get(self.url(self.invitation('EDP70003', mobile='9876543210'))).json()['problem']['code'],
                         'INVALID_RECIPIENT')
        self.assertEqual(self.client.get(self.url(self.invitation('EDP70004', mobile='+919876543210'))).json()['problem']['code'],
                         'RECIPIENT_NOT_ALLOWED')
        inv = self.invitation()
        with override_settings(COMMUNICATIONS_SENDING_ENABLED=False):
            self.assertEqual(self.client.get(self.url(inv)).json()['problem']['code'], 'SENDING_DISABLED')
        InvitationMessageTemplate.objects.filter(pk='STUDENT_INVITATION').update(body='Hi {{student_name}} {{otp}} end.')
        self.assertEqual(self.client.get(self.url(inv)).json()['problem']['code'], 'TEMPLATE_INVALID')

    def test_a_row_with_no_learn_account_has_nothing_to_send(self):
        legacy = Invitation.objects.create(role='STUDENT', email='old@example.test', extra_data={'student_code': 'OLD1'})
        self.assertEqual(self.client.get(self.url(legacy)).status_code, 404)
        self.assertEqual(self.send(legacy).json()['error'], 'CREDENTIALS_UNAVAILABLE')

    def test_only_who_may_reveal_credentials_may_preview_or_send(self):
        inv = self.invitation()
        mentor = User.objects.create_user(username='wa.mentor', email='wa.mentor@example.test', role='MENTOR')
        client = APIClient()
        self.assertIn(client.get(self.url(inv)).status_code, (401, 403))
        client.force_authenticate(mentor)
        self.assertEqual(client.get(self.url(inv)).status_code, 403)
        self.assertEqual(client.post(self.url(inv), {}, format='json').status_code, 403)
        self.assertEqual(InvitationMessage.objects.count(), 0)


class ManualSendTests(WhatsAppTestCase):
    def test_send_goes_through_the_provider_with_the_exact_password_and_records_the_result(self):
        with mock.patch('invitations.credentials.secrets.token_urlsafe', return_value=PASSWORD):
            inv = self.invitation()
        self.assertEqual(reveal_credentials(inv), PASSWORD)
        response = self.send(inv, template_version=1)
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual((data['outcome'], data['status'], data['whatsapp']['status'], data['whatsapp']['sent_count']),
                         ('SENT', 'SENT', 'SENT', 1))
        [(outgoing, timeout)] = FakeProvider.outbox
        self.assertEqual((outgoing.to, outgoing.template_key, outgoing.template_version, timeout),
                         ('971501234567', 'STUDENT_INVITATION', 1, 10))
        self.assertEqual(outgoing.variables['temporary_password'], PASSWORD)
        self.assertIn(f'🔑 Password: {PASSWORD}\n', outgoing.text)
        self.assertEqual(set(outgoing.verbatim), {'username', 'temporary_password', 'learn_url'})
        message = InvitationMessage.objects.get()
        self.assertEqual((message.event, message.status, message.requested_by, message.provider, message.attempt_count,
                          message.resend, message.dedupe_key),
                         ('MANUAL', 'SENT', self.admin, 'fake', 1, False, None))
        self.assertEqual(message.provider_message_id, 'fake-1')
        self.assertIn(whatsapp.PASSWORD_MASK, message.body)
        log = ActivityLog.objects.get(action='invitation.whatsapp_sent')
        self.assertEqual((log.actor, log.entity_id, log.student), (self.admin, str(inv.pk), inv.student))
        self.assertEqual((log.context['event'], log.context['message_id'], log.context['provider_message_id']),
                         ('MANUAL', str(message.pk), 'fake-1'))
        self.assertNotIn(ALLOWED, json.dumps(log.context))
        self.assertEqual(self.listed(inv)['whatsapp']['status'], 'SENT')
        self.assert_no_password_anywhere(PASSWORD, response, self.client.get('/api/invitations/'),
                                         self.client.get(self.url(inv)))

    def test_the_same_login_details_are_never_sent_twice_without_an_explicit_resend(self):
        inv = self.invitation()
        self.assertEqual(self.send(inv).json()['outcome'], 'SENT')
        again = self.send(inv)
        self.assertEqual((again.status_code, again.json()['error']), (409, 'ALREADY_SENT'))
        self.assertEqual(self.client.get(self.url(inv)).json()['duplicate']['code'], 'ALREADY_SENT')
        self.assertEqual((len(FakeProvider.outbox), InvitationMessage.objects.count()), (1, 1))
        resent = self.send(inv, resend=True)
        self.assertEqual(resent.json()['outcome'], 'SENT')
        self.assertTrue(InvitationMessage.objects.latest('created_at').resend)
        self.assertEqual((self.listed(inv)['whatsapp']['sent_count'], len(FakeProvider.outbox)), (2, 2))
        # New login details are new: they go without a resend.
        self.regenerate(inv)
        self.assertIsNone(self.client.get(self.url(inv)).json()['duplicate'])
        self.assertEqual(self.listed(inv)['whatsapp']['status'], 'NOT_SENT')
        self.assertEqual(self.send(inv).json()['outcome'], 'SENT')

    def test_a_template_changed_since_the_preview_is_refused(self):
        inv = self.invitation()
        InvitationMessageTemplate.objects.filter(pk='STUDENT_INVITATION').update(version=2, provider_refs={})
        response = self.send(inv, template_version=1)
        self.assertEqual((response.status_code, response.json()['error']), (409, 'TEMPLATE_CHANGED'))
        self.assertEqual(InvitationMessage.objects.count(), 0)
        self.assertEqual(self.send(inv, template_version='2').status_code, 400)

    def test_a_definite_refusal_is_failed_shown_and_can_be_sent_again(self):
        inv = self.invitation()
        FakeProvider.reset(refused())
        data = self.send(inv).json()
        self.assertEqual((data['outcome'], data['status'], data['whatsapp']['status']), ('FAILED', 'FAILED', 'FAILED'))
        self.assertEqual(self.listed(inv)['whatsapp']['failure_reason'], 'Refused by the provider.')
        self.assertTrue(ActivityLog.objects.filter(action='invitation.whatsapp_failed', context__error_code='HTTP_400').exists())
        self.assertEqual(self.send(inv).json()['outcome'], 'SENT')  # Nothing reached the student: no resend needed.
        self.assertEqual(self.listed(inv)['whatsapp']['status'], 'SENT')

    def test_a_retryable_refusal_waits_in_the_queue_and_the_dispatcher_retries_it(self):
        inv = self.invitation()
        FakeProvider.reset(refused(retryable=True, code='HTTP_429'))
        data = self.send(inv).json()
        self.assertEqual((data['outcome'], data['status'], data['whatsapp']['status'], data['whatsapp']['queued_count']),
                         ('RETRYING', 'PENDING', 'QUEUED', 1))
        message = InvitationMessage.objects.get()
        self.assertEqual((message.attempt_count, message.failure_code), (1, 'HTTP_429'))
        self.assertEqual(self.send(inv).json()['error'], 'ALREADY_QUEUED')
        self.assertEqual(self.send(inv, resend=True).json()['error'], 'ALREADY_QUEUED')
        self.assertEqual(whatsapp.run_dispatch()['outcomes'], {})  # Not due for a minute.
        summary = whatsapp.run_dispatch(now=timezone.now() + timedelta(minutes=2))
        self.assertEqual(summary['outcomes'], {'SENT': 1})
        message.refresh_from_db()
        self.assertEqual((message.status, message.attempt_count, message.failure_code), ('SENT', 2, ''))

    def test_an_unknown_outcome_is_never_resent_by_itself_and_needs_an_explicit_resend(self):
        inv = self.invitation()
        FakeProvider.reset(TimeoutError('read timed out'))
        data = self.send(inv).json()
        self.assertEqual((data['outcome'], data['whatsapp']['status']), ('UNKNOWN', 'FAILED'))
        self.assertEqual(InvitationMessage.objects.get().failure_code, 'OUTCOME_UNKNOWN')
        self.assertEqual(whatsapp.run_dispatch(now=timezone.now() + timedelta(hours=1))['outcomes'], {})
        self.assertEqual(self.send(inv).json()['error'], 'OUTCOME_UNKNOWN')
        self.assertEqual(self.send(inv, resend=True).json()['outcome'], 'SENT')

    def test_the_safety_gate_refuses_before_anything_is_written(self):
        inv = self.invitation()
        with override_settings(COMMUNICATIONS_SENDING_ENABLED=False):
            response = self.send(inv)
        self.assertEqual((response.status_code, response.json()['error']), (409, 'SENDING_DISABLED'))
        with override_settings(COMMUNICATIONS_WHATSAPP_PROVIDER='none'):
            self.assertEqual(self.send(inv).json()['error'], 'NO_PROVIDER')
        self.assertEqual((InvitationMessage.objects.count(), FakeProvider.outbox), (0, []))

    def test_an_activated_account_needs_a_reset_first(self):
        inv = self.invitation()
        self.activate(inv)
        self.assertEqual(self.send(inv).json()['error'], 'CREDENTIALS_ACTIVATED')
        self.client.post(f'/api/invitations/{inv.pk}/credentials/reset/', {'last_password_reset_at': None}, format='json')
        data = self.send(inv).json()
        self.assertEqual(data['outcome'], 'SENT')
        [(outgoing, _timeout)] = FakeProvider.outbox
        self.assertEqual(outgoing.template_key, 'STUDENT_PASSWORD_RESET')
        inv.refresh_from_db()
        self.assertEqual(outgoing.variables['temporary_password'], reveal_credentials(inv))

    def test_login_details_can_go_only_while_a_fresh_temporary_password_waits(self):
        # The Hub shows Send WhatsApp from the list's credentials_available; the send itself checks the same.
        def student_sets_own_password(new):
            inv.refresh_from_db()
            student = APIClient()
            student.force_login(inv.account)
            response = student.post('/api/auth/change-password/', {'current_password': reveal_credentials(inv),
                                                                   'new_password': new}, format='json')
            self.assertEqual(response.status_code, 200, response.content)

        inv = self.invitation()
        self.assertTrue(self.listed(inv)['credentials_available'])
        student_sets_own_password('Own-Student-Password-2026!')
        self.assertFalse(self.listed(inv)['credentials_available'])
        self.assertEqual(self.send(inv).json()['error'], 'CREDENTIALS_ACTIVATED')

        reset = self.client.post(f'/api/invitations/{inv.pk}/credentials/reset/', {'last_password_reset_at': None},
                                 format='json')
        self.assertEqual(reset.status_code, 200, reset.content)
        self.assertTrue(self.listed(inv)['credentials_available'])
        data = self.client.get(self.url(inv)).json()
        self.assertEqual((data['template']['key'], data['problem']), ('STUDENT_PASSWORD_RESET', None))

        student_sets_own_password('Another-Own-Password-2026!')
        self.assertFalse(self.listed(inv)['credentials_available'])
        data = self.client.get(self.url(inv)).json()
        self.assertEqual(data['problem']['code'], 'CREDENTIALS_ACTIVATED')
        self.assertEqual(self.send(inv).json()['error'], 'CREDENTIALS_ACTIVATED')
        self.assertEqual(FakeProvider.outbox, [], 'nothing was sent without a fresh temporary password')

    def test_one_queued_and_one_sending_message_per_invitation_at_most(self):
        inv = self.invitation()
        template = InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION')
        fields = dict(invitation=inv, event=MessageEvent.MANUAL, template=template, template_version=1, requested_by=self.admin)
        InvitationMessage.objects.create(**fields)
        with self.assertRaises(IntegrityError), transaction.atomic():
            InvitationMessage.objects.create(**fields)


class TriggerTests(WhatsAppTestCase):
    def test_an_enrollment_invitation_is_queued_once_and_sent_by_the_dispatcher(self):
        self.trigger(MessageEvent.INVITATION_CREATED)
        inv = self.invitation(source='INITIAL_SALE')
        message = InvitationMessage.objects.get()
        self.assertEqual((message.event, message.status, message.requested_by, message.recipient_phone),
                         ('INVITATION_CREATED', 'PENDING', None, ALLOWED))
        self.assertEqual(message.dedupe_key, f'INVITATION_CREATED:{inv.pk}:first')
        self.assertEqual(self.listed(inv)['whatsapp']['status'], 'QUEUED')
        # The same event handled again writes nothing more.
        self.assertIsNone(whatsapp.credentials_issued(inv, MessageEvent.INVITATION_CREATED))
        self.assertEqual(InvitationMessage.objects.count(), 1)
        summary = whatsapp.run_dispatch()
        self.assertEqual(summary['outcomes'], {'SENT': 1})
        [(outgoing, _timeout)] = FakeProvider.outbox
        self.assertEqual(outgoing.variables['temporary_password'], reveal_credentials(inv))
        sent = ActivityLog.objects.get(action='invitation.whatsapp_sent')
        self.assertEqual((sent.actor, sent.context['event']), (None, 'INVITATION_CREATED'))
        self.assertTrue(ActivityLog.objects.filter(action='invitation.whatsapp_queued').exists())
        self.assertEqual(whatsapp.run_dispatch()['outcomes'], {})

    def test_nothing_is_queued_while_the_trigger_is_off_or_for_a_bulk_legacy_transition(self):
        self.invitation('EDP70011', source='INITIAL_SALE')
        self.trigger(MessageEvent.INVITATION_CREATED)
        self.invitation('EDP70012')  # issue_existing_student: LEGACY_STUDENT_TRANSITION
        self.invitation('EDP70013', source='LEGACY_PREFILL')
        self.assertEqual(InvitationMessage.objects.count(), 0)

    def test_a_trigger_switched_off_before_its_message_went_cancels_it(self):
        self.trigger(MessageEvent.INVITATION_CREATED)
        inv = self.invitation(source='INITIAL_SALE')
        self.trigger(MessageEvent.INVITATION_CREATED, on=False)
        whatsapp.run_dispatch()
        message = InvitationMessage.objects.get()
        self.assertEqual((message.status, message.cancel_reason), ('CANCELLED', 'TRIGGER_OFF'))
        self.assertEqual((FakeProvider.outbox, self.listed(inv)['whatsapp']['status']), ([], 'NOT_SENT'))

    def test_new_credentials_replace_the_queued_message_and_queue_their_own(self):
        self.trigger(MessageEvent.INVITATION_CREATED)
        self.trigger(MessageEvent.CREDENTIALS_REGENERATED)
        inv = self.invitation(source='INITIAL_SALE')
        new = self.regenerate(inv)
        first, second = InvitationMessage.objects.order_by('created_at')
        self.assertEqual((first.status, first.cancel_reason), ('CANCELLED', 'SUPERSEDED'))
        self.assertEqual((second.event, second.status, second.credentials_issued_at), ('CREDENTIALS_REGENERATED', 'PENDING',
                                                                                     inv.password_reset_at))
        whatsapp.run_dispatch()
        [(outgoing, _timeout)] = FakeProvider.outbox
        self.assertEqual((outgoing.variables['temporary_password'], outgoing.template_key), (new, 'STUDENT_INVITATION'))

    def test_a_password_reset_sends_the_reset_template(self):
        self.trigger(MessageEvent.PASSWORD_RESET)
        inv = self.invitation()
        self.activate(inv)
        self.client.post(f'/api/invitations/{inv.pk}/credentials/reset/', {'last_password_reset_at': None}, format='json')
        message = InvitationMessage.objects.get()
        self.assertEqual((message.event, message.template_id), ('PASSWORD_RESET', 'STUDENT_PASSWORD_RESET'))
        self.assertEqual(whatsapp.run_dispatch()['outcomes'], {'SENT': 1})

    def test_while_sending_is_off_the_message_waits_and_an_activation_cancels_it(self):
        self.trigger(MessageEvent.INVITATION_CREATED)
        with override_settings(COMMUNICATIONS_SENDING_ENABLED=False):
            inv = self.invitation(source='INITIAL_SALE')
            summary = whatsapp.run_dispatch()
            self.assertEqual((summary['held_back'], summary['outcomes']), ('SENDING_DISABLED', {}))
            self.assertEqual(self.listed(inv)['whatsapp']['queued_count'], 1)
            self.activate(inv)
            self.assertEqual(whatsapp.run_dispatch()['cancelled'], 1)
        message = InvitationMessage.objects.get()
        self.assertEqual((message.status, message.cancel_reason), ('CANCELLED', 'ACTIVATED'))
        self.assertEqual(FakeProvider.outbox, [])

    def test_a_trigger_failure_never_stops_the_credentials(self):
        self.trigger(MessageEvent.INVITATION_CREATED)
        with mock.patch('invitations.whatsapp._credentials_issued', side_effect=RuntimeError('boom')):
            inv = self.invitation(source='INITIAL_SALE')
        self.assertEqual((inv.status, InvitationMessage.objects.count()), ('PENDING', 0))
        self.assertTrue(reveal_credentials(inv))

    def test_a_stuck_send_is_recovered_as_unknown(self):
        inv = self.invitation()
        template = InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION')
        claimed = timezone.now() - timedelta(minutes=10)
        message = InvitationMessage.objects.create(invitation=inv, event=MessageEvent.MANUAL, template=template,
                                                   template_version=1, requested_by=self.admin,
                                                   status=InvitationMessageStatus.SENDING, claimed_at=claimed)
        self.assertEqual(whatsapp.run_dispatch()['recovered'], 1)
        message.refresh_from_db()
        self.assertEqual((message.status, message.failure_code, message.claimed_at, message.attempt_count),
                         ('FAILED', 'OUTCOME_UNKNOWN', None, 1))
        self.assertEqual(self.send(inv).json()['error'], 'OUTCOME_UNKNOWN')


class ProviderMappingTests(WhatsAppTestCase):
    def outgoing(self, password=PASSWORD):
        template = InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION')
        values = {'student_name': 'Aarav Menon', 'student_code': 'EDP70001', 'username': 'edp70001',
                  'temporary_password': password, 'learn_url': 'https://learn.example.test'}
        return OutgoingMessage(message_id='m-1', to='971501234567', text='', template_key=template.key, variables=values,
                               body=template.body, template_version=1, verbatim=whatsapp.VERBATIM)

    @override_settings(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={'STUDENT_INVITATION': 'learn_invitation'},
                       COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE='en')
    def test_interakt_gets_its_template_name_and_the_values_in_order_with_the_password_as_issued(self):
        payload = interakt.send_payload(self.outgoing())
        self.assertEqual(payload['template']['name'], 'learn_invitation')  # The environment may override the name.
        self.assertEqual(payload['template']['bodyValues'], ['edp70001', PASSWORD, 'https://learn.example.test'])
        with self.assertRaises(meta_templates.TemplateMappingError):
            interakt.send_payload(self.outgoing(password='has a space'))

    def test_booking_values_are_still_cleaned_as_before(self):
        self.assertEqual(meta_templates.parameter_value('x', '{{x}}', {'x': 'a_b'}), 'aˍb')

    @override_settings(COMMUNICATIONS_WHATSAPP_PROVIDER='interakt', COMMUNICATIONS_INTERAKT_API_KEY='k' * 32,
                       COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={key: f'name_{key.lower()}' for key in interakt.AUTOMATED_TEMPLATE_KEYS})
    def test_without_an_approved_interakt_name_the_preview_says_which_setting_to_set(self):
        inv = self.invitation()
        problem = self.client.get(self.url(inv)).json()['problem']
        self.assertEqual(problem['code'], 'TEMPLATE_NOT_APPROVED')
        self.assertIn('COMMUNICATIONS_INTERAKT_TEMPLATE_STUDENT_INVITATION', problem['message'])


# The two templates as created in Interakt, word for word.
INTERAKT_TEXT = {
    'student_invitation': """🎉 *Welcome to Eduport Plus – One-on-One Tuition!*

We’re excited to have you on board! Your personalised learning journey starts here.

Your Eduport Plus student account has been created successfully. Please find your login details below:

🔐 *Your Login Credentials*

👤 Username: {{1}}
🔑 Password: {{2}}

🌐 *Login Here:* {{3}}

You can access your learning resources and other academic materials through your student portal.

If you need any assistance logging in, please contact your mentor.

Wishing you a successful learning journey!

*Eduport Plus*
*We Make Your Child MathPro!* 📚""",
    'student_password_reset': """🎉 *Eduport Plus – Password Reset*

Hi {{1}},

Your Eduport Plus student account password has been reset successfully.

Please find your updated login credentials below:

🔐 *Your Updated Login Credentials*

👤 Username: {{2}}
🔑 Temporary Password: {{3}}

🌐 *Login Here:* {{4}}

Please log in using your updated credentials and change your temporary password when prompted.

You can continue accessing your learning resources and academic materials through your student portal.

If you need any assistance logging in, please contact your mentor.

Wishing you a successful learning journey!

*Eduport Plus*
*We Make Your Child MathPro!* 📚""",
}
LEARN_URL = 'https://learn.eduport.example/login'
RESET_PASSWORD = 'Zy_xw-VU_ts-RQ_po-NM_lk-JI_hg-FE'
# Interakt as configured: the Learn templates keep the names config/settings.py gives them, the six booking
# templates need names of their own for sending to open at all (interakt.configuration_problems).
INTERAKT = dict(
    COMMUNICATIONS_WHATSAPP_PROVIDER='interakt', COMMUNICATIONS_INTERAKT_API_KEY='interakt-test-secret-' + 'x' * 24,
    COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE='en', LEARN_URL=LEARN_URL,
    COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={
        **settings.COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES,
        **{key: f'test_{key.lower()}' for key in interakt.AUTOMATED_TEMPLATE_KEYS},
    },
)


class InteraktLoginTemplateTests(WhatsAppTestCase):
    """The login details through Interakt: the approved names, the wording, and each value in its place."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch('communications.providers.interakt.requests.post',
                             return_value=Answer(201, {'result': True, 'id': 'interakt-message-1'}))
        self.post = patcher.start()
        self.addCleanup(patcher.stop)

    def payload(self):
        [call] = self.post.call_args_list
        return call.kwargs['json']

    def test_the_two_templates_are_named_for_interakt_as_approved(self):
        self.assertEqual(
            {key: settings.COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES[key] for key in ('STUDENT_INVITATION', 'STUDENT_PASSWORD_RESET')},
            {'STUDENT_INVITATION': 'student_invitation', 'STUDENT_PASSWORD_RESET': 'student_password_reset'})

    def test_the_seeded_wording_is_the_interakt_template_and_numbers_the_values_in_its_order(self):
        expected = {
            'STUDENT_INVITATION': ('student_invitation', ('username', 'temporary_password', 'learn_url')),
            'STUDENT_PASSWORD_RESET': ('student_password_reset',
                                       ('student_name', 'username', 'temporary_password', 'learn_url')),
        }
        for key, (name, parameters) in expected.items():
            with self.subTest(key):
                template = InvitationMessageTemplate.objects.get(pk=key)
                self.assertEqual((template.version, template.provider_refs), (1, {}))
                ref = interakt.template_ref(OutgoingMessage(message_id='m', to='0', text='', template_key=key,
                                                            body=template.body, template_version=1))
                self.assertEqual((ref.name, ref.language, ref.parameters), (name, 'en', parameters))
                self.assertEqual(meta_templates.approved_text(template.body, ref), INTERAKT_TEXT[name])
                self.assertEqual(whatsapp.template_problems(template.body), [])

    @override_settings(**INTERAKT)
    def test_an_invitation_sends_username_password_and_learn_url(self):
        with mock.patch('invitations.credentials.secrets.token_urlsafe', return_value=PASSWORD):
            inv = self.invitation()
        with self.assertLogs(level='DEBUG') as logs:
            response = self.send(inv, template_version=1)
        self.assertEqual((response.status_code, response.json()['outcome']), (200, 'SENT'), response.content)
        message = InvitationMessage.objects.get()
        self.assertEqual(self.payload(), {
            'fullPhoneNumber': '971501234567', 'callbackData': str(message.pk), 'type': 'Template',
            'template': {'name': 'student_invitation', 'languageCode': 'en',
                         'bodyValues': [inv.account.username, PASSWORD, LEARN_URL]},
        })
        self.assertEqual((message.provider, message.provider_message_id), ('interakt', 'interakt-message-1'))
        self.assertNotIn(PASSWORD, '\n'.join(logs.output))
        self.assert_no_password_anywhere(PASSWORD, response)

    @override_settings(**INTERAKT)
    def test_a_password_reset_sends_the_student_name_username_new_password_and_learn_url(self):
        inv = self.invitation(name='Aarav Menon')
        # The name is the student record's, not the Learn account's.
        Student.objects.filter(pk=inv.student_id).update(full_name='Diya Rahman')
        User.objects.filter(pk=inv.account_id).update(full_name='Account Holder')
        self.activate(inv)
        with mock.patch('invitations.credentials.secrets.token_urlsafe', return_value=RESET_PASSWORD):
            reset = self.client.post(f'/api/invitations/{inv.pk}/credentials/reset/', {'last_password_reset_at': None},
                                     format='json')
        self.assertEqual(reset.status_code, 200, reset.content)
        inv.refresh_from_db()
        self.assertEqual(reveal_credentials(inv), RESET_PASSWORD)
        with self.assertLogs(level='DEBUG') as logs:
            response = self.send(inv)
        self.assertEqual(response.json()['outcome'], 'SENT', response.content)
        self.assertEqual(self.payload()['template'], {
            'name': 'student_password_reset', 'languageCode': 'en',
            'bodyValues': ['Diya Rahman', inv.account.username, RESET_PASSWORD, LEARN_URL],
        })
        self.assertNotIn(RESET_PASSWORD, '\n'.join(logs.output))
        self.assert_no_password_anywhere(RESET_PASSWORD, response)

    @override_settings(**INTERAKT)
    def test_an_activated_students_reset_send_reset_again_and_own_password_lifecycle(self):
        """
        The Hub's Activated-student cycle, end to end: a reset password goes with the password-reset template and its
        own values; once sent the row reads SENT and the same password needs an explicit resend; another reset issues
        a new password, sendable again; the student setting their own password ends it. The student stays Activated.
        """
        self.post.side_effect = lambda *args, **kwargs: Answer(201, {'result': True, 'id': f'interakt-{self.post.call_count}'})
        inv = self.invitation(name='Aarav Menon')
        first, second = RESET_PASSWORD, 'Qa_1b-Rc_2d-Se_3f-Tg_4h-Ui_5j-Vk'

        def sets_own_password(current, new):
            student = APIClient()
            student.force_login(User.objects.get(pk=inv.account_id))
            response = student.post('/api/auth/change-password/', {'current_password': current, 'new_password': new},
                                    format='json')
            self.assertEqual(response.status_code, 200, response.content)
            inv.refresh_from_db()

        def reset(password):
            inv.refresh_from_db()
            seen = inv.password_reset_at.isoformat() if inv.password_reset_at else None
            with mock.patch('invitations.credentials.secrets.token_urlsafe', return_value=password):
                response = self.client.post(f'/api/invitations/{inv.pk}/credentials/reset/', {'last_password_reset_at': seen},
                                            format='json')
            self.assertEqual(response.status_code, 200, response.content)
            inv.refresh_from_db()

        def row():
            listed = self.listed(inv)
            return listed['status'], listed['student_status'], listed['credentials_available'], listed['whatsapp']['status']

        def sent_values():
            return self.post.call_args_list[-1].kwargs['json']['template']

        # The student's first sign-in: Activated on their own password, nothing to send.
        inv.refresh_from_db()
        sets_own_password(reveal_credentials(inv), 'Own-Student-Password-2026!')
        self.assertEqual(row(), ('ACCEPTED', 'activated', False, 'NOT_SENT'))
        self.assertEqual(self.client.get(self.url(inv)).json()['problem']['code'], 'CREDENTIALS_ACTIVATED')

        for password in (first, second):
            with self.subTest(password=password):
                reset(password)
                self.assertEqual(reveal_credentials(inv), password)
                self.assertTrue(User.objects.get(pk=inv.account_id).check_password(password))
                self.assertEqual(row(), ('ACCEPTED', 'activated', True, 'NOT_SENT'), 'sendable: a new password, not sent yet')
                preview = self.client.get(self.url(inv)).json()
                self.assertEqual((preview['event'], preview['template']['key'], preview['problem'], preview['duplicate']),
                                 ('PASSWORD_RESET', 'STUDENT_PASSWORD_RESET', None, None))
                self.assertIn(f'Temporary Password: {whatsapp.PASSWORD_MASK}', preview['preview'])
                self.assertNotIn('Welcome to Eduport Plus', preview['preview'], 'never the invitation template')
                sent = self.send(inv, template_version=preview['template']['version'])
                self.assertEqual(sent.json()['outcome'], 'SENT', sent.content)
                self.assertEqual(sent_values(), {'name': 'student_password_reset', 'languageCode': 'en',
                                                 'bodyValues': ['Aarav Menon', inv.account.username, password, LEARN_URL]})
                self.assertEqual(row(), ('ACCEPTED', 'activated', True, 'SENT'), 'shared; the reset still waits for the student')
                self.assertEqual(self.send(inv).json()['error'], 'ALREADY_SENT', 'the same password is not sent twice by accident')
        self.assertFalse(User.objects.get(pk=inv.account_id).check_password(first), 'the second reset replaced the first password')

        # The student signs in with the newest password and sets their own: nothing left to send; still Activated.
        sets_own_password(second, 'Another-Own-Password-2026!')
        self.assertEqual(row()[:3], ('ACCEPTED', 'activated', False))
        self.assertEqual(Student.objects.get(pk=inv.student_id).status, 'ACTIVATED')
        self.assertEqual(self.send(inv, resend=True).json()['error'], 'CREDENTIALS_ACTIVATED')
        self.assertEqual(self.post.call_count, 2, 'one Interakt send per reset')
        self.assert_no_password_anywhere(first, self.client.get('/api/invitations/'))
        self.assert_no_password_anywhere(second, self.client.get(self.url(inv)))

    @override_settings(**INTERAKT)
    def test_the_sending_switch_and_the_allow_list_still_hold_every_send_back(self):
        inv = self.invitation()
        with override_settings(COMMUNICATIONS_SENDING_ENABLED=False):
            self.assertEqual(self.send(inv).json()['error'], 'SENDING_DISABLED')
        outsider = self.invitation('EDP70021', mobile='+919876543210')
        self.assertEqual(self.send(outsider).json()['error'], 'RECIPIENT_NOT_ALLOWED')
        self.assertFalse(self.post.called)
        self.assertEqual(InvitationMessage.objects.count(), 0)
        self.assertFalse(InvitationMessageTrigger.objects.filter(auto_send=True).exists())


class InteraktWordingMigrationTests(WhatsAppTestCase):
    def setUp(self):
        super().setUp()
        self.migration = import_module('invitations.migrations.0007_interakt_login_templates')

    def test_the_migration_carries_the_seeded_wording(self):
        self.assertEqual(self.migration.INTERAKT_WORDING, {key: body for key, (_name, body) in whatsapp.DEFAULT_TEMPLATES.items()})

    def test_only_the_first_seeded_wording_moves_and_the_version_and_provider_names_stay(self):
        first = self.migration.FIRST_WORDING
        InvitationMessageTemplate.objects.filter(pk='STUDENT_INVITATION').update(
            body=first['STUDENT_INVITATION'], provider_refs={'interakt': {'name': 'kept'}})
        edited = 'Hi {{student_name}}, edited by an administrator: {{username}} {{temporary_password}} at {{learn_url}}.'
        InvitationMessageTemplate.objects.filter(pk='STUDENT_PASSWORD_RESET').update(body=edited, version=2)
        self.migration.to_interakt_wording(django_apps, None)
        invitation = InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION')
        self.assertEqual((invitation.body, invitation.version, invitation.provider_refs),
                         (self.migration.INTERAKT_WORDING['STUDENT_INVITATION'], 1, {'interakt': {'name': 'kept'}}))
        self.assertEqual(InvitationMessageTemplate.objects.get(pk='STUDENT_PASSWORD_RESET').body, edited)
        self.migration.to_first_wording(django_apps, None)
        self.assertEqual(InvitationMessageTemplate.objects.get(pk='STUDENT_INVITATION').body, first['STUDENT_INVITATION'])
        self.assertFalse(InvitationMessageTrigger.objects.filter(auto_send=True).exists())
