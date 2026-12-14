"""
Keeping a booking's communication in step with the booking (PRD 3.11).
The business code never calls these: it records a CommunicationEvent in the
transaction that changes the booking (communications.outbox), and the
outbox applies it afterwards through these, in a transaction of its own, as
of the moment the change happened -- so no failure here can undo a booking
change, and a booking that was never made leaves no event, task or message.
Each is idempotent: an event applied twice changes nothing more.

    plan_booking         a new booking: its five tasks, its acknowledgement
                         (unless a booking it replaced had one accepted) and
                         its confirmed message, Waiting -- none for a Re-Demo
                         (bookings.redemos), whose parent the BDE contacts by
                         hand, nor for the booking a move of it makes
    parent_confirmed     the confirmation request no longer needed; the
                         confirmed message checked again
    refresh_messages     a tutor assigned, changed or removed, or a Meet link
                         changed: the unsent messages checked again at once
    sender_contact_changed  a BDE's name or phone changed: the unsent
                         messages of their leads' upcoming bookings checked again
    lead_owner_changed   a lead given to another BDE: its bookings' open
                         tasks become theirs, the unsent messages checked again
    lead_timezone_changed  a lead's student time zone corrected: the unsent
                         messages, which show its bookings at the student's
                         time, checked again
    refresh_waiting      every minute (communications.tasks): Waiting messages
                         of bookings still to come checked again -- the
                         fallback for a change no hook sees
    acknowledgement_settled  an acknowledgement sent as its booking was moved
                         has its outcome: the booking that replaced it then
                         skips its own (accepted), sends it (refused), or keeps
                         waiting for someone to check (unknown)
    booking_cancelled    open tasks cancelled, unsent messages stopped
    booking_rescheduled  the old booking closed as above, the new one planned
                         from its own slot (the parent confirms again)
    booking_completed    the after-activity message, once
    close_expired        tasks and messages whose time ran out

Checking again makes a message Pending -- re-rendered from the booking as it
is now -- the moment it has everything it needs, and Waiting again if it lost
something; the sending engine checks again before it sends, as a fallback. A
message already handed over is never touched again: it is the history. Nor is
one a sender is handing over right now (claimed_at): the sender records what
the provider did and then closes it as the booking now requires
(communications.sending). A booking made before communications existed has no
plan, nor does a Re-Demo, and these leave it without one: nothing is ever
written to its parent.

Locks: every change here takes a booking's message rows before its task rows,
each in id order -- the order the sender takes them in -- so no two changes,
nor a change and a sender, ever wait on each other in a circle. The jobs and
the sender change messages without the booking's lock, so a message is
always read under its own row lock before it is written.
"""
import logging
from datetime import timedelta
from time import monotonic

from django.db import OperationalError, connection, transaction
from django.db.models import F, Q

from bookings.booking_service import BUSY_SQLSTATES, _locked_booking
from bookings.models import BOOKING_MODELS, CONDUCTED, BookingStatus, DiagnosticBooking, Lead

from .chain import AcknowledgementScanExpired, EarlierAcknowledgement, earlier_acknowledgement, later_bookings
from .models import (
    DELIVERY_FAILURES,
    HANDED_OVER_STATUSES,
    OUTCOME_UNKNOWN,
    UNSENT_STATUSES,
    AttemptOutcome,
    Channel,
    CommunicationTask,
    Message,
    MessageCancelReason,
    MessageStatus,
    MessageTemplate,
    OwnerRole,
    Step,
    TaskResolution,
    TaskStatus,
    template_key,
)
from .rendering import booking_values, is_ready, message_values, render, requirements

logger = logging.getLogger(__name__)

