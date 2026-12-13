"""
Sending through Interakt (communications.providers.interakt): which approved
template a message goes through and what fills it, how the call is made, what
each answer of Interakt's means for the message, and the whole way from a
booking to Interakt's acceptance with the real provider. Every call Interakt
would have received is a mock: the key and template names here are test
values and nothing is ever sent -- an unmocked call fails the test.
"""
from datetime import timedelta
from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from bookings.booking_service import record_parent_confirmation
from bookings.models import ParentConfirmation
from bookings.scheduling import indian_today
from bookings.tests_booking import DAY, NOW

from . import sending, tasks
from .management.commands import communication_messages as requeue
from .models import (
    AUTOMATED_MESSAGE_STEPS,
    OUTCOME_UNKNOWN,
    Message,
    MessageAttempt,
    MessageStatus,
    Step,
    TaskResolution,
    TaskStatus,
)
from .prd_templates import TEMPLATES
from .providers import PROVIDERS, get_provider
from .providers.base import CREDENTIALS_REJECTED
from .providers.interakt import (
    AUTOMATED_TEMPLATE_KEYS,
    SEND_URL,
    InteraktApiError,
    InteraktProvider,
    send_payload,
    setting_name,
)
from .rendering import placeholders
from .safety import SendBlock, configuration_problems, sending_block_for_all
from .sending import SendOutcome, send_message
from .services import request_confirmation
from .tests_meta import BODIES, Answer, connect_failure, dropped_mid_call, outgoing
from .tests_meta_commands import run
from .tests_planning import CommunicationTestCase
from .tests_sending import SENDING

API_KEY = 'interakt-test-secret-' + 'x' * 24
NAMES = {key: f'test_{key.lower()}' for key in AUTOMATED_TEMPLATE_KEYS}
CONFIGURED = dict(
    COMMUNICATIONS_INTERAKT_API_KEY=API_KEY,
    COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE='en',
    COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES=NAMES,
)
THROUGH_INTERAKT = {**SENDING, 'COMMUNICATIONS_WHATSAPP_PROVIDER': 'interakt', **CONFIGURED}
AUTOMATED_KEYS = [key for key, _type, step, _name, _body in TEMPLATES if step in AUTOMATED_MESSAGE_STEPS]
MANUAL_KEYS = [key for key, _type, step, _name, _body in TEMPLATES if step not in AUTOMATED_MESSAGE_STEPS]
MESSAGE_ID = '6c2d7175-fddd-4fbf-b0eb-084f170dbe08'


def accepted(message_id=MESSAGE_ID, status_code=201, **extra):
    return Answer(status_code, {'result': True, 'message': 'Message created successfully', 'id': message_id, **extra})


def refused(status_code=400, message='Please correct the following error - invalid request', **extra):
    return Answer(status_code, {'result': False, 'message': message, **extra})


class ProviderSelectionTests(SimpleTestCase):
    def test_interakt_is_chosen_by_the_setting_like_any_provider(self):
        self.assertIs(PROVIDERS['interakt'], InteraktProvider)
        with override_settings(COMMUNICATIONS_WHATSAPP_PROVIDER=' Interakt '):
            self.assertIsInstance(get_provider(), InteraktProvider)
        self.assertIsInstance(get_provider('interakt'), InteraktProvider)
        self.assertTrue(InteraktProvider.sends)

    def test_the_six_automated_templates_are_mapped_and_the_two_manual_requests_are_not(self):
        self.assertEqual(sorted(AUTOMATED_TEMPLATE_KEYS), sorted(AUTOMATED_KEYS))
        self.assertEqual(len(AUTOMATED_TEMPLATE_KEYS), 6)
        from django.conf import settings
        # The six booking templates, plus the two optional Learn login-details templates (invitations.whatsapp):
        # only the six are required for sending (configuration_problems).
        self.assertEqual(sorted(settings.COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES),
                         sorted([*AUTOMATED_KEYS, 'STUDENT_INVITATION', 'STUDENT_PASSWORD_RESET']))
        for key in MANUAL_KEYS:
            self.assertNotIn(key, settings.COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES)


