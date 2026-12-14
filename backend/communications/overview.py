"""
A booking's communication as the Hub shows it (Phase 3.1): the parent's
answer to the confirmation request, the booking's five tasks with their status
and moments, and its WhatsApp messages, each as WhatsApp shows it, with their
send attempts -- read-only, for whoever
communications.views lets see it.

Every code comes with its label, and every moment is ISO 8601; the Hub shows
them in Indian time. ``actions`` says what the caller could do next -- ask for
confirmation, record the parent's answer -- by the permissions they hold and
the rules the services apply, for the screens that offer those actions; this
module changes nothing.
"""
from collections import Counter

from django.db.models import Prefetch, TextChoices

from accounts.authz import has_app_permission
from bookings.coordination import slot_brief
from bookings.lifecycle import activity_state
from bookings.models import BookingStatus, NotConfirmedReason, ParentConfirmation
from bookings.scheduling import BOOKING_TIMEZONE_NAME

from . import outbox
from .formatting import whatsapp_message
from .models import (
    HANDED_OVER_STATUSES,
    OUTCOME_UNKNOWN,
    AttemptOutcome,
    Channel,
    MessageAttempt,
    MessageStatus,
    Step,
    TaskResolution,
    TaskStatus,
)
from .providers.base import valid_provider_message_id
from .rendering import Requirement, requirements
from .sending import INVALID_RECIPIENT

SEND_COMMUNICATIONS = 'accounts.send_lead_communications'
RECORD_CONFIRMATION = 'accounts.record_parent_confirmation'
# The tasks in the order the PRD's workflow runs them.
STEP_ORDER = {step: index for index, step in enumerate(Step.values)}


class MessageProblem(TextChoices):
    """What went wrong with a message, for the screens to flag; None when nothing did."""
    RETRYING = 'RETRYING', 'Refused for now: trying again'
    REFUSED = 'REFUSED', 'Refused by WhatsApp'
    INVALID_RECIPIENT = 'INVALID_RECIPIENT', 'Not an international WhatsApp number'
    OUTCOME_UNKNOWN = 'OUTCOME_UNKNOWN', 'Acceptance is unknown. Check before sending again.'


NEEDS_REVIEW = 'NEEDS_REVIEW'


def message_state(message):
    """Project historical status rows onto the outgoing acceptance workflow."""
    if message.channel == Channel.MANUAL_WHATSAPP:
        return MessageStatus.SENT, 'Sent manually'
    if message.failure_code == OUTCOME_UNKNOWN:
        return NEEDS_REVIEW, 'Needs review'
    if message.status in HANDED_OVER_STATUSES or message.is_delivery_failure:
        if message.provider == 'meta' and not valid_provider_message_id(message.provider_message_id):
            return NEEDS_REVIEW, 'Needs review'
        return MessageStatus.SENT, 'Simulated' if message.provider == 'console' else 'Sent'
    if message.status == MessageStatus.WAITING:
        return MessageStatus.PENDING, 'Pending'
    return message.status, message.get_status_display()


def message_status_counts(messages):
    """Count statuses using the same acceptance projection as the Hub."""
    counts = Counter(message_state(message)[1] for message in messages.only(
        'channel', 'status', 'provider', 'provider_message_id', 'failure_code',
    ).iterator())
    return ', '.join(f'{label} {count}' for label, count in sorted(counts.items())) or 'none'


def sent_at(message):
    """Use acceptance time when known, including for older Meta sends."""
    if message.provider != 'meta':
        return message.sent_at
    if message.queued_at is not None:
        return message.queued_at
    return next(
        (attempt.finished_at for attempt in message.attempts.all() if attempt.outcome == AttemptOutcome.ACCEPTED),
        None,
    )


