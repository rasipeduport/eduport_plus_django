"""
How a parent message becomes one of Meta's approved templates.

WhatsApp does not take free text for a business-initiated message: every
message Eduport Plus starts goes through a template Meta has approved, its
{{placeholders}} filled by parameters. This maps one of ours onto one of
theirs, and the same code writes the text to submit for approval, so what is
sent and what was approved cannot drift apart.

The approved template of a MessageTemplateVersion is named, by default,

    its key in lower case          demo_acknowledgement   (version 1)
    ... and the version after it   demo_acknowledgement_v2

in COMMUNICATIONS_META_TEMPLATE_LANGUAGE, its parameters taken from the
placeholders of the body in the order they first appear. Any of it can be set
for a version in its ``provider_refs["meta"]``::

    {"name": "demo_acknowledgement", "language": "en_GB",
     "parameter_format": "positional", "parameters": ["demo_date", "demo_time", "bde_name"]}

Parameters go by name ("named", the default: Meta checks each against the
template, so a date can never land where a time belongs) or by position.

The time. Our templates write the zone after the time -- "{{demo_time}} IST" --
and a message for a student in another zone swaps in theirs
(communications.rendering.zoned). An approved template is fixed text, so the
zone cannot be swapped there: the time parameter carries it ("5:00 PM UAE"),
and the submitted template has no " IST" after the placeholder.

Values go in as plain text on one line (formatting.whatsapp_value), which is
what Meta requires of a parameter: no line breaks or tabs, no runs of spaces.
"""
import re
from dataclasses import dataclass

from django.conf import settings

from bookings.student_timezones import INDIAN_LABEL

from ..formatting import whatsapp_text, whatsapp_value
from ..rendering import PLACEHOLDER, ZONED_TIME, placeholders

NAMED = 'named'
POSITIONAL = 'positional'
PARAMETER_FORMATS = (NAMED, POSITIONAL)
# Meta's parameter names: lower-case letters and underscores.
PARAMETER_NAME = re.compile(r'[a-z][a-z_]*')
# What Meta takes of a template's body, and the category its messages belong to: each is about a class the
# parent booked, not an offer. Meta decides the category when it reviews, and may choose another.
BODY_LIMIT = 1024
CATEGORY = 'UTILITY'
LANGUAGE_CODE = re.compile(r'[a-z]{2,3}(?:_[A-Z]{2})?')

# Example values Meta asks for when a template is submitted, one per placeholder.
SAMPLE_VALUES = {
    'demo_date': 'Mon, 9 Nov 2026',
    'diagnostic_date': 'Mon, 9 Nov 2026',
    'demo_time': '5:00 PM IST',
    'diagnostic_time': '5:00 PM IST',
    'parent_name': 'Priya',
    'student_name': 'Aarav',
    'tutor_name': 'Anita',
    'meeting_link': 'https://meet.google.com/abc-defg-hij',
    'bde_name': 'Rahul',
    'bde_phone': '+919876543210',
}


class TemplateMappingError(Exception):
    """A message that cannot be put into its approved template: it would fail the same way again."""


@dataclass(frozen=True)
class TemplateRef:
    name: str
    language: str
    parameter_format: str
    # Our placeholder names, in the order the approved template takes them.
    parameters: tuple


def default_name(template_key, version):
    """The approved template's name when nothing says otherwise: the key, and the version after the first."""
    name = template_key.lower()
    return name if version == 1 else f'{name}_v{version}'


def template_ref(template_key, version, body, provider_ref=None):
    """The TemplateRef of version ``version`` of ``template_key`` written as ``body``; TemplateMappingError if malformed."""
    ref = provider_ref or {}
    if not isinstance(ref, dict):
        raise TemplateMappingError('The template\'s Meta settings are not an object.')
    parameter_format = ref.get('parameter_format') or settings.COMMUNICATIONS_META_PARAMETER_FORMAT
    if parameter_format not in PARAMETER_FORMATS:
        raise TemplateMappingError('The Meta parameter format must be named or positional.')
    parameters = ref.get('parameters')
    if parameters is None:
        parameters = placeholders(body)
    if not isinstance(parameters, (list, tuple)) or not all(isinstance(name, str) for name in parameters):
        raise TemplateMappingError('The template\'s parameters are not a list of placeholder names.')
    in_body = placeholders(body)
    unknown = [name for name in parameters if name not in in_body]
    if unknown:
        raise TemplateMappingError(f'Parameters not in the template: {", ".join(unknown)}.')
    left_out = [name for name in in_body if name not in parameters]
    if left_out:
        raise TemplateMappingError(f'Placeholders the parameters leave out: {", ".join(left_out)}.')
    if parameter_format == NAMED:
        bad = [name for name in parameters if not PARAMETER_NAME.fullmatch(name)]
        if bad:
            raise TemplateMappingError(f'Not a Meta parameter name (lower-case letters and underscores): {", ".join(bad)}.')
    name = ref.get('name') or default_name(template_key, version)
    language = ref.get('language') or settings.COMMUNICATIONS_META_TEMPLATE_LANGUAGE
    if not isinstance(language, str) or not LANGUAGE_CODE.fullmatch(language):
        raise TemplateMappingError('The template must use a valid Meta language code.')
    return TemplateRef(name=name, language=language, parameter_format=parameter_format, parameters=tuple(parameters))