# The acknowledgement and the after-activity message go within 3 hours; the
# confirmation request is meant for 12 hours before the start, and the call
# opens 15 minutes before it.
ACKNOWLEDGEMENT_TARGET = timedelta(hours=3)
CONFIRMATION_REQUEST_LEAD = timedelta(hours=12)
CALL_LEAD = timedelta(minutes=15)
AFTER_ACTIVITY_TARGET = timedelta(hours=3)
# An after-activity message still unsent this long after completion is
# expired, never sent late -- one written while sending was off included --
# and its step is Missed with it (the task's expires_at).
AFTER_ACTIVITY_WINDOW = timedelta(hours=24)
# Waiting messages refresh_waiting checks again in one transaction.
REFRESH_CHUNK = 50


def booking_field(booking):
    """The column of ``booking``'s table in the communication tables, as a filter."""
    if isinstance(booking, DiagnosticBooking):
        return {'diagnostic_booking': booking}
    return {'demo_booking': booking}


def plan_booking(booking, now):
    """
    Give the new ``booking`` its five tasks and first messages. A booking a
    reschedule made gets no acknowledgement of its own when one for a booking
    it replaced was accepted; while that one is being sent, or its outcome is
    unknown, its own waits (rendering.Requirement.EARLIER_ACKNOWLEDGEMENT).
    """
    # A Re-Demo's parent hears from the BDE, by hand: no tasks, no messages.
    if getattr(booking, 'redemo_for_id', None):
        return {}
    # Planned already (its event applied again, communications.outbox): left as it is.
    planned = {task.step: task for task in CommunicationTask.objects.filter(**booking_field(booking))}
    if planned:
        return planned
    # Read again: a public booking sets the lead's owner with an UPDATE.
    lead = Lead.objects.select_related('owner_bde').get(pk=booking.lead_id)
    booking.lead = lead
    slot = booking.slot
    owner = lead.owner_bde
    # (active from, due, expires): the call is a reminder in the BDE's
    # follow-ups from 15 minutes before until the start, when it closes by
    # itself (close_expired); the after-activity step's are set on completion.
    # A booking made within 12 hours of its start has its confirmation request
    # due now, never at a moment already past.
    times = {
        Step.ACKNOWLEDGEMENT: (now, now + ACKNOWLEDGEMENT_TARGET, slot.starts_at),
        Step.CONFIRMATION_REQUEST: (now, max(now, slot.starts_at - CONFIRMATION_REQUEST_LEAD), slot.starts_at),
        Step.PARENT_CONFIRMATION: (now, slot.starts_at, slot.starts_at),
        Step.PRE_ACTIVITY_CALL: (slot.starts_at - CALL_LEAD, slot.starts_at, slot.ends_at),
        Step.AFTER_ACTIVITY: (None, None, None),
    }
    tasks = {
        step: CommunicationTask.objects.create(
            **booking_field(booking),
            step=step,
            owner_role=OwnerRole.BDE if owner else OwnerRole.ADMIN,
            owner=owner,
            active_from=active_from,
            due_at=due_at,
            expires_at=expires_at,
        )
        for step, (active_from, due_at, expires_at) in times.items()
    }
    if earlier_acknowledgement(booking) == EarlierAcknowledgement.ACCEPTED:
        _resolve(tasks[Step.ACKNOWLEDGEMENT], TaskStatus.DONE, TaskResolution.ALREADY_ACKNOWLEDGED, now)
    else:
        _add_message(booking, tasks[Step.ACKNOWLEDGEMENT], now, scheduled_for=now, send_before=slot.starts_at)
    _add_message(booking, tasks[Step.PARENT_CONFIRMATION], now, send_before=slot.starts_at)
    return tasks


def parent_confirmed(booking, now, actor=None):
    """
    The parent of ``booking`` has confirmed: asking them is no longer needed,
    and the confirmed message goes as soon as it has everything else.
    """
    field = booking_field(booking)
    _lock_unsent(booking)
    _cancel_messages(
        Message.objects.filter(**field, template__step=Step.CONFIRMATION_REQUEST),
        MessageCancelReason.NOT_NEEDED, now,
    )
    _update_tasks(
        CommunicationTask.objects.filter(**field, step=Step.CONFIRMATION_REQUEST, status=TaskStatus.OPEN),
        status=TaskStatus.DONE, resolution=TaskResolution.NOT_NEEDED,
        resolved_at=now, resolved_by=actor, updated_at=now,
    )
    refresh_messages(booking, now)


