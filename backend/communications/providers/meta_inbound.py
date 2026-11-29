"""
What parents write back, read out of Meta's webhook (the ``messages`` change of a
callback): the IncomingMessages it carries, and the review results Meta reports for
our templates (``message_template_status_update``), which are only logged.

Meta signs and delivers a callback once (communications.webhooks,
communications.providers.meta); status_updates has already refused a payload of the
wrong shape, so this reads leniently and never raises on shape. Nothing here keeps
anything: communications.inbound does, and nothing a parent wrote nor their number is
ever logged.
"""
import logging
import re
from dataclasses import dataclass

from .meta import WHATSAPP_OBJECT, _moment

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IncomingMessage:
    """One message a parent sent to the WhatsApp number, in the provider's webhook (communications.inbound)."""
    provider_message_id: str
    # The sender's number as "+<country code><number>" -- what a lead's phone_key holds.
    sender_phone: str
    # text, button, interactive, image, ...: the provider's own word for it.
    message_type: str
    # What the parent wrote or tapped; empty for a message that carries no text (a photo, a voice note).
    text: str = ''
    sent_at: object = None
    # The id of the message of ours this is a reply to, when the parent used WhatsApp's reply.
    in_reply_to: str = ''


# Message types a parent's reply never needs keeping: a reaction to a message, system notices, what WhatsApp
# could not read. Everything else is kept, with its text when it has any.
SKIPPED_MESSAGE_TYPES = frozenset({'reaction', 'system', 'unsupported', 'request_welcome'})
SENDER_NUMBER = re.compile(r'[1-9][0-9]{6,14}')
# What is kept of one reply: a WhatsApp text is at most 4096 characters.
REPLY_TEXT_LIMIT = 4096
# Meta's word for a template that can no longer be used as it is.
TEMPLATE_TROUBLE = frozenset({'REJECTED', 'PAUSED', 'DISABLED', 'FLAGGED', 'PENDING_DELETION', 'IN_APPEAL'})


def incoming_messages(payload, phone_number_id=''):
    """
    The IncomingMessages in a callback's parsed JSON ``payload``: what parents
    wrote to the number (``value.messages[]`` of a "messages" change). Reads
    leniently and never raises on shape -- it skips what it cannot make a
    message of: one with no sender number (WhatsApp hides it for a user who has
    a username), a reaction. A callback is per app, not per number: with
    ``phone_number_id`` given, only what was written to that number is kept.
    """
    found = []
    for change in _changes(payload):
        value = change.get('value')
        if change.get('field') != 'messages' or not isinstance(value, dict):
            continue
        metadata = value.get('metadata')
        written_to = metadata.get('phone_number_id') if isinstance(metadata, dict) else None
        if phone_number_id and written_to and str(written_to) != phone_number_id:
            continue
        items = value.get('messages')
        for item in items if isinstance(items, list) else []:
            message = _incoming(item)
            if message is not None:
                found.append(message)
    return found


def _incoming(item):
    if not isinstance(item, dict):
        return None
    wamid, sender, kind = item.get('id'), str(item.get('from') or ''), item.get('type')
    if not isinstance(wamid, str) or not wamid or not isinstance(kind, str) or kind in SKIPPED_MESSAGE_TYPES:
        return None
    if not SENDER_NUMBER.fullmatch(sender):
        return None
    context = item.get('context')
    return IncomingMessage(
        provider_message_id=wamid,
        sender_phone=f'+{sender}',
        message_type=kind[:30],
        text=_storable(_reply_text(item, kind))[:REPLY_TEXT_LIMIT],
        sent_at=_moment(item.get('timestamp')),
        in_reply_to=str(context.get('id') or '') if isinstance(context, dict) else '',
    )


def _storable(text):
    """``text`` as PostgreSQL will keep it: no NUL character, no lone surrogate a JSON escape can smuggle in."""
    return text.replace('\x00', '').encode('utf-8', 'ignore').decode('utf-8')


def _reply_text(item, kind):
    """What the parent wrote or tapped: a text, a template's quick-reply button, a reply button or list row."""
    def of(key, *path):
        value = item.get(key)
        for step in path:
            value = value.get(step) if isinstance(value, dict) else None
        return value if isinstance(value, str) else ''

    if kind == 'text':
        return of('text', 'body')
    if kind == 'button':
        return of('button', 'text') or of('button', 'payload')
    if kind == 'interactive':
        interactive = item.get('interactive')
        chosen = interactive.get(interactive.get('type')) if isinstance(interactive, dict) else None
        return chosen.get('title', '') if isinstance(chosen, dict) and isinstance(chosen.get('title'), str) else ''
    return ''


def log_template_updates(payload):
    """
    Write down what Meta says about our templates (field "message_template_status_update"): approved,
    rejected, paused. Nothing is changed -- an operator reads it. Returns how many it saw.
    """
    seen = 0
    for change in _changes(payload):
        value = change.get('value')
        if change.get('field') != 'message_template_status_update' or not isinstance(value, dict):
            continue
        seen += 1
        event = str(value.get('event') or '')[:40]
        name = str(value.get('message_template_name') or '')[:100]
        language = str(value.get('message_template_language') or '')[:20]
        reason = str(value.get('reason') or '')[:200]
        level = logging.WARNING if event.upper() in TEMPLATE_TROUBLE else logging.INFO
        logger.log(level, 'WhatsApp template %s (%s): %s%s', name, language, event or 'updated',
                   f' -- {reason}' if reason and reason != 'NONE' else '')
    return seen


def _changes(payload):
    """Every change of a callback's entries, whatever it is; none for a payload not of that shape."""
    if not isinstance(payload, dict) or payload.get('object') != WHATSAPP_OBJECT:
        return
    for entry in payload.get('entry') or []:
        for change in (entry.get('changes') or []) if isinstance(entry, dict) else []:
            if isinstance(change, dict):
                yield change
