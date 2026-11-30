"""
A booking's reschedule chain (bookings.models.BookingBase.rescheduled_from):
the bookings it replaced, the ones that replaced it, and where the
acknowledgement of the bookings before it stands -- so that only one goes per
chain (communications.planner, communications.rendering).
"""
from time import monotonic

from django.db.models import Exists, OuterRef, Prefetch, TextChoices, prefetch_related_objects

from bookings.models import DiagnosticBooking

from .models import (
    HANDED_OVER_STATUSES,
    LATE_RESULT_PREFIX,
    NO_OUTCOME,
    OUTCOME_UNKNOWN,
    AttemptOutcome,
    Message,
    MessageAttempt,
    MessageStatus,
    MessageStatusEvent,
    Step,
)


class EarlierAcknowledgement(TextChoices):
    """The acknowledgement of the bookings a booking replaced, all of them together."""
    NONE = 'NONE', 'No earlier booking'
    # Accepted by the provider, or later: the chain is acknowledged.
    ACCEPTED = 'ACCEPTED', 'Accepted for an earlier booking'
    # Being handed to the provider right now: not known yet.
    IN_FLIGHT = 'IN_FLIGHT', 'Being sent for an earlier booking'
    # The provider may have taken it, and nobody knows: for someone to check.
    UNKNOWN = 'UNKNOWN', 'Outcome unknown for an earlier booking'
    # Refused, cancelled or never sent: the chain is not acknowledged.
    NOT_ACCEPTED = 'NOT_ACCEPTED', 'Not accepted for any earlier booking'


class AcknowledgementScanExpired(Exception):
    """The recovery pass ran out of time to establish the earlier outcome."""


def _check_scan_time(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise AcknowledgementScanExpired


def earlier_bookings(booking, *, deadline=None):
    """The ids of the bookings ``booking`` replaced, the nearest first."""
    model = type(booking)
    ids, pk = [], booking.rescheduled_from_id
    while pk is not None and pk not in ids and pk != booking.pk:
        _check_scan_time(deadline)
        ids.append(pk)
        pk = model.objects.filter(pk=pk).values_list('rescheduled_from_id', flat=True).first()
    return ids


def later_bookings(booking):
    """The bookings that replaced ``booking``, the nearest first."""
    model = type(booking)
    found, current = [], booking
    while True:
        following = model.objects.select_related('slot', 'lead').filter(rescheduled_from=current).first()
        if following is None or following in found:
            return found
        found.append(following)
        current = following


def earlier_acknowledgement(booking, *, deadline=None):
    """Where the acknowledgement of the bookings ``booking`` replaced stands (an EarlierAcknowledgement)."""
    earlier = earlier_bookings(booking, deadline=deadline)
    if not earlier:
        return EarlierAcknowledgement.NONE
    field = 'diagnostic_booking' if isinstance(booking, DiagnosticBooking) else 'demo_booking'
    _check_scan_time(deadline)
    events = MessageStatusEvent.objects.filter(message_id=OuterRef('pk'))
    acks = list(Message.objects.filter(**{f'{field}__in': earlier}, template__step=Step.ACKNOWLEDGEMENT).annotate(
        archived_receipt=Exists(events.filter(status__in=(MessageStatus.DELIVERED, MessageStatus.READ))),
        archived_failure=Exists(events.filter(status=MessageStatus.FAILED, provider=OuterRef('provider'))),
        archived_event=Exists(events),
    ))
    if any(ack.status in HANDED_OVER_STATUSES or ack.delivered_at or ack.read_at or ack.archived_receipt for ack in acks):
        return EarlierAcknowledgement.ACCEPTED
    if any(ack.claimed_at is not None for ack in acks):
        return EarlierAcknowledgement.IN_FLIGHT
    _check_scan_time(deadline)
    prefetch_related_objects(acks, Prefetch('attempts', queryset=MessageAttempt.objects.order_by('number')))
    if any(_acknowledgement_uncertain(ack) for ack in acks):
        return EarlierAcknowledgement.UNKNOWN
    return EarlierAcknowledgement.NOT_ACCEPTED


def _late_outcome(ack, recovery, result):
    """Recognize the result of the recovered claim, never a separate later attempt."""
    return (
        recovery.error_code == NO_OUTCOME and result is not None
        and result.number == recovery.number + 1 and result.provider == recovery.provider == ack.provider
        and result.started_at == recovery.started_at
        and result.error_message.startswith(LATE_RESULT_PREFIX)
        and (
            (result.outcome == AttemptOutcome.ACCEPTED and ack.provider_message_id
             and result.provider_message_id == ack.provider_message_id)
            or (result.outcome == AttemptOutcome.FAILED and not result.provider_message_id)
        )
    )


def _acknowledgement_uncertain(ack):
    attempts = list(ack.attempts.all())
    last_recovery_settled = False
    for index, attempt in enumerate(attempts):
        if attempt.outcome != AttemptOutcome.UNKNOWN:
            continue
        next_attempt = attempts[index + 1] if index + 1 < len(attempts) else None
        if not _late_outcome(ack, attempt, next_attempt):
            return True
        last_recovery_settled = next_attempt is attempts[-1]
    if ack.failure_code == OUTCOME_UNKNOWN and not last_recovery_settled:
        return True
    accepted = [attempt for attempt in attempts if attempt.outcome == AttemptOutcome.ACCEPTED]
    if ack.is_delivery_failure and ack.archived_failure:
        # An archived failure only settles the accepted send identified by this row.
        return any(attempt.provider_message_id != ack.provider_message_id or attempt.provider != ack.provider
                   for attempt in accepted)
    return bool(ack.has_handoff_evidence or ack.archived_event or accepted)