def refresh_messages(booking, now):
    """
    Something ``booking``'s unsent messages need changed -- the parent's
    answer, its tutor, its Meet link: check each of them again now. Neither
    the outbox nor the jobs hold the booking's lock, nor does the sender
    while it records a result: each message is locked first, in id order,
    and checked as it is then -- one cancelled meanwhile is left cancelled.
    """
    with transaction.atomic():
        messages = Message.objects.select_for_update(of=('self',)).filter(
            **booking_field(booking), status__in=(MessageStatus.WAITING, MessageStatus.PENDING),
        ).select_related('template').order_by('pk')
        for message in messages:
            refresh_message(message, booking, now)


def sender_contact_changed(bde, now):
    """
    ``bde``'s name or mobile number changed (Team): check again the unsent
    messages of their leads' bookings still to come, which sign with them.
    The messages are locked first, so one a booking change is cancelling at
    the same moment is seen cancelled, never written back.
    """
    for model in BOOKING_MODELS:
        field = 'diagnostic_booking' if model is DiagnosticBooking else 'demo_booking'
        messages = Message.objects.select_for_update(of=('self',)).filter(
            **{f'{field}__lead__owner_bde': bde, f'{field}__status': BookingStatus.BOOKED,
               f'{field}__slot__starts_at__gt': now},
            status__in=(MessageStatus.WAITING, MessageStatus.PENDING),
        ).select_related('template', f'{field}__slot', f'{field}__lead__owner_bde', f'{field}__assigned_tutor')
        for message in messages.order_by('pk'):
            refresh_message(message, getattr(message, field), now)


def lead_owner_changed(lead, now):
    """
    ``lead`` has a new owner BDE (bookings.ownership, through the outbox):
    its bookings' open tasks become theirs -- the owner as the lead has it
    when this runs -- and their unsent messages,
    which sign with the owner, are checked again. Messages are locked before
    tasks, in id order, as everywhere here.
    """
    _refresh_lead_messages(lead, now)
    _update_tasks(
        CommunicationTask.objects.filter(
            Q(diagnostic_booking__lead=lead) | Q(demo_booking__lead=lead), status=TaskStatus.OPEN,
        ),
        owner_role=OwnerRole.BDE, owner=lead.owner_bde, updated_at=now,
    )


def lead_timezone_changed(lead, now):
    """
    ``lead``'s student time zone was corrected (bookings.student_timezones,
    through the outbox): its bookings' unsent messages, which show
    the booking at the student's time, are checked again -- written again
    with the zone now, not only when one is sent. Nothing handed over changes.
    """
    _refresh_lead_messages(lead, now)


def lead_details_changed(lead, now):
    """The lead's names or contact were corrected (an outbox event, communications.outbox): refresh only unsent messages."""
    _refresh_lead_messages(lead, now)


def booking_cancelled(booking, now):
    """``booking`` was cancelled: nothing more is done or sent for it."""
    _close(booking, now, TaskResolution.BOOKING_CANCELLED, MessageCancelReason.BOOKING_CANCELLED)


def booking_rescheduled(old, new, now):
    """``old`` was moved to ``new``: ``old``'s communication stops and ``new`` gets its own."""
    _close(old, now, TaskResolution.BOOKING_RESCHEDULED, MessageCancelReason.BOOKING_RESCHEDULED)
    plan_booking(new, now)