class ConfigurationTests(SimpleTestCase):
    def problems(self, **changes):
        with override_settings(**{**THROUGH_INTERAKT, **changes}):
            return [problem for check_id, problem in configuration_problems() if check_id == 'communications.W004']

    def test_complete_settings_have_no_problem_and_open_the_gate(self):
        with override_settings(**THROUGH_INTERAKT):
            self.assertEqual(configuration_problems(), [])
            self.assertIsNone(sending_block_for_all())

    def test_each_missing_or_malformed_setting_is_named_and_holds_sending_back(self):
        cases = (
            (dict(COMMUNICATIONS_INTERAKT_API_KEY=''), 'COMMUNICATIONS_INTERAKT_API_KEY is not set'),
            (dict(COMMUNICATIONS_INTERAKT_API_KEY='   '), 'COMMUNICATIONS_INTERAKT_API_KEY is not set'),
            (dict(COMMUNICATIONS_INTERAKT_API_KEY='short'), 'does not look like an Interakt Secret Key'),
            (dict(COMMUNICATIONS_INTERAKT_API_KEY='has a space ' * 3), 'does not look like an Interakt Secret Key'),
            (dict(COMMUNICATIONS_INTERAKT_API_KEY='key”' + 'x' * 30), 'does not look like an Interakt Secret Key'),
            (dict(COMMUNICATIONS_INTERAKT_API_KEY=f'Basic {API_KEY}'), 'without "Basic "'),
            (dict(COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE='English'), 'must be a WhatsApp language code'),
            (dict(COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE=''), 'must be a WhatsApp language code'),
            (dict(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={**NAMES, 'DEMO_CONFIRMED': ''}),
             'No approved Interakt template name is set in: COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_CONFIRMED.'),
            (dict(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={**NAMES, 'DIAGNOSTIC_AFTER_ACTIVITY': 'has space'}),
             'COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_AFTER_ACTIVITY'),
            (dict(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={
                **NAMES, 'DEMO_ACKNOWLEDGEMENT': 'https://app.interakt.ai/templates/x/view'}),
             'Not an Interakt template code name'),
        )
        for changes, text in cases:
            with self.subTest(changes=changes):
                [problem] = self.problems(**changes)
                self.assertIn(text, problem)
                with override_settings(**{**THROUGH_INTERAKT, **changes}):
                    self.assertEqual(sending_block_for_all(), SendBlock.MISCONFIGURED)

    def test_with_no_template_names_set_every_one_is_named(self):
        [problem] = self.problems(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={key: '' for key in NAMES})
        for key in AUTOMATED_TEMPLATE_KEYS:
            self.assertIn(setting_name(key), problem)

    def test_a_problem_never_shows_the_key_or_a_template_name(self):
        with override_settings(**{**THROUGH_INTERAKT, 'COMMUNICATIONS_INTERAKT_API_KEY': f'Basic {API_KEY}',
                                  'COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES': {**NAMES, 'DEMO_CONFIRMED': 'bad name'}}):
            text = ' '.join(problem for _check_id, problem in configuration_problems())
        self.assertNotIn(API_KEY, text)
        self.assertNotIn('bad name', text)

    def test_the_interakt_settings_are_not_asked_of_another_provider_nor_meta_s_of_interakt(self):
        with override_settings(**{**THROUGH_INTERAKT, 'COMMUNICATIONS_WHATSAPP_PROVIDER': 'console',
                                  'COMMUNICATIONS_INTERAKT_API_KEY': ''}):
            self.assertEqual(configuration_problems(), [])
        with override_settings(**{**THROUGH_INTERAKT, 'COMMUNICATIONS_META_ACCESS_TOKEN': '',
                                  'COMMUNICATIONS_META_PHONE_NUMBER_ID': ''}):
            self.assertEqual(configuration_problems(), [])

    def test_sending_stays_closed_until_switched_on(self):
        with override_settings(**{**THROUGH_INTERAKT, 'COMMUNICATIONS_SENDING_ENABLED': False}):
            self.assertEqual(sending_block_for_all(), SendBlock.SENDING_DISABLED)


