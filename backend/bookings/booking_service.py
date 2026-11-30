"""
Creating, cancelling, rescheduling and starting bookings, assigning their
tutors, closing slots and setting the schedule: the one place booking rows
are written.

create_booking runs in one transaction:

1. The slot row for the date and time is created by its first booking.
   get_or_create inserts in a savepoint; a concurrent request inserting the
   same slot waits on the unique index and, once the first commits, reads
   that row instead -- one row per slot.
2. The slot row is locked (SELECT ... FOR UPDATE), the project's pattern for
   check-then-write. Every booking, cancellation and closure of the slot
   queues behind this lock, so the count read under it is exact.
3. Under the lock the lead is matched and its row locked too (FOR NO KEY
   UPDATE, the lead-level lock of design B.7); a booking the lead already
   holds in this slot is returned as it is (a repeated submission); a lead
   that already holds a live booking of this type (LeadAlreadyBooked), or
   one of the other type at an overlapping time (LeadTimeConflict), is
   refused (Q26); a closed or full slot is refused; otherwise the lowest
   free seat (1-3) is taken.

create_invited_demo_booking books a Demo with a Demo invitation
(bookings.demo_invites) the same way, for the invitation's lead instead of a
matched one, and then locks the invitation's row too. A Demo either of them
books for a child whose Diagnostic is completed starts with that
Diagnostic's tutor (diagnostic_for_demo), when they can take it: under
assign_tutor's tutor locks, taken after the lead's, they must still be an
active tutor free for the whole slot, or the Demo is booked unassigned, as
before, for an administrator to assign. schedule_redemo books
an administrator's Re-Demo (bookings.redemos) likewise, for the request's
lead, and then locks the request and the tutor as assign_tutor does;
request_redemo marks a completed Demo RE-DEMO REQUIRED as the request is made;
close_redemo and reopen_redemo turn it COMPLETED and back while its request
is closed with nothing booked for it.

The lead lock is what keeps Q26 true under concurrency: two requests for one
child in different slots, or of different types, lock different slot rows
and would both pass a check made under those alone. Both queue on the lead
row instead, and the second checks only once the first has committed, so it
sees that booking in either table. No index can stand behind the rules: a
live booking is one whose slot has not ended yet, which changes with the
clock, and the overlap rule spans both tables and the slots.

Diagnostic and Demo bookings live in tables of their own
(bookings.models.booking_model); every write below picks the table of the
booking's type, and every check that spans both types (a tutor's commitments,
a phone number's bookings today) reads both. Each write also records the
change in the booking's history (bookings.history), in the same transaction,
and a booking's creation, answer from the parent, cancellation, reschedule,
tutor change or Meet link change records a communication event there too
(communications.outbox): the parent communication follows from it after the
transaction commits, so nothing about communication can undo a booking write.

The seats' partial unique index makes a fourth booked row for one slot
impossible even for code that skipped the lock; the lock is what keeps the
count right and concurrent requests off that index. A lock wait longer than
LOCK_TIMEOUT, or a deadlock, answers BookingBusy (CAPACITY_CHECK_UNAVAILABLE)
instead of holding the request.

assign_tutor takes the slot and booking locks in the same order, then the
tutor's scheduling lock -- the one sessions take before booking a class for
that tutor -- and the tutor's account row, so a class being scheduled, the
account being deactivated or another assignment for the same tutor all wait
for it (or it for them) and the availability it checks is still true when it
commits.

reschedule_booking takes the most locks, always in this order (design B.7):
both slots in time order, then the lead (FOR NO KEY UPDATE: the lead-level
conflict check), then the booking, then the tutor's scheduling lock and row
when a tutor would carry over. Every other writer takes a prefix of it;
set_tutor_meet_link keeps the same order without the slots and the lead: the
tutor's live bookings, then the tutor's row.

A booking copies its tutor's permanent Google Meet link when the tutor is
assigned (or carried over by a reschedule) and drops it when unassigned.
set_tutor_meet_link keeps live bookings in step with a changed link; every
other booking keeps the link it had.
"""
import re
from dataclasses import dataclass
from datetime import date as date_type, datetime, time as time_type, timedelta

from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import RoleChoices, User
from activity.utils import log_activity
from communications import outbox
from sessions.models import Session, SessionStatusChoices
from sessions.services import lock_tutor_schedule

from . import history, student_timezones
from .attribution import resolve_referral
from .leads import match_lead, normalize_phone
from .lifecycle import START_EARLY, start_opens_at
from .models import (
    BOOKING_MODELS,
    CONDUCTED,
    HOLDS_SEAT,
    MANUAL_CANCEL_REASONS,
    SLOT_CAPACITY,
    BookingChannel,
    BookingEventKind,
    BookingSlot,
    BookingStatus,
    BookingType,
    CancelReason,
    DemoBooking,
    DemoInvite,
    DiagnosticBooking,
    Lead,
    NotConfirmedReason,
    ParentConfirmation,
    RedemoCloseReason,
    ReDemoRequest,
    ReferralStatus,
    RescheduleReason,
    SlotTime,
    booking_model,
)
from .public_serializers import CLASSES, SYLLABI
from .redemo_chain import excluded_tutor_ids
from .scheduling import (
    RESCHEDULE_MIN_LEAD,
    booking_window,
    reschedule_dates,
    reschedule_starts_after,
    slot_instants,
)

LOCK_TIMEOUT = '3s'
# Demo invitation tokens are secrets.token_urlsafe values (43 characters today, 64 at most in the column).
INVITE_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
# The longest Re-Demo reason staff may give, and the longest remarks an administrator may add (bookings.redemos).
REDEMO_REASON_MAX_LENGTH = 1000
REDEMO_REMARKS_MAX_LENGTH = 2000
# lock_not_available, deadlock_detected
BUSY_SQLSTATES = {'55P03', '40P01'}


class BookingError(Exception):
    code = 'BOOKING_FAILED'
    http_status = 400
    message = 'The booking could not be made.'


class DateOutOfWindow(BookingError):
    code = 'DATE_OUT_OF_WINDOW'
    message = 'That date is not available for booking. Please pick another.'


class InvalidReferral(BookingError):
    code = 'INVALID_REFERRAL'
    message = 'This booking referral is invalid. Please ask for a new link.'


class SlotUnavailable(BookingError):
    code = 'SLOT_UNAVAILABLE'
    http_status = 409
    message = 'That time is not offered. Please choose another time.'


class SlotFull(BookingError):
    code = 'SLOT_FULL'
    http_status = 409
    message = 'This slot is fully booked. Please choose another time.'


class SlotTooSoon(BookingError):
    """A booking is moved only into a slot starting at least RESCHEDULE_MIN_LEAD from now (reschedule_booking)."""
    code = 'SLOT_TOO_SOON'
    http_status = 409
    message = (
        f'That time starts in less than {int(RESCHEDULE_MIN_LEAD.total_seconds() // 60)} minutes, '
        'or has already started. Please choose a later time.'
    )


class TooManyBookings(BookingError):
    code = 'TOO_MANY_BOOKINGS'
    http_status = 429
    message = 'Too many bookings for this phone number today. Please try again tomorrow.'


class BookingBusy(BookingError):
    code = 'CAPACITY_CHECK_UNAVAILABLE'
    http_status = 503
    message = 'Could not check this slot right now. Please try again.'


class BookingCancelled(BookingError):
    code = 'BOOKING_CANCELLED'
    http_status = 409
    message = 'This booking is cancelled, so its tutor cannot be changed.'


class BookingCompleted(BookingError):
    code = 'BOOKING_COMPLETED'
    http_status = 409
    message = 'This booking is completed, so it can no longer be changed.'


class BookingRescheduled(BookingError):
    code = 'BOOKING_RESCHEDULED'
    http_status = 409
    message = 'This booking was moved to another slot, so it can no longer be changed.'


class SlotStarted(BookingError):
    """The booking's scheduled time has passed -- never that it has started: only its tutor starts it (BookingStarted)."""
    code = 'SLOT_STARTED'
    http_status = 409
    message = "This booking's scheduled time has passed."


class SlotEnded(BookingError):
    code = 'SLOT_ENDED'
    http_status = 409
    message = "This booking's slot has ended, so its tutor cannot be changed."


class BookingStarted(BookingError):
    """Its tutor has started it (start_booking): who teaches it, and when, no longer change."""
    code = 'BOOKING_STARTED'
    http_status = 409
    message = 'This booking has already started, so its tutor cannot be changed.'


class BookingNotAssigned(BookingError):
    """A tutor acting on a booking that is not assigned to them: answered as one that does not exist."""
    code = 'NOT_FOUND'
    http_status = 404
    message = 'No such booking.'


class StartTooEarly(BookingError):
    code = 'START_TOO_EARLY'
    http_status = 409
    message = f'A booking can be started from {START_EARLY.seconds // 60} minutes before its scheduled time.'


class StartWindowClosed(BookingError):
    code = 'START_WINDOW_CLOSED'
    http_status = 409
    message = "This booking's slot has ended, so it can no longer be started."


class InvalidReason(BookingError):
    code = 'INVALID_REASON'
    message = 'Choose a reason from the list.'


class NoShowBeforeStart(BookingError):
    code = 'NO_SHOW_BEFORE_START'
    http_status = 409
    message = 'A booking can be marked No-show only once its scheduled time has passed.'


class BookingNotOwned(BookingError):
    """A BDE acting on a booking whose lead they do not own: answered as one that does not exist."""
    code = 'NOT_FOUND'
    http_status = 404
    message = 'No such booking.'


class SameSlot(BookingError):
    code = 'SAME_SLOT'
    http_status = 409
    message = 'The booking is already in that slot. Choose another time.'


class CancelledNotMovable(BookingCancelled):
    message = 'This booking is cancelled, so it can no longer be moved.'


class StartedNotMovable(BookingStarted):
    message = 'This booking has already started, so it can no longer be moved.'


class CompletedNotStartable(BookingCompleted):
    message = 'This booking is already completed.'


class CancelledNotStartable(BookingCancelled):
    message = 'This booking is cancelled, so it cannot be started.'


class RescheduledNotStartable(BookingRescheduled):
    message = 'This booking was moved to another slot. Start the new booking instead.'


class InvalidConfirmation(BookingError):
    code = 'INVALID_CONFIRMATION'
    message = 'Record the parent as Confirmed or Not Confirmed.'


class CancellationNotConfirmed(BookingError):
    """Not Confirmed without the BDE confirming that it cancels the booking."""
    code = 'CANCELLATION_NOT_CONFIRMED'
    message = 'Not Confirmed cancels the booking. Confirm the cancellation to record it.'


class CancelledNotConfirmable(BookingCancelled):
    message = "This booking is cancelled, so the parent's answer can no longer be recorded."


class CompletedNotConfirmable(BookingCompleted):
    message = "This booking is completed, so the parent's answer can no longer be recorded."


class RescheduledNotConfirmable(BookingRescheduled):
    message = "This booking was moved to another slot. Record the parent's answer on the new booking."


class StartedNotConfirmable(BookingStarted):
    message = "This booking has already started, so the parent's answer can no longer be recorded."