def refresh_waiting(now, limit=1000, *, time_budget=2):
    """
    Check again the Waiting messages of bookings still to come -- booked
    ones before their window closes, completed ones' after-activity message:
    the fallback for a change no hook sees, such as a mobile number edited in
    the Django admin or a row changed by hand. The soonest due come first,
    ``limit`` of them per type, in short transactions of REFRESH_CHUNK, so a
    booking change's event never waits long behind this. Each is locked
    first, skipping one an applying event or a sender holds (that one
    refreshes or closes it itself), so nothing being closed is written back; only a message that changed
    is saved, and one that cannot be checked is logged and skipped, never
    stopping the rest. Stops at the elapsed-time budget and returns how many became Pending.
    """
    deadline = monotonic() + time_budget
    ready = 0
    for model in BOOKING_MODELS:
        if monotonic() >= deadline:
            break
        field = 'diagnostic_booking' if model is DiagnosticBooking else 'demo_booking'
        waiting = Message.objects.filter(
            Q(send_before__isnull=True) | Q(send_before__gt=now),
            status=MessageStatus.WAITING, claimed_at__isnull=True,
            **{f'{field}__status__in': (BookingStatus.BOOKED, *CONDUCTED)},
        )
        with transaction.atomic():
            _refresh_timeouts(deadline)
            ids = list(waiting.order_by('send_before', 'pk').values_list('pk', flat=True)[:limit])
        for start in range(0, len(ids), REFRESH_CHUNK):
            if monotonic() >= deadline:
                return ready
            ready += _refresh_chunk(waiting, field, ids[start:start + REFRESH_CHUNK], now, deadline)
    return ready


def acknowledgement_settled(message, now):
    """
    ``message``, an acknowledgement, has just had its outcome recorded
    (communications.sending). The bookings that replaced its booking -- moved
    while it was being sent -- act on it now: when it was accepted, their own
    acknowledgement is not needed; otherwise theirs is checked again, and goes
    once the earlier one is known not accepted, or keeps waiting while its
    outcome is unknown. Their messages are locked first, so one their own
    booking's change is closing at the same moment is seen closed.

    A move committed after this walk is checked by the periodic waiting refresh.
    """
    accepted = message.status in HANDED_OVER_STATUSES
    for booking in later_bookings(message.booking):
        acks = Message.objects.select_for_update(of=('self',)).filter(
            **booking_field(booking), template__step=Step.ACKNOWLEDGEMENT, claimed_at__isnull=True,
            status__in=(MessageStatus.WAITING, MessageStatus.PENDING),
        ).select_related('template')
        for ack in acks:
            if accepted:
                _suppress_acknowledgement(ack, now)
            else:
                refresh_message(ack, booking, now)


def _suppress_acknowledgement(message, now):
    _cancel_messages(Message.objects.filter(pk=message.pk), MessageCancelReason.NOT_NEEDED, now)
    CommunicationTask.objects.filter(pk=message.task_id, status=TaskStatus.OPEN).update(
        status=TaskStatus.DONE, resolution=TaskResolution.ALREADY_ACKNOWLEDGED,
        resolved_at=now, updated_at=now,
    )


def refresh_suppressed_acknowledgements(now, *, limit, time_budget):
    """Recheck a small, rotating batch of suppressed acknowledgements after dispatch."""
    deadline = monotonic() + time_budget
    minute = int(now.timestamp() // 60)
    models = tuple(BOOKING_MODELS)
    if minute % 2:
        models = models[::-1]
    ready = 0
    for model in models:
        if monotonic() >= deadline:
            break
        field = 'diagnostic_booking' if model is DiagnosticBooking else 'demo_booking'
        ready += _refresh_suppressed_acknowledgements(model, field, now, limit, deadline, minute // len(models))
    return ready


def _refresh_timeouts(deadline):
    """Apply short PostgreSQL lock and statement timeouts inside a refresh transaction."""
    if connection.vendor == 'postgresql':
        ms = max(1, int((deadline - monotonic()) * 1000))
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)",
                           [f'{min(250, ms)}ms', f'{min(25, ms)}ms'])


