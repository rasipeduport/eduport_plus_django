"""
The wire to Meta's WhatsApp Cloud API (Graph API): one call, its answer read,
and what each failure means for the message -- the part that decides whether a
message may be tried again, so it is careful about what is, and is not, known.

* Accepted: a 2xx answer carrying the message's id (the WAMID later webhooks
  name it by). Only that -- the answer says Meta took the request, not that
  anyone has the message; delivery is reported by webhook.
* Refused: an answer carrying Meta's error object (or a 429). The request was
  not processed, so it is safe to try again when Meta's own code says the
  failure is of the moment (TRANSIENT) or one an operator can mend -- an expired
  token, a template not yet approved -- while attempts remain (OPERATOR).
  Every other code fails the same way again and is final.
* Not sent: no connection was made at all (DNS, refused, connect timeout), so
  Meta never saw it: safe to try again.
* Anything else -- a read timeout, a connection dropped mid-answer, a 5xx
  with no error object, a 2xx that names no message -- may have reached
  Meta, which has no idempotency key: it is raised, and the sending engine
  records an unknown outcome and never sends it again by itself.

The token goes in one header and nowhere else: not in a log line, an error
text, an exception or a URL. Redirects are never followed.
"""
import re
from dataclasses import dataclass, field

import requests
from django.conf import settings
from requests import exceptions as req_exc
from urllib3 import exceptions as url_exc

GRAPH_URL = 'https://graph.facebook.com'
ERROR_TEXT_LIMIT = 1000
# What the settings must look like: Meta's ids are digits, its versions "v25.0", its tokens one unbroken string.
VERSION = re.compile(r'v\d{1,3}\.\d{1,2}')
NUMERIC_ID = re.compile(r'\d{5,32}')
# ASCII only: an HTTP header cannot carry anything else, so a token pasted with a smart quote would otherwise
# pass this check and then fail every send before a byte left.
TOKEN = re.compile(r'[\x21-\x7e]{20,}')

# Meta's error codes (support/error-codes), by what a retry can do. The number is Meta's `code`.
# Of the moment: throttling, an outage, "unknown error -- try again".
TRANSIENT = frozenset({'1', '2', '4', '17', '32', '613', '80007', '130429', '131000', '131016', '131056', '131057',
                       '133004', '2494100'})
# Not the message's fault and not the moment's: the token (0, 3, 10, 190, 200-299, 131005), the account or number
# (33, 100 -- most likely a wrong phone number id --, 368, 131031, 131042 billing, 131045, 133010) or a template
# not approved yet (132001) or paused (132015). Mended by an operator, so it is tried again for as long as
# attempts last -- and logged loudly.
OPERATOR = frozenset({'0', '3', '10', '33', '100', '131005', '131031', '131042', '131045', '133010', '132001',
                      '132015', '368'} | {str(code) for code in range(200, 300)} | {'190'})
UNSPECIFIED_ERROR = 'META_ERROR'


class MetaApiError(Exception):
    """An answer that cannot be read, or a failure that may have reached Meta: the outcome is unknown."""


class NotSent(Exception):
    """The request never reached Meta: no connection could be made."""