class PastStartNotConfirmable(SlotStarted):
    message = "This booking's scheduled time has passed, so the parent's answer can no longer be recorded."


class LeadTimeConflict(BookingError):
    """The lead already holds another live booking, of either type, at the new time (Q26)."""
    code = 'LEAD_TIME_CONFLICT'
    http_status = 409
    message = 'This child already has another booking at that time. Choose another time.'

    def __init__(self, booking):
        super().__init__(self.message)
        self.booking = booking


class LeadAlreadyBooked(BookingError):
    """The lead already holds a live booking of this type: one at a time, per type (Q26)."""
    code = 'LEAD_ALREADY_BOOKED'
    http_status = 409

    def __init__(self, booking):
        self.message = (
            f'This child already has a {booking.get_booking_type_display()} booked. '
            'Only one can be booked at a time.'
        )
        super().__init__(self.message)
        self.booking = booking


class DiagnosticReportMissing(BookingError):
    """A Demo invitation needs the Diagnostic's report: its booking has none (bookings.demo_invites)."""
    code = 'NO_REPORT'
    http_status = 409
    message = "The Diagnostic's report has not been submitted yet."


class DemoNotOffered(BookingError):
    """The lead's class or syllabus is not one the Demo page offers (public_serializers.CLASSES, SYLLABI)."""
    code = 'DEMO_NOT_OFFERED'
    http_status = 409
    message = 'Demo classes are offered for CBSE students of Class 5 to Class 10 only.'


class DemoAlreadyHeld(BookingError):
    """The lead already has a Demo to come, under way or completed (held_demo)."""
    code = 'DEMO_ALREADY_BOOKED'
    http_status = 409
    message = 'This student already has a Demo booked or completed.'


class InviteNotFound(BookingError):
    code = 'INVITE_NOT_FOUND'
    http_status = 404
    message = 'This invitation link is not valid.'


class InviteUsed(BookingError):
    code = 'INVITE_USED'
    http_status = 409
    message = 'This invitation has already been used to book a Demo.'


class InviteExpired(BookingError):
    code = 'INVITE_EXPIRED'
    http_status = 409
    message = 'This invitation has expired.'


class InviteRevoked(BookingError):
    code = 'INVITE_REVOKED'
    http_status = 409
    message = 'This invitation is no longer valid.'


class RedemoReasonRequired(BookingError):
    code = 'REASON_REQUIRED'
    message = 'Give the reason for the Re-Demo.'


class RedemoReasonTooLong(BookingError):
    code = 'REASON_TOO_LONG'
    message = f'Keep the reason to {REDEMO_REASON_MAX_LENGTH} characters.'


class RedemoNotEligible(BookingError):
    """Only a completed Demo is taught again (bookings.redemos)."""
    code = 'REDEMO_NOT_ELIGIBLE'
    http_status = 409
    message = 'Only a completed Demo can be sent for a Re-Demo.'


class RedemoAlreadyRequested(BookingError):
    code = 'REDEMO_ALREADY_REQUESTED'
    http_status = 409
    message = 'A Re-Demo has already been requested for this Demo.'


class RedemoRemarksTooLong(BookingError):
    code = 'REMARKS_TOO_LONG'
    message = f'Keep the remarks to {REDEMO_REMARKS_MAX_LENGTH} characters.'


class RedemoScheduled(BookingError):
    code = 'REDEMO_SCHEDULED'
    http_status = 409
    message = 'The Re-Demo is already scheduled. Change its booking instead.'


class RedemoCompleted(BookingError):
    code = 'REDEMO_COMPLETED'
    http_status = 409
    message = 'The Re-Demo has already been taught.'


class RedemoOriginalTutor(BookingError):
    """The tutor of the Demo a Re-Demo repeats never teaches that Re-Demo (bookings.redemos)."""
    code = 'REDEMO_ORIGINAL_TUTOR'
    message = 'The tutor who taught the Demo being repeated cannot teach its Re-Demo. Choose another tutor.'


class RedemoEarlierTutor(RedemoOriginalTutor):
    """Nor does anyone who taught an earlier Demo of its chain: the same code, saying which."""
    message = 'This tutor taught an earlier Demo of this Re-Demo chain, so cannot teach it. Choose another tutor.'


class RedemoClosed(BookingError):
    """A closed request is reopened before anything else is done with it (bookings.redemos)."""
    code = 'REDEMO_CLOSED'
    http_status = 409
    message = 'This Re-Demo request is closed. Reopen it first.'


class RedemoRemarksLocked(BookingError):
    """The remarks are what the tutor read before teaching: kept as they were once the Re-Demo has started."""
    code = 'REDEMO_REMARKS_LOCKED'
    http_status = 409
    message = 'The Re-Demo has started, so its remarks for the tutor can no longer change.'


class TutorNotAssignable(BookingError):
    code = 'INVALID_TUTOR'
    message = 'Selected tutor is not an active tutor.'


class NotATutor(BookingError):
    code = 'NOT_A_TUTOR'
    message = 'Only a tutor account has a permanent Meet link.'


class TutorUnavailable(BookingError):
    code = 'TUTOR_UNAVAILABLE'
    http_status = 409
    message = 'This tutor already has a class or another booking at this time.'

    def __init__(self, conflict):
        super().__init__(self.message)
        self.conflict = conflict


# What keeps a tutor from a slot (TutorConflict.kind).
CONFLICT_SESSION = 'session'
CONFLICT_BOOKING = 'booking'


@dataclass(frozen=True)
class TutorConflict:
    """A scheduled class (sessions.Session) or a live booking the tutor already teaches in the window."""
    kind: str
    id: object
    starts_at: datetime
    ends_at: datetime
    # A booking's type (BookingType): a booking is named by its type and its id.
    booking_type: str | None = None


@dataclass(frozen=True)
class BookingRequest:
    booking_type: str
    date: date_type
    time: time_type
    parent_name: str
    phone_dial_code: str
    phone_number: str
    student_name: str
    school: str
    student_class: str
    syllabus: str
    country: str = ''
    display_time: str = ''
    # The raw ``ref`` value, whatever its type: bookings.attribution judges it.
    ref: object = None
    # The raw time zone the page showed the slots in, whatever its type:
    # bookings.student_timezones keeps it only when it is a zone it knows.
    student_timezone: object = None


def create_booking(request, now=None):
    """
    Book ``request``; returns (booking, created). ``created`` is False for a
    repeated submission, which gets the booking it already made. Raises a
    BookingError subclass, or leads.InvalidLeadDetails.

    One live booking per child and type, and none overlapping another of the
    child's (Q26). Live is what an enquiry calls booked: BOOKED, its slot not
    yet ended (bookings.enquiries). A cancelled, rescheduled or completed
    booking holds nothing, nor does a booked one whose slot has ended -- the
    child may book that type again.

    A Demo of a child whose Diagnostic is completed is taught by that
    Diagnostic's tutor when they are free for its slot (diagnostic_for_demo,
    _diagnostic_tutor); otherwise it is booked unassigned.
    """
    now = now or timezone.now()
    model = booking_model(request.booking_type)
    _check_offered(request.booking_type, request.date, request.time, now)
    _dial, _national, phone_key = normalize_phone(request.phone_dial_code, request.phone_number)
    referral = resolve_referral(request.ref, request.booking_type)
    if referral.status not in (ReferralStatus.NO_REF, ReferralStatus.ATTRIBUTED):
        raise InvalidReferral()

    try:
        with transaction.atomic():
            _set_lock_timeout()
            slot = _locked_slot(request.booking_type, request.date, request.time)
            lead = _locked_lead(match_lead(_lead_details(request)).pk)

            existing = model.objects.filter(slot=slot, lead=lead, status__in=HOLDS_SEAT).first()
            if existing is not None:
                return existing, False
            seat = _free_seat(model, slot, lead, phone_key, now)
            diagnostic = diagnostic_for_demo(lead) if model is DemoBooking else None
            tutor = _diagnostic_tutor(diagnostic, slot)

            if referral.status == ReferralStatus.ATTRIBUTED:
                # First valid attribution wins: only a lead nobody owns yet
                # takes this BDE, whatever request commits second.
                Lead.objects.filter(pk=lead.pk, owner_bde__isnull=True).update(
                    owner_bde=referral.bde, owner_link=referral.link, owner_assigned_at=timezone.now(),
                )
            booking = model.objects.create(
                lead=lead,
                slot=slot,
                seat=seat,
                referral_status=referral.status,
                referral_link=referral.link,
                attributed_bde=referral.bde,
                details=_submitted(request),
                **_diagnostic_tutor_columns(tutor),
            )
            history.record(
                booking, BookingEventKind.CREATED,
                slot_id=slot.id, seat=booking.seat, referral_status=booking.referral_status, via='public_booking',
            )
            _record_diagnostic_tutor(booking, tutor, diagnostic)
            # Read again, so the booking returned carries the owner the UPDATE above may have set.
            booking.lead = Lead.objects.select_related('owner_bde').get(pk=lead.pk)
            owner_id = booking.lead.owner_bde_id
            # Its communication is planned from this event, after the booking commits.
            outbox.booking_created(booking, now)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise

    log_activity(
        action='booking.create',
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(slot),
        # Ids and outcomes only: no names, phone numbers or tokens.
        context={
            'booking_type': booking.booking_type,
            'slot_starts_at': slot.starts_at.isoformat(),
            'referral_status': booking.referral_status,
            'attributed_bde_id': _str_or_none(booking.attributed_bde_id),
            'lead_id': str(booking.lead_id),
            'lead_owner_id': _str_or_none(owner_id),
            'via': 'public_booking',
            'tutor_id': _str_or_none(booking.assigned_tutor_id),
        },
    )
    return booking, True