def booking_communication(booking, now, user=None, request=None):
    """
    ``booking``'s communication in full (read with its slot, lead, lead's BDE,
    tutor and confirming account). A booking made before communications
    existed has no plan: ``planned`` is false and it has no tasks or messages.
    Nor has a Re-Demo (``redemo``, bookings.redemos): the BDE contacts its
    parent by hand, so nothing is ever sent for it. ``plan_status`` tells
    those apart from a plan still on its way from the outbox (PENDING) or
    whose event failed (FAILED) -- communications.outbox.PlanStatus.
    """
    redemo = _is_redemo(booking)
    tasks = sorted(
        booking.communication_tasks.select_related('owner', 'resolved_by'),
        key=lambda task: STEP_ORDER[task.step],
    )
    messages = list(
        booking.communication_messages.select_related(
            'template', 'template_version', 'created_by', 'sent_by',
        ).prefetch_related(
            Prefetch('attempts', queryset=MessageAttempt.objects.select_related('triggered_by').order_by('number')),
        ).order_by('created_at')
    )
    messages_by_step = {message.template.step: message for message in messages}
    return {
        'booking': _booking(booking, now),
        'timezone': BOOKING_TIMEZONE_NAME,
        'planned': bool(tasks),
        'plan_status': outbox.plan_status(booking, planned=bool(tasks)),
        'redemo': redemo,
        'parent_confirmation': parent_confirmation(booking),
        'tasks': [_task(task, now, messages_by_step.get(task.step)) for task in tasks],
        'messages': [_message(message, booking, now) for message in messages],
        'actions': _actions(booking, tasks, messages, now, user, request),
    }


def parent_confirmation(booking):
    """What the parent answered when asked to confirm ``booking``: when, recorded by whom, and why not."""
    reason = booking.not_confirmed_reason
    return {
        'status': booking.parent_confirmation,
        'label': ParentConfirmation(booking.parent_confirmation).label,
        'at': _when(booking.parent_confirmation_at),
        'by': _person(booking.parent_confirmation_by),
        'reason': {'code': reason, 'label': NotConfirmedReason(reason).label} if reason else None,
    }


def _booking(booking, now):
    lead = booking.lead
    return {
        'id': str(booking.id),
        'booking_type': booking.booking_type,
        'status': booking.status,
        'status_label': booking.get_status_display(),
        'slot': slot_brief(booking.slot, now),
        # Whether its tutor has started it (bookings.lifecycle), read-only.
        'activity_state': activity_state(booking, now),
        'started_at': booking.started_at.isoformat() if booking.started_at else None,
        'student_name': lead.student_name,
        'parent_name': lead.parent_name,
        'phone': f'{lead.phone_dial_code} {lead.phone_number}',
        'owner_bde': _person(lead.owner_bde),
        'tutor': _person(booking.assigned_tutor),
    }


def _task(task, now, message):
    resolution_label = task.get_resolution_display()
    if task.resolution in (TaskResolution.ACCEPTED, TaskResolution.SENT):
        resolution_label = 'Sent'
        if message is not None:
            status, label = message_state(message)
            if status in (MessageStatus.SENT, NEEDS_REVIEW):
                resolution_label = 'Accepted by Meta' if status == MessageStatus.SENT and message.provider == 'meta' else label
    return {
        'id': str(task.id),
        'step': task.step,
        'step_label': task.get_step_display(),
        'status': task.status,
        'status_label': task.get_status_display(),
        'resolution': task.resolution,
        'resolution_label': resolution_label,
        'owner_role': task.owner_role,
        'owner': _person(task.owner),
        'active_from': _when(task.active_from),
        'due_at': _when(task.due_at),
        'expires_at': _when(task.expires_at),
        # Still open past its target (the PRD's deadline); its window, expires_at, is what closes it as Missed.
        # Never the call: a reminder only, closed at its due_at as REMINDED, never Missed (planner.close_expired).
        'overdue': (
            task.status == TaskStatus.OPEN and task.step != Step.PRE_ACTIVITY_CALL
            and task.due_at is not None and task.due_at < now
        ),
        'resolved_at': _when(task.resolved_at),
        'resolved_by': _person(task.resolved_by),
    }