@dataclass(frozen=True)
class MetaConfig:
    # Never in a repr: a configuration printed by mistake must not print the token.
    access_token: str = field(repr=False)
    phone_number_id: str
    waba_id: str
    api_version: str

    @classmethod
    def from_settings(cls):
        return cls(
            access_token=(settings.COMMUNICATIONS_META_ACCESS_TOKEN or '').strip(),
            phone_number_id=(settings.COMMUNICATIONS_META_PHONE_NUMBER_ID or '').strip(),
            waba_id=(settings.COMMUNICATIONS_META_WABA_ID or '').strip(),
            api_version=(settings.COMMUNICATIONS_META_API_VERSION or '').strip(),
        )

    def sending_problems(self):
        """What is wrong with the settings sending needs; sentences, none when it can send."""
        problems = []
        if not self.access_token:
            problems.append('COMMUNICATIONS_META_ACCESS_TOKEN is not set.')
        elif not TOKEN.fullmatch(self.access_token):
            problems.append('COMMUNICATIONS_META_ACCESS_TOKEN does not look like an access token (one unbroken string).')
        if not self.phone_number_id:
            problems.append('COMMUNICATIONS_META_PHONE_NUMBER_ID is not set.')
        elif not NUMERIC_ID.fullmatch(self.phone_number_id):
            problems.append('COMMUNICATIONS_META_PHONE_NUMBER_ID must be the number id (digits only), '
                            'not the phone number itself.')
        if not VERSION.fullmatch(self.api_version):
            problems.append(f'COMMUNICATIONS_META_API_VERSION must look like "v25.0", not {self.api_version!r}.')
        return problems

    def waba_problem(self):
        """What is wrong with the optional account id -- read only by the operator commands, never needed to send."""
        if self.waba_id and not NUMERIC_ID.fullmatch(self.waba_id):
            return 'COMMUNICATIONS_META_WABA_ID must be the account id (digits only); the template commands cannot use it.'
        return ''


@dataclass(frozen=True)
class ApiAnswer:
    status: int
    body: object


def call(method, path, config, *, json=None, params=None, timeout):
    """
    One call to the Graph API: ``method`` ``path`` (after the version) with the
    token as a bearer. Returns the ApiAnswer, or raises NotSent when no
    connection could be made and MetaApiError for any other failure that may
    have reached Meta.
    """
    url = f'{GRAPH_URL}/{config.api_version}/{path.lstrip("/")}'
    try:
        response = requests.request(
            method, url,
            headers={'Authorization': f'Bearer {config.access_token}'},
            json=json, params=params,
            # Connecting is quick or never; the answer gets the whole allowance.
            timeout=(min(timeout, 5), timeout),
            allow_redirects=False,
        )
    except req_exc.ConnectionError as exc:
        if _never_connected(exc):
            raise NotSent(_scrub(f'Could not connect to Meta ({type(exc).__name__}).', config)) from None
        raise MetaApiError(_scrub(f'The connection to Meta failed mid-call ({type(exc).__name__}).', config)) from None
    except req_exc.RequestException as exc:
        # A timeout while reading, a reset: Meta may have the message.
        raise MetaApiError(_scrub(f'The call to Meta failed ({type(exc).__name__}).', config)) from None
    try:
        body = response.json()
    except ValueError:
        body = None
    return ApiAnswer(status=response.status_code, body=body)


def _never_connected(exc):
    """Whether ``exc`` is a failure before any connection existed -- DNS, refused, connect timeout."""
    if isinstance(exc, req_exc.ConnectTimeout):
        return True
    reason = exc.args[0] if exc.args else None
    reason = getattr(reason, 'reason', reason)
    return isinstance(reason, (url_exc.NewConnectionError, url_exc.NameResolutionError, url_exc.ConnectTimeoutError))


def error_of(answer):
    """The ``error`` object of a Graph API answer, or None when it carries none."""
    error = answer.body.get('error') if isinstance(answer.body, dict) else None
    return error if isinstance(error, dict) else None


def error_code(error):
    code = error.get('code')
    return str(code) if code not in (None, '') else UNSPECIFIED_ERROR


def error_text(error, config=None):
    """Meta's own description of a failure -- its message and details -- without anything secret."""
    data = error.get('error_data')
    details = data.get('details') if isinstance(data, dict) else None
    text = ' -- '.join(str(part) for part in (error.get('message'), details) if part)
    return _scrub(text, config)[:ERROR_TEXT_LIMIT]


def classify(code, http_status):
    """
    (retryable, operator): whether a refusal with Meta's ``code`` may be tried
    again, and whether an operator must act. Only what Meta's own codes say
    (or a 429) is retried: a server error with a code that does not say the
    message was refused is not known to be a refusal -- Meta may have taken it.
    """
    if code in OPERATOR:
        return True, True
    if code in TRANSIENT or http_status == 429:
        return True, False
    return False, False


def _scrub(text, config):
    """``text`` with the access token, should it ever appear, removed."""
    if config is not None and config.access_token:
        text = text.replace(config.access_token, '***')
    return text