def create_invited_demo_booking(token, local_date, local_time, display_time='', now=None, student_timezone=None):
    """
    Book a Demo with the invitation ``token`` (bookings.demo_invites) in the
    slot at ``local_date`` / ``local_time``; returns (booking, created).
    ``created`` is False for a repeated submission: the booking this
    invitation already made in that slot. Raises a BookingError subclass.

    The booking is the invitation's lead's -- the lead of the Diagnostic it
    names, never one matched from typed details -- and nothing about the lead
    changes: its details and its owner stay as they are, save a student time
    zone it does not have yet, which it takes from ``student_timezone`` -- the
    zone the invitation page showed the slots in -- as any booking would
    (bookings.student_timezones). It is a BDE handoff made by whoever sent the
    invitation, with no referral, and its details are the lead's as a public
    booking would have submitted them, with that zone.

    Every rule a public booking meets applies (_check_offered, _free_seat),
    under the same locks in the same order -- the slot, then the lead -- and
    then the invitation's row. Two uses of one invitation, or one and a
    booking on the Demo page for the same child, queue on the lead, and the
    second sees what the first did. The invitation must still be active and
    its lead still invitable (demo_invite_refusal); it is marked used, naming
    the booking, in the same transaction. The Diagnostic, its report and its
    history are only read. The Demo is taught by that Diagnostic's tutor --
    the invitation's own Diagnostic, whichever other the child has -- when
    they are free for its slot (_diagnostic_tutor); otherwise it is booked
    unassigned.
    """
    pinned = now
    now = now or timezone.now()
    invite = invite_by_token(token)
    if invite is None:
        raise InviteNotFound()
    repeat = _invite_repeat(invite, now, local_date, local_time)
    if repeat is not None:
        return repeat, False
    _check_offered(BookingType.DEMO, local_date, local_time, now)

    try:
        with transaction.atomic():
            _set_lock_timeout()
            slot = _locked_slot(BookingType.DEMO, local_date, local_time)
            lead = _locked_lead(invite.lead_id)
            # The invitation's row last (slot, lead, invitation): one use at a time.
            invite = (DemoInvite.objects.select_for_update(of=('self',)).select_related('demo_booking__slot')
                      .get(pk=invite.pk))
            at = pinned or timezone.now()
            repeat = _invite_repeat(invite, at, local_date, local_time)
            if repeat is not None:
                return repeat, False
            diagnostic = DiagnosticBooking.objects.select_related('report').get(pk=invite.diagnostic_booking_id)
            refusal = demo_invite_refusal(diagnostic, lead, now)
            if refusal is not None:
                raise refusal
            seat = _free_seat(DemoBooking, slot, lead, lead.phone_key, now)
            tutor = _diagnostic_tutor(diagnostic, slot)

            zone = student_timezones.clean(student_timezone)
            if not lead.student_timezone and student_timezones.fill(lead.pk, zone):
                lead.student_timezone = zone
            booking = DemoBooking.objects.create(
                lead=lead,
                slot=slot,
                seat=seat,
                channel=BookingChannel.BDE_HANDOFF,
                created_by_id=invite.created_by_id,
                details=_lead_submission(lead, display_time, zone),
                **_diagnostic_tutor_columns(tutor),
            )
            invite.used_at = at
            invite.demo_booking = booking
            invite.save(update_fields=['used_at', 'demo_booking'])
            history.record(
                booking, BookingEventKind.CREATED,
                slot_id=slot.id, seat=booking.seat, via='demo_invite', invite_id=invite.id,
            )
            _record_diagnostic_tutor(booking, tutor, diagnostic)
            owner_id = lead.owner_bde_id
            outbox.booking_created(booking, now)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise

    log_activity(
        action='booking.create',
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(slot),
        # Ids only, as for a public booking: no names, phone numbers or tokens.
        context={
            'booking_type': booking.booking_type,
            'slot_starts_at': slot.starts_at.isoformat(),
            'referral_status': None,
            'attributed_bde_id': None,
            'lead_id': str(booking.lead_id),
            'lead_owner_id': _str_or_none(owner_id),
            'via': 'demo_invite',
            'invite_id': str(invite.id),
            'diagnostic_booking_id': str(invite.diagnostic_booking_id),
            'tutor_id': _str_or_none(booking.assigned_tutor_id),
        },
    )
    return booking, True


def diagnostic_for_demo(lead):
    """
    The completed Diagnostic of ``lead`` whose tutor a Demo booked for the
    same child on the Demo page is given (_diagnostic_tutor), or None: the one
    taught last when there are several. Completed means its report is in; a
    booked, cancelled or moved Diagnostic keeps its tutor but hands it to no
    Demo.
    """
    return (
        DiagnosticBooking.objects.filter(lead=lead, status=BookingStatus.COMPLETED)
        .order_by('-slot__starts_at', '-completed_at')
        .first()
    )


def held_demo(lead, now):
    """
    The lead's Demo that a new one would duplicate, or None: one booked whose
    slot has not ended, one its tutor has started, or one completed -- the
    soonest. A cancelled or moved Demo holds nothing, nor does one whose slot
    ended with no start: that class never happened.
    """
    return (
        DemoBooking.objects.filter(lead=lead)
        .filter(
            Q(status__in=CONDUCTED)
            | Q(status=BookingStatus.BOOKED, slot__ends_at__gt=now)
            | Q(status=BookingStatus.BOOKED, started_at__isnull=False)
        )
        .select_related('slot')
        .order_by('slot__starts_at', 'created_at')
        .first()
    )


def invited_demo_pending(lead):
    """
    A Demo an invitation of the lead booked -- or the booking it was moved
    to -- that is still booked, whatever its slot's clock says, or None. Until
    staff cancel it (No-show included) or its tutor completes it, the lead is
    sent no other invitation: a new link follows a cancelled invited Demo, not
    one whose slot ended with nobody recording what happened.
    """
    for invite in DemoInvite.objects.filter(lead=lead, demo_booking__isnull=False).select_related('demo_booking'):
        booking = invite.demo_booking
        while booking is not None and booking.status == BookingStatus.RESCHEDULED:
            booking = DemoBooking.objects.filter(rescheduled_from=booking).first()
        if booking is not None and booking.status == BookingStatus.BOOKED:
            return booking
    return None


def demo_invite_refusal(diagnostic, lead, now):
    """
    Why the parent of ``lead``, the lead of the Diagnostic booking
    ``diagnostic``, may not be invited to book a Demo from it now -- a
    BookingError to raise -- or None. The Diagnostic needs its submitted
    report (DiagnosticReportMissing), never its status alone; the child a
    class and syllabus the Demo page offers (DemoNotOffered: CBSE only); and
    no Demo of theirs may be to come, under way or completed (held_demo), nor
    one an earlier invitation booked still be booked (invited_demo_pending) --
    DemoAlreadyHeld. Who is asking is the caller's check.
    """
    if getattr(diagnostic, 'report', None) is None:
        return DiagnosticReportMissing()
    if lead.syllabus not in SYLLABI[BookingType.DEMO] or lead.grade not in CLASSES:
        return DemoNotOffered()
    if held_demo(lead, now) is not None or invited_demo_pending(lead) is not None:
        return DemoAlreadyHeld()
    return None


def invite_by_token(token):
    """The Demo invitation whose token is ``token``, or None -- for anything that is not a token at all, too."""
    if not isinstance(token, str) or not INVITE_TOKEN_RE.match(token):
        return None
    return DemoInvite.objects.select_related('demo_booking__slot').filter(token=token).first()


# ---------------------------------------------------------------- re-demos

def request_redemo(booking, reason, *, actor, owner_bde=None, now=None):
    """
    Ask for the completed Demo ``booking`` to be taught again, for ``reason``
    (staff's own words, required: RedemoReasonRequired); returns the new
    ReDemoRequest (bookings.redemos). The Demo becomes RE-DEMO REQUIRED at
    once -- no approval follows -- and nothing else about it changes: its
    tutor, slot, report and history stay as they were, with REDEMO_REQUESTED
    added to the history (ids only: the reason stays on the request).

    Only a COMPLETED Demo (RedemoNotEligible: one to come, cancelled, moved or
    a Diagnostic), and only once (RedemoAlreadyRequested): a Demo already sent
    for a Re-Demo is RE-DEMO REQUIRED, and the request's one-to-one row
    refuses a second even past the locks. A Demo whose request was closed
    reads COMPLETED again but keeps that request: it is reopened
    (reopen_redemo), never asked for again (RedemoClosed). The request keeps
    the version the Demo's report has now (``original_report_version``). The Admin may ask for any lead's
    Demo; a BDE only for their own lead's (``owner_bde``, checked under the
    lead's lock: BookingNotOwned, answered as a booking that does not exist).

    Locks: the slot, the lead, then the booking -- the order of a reschedule.
    """
    reason = (reason or '').strip() if isinstance(reason, str) else ''
    if not reason:
        raise RedemoReasonRequired()
    if len(reason) > REDEMO_REASON_MAX_LENGTH:
        raise RedemoReasonTooLong()
    if not isinstance(booking, DemoBooking):
        raise RedemoNotEligible()
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            BookingSlot.objects.select_for_update().filter(pk=booking.slot_id).first()
            lead = _locked_lead(booking.lead_id)
            if owner_bde is not None and lead.owner_bde_id != owner_bde.pk:
                raise BookingNotOwned()
            booking = DemoBooking.objects.select_for_update(of=('self',)).select_related('slot').get(pk=booking.pk)
            if booking.status == BookingStatus.REDEMO_REQUIRED:
                raise RedemoAlreadyRequested()
            if booking.status != BookingStatus.COMPLETED:
                raise RedemoNotEligible()
            if ReDemoRequest.objects.filter(demo_booking=booking).exists():
                raise RedemoClosed()
            report = getattr(booking, 'report', None)
            booking.status = BookingStatus.REDEMO_REQUIRED
            booking.save(update_fields=['status', 'updated_at'])
            redemo = ReDemoRequest.objects.create(
                lead=lead, demo_booking=booking, reason=reason, requested_by=actor, requested_at=now,
                original_report_version=report.version if report is not None else None,
            )
            history.record(
                booking, BookingEventKind.REDEMO_REQUESTED, actor=actor,
                from_status=BookingStatus.COMPLETED, to_status=BookingStatus.REDEMO_REQUIRED,
                redemo_request_id=redemo.id,
            )
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    log_activity(
        action='redemo.request',
        entity_type='redemo_request',
        entity_id=redemo.id,
        entity_label=slot_label(booking.slot),
        # Ids only: never the reason, a name or a phone number.
        context={
            'booking_id': str(booking.id),
            'lead_id': str(lead.id),
            'lead_owner_id': _str_or_none(lead.owner_bde_id),
            'via': 'bde_workspace' if owner_bde is not None else 'booking_management',
        },
        actor=actor,
    )
    return redemo


def clean_redemo_remarks(remarks):
    """``remarks`` as they are kept on a Re-Demo request: trimmed, '' for none; RedemoRemarksTooLong past the limit."""
    remarks = (remarks or '').strip() if isinstance(remarks, str) else ''
    if len(remarks) > REDEMO_REMARKS_MAX_LENGTH:
        raise RedemoRemarksTooLong()
    return remarks


def redemo_original_tutor_id(booking):
    """
    The tutor of the Demo ``booking``, a Re-Demo, repeats -- its request's
    Demo, the Re-Demo before it in a chain -- or None for any other booking.
    That Demo is completed, so its tutor never changes. One of the tutors who
    may not teach it (redemo_excluded_tutor_ids).
    """
    redemo_id = getattr(booking, 'redemo_for_id', None)
    if redemo_id is None:
        return None
    return ReDemoRequest.objects.filter(pk=redemo_id).values_list('demo_booking__assigned_tutor_id', flat=True).first()


def redemo_excluded_tutor_ids(booking):
    """
    The tutors who may not teach ``booking``, a Re-Demo: everyone who taught a
    Demo of its chain (redemo_chain.excluded_tutor_ids) -- an empty set for any
    other booking.
    """
    redemo_id = getattr(booking, 'redemo_for_id', None)
    if redemo_id is None:
        return set()
    return excluded_tutor_ids(ReDemoRequest.objects.select_related('demo_booking').get(pk=redemo_id))


