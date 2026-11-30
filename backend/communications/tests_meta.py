"""
Sending through Meta's WhatsApp Cloud API (communications.providers.meta,
meta_api, meta_templates): which approved template a message goes through and
what fills it, what each answer of Meta's means for the message, and the whole
way from a booking to Meta acceptance with the real provider. Every call
Meta would have received is a mock: the token and ids here are test values and
nothing is ever sent -- an unmocked call fails the test.
"""
import json
from datetime import timedelta
from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings
from urllib3 import exceptions as url_exc

from bookings.booking_service import record_parent_confirmation
from bookings.models import ParentConfirmation
from bookings.tests_booking import DAY, NOW

from .formatting import whatsapp_message
from .models import (
    OUTCOME_UNKNOWN,
    Message,
    MessageAttempt,
    MessageStatus,
    Step,
    TaskResolution,
    TaskStatus,
)
from .prd_templates import TEMPLATES
from .providers import get_provider, meta_api, meta_templates
from .providers.base import OutgoingMessage
from .providers.meta import MetaCloudProvider
from .rendering import message_values, placeholders
from .safety import SendBlock, blocks_sending, configuration_problems, sending_block, sending_block_for_all
from . import sending
from .sending import SendOutcome, send_message
from .tests_sending import SENDING
from .tests_planning import CommunicationTestCase

ACCESS_TOKEN = 'EAAtesttoken' + 'x' * 40
PHONE_NUMBER_ID = '123456789012345'
WABA_ID = '987654321098765'
CONFIGURED = dict(
    COMMUNICATIONS_META_ACCESS_TOKEN=ACCESS_TOKEN,
    COMMUNICATIONS_META_PHONE_NUMBER_ID=PHONE_NUMBER_ID,
    COMMUNICATIONS_META_WABA_ID=WABA_ID,
    COMMUNICATIONS_META_API_VERSION='v25.0',
    COMMUNICATIONS_META_TEMPLATE_LANGUAGE='en',
    COMMUNICATIONS_META_PARAMETER_FORMAT='named',
)
THROUGH_META = {**SENDING, 'COMMUNICATIONS_WHATSAPP_PROVIDER': 'meta', **CONFIGURED}
SEND_URL = f'https://graph.facebook.com/v25.0/{PHONE_NUMBER_ID}/messages'
BODIES = {key: body for key, _type, _step, _name, body in TEMPLATES}


class Answer:
    """A response as ``requests`` hands it back."""

    def __init__(self, status_code, body=None, *, raw=None):
        self.status_code = status_code
        self.content = raw if raw is not None else (b'' if body is None else json.dumps(body).encode())

    def json(self, **kwargs):
        return json.loads(self.content, **kwargs)


def accepted(wamid='wamid.TEST1', **extra):
    return Answer(200, {'messaging_product': 'whatsapp', 'contacts': [{'input': '971', 'wa_id': '971'}],
                        'messages': [{'id': wamid, **extra}]})


def refused(code, status_code=400, message='Rejected', details=None, **extra):
    error = {'message': message, 'type': 'OAuthException', 'code': code, 'fbtrace_id': 'trace', **extra}
    if details:
        error['error_data'] = {'messaging_product': 'whatsapp', 'details': details}
    return Answer(status_code, {'error': error})


def connect_failure():
    reason = url_exc.NewConnectionError(None, 'Failed to establish a new connection')
    return requests.exceptions.ConnectionError(url_exc.MaxRetryError(None, SEND_URL, reason))


def dropped_mid_call():
    return requests.exceptions.ConnectionError(url_exc.ProtocolError('Connection aborted.', OSError('reset')))


def parent_values(prefix, zone=None):
    values = {
        f'{prefix}_date': 'Tue, 4 Nov 2026', f'{prefix}_time': '7:30 PM',
        'parent_name': 'Priya', 'student_name': 'Aarav', 'tutor_name': 'Anita',
        'meeting_link': 'https://meet.google.com/abc-defg-hij', 'bde_name': 'Anil', 'bde_phone': '+919000000001',
    }
    if zone:
        values[f'{prefix}_timezone'] = zone
    return values


def outgoing(key='DEMO_ACKNOWLEDGEMENT', zone=None, **changes):
    """The OutgoingMessage the sender builds for a message from ``key``'s version 1, valued like a booking's."""
    body = BODIES[key]
    values = parent_values(key.split('_')[0].lower(), zone)
    fields = dict(
        message_id='message-1', to='971501234567', text=whatsapp_message(body, message_values(body, values)),
        template_key=key, variables=message_values(body, values), body=body, template_version=1,
    )
    fields.update(changes)
    return OutgoingMessage(**fields)


