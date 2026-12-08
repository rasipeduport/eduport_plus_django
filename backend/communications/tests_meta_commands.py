"""
The operator commands -- whatsapp_check, whatsapp_templates, communication_messages
-- and the Meta calls behind them (communications.meta_ops). Every call to Meta
is a mock that answers by URL and records what it was asked: nothing reaches
Meta, and nothing here ever sends a parent a message.
"""
import json
from datetime import timedelta
from io import StringIO
from unittest import mock

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from activity.models import ActivityLog
from bookings.booking_service import cancel_booking
from bookings.models import BookingType, CancelReason
from bookings.scheduling import indian_today
from bookings.tests_booking import account

from . import tasks
from .management.commands import communication_messages as requeue
from .models import (
    OUTCOME_UNKNOWN,
    Message,
    MessageAttempt,
    MessageStatus,
    MessageStatusEvent,
    MessageTemplate,
    MessageTemplateVersion,
)
from .providers import meta_api
from .sending import INVALID_RECIPIENT, MAX_ATTEMPTS, SendOutcome, send_message
from .services import request_confirmation
from .tests_meta import (
    ACCESS_TOKEN,
    CONFIGURED,
    PHONE_NUMBER_ID,
    THROUGH_META,
    WABA_ID,
    Answer,
    FlowTestCase,
    accepted,
    refused,
)
from .tests_planning import CommunicationTestCase
from .tests_providers import CLOSED

GRAPH = 'https://graph.facebook.com/v25.0/'
# In the order the commands list them: by key.
SIX = sorted(['demo_acknowledgement', 'demo_confirmed', 'demo_after_activity',
              'diagnostic_acknowledgement', 'diagnostic_confirmed', 'diagnostic_after_activity'])
MANUAL = ['demo_confirmation_request', 'diagnostic_confirmation_request']


class MetaDouble:
    """Meta as the commands see it: answers by method and path, remembers every call."""

    def __init__(self, number=None, templates=(), created=None):
        self.calls = []
        self.number = number if number is not None else {
            'id': PHONE_NUMBER_ID, 'display_phone_number': '+91 98765 43210', 'verified_name': 'Eduport Plus',
            'quality_rating': 'GREEN', 'code_verification_status': 'VERIFIED',
        }
        self.templates = list(templates)
        self.created = created

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        assert kwargs['headers'] == {'Authorization': f'Bearer {ACCESS_TOKEN}'}
        path = url.removeprefix(GRAPH)
        if method == 'GET' and path == PHONE_NUMBER_ID:
            return Answer(200, self.number) if not isinstance(self.number, Answer) else self.number
        if method == 'GET' and path == f'{WABA_ID}/message_templates':
            return Answer(200, {'data': self.templates, 'paging': {'cursors': {'after': 'x'}}})
        if method == 'POST' and path == f'{WABA_ID}/message_templates':
            return self.created(kwargs['json']) if callable(self.created) else Answer(200, {'id': '1', 'status': 'PENDING'})
        raise AssertionError(f'unexpected call {method} {url}')


def template(name, status='APPROVED', language='en'):
    return {'name': name, 'language': language, 'status': status, 'category': 'UTILITY'}


def run(command, *args, **options):
    out = StringIO()
    try:
        call_command(command, *args, stdout=out, stderr=out, **options)
    except CommandError as exc:
        return out.getvalue(), str(exc)
    return out.getvalue(), None


class CommandTestCase(CommunicationTestCase):
    @staticmethod
    def break_demo_confirmed():
        """A new version of one template whose Meta settings leave placeholders out (versions are append-only)."""
        row = MessageTemplate.objects.get(key='DEMO_CONFIRMED').current_version()
        MessageTemplateVersion.objects.create(
            template=row.template, version=row.version + 1, body=row.body,
            provider_refs={'meta': {'parameters': ['bde_name']}})

    def meta(self, double):
        patcher = mock.patch('communications.providers.meta_api.requests.request', side_effect=double)
        self.request = patcher.start()
        self.addCleanup(patcher.stop)
        return double


@override_settings(**CLOSED)
class ShippedSettingsTests(CommandTestCase):
    def test_check_with_the_shipped_settings_is_ready_and_calls_nobody(self):
        self.meta(MetaDouble())
        out, error = run('whatsapp_check')
        self.assertIsNone(error)
        self.assertIn('Ready.', out)
        self.assertIn('closed (Sending is switched off)', out)
        self.request.assert_not_called()