def parameter_value(name, body, variables, verbatim=()):
    """
    What fills placeholder ``name`` for a message written from ``body`` with
    ``variables``, as one line of plain text. The time carries its zone when
    the template writes one after it. TemplateMappingError for a value the
    message does not have.

    A name in ``verbatim`` (a temporary password) goes exactly as given: plain
    text would swap its "_" for a look-alike the student could not type. It
    must be one unbroken string -- a parameter takes no line breaks or tabs.
    """
    value = variables.get(name)
    if not isinstance(value, str) or not value.strip():
        raise TemplateMappingError(f'No value for {name}.')
    if name in verbatim:
        if any(character.isspace() for character in value):
            raise TemplateMappingError(f'The value of {name} cannot go as it is: it holds spaces or line breaks.')
        return value
    for prefix in dict.fromkeys(match.group(2) for match in ZONED_TIME.finditer(body)):
        # Once, however many times the template writes the zone after the time.
        if name == f'{prefix}_time':
            value = f'{value} {variables.get(f"{prefix}_timezone") or INDIAN_LABEL}'
    return whatsapp_value(value)


def components(ref, body, variables, verbatim=()):
    """The ``components`` of Meta's template message: the body's parameters, or none for a template with none."""
    if not ref.parameters:
        return []
    values = [(name, parameter_value(name, body, variables, verbatim)) for name in ref.parameters]
    if ref.parameter_format == NAMED:
        parameters = [{'type': 'text', 'parameter_name': name, 'text': text} for name, text in values]
    else:
        parameters = [{'type': 'text', 'text': text} for _name, text in values]
    return [{'type': 'body', 'parameters': parameters}]


def send_payload(outgoing):
    """The JSON body of Meta's send-message call for ``outgoing`` (providers.base.OutgoingMessage)."""
    ref = template_ref(outgoing.template_key, outgoing.template_version, outgoing.body, outgoing.provider_ref)
    template = {'name': ref.name, 'language': {'code': ref.language}}
    parts = components(ref, outgoing.body, outgoing.variables, outgoing.verbatim)
    if parts:
        template['components'] = parts
    return {
        'messaging_product': 'whatsapp',
        'recipient_type': 'individual',
        'to': outgoing.to,
        'type': 'template',
        'template': template,
    }


# ------------------------------------------------------------- submission

def approved_text(body, ref):
    """
    ``body`` as the template to submit to Meta: WhatsApp's formatting, the
    zone after a time dropped (the parameter carries it) and, for positional
    parameters, each {{name}} numbered by its place in ``ref.parameters``.
    """
    text = whatsapp_text(ZONED_TIME.sub(lambda match: match.group(1), body))
    if ref.parameter_format == POSITIONAL:
        numbers = {name: index for index, name in enumerate(ref.parameters, start=1)}
        text = PLACEHOLDER.sub(lambda match: '{{%d}}' % numbers[match.group(1)], text)
    else:
        text = PLACEHOLDER.sub(lambda match: '{{%s}}' % match.group(1), text)
    return text


def submission(template_key, version, body, provider_ref=None):
    """
    The template to submit to Meta for version ``version`` of ``template_key``:
    the JSON body of ``POST /<WABA id>/message_templates``, plus any problem
    Meta would refuse it for (``problems``, as sentences).
    """
    ref = template_ref(template_key, version, body, provider_ref)
    text = approved_text(body, ref)
    component = {'type': 'BODY', 'text': text}
    if ref.parameters:
        samples = [SAMPLE_VALUES.get(name, name) for name in ref.parameters]
        if ref.parameter_format == NAMED:
            component['example'] = {'body_text_named_params': [
                {'param_name': name, 'example': sample} for name, sample in zip(ref.parameters, samples)
            ]}
        else:
            component['example'] = {'body_text': [samples]}
    problems = []
    if len(text) > BODY_LIMIT:
        problems.append(f'The body is {len(text)} characters; Meta takes at most {BODY_LIMIT}.')
    if re.match(r'\s*\{\{', text) or re.search(r'\}\}\s*$', text):
        problems.append('A parameter at the very start or end of the body: Meta refuses it.')
    return {
        'ref': ref,
        'payload': {
            'name': ref.name,
            'language': ref.language,
            'category': CATEGORY,
            'parameter_format': ref.parameter_format,
            'components': [component],
        },
        'problems': problems,
    }