def _refresh_suppressed_acknowledgements(model, field, now, limit, deadline, rotation):
    bookings = model.objects.filter(
        status=BookingStatus.BOOKED, started_at__isnull=True, slot__starts_at__gt=now,
        rescheduled_from__isnull=False,
    ).filter(pk__in=CommunicationTask.objects.filter(
        step=Step.ACKNOWLEDGEMENT, status=TaskStatus.DONE, resolution=TaskResolution.ALREADY_ACKNOWLEDGED,
    ).values(field)).order_by('pk')
    with transaction.atomic():
        _refresh_timeouts(deadline)
        count = bookings.count()
        if not count or monotonic() >= deadline:
            return 0
        # Advance even if the earliest bookings remain suppressed on every pass.
        offset = (rotation * limit) % count
        batch = list(bookings[offset:offset + limit])
    ready = 0
    for booking in batch:
        if monotonic() >= deadline:
            break
        try:
            with transaction.atomic():
                _refresh_timeouts(deadline)
                if (earlier_acknowledgement(booking, deadline=deadline) == EarlierAcknowledgement.ACCEPTED
                        or monotonic() >= deadline):
                    continue
                booking = _locked_booking(booking)
                if booking.status != BookingStatus.BOOKED or booking.started_at or booking.slot.starts_at <= now:
                    continue
                earlier = earlier_acknowledgement(booking, deadline=deadline)
                if earlier != EarlierAcknowledgement.ACCEPTED and monotonic() < deadline:
                    ready += _restore_acknowledgement(booking, now, earlier)
        except AcknowledgementScanExpired:
            break
        except OperationalError as exc:
            if getattr(exc.__cause__, 'sqlstate', None) not in BUSY_SQLSTATES | {'57014'}:
                logger.error('Suppressed acknowledgement recovery failed for booking %s (%s).',
                             booking.pk, type(exc).__name__)
        except Exception as exc:
            logger.error('Suppressed acknowledgement recovery failed for booking %s (%s).', booking.pk, type(exc).__name__)
    return ready


def _restore_acknowledgement(booking, now, earlier):
    """Restore only a previously skipped acknowledgement that never went."""
    field = booking_field(booking)
    message = Message.objects.select_for_update(of=('self',)).select_related('template').filter(
        **field, template__step=Step.ACKNOWLEDGEMENT,
    ).first()
    task = CommunicationTask.objects.select_for_update().filter(**field, step=Step.ACKNOWLEDGEMENT).first()
    if task is None or (task.status, task.resolution) != (TaskStatus.DONE, TaskResolution.ALREADY_ACKNOWLEDGED):
        return False
    if message is not None and (
        message.status != MessageStatus.CANCELLED or message.cancel_reason != MessageCancelReason.NOT_NEEDED
        or message.has_handoff_evidence or message.claimed_at or message.failure_code == OUTCOME_UNKNOWN
        or message.status_events.exists()
        or message.attempts.filter(outcome__in=(AttemptOutcome.ACCEPTED, AttemptOutcome.UNKNOWN)).exists()
    ):
        return False
    task.status, task.resolution, task.resolved_at, task.resolved_by = TaskStatus.OPEN, '', None, None
    task.save(update_fields=['status', 'resolution', 'resolved_at', 'resolved_by', 'updated_at'])
    if message is None:
        message = _add_message(booking, task, now, scheduled_for=now, send_before=booking.slot.starts_at,
                               earlier_ack=earlier)
    else:
        message.status, message.cancel_reason, message.cancelled_at = MessageStatus.WAITING, '', None
        message.scheduled_for = now
        message.send_before = booking.slot.starts_at
        refresh_message(message, booking, now, save=False, earlier_ack=earlier)
        message.save()
    return message.status == MessageStatus.PENDING