@override_settings(**THROUGH_META)
class CheckTests(CommandTestCase):
    def test_a_complete_configuration_is_verified_against_meta(self):
        double = self.meta(MetaDouble(templates=[template(name) for name in SIX]))
        out, error = run('whatsapp_check')
        self.assertIsNone(error, out)
        self.assertIn('Ready.', out)
        self.assertIn('gate ................ open', out)
        self.assertIn('+91 98765 43210 (Eduport Plus), quality GREEN, verification VERIFIED', out)
        for name in SIX:
            self.assertIn(f'{name} [en] ..... APPROVED', out)
        for name in MANUAL:
            self.assertNotIn(name, out)
        self.assertEqual([(method, url.removeprefix(GRAPH)) for method, url, _ in double.calls],
                         [('GET', PHONE_NUMBER_ID), ('GET', f'{WABA_ID}/message_templates')])
        self.assertNotIn(ACCESS_TOKEN, out)

    def test_paused_manual_templates_do_not_block_readiness(self):
        self.meta(MetaDouble(templates=[template(name) for name in SIX] +
                            [template(name, 'PAUSED') for name in MANUAL]))
        out, error = run('whatsapp_check')
        self.assertIsNone(error, out)
        self.assertIn('Ready.', out)
        self.assertNotIn('PAUSED', out)

    def test_a_missing_local_automated_template_blocks_readiness(self):
        self.meta(MetaDouble(templates=[template(name) for name in SIX]))
        with mock.patch.object(MessageTemplate.objects, 'in_bulk', return_value={}):
            out, error = run('whatsapp_check')
        self.assertIn('No local template version', out)
        for name in SIX:
            self.assertIn(f'template {name.upper()} cannot be mapped', error)

    def test_offline_makes_no_call(self):
        self.meta(MetaDouble())
        out, error = run('whatsapp_check', offline=True)
        self.assertIsNone(error)
        self.assertNotIn('Meta (read-only calls)', out)
        self.request.assert_not_called()

    def test_offline_diagnostics_do_not_echo_invalid_config_values(self):
        self.meta(MetaDouble())
        private = 'SYNTHETIC_READINESS_SECRET'
        with override_settings(COMMUNICATIONS_META_WABA_ID=private, COMMUNICATIONS_META_PHONE_NUMBER_ID=private,
                               COMMUNICATIONS_META_API_VERSION=private, COMMUNICATIONS_META_TEMPLATE_LANGUAGE=private,
                               COMMUNICATIONS_META_PARAMETER_FORMAT=private, COMMUNICATIONS_PROVIDER_TIMEOUT=private):
            out, error = run('whatsapp_check', offline=True)
        self.assertNotIn(private, out + error)
        self.assertIn('COMMUNICATIONS_META_API_VERSION', out)
        self.request.assert_not_called()

    def test_a_template_not_approved_blocks_readiness_while_sending_is_on(self):
        self.meta(MetaDouble(templates=[template('demo_acknowledgement'), template('demo_confirmed', 'PAUSED')]))
        out, error = run('whatsapp_check')
        self.assertIn('demo_confirmed [en] ..... PAUSED', out)
        self.assertIn('demo_after_activity [en] ..... NOT SUBMITTED', out)
        self.assertIn('Not ready:', error)
        self.assertIn('template demo_confirmed is PAUSED', error)
        self.assertIn('template demo_after_activity is not submitted', error)

    def test_a_template_in_another_language_does_not_count(self):
        self.meta(MetaDouble(templates=[template(name, language='en_GB') for name in SIX]))
        out, error = run('whatsapp_check')
        self.assertIn('demo_acknowledgement [en] ..... NOT SUBMITTED', out)
        self.assertIn('Not ready:', error)

    def test_metas_refusal_of_the_token_is_reported_without_the_token(self):
        self.meta(MetaDouble(number=refused(190, 401, message=f'Invalid OAuth access token {ACCESS_TOKEN}')))
        out, error = run('whatsapp_check')
        self.assertIn('Meta did not accept the access token', error)
        self.assertIn('code 190', out)
        self.assertNotIn(ACCESS_TOKEN, out + error)

    def test_a_connection_that_fails_is_reported_not_raised(self):
        self.meta(requests.exceptions.ReadTimeout())
        out, error = run('whatsapp_check')
        self.assertIn('The call to Meta failed', out)
        self.assertIn('Not ready:', error)

    def test_incomplete_settings_are_named_and_not_ready(self):
        self.meta(MetaDouble())
        with override_settings(COMMUNICATIONS_META_ACCESS_TOKEN='', COMMUNICATIONS_META_PHONE_NUMBER_ID=''):
            out, error = run('whatsapp_check')
        self.assertIn('COMMUNICATIONS_META_ACCESS_TOKEN is not set', out)
        self.assertIn('COMMUNICATIONS_META_PHONE_NUMBER_ID is not set', out)
        self.assertIn('Not ready:', error)
        self.request.assert_not_called()

    def test_missing_credentials_are_not_ready_even_while_sending_is_still_off(self):
        self.meta(MetaDouble())
        with override_settings(COMMUNICATIONS_SENDING_ENABLED=False, COMMUNICATIONS_META_ACCESS_TOKEN=''):
            out, error = run('whatsapp_check')
        self.assertIn('COMMUNICATIONS_META_ACCESS_TOKEN is not set', out)
        self.assertNotIn('Ready.', out)
        self.assertIn('Not ready:', error)
        self.request.assert_not_called()

    def test_a_template_whose_meta_settings_cannot_be_mapped_is_named_and_the_rest_still_listed(self):
        self.meta(MetaDouble(templates=[template(name) for name in SIX]))
        self.break_demo_confirmed()
        out, error = run('whatsapp_check')
        self.assertIn('DEMO_CONFIRMED ..... cannot be mapped: Placeholders the parameters leave out', out)
        self.assertIn('diagnostic_confirmed [en] ..... APPROVED', out)
        self.assertIn('template DEMO_CONFIRMED cannot be mapped', error)

    def test_a_missing_waba_id_blocks_online_readiness_with_sending_still_available(self):
        double = self.meta(MetaDouble())
        with override_settings(COMMUNICATIONS_META_WABA_ID=''):
            out, error = run('whatsapp_check')
        self.assertIn('COMMUNICATIONS_META_WABA_ID is required to check template approvals online', error)
        self.assertIn('gate ................ open', out)
        self.assertIn('templates ........... not checked', out)
        self.assertEqual([url.removeprefix(GRAPH) for _method, url, _kw in double.calls], [PHONE_NUMBER_ID])

    def test_sending_on_with_nobody_allowed_is_warned_about(self):
        self.meta(MetaDouble(templates=[template(name) for name in SIX]))
        with override_settings(COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False, COMMUNICATIONS_RECIPIENT_ALLOWLIST=[]):
            out, _error = run('whatsapp_check')
        self.assertIn('allow-list is empty', out)

    def test_the_messages_backlog_is_shown(self):
        self.meta(MetaDouble(templates=[template(name) for name in SIX]))
        self.book()
        out, _error = run('whatsapp_check')
        self.assertRegex(out, r'by status \.+ Pending 2')