class MappingTests(SimpleTestCase):
    def test_the_template_is_named_by_its_key_and_by_its_version_after_the_first(self):
        self.assertEqual(meta_templates.default_name('DEMO_ACKNOWLEDGEMENT', 1), 'demo_acknowledgement')
        self.assertEqual(meta_templates.default_name('DEMO_ACKNOWLEDGEMENT', 2), 'demo_acknowledgement_v2')

    @override_settings(**CONFIGURED)
    def test_parameters_are_sent_by_name_in_the_order_the_template_uses_them(self):
        payload = meta_templates.send_payload(outgoing())
        self.assertEqual(payload['messaging_product'], 'whatsapp')
        self.assertEqual((payload['type'], payload['to']), ('template', '971501234567'))
        self.assertEqual(payload['template']['name'], 'demo_acknowledgement')
        self.assertEqual(payload['template']['language'], {'code': 'en'})
        self.assertEqual(payload['template']['components'], [{'type': 'body', 'parameters': [
            {'type': 'text', 'parameter_name': 'demo_date', 'text': 'Tue, 4 Nov 2026'},
            {'type': 'text', 'parameter_name': 'demo_time', 'text': '7:30 PM IST'},
            {'type': 'text', 'parameter_name': 'bde_name', 'text': 'Anil'},
        ]}])

    @override_settings(**{**CONFIGURED, 'COMMUNICATIONS_META_PARAMETER_FORMAT': 'positional'})
    def test_positional_parameters_carry_no_names(self):
        parameters = meta_templates.send_payload(outgoing())['template']['components'][0]['parameters']
        self.assertEqual(parameters, [{'type': 'text', 'text': 'Tue, 4 Nov 2026'}, {'type': 'text', 'text': '7:30 PM IST'},
                                      {'type': 'text', 'text': 'Anil'}])

    @override_settings(**CONFIGURED)
    def test_a_student_in_another_zone_reads_their_own_in_the_time(self):
        parameters = meta_templates.send_payload(outgoing(zone='UAE'))['template']['components'][0]['parameters']
        self.assertEqual(parameters[1], {'type': 'text', 'parameter_name': 'demo_time', 'text': '7:30 PM UAE'})

    @override_settings(**CONFIGURED)
    def test_a_time_the_template_writes_without_a_zone_is_sent_as_it_is(self):
        body = 'Class at {{demo_time}} on {{demo_date}}'
        message = outgoing(body=body, variables={'demo_time': '7:30 PM', 'demo_date': 'Tue, 4 Nov 2026'})
        parameters = meta_templates.send_payload(message)['template']['components'][0]['parameters']
        self.assertEqual([entry['text'] for entry in parameters], ['7:30 PM', 'Tue, 4 Nov 2026'])

    @override_settings(**CONFIGURED)
    def test_the_zone_is_added_once_however_often_the_template_writes_it(self):
        body = 'Starts {{demo_time}} IST, and again at {{demo_time}} IST. Bye'
        parameters = meta_templates.send_payload(
            outgoing(body=body, variables={'demo_time': '7:30 PM'}))['template']['components'][0]['parameters']
        self.assertEqual([entry['text'] for entry in parameters], ['7:30 PM IST'])
        built = meta_templates.submission('DEMO_X', 1, body)
        self.assertEqual(built['payload']['components'][0]['text'], 'Starts {{demo_time}}, and again at {{demo_time}}. Bye')

    @override_settings(**CONFIGURED)
    def test_a_value_is_one_line_of_plain_text(self):
        message = outgoing(variables={**outgoing().variables, 'bde_name': 'Anil\n\tKumar   *the*  _best_'})
        parameters = meta_templates.send_payload(message)['template']['components'][0]['parameters']
        text = parameters[2]['text']
        self.assertNotRegex(text, r'[\n\t*_~`]|\s{2}')
        self.assertTrue(text.startswith('Anil Kumar'))

    @override_settings(**CONFIGURED)
    def test_a_version_after_the_first_goes_through_its_own_template_unless_told_otherwise(self):
        self.assertEqual(meta_templates.send_payload(outgoing(template_version=2))['template']['name'],
                         'demo_acknowledgement_v2')
        ref = {'name': 'approved_ack', 'language': 'en_GB', 'parameter_format': 'positional',
               'parameters': ['bde_name', 'demo_date', 'demo_time']}
        template = meta_templates.send_payload(outgoing(template_version=2, provider_ref=ref))['template']
        self.assertEqual((template['name'], template['language']), ('approved_ack', {'code': 'en_GB'}))
        self.assertEqual([entry['text'] for entry in template['components'][0]['parameters']],
                         ['Anil', 'Tue, 4 Nov 2026', '7:30 PM IST'])

    @override_settings(**CONFIGURED)
    def test_what_cannot_be_mapped_is_refused_with_the_reason(self):
        cases = (
            (dict(variables={'demo_date': 'Tue, 4 Nov 2026', 'demo_time': '7:30 PM'}), 'No value for bde_name.'),
            (dict(variables={**outgoing().variables, 'bde_name': '   '}), 'No value for bde_name.'),
            (dict(provider_ref={'parameters': ['demo_date', 'unknown']}), 'Parameters not in the template: unknown.'),
            (dict(provider_ref={'parameters': ['demo_date']}), 'Placeholders the parameters leave out: demo_time, bde_name.'),
            (dict(provider_ref={'parameter_format': 'carrier-pigeon'}), 'The Meta parameter format must be named or positional.'),
            (dict(provider_ref={'parameters': 'demo_date'}), 'not a list of placeholder names'),
            (dict(provider_ref=['name']), 'not an object'),
        )
        for changes, reason in cases:
            with self.subTest(changes=changes), self.assertRaisesMessage(meta_templates.TemplateMappingError, reason):
                meta_templates.send_payload(outgoing(**changes))

    @override_settings(**CONFIGURED)
    def test_a_template_with_no_placeholders_sends_no_components(self):
        template = meta_templates.send_payload(outgoing(body='Thank you.', variables={}))['template']
        self.assertNotIn('components', template)