@override_settings(**CONFIGURED)
class MappingTests(SimpleTestCase):
    def test_each_automated_template_goes_by_its_configured_name_with_values_in_placeholder_order(self):
        for key in AUTOMATED_KEYS:
            with self.subTest(key=key):
                message = outgoing(key)
                payload = send_payload(message)
                self.assertEqual(payload, {
                    'fullPhoneNumber': '971501234567',
                    'callbackData': 'message-1',
                    'type': 'Template',
                    'template': {
                        'name': NAMES[key],
                        'languageCode': 'en',
                        **({'bodyValues': payload['template']['bodyValues']} if placeholders(BODIES[key]) else {}),
                    },
                })
                self.assertEqual(len(payload['template'].get('bodyValues', [])), len(placeholders(BODIES[key])))

    def test_the_values_follow_the_order_the_wording_uses_them(self):
        self.assertEqual(send_payload(outgoing('DEMO_CONFIRMED'))['template']['bodyValues'], [
            'Anita', 'Tue, 4 Nov 2026', '7:30 PM IST', 'https://meet.google.com/abc-defg-hij', '+919000000001',
        ])
        self.assertEqual(send_payload(outgoing('DIAGNOSTIC_CONFIRMED'))['template']['bodyValues'], [
            'Tue, 4 Nov 2026', '7:30 PM IST', 'https://meet.google.com/abc-defg-hij', '+919000000001',
        ])
        self.assertEqual(send_payload(outgoing('DEMO_ACKNOWLEDGEMENT'))['template']['bodyValues'],
                         ['Tue, 4 Nov 2026', '7:30 PM IST'])

    def test_no_bde_name_is_sent_and_the_after_activity_messages_send_no_values(self):
        counts = {'DEMO_ACKNOWLEDGEMENT': 2, 'DEMO_CONFIRMED': 5, 'DEMO_AFTER_ACTIVITY': 0,
                  'DIAGNOSTIC_ACKNOWLEDGEMENT': 2, 'DIAGNOSTIC_CONFIRMED': 4, 'DIAGNOSTIC_AFTER_ACTIVITY': 0}
        self.assertEqual(sorted(counts), sorted(AUTOMATED_KEYS))
        for key, count in counts.items():
            with self.subTest(key=key):
                template = send_payload(outgoing(key))['template']
                self.assertEqual(len(template.get('bodyValues', [])), count)
                self.assertNotIn('bde_name', placeholders(BODIES[key]))
                if not count:
                    self.assertNotIn('bodyValues', template)

    def test_a_student_in_another_zone_reads_their_own_in_the_time(self):
        values = send_payload(outgoing('DIAGNOSTIC_ACKNOWLEDGEMENT', zone='UAE'))['template']['bodyValues']
        self.assertEqual(values[1], '7:30 PM UAE')

    def test_a_value_is_one_line_of_plain_text(self):
        message = outgoing('DEMO_CONFIRMED')
        message = outgoing('DEMO_CONFIRMED', variables={**message.variables, 'tutor_name': ' *Anita*\n\tK_ '})
        self.assertEqual(send_payload(message)['template']['bodyValues'][0], '∗Anita∗ Kˍ')

    def test_the_recipient_is_the_full_number_without_a_plus_and_never_split(self):
        payload = send_payload(outgoing(to='919876543210'))
        self.assertEqual(payload['fullPhoneNumber'], '919876543210')
        self.assertNotIn('countryCode', payload)
        self.assertNotIn('phoneNumber', payload)

    def test_a_later_version_without_its_own_interakt_name_is_refused(self):
        with self.assertRaisesMessage(Exception, 'No Interakt template is set for version 2 of DEMO_ACKNOWLEDGEMENT'):
            send_payload(outgoing(template_version=2))

    def test_a_version_names_its_own_template_language_and_parameter_order(self):
        message = outgoing('DEMO_ACKNOWLEDGEMENT', template_version=2, provider_ref={
            'name': 'demo_ack_v2', 'language': 'en_GB', 'parameters': ['demo_time', 'demo_date'],
            'parameter_format': 'named',
        })
        template = send_payload(message)['template']
        self.assertEqual((template['name'], template['languageCode']), ('demo_ack_v2', 'en_GB'))
        self.assertEqual(template['bodyValues'], ['7:30 PM IST', 'Tue, 4 Nov 2026'])

    def test_what_cannot_be_mapped_is_refused_with_the_reason(self):
        cases = (
            (outgoing(variables={}), 'No value for'),
            (outgoing(provider_ref=['not', 'a', 'dict']), 'not an object'),
            (outgoing(provider_ref={'parameters': ['demo_date']}), 'Placeholders the parameters leave out'),
            (outgoing(provider_ref={'language': 'English'}), 'valid Meta language code'),
        )
        for message, text in cases:
            with self.subTest(text=text), self.assertRaisesMessage(Exception, text):
                send_payload(message)