@override_settings(**CONFIGURED)
class TemplatesCommandTests(CommandTestCase):
    def test_every_template_is_shown_as_it_will_be_submitted(self):
        out, error = run('whatsapp_templates')
        self.assertIsNone(error)
        for name in SIX:
            self.assertIn(f'Meta name ....... {name}\n', out)
        self.assertIn('parameters (named) .. demo_date, demo_time, bde_name', out)
        self.assertIn('category ........ UTILITY', out)
        self.assertNotIn('PROBLEM', out)
        self.assertIn('*Demo Confirmed!*', out)
        self.assertNotIn(' IST', out.split('DEMO_CONFIRMED')[1].split('Meta name')[0])

    def test_json_is_metas_create_template_body(self):
        out, _error = run('whatsapp_templates', json=True)
        decoder, position, bodies = json.JSONDecoder(), 0, []
        while position < len(out.strip()):
            body, end = decoder.raw_decode(out, position)
            bodies.append(body)
            position = end + len(out[end:]) - len(out[end:].lstrip())
        self.assertEqual([body['POST']['name'] for body in bodies], SIX)
        first = bodies[0]['POST']
        self.assertEqual(
            (first['language'], first['category'], first['parameter_format']), ('en', 'UTILITY', 'named'))
        self.assertEqual(first['components'][0]['example']['body_text_named_params'][0],
                         {'param_name': 'demo_date', 'example': 'Mon, 9 Nov 2026'})

    def test_positional_format_numbers_the_parameters(self):
        with override_settings(COMMUNICATIONS_META_PARAMETER_FORMAT='positional'):
            out, _error = run('whatsapp_templates')
        self.assertIn('parameters (positional)', out)
        self.assertIn('{{1}}', out)
        self.assertNotIn('{{demo_date}}', out)

    def test_template_output_does_not_echo_invalid_defaults(self):
        private = 'SYNTHETIC_TEMPLATE_SECRET'
        for key in ('COMMUNICATIONS_META_PARAMETER_FORMAT', 'COMMUNICATIONS_META_TEMPLATE_LANGUAGE'):
            with self.subTest(setting=key), override_settings(**{key: private}):
                out, error = run('whatsapp_templates', json=True)
                self.assertIsNone(error)
                self.assertNotIn(private, out)
                self.assertNotIn('"POST"', out)

    def test_a_template_edited_in_the_database_is_what_is_shown(self):
        template_row = MessageTemplate.objects.get(key='DEMO_ACKNOWLEDGEMENT')
        MessageTemplateVersion.objects.create(template=template_row, version=2, body='Hi, class on {{demo_date}} with {{bde_name}}. Bye')
        out, _error = run('whatsapp_templates')
        self.assertIn('Meta name ....... demo_acknowledgement_v2', out)
        self.assertIn('Hi, class on {{demo_date}} with {{bde_name}}. Bye', out)

    def test_a_broken_override_does_not_stop_the_listing_or_the_submission_of_the_others(self):
        self.break_demo_confirmed()
        out, error = run('whatsapp_templates')
        self.assertIsNone(error)
        self.assertIn('DEMO_CONFIRMED (version 2): Placeholders the parameters leave out', out)
        self.assertIn('Meta name ....... diagnostic_confirmed', out)
        double = self.meta(MetaDouble())
        out, error = run('whatsapp_templates', submit=True)
        self.assertIn('DEMO_CONFIRMED: not submitted -- Placeholders the parameters leave out', out)
        self.assertEqual(error, '1 template(s) were not submitted.')
        self.assertEqual(len([1 for method, _u, _k in double.calls if method == 'POST']), 5)

    def test_status_asks_meta_and_changes_nothing(self):
        double = self.meta(MetaDouble(templates=[template('demo_acknowledgement'), template('demo_confirmed', 'PENDING')]))
        out, error = run('whatsapp_templates', status=True)
        self.assertIsNone(error)
        self.assertIn('demo_acknowledgement [en]: APPROVED', out)
        self.assertIn('demo_confirmed [en]: PENDING', out)
        self.assertIn('demo_after_activity [en]: not submitted', out)
        self.assertEqual({method for method, _url, _kw in double.calls}, {'GET'})

    def test_submit_creates_only_the_templates_meta_does_not_have(self):
        double = self.meta(MetaDouble(templates=[template('demo_acknowledgement', 'PENDING')]))
        out, error = run('whatsapp_templates', submit=True)
        self.assertIsNone(error, out)
        posts = [kwargs['json'] for method, _url, kwargs in double.calls if method == 'POST']
        self.assertEqual([post['name'] for post in posts], SIX[1:])
        self.assertTrue(all(post['category'] == 'UTILITY' and post['components'][0]['type'] == 'BODY' for post in posts))
        self.assertEqual(out.count('submitted, Meta says PENDING'), 5)
        self.assertIn('demo_acknowledgement [en]: PENDING', out)
        # And a second run finds nothing left to do.
        done = self.meta(MetaDouble(templates=[template(name, 'PENDING') for name in SIX]))
        _out, _error = run('whatsapp_templates', submit=True)
        self.assertEqual([method for method, _url, _kw in done.calls if method == 'POST'], [])

    def test_bulk_submit_on_an_empty_waba_creates_exactly_the_six_automated_templates(self):
        double = self.meta(MetaDouble())
        out, error = run('whatsapp_templates', submit=True)
        self.assertIsNone(error, out)
        self.assertEqual([kwargs['json']['name'] for method, _url, kwargs in double.calls if method == 'POST'], SIX)

    def test_a_template_meta_refuses_is_reported_and_the_rest_go_on(self):
        def created(payload):
            if payload['name'] == 'demo_confirmed':
                return refused(2388072, message='Message body format is incorrect')
            return Answer(200, {'id': '1', 'status': 'PENDING'})

        double = self.meta(MetaDouble(created=created))
        out, error = run('whatsapp_templates', submit=True)
        self.assertIn('demo_confirmed [en]: Meta refused the call (code 2388072)', out)
        self.assertEqual(error, '1 template(s) were not submitted.')
        self.assertEqual(len([1 for method, _u, _k in double.calls if method == 'POST']), 6)

    def test_submit_needs_credentials_and_the_account_id(self):
        self.meta(MetaDouble())
        for changes, text in ((dict(COMMUNICATIONS_META_WABA_ID=''), 'COMMUNICATIONS_META_WABA_ID is not set'),
                              (dict(COMMUNICATIONS_META_ACCESS_TOKEN=''), 'COMMUNICATIONS_META_ACCESS_TOKEN is not set')):
            with self.subTest(changes=list(changes)), override_settings(**changes):
                _out, error = run('whatsapp_templates', submit=True)
                self.assertIn(text, error)
        self.request.assert_not_called()