def _message(message, booking, now):
    step = message.template.step
    status, label = message_state(message)
    # Legacy provider failures describe a later delivery outcome. Keep them in the archive.
    show_failure = status != MessageStatus.SENT
    return {
        'id': str(message.id),
        'step': step,
        'step_label': Step(step).label,
        'status': status,
        'status_label': label,
        'channel': message.channel,
        'channel_label': message.get_channel_display(),
        'provider': message.provider,
        'accepted_by_meta': (
            status == MessageStatus.SENT and message.provider == 'meta' and message.channel == Channel.WHATSAPP
        ),
        'recipient_phone': message.recipient_phone,
        # The text as it went, or goes, exactly as WhatsApp shows it; empty while the message is Waiting.
        'text': _whatsapp_text(message),
        'waiting_for': _waiting_for(message, booking, now),
        'scheduled_for': _when(message.scheduled_for),
        'send_before': _when(message.send_before),
        'sent_at': _when(sent_at(message)) if status == MessageStatus.SENT else None,
        'failed_at': _when(message.failed_at) if show_failure else None,
        'cancelled_at': _when(message.cancelled_at),
        'attempt_count': message.attempt_count,
        'next_attempt_at': _when(message.next_attempt_at),
        'failure_code': message.failure_code if show_failure else '',
        'failure_reason': message.failure_reason if show_failure else '',
        'problem': _problem(message, status),
        'cancel_reason': (
            {'code': message.cancel_reason, 'label': message.get_cancel_reason_display()} if message.cancel_reason else None
        ),
        'created_by': _person(message.created_by),
        # Who sent it by hand (WhatsApp, sent manually): what they said they did, never what WhatsApp reported.
        'sent_by': _person(message.sent_by),
        'created_at': _when(message.created_at),
        'attempts': [
            {
                'number': attempt.number,
                'outcome': attempt.outcome,
                'outcome_label': attempt.get_outcome_display(),
                'channel': attempt.channel,
                'provider': attempt.provider,
                'started_at': _when(attempt.started_at),
                'finished_at': _when(attempt.finished_at),
                'error_code': attempt.error_code,
                'error_message': attempt.error_message,
                'retryable': attempt.retryable,
                'triggered_by': _person(attempt.triggered_by),
            }
            for attempt in message.attempts.all()
        ],
    }


def _whatsapp_text(message):
    """
    ``message`` in WhatsApp's own formatting -- the text the sending engine
    sends (sending.send_message) and the preview shows, never the template's
    **bold** markers -- from the version and values it was rendered with.
    """
    if message.template_version is None or not message.body:
        return ''
    return whatsapp_message(message.template_version.body, message.variables)


def _waiting_for(message, booking, now):
    """What a Waiting message still needs, as the planner checks it (communications.rendering), in order."""
    if message.status != MessageStatus.WAITING:
        return []
    body = message.template.current_version().body
    return [
        {'code': requirement, 'label': Requirement(requirement).label}
        for requirement, met in requirements(booking, message.template.step, body, now)
        if not met
    ]


def _problem(message, status):
    if status == NEEDS_REVIEW:
        problem = MessageProblem.OUTCOME_UNKNOWN
    elif status == MessageStatus.PENDING and message.next_attempt_at is not None:
        problem = MessageProblem.RETRYING
    elif status != MessageStatus.FAILED:
        return None
    elif message.failure_code == INVALID_RECIPIENT:
        problem = MessageProblem.INVALID_RECIPIENT
    else:
        problem = MessageProblem.REFUSED
    return {'code': problem.value, 'label': problem.label}


def _actions(booking, tasks, messages, now, user, request):
    """
    What ``user`` could do now, by the permissions they hold and the rules the
    services apply (the caller already sees the booking, so it is theirs to act
    on). While the parent has not answered: open their own WhatsApp with the
    confirmation request filled in -- writing nothing, so as often as they
    like, before and after they sent it -- and, once, say they sent it
    (services.mark_confirmation_request_sent: a booking with a plan, whose
    request no provider holds and nobody has marked yet). Record the answer
    until the slot starts or its tutor starts it, whichever comes first
    (booking_service.record_parent_confirmation). The 15-minute call is a
    reminder in the BDE's follow-ups (communications.followups): nothing is
    recorded on it, here or there. A Re-Demo's request is never offered here:
    its messages are the BDE's by hand from the Re-Demo itself, never
    recorded; its answer may be recorded.
    """
    def holds(permission):
        return user is not None and has_app_permission(user, permission, request)

    upcoming = (
        booking.status == BookingStatus.BOOKED and booking.started_at is None and booking.slot.starts_at > now
    )
    asking = (
        upcoming and booking.parent_confirmation == ParentConfirmation.AWAITING and not _is_redemo(booking)
        and holds(SEND_COMMUNICATIONS)
    )
    planned = any(task.step == Step.CONFIRMATION_REQUEST for task in tasks)
    request_message = next((message for message in messages if message.template.step == Step.CONFIRMATION_REQUEST), None)
    return {
        'open_whatsapp': asking,
        'mark_request_sent': (
            asking and planned and (request_message is None or request_message.markable_as_sent)
        ),
        'record_confirmation': upcoming and holds(RECORD_CONFIRMATION),
    }


def _is_redemo(booking):
    """Whether ``booking`` is a Re-Demo an administrator scheduled (a Demo naming its request)."""
    return bool(getattr(booking, 'redemo_for_id', None))


def _person(user):
    return {'id': str(user.pk), 'full_name': user.full_name or user.email} if user else None


def _when(value):
    return value.isoformat() if value else None