class EveryTemplateTests(SimpleTestCase):
    """What the parent reads through Meta is what the Hub shows, for each of the eight messages."""

    @staticmethod
    def through_meta(message, parameter_format):
        """The approved template's text with the parameters of ``message`` put in, as WhatsApp would show it."""
        ref = meta_templates.template_ref(message.template_key, 1, message.body, message.provider_ref)
        text = meta_templates.approved_text(message.body, ref)
        parameters = meta_templates.components(ref, message.body, message.variables)[0]['parameters']
        for index, (name, entry) in enumerate(zip(ref.parameters, parameters), start=1):
            text = text.replace('{{%s}}' % (name if parameter_format == 'named' else index), entry['text'])
        return text

    def test_the_text_through_meta_equals_the_text_in_the_hub(self):
        for key in BODIES:
            for zone in (None, 'UAE'):
                for parameter_format in ('named', 'positional'):
                    with self.subTest(key=key, zone=zone, format=parameter_format), \
                            override_settings(**{**CONFIGURED, 'COMMUNICATIONS_META_PARAMETER_FORMAT': parameter_format}):
                        message = outgoing(key, zone)
                        self.assertEqual(self.through_meta(message, parameter_format), message.text)
                        self.assertNotIn('{{', self.through_meta(message, parameter_format))

    @override_settings(**CONFIGURED)
    def test_each_template_can_be_submitted_as_it_is(self):
        names = set()
        for key, body in BODIES.items():
            for parameter_format in ('named', 'positional'):
                with self.subTest(key=key, format=parameter_format):
                    built = meta_templates.submission(key, 1, body, {'parameter_format': parameter_format})
                    payload, component = built['payload'], built['payload']['components'][0]
                    self.assertEqual(built['problems'], [])
                    self.assertEqual((payload['category'], payload['language'], payload['parameter_format']),
                                     ('UTILITY', 'en', parameter_format))
                    self.assertRegex(payload['name'], r'^[a-z][a-z0-9_]*$')
                    names.add(payload['name'])
                    self.assertNotRegex(component['text'], r'\*\*|\}\} IST')
                    found = placeholders(component['text'])
                    if parameter_format == 'positional':
                        self.assertEqual(found, [str(number) for number in range(1, len(found) + 1)])
                        self.assertEqual(len(component['example']['body_text'][0]), len(found))
                    else:
                        self.assertEqual([entry['param_name'] for entry in component['example']['body_text_named_params']],
                                         found)
                        self.assertTrue(all(entry['example'] for entry in component['example']['body_text_named_params']))
        self.assertEqual(len(names), 8)

    @override_settings(**CONFIGURED)
    def test_a_body_meta_would_refuse_is_flagged(self):
        long = meta_templates.submission('DEMO_X', 1, 'Hi {{bde_name}}. ' + 'x' * 1100)
        self.assertIn('at most 1024', long['problems'][0])
        edge = meta_templates.submission('DEMO_X', 1, '{{bde_name}} says hello')
        self.assertIn('very start or end', edge['problems'][0])