@override_settings(**THROUGH_META)
class RequeueTests(FlowTestCase):
    def failed(self, code='132001', **fields):
        # Still to come by the real clock, which the command judges the sending window by.
        booking = self.book(day=indian_today() + timedelta(days=2), now=timezone.now())
        ack = self.ack(booking)
        Message.objects.filter(pk=ack.pk).update(
            status=MessageStatus.FAILED, failed_at=timezone.now(), failure_code=code, failure_reason='Meta said no',
            attempt_count=4, **fields)
        return Message.objects.get(pk=ack.pk)

    def test_nothing_changes_without_apply(self):
        ack = self.failed()
        out, error = run('communication_messages', requeue_failed=True)
        self.assertIsNone(error)
        self.assertIn('[may be requeued]', out)
        self.assertIn('Dry run: would requeue 1 message(s)', out)
        self.assertEqual(Message.objects.get(pk=ack.pk).status, MessageStatus.FAILED)

    def test_failed_manual_confirmation_requests_are_never_requeued(self):
        for kind in BookingType.values:
            with self.subTest(kind=kind):
                now = timezone.now()
                booking = self.book(booking_type=kind, day=indian_today() + timedelta(days=2), now=now)
                request, _ = request_confirmation(booking, actor=self.bde, now=now)
                Message.objects.filter(pk=request.pk).update(
                    status=MessageStatus.FAILED, failed_at=now, failure_code='132001',
                )
                out, error = run('communication_messages', requeue=[str(request.pk)], requeue_failed=True, apply=True)
                self.assertIsNone(error, out)
                self.assertIn('not requeued (confirmation requests are sent by hand)', out)
                request.refresh_from_db()
                self.assertEqual(request.status, MessageStatus.FAILED)

    def test_a_refused_message_is_put_back_and_then_goes(self):
        ack = self.failed()
        out, _error = run('communication_messages', requeue_failed=True, apply=True)
        self.assertIn('Requeued 1 message(s)', out)
        again = Message.objects.get(pk=ack.pk)
        self.assertEqual((again.status, again.failure_code, again.failure_reason, again.failed_at, again.attempt_count),
                         (MessageStatus.PENDING, '', '', None, 4))
        self.program(accepted('wamid.BACK'))
        self.assertEqual(send_message(ack.pk).outcome, SendOutcome.SENT)
        self.assertEqual(Message.objects.get(pk=ack.pk).provider_message_id, 'wamid.BACK')

    def test_what_may_have_reached_the_parent_is_never_requeued(self):
        unknown = self.failed(OUTCOME_UNKNOWN)
        delivery = self.failed('131026', provider='meta', provider_message_id='wamid.DELIVERY')
        invalid = self.failed(INVALID_RECIPIENT)
        out, _error = run('communication_messages', requeue=[str(m.pk) for m in (unknown, delivery, invalid)], apply=True)
        self.assertEqual(out.count('not requeued'), 3)
        self.assertIn('unknown outcome: check WhatsApp', out)
        self.assertIn('historical provider acceptance evidence', out)
        self.assertEqual(Message.objects.filter(status=MessageStatus.FAILED).count(), 3)

    def test_a_message_whose_window_has_closed_is_not_requeued(self):
        late = self.failed(send_before=timezone.now() - timedelta(minutes=1))
        out, _error = run('communication_messages', requeue=[str(late.pk)], apply=True)
        self.assertIn('not requeued', out)
        self.assertEqual(Message.objects.get(pk=late.pk).status, MessageStatus.FAILED)

    def test_a_message_the_sender_is_holding_is_left_alone(self):
        held = self.failed(claimed_at=timezone.now())
        run('communication_messages', requeue=[str(held.pk)], apply=True)
        self.assertEqual(Message.objects.get(pk=held.pk).status, MessageStatus.FAILED)

    def test_a_requeued_message_whose_booking_was_cancelled_is_cancelled_not_sent(self):
        ack = self.failed()
        cancel_booking(ack.booking, reason_code=CancelReason.PARENT_REQUEST, actor=self.admin, now=timezone.now())
        run('communication_messages', requeue_failed=True, apply=True)
        self.assertNotEqual(send_message(ack.pk).outcome, SendOutcome.SENT)
        self.request.assert_not_called()


