"""
Send approved templates through Interakt (COMMUNICATIONS_WHATSAPP_PROVIDER=interakt).

Interakt is a WhatsApp Business Solution Provider: it holds the sending number
and its approved templates, and takes one HTTP call per message. That call is
all this uses -- no contacts, campaigns, inbox or webhooks. The planner, the
sending engine, its retries and its duplicate protection are the same for
every provider (communications.sending); this only turns one OutgoingMessage
into Interakt's call and reads Interakt's answer back as a SendResult.

The call, as Interakt documents it -- Interakt Public APIs, "Send Template"
(https://documenter.getpostman.com/view/14760594/2sA2r7zibM) and
https://www.interakt.shop/resource-center/how-to-send-whatsapp-templates-using-apis-webhooks/ ::

    POST https://api.interakt.ai/v1/public/message/
    Authorization: Basic <the Secret Key from Interakt > Settings > Developer Settings, as shown>
    Content-Type: application/json

    {"fullPhoneNumber": "971501234567", "callbackData": "<our message id>", "type": "Template",
     "template": {"name": "<template code name>", "languageCode": "en", "bodyValues": ["...", "..."]}}

    201 {"result": true, "message": "Message created successfully", "id": "<message id>"}
    429 {"result": false, "message": "Rate limit exceeded for this resource"}

UNVERIFIED until a restricted live call or Interakt confirms it: that the
Secret Key goes after "Basic " exactly as the dashboard shows it, with no
further encoding. Interakt's pages say "Authorization: Basic <API Key>" but
never say whether the dashboard key is already encoded. The settings check
(configuration_problems) only catches paste mistakes -- a "Basic " prefix,
spaces, non-ASCII characters, fewer than 16 characters -- not a wrong key: a
key Interakt refuses comes back as 401 or 403 on the first call.

``fullPhoneNumber`` is the number with its country code and no "+" -- the
digits every recipient already is here (formatting.whatsapp_number), so no
country code is ever guessed. ``callbackData`` (at most 512 characters) carries
our message id, which Interakt echoes in its webhooks and dashboard.

The template. Interakt fills an approved template's {{1}}, {{2}} ... from
``bodyValues`` in that order; named parameters are not documented. So the
values go by position, in the order the placeholders first appear in our
wording -- the same mapping, value cleaning and time zone handling the Meta
provider uses (meta_templates, positional). The approved template is named by
its Interakt code name:

* version 1 of each of the six automated templates: the name set in its
  COMMUNICATIONS_INTERAKT_TEMPLATE_<KEY> setting (settings.py);
* any version: ``provider_refs["interakt"]`` of the version, when it names one
  ({"name": ..., "language": ..., "parameters": [...]}).

A later version without its own Interakt name is refused rather than sent
through the template approved for an earlier wording.

What an answer means. Interakt has no idempotency key, so a call that may
have reached it is never repeated:

* Accepted: a 2xx answer with ``result`` true and a message id. Interakt has
  queued the message: it is Sent here, never Delivered or Read -- only
  webhooks report those, and none is collected.
* Refused, to try again while attempts last: 429 (Interakt's rate limit) or
  no connection made at all.
* Credentials rejected: 401 or 403. A configuration failure, not a moment's:
  every further call would be refused the same way until an operator fixes
  the key or the account's API access, so the message fails at once
  (CREDENTIALS_REJECTED, logged as an error) instead of being retried. Once
  the key is fixed, ``manage.py communication_messages --requeue-failed``
  puts those messages back.
* Refused for good: any other 4xx answer (but 408) that does not claim success.

No rate limit is assumed here: Interakt's limit depends on the account's
plan, and the dispatcher hands over at most 100 messages a minute for every
provider (communications.tasks). A 429 is retried after 1, 5 and 15 minutes.
* Anything else -- a read timeout, a connection dropped mid-call, 408, any
  5xx, a redirect, a 2xx without ``result`` true and a valid id, an answer that
  cannot be read -- raises: the sending engine records an unknown outcome and
  never sends that message again by itself.

The API key goes in one header and nowhere else: not in a log line, an error
text, an exception or a URL. Redirects are never followed.
"""
import logging
import re

import requests
from django.conf import settings
from requests import exceptions as req_exc
from urllib3 import exceptions as url_exc

from bookings.models import BookingType

from ..models import AUTOMATED_MESSAGE_STEPS, MessageStatus, template_key
from . import meta_templates
from .base import CREDENTIALS_REJECTED, SendResult, WhatsAppProvider, valid_provider_message_id

logger = logging.getLogger(__name__)

