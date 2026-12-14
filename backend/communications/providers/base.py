"""The outgoing WhatsApp provider interface."""
from dataclasses import dataclass, field

from ..models import Message, MessageAttempt, MessageStatus


def valid_provider_message_id(value):
    """An opaque, nonblank ID that can be stored with the message and attempt."""
    limit = min(model._meta.get_field('provider_message_id').max_length for model in (Message, MessageAttempt))
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
        return False
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


# A provider-neutral failure code: the provider rejected our credentials or API access (for Interakt, HTTP 401 or
# 403). A configuration failure, final for the sender -- every retry would be refused the same way -- and put back
# by an operator once the credentials are fixed (management command communication_messages).
CREDENTIALS_REJECTED = 'CREDENTIALS_REJECTED'


class ProviderError(Exception):
    """A provider used in a way it cannot be."""


class ProviderNotConfigured(ProviderError):
    """The ``none`` provider asked to send: no WhatsApp provider is configured."""


@dataclass(frozen=True)
class OutgoingMessage:
    """One message as a provider receives it."""
    # Ours (communications.Message): the client reference, for a provider that takes one.
    message_id: str
    # The parent's international number, digits only (formatting.whatsapp_number).
    to: str
    # The message in WhatsApp's formatting (formatting.whatsapp_message).
    text: str
    template_key: str
    # Placeholder values, for a provider that sends approved templates rather than text.
    variables: dict = field(default_factory=dict)
    # This provider's approved template for the version (MessageTemplateVersion.provider_refs).
    provider_ref: dict = field(default_factory=dict)
    # The wording the message was written from (MessageTemplateVersion.body, {{placeholders}} and all) and
    # its version number: what a provider that sends approved templates maps the values onto.
    body: str = ''
    template_version: int = 1
    # Placeholder names whose values go to the provider exactly as given -- a Learn temporary password --
    # never re-written as plain text (formatting.whatsapp_value would turn its "_" into a look-alike).
    verbatim: tuple = ()


@dataclass(frozen=True)
class SendResult:
    """What a provider did with one message: accepted it, or failed with a code."""
    accepted: bool
    # When accepted: SENT, with the provider message ID.
    status: str = ''
    provider_message_id: str = ''
    error_code: str = ''
    error_message: str = ''
    # When not accepted: whether trying again later may work.
    retryable: bool = False

    def __post_init__(self):
        if self.accepted and (self.status != MessageStatus.SENT or not valid_provider_message_id(self.provider_message_id)):
            raise ValueError('An accepted message needs Sent status and a valid provider message ID.')
        if not self.accepted and (self.status or not self.error_code):
            raise ValueError('A failed send has an error code and no status.')


class WhatsAppProvider:
    name = ''
    # Whether send() reaches anyone; a provider that does not leaves messages Pending.
    sends = True

    def send(self, message, timeout):
        """Hand ``message`` (an OutgoingMessage) to WhatsApp, waiting ``timeout`` seconds at most. Returns a SendResult."""
        raise NotImplementedError

    def configuration_problems(self):
        """What is wrong with this provider's own settings, as sentences; none when it can send."""
        return []