@override_settings(**THROUGH_META)
class RequeueNeverLoopsOrDoubleSendsTests(FlowTestCase):
    """What re-queueing may never do: loop, or send a parent the same message twice."""

    def failed(self, attempts=4):
        booking = self.book(day=indian_today() + timedelta(days=2), now=timezone.now())
        ack = self.ack(booking)
        Message.objects.filter(pk=ack.pk).update(
            status=MessageStatus.FAILED, failed_at=timezone.now(), failure_code='190', failure_reason='Token expired',
            attempt_count=attempts)
        for number in range(1, attempts + 1):   # the attempts on record, as the sender keeps them
            MessageAttempt.objects.create(
                message_id=ack.pk, number=number, channel='WHATSAPP', provider='meta', started_at=timezone.now(),
                finished_at=timezone.now(), outcome='FAILED', error_code='190', retryable=True)
        return ack

    def dispatch(self, times=6):
        for minute in range(times):
            tasks.run_dispatch(now=timezone.now() + timedelta(minutes=minute * 20))

    def test_a_requeued_message_that_is_refused_again_gets_exactly_one_more_try_and_ends_failed(self):
        ack = self.failed()
        run('communication_messages', requeue_failed=True, apply=True)
        self.request.side_effect = lambda *args, **kwargs: refused(190, 401, message='(#190) still expired')
        with self.assertLogs('communications', 'ERROR'):
            self.dispatch()
        self.assertEqual(self.request.call_count, 1)
        again = Message.objects.get(pk=ack.pk)
        self.assertEqual((again.status, again.attempt_count, again.failure_code), (MessageStatus.FAILED, 5, '190'))
        # And running the dispatcher for as long as you like makes no further call: it is Failed, not Pending.
        self.dispatch(12)
        self.assertEqual(self.request.call_count, 1)

    def test_a_message_that_failed_early_gets_only_the_tries_it_had_left(self):
        ack = self.failed(attempts=2)
        run('communication_messages', requeue_failed=True, apply=True)
        self.request.side_effect = lambda *args, **kwargs: refused(190, 401, message='(#190) still expired')
        with self.assertLogs('communications', 'ERROR'):
            self.dispatch(12)
        self.assertEqual(self.request.call_count, 2)    # attempts 3 and 4, then no more: 4 in all, never more
        self.assertEqual(Message.objects.get(pk=ack.pk).attempt_count, 4)

    def test_a_requeued_message_is_sent_once_however_often_the_dispatcher_and_the_command_run(self):
        ack = self.failed()
        self.program(accepted('wamid.ONCE'))
        out, _error = run('communication_messages', requeue_failed=True, apply=True)
        self.assertIn('Requeued 1', out)
        self.dispatch()
        for _again in range(3):
            out, _error = run('communication_messages', requeue_failed=True, apply=True)
            self.assertNotIn('Requeued', out)         # it is Sent now: nothing left to put back
            self.dispatch(3)
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(Message.objects.get(pk=ack.pk).provider_message_id, 'wamid.ONCE')

    def test_two_runs_of_the_command_at_once_put_it_back_once(self):
        ack = self.failed()
        first, _ = run('communication_messages', requeue_failed=True, apply=True)
        second, _ = run('communication_messages', requeue=[str(ack.pk)], apply=True)
        self.assertIn('Requeued 1', first)
        self.assertIn('not requeued', second)
        self.assertEqual(Message.objects.filter(status=MessageStatus.PENDING).count(), 1)


def make_attempts(message, count, outcome='FAILED', first=1):
    """``count`` tries on record for ``message``, numbered from ``first``, as the sender keeps them."""
    for number in range(first, first + count):
        MessageAttempt.objects.create(
            message_id=message.pk, number=number, channel='WHATSAPP', provider='meta', started_at=timezone.now(),
            finished_at=timezone.now(), outcome=outcome, error_code='190' if outcome == 'FAILED' else '', retryable=True)


@override_settings(**THROUGH_META)
class RequeueEligibilityTests(FlowTestCase):
    """Which failed messages may be put back: only those confirmed not accepted by Meta, whose failure a retry can change."""

    def setUp(self):
        super().setUp()
        booking = self.book(day=indian_today() + timedelta(days=2), now=timezone.now())
        self.message = self.ack(booking)
        Message.objects.filter(pk=self.message.pk).update(
            status=MessageStatus.FAILED, failed_at=timezone.now(), failure_code='190', failure_reason='Token expired',
            attempt_count=1)
        make_attempts(self.message, 1)

    def verdict(self, **fields):
        if fields:
            Message.objects.filter(pk=self.message.pk).update(**fields)
        return requeue.verdict(Message.objects.get(pk=self.message.pk))

    def test_every_failure_a_retry_can_mend_is_eligible(self):
        mendable = (set(meta_api.TRANSIENT) | set(meta_api.OPERATOR)
                    | {'NETWORK_ERROR', 'NOT_CONFIGURED', 'TEMPLATE_MAPPING', 'HTTP_429', 'CREDENTIALS_REJECTED'})
        self.assertGreater(len(mendable), 100)          # Meta's temporary codes, the 200-299 range, and the rest
        for code in sorted(mendable):
            self.assertEqual(self.verdict(failure_code=code), requeue.Verdict.ELIGIBLE, code)
        self.assertEqual(requeue.RETRYABLE_CODES, frozenset(mendable))

    def test_every_failure_where_meta_refused_the_message_itself_is_not(self):
        permanent = {
            '131026': 'not a WhatsApp number / undeliverable', '131047': 'outside the 24-hour window', '131021': 'to itself',
            '131008': 'parameter missing', '131009': 'parameter invalid', '131051': 'unsupported type',
            '130472': 'held back as an experiment', '132000': 'parameter count', '132005': 'translated text too long',
            '132007': 'policy violation', '132012': 'parameter format', '132016': 'template disabled for good',
            '130403': 'the parent blocked us -- Meta says do not retry', '131050': 'the parent opted out -- Meta says do not retry',
            '131063': 'marketing templates disabled', '130497': 'country restriction', '135000': 'unknown parameters error',
            '99999': 'a code nobody has heard of', 'META_ERROR': 'an error object with no code',
            'HTTP_400': '', 'HTTP_401': '', 'HTTP_403': '', 'HTTP_404': '', 'HTTP_410': '',
        }
        for code, why in permanent.items():
            self.assertEqual(self.verdict(failure_code=code), requeue.Verdict.REFUSED_FOR_GOOD, f'{code} {why}')

    def test_eligibility_is_exactly_what_the_sender_itself_would_retry(self):
        """One table decides: a numeric code is eligible when the sender's own classification retries it."""
        for code in [*sorted(meta_api.TRANSIENT), *sorted(meta_api.OPERATOR), '131026', '132000', '130403', '131050', '99999']:
            sender_retries, _operator = meta_api.classify(code)
            self.assertEqual(code in requeue.RETRYABLE_CODES, sender_retries, code)

    def test_a_message_whose_outcome_is_uncertain_is_never_eligible(self):
        self.assertEqual(self.verdict(failure_code=requeue.OUTCOME_UNKNOWN), requeue.Verdict.UNKNOWN_OUTCOME)
        # Whatever else it says, a trace of Meta having it rules it out -- from each independent source.
        self.assertEqual(self.verdict(failure_code='190', provider='meta', provider_message_id='wamid.X'), requeue.Verdict.META_HAS_IT)
        Message.objects.filter(pk=self.message.pk).update(provider='', provider_message_id='')
        for field in ('queued_at', 'sent_at', 'delivered_at', 'read_at'):
            self.assertEqual(self.verdict(**{field: timezone.now()}), requeue.Verdict.META_HAS_IT, field)
            Message.objects.filter(pk=self.message.pk).update(**{field: None})
        self.assertEqual(self.verdict(), requeue.Verdict.ELIGIBLE, 'and clean again')
        MessageStatusEvent.objects.create(message_id=self.message.pk, provider='meta', status='SENT', dedupe_key='meta:one')
        self.assertEqual(self.verdict(), requeue.Verdict.META_HAS_IT, 'a status Meta reported')

    def test_a_refusal_with_an_unknown_or_accepted_try_in_its_history_is_never_eligible(self):
        for outcome in ('UNKNOWN', 'ACCEPTED'):
            with self.subTest(outcome=outcome):
                Message.objects.filter(pk=self.message.pk).update(failure_code='190')
                make_attempts(self.message, 1, outcome=outcome, first=MessageAttempt.objects.filter(message=self.message).count() + 1)
                self.assertEqual(self.verdict(), requeue.Verdict.DOUBTFUL_HISTORY)

    def test_the_other_exclusions(self):
        self.assertEqual(self.verdict(failure_code=INVALID_RECIPIENT), requeue.Verdict.INVALID_NUMBER)
        self.assertEqual(self.verdict(failure_code='190', claimed_at=timezone.now()), requeue.Verdict.BEING_SENT)
        self.assertEqual(self.verdict(claimed_at=None, send_before=timezone.now() - timedelta(seconds=1)), requeue.Verdict.WINDOW_CLOSED)
        self.assertEqual(self.verdict(send_before=timezone.now() + timedelta(hours=1)), requeue.Verdict.ELIGIBLE)

    def test_the_command_lists_each_failure_with_its_verdict(self):
        out, _error = run('communication_messages')
        self.assertIn('code=190 [may be requeued]', out)
        self.assertIn(f'tries=1/{requeue.ATTEMPT_CEILING}', out)

    def test_the_command_does_not_echo_private_historical_error_data(self):
        private = '0123456789 a private provider description'
        Message.objects.filter(pk=self.message.pk).update(failure_code='6580000000', failure_reason=private)
        out, _error = run('communication_messages')
        self.assertIn(f'{self.message.pk}', out)
        self.assertIn('code=META_ERROR', out)
        self.assertNotIn('6580000000', out)
        self.assertNotIn(private, out)


