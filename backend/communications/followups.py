"""
A BDE's follow-ups (GET /api/bde/follow-ups/, communications.bde_views): a
list of reminders -- what needs the BDE's attention now, and nothing the
system does by itself. Five reminders, each read from where its work is
recorded, never copied, and each gone from the list once it is resolved or
its time is up:

    NEW_ENQUIRY_CALL     an enquiry given to them (bookings.ownership) rather
                         than added by them: call the parent. Shown for 24
                         hours from when it became theirs (the lead's
                         owner_assigned_at), while its status is New
                         (bookings.lead_status) -- gone the moment it is not,
                         a Demo or Diagnostic booked or otherwise
    PARENT_CONFIRMATION  a Demo or Diagnostic whose parent has not answered,
                         from its confirmation request's due time -- 12 hours
                         before it, or at once for one booked later than that
                         (planner.plan_booking) -- until the answer is
                         recorded or the class starts. The BDE sends the
                         request from their own WhatsApp and says so (Mark
                         as sent); neither ends the reminder -- only the
                         answer does
    PRE_ACTIVITY_CALL    from 15 minutes before a Demo or Diagnostic until it
                         starts -- its scheduled start, or its tutor's Start
                         if earlier: call the parent. A reminder only: nothing
                         is recorded on it and nothing asks whether the BDE
                         called; its communication step closes by itself at
                         the start (planner.close_expired). A booking
                         cancelled or moved takes its reminder with it; the
                         booking a move makes has its own, 15 minutes before
                         its new start
    TUTOR_REPORT         the tutor submitted the booking's report: share it
                         with the parent. Shown for 24 hours, until the BDE
                         sends it from the enquiry's tutor feedback (a
                         reports.ReportShare)
    REDEMO_CONFIRMATION  an administrator scheduled a Re-Demo, its date, time
                         and tutor chosen (bookings.redemos): confirm it with
                         the parent, until their answer is recorded or it starts

The acknowledgement, the confirmed and after-activity messages and what
WhatsApp reports about them, a report being submitted, a tutor being assigned
and a booking being completed are never reminders: they are the system's,
and stay in the booking's communication and history. Nor is a Re-Demo
request, until the Re-Demo is scheduled. A reminder that is over is not kept
here: what happened stays where it belongs -- the enquiry's status and
bookings, the booking's communication, the report's shares.

Whose a reminder is follows the lead's owner now, never who owned it when it
began: a lead given to another BDE takes its reminders with it, as its
communication goes (communications.views), and the BDE before sees none of
them -- a new enquiry's call starting its 24 hours again for its new BDE.
A reminder is Due today when the moment it is due by -- the class's start,
or the end of its 24 hours -- falls on today's Indian date, and Pending when
later; none outlives that moment, so none is ever overdue. Acting on one
stays with the API that owns its record.

Each row is written out field by field, so nothing reaches the BDE by being
added elsewhere: what is due and when, the booking it is for, and whose it is
-- the parent's name and number, which the BDE's own enquiry shows them.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from django.db.models import Q, TextChoices

from accounts.authz import has_app_permission
from bookings.enquiries import booking_brief, enquiry_brief
from bookings.lead_status import LeadStatus, with_status
from bookings.lifecycle import activity_state
from bookings.models import BOOKING_MODELS, BookingStatus, DemoBooking, DiagnosticBooking, Lead, ParentConfirmation
from bookings.scheduling import BOOKING_TIMEZONE, indian_today
from reports.models import REPORT_MODELS

from .models import CommunicationTask, Message, MessageStatus, Step, TaskStatus
from .overview import message_state, sent_at
from .redemo_messages import redemo_messages


class FollowUpType(TextChoices):
    """The five reminders, in the order an enquiry meets them."""
    NEW_ENQUIRY_CALL = 'NEW_ENQUIRY_CALL', 'Call new enquiry'
    PARENT_CONFIRMATION = 'PARENT_CONFIRMATION', 'Parent confirmation'
    PRE_ACTIVITY_CALL = 'PRE_ACTIVITY_CALL', 'Pre-activity call'
    TUTOR_REPORT = 'TUTOR_REPORT', 'Share tutor report'
    REDEMO_CONFIRMATION = 'REDEMO_CONFIRMATION', 'Re-Demo confirmation'
    TOKEN_TUITION = 'TOKEN_TUITION', 'Collect token reservation tuition'


class FollowUpState(TextChoices):
    DUE_TODAY = 'DUE_TODAY', 'Due today'
    PENDING = 'PENDING', 'Pending'
    OVERDUE = 'OVERDUE', 'Overdue'


TODAY, UPCOMING = 'today', 'upcoming'
DUE_FILTERS = (TODAY, UPCOMING, 'overdue')
_DUE_STATES = {TODAY: FollowUpState.DUE_TODAY, UPCOMING: FollowUpState.PENDING}
_DUE_STATES['overdue'] = FollowUpState.OVERDUE
_TYPE_ORDER = {value: index for index, value in enumerate(FollowUpType.values)}

# How long the reminders an event starts are shown: a new enquiry's call from
# when it became its BDE's, a report's sharing from its submission.
REMINDER_WINDOW = timedelta(hours=24)

SEND_COMMUNICATIONS = 'accounts.send_lead_communications'
RECORD_CONFIRMATION = 'accounts.record_parent_confirmation'
VIEW_OWN_LEAD_REPORTS = 'accounts.view_own_lead_reports'


@dataclass
class Item:
    """One reminder as read, before it is written out (row)."""
    type: str
    id: object
    lead: Lead
    due_at: datetime
    booking: object = None
    state: str = ''
    # When the call's reminder is shown from (its 15 minutes before the start).
    opens_at: datetime = None
    # The parent confirmation's request message, once the parent was asked.
    request: Message = None
    actions: dict = field(default_factory=dict)
    reservation: dict = None


# ---------------------------------------------------------------- reading

def _today_bounds(now):
    """Today's Indian date as the two instants that bound it -- the day the slots are booked in."""
    start = datetime.combine(indian_today(now), time.min, tzinfo=BOOKING_TIMEZONE)
    return start, start + timedelta(days=1)