@override_settings(**CONFIGURED)
class SendTests(SimpleTestCase):
    """InteraktProvider.send against mocked answers of Interakt's API."""

    def setUp(self):
        patcher = mock.patch('communications.providers.interakt.requests.post')
        self.post = patcher.start()
        self.addCleanup(patcher.stop)
        # Anything not programmed fails loudly: nothing here may reach Interakt.
        self.post.side_effect = AssertionError('an unprogrammed call to Interakt')

    def send(self, *results, message=None, timeout=7):
        self.post.side_effect = list(results) if results else AssertionError('an unprogrammed call to Interakt')
        return InteraktProvider().send(message or outgoing(), timeout=timeout)

    def test_the_call_is_made_as_interakt_documents_it(self):
        self.send(accepted())
        [call] = self.post.call_args_list
        self.assertEqual(call.args, (SEND_URL,))
        self.assertEqual(SEND_URL, 'https://api.interakt.ai/v1/public/message/')
        self.assertEqual(call.kwargs['headers'], {'Authorization': f'Basic {API_KEY}',
                                                  'Content-Type': 'application/json'})
        self.assertEqual(call.kwargs['json'], send_payload(outgoing()))
        self.assertEqual((call.kwargs['timeout'], call.kwargs['allow_redirects']), ((5, 7), False))

    def test_the_key_is_sent_as_given_in_one_header_and_nowhere_else(self):
        with override_settings(COMMUNICATIONS_INTERAKT_API_KEY=f'  {API_KEY}  '):
            self.send(accepted())
        call = self.post.call_args
        self.assertEqual(call.kwargs['headers']['Authorization'], f'Basic {API_KEY}')
        self.assertNotIn(API_KEY, str(call.kwargs['json']))
        self.assertNotIn(API_KEY, call.args[0])

    def test_a_short_timeout_bounds_the_connection_as_well(self):
        self.send(accepted(), timeout=3)
        self.assertEqual(self.post.call_args.kwargs['timeout'], (3, 3))

    def test_an_accepted_message_is_sent_with_interakt_s_id(self):
        for status_code in (201, 200):
            with self.subTest(status_code=status_code):
                result = self.send(accepted(status_code=status_code))
                self.assertEqual((result.accepted, result.status, result.provider_message_id, result.retryable),
                                 (True, MessageStatus.SENT, MESSAGE_ID, False))

    def test_a_definite_refusal_is_final(self):
        for answer in (refused(400), refused(404), refused(422), Answer(400), Answer(400, raw=b'<html>Bad</html>'),
                       Answer(400, {'detail': 'Template not found'}), refused(400, message='Template category mismatch')):
            with self.subTest(status=answer.status_code, body=answer.content[:30]), \
                    self.assertLogs('communications.providers.interakt', 'WARNING'):
                result = self.send(answer)
                self.assertEqual((result.accepted, result.error_code, result.retryable),
                                 (False, f'HTTP_{answer.status_code}', False))
                self.assertEqual(result.error_message, 'Interakt refused the send.')

    def test_rejected_credentials_are_a_configuration_failure_and_never_retried(self):
        for answer in (refused(401, message='Unauthorized'), Answer(403), Answer(401, raw=b'Unauthorized')):
            with self.subTest(status=answer.status_code), \
                    self.assertLogs('communications.providers.interakt', 'ERROR') as logs:
                result = self.send(answer)
                self.assertEqual((result.accepted, result.error_code, result.retryable),
                                 (False, CREDENTIALS_REJECTED, False))
                self.assertIn(f'(HTTP {answer.status_code})', result.error_message)
                self.assertIn('COMMUNICATIONS_INTERAKT_API_KEY', result.error_message)
                self.assertIn('configuration failure: not retried', logs.output[0])

    def test_the_rate_limit_is_retried(self):
        for answer in (refused(429, message='Rate limit exceeded for this resource'), Answer(429),
                       Answer(429, raw=b'Too Many Requests')):
            with self.subTest(body=answer.content[:20]), self.assertLogs('communications.providers.interakt', 'WARNING'):
                result = self.send(answer)
                self.assertEqual((result.accepted, result.error_code, result.retryable), (False, 'HTTP_429', True))

    def test_a_call_that_never_connected_is_safe_to_try_again(self):
        for failure in (connect_failure(), requests.exceptions.ConnectTimeout()):
            with self.subTest(failure=type(failure).__name__), \
                    self.assertLogs('communications.providers.interakt', 'WARNING'):
                result = self.send(failure)
                self.assertEqual((result.accepted, result.error_code, result.retryable), (False, 'NETWORK_ERROR', True))

    def test_nothing_that_may_have_reached_interakt_is_ever_a_refusal(self):
        cases = (
            requests.exceptions.ReadTimeout(), requests.exceptions.ChunkedEncodingError(), dropped_mid_call(),
            requests.exceptions.SSLError(), requests.exceptions.ConnectionError('somewhere'),
            Answer(500), Answer(502, {'html': 'bad gateway'}), Answer(503, {'result': False, 'message': 'Later'}),
            Answer(504), Answer(408), Answer(302), Answer(100),
            Answer(201), Answer(200, raw=b'{'), Answer(200, ['not', 'a', 'dict']),
            Answer(201, {'result': True}), Answer(201, {'result': True, 'id': ''}), accepted(42), accepted(None),
            accepted('bad\ud800id'), accepted('id\x00'), accepted('x' * 256),
            Answer(201, {'result': 'true', 'id': MESSAGE_ID}), Answer(200, {'id': MESSAGE_ID}),
            Answer(200, {'result': False, 'message': 'Message not sent. Template category mismatch'}),
            Answer(400, {'result': True, 'id': MESSAGE_ID}), Answer(429, {'result': False, 'id': MESSAGE_ID}),
            Answer(401, {'result': True}),
            Answer(201, raw=b'{"result":true,"id":"first","id":"second"}'),
            Answer(400, raw=b'{"result":false,"result":true}'),
            Answer(201, raw=b'{"result":true,"id":"x","n":NaN}'),
        )
        for case in cases:
            with self.subTest(case=repr(getattr(case, 'content', case))[:60]), self.assertRaises(InteraktApiError):
                self.send(case)

    def test_the_key_recipient_and_wording_never_reach_logs_or_stored_errors(self):
        phone, body = '971501234567', 'Your private message body'
        private = f'{phone} {body} {API_KEY}'
        message = outgoing(to=phone, text=body)
        with self.assertLogs('communications.providers.interakt', 'WARNING') as logs:
            results = [self.send(refused(status, message=private), message=message) for status in (400, 401, 429)]
            results.append(self.send(connect_failure(), message=message))
        errors = []
        for case in (Answer(500, {'message': private}), Answer(201, {'result': True, 'id': '', 'message': private})):
            with self.assertRaises(InteraktApiError) as raised:
                self.send(case, message=message)
            errors.append(str(raised.exception))
        stored = ' '.join(result.error_message for result in results)
        for value in (phone, body, API_KEY):
            self.assertNotIn(value, stored)
            self.assertNotIn(value, ' '.join(logs.output))
            self.assertNotIn(value, ' '.join(errors))

    def test_a_message_that_cannot_be_mapped_is_final_and_never_reaches_interakt(self):
        for message in (outgoing(variables={}), outgoing(template_version=2)):
            with self.subTest(version=message.template_version):
                result = self.send(message=message)
                self.assertEqual((result.accepted, result.error_code, result.retryable),
                                 (False, 'TEMPLATE_MAPPING', False))
        self.post.assert_not_called()

    def test_without_complete_settings_nothing_is_called_and_the_message_is_not_lost(self):
        for changes in (dict(COMMUNICATIONS_INTERAKT_API_KEY=''),
                        dict(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={**NAMES, 'DEMO_ACKNOWLEDGEMENT': ''})):
            with self.subTest(changes=list(changes)), override_settings(**changes):
                result = self.send()
                self.assertEqual((result.accepted, result.error_code, result.retryable), (False, 'NOT_CONFIGURED', True))
                self.assertNotIn(API_KEY, result.error_message)
        self.post.assert_not_called()