@override_settings(**THROUGH_META)
class RequeueAttemptLimitTests(FlowTestCase):
    """The tries a message may have: 4 of its own, and one an operator grants -- never more, however often anything runs."""

    def setUp(self):
        super().setUp()
        self.made = 0

    def failed(self, tries):
        slot = self.made // 3
        self.made += 1
        booking = self.book(day=indian_today() + timedelta(days=1 + slot), now=timezone.now())
        ack = self.ack(booking)
        Message.objects.filter(pk=ack.pk).update(
            status=MessageStatus.FAILED, failed_at=timezone.now(), failure_code='190', failure_reason='Token expired',
            attempt_count=tries)
        make_attempts(ack, tries)
        return ack

    def work(self, ack, minutes=8):
        """Put it back if allowed, then run the dispatcher for a while with Meta refusing every call."""
        run('communication_messages', requeue=[str(ack.pk)], apply=True)
        for step in range(minutes):
            tasks.run_dispatch(now=timezone.now() + timedelta(minutes=step * 20))
        return Message.objects.get(pk=ack.pk)

    def test_the_limit_is_four_of_its_own_and_one_granted_by_the_operator(self):
        self.assertEqual((MAX_ATTEMPTS, requeue.MANUAL_RETRIES, requeue.ATTEMPT_CEILING), (4, 1, 5))

    def test_with_one_three_or_four_tries_used_the_total_never_goes_past_five_whatever_is_run(self):
        self.request.side_effect = lambda *args, **kwargs: refused(190, 401, message='(#190) still expired')
        expected_calls = {1: 4, 3: 2, 4: 1}          # tries still allowed: 5 minus those already used
        for used, calls in expected_calls.items():
            with self.subTest(tries_used=used):
                ack = self.failed(used)
                before = self.request.call_count
                for _round in range(6):               # an operator (or a script) putting it back again and again
                    ack = self.work(ack, minutes=6)
                self.assertEqual(self.request.call_count - before, calls)
                self.assertEqual((ack.status, ack.attempt_count, MessageAttempt.objects.filter(message=ack).count()),
                                 (MessageStatus.FAILED, 5, 5))
                self.assertEqual(requeue.verdict(ack), requeue.Verdict.LIMIT_REACHED)

    def test_the_first_put_back_after_the_sender_gave_up_adds_exactly_the_fifth_try(self):
        ack = self.failed(4)
        self.request.side_effect = lambda *args, **kwargs: refused(190, 401, message='(#190) still expired')
        ack = self.work(ack)
        self.assertEqual((self.request.call_count, ack.attempt_count, ack.status), (1, 5, MessageStatus.FAILED))
        out, _error = run('communication_messages', requeue_failed=True, apply=True)
        self.assertNotIn('Requeued', out)
        self.assertEqual(self.request.call_count, 1)

    def test_a_message_with_fewer_tries_gets_only_the_ones_it_had_left_in_that_round(self):
        ack = self.failed(3)
        self.request.side_effect = lambda *args, **kwargs: refused(190, 401, message='(#190) still expired')
        ack = self.work(ack)
        self.assertEqual((self.request.call_count, ack.attempt_count), (1, 4))    # the 4th: no extra yet
        # It can still be rescued once: the 5th.
        self.assertEqual(requeue.verdict(ack), requeue.Verdict.ELIGIBLE)

    def test_with_no_manual_retries_the_four_are_a_hard_limit(self):
        with mock.patch.object(requeue, 'ATTEMPT_CEILING', MAX_ATTEMPTS):
            self.assertEqual(requeue.verdict(Message.objects.get(pk=self.failed(3).pk)), requeue.Verdict.ELIGIBLE)
            ack = self.failed(4)
            self.assertEqual(requeue.verdict(ack), requeue.Verdict.LIMIT_REACHED)
            out, _error = run('communication_messages', requeue=[str(ack.pk)], apply=True)
            self.assertIn('had all the tries it may have', out)
            self.assertEqual(Message.objects.get(pk=ack.pk).status, MessageStatus.FAILED)

    def test_the_higher_of_the_two_counts_is_believed(self):
        ack = self.failed(1)
        Message.objects.filter(pk=ack.pk).update(attempt_count=5)       # the message says 5, its rows say 1
        self.assertEqual(requeue.verdict(Message.objects.get(pk=ack.pk)), requeue.Verdict.LIMIT_REACHED)
        ack = self.failed(5)
        Message.objects.filter(pk=ack.pk).update(attempt_count=1)       # its rows say 5, the message says 1
        self.assertEqual(requeue.verdict(Message.objects.get(pk=ack.pk)), requeue.Verdict.LIMIT_REACHED)


