"""
What parents write to the WhatsApp number (communications.InboundMessage).

Every message Eduport Plus starts is a template, and a parent answers it in
WhatsApp -- "Yes, confirmed" -- to the number Meta's Cloud API runs, which no
BDE reads in a phone. So the webhook keeps each reply (store) and the Hub
shows it beside the booking's own messages (replies_for): the lead's BDE and
the Admin, the same people who read the messages themselves.

Nothing is done with a reply by itself. A parent's "yes" is not a recorded
confirmation -- and a "no" would cancel a booking -- so recording the answer
stays the BDE's, from the same screen (booking_service.record_parent_
confirmation). A reply is kept once whatever number of times Meta delivers it,
matched to the message of ours it answers when the parent used WhatsApp's
reply, and removed after INBOUND_RETENTION. Neither its text nor the sender's
number is ever logged.
"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q, TextChoices
from django.utils import timezone

from bookings.models import Lead

from .models import InboundMessage, Message

# How long a reply is kept: a booking's follow-up is over long before.
INBOUND_RETENTION = timedelta(days=180)
# The most replies one booking's communication shows.
REPLIES_SHOWN = 50


class InboundResult(TextChoices):
    STORED = 'STORED', 'Kept'
    DUPLICATE = 'DUPLICATE', 'Reported before'
    # Answers nothing of ours and comes from nobody's lead: nothing is stored.
    IGNORED = 'IGNORED', 'Not from a parent of ours'


def store(provider, incoming, now=None):
    """
    Keep ``incoming`` (a providers.meta_inbound.IncomingMessage) from ``provider`` (its name) when it answers a
    message of ours or comes from a lead's number; returns an InboundResult. At most two reads decide it -- the
    message it names (by the unique provider id) and, only when that finds none, whether a lead has the sender's
    number (the lead table's phone index) -- and an ignored message writes nothing.
    """
    now = now or timezone.now()
    answered_id = None
    if incoming.in_reply_to:
        answered_id = Message.objects.filter(
            provider=provider, provider_message_id=incoming.in_reply_to,
        ).values_list('pk', flat=True).first()
    if answered_id is None and not Lead.objects.filter(phone_key=incoming.sender_phone).exists():
        return InboundResult.IGNORED
    try:
        with transaction.atomic():
            InboundMessage.objects.create(
                provider=provider,
                provider_message_id=incoming.provider_message_id,
                sender_phone=incoming.sender_phone,
                message_type=incoming.message_type,
                text=incoming.text,
                sent_at=incoming.sent_at,
                received_at=now,
                in_reply_to_id=answered_id,
            )
    except IntegrityError:
        return InboundResult.DUPLICATE
    return InboundResult.STORED


def replies_for(booking):
    """
    The replies ``booking``'s parent has sent since it was made, oldest first: those to one of its own
    messages, and those not tied to any message of ours from its lead's number.
    """
    messages = booking.communication_messages.values('pk')
    replies = InboundMessage.objects.filter(received_at__gte=booking.created_at).filter(
        Q(in_reply_to__in=messages) | Q(in_reply_to__isnull=True, sender_phone=booking.lead.phone_key)
    )
    return list(replies.select_related('in_reply_to__template').order_by('-received_at')[:REPLIES_SHOWN])[::-1]


def purge(now=None):
    """Remove replies older than INBOUND_RETENTION; returns how many."""
    now = now or timezone.now()
    deleted, _per_model = InboundMessage.objects.filter(received_at__lt=now - INBOUND_RETENTION).delete()
    return deleted
