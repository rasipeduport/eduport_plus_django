"""
The WhatsApp provider parent messages go through, chosen by
COMMUNICATIONS_WHATSAPP_PROVIDER:

    none     the default: nothing is sent, messages stay Pending
    console  local development: messages are written to the log only
    meta     production: Meta's WhatsApp Cloud API, approved templates only
             (communications.providers.meta)
    interakt production: Interakt's public API, approved templates only
             (communications.providers.interakt)

A name not listed here is refused, never guessed (ImproperlyConfigured): the
system check warns (communications.W001) and the safety gate holds every
message back as MISCONFIGURED (communications.safety). A listed provider whose
own settings are incomplete -- meta without its token, interakt without its
key or template names -- is held back the same way (communications.W004).
"""
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .console import ConsoleProvider
from .interakt import InteraktProvider
from .meta import MetaCloudProvider
from .none import NoneProvider

PROVIDERS = {
    provider.name: provider for provider in (NoneProvider, ConsoleProvider, MetaCloudProvider, InteraktProvider)
}


def get_provider(name=None):
    """The provider named ``name`` -- by default the configured one. ImproperlyConfigured for an unknown name."""
    key = (settings.COMMUNICATIONS_WHATSAPP_PROVIDER if name is None else name or '').strip().lower()
    try:
        return PROVIDERS[key]()
    except KeyError:
        raise ImproperlyConfigured(
            'Unknown WhatsApp provider in COMMUNICATIONS_WHATSAPP_PROVIDER. '
            f'Choose one of: {", ".join(sorted(PROVIDERS))}.'
        ) from None