class SendTests(SimpleTestCase):
    """MetaCloudProvider.send against mocked answers of the Graph API."""

    def setUp(self):
        patcher = mock.patch('communications.providers.meta_api.requests.request')
        self.request = patcher.start()
        self.addCleanup(patcher.stop)
        # Anything not programmed fails loudly: nothing here may reach Meta.
        self.request.side_effect = AssertionError('an unprogrammed call to Meta')
        override = override_settings(**CONFIGURED)
        override.enable()
        self.addCleanup(override.disable)

    def send(self, *results, message=None, timeout=7):
        self.request.side_effect = list(results) if results else AssertionError('an unprogrammed call to Meta')
        return MetaCloudProvider().send(message or outgoing(), timeout=timeout)

    def test_an_accepted_message_is_sent_with_its_id(self):
        result = self.send(accepted('wamid.OK', message_status='accepted'))
        self.assertEqual((result.accepted, result.status, result.provider_message_id),
                         (True, MessageStatus.SENT, 'wamid.OK'))

    def test_the_call_is_made_as_meta_documents_it(self):
        self.send(accepted())
        [call] = self.request.call_args_list
        self.assertEqual(call.args, ('POST', SEND_URL))
        self.assertEqual(call.kwargs['headers'], {'Authorization': f'Bearer {ACCESS_TOKEN}'})
        self.assertEqual(call.kwargs['json'], meta_templates.send_payload(outgoing()))
        self.assertEqual((call.kwargs['timeout'], call.kwargs['allow_redirects']), ((5, 7), False))
        # The token is in the header only.
        self.assertNotIn(ACCESS_TOKEN, json.dumps(call.kwargs['json']))
        self.assertNotIn(ACCESS_TOKEN, call.args[1])

    def test_a_template_held_or_paused_is_still_an_accepted_message_and_is_logged(self):
        for word in ('held_for_quality_assessment', 'paused'):
            with self.subTest(word=word), self.assertLogs('communications.providers.meta', 'WARNING'):
                result = self.send(accepted(message_status=word))
                self.assertTrue(result.accepted)

    def test_a_refusal_of_the_message_itself_is_final(self):
        for code in (131026, 131047, 132000, 132005, 132012, 132016, 131021, 130472, 131008):
            with self.subTest(code=code):
                result = self.send(refused(code, details='nope'))
                self.assertEqual((result.accepted, result.error_code, result.retryable), (False, str(code), False))
        self.assertEqual(result.error_message, 'Meta refused the send.')

    def test_a_refusal_of_the_moment_is_retryable(self):
        for code in (4, 17, 613, 80007, 130429, 131000, 131016, 131056, 133004, 2494100):
            with self.subTest(code=code):
                result = self.send(refused(code))
                self.assertEqual((result.error_code, result.retryable), (str(code), True))

    def test_what_only_an_operator_can_mend_is_retried_and_logged_loudly(self):
        for code in (190, 0, 10, 200, 299, 131005, 100, 33, 368, 131042, 131045, 133010, 132001, 132015):
            with self.subTest(code=code), self.assertLogs('communications.providers.meta', 'ERROR') as logs:
                result = self.send(refused(code, message='(#%s) Something to fix' % code))
                self.assertEqual((result.error_code, result.retryable), (str(code), True))
                self.assertIn('only an operator can fix', logs.output[0])

    def test_a_server_error_is_retried_only_when_meta_s_code_says_it_is_of_the_moment(self):
        for code in (2, 131016, 133004):
            with self.subTest(code=code):
                result = self.send(refused(code, status_code=503))
                self.assertEqual((result.error_code, result.retryable), (str(code), True))

    def test_a_server_error_with_a_code_that_does_not_say_refused_may_have_been_taken_and_is_never_resent(self):
        for code in (99999, 131026, 132000):
            with self.subTest(code=code), self.assertRaises(meta_api.MetaApiError):
                self.send(refused(code, status_code=500))

    def test_an_unknown_code_on_a_client_error_is_final(self):
        result = self.send(refused(99999, status_code=400))
        self.assertEqual((result.error_code, result.retryable), ('META_ERROR', False))

    def test_an_error_object_without_a_valid_code_is_ambiguous(self):
        for code in (None, True, {}, '04', '1e0', '+971501234567', ACCESS_TOKEN):
            with self.subTest(code_type=type(code).__name__), self.assertRaises(meta_api.MetaApiError):
                self.send(refused(code))

    def test_a_429_with_no_body_is_retryable_and_other_client_errors_final(self):
        self.assertEqual((self.send(Answer(429)).error_code, self.send(Answer(429)).retryable), ('HTTP_429', True))
        for code in (400, 401, 403, 404):
            with self.subTest(code=code):
                result = self.send(Answer(code))
                self.assertEqual((result.error_code, result.retryable), (f'HTTP_{code}', False))

    def test_nothing_that_may_have_reached_meta_is_ever_a_refusal(self):
        cases = (
            Answer(500), Answer(502, {'html': 'bad gateway'}), Answer(408), Answer(302),
            refused(2, status_code=408), refused(2, status_code=302), refused(2, status_code=200),
            Answer(429, raw=b'<html>unreadable</html>'), Answer(400, {'error': 'unreadable'}),
            Answer(200, {'messages': [{'id': 'first'}, {'id': 'second'}]}),
            Answer(200, {'messages': [{'id': 'maybe'}], 'success': False}),
            Answer(200, {'messages': [{'id': 'maybe'}], 'errors': [{'code': 2}]}),
            Answer(200, {'messages': [{}, {'id': 'second'}], 'error': {'code': 2}}),
            Answer(429, {'messages': [{}, {'id': 'second'}], 'error': {'code': 2}}),
            Answer(400, {'message_id': 'conflict', 'error': {'code': 2}}),
            Answer(429, {'error': {'code': 2}}),
            Answer(429, {'success': True, 'error': {'code': 2, 'message': 'Too many requests'}}),
            accepted('id', message_status='failed'), accepted('id', error={'code': 2}),
            Answer(200), Answer(200, {'messages': []}), Answer(200, {'messages': [{}]}),
            Answer(200, {'messages': [{'id': ''}]}), Answer(200, {'messages': 'x'}), Answer(200, ['not', 'a', 'dict']),
            requests.exceptions.ReadTimeout(), requests.exceptions.ChunkedEncodingError(), dropped_mid_call(),
            requests.exceptions.SSLError(), requests.exceptions.ConnectionError('somewhere'),
        )
        for case in cases:
            with self.subTest(case=repr(case)), self.assertRaises(meta_api.MetaApiError):
                self.send(case)

    def test_a_call_that_never_connected_is_safe_to_try_again(self):
        for failure in (connect_failure(), requests.exceptions.ConnectTimeout()):
            with self.subTest(failure=type(failure).__name__), self.assertLogs('communications.providers.meta', 'WARNING'):
                result = self.send(failure)
                self.assertEqual((result.accepted, result.error_code, result.retryable), (False, 'NETWORK_ERROR', True))

    def test_unknown_numeric_codes_never_enter_logs_or_diagnostics(self):
        phone = '6580000000'
        with self.assertLogs('communications.providers.meta', 'WARNING') as logs:
            for code in (phone, int(phone), '9999999999'):
                result = self.send(refused(code), message=outgoing(to=phone))
                self.assertEqual((result.error_code, result.retryable), ('META_ERROR', False))
        self.assertNotIn(phone, '\n'.join(logs.output))
        self.assertNotIn('9999999999', '\n'.join(logs.output))

    def test_provider_details_and_recipient_data_never_reach_send_logs_or_stored_errors(self):
        phone, body = '971501234567', 'Your private message body'
        private = f'{phone} {body} {ACCESS_TOKEN}'
        with self.assertLogs('communications.providers.meta', 'WARNING') as logs:
            result = self.send(refused(190, message=private, details=private), message=outgoing(text=body))
            self.send(refused(131056, message=private, details=private))
            self.send(connect_failure())
        with self.assertRaises(meta_api.MetaApiError) as invalid:
            self.send(refused(private, message=private))
        for value in (phone, body, ACCESS_TOKEN):
            self.assertNotIn(value, result.error_message)
            self.assertNotIn(value, ' '.join(logs.output))
            self.assertNotIn(value, str(invalid.exception))
        self.assertIn('code 190', ' '.join(logs.output))

    def test_a_message_that_cannot_be_mapped_is_final_and_never_reaches_meta(self):
        result = self.send(message=outgoing(variables={}))
        self.assertEqual((result.accepted, result.error_code, result.retryable), (False, 'TEMPLATE_MAPPING', False))
        self.request.assert_not_called()

    @override_settings(COMMUNICATIONS_META_ACCESS_TOKEN='')
    def test_without_credentials_nothing_is_called_and_the_message_is_not_lost(self):
        result = self.send()
        self.assertEqual((result.accepted, result.error_code, result.retryable), (False, 'NOT_CONFIGURED', True))
        self.assertIn('COMMUNICATIONS_META_ACCESS_TOKEN', result.error_message)
        self.request.assert_not_called()