@override_settings(**THROUGH_META)
class RequeueAuditTests(FlowTestCase):
    """Every message put back leaves an Activity Log entry -- ids, codes and who, never content -- or is not put back."""
    ACTION = 'communication.message_requeued_manually'

    def setUp(self):
        super().setUp()
        self.made = 0

    def failed(self, code='190'):
        slot = self.made // 3
        self.made += 1
        booking = self.book(day=indian_today() + timedelta(days=1 + slot), now=timezone.now())
        ack = self.ack(booking)
        Message.objects.filter(pk=ack.pk).update(
            status=MessageStatus.FAILED, failed_at=timezone.now(), failure_code=code,
            failure_reason='Meta said: the token for the parent Priya was rejected', attempt_count=4)
        make_attempts(ack, 4)
        return Message.objects.get(pk=ack.pk)

    def entries(self):
        return ActivityLog.objects.filter(action=self.ACTION)

    def test_a_requeue_writes_one_entry_with_what_was_asked_for(self):
        ack = self.failed()
        before = timezone.now()
        out, _error = run('communication_messages', requeue=[str(ack.pk)], apply=True)
        self.assertIn('Requeued 1', out)
        entry = self.entries().get()
        self.assertEqual((entry.entity_type, entry.entity_id, entry.entity_label), ('communication_message', str(ack.pk), 'DEMO_ACKNOWLEDGEMENT'))
        self.assertEqual(entry.changes, {'status': {'old': 'FAILED', 'new': 'PENDING'}})
        self.assertGreaterEqual(entry.created_at, before)
        self.assertLessEqual(entry.created_at, timezone.now())
        self.assertEqual(entry.context['message_id'], str(ack.pk))
        self.assertEqual((entry.context['previous_failure_code'], entry.context['tries_so_far']), ('190', 4))
        self.assertEqual(entry.context['via'], 'manage.py communication_messages')
        self.assertEqual((entry.context['booking_type'], entry.context['booking_id']), ('DEMO', str(ack.demo_booking_id)))
        self.assertTrue(entry.context['os_user'] and entry.context['host'])
        self.assertIsNone(entry.actor_id, 'no --by: no account is claimed')
        self.assertIn('No --by given', out)

    def test_by_names_the_account_who_did_it(self):
        ack = self.failed()
        operator = account('ops_admin', role='ADMIN')
        run('communication_messages', requeue=[str(ack.pk)], apply=True, by=operator.email.upper())
        entry = self.entries().get()
        self.assertEqual((entry.actor_id, entry.actor_email, entry.actor_name, entry.actor_role),
                         (operator.pk, operator.email, operator.full_name, 'ADMIN'))

    def test_an_unknown_or_inactive_account_stops_everything_before_anything_changes(self):
        ack = self.failed()
        account('gone', role='ADMIN', is_active=False)
        for who in ('nobody@example.com', 'gone@bookings.test'):
            out, error = run('communication_messages', requeue=[str(ack.pk)], apply=True, by=who)
            self.assertIn('no active account with that email', error)
            self.assertEqual(Message.objects.get(pk=ack.pk).status, MessageStatus.FAILED)
        self.assertEqual(self.entries().count(), 0)

    def test_a_dry_run_a_listing_and_a_refusal_write_no_entry(self):
        eligible, unknown = self.failed(), self.failed(requeue.OUTCOME_UNKNOWN)
        run('communication_messages')
        run('communication_messages', requeue_failed=True)
        run('communication_messages', requeue=[str(unknown.pk)], apply=True)
        self.assertEqual(self.entries().count(), 0)
        self.assertEqual(Message.objects.get(pk=eligible.pk).status, MessageStatus.FAILED)

    def test_every_message_put_back_gets_its_own_entry_and_only_those(self):
        first, second, unknown = self.failed(), self.failed('132001'), self.failed(requeue.OUTCOME_UNKNOWN)
        out, _error = run('communication_messages', requeue_failed=True, apply=True)
        self.assertIn('Requeued 2', out)
        self.assertEqual(set(self.entries().values_list('entity_id', flat=True)), {str(first.pk), str(second.pk)})
        self.assertEqual(Message.objects.get(pk=unknown.pk).status, MessageStatus.FAILED)

    def test_the_entry_holds_no_credential_no_phone_number_and_no_message_or_failure_text(self):
        ack = self.failed()
        lead = ack.booking.lead
        out, _error = run('communication_messages', requeue=[str(ack.pk)], apply=True)
        whole = json.dumps(list(ActivityLog.objects.filter(action=self.ACTION).values()), default=str)
        for secret in (ACCESS_TOKEN, 'EAA', lead.phone_key, lead.phone_key[1:], lead.phone_number, lead.parent_name,
                       lead.student_name, 'Priya', 'Meta said', 'token for the parent', 'Hi Sir', 'Ma\'am', 'Eduport Plus 1 on 1',
                       ack.recipient_phone, ack.body[:20] or 'no-body'):
            self.assertNotIn(secret, whole, f'{secret!r} must not be in the audit entry')

    def test_a_message_is_not_put_back_when_its_audit_entry_cannot_be_written(self):
        first, second = self.failed(), self.failed('132001')
        with mock.patch.object(requeue, 'log_activity', return_value=None):
            out, error = run('communication_messages', requeue_failed=True, apply=True)
        self.assertIn('Activity Log could not be written', error)
        for message in (first, second):
            again = Message.objects.get(pk=message.pk)
            self.assertEqual((again.status, again.failure_code), (MessageStatus.FAILED, message.failure_code), 'unchanged')
        self.assertEqual(self.entries().count(), 0)

    def test_ids_typed_in_capitals_or_with_spaces_still_find_the_message(self):
        ack = self.failed()
        out, _error = run('communication_messages', requeue=[f'  {str(ack.pk).upper()} '], apply=True)
        self.assertIn('Requeued 1', out)
        out, _error = run('communication_messages', requeue=['not-an-id'], apply=True)
        self.assertIn('not-an-id: not requeued (not a Failed message)', out)

    def test_the_documentation_says_by_is_a_declared_identity_not_an_authenticated_one(self):
        help_text = ' '.join(requeue.Command().create_parser('manage.py', 'communication_messages').format_help().split()).lower()
        docstring = ' '.join(requeue.__doc__.split()).lower()
        self.assertIn('declared identity', help_text)
        self.assertIn('not independently authenticated', help_text)
        self.assertIn('declared identity', docstring)
        self.assertIn('not an authenticated one', docstring)
        self.assertIn('who can run commands in the backend container', docstring)

    def test_the_entry_appears_in_the_admin_s_activity_feed_and_not_in_a_staff_member_s(self):
        ack = self.failed()
        run('communication_messages', requeue=[str(ack.pk)], apply=True)
        for user, expected in ((self.admin, 1), (self.tutor, 0)):
            client = APIClient()
            client.force_authenticate(user)
            response = client.get('/api/activity/', {'action': self.ACTION})
            self.assertEqual(response.status_code, 200, user.role)
            self.assertEqual(response.json()['count'], expected, user.role)
        feed = APIClient()
        feed.force_authenticate(self.admin)
        row = feed.get('/api/activity/', {'action': self.ACTION}).json()['results'][0]
        self.assertEqual((row['action'], row['entity_type'], row['entity_id']), (self.ACTION, 'communication_message', str(ack.pk)))