@override_settings(**THROUGH_INTERAKT)
class FlowTestCase(CommunicationTestCase):
    """A booking taken all the way through the real provider, Interakt's answers mocked."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch('communications.providers.interakt.requests.post')
        self.post = patcher.start()
        self.addCleanup(patcher.stop)
        self.post.side_effect = AssertionError('an unprogrammed call to Interakt')
        meta = mock.patch('communications.providers.meta_api.requests.request',
                          side_effect=AssertionError('a call to Meta while Interakt is the provider'))
        meta.start()
        self.addCleanup(meta.stop)

    def program(self, *answers):
        self.post.side_effect = list(answers)

    def message(self, booking, step=Step.ACKNOWLEDGEMENT):
        return Message.objects.select_related('task').get(pk=booking.communication_messages.get(template__step=step).pk)


class BookingToAcceptanceTests(FlowTestCase):
    def test_a_bookings_acknowledgement_is_recorded_as_sent_not_delivered_on_acceptance(self):
        booking = self.book()
        ack = self.message(booking)
        self.assertEqual(ack.status, MessageStatus.PENDING)
        self.program(accepted())

        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.SENT)

        [call] = self.post.call_args_list
        payload = call.kwargs['json']
        self.assertEqual(call.args, (SEND_URL,))
        self.assertEqual(payload['fullPhoneNumber'], booking.lead.phone_key[1:])
        self.assertEqual(payload['callbackData'], str(ack.pk))
        self.assertEqual(payload['template']['name'], NAMES['DEMO_ACKNOWLEDGEMENT'])
        date, time = payload['template']['bodyValues']
        self.assertTrue(time.endswith(' IST'))
        ack = self.message(booking)
        self.assertEqual((ack.status, ack.provider, ack.provider_message_id, ack.task.resolution),
                         (MessageStatus.SENT, 'interakt', MESSAGE_ID, TaskResolution.SENT))
        self.assertIsNotNone(ack.sent_at)
        self.assertEqual((ack.delivered_at, ack.read_at, ack.queued_at), (None, None, None))
        attempt = ack.attempts.get()
        self.assertEqual((attempt.outcome, attempt.provider, attempt.provider_message_id),
                         ('ACCEPTED', 'interakt', MESSAGE_ID))
        self.assertFalse(ack.status_events.exists())

    def test_a_message_is_never_sent_twice(self):
        booking = self.book()
        ack = self.message(booking)
        self.program(accepted())
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.SENT)
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.NOT_PENDING)
        self.assertEqual(tasks.run_dispatch(now=NOW + timedelta(minutes=1))['outcomes'], {})
        self.post.assert_called_once()

    def test_the_dispatcher_sends_each_due_message_once(self):
        booking = self.book()
        self.program(accepted())
        self.assertEqual(tasks.run_dispatch(now=NOW)['outcomes'], {SendOutcome.SENT: 1})
        self.assertEqual(tasks.run_dispatch(now=NOW + timedelta(minutes=1))['outcomes'], {})
        self.post.assert_called_once()
        self.assertEqual(self.message(booking).provider_message_id, MESSAGE_ID)

    def test_a_diagnostic_goes_through_its_own_template(self):
        booking = self.book('DIAGNOSTIC')
        self.program(accepted())
        send_message(self.message(booking).pk, now=NOW)
        template = self.post.call_args.kwargs['json']['template']
        self.assertEqual(template['name'], NAMES['DIAGNOSTIC_ACKNOWLEDGEMENT'])
        self.assertEqual(len(template['bodyValues']), 2)

    def test_the_confirmed_message_carries_the_tutor_the_link_and_the_bde_s_number(self):
        booking = self.ready(self.book())
        record_parent_confirmation(booking, ParentConfirmation.CONFIRMED, actor=self.bde, now=NOW)
        confirmed = self.message(booking, Step.PARENT_CONFIRMATION)
        self.assertEqual(confirmed.status, MessageStatus.PENDING)
        self.program(accepted())
        send_message(confirmed.pk, now=NOW)
        template = self.post.call_args.kwargs['json']['template']
        tutor, _date, _time, link, phone = template['bodyValues']
        self.assertEqual(template['name'], NAMES['DEMO_CONFIRMED'])
        self.assertEqual((tutor, link, phone),
                         (self.tutor.full_name, 'https://meet.google.com/abc-defg-hij', self.bde.mobile_number))

    def test_the_confirmation_request_is_never_sent_through_interakt(self):
        booking = self.book()
        request, _created = request_confirmation(booking, actor=self.admin, now=NOW)
        self.assertEqual(request.status, MessageStatus.PENDING)
        self.assertNotIn(request.pk, sending.due_message_ids(NOW))
        self.assertEqual(send_message(request.pk, now=NOW).outcome, SendOutcome.MANUAL_ONLY)
        self.post.assert_not_called()


class FailureFlowTests(FlowTestCase):
    def test_a_rate_limit_is_retried_after_a_minute_and_then_goes(self):
        ack = self.message(self.book())
        self.program(refused(429, message='Rate limit exceeded for this resource'), accepted())
        with self.assertLogs('communications.providers.interakt', 'WARNING'):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.RETRYING)
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.attempt_count, ack.failure_code), (MessageStatus.PENDING, 1, 'HTTP_429'))
        self.assertEqual(ack.next_attempt_at, NOW + timedelta(minutes=1))
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(seconds=30)).outcome, SendOutcome.NOT_DUE)
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=1)).outcome, SendOutcome.SENT)
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.attempt_count, ack.provider_message_id), (MessageStatus.SENT, 2, MESSAGE_ID))
        self.assertEqual(self.post.call_count, 2)

    def test_a_rejected_key_fails_at_once_and_is_put_back_once_fixed(self):
        # Still to come by the real clock, which the re-queue command judges the sending window by.
        now = timezone.now()
        ack = self.message(self.book(day=indian_today() + timedelta(days=2), now=now))
        self.program(refused(401, message='Unauthorized'), accepted())
        with self.assertLogs('communications.providers.interakt', 'ERROR'):
            self.assertEqual(send_message(ack.pk).outcome, SendOutcome.FAILED)
        ack = self.message(self.book_of(ack))
        self.assertEqual((ack.status, ack.attempt_count, ack.failure_code, ack.next_attempt_at),
                         (MessageStatus.FAILED, 1, CREDENTIALS_REJECTED, None))
        self.assertIn('COMMUNICATIONS_INTERAKT_API_KEY', ack.failure_reason)
        self.assertNotIn(API_KEY, ack.failure_reason)
        self.assertFalse(ack.attempts.get().retryable)
        self.assertEqual(ack.task.status, TaskStatus.OPEN)
        # Nothing tries it again by itself.
        self.assertEqual(tasks.run_dispatch(now=now + timedelta(minutes=20))['outcomes'], {})
        self.post.assert_called_once()
        # The key is fixed; the operator puts it back and the dispatcher sends it.
        out, error = run('communication_messages', requeue_failed=True, apply=True)
        self.assertIsNone(error, out)
        self.assertIn('Requeued 1 message(s)', out)
        self.assertEqual(send_message(ack.pk).outcome, SendOutcome.SENT)
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.attempt_count, ack.provider_message_id), (MessageStatus.SENT, 2, MESSAGE_ID))
        self.assertEqual(self.post.call_count, 2)

    def test_every_due_message_is_tried_once_on_a_rejected_key_not_four_times(self):
        for day in range(3):
            self.book(day=DAY + timedelta(days=day))
        self.program(*[refused(403)] * 3)
        with self.assertLogs('communications.providers.interakt', 'ERROR'):
            self.assertEqual(tasks.run_dispatch(now=NOW)['outcomes'], {SendOutcome.FAILED: 3})
        for later in (1, 5, 15, 60):
            self.assertEqual(tasks.run_dispatch(now=NOW + timedelta(minutes=later))['outcomes'], {})
        self.assertEqual(self.post.call_count, 3)

    def test_interakt_selected_with_its_shipped_empty_settings_sends_nothing(self):
        self.book()
        with override_settings(COMMUNICATIONS_INTERAKT_API_KEY='',
                               COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={key: '' for key in NAMES}):
            summary = tasks.run_dispatch(now=NOW)
        self.assertEqual((summary['held_back'], summary['outcomes']), (SendBlock.MISCONFIGURED, {}))
        self.post.assert_not_called()

    def test_a_definite_refusal_is_final_at_once_and_may_still_be_sent_by_hand(self):
        ack = self.message(self.book())
        self.program(refused(400, message='Please correct the following error'))
        with self.assertLogs('communications.providers.interakt', 'WARNING'):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.FAILED)
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.failure_code, ack.attempt_count, ack.provider_message_id),
                         (MessageStatus.FAILED, 'HTTP_400', 1, ''))
        self.assertTrue(ack.markable_as_sent)
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=15)).outcome, SendOutcome.NOT_PENDING)
        self.post.assert_called_once()

    def test_a_timeout_or_server_error_is_an_unknown_outcome_and_never_sent_again(self):
        cases = (requests.exceptions.ReadTimeout(), Answer(500), Answer(504), Answer(201, {'result': True}),
                 dropped_mid_call())
        for index, answer in enumerate(cases):
            with self.subTest(case=index):
                self.post.reset_mock()
                ack = self.message(self.book(day=DAY + timedelta(days=index // 2)))
                self.program(answer)
                self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.UNKNOWN)
                ack.refresh_from_db()
                self.assertEqual((ack.status, ack.failure_code, ack.provider_message_id, ack.next_attempt_at),
                                 (MessageStatus.FAILED, OUTCOME_UNKNOWN, '', None))
                self.assertEqual(MessageAttempt.objects.get(message=ack).outcome, 'UNKNOWN')
                self.assertFalse(ack.markable_as_sent)
                self.assertEqual(send_message(ack.pk, now=NOW + timedelta(hours=1)).outcome, SendOutcome.NOT_PENDING)
                self.post.assert_called_once()

    def test_a_call_that_never_connected_is_tried_again_not_unknown(self):
        ack = self.message(self.book())
        self.program(connect_failure(), accepted())
        with self.assertLogs('communications.providers.interakt', 'WARNING'):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.RETRYING)
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=1)).outcome, SendOutcome.SENT)

    def test_a_worker_that_stops_after_interakt_accepts_never_resends_the_claim(self):
        ack = self.message(self.book())
        self.program(accepted())
        with mock.patch.object(sending, '_finish', side_effect=SystemExit), self.assertRaises(SystemExit):
            send_message(ack.pk, now=NOW)
        self.assertEqual(sending.recover_stuck_sends(now=NOW + timedelta(minutes=6)), [ack.pk])
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.failure_code), (MessageStatus.FAILED, OUTCOME_UNKNOWN))
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=7)).outcome, SendOutcome.NOT_PENDING)
        self.post.assert_called_once()

    def test_incomplete_settings_leave_the_message_pending_and_unsent(self):
        for changes in (dict(COMMUNICATIONS_INTERAKT_API_KEY=''),
                        dict(COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES={**NAMES, 'DEMO_ACKNOWLEDGEMENT': ''})):
            with self.subTest(changes=list(changes)):
                ack = self.message(self.book())
                with override_settings(**changes):
                    self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.BLOCKED)
                ack.refresh_from_db()
                self.assertEqual((ack.status, ack.attempt_count, ack.claimed_at), (MessageStatus.PENDING, 0, None))
        self.post.assert_not_called()

    def test_never_to_a_number_off_the_allow_list(self):
        ack = self.message(self.book())
        with override_settings(COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False,
                               COMMUNICATIONS_RECIPIENT_ALLOWLIST=['+971501234567']):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.BLOCKED)
        self.post.assert_not_called()

    def test_nothing_is_sent_while_sending_is_off(self):
        self.book()
        with override_settings(COMMUNICATIONS_SENDING_ENABLED=False):
            summary = tasks.run_dispatch(now=NOW)
        self.assertEqual((summary['held_back'], summary['outcomes']), (SendBlock.SENDING_DISABLED, {}))
        self.post.assert_not_called()

    @staticmethod
    def book_of(message):
        return message.booking


@override_settings(**THROUGH_INTERAKT)
class RequeueTests(FlowTestCase):
    """The operator's re-queue command, as it judges messages Interakt failed."""

    def failed(self, code, days_ahead=2):
        booking = self.book(day=indian_today() + timedelta(days=days_ahead), now=timezone.now())
        ack = self.message(booking)
        Message.objects.filter(pk=ack.pk).update(status=MessageStatus.FAILED, failed_at=timezone.now(),
                                                 failure_code=code, failure_reason='Refused', attempt_count=1)
        return Message.objects.get(pk=ack.pk)

    def test_rejected_credentials_may_be_put_back_once_fixed(self):
        self.assertIn(CREDENTIALS_REJECTED, requeue.RETRYABLE_CODES)
        self.assertEqual(requeue.verdict(self.failed(CREDENTIALS_REJECTED)), requeue.Verdict.ELIGIBLE)

    def test_interakt_s_other_codes_keep_their_verdicts(self):
        for code, expected in (('HTTP_429', requeue.Verdict.ELIGIBLE), ('NETWORK_ERROR', requeue.Verdict.ELIGIBLE),
                               ('NOT_CONFIGURED', requeue.Verdict.ELIGIBLE), ('TEMPLATE_MAPPING', requeue.Verdict.ELIGIBLE),
                               ('HTTP_400', requeue.Verdict.REFUSED_FOR_GOOD), ('HTTP_404', requeue.Verdict.REFUSED_FOR_GOOD),
                               (OUTCOME_UNKNOWN, requeue.Verdict.UNKNOWN_OUTCOME)):
            with self.subTest(code=code):
                # A slot holds three seats: a new day for every third booking keeps each one possible.
                days_ahead = 2 + Message.objects.filter(status=MessageStatus.FAILED).count() // 3
                self.assertEqual(requeue.verdict(self.failed(code, days_ahead)), expected)

    def test_the_listing_shows_interakt_s_codes_as_they_are(self):
        self.failed(CREDENTIALS_REJECTED)
        self.failed('HTTP_400')
        out, _error = run('communication_messages')
        self.assertIn(f'code={CREDENTIALS_REJECTED} [may be requeued]', out)
        self.assertIn('code=HTTP_400 [the provider refused the message itself: fix the cause first]', out)
        self.assertNotIn('META_ERROR', out)

    def test_no_verdict_names_a_provider(self):
        for verdict in requeue.Verdict:
            self.assertNotIn('Meta', verdict.label)
            self.assertNotIn('Interakt', verdict.label)
