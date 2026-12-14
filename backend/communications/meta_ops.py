"""
What an operator does with Meta before and after going live
(manage.py whatsapp_check, manage.py whatsapp_templates): read what Meta
knows of the sending number and of our templates, and submit the templates for
approval. Nothing here sends a parent a message.

The calls are the Graph API's own, through communications.providers.meta_api
-- same token, same version, never logged -- and only ever made when an
operator runs one of those commands.
"""
from dataclasses import dataclass

from bookings.models import BookingType

from .models import AUTOMATED_MESSAGE_STEPS, MessageTemplate, template_key
from .providers import meta_api, meta_templates

OPS_TIMEOUT = 20
# Meta's own word for a template that can be sent.
APPROVED = 'APPROVED'
NUMBER_FIELDS = 'display_phone_number,verified_name,quality_rating,code_verification_status'
TEMPLATE_FIELDS = 'name,language,status,category'
TEMPLATE_PAGE = 100
# Pages of templates read at most: a WABA holds 250 templates at most.
TEMPLATE_PAGES = 5


class MetaOpsError(Exception):
    """Meta answered with an error, or not at all: the operator is told what it said."""


@dataclass(frozen=True)
class ExpectedTemplate:
    key: str
    version: int | None
    # None -- with the reason in ``problems`` -- for a template whose Meta settings cannot be mapped.
    ref: object
    payload: dict
    problems: list

    @property
    def broken(self):
        return self.ref is None


def expected_templates():
    """The latest local version of each automated template, as it would be submitted to Meta."""
    keys = sorted(template_key(kind, step) for kind in BookingType.values for step in AUTOMATED_MESSAGE_STEPS)
    templates = MessageTemplate.objects.in_bulk(keys)
    found = []
    for key in keys:
        template = templates.get(key)
        version = template.current_version() if template else None
        if version is None:
            found.append(ExpectedTemplate(key, None, None, None, ['No local template version. Apply migrations.']))
            continue
        try:
            built = meta_templates.submission(
                key, version.version, version.body, (version.provider_refs or {}).get('meta'),
            )
        except meta_templates.TemplateMappingError as exc:
            found.append(ExpectedTemplate(key, version.version, None, None, [str(exc)]))
            continue
        found.append(ExpectedTemplate(key, version.version, built['ref'], built['payload'], built['problems']))
    return found


def _get(path, config, params=None):
    answer = _call('GET', path, config, params=params)
    return answer.body


def _call(method, path, config, **kwargs):
    try:
        answer = meta_api.call(method, path, config, timeout=OPS_TIMEOUT, **kwargs)
    except meta_api.NotSent as exc:
        raise MetaOpsError(f'Could not reach Meta: {exc}') from None
    except meta_api.MetaApiError as exc:
        raise MetaOpsError(f'The call to Meta failed: {exc}') from None
    error = meta_api.error_of(answer)
    if error is not None:
        code = meta_api.error_code(error) or meta_api.UNSPECIFIED_ERROR
        raise MetaOpsError(f'Meta refused the call (code {code}).')
    if not 200 <= answer.status < 300 or not isinstance(answer.body, dict):
        raise MetaOpsError(f'Meta answered HTTP {answer.status} with nothing readable.')
    return answer


def sending_number(config=None):
    """What Meta says of the sending number: display number, verified name, quality rating, verification state."""
    config = config or meta_api.MetaConfig.from_settings()
    return _get(config.phone_number_id, config, {'fields': NUMBER_FIELDS})


def held_templates(config=None):
    """Our templates as Meta holds them: {(name, language): status}, for the WABA of COMMUNICATIONS_META_WABA_ID."""
    config = config or meta_api.MetaConfig.from_settings()
    if not config.waba_id:
        raise MetaOpsError('COMMUNICATIONS_META_WABA_ID is not set.')
    if config.waba_problem():
        raise MetaOpsError(config.waba_problem())
    found, after = {}, None
    for _page in range(TEMPLATE_PAGES):
        params = {'fields': TEMPLATE_FIELDS, 'limit': TEMPLATE_PAGE}
        if after:
            params['after'] = after
        body = _get(f'{config.waba_id}/message_templates', config, params)
        for item in body.get('data') or []:
            if isinstance(item, dict) and item.get('name'):
                found[(item['name'], item.get('language', ''))] = str(item.get('status') or '')
        paging = body.get('paging') or {}
        after = (paging.get('cursors') or {}).get('after') if paging.get('next') else None
        if not after:
            break
    return found


def template_states(expected=None, config=None):
    """
    [(ExpectedTemplate, status)] where status is Meta's word for it, '' when Meta has no such template, and
    None for a template that cannot be mapped (``broken``): Meta is not asked about it.
    """
    expected = expected_templates() if expected is None else expected
    held = held_templates(config)
    return [(item, None if item.broken else held.get((item.ref.name, item.ref.language), '')) for item in expected]


def submit(item, config=None):
    """Submit ``item`` (an ExpectedTemplate) to Meta for approval; returns Meta's answer (its id and status)."""
    config = config or meta_api.MetaConfig.from_settings()
    if not config.waba_id:
        raise MetaOpsError('COMMUNICATIONS_META_WABA_ID is not set.')
    if config.waba_problem():
        raise MetaOpsError(config.waba_problem())
    return _call('POST', f'{config.waba_id}/message_templates', config, json=item.payload).body