PROVIDER_NAME = 'interakt'
SEND_URL = 'https://api.interakt.ai/v1/public/message/'
# The templates sent through Interakt: the six automated ones. The two confirmation requests are sent by hand.
AUTOMATED_TEMPLATE_KEYS = tuple(
    template_key(booking_type, step) for booking_type in BookingType.values for step in AUTOMATED_MESSAGE_STEPS
)
SETTING_PREFIX = 'COMMUNICATIONS_INTERAKT_TEMPLATE_'
# The Secret Key is one unbroken string of printable ASCII: an HTTP header carries nothing else.
API_KEY = re.compile(r'[\x21-\x7e]{16,}')
# A template's code name: the part of its Interakt URL between "template/" and "/view".
TEMPLATE_NAME = re.compile(r'[A-Za-z0-9_.-]{1,512}')
# HTTP statuses: Interakt's rate limit ("not now"), and the API key or API access refused (a configuration failure).
RATE_LIMITED = 429
AUTH_REFUSED = (401, 403)


class InteraktApiError(Exception):
    """An answer that cannot be read, or a failure that may have reached Interakt: the outcome is unknown."""


class _NotSent(Exception):
    """The request never reached Interakt: no connection could be made."""


def setting_name(key):
    """The setting holding the Interakt template name of version 1 of ``key``."""
    return f'{SETTING_PREFIX}{key}'


def _template_names():
    names = getattr(settings, 'COMMUNICATIONS_INTERAKT_TEMPLATE_NAMES', None)
    return names if isinstance(names, dict) else {}


def _api_key():
    return (getattr(settings, 'COMMUNICATIONS_INTERAKT_API_KEY', '') or '').strip()


def _language():
    return (getattr(settings, 'COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE', '') or '').strip()


def configuration_problems():
    """What is wrong with the Interakt settings, as sentences naming the settings (never their values)."""
    problems = []
    api_key = _api_key()
    if not api_key:
        problems.append('COMMUNICATIONS_INTERAKT_API_KEY is not set.')
    elif api_key.lower().startswith('basic '):
        problems.append('COMMUNICATIONS_INTERAKT_API_KEY must be the Secret Key alone, without "Basic ".')
    elif not API_KEY.fullmatch(api_key):
        problems.append('COMMUNICATIONS_INTERAKT_API_KEY does not look like an Interakt Secret Key '
                        '(one unbroken string).')
    if not meta_templates.LANGUAGE_CODE.fullmatch(_language()):
        problems.append('COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE must be a WhatsApp language code such as "en".')
    names = _template_names()
    missing, malformed = [], []
    for key in AUTOMATED_TEMPLATE_KEYS:
        name = names.get(key)
        name = name.strip() if isinstance(name, str) else ''
        if not name:
            missing.append(setting_name(key))
        elif not TEMPLATE_NAME.fullmatch(name):
            malformed.append(setting_name(key))
    if missing:
        problems.append(f'No approved Interakt template name is set in: {", ".join(missing)}.')
    if malformed:
        problems.append('Not an Interakt template code name (letters, digits, "_", "." or "-"): '
                        f'{", ".join(malformed)}.')
    return problems


def template_ref(outgoing):
    """
    The approved Interakt template ``outgoing`` (providers.base.OutgoingMessage)
    goes through -- a meta_templates.TemplateRef with positional parameters --
    or TemplateMappingError when it has none or cannot be put into it.
    """
    ref = outgoing.provider_ref or {}
    if not isinstance(ref, dict):
        raise meta_templates.TemplateMappingError('The template\'s Interakt settings are not an object.')
    name = ref.get('name')
    if not name and outgoing.template_version == 1:
        name = _template_names().get(outgoing.template_key)
    name = name.strip() if isinstance(name, str) else ''
    if not TEMPLATE_NAME.fullmatch(name):
        raise meta_templates.TemplateMappingError(
            f'No Interakt template is set for version {outgoing.template_version} of {outgoing.template_key}.')
    return meta_templates.template_ref(
        outgoing.template_key, outgoing.template_version, outgoing.body,
        {**ref, 'name': name, 'language': ref.get('language') or _language(),
         'parameter_format': meta_templates.POSITIONAL},
    )


def send_payload(outgoing):
    """The JSON body of Interakt's send-template call for ``outgoing``; TemplateMappingError if it cannot be built."""
    ref = template_ref(outgoing)
    template = {'name': ref.name, 'languageCode': ref.language}
    values = [meta_templates.parameter_value(name, outgoing.body, outgoing.variables, outgoing.verbatim)
              for name in ref.parameters]
    if values:
        template['bodyValues'] = values
    return {
        'fullPhoneNumber': outgoing.to,
        'callbackData': outgoing.message_id,
        'type': 'Template',
        'template': template,
    }