def booking_completed(booking, now):
    """
    ``booking`` was completed: its after-activity message, written once however
    often this runs, and its steps that can no longer be done closed. The
    message goes within AFTER_ACTIVITY_WINDOW of completion or not at all.
    """
    close_expired(now, booking=booking)
    field = booking_field(booking)
    task = CommunicationTask.objects.filter(**field, step=Step.AFTER_ACTIVITY).first()
    if task is None:
        return None
    if task.status == TaskStatus.OPEN and task.active_from is None:
        task.active_from = now
        task.due_at = now + AFTER_ACTIVITY_TARGET
        # It runs out with its message's window: unsent by then, the step is Missed (close_expired), never
        # left open and Overdue for good.
        task.expires_at = now + AFTER_ACTIVITY_WINDOW
        task.save(update_fields=['active_from', 'due_at', 'expires_at', 'updated_at'])
    existing = Message.objects.filter(**field, template__step=Step.AFTER_ACTIVITY).first()
    return existing or _add_message(booking, task, now, scheduled_for=now, send_before=now + AFTER_ACTIVITY_WINDOW)


def close_expired(now, booking=None):
    """
    Tasks whose time ran out are Missed, and unsent messages past their window
    -- a retry left Pending included -- cancelled as expired; for ``booking``,
    or all. The pre-activity BDE call is a reminder only: it closes at the
    booking's scheduled start (its due_at), not at the end of its window, as
    done -- REMINDED, as of that moment however late this runs -- and never
    Missed, whether or not the BDE called, which nothing tracks. The booking
    itself is not touched: only its tutor's Start starts it. A message being
    sent, or one whose outcome is unknown, is left as it is
    (_cancel_messages). Returns (tasks closed, messages expired).
    """
    call = Q(step=Step.PRE_ACTIVITY_CALL)
    # An after-activity step written before it had an expiry of its own (expires_at NULL) runs out with its
    # message's window, counted from when it opened.
    unexpired_after = Q(step=Step.AFTER_ACTIVITY, expires_at__isnull=True, active_from__lte=now - AFTER_ACTIVITY_WINDOW)
    tasks = CommunicationTask.objects.filter(
        (call & Q(due_at__lte=now)) | (~call & Q(expires_at__lte=now)) | unexpired_after, status=TaskStatus.OPEN,
    )
    messages = Message.objects.filter(send_before__lte=now)
    if booking is not None:
        tasks = tasks.filter(**booking_field(booking))
        messages = messages.filter(**booking_field(booking))
    # Its own transaction when the scheduled job calls it; part of the completion event's when that applies it.
    with transaction.atomic():
        expired = _cancel_messages(messages, MessageCancelReason.EXPIRED, now)
        # Both kinds locked together, in id order, before either is written.
        list(tasks.select_for_update(of=('self',)).order_by('pk').values_list('pk', flat=True))
        calls = _update_tasks(
            tasks.filter(call), status=TaskStatus.DONE, resolution=TaskResolution.REMINDED, resolved_at=F('due_at'),
            updated_at=now,
        )
        others = _update_tasks(tasks.exclude(call), status=TaskStatus.MISSED, resolved_at=now, updated_at=now)
        return calls + others, expired


def refresh_message(message, booking, now, save=True, *, earlier_ack=None):
    """
    Bring an unsent ``message`` up to date with ``booking``: Pending, with its
    text rendered from the template's current version, when it has everything
    it needs; Waiting, with no text, while it does not. Messages past those two
    states, and one a sender is handing over, are left as they are.
    """
    if message.status not in (MessageStatus.WAITING, MessageStatus.PENDING) or message.claimed_at is not None:
        return message
    version = message.template.current_version()
    message.recipient_phone = booking.lead.phone_key
    if is_ready(requirements(booking, message.template.step, version.body, now, earlier_ack=earlier_ack)):
        values = booking_values(booking)
        message.status = MessageStatus.PENDING
        message.template_version = version
        message.body = render(version.body, values)
        message.variables = message_values(version.body, values)
    else:
        message.status = MessageStatus.WAITING
        message.template_version = None
        message.body = ''
        message.variables = {}
    if save:
        message.save(update_fields=['status', 'template_version', 'body', 'variables', 'recipient_phone', 'updated_at'])
    return message