def check_redemo_tutor(redemo, tutor_id):
    """
    Refuse ``tutor_id`` for ``redemo``'s Re-Demo when they taught a Demo of its
    chain: RedemoOriginalTutor for the Demo it repeats, RedemoEarlierTutor for
    an earlier one.
    """
    if tutor_id == redemo.demo_booking.assigned_tutor_id:
        raise RedemoOriginalTutor()
    if tutor_id in excluded_tutor_ids(redemo):
        raise RedemoEarlierTutor()


def redemo_refusal(redemo):
    """
    Why ``redemo`` may not be scheduled now, a BookingError to raise, or
    None: it is closed (RedemoClosed), or one of its Demos is booked
    (RedemoScheduled -- it is moved, given another tutor or cancelled as a
    booking) or taught (RedemoCompleted). One cancelled, or never made,
    leaves it to be scheduled.
    """
    if redemo.closed_at is not None:
        return RedemoClosed()
    held = set(DemoBooking.objects.filter(redemo_for=redemo, status__in=HOLDS_SEAT).values_list('status', flat=True))
    if held & set(CONDUCTED):
        return RedemoCompleted()
    if held:
        return RedemoScheduled()
    return None


def schedule_redemo(redemo, tutor, local_date, local_time, *, actor, remarks=None, now=None):
    """
    Schedule ``redemo``'s Re-Demo (bookings.redemos): a new Demo of its lead
    in the Demo slot at ``local_date`` / ``local_time``, taught by ``tutor``,
    naming the request (``redemo_for``); returns the booking. ``remarks``,
    unless None, become the request's remarks for the tutor in the same step
    ('' clears them; clean_redemo_remarks). Raises a BookingError subclass.

    Only while the request is open and nothing of it is booked or taught
    (redemo_refusal); never with a tutor who taught a Demo of its chain
    (check_redemo_tutor: RedemoOriginalTutor for the Demo it repeats,
    RedemoEarlierTutor for an earlier one);
    only an active TUTOR (TutorNotAssignable) free for the whole slot
    (TutorUnavailable, find_tutor_conflict); and only into a slot the public
    pages offer (DateOutOfWindow, SlotUnavailable), open with a free seat
    (SlotFull), while the child holds no other live Demo (LeadAlreadyBooked)
    nor anything at that time (LeadTimeConflict) -- the rules of a move.
    The booking is a BDE handoff made by ``actor``, its details from the
    lead -- the student's zone among them, kept as it is now, so the booking
    keeps it whatever the lead's becomes -- and the lead is left as it is,
    owner included; the tutor is assigned by
    ``actor`` with their Meet link as it is now, as assign_tutor copies it.
    Nothing is sent to the parent, then or later: a Re-Demo has no
    communication plan, and the BDE tells the parent the time by hand. It is
    then started, reported on, moved and cancelled like any booking. The Demo
    taught before -- its report, history and communication -- is only read.

    Locks, in the order of every booking: the slot, the lead -- two
    schedulings of one request queue there, and the second sees the first
    one's Demo -- then the request and the tutor (assign_tutor's tutor lock).
    """
    now = now or timezone.now()
    remarks = clean_redemo_remarks(remarks) if remarks is not None else None
    _check_offered(BookingType.DEMO, local_date, local_time, now)
    try:
        with transaction.atomic():
            _set_lock_timeout()
            slot = _locked_slot(BookingType.DEMO, local_date, local_time)
            lead = _locked_lead(redemo.lead_id)
            redemo = ReDemoRequest.objects.select_for_update(of=('self',)).get(pk=redemo.pk)
            refusal = redemo_refusal(redemo)
            if refusal is not None:
                raise refusal
            check_redemo_tutor(redemo, tutor.pk)
            tutor = _locked_tutor(tutor.pk)
            if not is_assignable_tutor(tutor):
                raise TutorNotAssignable()
            seat = _open_seat(DemoBooking, slot, lead, now)
            conflict = find_tutor_conflict(tutor, slot.starts_at, slot.ends_at)
            if conflict is not None:
                raise TutorUnavailable(conflict)

            at = timezone.now()
            booking = DemoBooking.objects.create(
                lead=lead,
                slot=slot,
                seat=seat,
                channel=BookingChannel.BDE_HANDOFF,
                created_by=actor,
                details=_lead_submission(lead, '', student_timezones.clean(lead.student_timezone)),
                assigned_tutor=tutor,
                tutor_assigned_at=at,
                tutor_assigned_by=actor,
                # The tutor's link as it is now, read under their row lock (assign_tutor's rule).
                tutor_meet_link=tutor.tutor_meet_link,
                redemo_for=redemo,
            )
            if remarks is not None and remarks != redemo.admin_remarks:
                redemo.admin_remarks = remarks
                redemo.remarks_updated_at = at
                redemo.remarks_updated_by = actor
                redemo.save(update_fields=['admin_remarks', 'remarks_updated_at', 'remarks_updated_by'])
            history.record(
                booking, BookingEventKind.CREATED, actor=actor,
                slot_id=slot.id, seat=booking.seat, via='redemo', redemo_request_id=redemo.id,
            )
            history.record(
                booking, BookingEventKind.TUTOR_ASSIGNED, actor=actor,
                old_tutor_id=None, new_tutor_id=tutor.pk, via='redemo',
            )
            # No communication plan -- no tasks, no messages: the BDE tells the parent by hand.
            # (communications.planner.plan_booking plans none for a Re-Demo, nor for a move of one.)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise

    log_activity(
        action='booking.create',
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(slot),
        # Ids only, as for every booking: no names, phone numbers, reason or remarks.
        context={
            'booking_type': booking.booking_type,
            'slot_starts_at': slot.starts_at.isoformat(),
            'referral_status': None,
            'attributed_bde_id': None,
            'lead_id': str(booking.lead_id),
            'lead_owner_id': _str_or_none(lead.owner_bde_id),
            'via': 'redemo',
            'redemo_request_id': str(redemo.id),
            'tutor_id': str(tutor.pk),
        },
        actor=actor,
    )
    return booking


def close_redemo(redemo, reason_code, *, actor, owner_bde=None, now=None):
    """
    Close ``redemo`` -- the parent declined it, it was asked for by mistake,
    the child was booked another way, or another reason -- for ``reason_code``
    (a RedemoCloseReason, else InvalidReason); returns (redemo, changed). One
    already closed is left as it is. Only while nothing of it is booked or
    taught (RedemoScheduled, RedemoCompleted): a scheduled Re-Demo is
    cancelled first. Its Demo reads COMPLETED again, with REDEMO_CLOSED in its
    history (the code, never words), until the request is reopened.

    The Admin may close any request; a BDE only their own lead's
    (``owner_bde``, checked under the lead's lock: BookingNotOwned, answered as
    a request that does not exist).

    Locks: the Demo's slot, the lead -- where scheduling the request queues
    too, so a close and a scheduling never both go through -- the request,
    then the Demo.
    """
    if reason_code not in RedemoCloseReason.values:
        raise InvalidReason()
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            demo = redemo.demo_booking
            BookingSlot.objects.select_for_update().filter(pk=demo.slot_id).first()
            lead = _locked_lead(redemo.lead_id)
            if owner_bde is not None and lead.owner_bde_id != owner_bde.pk:
                raise BookingNotOwned()
            redemo = ReDemoRequest.objects.select_for_update(of=('self',)).get(pk=redemo.pk)
            if redemo.closed_at is not None:
                return redemo, False
            refusal = redemo_refusal(redemo)
            if refusal is not None:
                raise refusal
            demo = DemoBooking.objects.select_for_update(of=('self',)).select_related('slot').get(pk=redemo.demo_booking_id)
            redemo.closed_at = now
            redemo.closed_by = actor
            redemo.close_reason_code = reason_code
            redemo.save(update_fields=['closed_at', 'closed_by', 'close_reason_code'])
            demo.status = BookingStatus.COMPLETED
            demo.save(update_fields=['status', 'updated_at'])
            history.record(
                demo, BookingEventKind.REDEMO_CLOSED, actor=actor,
                from_status=BookingStatus.REDEMO_REQUIRED, to_status=BookingStatus.COMPLETED,
                reason_code=reason_code, redemo_request_id=redemo.id,
            )
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    _log_redemo(redemo, demo, lead, 'redemo.close', actor, owner_bde, reason_code=reason_code)
    return redemo, True


def reopen_redemo(redemo, *, actor, owner_bde=None, now=None):
    """
    Open ``redemo`` again after it was closed; returns (redemo, changed). One
    that is open is left as it is. Its Demo is RE-DEMO REQUIRED once more, with
    REDEMO_REOPENED in its history, and the request waits to be scheduled --
    with its reason, remarks and every Demo booked for it before, as they were.
    Who may reopen, and the locks, are close_redemo's.
    """
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            demo = redemo.demo_booking
            BookingSlot.objects.select_for_update().filter(pk=demo.slot_id).first()
            lead = _locked_lead(redemo.lead_id)
            if owner_bde is not None and lead.owner_bde_id != owner_bde.pk:
                raise BookingNotOwned()
            redemo = ReDemoRequest.objects.select_for_update(of=('self',)).get(pk=redemo.pk)
            if redemo.closed_at is None:
                return redemo, False
            demo = DemoBooking.objects.select_for_update(of=('self',)).select_related('slot').get(pk=redemo.demo_booking_id)
            redemo.closed_at = None
            redemo.closed_by = None
            redemo.close_reason_code = ''
            redemo.save(update_fields=['closed_at', 'closed_by', 'close_reason_code'])
            demo.status = BookingStatus.REDEMO_REQUIRED
            demo.save(update_fields=['status', 'updated_at'])
            history.record(
                demo, BookingEventKind.REDEMO_REOPENED, actor=actor,
                from_status=BookingStatus.COMPLETED, to_status=BookingStatus.REDEMO_REQUIRED,
                redemo_request_id=redemo.id,
            )
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    _log_redemo(redemo, demo, lead, 'redemo.reopen', actor, owner_bde)
    return redemo, True


def _log_redemo(redemo, demo, lead, action, actor, owner_bde, **context):
    log_activity(
        action=action,
        entity_type='redemo_request',
        entity_id=redemo.id,
        entity_label=slot_label(demo.slot),
        # Ids and codes only: never the reason, a name or a phone number.
        context={
            'booking_id': str(demo.id),
            'lead_id': str(lead.id),
            'lead_owner_id': _str_or_none(lead.owner_bde_id),
            'via': 'bde_workspace' if owner_bde is not None else 'booking_management',
            **context,
        },
        actor=actor,
    )