def _permissions(user, request):
    names = (SEND_COMMUNICATIONS, RECORD_CONFIRMATION, VIEW_OWN_LEAD_REPORTS)
    return {name: has_app_permission(user, name, request) for name in names}


def _actions(open_whatsapp=False, mark_request_sent=False, record_answer=False):
    """
    What the caller may do on a reminder from the list: each action the API
    that owns it checks again. Open WhatsApp with the confirmation request
    filled in (writes nothing, so it stays on once the request is sent); mark
    the request as sent from it (communications.services); record the answer.
    """
    return {
        'open_whatsapp': open_whatsapp,
        'mark_request_sent': mark_request_sent,
        'record_answer': record_answer,
    }


def open_items(user, now, request=None, enquiry=None):
    """
    The reminders of the leads ``user`` owns now -- one lead's with
    ``enquiry`` -- soonest due first, each with its state and what ``user``
    may do on it. A report's only for one who may see the reports.
    """
    can = _permissions(user, request)
    items = [
        *_enquiry_calls(user, now, enquiry),
        *_confirmations(user, now, enquiry, can),
        *_calls(user, now, enquiry),
    ]
    if can[VIEW_OWN_LEAD_REPORTS]:
        items += _reports(user, now, enquiry)
    if has_app_permission(user, 'accounts.manage_initial_sales', request):
        items += _token_reservations(user, now, enquiry)
    end_of_today = _today_bounds(now)[1]
    for item in items:
        if not item.state:
            item.state = FollowUpState.DUE_TODAY if item.due_at < end_of_today else FollowUpState.PENDING
    return sorted(items, key=lambda item: (item.due_at, _TYPE_ORDER[item.type], str(item.id)))