def add_message(booking, step, now, **fields):
    """
    ``booking``'s message for ``step``, written now (its task must exist): see
    _add_message. For a step the planner does not write itself -- the
    confirmation request the BDE asks for (communications.services).
    """
    task = CommunicationTask.objects.get(**booking_field(booking), step=step)
    return _add_message(booking, task, now, **fields)


def record_sent_by_hand(booking, task, actor, now, message=None):
    """
    ``booking``'s message for ``task``'s step as ``actor`` sent it by hand,
    from their own WhatsApp, now (communications.services): ``message`` -- its
    row, unsent and held by no provider (Message.markable_as_sent) -- or a new
    one, never a second. Its text is the template's current version filled in
    from the booking, as the BDE was shown it; it is Sent (Channel.MANUAL_WHATSAPP)
    and nothing more, as nobody can know it was delivered or read; and its task
    is done as Sent manually. Locks: the caller holds the booking's and the
    message's.
    """
    if message is None:
        message = Message(
            **booking_field(booking),
            task=task,
            template=MessageTemplate.objects.get(key=template_key(booking.booking_type, task.step)),
            scheduled_for=now,
            send_before=booking.slot.starts_at,
        )
    version = message.template.current_version()
    values = booking_values(booking)
    message.recipient_phone = booking.lead.phone_key
    message.template_version = version
    message.body = render(version.body, values)
    message.variables = message_values(version.body, values)
    message.status = MessageStatus.SENT
    message.channel = Channel.MANUAL_WHATSAPP
    # No provider ever had it: a refused attempt stays in its attempts.
    message.provider = ''
    message.next_attempt_at = None
    # It was sent, by hand: what an earlier refused attempt said is history (its attempts), not the message's state.
    message.failed_at, message.failure_code, message.failure_reason = None, '', ''
    message.sent_at = now
    message.sent_by = actor
    if message.created_by_id is None:
        message.created_by = actor
    message.save()
    _update_tasks(
        CommunicationTask.objects.filter(pk=task.pk, status=TaskStatus.OPEN),
        status=TaskStatus.DONE, resolution=TaskResolution.MARKED_SENT,
        resolved_at=now, resolved_by=actor, updated_at=now,
    )
    return message


# ---------------------------------------------------------------- helpers

def _refresh_lead_messages(lead, now):
    """Every unsent message of ``lead``'s bookings checked again, each locked first, in id order."""
    for model in BOOKING_MODELS:
        field = 'diagnostic_booking' if model is DiagnosticBooking else 'demo_booking'
        messages = Message.objects.select_for_update(of=('self',)).filter(
            **{f'{field}__lead': lead}, status__in=(MessageStatus.WAITING, MessageStatus.PENDING),
        ).select_related('template', f'{field}__slot', f'{field}__lead__owner_bde', f'{field}__assigned_tutor')
        for message in messages.order_by('pk'):
            refresh_message(message, getattr(message, field), now)


def _add_message(booking, task, now, *, scheduled_for=None, send_before=None, created_by=None, earlier_ack=None):
    template = MessageTemplate.objects.get(key=template_key(booking.booking_type, task.step))
    message = Message(
        **booking_field(booking),
        task=task,
        template=template,
        recipient_phone=booking.lead.phone_key,
        scheduled_for=scheduled_for,
        send_before=send_before,
        created_by=created_by,
    )
    refresh_message(message, booking, now, save=False, earlier_ack=earlier_ack)
    message.save()
    return message