def cancel_booking(booking, *, reason_code, actor=None, now=None, owner_bde=None):
    """
    Cancel ``booking`` (kept as a record; its seat is freed) for ``reason_code``
    (a CancelReason, else InvalidReason). Returns (booking, changed); one
    already cancelled is left as it is. A completed booking (BookingCompleted)
    or a rescheduled one (BookingRescheduled) can no longer be cancelled, and
    No-show only once the slot's scheduled time has passed (NoShowBeforeStart,
    D12) -- whether or not its tutor started it.

    The reason is a code, never free text (M1): the booking, its history and
    the activity log keep the code only. "Parent did not confirm" is not one
    to pick: only recording the parent's answer cancels with it
    (record_parent_confirmation). The Admin may cancel any booking; a BDE only
    the bookings of their own leads (Q22): with ``owner_bde`` given, the
    booking's lead must be theirs, checked under the booking's lock
    (BookingNotOwned, answered as a booking that does not exist).
    """
    if reason_code not in MANUAL_CANCEL_REASONS:
        raise InvalidReason()
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            # The slot lock first, the same order create_booking takes them in.
            booking = _locked_booking(booking)
            if owner_bde is not None and booking.lead.owner_bde_id != owner_bde.pk:
                raise BookingNotOwned()
            if booking.status == BookingStatus.CANCELLED:
                return booking, False
            if booking.status in CONDUCTED:
                raise BookingCompleted()
            if booking.status == BookingStatus.RESCHEDULED:
                raise BookingRescheduled()
            if reason_code == CancelReason.NO_SHOW and booking.slot.starts_at > now:
                raise NoShowBeforeStart()
            _cancel_locked(booking, reason_code, actor, now)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    _log_cancellation(booking, reason_code, actor)
    return booking, True


def record_parent_confirmation(booking, outcome, *, reason_code='', confirm_cancellation=False, actor=None,
                               now=None, owner_bde=None):
    """
    Record what the parent said when the BDE asked them to confirm ``booking``
    (PRD 3.11, step 3): ``outcome`` is a ParentConfirmation, Confirmed or Not
    Confirmed (else InvalidConfirmation). Returns (booking, changed).

    Confirmed is recorded at once -- when, and by whom -- and saying it again
    changes nothing. It sends nothing itself: the confirmed message goes once
    the booking also has its tutor, their Meet link and the BDE's contact
    details (communications.outbox.parent_confirmed). Not Confirmed needs a
    NotConfirmedReason (InvalidReason) and ``confirm_cancellation`` -- the BDE
    agreeing that it cancels the booking (CancellationNotConfirmed) -- and
    then cancels it, with the same cancellation cancel_booking makes, in the
    same transaction: reason "Parent did not confirm", its future tasks and
    unsent messages stopped once its event is applied. A Confirmed parent
    may still turn out Not Confirmed; nothing goes back to Awaiting.

    Only while the booking is booked, its tutor has not started it and its
    scheduled time has not come (the *NotConfirmable errors): a Not Confirmed
    must never cancel a class its tutor has begun, however early they started
    it. The Admin may record any booking's answer; a BDE
    only their own leads' (``owner_bde``, checked under the booking's lock as
    for cancel_booking).
    """
    if outcome == ParentConfirmation.NOT_CONFIRMED:
        if reason_code not in NotConfirmedReason.values:
            raise InvalidReason()
        if not confirm_cancellation:
            raise CancellationNotConfirmed()
    elif outcome == ParentConfirmation.CONFIRMED:
        reason_code = ''
    else:
        raise InvalidConfirmation()
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            booking = _locked_booking(booking)
            if owner_bde is not None and booking.lead.owner_bde_id != owner_bde.pk:
                raise BookingNotOwned()
            if booking.status == BookingStatus.CANCELLED:
                raise CancelledNotConfirmable()
            if booking.status in CONDUCTED:
                raise CompletedNotConfirmable()
            if booking.status == BookingStatus.RESCHEDULED:
                raise RescheduledNotConfirmable()
            if booking.started_at is not None:
                raise StartedNotConfirmable()
            if booking.slot.starts_at <= now:
                raise PastStartNotConfirmable()
            if outcome == booking.parent_confirmation:
                return booking, False
            booking.parent_confirmation = outcome
            booking.parent_confirmation_at = timezone.now()
            booking.parent_confirmation_by = actor
            booking.not_confirmed_reason = reason_code
            answer_fields = [
                'parent_confirmation', 'parent_confirmation_at', 'parent_confirmation_by', 'not_confirmed_reason',
            ]
            if outcome == ParentConfirmation.CONFIRMED:
                booking.save(update_fields=[*answer_fields, 'updated_at'])
                history.record(booking, BookingEventKind.PARENT_CONFIRMED, actor=actor)
                outbox.parent_confirmed(booking, now, actor=actor)
            else:
                history.record(booking, BookingEventKind.PARENT_NOT_CONFIRMED, actor=actor, reason_code=reason_code)
                _cancel_locked(booking, CancelReason.NOT_CONFIRMED, actor, now, extra_fields=answer_fields)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    log_activity(
        action='booking.parent_confirmation',
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(booking.slot),
        # Codes only, never free text (M1).
        context={
            'booking_type': booking.booking_type,
            'outcome': outcome,
            'reason_code': reason_code or None,
            'lead_id': str(booking.lead_id),
        },
        actor=actor,
    )
    if outcome == ParentConfirmation.NOT_CONFIRMED:
        _log_cancellation(booking, CancelReason.NOT_CONFIRMED, actor)
    return booking, True


@dataclass(frozen=True)
class RescheduleResult:
    """
    What reschedule_booking did: ``booking`` is the replacement (BOOKED in the
    new slot), ``previous`` the booking it replaced (now RESCHEDULED).
    ``tutor_carried_over`` says whether the tutor moved with it (Q24); when one
    was assigned but did not, ``tutor_conflict`` (a TutorConflict) or
    ``tutor_not_assignable`` says why.
    """
    booking: object
    previous: object
    tutor_carried_over: bool
    tutor: object = None
    tutor_conflict: object = None
    tutor_not_assignable: bool = False


def reschedule_booking(booking, local_date, local_time, *, reason_code, actor=None, now=None):
    """
    Move ``booking`` to the slot of its type at ``local_date`` / ``local_time``
    for ``reason_code`` (a RescheduleReason, else InvalidReason). The booking
    is kept as RESCHEDULED and a new BOOKED booking in the new slot replaces it
    (its ``rescheduled_from``), so repeated moves form one chain (no limit,
    Q23). Returns a RescheduleResult.

    Only a booked booking (BookingCompleted, BookingRescheduled,
    CancelledNotMovable) its tutor has not started (StartedNotMovable) --
    one whose scheduled time passed, or whose slot ended, with no start may
    still move: the class never happened -- and only into a slot of the
    reschedule window, which reaches further than the public pages' window:
    a date from today through RESCHEDULE_DAYS days on (DateOutOfWindow), a
    time starting at least RESCHEDULE_MIN_LEAD from now (SlotTooSoon, by the
    clock once the locks are held; ``now``, when given, stands in for it),
    an active time (SlotUnavailable), open with a free seat (SlotFull), not
    its own (SameSlot). The lead may hold no other live booking of this type
    (LeadAlreadyBooked: one a parent made after the slot of this one ended)
    nor one of either type at the new time (LeadTimeConflict, Q26). The
    tutor carries over when they are an active tutor free for the new slot;
    otherwise the replacement starts unassigned and the result says why (Q24).
    The old booking keeps its tutor as history. Who may reschedule -- the Admin
    only (Q23) -- is the caller's check.
    """
    if reason_code not in RescheduleReason.values:
        raise InvalidReason()
    pinned = now is not None
    now = now or timezone.now()
    model = type(booking)
    booking_type = model.BOOKING_TYPE
    if local_date not in reschedule_dates(now):
        raise DateOutOfWindow()
    if not SlotTime.objects.filter(booking_type=booking_type, start_time=local_time, is_active=True).exists():
        raise SlotUnavailable()
    new_starts_at, new_ends_at = slot_instants(local_date, local_time)
    try:
        with transaction.atomic():
            _set_lock_timeout()
            current = model.objects.select_related('slot').get(pk=booking.pk)
            if (current.slot.local_date, current.slot.local_time) == (local_date, local_time):
                raise SameSlot()
            # Both slots in time order, then the lead, then the booking (B.7).
            if current.slot.starts_at <= new_starts_at:
                BookingSlot.objects.select_for_update().get(pk=current.slot_id)
                new_slot = _locked_slot(booking_type, local_date, local_time)
            else:
                new_slot = _locked_slot(booking_type, local_date, local_time)
                BookingSlot.objects.select_for_update().get(pk=current.slot_id)
            lead = _locked_lead(current.lead_id)
            old = model.objects.select_for_update().select_related('slot').get(pk=booking.pk)
            if old.status in CONDUCTED:
                raise BookingCompleted()
            if old.status == BookingStatus.RESCHEDULED:
                raise BookingRescheduled()
            if old.status != BookingStatus.BOOKED:
                raise CancelledNotMovable()
            if old.started_at is not None:
                raise StartedNotMovable()
            # Read the clock again now that the locks are held (waiting for
            # them may take LOCK_TIMEOUT): a time starting sooner than the lead
            # is refused, as the picker leaves it out.
            if new_starts_at < reschedule_starts_after(now if pinned else timezone.now()):
                raise SlotTooSoon()
            if new_slot.closed_at is not None:
                raise SlotFull()
            taken = set(model.objects.filter(slot=new_slot, status__in=HOLDS_SEAT).values_list('seat', flat=True))
            free = [seat for seat in range(1, min(new_slot.capacity, SLOT_CAPACITY) + 1) if seat not in taken]
            if not free:
                raise SlotFull()
            # Once its slot has ended this booking is no longer live, so the
            # parent may have booked this type again: moving it as well would
            # leave two (Q26), checked under the lead lock as create_booking does.
            live = live_booking(lead, model, now, exclude_booking=old)
            if live is not None:
                raise LeadAlreadyBooked(live)
            clash = lead_conflict(lead, new_starts_at, new_ends_at, exclude_booking=old)
            if clash is not None:
                raise LeadTimeConflict(clash)

            tutor, tutor_conflict, not_assignable = None, None, False
            if old.assigned_tutor_id:
                tutor = _locked_tutor(old.assigned_tutor_id)
                if not is_assignable_tutor(tutor):
                    not_assignable = True
                else:
                    tutor_conflict = find_tutor_conflict(tutor, new_starts_at, new_ends_at, exclude_booking=old)
            carried = tutor is not None and not not_assignable and tutor_conflict is None

            moved_at = timezone.now()
            old.status = BookingStatus.RESCHEDULED
            old.rescheduled_at = moved_at
            old.rescheduled_by = actor
            old.reschedule_reason_code = reason_code
            old.save(update_fields=['status', 'rescheduled_at', 'rescheduled_by', 'reschedule_reason_code', 'updated_at'])
            new = model.objects.create(
                lead=lead,
                slot=new_slot,
                seat=free[0],
                channel=old.channel,
                created_by=old.created_by,
                referral_status=old.referral_status,
                referral_link=old.referral_link,
                attributed_bde=old.attributed_bde,
                details=old.details,
                rescheduled_from=old,
                assigned_tutor=tutor if carried else None,
                tutor_assigned_at=moved_at if carried else None,
                tutor_assigned_by=actor if carried else None,
                # A new assignment: the tutor's link as it is now. The old
                # booking keeps the one it had.
                tutor_meet_link=tutor.tutor_meet_link if carried else None,
                # A Re-Demo stays one wherever it moves (bookings.redemos).
                **({'redemo_for_id': old.redemo_for_id} if model is DemoBooking else {}),
            )
            history.record(
                old, BookingEventKind.RESCHEDULED, actor=actor,
                from_status=BookingStatus.BOOKED, to_status=BookingStatus.RESCHEDULED, reason_code=reason_code,
                old_slot_id=old.slot_id, new_slot_id=new_slot.id, replacement_id=new.id,
            )
            history.record(
                new, BookingEventKind.CREATED, actor=actor,
                slot_id=new_slot.id, seat=new.seat, referral_status=new.referral_status, via='reschedule',
                rescheduled_from_id=old.id,
            )
            if carried:
                history.record(
                    new, BookingEventKind.TUTOR_ASSIGNED, actor=actor,
                    old_tutor_id=None, new_tutor_id=tutor.pk, via='reschedule',
                )
            # The old booking's communication stops and the new one's is planned from its own slot (outbox).
            outbox.booking_rescheduled(old, new, now)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    log_activity(
        action='booking.reschedule',
        entity_type='booking',
        entity_id=new.id,
        entity_label=slot_label(new_slot),
        # Ids, instants and codes only: no names, no free text.
        context={
            'booking_type': booking_type,
            'rescheduled_from_id': str(old.id),
            'old_slot_starts_at': old.slot.starts_at.isoformat(),
            'new_slot_starts_at': new_slot.starts_at.isoformat(),
            'reason_code': reason_code,
            'lead_id': str(lead.id),
            'tutor_id': _str_or_none(old.assigned_tutor_id),
            'tutor_carried_over': carried,
        },
        actor=actor,
    )
    return RescheduleResult(
        booking=new, previous=old, tutor_carried_over=carried, tutor=tutor,
        tutor_conflict=tutor_conflict, tutor_not_assignable=not_assignable,
    )