def _token_reservations(user, now, enquiry=None):
    # Derived from one reservation row, from the moment it is made until the student enrolls -- the full
    # tuition verified (sales.payments.succeed): no reminder jobs or duplicate records, and nothing clears
    # or hides it before. Due three days before the balance deadline, overdue after it, and still listed.
    # It stays with the enquiry's current BDE, flagged for an administrator when the enquiry was reassigned
    # or its plan issued by another BDE: an administrator's quote is the BDE's to collect against too
    # (sales.quotes.may_act_on).
    from sales.payment_models import Purchase, Sale
    from sales.payments import deadline_state, received, reservation_deadline, token_state
    from sales.quotes import _collection_amount, issued_by_admin, latest_quote
    from sales.pricing import plain
    reservations = Sale.objects.filter(kind='TOKEN', student__isnull=True, enquiry__owner_bde=user).select_related('enquiry')
    if enquiry:
        reservations = reservations.filter(enquiry_id=enquiry)
    items = []
    today = indian_today(now)
    for sale in reservations:
        paid = received(sale)
        purchase = Purchase.objects.filter(sale=sale, is_initial=True).first()
        quote = None if purchase else latest_quote(sale.enquiry)
        package = purchase.amount if purchase else (
            _collection_amount(quote) if quote and quote.status == 'ISSUED' and quote.currency == 'AED' else None)
        token = sale.payments.filter(purpose='TOKEN').order_by('-created_at').first()
        # The quote Sales & Payment checks (sales.payments.sale_data): the pinned one, else the latest, even cancelled.
        owner_quote = purchase.quote if purchase else quote
        review = ('REASSIGNED' if sale.original_bde_id != user.pk
                  else 'PLAN_OWNER' if owner_quote is not None and owner_quote.created_by_id != user.pk
                  and not issued_by_admin(owner_quote.created_by) else None)
        deadline = reservation_deadline(sale)
        due = datetime.combine(deadline - timedelta(days=3), time(hour=9), tzinfo=BOOKING_TIMEZONE)
        items.append(Item(FollowUpType.TOKEN_TUITION, sale.pk, sale.enquiry, due,
                          state={'OVERDUE': FollowUpState.OVERDUE, 'DUE': FollowUpState.DUE_TODAY, 'UPCOMING': FollowUpState.PENDING}[deadline_state(sale, today)],
                          reservation={'reference': sale.reservation_reference, 'expected_start_date': sale.expected_start_date.isoformat(),
                                       'balance_due_date': sale.balance_due_date.isoformat() if sale.balance_due_date else None,
                                       'token_status': token_state(sale, paid, today), 'token_paid': bool(paid['token']),
                                       # The token payment as it stands: received, a link awaiting payment, failed or expired; None before one.
                                       'payment_status': 'SUCCEEDED' if paid['token'] else token.status if token else None,
                                       'remaining_amount': plain(package - paid['amount']) if package is not None else None,
                                       'admin_review': review is not None, 'admin_review_reason': review}))
    return items


def _enquiry_calls(user, now, enquiry):
    """
    New enquiries to call: given to ``user`` in the last 24 hours -- one they
    added themselves is theirs already -- and still New, as the enquiry's
    status says (bookings.lead_status).
    """
    leads = Lead.objects.filter(owner_bde=user, owner_assigned_at__gt=now - REMINDER_WINDOW).exclude(created_by=user)
    if enquiry:
        leads = leads.filter(pk=enquiry)
    return [
        Item(FollowUpType.NEW_ENQUIRY_CALL, lead.id, lead, lead.owner_assigned_at + REMINDER_WINDOW)
        for lead in with_status(leads, now).filter(lead_status=LeadStatus.NEW)
    ]


def _awaiting(model, user, now, enquiry):
    """``model``'s bookings of ``user``'s leads, still to come and not yet started, whose parent has not answered."""
    bookings = model.objects.filter(
        lead__owner_bde=user, status=BookingStatus.BOOKED, started_at__isnull=True, slot__starts_at__gt=now,
        parent_confirmation=ParentConfirmation.AWAITING,
    ).select_related('slot', 'lead')
    return bookings.filter(lead_id=enquiry) if enquiry else bookings


def _confirmations(user, now, enquiry, can):
    items = []
    for model in BOOKING_MODELS:
        # From the confirmation request's due time: 12 hours before the start, or
        # at once for a booking made later than that. A Re-Demo has no steps.
        bookings = list(_awaiting(model, user, now, enquiry).filter(
            communication_tasks__step=Step.CONFIRMATION_REQUEST, communication_tasks__due_at__lte=now,
        ))
        requests = _confirmation_requests(model, bookings)
        for booking in bookings:
            asked = requests.get(booking.pk)
            items.append(Item(
                FollowUpType.PARENT_CONFIRMATION, booking.id, booking.lead, booking.slot.starts_at, booking=booking,
                request=asked,
                actions=_actions(
                    open_whatsapp=can[SEND_COMMUNICATIONS],
                    mark_request_sent=can[SEND_COMMUNICATIONS] and (asked is None or asked.markable_as_sent),
                    record_answer=can[RECORD_CONFIRMATION],
                ),
            ))
    # A Re-Demo from when an administrator schedules it -- its date, time and
    # tutor chosen -- never while it is only requested.
    for booking in _awaiting(DemoBooking, user, now, enquiry).filter(redemo_for__isnull=False):
        items.append(Item(
            FollowUpType.REDEMO_CONFIRMATION, booking.id, booking.lead, booking.slot.starts_at, booking=booking,
            actions=_actions(record_answer=can[RECORD_CONFIRMATION]),
        ))
    return items


def _column(model):
    """The column of ``model``'s bookings in the communication tables."""
    return 'diagnostic_booking' if model is DiagnosticBooking else 'demo_booking'


def _confirmation_requests(model, bookings):
    """The confirmation request each of ``bookings`` has, by booking id: its parent was asked."""
    column = _column(model)
    messages = Message.objects.filter(
        **{f'{column}__in': bookings}, template__step=Step.CONFIRMATION_REQUEST,
    ).select_related('sent_by').prefetch_related('attempts')
    return {getattr(message, f'{column}_id'): message for message in messages}