@override_settings(**THROUGH_META)
class NoCommandSendsAMessageTests(CommandTestCase):
    """Whatever an operator runs, in whatever mode: the only calls to Meta are reads, and template creation."""

    def test_every_command_in_every_mode_never_calls_the_send_endpoint_nor_creates_a_message(self):
        double = self.meta(MetaDouble(templates=[template(name) for name in SIX[:3]]))
        self.book()
        before = Message.objects.count()
        for command, options in (('whatsapp_check', {}), ('whatsapp_check', {'offline': True}),
                                 ('whatsapp_templates', {}), ('whatsapp_templates', {'json': True}),
                                 ('whatsapp_templates', {'status': True}), ('whatsapp_templates', {'submit': True}),
                                 ('communication_messages', {}), ('communication_messages', {'requeue_failed': True}),
                                 ('communication_messages', {'requeue_failed': True, 'apply': True})):
            run(command, **options)
        sent_to = [(method, url.removeprefix(GRAPH)) for method, url, _kw in double.calls]
        self.assertTrue(sent_to, 'the commands did talk to Meta')
        for method, path in sent_to:
            self.assertFalse(path.endswith('/messages'), f'{method} {path}: a message endpoint')
            self.assertNotEqual(path, f'{PHONE_NUMBER_ID}/messages')
            self.assertTrue((method, path.split('?')[0]) in {('GET', PHONE_NUMBER_ID), ('GET', f'{WABA_ID}/message_templates'),
                                                             ('POST', f'{WABA_ID}/message_templates')}, f'{method} {path}')
        # The only writes to Meta are template creations, and only from --submit.
        posts = [path for method, path in sent_to if method == 'POST']
        self.assertEqual(len(posts), len(SIX) - 3)
        self.assertEqual(Message.objects.count(), before, 'no message was created either')

    def test_nothing_but_an_applied_requeue_changes_any_database_row(self):
        self.meta(MetaDouble(templates=[template(name) for name in SIX]))
        self.book()
        snapshot = lambda: (Message.objects.count(), sorted(Message.objects.values_list('pk', 'status', 'updated_at')))  # noqa: E731
        before = snapshot()
        for command, options in (('whatsapp_check', {}), ('whatsapp_templates', {}), ('whatsapp_templates', {'status': True}),
                                 ('whatsapp_templates', {'submit': True}), ('communication_messages', {}),
                                 ('communication_messages', {'requeue_failed': True})):
            run(command, **options)
        self.assertEqual(snapshot(), before)


class UnmockedCallsAreImpossibleTests(SimpleTestCase):
    """The guard the suite relies on: an unprogrammed call fails, so no test can reach Meta by accident."""

    def test_the_double_refuses_what_it_was_not_given(self):
        with self.assertRaises(AssertionError):
            MetaDouble()('GET', 'https://graph.facebook.com/v25.0/unknown', headers={'Authorization': f'Bearer {ACCESS_TOKEN}'})