def live_booking(lead, model, now, exclude_booking=None):
    """
    The lead's live booking of ``model``'s type -- booked, its slot not yet
    ended, as an enquiry counts it -- ``exclude_booking`` left out, or None:
    the one booking of a type a child may hold at a time (Q26).
    """
    bookings = model.objects.filter(lead=lead, status=BookingStatus.BOOKED, slot__ends_at__gt=now)
    if exclude_booking is not None:
        bookings = bookings.exclude(pk=exclude_booking.pk)
    return bookings.select_related('slot').first()


def lead_commitments(lead, starts_at, ends_at, exclude_booking=None):
    """
    The lead's other live (BOOKED) bookings, of either type, whose slots overlap
    ``[starts_at, ends_at)``, soonest first (Q26). Touching windows do not
    overlap; a rescheduled or cancelled booking holds no time.
    """
    found = []
    for model in BOOKING_MODELS:
        bookings = model.objects.filter(
            lead=lead, status=BookingStatus.BOOKED, slot__starts_at__lt=ends_at, slot__ends_at__gt=starts_at,
        )
        if isinstance(exclude_booking, model):
            bookings = bookings.exclude(pk=exclude_booking.pk)
        found.extend(bookings.select_related('slot'))
    return sorted(found, key=lambda booking: (booking.slot.starts_at, booking.created_at))


def lead_conflict(lead, starts_at, ends_at, exclude_booking=None):
    """The first of lead_commitments, or None."""
    commitments = lead_commitments(lead, starts_at, ends_at, exclude_booking)
    return commitments[0] if commitments else None


def tutor_commitments(tutor, starts_at, ends_at, exclude_booking=None):
    """
    Everything of ``tutor``'s overlapping ``[starts_at, ends_at)`` -- SCHEDULED
    classes and live bookings, as TutorConflicts -- soonest first: what
    find_tutor_conflict checks one window against, read once for a longer one.
    """
    found = [_class_conflict(session) for session in _overlapping_classes(starts_at, ends_at).filter(tutor=tutor)]
    found += [_booking_conflict(booking) for booking in
              _overlapping_bookings(starts_at, ends_at, exclude_booking, assigned_tutor=tutor)]
    return sorted(found, key=lambda conflict: conflict.starts_at)


def is_assignable_tutor(user):
    """
    Whether ``user`` may be given a booking to teach: an active TUTOR account,
    the rule every tutor assignment in the Hub applies (decision D5).
    """
    return bool(
        user is not None
        and user.role == RoleChoices.TUTOR
        and user.is_active
        and user.deactivated_at is None
    )


def assignable_tutors():
    """Every account ``is_assignable_tutor`` accepts, as a queryset: the tutors a picker offers."""
    return User.objects.filter(role=RoleChoices.TUTOR, is_active=True, deactivated_at__isnull=True)


def find_tutor_conflict(tutor, starts_at, ends_at, exclude_booking=None):
    """
    The first thing that keeps ``tutor`` from teaching ``[starts_at, ends_at)``,
    as a TutorConflict, or None. Tuition is one-to-one, so a tutor teaches one
    student at a time: a SCHEDULED class of theirs blocks the window (the rule
    of sessions.services.find_conflict -- attended and cancelled classes do
    not, and touching windows do not overlap), and so does any other booked
    or completed booking assigned to them whose slot overlaps it -- another
    booking in the same slot included, whatever seats remain, and either
    booking type.
    ``exclude_booking`` is the booking being assigned. A cancelled booking
    keeps its tutor but blocks nothing.

    Availability for a slot is this plus is_assignable_tutor; assign_tutor
    repeats both under its locks, so a caller's earlier answer is never enough.
    """
    session = _overlapping_classes(starts_at, ends_at).filter(tutor=tutor).order_by('start_time').first()
    if session is not None:
        return _class_conflict(session)
    booking = find_booking_conflict(tutor, starts_at, ends_at, exclude_booking=exclude_booking)
    if booking is not None:
        return _booking_conflict(booking)
    return None


def tutor_conflicts(tutors, starts_at, ends_at, exclude_booking=None):
    """
    ``find_tutor_conflict`` for many tutors at once, in two queries: each of
    ``tutors`` kept from ``[starts_at, ends_at)``, mapped to its first
    TutorConflict (a class before a booking, as there); a free tutor is
    absent. What a tutor picker shows -- never what an assignment trusts:
    assign_tutor checks again under its locks.
    """
    found = {}
    classes = _overlapping_classes(starts_at, ends_at).filter(tutor__in=tutors).order_by('start_time')
    for session in classes:
        found.setdefault(session.tutor_id, _class_conflict(session))
    for booking in _overlapping_bookings(starts_at, ends_at, exclude_booking, assigned_tutor__in=tutors):
        found.setdefault(booking.assigned_tutor_id, _booking_conflict(booking))
    return found


def find_booking_conflict(tutor, starts_at, ends_at, exclude_booking=None):
    """
    The first booked or completed booking, of either type, assigned to
    ``tutor`` whose slot overlaps ``[starts_at, ends_at)`` (half-open, so
    touching windows do not overlap), with its slot, or None. Cancelled and
    rescheduled bookings keep their tutor but block nothing, and an unassigned
    booking holds no tutor at all.

    The one definition of a tutor's booking commitments: find_tutor_conflict
    asks it before a booking is assigned, and the sessions views before a
    class is scheduled, rescheduled or handed to a tutor -- each under the
    tutor's scheduling lock (sessions.services.lock_scheduling /
    lock_tutor_schedule), so neither write can slip past the other.
    """
    bookings = _overlapping_bookings(starts_at, ends_at, exclude_booking, assigned_tutor=tutor)
    return bookings[0] if bookings else None


def _overlapping_classes(starts_at, ends_at):
    """SCHEDULED classes overlapping ``[starts_at, ends_at)``: the rule of sessions.services.find_conflict."""
    return Session.objects.filter(
        status=SessionStatusChoices.SCHEDULED,
        start_time__lt=ends_at,
        end_time__gt=starts_at,
    )


def _overlapping_bookings(starts_at, ends_at, exclude_booking=None, **filters):
    """
    The booked and completed bookings of both types whose slot overlaps
    ``[starts_at, ends_at)`` and that match ``filters``, ``exclude_booking``
    left out, with their slots, soonest first.
    """
    found = []
    for model in BOOKING_MODELS:
        bookings = model.objects.filter(
            status__in=HOLDS_SEAT,
            slot__starts_at__lt=ends_at,
            slot__ends_at__gt=starts_at,
            **filters,
        )
        if isinstance(exclude_booking, model):
            bookings = bookings.exclude(pk=exclude_booking.pk)
        found.extend(bookings.select_related('slot'))
    return sorted(found, key=lambda booking: (booking.slot.starts_at, booking.created_at))


def _class_conflict(session):
    return TutorConflict(CONFLICT_SESSION, session.id, session.start_time, session.end_time)


def _booking_conflict(booking):
    return TutorConflict(
        CONFLICT_BOOKING, booking.id, booking.slot.starts_at, booking.slot.ends_at, booking_type=booking.booking_type,
    )


def upcoming_assignments(tutor, now=None):
    """
    The booked bookings, of either type, assigned to ``tutor`` whose slot has
    not ended, soonest first. An account holding any may not stop being an
    active tutor (Team deactivation or role change, the Django admin): there
    is no rule yet for handing a booking to another tutor, so they are
    reassigned or unassigned first (assign_tutor / unassign_tutor), never left
    on an account that cannot teach them (one already started cannot be handed
    over, so the account waits for its slot to end). The caller holds the account's row
    lock, which assign_tutor also takes, so no assignment can land after the
    count.
    """
    now = now or timezone.now()
    found = []
    for model in BOOKING_MODELS:
        found.extend(
            model.objects.filter(assigned_tutor=tutor, status=BookingStatus.BOOKED, slot__ends_at__gt=now)
            .select_related('slot')
        )
    return sorted(found, key=lambda booking: (booking.slot.starts_at, booking.created_at))


def assign_tutor(booking, tutor, actor=None, now=None):
    """
    Make ``tutor`` the one who teaches ``booking``; returns (booking, changed).

    Only an active TUTOR (else TutorNotAssignable), only while the booking is
    booked (BookingCancelled, BookingCompleted, BookingRescheduled), its tutor
    has not started it (BookingStarted) and its slot has not ended
    (SlotEnded) -- a booking whose scheduled time passed with no start may
    still be handed to a tutor who can take it -- and
    only when the tutor is free for the whole slot (TutorUnavailable, see
    find_tutor_conflict) -- and, for a Re-Demo, never the tutor who taught
    a Demo of its chain (RedemoOriginalTutor, RedemoEarlierTutor). Every check is made again under the locks, whatever
    the caller saw before. The same tutor again changes nothing and is not
    logged; another tutor replaces the current one -- a reassignment, checked
    exactly like a first assignment.
    """
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            booking = _locked_booking(booking)
            _check_tutor_changeable(booking, now)
            tutor = _locked_tutor(tutor.pk)
            if not is_assignable_tutor(tutor):
                raise TutorNotAssignable()
            if getattr(booking, 'redemo_for_id', None) is not None:
                check_redemo_tutor(ReDemoRequest.objects.select_related('demo_booking').get(pk=booking.redemo_for_id),
                                   tutor.pk)
            if booking.assigned_tutor_id == tutor.pk:
                return booking, False
            conflict = find_tutor_conflict(tutor, booking.slot.starts_at, booking.slot.ends_at, exclude_booking=booking)
            if conflict is not None:
                raise TutorUnavailable(conflict)
            previous_tutor_id = booking.assigned_tutor_id
            booking.assigned_tutor = tutor
            booking.tutor_assigned_at = timezone.now()
            booking.tutor_assigned_by = actor
            # The new tutor's permanent link as it is now, read under their row lock.
            booking.tutor_meet_link = tutor.tutor_meet_link
            booking.save(update_fields=[
                'assigned_tutor', 'tutor_assigned_at', 'tutor_assigned_by', 'tutor_meet_link', 'updated_at',
            ])
            history.record(
                booking, BookingEventKind.TUTOR_ASSIGNED, actor=actor,
                old_tutor_id=previous_tutor_id, new_tutor_id=tutor.pk,
            )
            # A waiting confirmed message may now have its tutor and Meet link (outbox).
            outbox.tutor_changed(booking, now)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    _log_tutor_change(booking, 'booking.assign_tutor', actor, previous_tutor_id, tutor.pk)
    return booking, True