def _refresh_chunk(waiting, field, ids, now, deadline):
    """refresh_waiting for the messages ``ids`` among ``waiting``, in one transaction; returns how many became Pending."""
    ready = 0
    with transaction.atomic():
        _refresh_timeouts(deadline)
        messages = waiting.select_for_update(of=('self',), skip_locked=True).filter(pk__in=ids).select_related(
            'template', f'{field}__slot', f'{field}__lead__owner_bde', f'{field}__assigned_tutor',
        ).order_by('send_before', 'pk')
        for message in messages:
            if monotonic() >= deadline:
                break
            try:
                with transaction.atomic():
                    _refresh_timeouts(deadline)
                    booking = getattr(message, field)
                    earlier = None
                    if message.template.step == Step.ACKNOWLEDGEMENT and booking.rescheduled_from_id:
                        earlier = earlier_acknowledgement(booking, deadline=deadline)
                    if (earlier == EarlierAcknowledgement.ACCEPTED and booking.status == BookingStatus.BOOKED
                            and booking.started_at is None and booking.slot.starts_at > now):
                        _suppress_acknowledgement(message, now)
                        continue
                    before = (message.status, message.body, message.variables, message.template_version_id,
                              message.recipient_phone)
                    if earlier is None:
                        refresh_message(message, booking, now, save=False)
                    else:
                        refresh_message(message, booking, now, save=False, earlier_ack=earlier)
                    after = (message.status, message.body, message.variables, message.template_version_id,
                             message.recipient_phone)
                    if after != before:
                        message.save(update_fields=[
                            'status', 'template_version', 'body', 'variables', 'recipient_phone', 'updated_at',
                        ])
                        ready += message.status == MessageStatus.PENDING
            except AcknowledgementScanExpired:
                break
            except Exception as exc:  # One message's trouble never stops the rest.
                logger.error('Waiting message %s could not be checked again (%s).', message.pk, type(exc).__name__)
    return ready


def _lock_unsent(booking):
    """Lock ``booking``'s messages not yet handed over, in id order, before a change writes any of them or a task."""
    list(Message.objects.select_for_update(of=('self',)).filter(
        **booking_field(booking), status__in=UNSENT_STATUSES,
    ).order_by('pk').values_list('pk', flat=True))


def _update_tasks(tasks, **fields):
    """Write ``fields`` to ``tasks`` (a queryset), locked first in id order; returns how many were written."""
    locked = list(tasks.select_for_update(of=('self',)).order_by('pk').values_list('pk', flat=True))
    return tasks.filter(pk__in=locked).update(**fields)


def _close(booking, now, resolution, cancel_reason):
    field = booking_field(booking)
    _cancel_messages(Message.objects.filter(**field), cancel_reason, now)
    _update_tasks(
        CommunicationTask.objects.filter(**field, status=TaskStatus.OPEN),
        status=TaskStatus.CANCELLED, resolution=resolution, resolved_at=now, updated_at=now,
    )


def _cancel_messages(messages, reason, now):
    """
    Cancel those of ``messages`` not yet handed over; the rest are history. One
    a sender is handing over is left to it (communications.sending) -- but
    locked first, with the rest: a sender recording its outcome at this moment
    holds it, so this waits for that and then cancels it if it failed, and a
    sender that records its outcome after this waits for this to commit, and
    then sees why it is no longer needed. Either way a refused message never
    ends Failed -- retryable -- on a booking that no longer wants it.

    A message whose outcome is unknown is not cancelled either: the provider
    may have taken it, so it stays as it is, for someone to check -- and a
    booking that replaced its booking never sends a second acknowledgement
    on the strength of a cancellation that would hide that. Nor is a delivery
    failure (DELIVERY_FAILURES): the provider took it and could not deliver
    it, which stays on record for the BDE to follow up.
    """
    unsent = messages.filter(status__in=UNSENT_STATUSES).exclude(
        status=MessageStatus.FAILED, failure_code=OUTCOME_UNKNOWN,
    ).exclude(DELIVERY_FAILURES)
    locked = list(unsent.select_for_update(of=('self',)).order_by('pk').values_list('pk', flat=True))
    return unsent.filter(pk__in=locked, claimed_at__isnull=True).update(
        status=MessageStatus.CANCELLED, cancel_reason=reason, cancelled_at=now, updated_at=now,
    )


def _resolve(task, status, resolution, now, actor=None):
    task.status = status
    task.resolution = resolution
    task.resolved_at = now
    task.resolved_by = actor
    task.save(update_fields=['status', 'resolution', 'resolved_at', 'resolved_by', 'updated_at'])