class ConfigurationTests(SimpleTestCase):
    def problems(self, **changes):
        with override_settings(**{**THROUGH_META, **changes}):
            return [problem for check_id, problem in configuration_problems() if check_id == 'communications.W004']

    def test_complete_settings_have_no_problem_and_open_the_gate(self):
        with override_settings(**THROUGH_META):
            self.assertEqual(configuration_problems(), [])
            self.assertIsNone(sending_block_for_all())
            self.assertIsInstance(get_provider(), MetaCloudProvider)

    def test_each_missing_or_malformed_setting_is_named_and_holds_sending_back(self):
        cases = (
            (dict(COMMUNICATIONS_META_ACCESS_TOKEN=''), 'COMMUNICATIONS_META_ACCESS_TOKEN is not set'),
            (dict(COMMUNICATIONS_META_ACCESS_TOKEN='short'), 'does not look like an access token'),
            (dict(COMMUNICATIONS_META_ACCESS_TOKEN='has a space ' * 3), 'does not look like an access token'),
            (dict(COMMUNICATIONS_META_PHONE_NUMBER_ID=''), 'COMMUNICATIONS_META_PHONE_NUMBER_ID is not set'),
            (dict(COMMUNICATIONS_META_PHONE_NUMBER_ID='+971501234567'), 'not the phone number itself'),
            (dict(COMMUNICATIONS_META_API_VERSION='25'), 'must look like "v25.0"'),
            (dict(COMMUNICATIONS_META_API_VERSION=''), 'must look like "v25.0"'),
            (dict(COMMUNICATIONS_META_PARAMETER_FORMAT='numbered'), 'must be "named" or "positional"'),
            (dict(COMMUNICATIONS_META_TEMPLATE_LANGUAGE='English'), 'must be a Meta language code'),
        )
        for changes, text in cases:
            with self.subTest(changes=list(changes)):
                [problem] = self.problems(**changes)
                self.assertIn(text, problem)
                with override_settings(**{**THROUGH_META, **changes}):
                    self.assertEqual(sending_block_for_all(), SendBlock.MISCONFIGURED)

    def test_the_waba_id_is_optional_for_sending(self):
        self.assertEqual(self.problems(COMMUNICATIONS_META_WABA_ID=''), [])

    def test_a_malformed_waba_id_is_reported_but_never_holds_sending_back(self):
        with override_settings(**{**THROUGH_META, 'COMMUNICATIONS_META_WABA_ID': 'waba 123'}):
            [(check_id, problem)] = configuration_problems()
            self.assertEqual(check_id, 'communications.W006')
            self.assertIn('template commands cannot use it', problem)
            self.assertFalse(blocks_sending(check_id))
            self.assertIsNone(sending_block_for_all())

    def test_an_access_token_with_a_character_a_header_cannot_carry_is_refused_up_front(self):
        for token in ('EAA' + 'x' * 30 + '\u201d', 'EAA' + 'x' * 30 + '\u2026', 'EAA\u00e9' + 'x' * 30):
            with self.subTest(token=token):
                [problem] = self.problems(COMMUNICATIONS_META_ACCESS_TOKEN=token)
                self.assertIn('does not look like an access token', problem)

    def test_a_configuration_printed_by_mistake_does_not_print_the_token(self):
        self.assertNotIn(ACCESS_TOKEN, repr(meta_api.MetaConfig.from_settings()))
        with override_settings(**CONFIGURED):
            self.assertNotIn(ACCESS_TOKEN, repr(meta_api.MetaConfig.from_settings()))

    def test_the_provider_settings_are_not_asked_of_another_provider(self):
        with override_settings(**{**THROUGH_META, 'COMMUNICATIONS_WHATSAPP_PROVIDER': 'console',
                                  'COMMUNICATIONS_META_ACCESS_TOKEN': ''}):
            self.assertEqual(configuration_problems(), [])

    def test_sending_off_comes_first_and_the_recipient_is_still_checked(self):
        with override_settings(**{**THROUGH_META, 'COMMUNICATIONS_SENDING_ENABLED': False}):
            self.assertEqual(sending_block('+971501234567'), SendBlock.SENDING_DISABLED)
        with override_settings(**{**THROUGH_META, 'COMMUNICATIONS_ALLOW_ALL_RECIPIENTS': False,
                                  'COMMUNICATIONS_RECIPIENT_ALLOWLIST': ['+971501234567']}):
            self.assertIsNone(sending_block('+971501234567'))
            self.assertEqual(sending_block('+971501234568'), SendBlock.RECIPIENT_NOT_ALLOWED)