def unassign_tutor(booking, actor=None, now=None):
    """
    Take the tutor off ``booking``, clearing who was assigned, when and by
    whom; returns (booking, changed). Under the same rules as assign_tutor --
    booked, not started, slot not ended -- so a cancelled, started or past
    booking keeps the tutor it had. A booking with no tutor is left as it is.
    """
    now = now or timezone.now()
    try:
        with transaction.atomic():
            _set_lock_timeout()
            booking = _locked_booking(booking)
            _check_tutor_changeable(booking, now)
            previous_tutor_id = booking.assigned_tutor_id
            if previous_tutor_id is None:
                return booking, False
            booking.assigned_tutor = None
            booking.tutor_assigned_at = None
            booking.tutor_assigned_by = None
            booking.tutor_meet_link = None
            booking.save(update_fields=[
                'assigned_tutor', 'tutor_assigned_at', 'tutor_assigned_by', 'tutor_meet_link', 'updated_at',
            ])
            history.record(booking, BookingEventKind.TUTOR_UNASSIGNED, actor=actor, old_tutor_id=previous_tutor_id)
            # An unsent confirmed message waits again for a tutor (outbox).
            outbox.tutor_changed(booking, now)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    _log_tutor_change(booking, 'booking.unassign_tutor', actor, previous_tutor_id, None)
    return booking, True


def start_booking(booking, tutor, now=None):
    """
    Record that ``tutor`` has started teaching ``booking``: their Start Demo or
    Start Diagnostic, the only thing that starts a booking -- its scheduled
    time alone never does (bookings.lifecycle). Returns (booking, changed); a
    booking already started is left as it is, however often Start is sent
    again (a second click, another tab), with one STARTED event in its history.

    Only the booking's assigned tutor (anyone else is told it does not exist,
    BookingNotAssigned), only while it is booked (CompletedNotStartable,
    CancelledNotStartable, RescheduledNotStartable), and only from START_EARLY
    before its slot starts (StartTooEarly) until the slot ends
    (StartWindowClosed). ``started_at`` is the server's clock read under the
    locks (``now`` pins it), so the moment checked is the moment recorded.

    Locks: the slot, then the booking (_locked_booking), the order every
    booking write takes them in. A Start racing a cancellation, a reschedule,
    a tutor change or another Start waits for it, or it for the Start, and
    whichever commits second sees what the first did. Its communication steps
    keep their scheduled times and the after-activity message still follows
    completion; the automatic messages before the class no longer go once it
    has started (communications.rendering, BOOKING_ACTIVE), as the BDE's
    confirmation actions already close.
    """
    try:
        with transaction.atomic():
            _set_lock_timeout()
            booking = _locked_booking(booking)
            at = now or timezone.now()
            if booking.assigned_tutor_id is None or booking.assigned_tutor_id != tutor.pk:
                raise BookingNotAssigned()
            if booking.status in CONDUCTED:
                raise CompletedNotStartable()
            if booking.status == BookingStatus.RESCHEDULED:
                raise RescheduledNotStartable()
            if booking.status != BookingStatus.BOOKED:
                raise CancelledNotStartable()
            if booking.started_at is not None:
                return booking, False
            if at < start_opens_at(booking.slot):
                raise StartTooEarly()
            if at >= booking.slot.ends_at:
                raise StartWindowClosed()
            booking.started_at = at
            booking.started_by = tutor
            booking.save(update_fields=['started_at', 'started_by', 'updated_at'])
            history.record(booking, BookingEventKind.STARTED, actor=tutor)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    log_activity(
        action='booking.start',
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(booking.slot),
        # Ids and instants only, as for every booking entry.
        context={
            'booking_type': booking.booking_type,
            'slot_starts_at': booking.slot.starts_at.isoformat(),
            'started_at': booking.started_at.isoformat(),
            'lead_id': str(booking.lead_id),
        },
        actor=tutor,
    )
    return booking, True


def set_tutor_meet_link(tutor, meet_link, actor=None, now=None):
    """
    Make ``meet_link`` -- in its stored form (accounts.meet_links), or None to
    remove it -- ``tutor``'s permanent Google Meet link. Returns (tutor,
    changed, bookings): the account as saved, whether its link changed, and
    the bookings whose link changed with it, soonest first.

    Each live booking assigned to the tutor -- booked, its slot not yet ended,
    as an enquiry counts it -- and not started yet takes the new link too, so
    the classes still to be taught use it. Every other booking keeps the link
    it had: one started, or whose slot has ended, or one completed, cancelled
    or moved, records the room it was taught in (or was to be), whatever the
    tutor's link becomes. Each booking
    changed records MEET_LINK_UPDATED in its history -- whether it has a link,
    never the link. Only a TUTOR account has one (NotATutor), active or not.
    Who may set it -- an administrator -- is the caller's check, and so is the
    activity log.

    Locks: the tutor's live bookings first, then the account row -- the order
    assign_tutor takes a booking and its tutor in -- so an assignment racing
    this change either commits first and is updated here, or waits for it and
    copies the new link.
    """
    now = now or timezone.now()
    live = {
        'assigned_tutor_id': tutor.pk, 'status': BookingStatus.BOOKED, 'slot__ends_at__gt': now,
        'started_at__isnull': True,
    }
    try:
        with transaction.atomic():
            _set_lock_timeout()
            for model in BOOKING_MODELS:
                list(model.objects.select_for_update(of=('self',)).filter(**live).order_by('pk').only('pk'))
            account = User.objects.select_for_update(no_key=True).filter(pk=tutor.pk).first()
            if account is None or account.role != RoleChoices.TUTOR:
                raise NotATutor()
            if account.tutor_meet_link == meet_link:
                return account, False, []
            account.tutor_meet_link = meet_link
            account.save(update_fields=['tutor_meet_link', 'updated_at'])
            changed = []
            for model in BOOKING_MODELS:
                for booking in model.objects.filter(**live).select_related('slot'):
                    if booking.tutor_meet_link == meet_link:
                        continue
                    booking.tutor_meet_link = meet_link
                    booking.save(update_fields=['tutor_meet_link', 'updated_at'])
                    history.record(
                        booking, BookingEventKind.MEET_LINK_UPDATED, actor=actor, has_meet_link=meet_link is not None,
                    )
                    # Its unsent confirmed message goes with the new link, or waits for one (outbox).
                    outbox.meet_link_changed(booking, now)
                    changed.append(booking)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    return account, True, sorted(changed, key=lambda booking: (booking.slot.starts_at, booking.created_at))


def close_slot(booking_type, local_date, local_time, actor=None, reason=''):
    """Close one slot: it shows as Fully Booked and takes no new booking. Returns (slot, changed)."""
    with transaction.atomic():
        _set_lock_timeout()
        slot = _locked_slot(booking_type, local_date, local_time)
        if slot.closed_at is not None:
            return slot, False
        slot.closed_at = timezone.now()
        slot.closed_by = actor
        slot.close_reason = reason or ''
        slot.save(update_fields=['closed_at', 'closed_by', 'close_reason'])
    _log_slot(slot, 'booking_slot.close', actor, slot.close_reason)
    return slot, True


def reopen_slot(booking_type, local_date, local_time, actor=None):
    """Reopen a closed slot. Returns (slot or None, changed)."""
    with transaction.atomic():
        _set_lock_timeout()
        slot = (
            BookingSlot.objects.select_for_update()
            .filter(booking_type=booking_type, local_date=local_date, local_time=local_time)
            .first()
        )
        if slot is None or slot.closed_at is None:
            return slot, False
        slot.closed_at = None
        slot.closed_by = None
        slot.close_reason = ''
        slot.save(update_fields=['closed_at', 'closed_by', 'close_reason'])
    _log_slot(slot, 'booking_slot.reopen', actor, '')
    return slot, True


def set_slots_closed(booking_type, local_date, times, closed, actor=None, reason=''):
    """
    Close (``closed=True``) or reopen several slots of one date together: all
    of them, or -- when a slot stays locked past LOCK_TIMEOUT -- none
    (BookingBusy). Bookings are never touched: a closed slot keeps the ones it
    holds, and a reopened one takes new ones only while seats remain. Slots
    are locked in time order, so two such changes cannot deadlock. Returns the
    times whose state changed.
    """
    changed = []
    try:
        with transaction.atomic():
            for start in sorted(set(times)):
                if closed:
                    _slot, did_change = close_slot(booking_type, local_date, start, actor=actor, reason=reason)
                else:
                    _slot, did_change = reopen_slot(booking_type, local_date, start, actor=actor)
                if did_change:
                    changed.append(start)
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            raise BookingBusy() from exc
        raise
    return changed


def set_schedule(booking_type, times, actor=None, via='model'):
    """
    Make ``times`` exactly the active times of ``booking_type``: listed times
    are created or reactivated, the others deactivated (never deleted, so
    bookings made at a retired time keep their slot). Returns (added, removed).
    """
    wanted = set(times)
    with transaction.atomic():
        current = {entry.start_time: entry for entry in SlotTime.objects.select_for_update().filter(booking_type=booking_type)}
        added = sorted(t for t in wanted if t not in current or not current[t].is_active)
        removed = sorted(t for t, entry in current.items() if entry.is_active and t not in wanted)
        for start in added:
            SlotTime.objects.update_or_create(booking_type=booking_type, start_time=start, defaults={'is_active': True})
        SlotTime.objects.filter(booking_type=booking_type, start_time__in=removed).update(is_active=False, updated_at=timezone.now())
    if added or removed:
        log_activity(
            action='booking_schedule.update',
            entity_type='booking_schedule',
            entity_id=booking_type,
            entity_label=f'{booking_type.title()} schedule',
            changes={'times': {
                'old': sorted(_hhmm(t) for t, entry in current.items() if entry.is_active),
                'new': sorted(_hhmm(t) for t in wanted),
            }},
            context={'added': [_hhmm(t) for t in added], 'removed': [_hhmm(t) for t in removed], 'via': via},
            actor=actor,
        )
    return added, removed