class InteraktProvider(WhatsAppProvider):
    """Send approved templates through Interakt and return its synchronous acceptance or refusal."""
    name = PROVIDER_NAME

    def configuration_problems(self):
        return configuration_problems()

    def send(self, message, timeout):
        """
        Send the approved template ``message`` maps onto and return what
        Interakt did with it: a SendResult for an acceptance or a definite
        refusal; InteraktApiError for a call that may have reached Interakt
        without a definite answer (an unknown outcome, communications.sending).
        """
        problems = self.configuration_problems()
        if problems:
            return SendResult(accepted=False, error_code='NOT_CONFIGURED', error_message=' '.join(problems)[:1000],
                              retryable=True)
        try:
            payload = send_payload(message)
        except meta_templates.TemplateMappingError:
            return SendResult(accepted=False, error_code='TEMPLATE_MAPPING',
                              error_message='Check the Interakt template mapping.')
        try:
            status, body, empty = _post(payload, _api_key(), timeout)
        except _NotSent:
            logger.warning('WhatsApp (Interakt): message %s not sent, no connection.', message.message_id)
            return SendResult(accepted=False, error_code='NETWORK_ERROR', error_message='Could not connect to Interakt.',
                              retryable=True)
        return _result(status, body, empty, message)


def _post(payload, api_key, timeout):
    """
    One call to Interakt's send-template endpoint. Returns (HTTP status, JSON
    body or None, whether the answer was empty); raises _NotSent when no
    connection could be made and InteraktApiError for any other failure.
    """
    try:
        response = requests.post(
            SEND_URL,
            headers={'Authorization': f'Basic {api_key}', 'Content-Type': 'application/json'},
            json=payload,
            # Connecting is quick or never; the answer gets the whole allowance.
            timeout=(min(timeout, 5), timeout),
            allow_redirects=False,
        )
    except req_exc.ConnectionError as exc:
        if _never_connected(exc):
            raise _NotSent() from None
        raise InteraktApiError('The connection to Interakt failed mid-call.') from None
    except req_exc.RequestException:
        # A timeout while reading, a reset: Interakt may have the message.
        raise InteraktApiError('The call to Interakt failed before acceptance could be confirmed.') from None
    try:
        body = response.json(object_pairs_hook=_unique_object, parse_constant=_invalid_json_constant)
    except ValueError:
        body = None
    return response.status_code, body, not response.content


def _result(status, body, empty, message):
    """What Interakt's answer ``status`` / ``body`` means for ``message``: a SendResult, or InteraktApiError."""
    if 200 <= status < 300:
        if isinstance(body, dict) and body.get('result') is True and valid_provider_message_id(body.get('id')):
            return SendResult(accepted=True, status=MessageStatus.SENT, provider_message_id=body['id'])
        raise InteraktApiError(f'Interakt answered HTTP {status} without confirming acceptance with a message id.')
    # A redirect, a request timeout or a server error leaves open whether Interakt took the message.
    if not 400 <= status < 500 or status == 408:
        raise InteraktApiError(f'Interakt answered HTTP {status} without a definite send outcome.')
    if isinstance(body, dict) and (body.get('result') is True or 'id' in body):
        raise InteraktApiError(f'Interakt answered HTTP {status} with send result fields.')
    if status == RATE_LIMITED:
        logger.warning('WhatsApp (Interakt) rate-limited message %s (will be tried again).', message.message_id)
        return SendResult(accepted=False, error_code=f'HTTP_{status}', error_message='Interakt asked us to slow down.',
                          retryable=True)
    if status in AUTH_REFUSED:
        logger.error('WhatsApp (Interakt) rejected the credentials for message %s -- HTTP %s. A configuration '
                     'failure: not retried. Fix COMMUNICATIONS_INTERAKT_API_KEY or the account\'s API access, then '
                     're-queue the failed messages.', message.message_id, status)
        return SendResult(
            accepted=False, error_code=CREDENTIALS_REJECTED,
            error_message=(f'Interakt rejected the API key or the account\'s API access (HTTP {status}). Fix '
                           'COMMUNICATIONS_INTERAKT_API_KEY, then re-queue with manage.py communication_messages.'),
        )
    logger.warning('WhatsApp (Interakt) refused message %s -- HTTP %s%s.', message.message_id, status,
                   ', empty answer' if empty else '')
    return SendResult(accepted=False, error_code=f'HTTP_{status}', error_message='Interakt refused the send.')


def _never_connected(exc):
    """Whether ``exc`` is a failure before any connection existed -- DNS, refused, connect timeout."""
    if isinstance(exc, req_exc.ConnectTimeout):
        return True
    reason = exc.args[0] if exc.args else None
    reason = getattr(reason, 'reason', reason)
    return isinstance(reason, (url_exc.NewConnectionError, url_exc.NameResolutionError, url_exc.ConnectTimeoutError))


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InteraktApiError('Interakt returned JSON with duplicate object fields.')
        obj[key] = value
    return obj


def _invalid_json_constant(_value):
    raise InteraktApiError('Interakt returned a non-JSON numeric constant.')