def _calls(user, now, enquiry):
    """
    The 15-minute call reminders on now: from 15 minutes before a booking
    still booked and not started until its start, for its lead's BDE now. A
    reminder only, so nothing to act on but calling or messaging the parent.
    """
    def booked(column):
        return Q(**{
            f'{column}__lead__owner_bde': user, f'{column}__status': BookingStatus.BOOKED,
            f'{column}__started_at__isnull': True,
        })

    tasks = CommunicationTask.objects.filter(
        booked('demo_booking') | booked('diagnostic_booking'),
        step=Step.PRE_ACTIVITY_CALL, status=TaskStatus.OPEN, active_from__lte=now, due_at__gt=now,
    ).select_related('demo_booking__slot', 'demo_booking__lead', 'diagnostic_booking__slot', 'diagnostic_booking__lead')
    if enquiry:
        tasks = tasks.filter(Q(demo_booking__lead_id=enquiry) | Q(diagnostic_booking__lead_id=enquiry))
    return [
        Item(FollowUpType.PRE_ACTIVITY_CALL, task.id, task.booking.lead, task.due_at, booking=task.booking,
             opens_at=task.active_from)
        for task in tasks
    ]


def _reports(user, now, enquiry):
    """The reports on ``user``'s leads' bookings submitted in the last 24 hours that nobody has sent the parent yet."""
    items = []
    for model in REPORT_MODELS:
        reports = model.objects.filter(
            booking__lead__owner_bde=user, submitted_at__gt=now - REMINDER_WINDOW, shares__isnull=True,
        ).select_related('booking__slot', 'booking__lead')
        if enquiry:
            reports = reports.filter(booking__lead_id=enquiry)
        items.extend(
            Item(FollowUpType.TUTOR_REPORT, report.id, report.booking.lead, report.submitted_at + REMINDER_WINDOW,
                 booking=report.booking)
            for report in reports
        )
    return items


def summary(items):
    """How many of ``items`` are due today and later, and how many in all."""
    states = Counter(item.state for item in items)
    result = {'total': len(items), TODAY: states[FollowUpState.DUE_TODAY], UPCOMING: states[FollowUpState.PENDING]}
    if any(item.type == FollowUpType.TOKEN_TUITION for item in items):
        result['overdue'] = states[FollowUpState.OVERDUE]
    return result


def filtered(items, due=None, follow_up_type=None):
    """``items`` narrowed to one due filter and one type."""
    if due:
        items = [item for item in items if item.state == _DUE_STATES[due]]
    if follow_up_type:
        items = [item for item in items if item.type == follow_up_type]
    return items


def _when(value):
    return value.isoformat() if value else None


def _request(message):
    if message is None:
        return None
    sender = message.sent_by
    status, label = message_state(message)
    return {
        'status': status,
        'status_label': label,
        'channel': message.channel,
        'channel_label': message.get_channel_display(),
        'sent_at': _when(sent_at(message)) if status == MessageStatus.SENT else None,
        'sent_by': {'id': str(sender.pk), 'full_name': sender.full_name or sender.email} if sender else None,
    }


def row(item, now):
    """One reminder as the BDE's lists show it."""
    lead = item.lead
    booking = item.booking
    return {
        **({'reservation': item.reservation} if item.reservation else {}),
        'id': str(item.id),
        'type': item.type,
        'type_label': FollowUpType(item.type).label,
        'state': item.state,
        'state_label': FollowUpState(item.state).label,
        'due_at': _when(item.due_at),
        'opens_at': _when(item.opens_at),
        # Whether the parent was asked to confirm, and where that message stands: sent by hand
        # (WhatsApp, sent manually) by whom and when, as the BDE said -- never what WhatsApp reported.
        'request': _request(item.request),
        'booking': {
            **booking_brief(booking),
            'status': booking.status,
            'activity_state': activity_state(booking, now),
            'redemo': getattr(booking, 'redemo_for_id', None) is not None,
        } if booking else None,
        'enquiry': {
            **enquiry_brief(lead),
            'phone': f'{lead.phone_dial_code} {lead.phone_number}',
            'phone_dial_code': lead.phone_dial_code,
            'phone_number': lead.phone_number,
        },
        'actions': item.actions or _actions(),
        # A Re-Demo's confirmation is the BDE's by hand: the Demo messages' wording, filled in for WhatsApp.
        'parent_messages': redemo_messages(booking, now) if item.type == FollowUpType.REDEMO_CONFIRMATION else None,
    }