def slot_label(slot):
    """'Demo · 28 Oct 2026, 19:30 IST' -- what the activity log names a slot by."""
    return f'{slot.get_booking_type_display()} · {slot.local_date:%d %b %Y}, {_hhmm(slot.local_time)} IST'


# ---------------------------------------------------------------- helpers

def _set_lock_timeout():
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")


def _locked_slot(booking_type, local_date, local_time):
    starts_at, ends_at = slot_instants(local_date, local_time)
    slot, _created = BookingSlot.objects.get_or_create(
        booking_type=booking_type,
        local_date=local_date,
        local_time=local_time,
        defaults={'starts_at': starts_at, 'ends_at': ends_at},
    )
    return BookingSlot.objects.select_for_update().get(pk=slot.pk)


def _locked_lead(lead_id):
    """
    Lead ``lead_id`` read under its row lock, FOR NO KEY UPDATE: the lead-level
    lock every booking of the child queues on (Q26, design B.7), taken after
    the slot locks and before the booking's. NO KEY leaves rows that only
    reference the lead (a new booking, an event) unblocked.
    """
    return Lead.objects.select_for_update(no_key=True).get(pk=lead_id)


def _locked_booking(booking):
    """``booking`` read again under its slot's lock and then its own: the order every booking write takes them in."""
    BookingSlot.objects.select_for_update().filter(pk=booking.slot_id).first()
    return type(booking).objects.select_for_update(of=('self',)).select_related('slot', 'lead').get(pk=booking.pk)


def _cancel_locked(booking, reason_code, actor, now, extra_fields=()):
    """
    Cancel ``booking``, already read under its locks and checked, for
    ``reason_code``: its status, its history and the event that stops its
    communication (open tasks cancelled, unsent messages stopped, once the
    outbox applies it) -- in the caller's transaction.
    ``extra_fields`` are other fields the caller changed, saved with it.
    """
    previous_status = booking.status
    booking.status = BookingStatus.CANCELLED
    booking.cancelled_at = timezone.now()
    booking.cancelled_by = actor
    booking.cancel_reason_code = reason_code
    booking.save(update_fields=[
        'status', 'cancelled_at', 'cancelled_by', 'cancel_reason_code', *extra_fields, 'updated_at',
    ])
    history.record(
        booking, BookingEventKind.CANCELLED, actor=actor,
        from_status=previous_status, to_status=booking.status, reason_code=reason_code,
    )
    outbox.booking_cancelled(booking, now)


def _log_cancellation(booking, reason_code, actor):
    log_activity(
        action='booking.cancel',
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(booking.slot),
        # The code only, never a free-text reason (M1).
        context={'booking_type': booking.booking_type, 'reason_code': reason_code, 'lead_id': str(booking.lead_id)},
        actor=actor,
    )


def _check_tutor_changeable(booking, now):
    if booking.status in CONDUCTED:
        raise BookingCompleted()
    if booking.status == BookingStatus.RESCHEDULED:
        raise BookingRescheduled()
    if booking.status != BookingStatus.BOOKED:
        raise BookingCancelled()
    if booking.started_at is not None:
        raise BookingStarted()
    if booking.slot.ends_at <= now:
        raise SlotEnded()


def _locked_tutor(tutor_id):
    """
    Account ``tutor_id``, or None, once nothing else is scheduling it: first
    the tutor's scheduling lock (sessions.services.lock_tutor_schedule, the
    tutor key of lock_scheduling), which a class being scheduled for this
    tutor holds until it commits, so the conflict check then sees it; then the
    account row, locked FOR NO KEY UPDATE like Team's
    (accounts.team.locked_staff_account), so the account cannot be deactivated
    before this assignment commits. NO KEY leaves rows that only reference the
    account (a new session, a log entry) unblocked.
    """
    lock_tutor_schedule(tutor_id)
    return User.objects.select_for_update(no_key=True).filter(pk=tutor_id).first()


def _diagnostic_tutor(diagnostic, slot):
    """
    The tutor of the completed Diagnostic ``diagnostic`` for a new Demo of the
    same lead in ``slot``, or None: no Diagnostic, one not completed, or a
    tutor who can no longer take it -- not an active tutor
    (is_assignable_tutor) or not free for the whole slot (find_tutor_conflict).
    The Demo is then booked unassigned, never refused. Read under
    assign_tutor's tutor locks (_locked_tutor), after the slot's and the
    lead's, which the caller holds -- the order of every booking write -- so
    what is checked here still holds when the Demo commits.
    """
    if diagnostic is None or diagnostic.status != BookingStatus.COMPLETED:
        return None
    tutor = _locked_tutor(diagnostic.assigned_tutor_id)
    if not is_assignable_tutor(tutor):
        return None
    if find_tutor_conflict(tutor, slot.starts_at, slot.ends_at) is not None:
        return None
    return tutor


def _diagnostic_tutor_columns(tutor):
    """
    A new Demo's tutor columns for ``tutor`` (None: unassigned), as
    assign_tutor writes them, with their Meet link as it is now; assigned by
    nobody -- the system, not whoever booked or invited.
    """
    if tutor is None:
        return {}
    return {'assigned_tutor': tutor, 'tutor_assigned_at': timezone.now(), 'tutor_meet_link': tutor.tutor_meet_link}


def _record_diagnostic_tutor(booking, tutor, diagnostic):
    """``booking``'s history: ``tutor`` assigned from ``diagnostic`` (none when the Demo was booked unassigned)."""
    if tutor is not None:
        history.record(
            booking, BookingEventKind.TUTOR_ASSIGNED,
            old_tutor_id=None, new_tutor_id=tutor.pk, via='diagnostic', diagnostic_booking_id=diagnostic.pk,
        )


def _log_tutor_change(booking, action, actor, old_tutor_id, new_tutor_id):
    log_activity(
        action=action,
        entity_type='booking',
        entity_id=booking.id,
        entity_label=slot_label(booking.slot),
        # Ids only, as for every booking entry: no student, parent, phone or tutor name.
        context={
            'booking_type': booking.booking_type,
            'slot_starts_at': booking.slot.starts_at.isoformat(),
            'lead_id': str(booking.lead_id),
            'old_tutor_id': _str_or_none(old_tutor_id),
            'new_tutor_id': _str_or_none(new_tutor_id),
        },
        actor=actor,
    )


def _bookings_since(phone_key, since):
    """How many bookings, of either type, the phone number ``phone_key`` has made since ``since``."""
    return sum(
        model.objects.filter(lead__phone_key=phone_key, created_at__gte=since).count() for model in BOOKING_MODELS
    )


def _check_offered(booking_type, local_date, local_time, now):
    """A slot the public pages offer: a date in the window (DateOutOfWindow) and an active time (SlotUnavailable)."""
    if local_date not in booking_window(booking_type, now):
        raise DateOutOfWindow()
    if not SlotTime.objects.filter(booking_type=booking_type, start_time=local_time, is_active=True).exists():
        raise SlotUnavailable()


def _free_seat(model, slot, lead, phone_key, now):
    """
    The seat a new ``model`` booking of ``lead`` takes in ``slot``, read under
    the slot's and the lead's locks: the lowest free one (1-3). Refused when the
    lead already holds a live booking of this type (LeadAlreadyBooked) or one
    of either type at an overlapping time (LeadTimeConflict, Q26), when the
    slot is closed or full (SlotFull), and when the phone number ``phone_key``
    has made settings.BOOKING_PHONE_DAILY_LIMIT bookings in a day
    (TooManyBookings) -- in that order.
    """
    seat = _open_seat(model, slot, lead, now)
    since = timezone.now() - timedelta(days=1)
    if _bookings_since(phone_key, since) >= settings.BOOKING_PHONE_DAILY_LIMIT:
        raise TooManyBookings()
    return seat


def _open_seat(model, slot, lead, now):
    """_free_seat's checks but the phone number's daily limit, which staff booking for a lead are not held to."""
    live = live_booking(lead, model, now)
    if live is not None:
        raise LeadAlreadyBooked(live)
    clash = lead_conflict(lead, slot.starts_at, slot.ends_at)
    if clash is not None:
        raise LeadTimeConflict(clash)
    if slot.closed_at is not None:
        raise SlotFull()
    taken = set(model.objects.filter(slot=slot, status__in=HOLDS_SEAT).values_list('seat', flat=True))
    free = [seat for seat in range(1, min(slot.capacity, SLOT_CAPACITY) + 1) if seat not in taken]
    if not free:
        raise SlotFull()
    return free[0]


def _invite_repeat(invite, at, local_date, local_time):
    """
    The booking ``invite`` already made in this slot, still holding its seat,
    for a repeated submission; None while the invitation is active at ``at``.
    Refused once it is used for anything else (InviteUsed), revoked
    (InviteRevoked) or expired (InviteExpired).
    """
    if invite.used_at is not None:
        booking = invite.demo_booking
        if (booking is not None and booking.status in HOLDS_SEAT
                and (booking.slot.local_date, booking.slot.local_time) == (local_date, local_time)):
            return booking
        raise InviteUsed()
    if invite.revoked_at is not None:
        raise InviteRevoked()
    if at >= invite.expires_at:
        raise InviteExpired()
    return None


def _lead_submission(lead, display_time, student_timezone=''):
    """
    A booking's ``details`` from its lead, in the keys a public booking submits
    them under (_submitted); ``student_timezone`` is the zone the booking's own
    page showed its time in ('' when none did: a Re-Demo an administrator schedules).
    """
    return {
        'parent_name': lead.parent_name,
        'phone': f'{lead.phone_dial_code} {lead.phone_number}',
        'student_name': lead.student_name,
        'school': lead.school_name,
        'student_class': lead.grade,
        'syllabus': lead.syllabus,
        'country': lead.country,
        'display_time': display_time,
        'student_timezone': student_timezone,
    }


def _lead_details(request):
    return {
        'parent_name': request.parent_name,
        'phone_dial_code': request.phone_dial_code,
        'phone_number': request.phone_number,
        'student_name': request.student_name,
        'school': request.school,
        'student_class': request.student_class,
        'syllabus': request.syllabus,
        'country': request.country,
        'student_timezone': request.student_timezone,
    }


def _submitted(request):
    return {
        'parent_name': request.parent_name,
        'phone': f'{request.phone_dial_code} {request.phone_number}',
        'student_name': request.student_name,
        'school': request.school,
        'student_class': request.student_class,
        'syllabus': request.syllabus,
        'country': request.country,
        'display_time': request.display_time,
        # The zone the page showed the slot in, kept as it was used: a lead's
        # zone may be corrected later, and this booking's record stays.
        'student_timezone': student_timezones.clean(request.student_timezone),
    }


def _log_slot(slot, action, actor, reason):
    log_activity(
        action=action,
        entity_type='booking_slot',
        entity_id=slot.id,
        entity_label=slot_label(slot),
        context={'booking_type': slot.booking_type, 'reason': reason} if reason else {'booking_type': slot.booking_type},
        actor=actor,
    )


def _hhmm(value):
    return value.strftime('%H:%M')


def _str_or_none(value):
    return str(value) if value else None