@override_settings(**THROUGH_META)
class FlowTestCase(CommunicationTestCase):
    """A booking taken all the way through the real provider, Meta's answers mocked."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch('communications.providers.meta_api.requests.request')
        self.request = patcher.start()
        self.addCleanup(patcher.stop)
        self.request.side_effect = AssertionError('an unprogrammed call to Meta')

    def program(self, *answers):
        self.request.side_effect = list(answers)

    def ack(self, booking):
        return Message.objects.select_related('task').get(
            pk=booking.communication_messages.get(template__step=Step.ACKNOWLEDGEMENT).pk)


class BookingToAcceptanceTests(FlowTestCase):
    def test_a_bookings_acknowledgement_is_recorded_as_sent_on_acceptance(self):
        booking = self.book()
        ack = self.ack(booking)
        self.assertEqual(ack.status, MessageStatus.PENDING)
        self.program(accepted('wamid.FLOW1', message_status='accepted'))

        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.SENT)

        [call] = self.request.call_args_list
        template = call.kwargs['json']['template']
        self.assertEqual(call.args, ('POST', SEND_URL))
        self.assertEqual(call.kwargs['json']['to'], booking.lead.phone_key[1:])
        self.assertEqual(template['name'], 'demo_acknowledgement')
        sent = {entry['parameter_name']: entry['text'] for entry in template['components'][0]['parameters']}
        self.assertEqual(set(sent), {'demo_date', 'demo_time', 'bde_name'})
        self.assertTrue(sent['demo_time'].endswith(' IST'))
        self.assertEqual(sent['bde_name'], self.bde.full_name)
        ack = self.ack(booking)
        self.assertEqual((ack.status, ack.provider, ack.provider_message_id, ack.task.resolution),
                         (MessageStatus.SENT, 'meta', 'wamid.FLOW1', TaskResolution.SENT))
        attempt = ack.attempts.get()
        self.assertEqual((attempt.outcome, attempt.provider_message_id, attempt.finished_at),
                         ('ACCEPTED', 'wamid.FLOW1', ack.sent_at))
        self.assertIsNotNone(ack.sent_at)
        self.assertIsNone(ack.queued_at)
        self.assertFalse(ack.status_events.exists())
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.NOT_PENDING)
        self.request.assert_called_once()

    def test_a_diagnostic_goes_through_its_own_template(self):
        booking = self.book('DIAGNOSTIC')
        self.program(accepted('wamid.DIAG'))
        send_message(self.ack(booking).pk, now=NOW)
        template = self.request.call_args.kwargs['json']['template']
        self.assertEqual(template['name'], 'diagnostic_acknowledgement')
        self.assertEqual([entry['parameter_name'] for entry in template['components'][0]['parameters']],
                         ['diagnostic_date', 'diagnostic_time', 'bde_name'])

    def test_the_confirmed_message_carries_the_tutor_the_link_and_the_bde_s_number(self):
        booking = self.ready(self.book())
        record_parent_confirmation(booking, ParentConfirmation.CONFIRMED, actor=self.bde, now=NOW)
        confirmed = Message.objects.get(pk=booking.communication_messages.get(template__step=Step.PARENT_CONFIRMATION).pk)
        self.assertEqual(confirmed.status, MessageStatus.PENDING)
        self.program(accepted('wamid.CONF'))
        send_message(confirmed.pk, now=NOW)
        template = self.request.call_args.kwargs['json']['template']
        sent = {entry['parameter_name']: entry['text'] for entry in template['components'][0]['parameters']}
        self.assertEqual(template['name'], 'demo_confirmed')
        self.assertEqual(sent['tutor_name'], self.tutor.full_name)
        self.assertEqual(sent['meeting_link'], 'https://meet.google.com/abc-defg-hij')
        self.assertEqual(sent['bde_phone'], self.bde.mobile_number)


class FailureFlowTests(FlowTestCase):
    def test_a_rate_limit_is_retried_after_a_minute_and_then_goes(self):
        ack = self.ack(self.book())
        self.program(refused(130429, status_code=429, message='(#130429) Rate limit hit'), accepted('wamid.LATER'))
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.RETRYING)
        ack = self.ack(self.book_of(ack))
        self.assertEqual((ack.status, ack.attempt_count, ack.failure_code), (MessageStatus.PENDING, 1, '130429'))
        self.assertEqual(ack.next_attempt_at, NOW + timedelta(minutes=1))
        # Not before it is due: no second call.
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(seconds=30)).outcome, SendOutcome.NOT_DUE)
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=1)).outcome, SendOutcome.SENT)
        ack = self.ack(self.book_of(ack))
        self.assertEqual((ack.status, ack.attempt_count, ack.provider_message_id), (MessageStatus.SENT, 2, 'wamid.LATER'))
        self.assertEqual(self.request.call_count, 2)

    def test_an_expired_token_is_tried_four_times_then_fails_with_a_safe_diagnostic(self):
        ack = self.ack(self.book())
        self.program(*[refused(190, status_code=401, message='(#190) Error validating access token')] * 4)
        now = NOW
        with self.assertLogs('communications.providers.meta', 'ERROR'):
            for expected in (SendOutcome.RETRYING, SendOutcome.RETRYING, SendOutcome.RETRYING, SendOutcome.FAILED):
                self.assertEqual(send_message(ack.pk, now=now).outcome, expected)
                now += timedelta(minutes=16)
        ack = self.ack(self.book_of(ack))
        self.assertEqual((ack.status, ack.attempt_count, ack.failure_code), (MessageStatus.FAILED, 4, '190'))
        self.assertIn('Check the Meta credentials or template setup.', ack.failure_reason)
        self.assertNotIn(ACCESS_TOKEN, ack.failure_reason)
        self.assertEqual(ack.task.status, TaskStatus.OPEN)

    def test_a_template_meta_has_not_approved_yet_is_not_a_lost_message(self):
        ack = self.ack(self.book())
        self.program(refused(132001, details='template name does not exist in the translation'))
        with self.assertLogs('communications.providers.meta', 'ERROR'):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.RETRYING)

    def test_a_permanent_refusal_is_final_at_once(self):
        ack = self.ack(self.book())
        self.program(refused(131026, details='Message undeliverable'))
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.FAILED)
        ack = self.ack(self.book_of(ack))
        self.assertEqual((ack.status, ack.failure_code, ack.attempt_count), (MessageStatus.FAILED, '131026', 1))
        self.assertFalse(ack.is_delivery_failure)

    def test_http_429_with_a_permanent_graph_refusal_is_never_retried(self):
        ack = self.ack(self.book())
        self.program(refused(131026, status_code=429, details='Message undeliverable'))
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.FAILED)
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.failure_code, ack.provider_message_id, ack.next_attempt_at),
                         (MessageStatus.FAILED, '131026', '', None))
        self.assertFalse(ack.attempts.get().retryable)
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=15)).outcome, SendOutcome.NOT_PENDING)
        self.request.assert_called_once()

    def test_a_timeout_is_an_unknown_outcome_and_never_sent_again(self):
        ack = self.ack(self.book())
        self.program(requests.exceptions.ReadTimeout())
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.UNKNOWN)
        ack = self.ack(self.book_of(ack))
        self.assertEqual((ack.status, ack.failure_code), (MessageStatus.FAILED, OUTCOME_UNKNOWN))
        self.assertEqual(MessageAttempt.objects.get(message=ack).error_code, 'PROVIDER_ERROR')
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(hours=1)).outcome, SendOutcome.NOT_PENDING)
        self.assertEqual(self.request.call_count, 1)

    def test_a_call_that_never_connected_is_tried_again_not_unknown(self):
        ack = self.ack(self.book())
        self.program(connect_failure(), accepted('wamid.NET'))
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.RETRYING)
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=1)).outcome, SendOutcome.SENT)

    def test_an_ambiguous_response_needs_review_and_is_never_retried(self):
        cases = (
            Answer(204),
            Answer(200, raw=b'{'),
            accepted(''),
            accepted('bad\ud800id'),
            accepted('id\x00'),
            accepted(42),
            accepted('x' * (Message._meta.get_field('provider_message_id').max_length + 1)),
            Answer(200, {'messages': [{}, {'id': 'maybe'}], 'error': {'code': 4}}),
            refused(2, status_code=408),
            refused(2, status_code=302),
            refused(2, status_code=504),
            Answer(429, {'messages': [{'id': 'maybe'}], 'error': {'code': 4}}),
        )
        for index, answer in enumerate(cases):
            with self.subTest(case=index, http_status=answer.status_code):
                self.request.reset_mock()
                ack = self.ack(self.book(day=DAY + timedelta(days=index // 2)))
                self.program(answer)
                self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.UNKNOWN)
                ack.refresh_from_db()
                self.assertEqual((ack.status, ack.failure_code, ack.provider_message_id, ack.sent_at,
                                  ack.next_attempt_at),
                                 (MessageStatus.FAILED, OUTCOME_UNKNOWN, '', None, None))
                self.assertEqual(ack.attempts.get().outcome, 'UNKNOWN')
                self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=15)).outcome, SendOutcome.NOT_PENDING)
                self.request.assert_called_once()

    def test_duplicate_json_fields_and_nested_contradictions_are_never_resent(self):
        responses = (
            Answer(503, raw=b'{"success":true,"success":false,"error":{"code":2,"message":"Later"}}'),
            Answer(400, raw=b'{"error":{"code":131026,"message":"Refused"},"error":{"code":2,"message":"Later"}}'),
            Answer(429, raw=b'{"error":{"code":131026,"code":2,"message":"Later"}}'),
            Answer(200, raw=b'{"messages":[{"id":"first","id":"second"}]}'),
            Answer(200, raw=b'{"messages":[],"messages":[{"id":"second"}]}'),
            Answer(200, raw=b'{"messages":[{"id":"might-have-sent","success":false}]}'),
            Answer(429, raw=b'{"error":{"code":2,"message":"Later","extra":NaN}}'),
        )
        for index, response in enumerate(responses):
            with self.subTest(response=index):
                self.request.reset_mock()
                ack = self.ack(self.book(day=DAY + timedelta(days=index // 2)))
                self.program(response)
                self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.UNKNOWN)
                ack.refresh_from_db()
                self.assertEqual((ack.failure_code, ack.provider_message_id, ack.next_attempt_at),
                                 (OUTCOME_UNKNOWN, '', None))
                self.assertEqual(ack.attempts.get().outcome, 'UNKNOWN')
                self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=15)).outcome, SendOutcome.NOT_PENDING)
                self.request.assert_called_once()

    def test_a_worker_that_stops_after_meta_accepts_never_resends_the_claim(self):
        ack = self.ack(self.book())
        self.program(accepted('opaque-id'))
        with mock.patch.object(sending, '_finish', side_effect=SystemExit), self.assertRaises(SystemExit):
            send_message(ack.pk, now=NOW)
        self.request.assert_called_once()
        ack.refresh_from_db()
        self.assertEqual((ack.status, ack.claimed_at, ack.provider_message_id, ack.sent_at),
                         (MessageStatus.PENDING, NOW, '', None))
        self.assertFalse(ack.attempts.exists())
        self.assertEqual(sending.recover_stuck_sends(now=NOW + timedelta(minutes=6)), [ack.pk])
        ack.refresh_from_db()
        self.assertEqual((ack.failure_code, ack.claimed_at, ack.provider_message_id, ack.sent_at),
                         (OUTCOME_UNKNOWN, None, '', None))
        self.assertEqual(ack.attempts.get().outcome, 'UNKNOWN')
        self.assertEqual(send_message(ack.pk, now=NOW + timedelta(minutes=7)).outcome, SendOutcome.NOT_PENDING)
        self.request.assert_called_once()

    def test_a_provider_id_is_opaque_and_may_fill_the_database_field(self):
        ack = self.ack(self.book())
        provider_id = 'opaque-/' + 'x' * (Message._meta.get_field('provider_message_id').max_length - 8)
        self.program(accepted(provider_id))
        self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.SENT)
        ack.refresh_from_db()
        self.assertEqual(ack.provider_message_id, provider_id)

    def test_unconfigured_credentials_leave_the_message_pending_and_unsent(self):
        ack = self.ack(self.book())
        with override_settings(COMMUNICATIONS_META_ACCESS_TOKEN=''):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.BLOCKED)
        ack = self.ack(self.book_of(ack))
        self.assertEqual((ack.status, ack.attempt_count, ack.claimed_at), (MessageStatus.PENDING, 0, None))
        self.request.assert_not_called()

    def test_never_to_a_number_off_the_allow_list(self):
        ack = self.ack(self.book())
        with override_settings(COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False, COMMUNICATIONS_RECIPIENT_ALLOWLIST=['+971501234567']):
            self.assertEqual(send_message(ack.pk, now=NOW).outcome, SendOutcome.BLOCKED)
        self.request.assert_not_called()

    @staticmethod
    def book_of(message):
        return message.booking
