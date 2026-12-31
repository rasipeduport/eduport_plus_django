"""
Paying tutors through Finance. An administrator asks Finance to pay a tutor an
amount (create); Finance -- or an administrator, by exactly the same steps --
reviews the request (start_review), makes the transfer outside Eduport Plus,
and records the payment it made (record). Nothing here moves money, and a
request is not a payment: until one is recorded, what the tutor is owed and
has been paid stay as they are.

- A request is for at most what the tutor is owed, read under the tutor's
  lock, and a tutor has at most one open: two can never ask for the same money.
- PENDING_FINANCE -> UNDER_REVIEW -> PAID, only forwards. One account reviews
  a request at a time, and only it records the payment, so two people never
  both make the transfer; another may take the review over, knowingly.
- The payment is recorded by the rules every payment is (earnings.payments):
  within what the tutor is owed now, its reference used once, a repeated
  submission recorded once. It is at most what was asked: more is refused --
  the administrator cancels the request and asks again. Less closes the
  request too, with a reason, and what was not paid stays owed.
- An administrator may cancel an open request, with a reason (CANCELLED).
- Every step keeps who made it, with the role they held, and when
  (PaymentRequestEvent), in the step's own transaction. The account is always
  the signed-in one; nothing a client sends names it.
"""
import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from activity.utils import log_activity

from . import bank_details, payments
from .models import (
    CURRENCY,
    OPEN_REQUESTS,
    EarningEntry,
    PaymentMethod,
    PaymentRequestEvent,
    PaymentRequestStatus,
    RequestEventKind,
    TutorPayment,
    TutorPaymentRequest,
)
from .summaries import ZERO, account, iso, money, name_of, payment_row
from .values import (
    NOTES_MAX_LENGTH,
    REASON_MAX_LENGTH,
    EarningsError,
    india_today,
    lock_tutor,
    reason as clean_reason,
    rupees,
    text,
)

NOT_FOUND = 'PAYMENT_REQUEST_NOT_FOUND'
ALREADY_OPEN = 'PAYMENT_REQUEST_OPEN'
ALREADY_PAID = 'PAYMENT_REQUEST_PAID'
ALREADY_CANCELLED = 'PAYMENT_REQUEST_CANCELLED'
NOT_UNDER_REVIEW = 'REVIEW_NOT_STARTED'
REVIEWED_BY_ANOTHER = 'REVIEWED_BY_ANOTHER'
EXCEEDS_REQUEST = 'EXCEEDS_REQUEST'
INVALID = 'INVALID_INPUT'

# ?status= on the list, beside each status itself.
OPEN = 'OPEN'


# -------------------------------------------------------------------- steps

def _key(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise EarningsError(INVALID, 'The request is missing its key. Reload and try again.', field='request_key') from None


def _event(asked, kind, actor, now, **details):
    return PaymentRequestEvent.objects.create(
        payment_request=asked, kind=kind, actor=actor, actor_role=actor.role, created_at=now, details=details)


def _find(request_id):
    asked = TutorPaymentRequest.objects.filter(pk=request_id).select_related('tutor').first()
    if asked is None:
        raise EarningsError(NOT_FOUND, 'No such payment request.', status=404)
    return asked


def _locked(asked):
    """``asked`` as it is now, held -- after its tutor's lock, which every payment to them takes first."""
    lock_tutor(asked.tutor_id)
    return (TutorPaymentRequest.objects.select_for_update(of=('self',))
            .select_related('tutor', 'reviewed_by', 'cancelled_by', 'payment__recorded_by').get(pk=asked.pk))


def _refuse_closed(asked):
    if asked.status == PaymentRequestStatus.PAID:
        raise EarningsError(
            ALREADY_PAID, f'{name_of(asked.payment.recorded_by)} already recorded the payment for this request.', status=409)
    if asked.status == PaymentRequestStatus.CANCELLED:
        raise EarningsError(ALREADY_CANCELLED, f'{name_of(asked.cancelled_by)} cancelled this request.', status=409)


def _log(actor, action, asked, request, changes=None, **context):
    log_activity(
        action=action,
        entity_type='tutor_payment_request',
        entity_id=str(asked.pk),
        entity_label=name_of(asked.tutor),
        changes=changes,
        context={'tutor_id': str(asked.tutor_id), 'amount': str(asked.amount), **context},
        request=request,
        actor=actor,
    )


def create(actor, tutor, data, request=None):
    """
    Ask Finance to pay ``tutor`` ``data['amount']``, with ``data['notes']`` if
    any; ``data['request_key']`` is the dialog's own key. Returns (request,
    created) -- created false when this submission was already sent.
    """
    key = _key(data.get('request_key'))
    amount = rupees(data.get('amount'), 'amount')
    notes = text(data.get('notes'), 'notes', max_length=NOTES_MAX_LENGTH, required=False, message='')
    with transaction.atomic():
        lock_tutor(tutor.pk)
        earlier = TutorPaymentRequest.objects.filter(request_key=key).first()
        if earlier is not None:
            if (earlier.tutor_id, earlier.amount, earlier.notes, earlier.requested_by_id) == (tutor.pk, amount, notes, actor.pk):
                return earlier, False
            raise EarningsError(payments.IDEMPOTENCY_CONFLICT,
                                'This submission was already used for another request. Reload and try again.', status=409)
        already = TutorPaymentRequest.objects.filter(tutor=tutor, status__in=OPEN_REQUESTS).first()
        if already is not None:
            raise EarningsError(
                ALREADY_OPEN,
                f'A request to pay {name_of(tutor)} ₹{already.amount:,.2f} is already open with Finance. '
                'It must be paid or cancelled before another is sent.',
                status=409, payment_request_id=str(already.pk),
            )
        balance = payments.balance_owed(tutor)
        if amount > balance:
            raise EarningsError(payments.EXCEEDS_OUTSTANDING, f'The request is more than the ₹{balance:,.2f} outstanding.',
                                status=409, outstanding=str(balance), field='amount')
        now = timezone.now()
        try:
            with transaction.atomic():
                asked = TutorPaymentRequest.objects.create(
                    request_key=key, tutor=tutor, amount=amount, outstanding_at_request=balance, notes=notes,
                    requested_by=actor, requested_at=now,
                )
        except IntegrityError:
            # The same key, for another tutor, at the same moment.
            raise EarningsError(payments.IDEMPOTENCY_CONFLICT,
                                'This submission was already used for another request. Reload and try again.',
                                status=409) from None
        _event(asked, RequestEventKind.REQUESTED, actor, now, amount=str(amount), outstanding=str(balance), notes=notes)
    _log(actor, 'earnings.request_payment', asked, request, changes={'requested': {'old': None, 'new': str(amount)}},
         outstanding=str(balance))
    return asked, True


def start_review(actor, request_id, data, request=None):
    """
    Put the request ``request_id`` under ``actor``'s review; again, nothing
    changes. One someone else is reviewing is refused (REVIEWED_BY_ANOTHER)
    unless ``data['take_over']`` is true, which the history keeps.
    """
    found = _find(request_id)
    with transaction.atomic():
        asked = _locked(found)
        _refuse_closed(asked)
        before = asked.reviewed_by
        if before is not None and before.pk == actor.pk:
            return asked
        if before is not None and data.get('take_over') is not True:
            raise EarningsError(
                REVIEWED_BY_ANOTHER,
                f'{name_of(before)} is reviewing this request. Take it over only if they have not made the transfer.',
                status=409, reviewed_by=account(before),
            )
        now = timezone.now()
        asked.status = PaymentRequestStatus.UNDER_REVIEW
        asked.reviewed_by, asked.reviewed_at = actor, now
        asked.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])
        if before is None:
            _event(asked, RequestEventKind.REVIEW_STARTED, actor, now)
        else:
            _event(asked, RequestEventKind.REVIEW_TAKEN_OVER, actor, now, from_reviewer=account(before))
    _log(actor, 'earnings.review_payment_request', asked, request,
         taken_over_from=name_of(before) if before else None)
    return asked


def _difference_reason(asked, amount, data):
    """Why ``amount`` was paid and not all that was asked: required when it is less, and '' when it is not."""
    if amount > asked.amount:
        raise EarningsError(
            EXCEEDS_REQUEST,
            f'The payment is more than the ₹{asked.amount:,.2f} requested. If more was paid, an administrator must cancel '
            'this request and send one for the full amount, so the extra is approved too.',
            status=409, field='amount', requested=str(asked.amount),
        )
    if amount == asked.amount:
        return ''
    return text(data.get('difference_reason'), 'difference_reason', max_length=REASON_MAX_LENGTH, required=True,
                message=f'Say why less than the ₹{asked.amount:,.2f} requested was paid.')


def record(actor, request_id, data, request=None):
    """
    Record the payment made for the request ``request_id``, which ``actor``
    is reviewing: ``data`` as for any payment (payments.clean), and a
    difference_reason when it is less than was asked. The payment, the
    request's PAID and its history are written together or not at all.
    Returns (request, payment, created) -- created false when this submission
    was already recorded.
    """
    found = _find(request_id)
    given = payments.clean(data)
    with transaction.atomic():
        asked = _locked(found)
        earlier = payments.recorded_before(asked.tutor, given)
        if earlier is not None:
            if asked.payment_id == earlier.pk:
                return asked, earlier, False
            raise EarningsError(payments.IDEMPOTENCY_CONFLICT,
                                'This submission was already used for another payment. Reload and try again.', status=409)
        _refuse_closed(asked)
        if asked.reviewed_by is None:
            raise EarningsError(NOT_UNDER_REVIEW, 'Start the review before recording the payment.', status=409)
        if asked.reviewed_by_id != actor.pk:
            raise EarningsError(
                REVIEWED_BY_ANOTHER, f'{name_of(asked.reviewed_by)} is reviewing this request, so only they can record its '
                'payment. Take the review over first.', status=409, reviewed_by=account(asked.reviewed_by),
            )
        why = _difference_reason(asked, given.amount, data)
        payment, balance = payments.record_locked(actor, asked.tutor, given)
        asked.status = PaymentRequestStatus.PAID
        asked.payment, asked.difference_reason = payment, why
        asked.save(update_fields=['status', 'payment', 'difference_reason'])
        _event(
            asked, RequestEventKind.PAID, actor, payment.recorded_at,
            amount=str(given.amount), requested=str(asked.amount), difference_reason=why, method=given.method,
            reference=given.reference, paid_on=given.paid_on.isoformat(), outstanding_before=str(balance),
            outstanding_after=str(balance - given.amount),
            # The account on file when it was paid, whatever it is changed to later.
            **({'bank_details': bank_details.snapshot(asked.tutor_id)} if given.method == PaymentMethod.ACCOUNT_TRANSFER else {}),
        )
    payments.log_recorded(actor, asked.tutor, payment, balance, request=request, payment_request_id=str(asked.pk),
                          requested=str(asked.amount), difference_reason=why or None)
    return asked, payment, True


def cancel(actor, request_id, data, request=None):
    """Cancel the open request ``request_id`` for ``data['reason']``: nothing was paid for it. Returns it."""
    why = clean_reason(data.get('reason'))
    found = _find(request_id)
    with transaction.atomic():
        asked = _locked(found)
        _refuse_closed(asked)
        now = timezone.now()
        asked.status = PaymentRequestStatus.CANCELLED
        asked.cancelled_by, asked.cancelled_at, asked.cancel_reason = actor, now, why
        asked.save(update_fields=['status', 'cancelled_by', 'cancelled_at', 'cancel_reason'])
        _event(asked, RequestEventKind.CANCELLED, actor, now, reason=why)
    _log(actor, 'earnings.cancel_payment_request', asked, request, reason=why)
    return asked


# ------------------------------------------------------------------ reading

WITH_PEOPLE = ('tutor', 'requested_by', 'reviewed_by', 'cancelled_by', 'payment__recorded_by', 'payment__voided_by',
               'payment__payment_request__requested_by')


def request_row(asked):
    """
    A request as served: what was asked, by whom and when, where it stands,
    and who did what. ``payment`` is what was actually paid -- only once it is
    recorded -- and says so when it has since been voided.
    """
    return {
        'id': str(asked.id),
        'status': asked.status,
        'status_label': asked.get_status_display(),
        'tutor': {'id': str(asked.tutor_id), 'name': name_of(asked.tutor), 'tutor_code': asked.tutor.tutor_code},
        'amount': money(asked.amount),
        'currency': asked.currency,
        'outstanding_at_request': money(asked.outstanding_at_request),
        'notes': asked.notes,
        'requested_by': account(asked.requested_by),
        'requested_at': iso(asked.requested_at),
        'reviewed_by': account(asked.reviewed_by),
        'reviewed_at': iso(asked.reviewed_at),
        'cancelled_by': account(asked.cancelled_by),
        'cancelled_at': iso(asked.cancelled_at),
        'cancel_reason': asked.cancel_reason or None,
        'difference_reason': asked.difference_reason or None,
        'payment': payment_row(asked.payment, admin=True) if asked.payment_id else None,
    }


def timeline(asked):
    """Everything done for the request, oldest first: its steps, and the bank details corrected while it was open."""
    rows = [{'kind': event.kind, 'at': iso(event.created_at), 'by': account(event.actor, event.actor_role),
             'details': event.details, 'order': event.created_at} for event in asked.events.select_related('actor')]
    rows += [{'kind': 'BANK_DETAILS_CHANGED', 'at': iso(change.created_at), 'by': account(change.actor, change.actor_role),
              'details': {'changes': change.changes}, 'order': change.created_at}
             for change in asked.bank_details_changes.select_related('actor')]
    payment = asked.payment
    if payment is not None and payment.voided_at is not None:
        rows.append({'kind': 'PAYMENT_VOIDED', 'at': iso(payment.voided_at), 'by': account(payment.voided_by),
                     'details': {'reason': payment.void_reason, 'amount': str(payment.amount)}, 'order': payment.voided_at})
    rows.sort(key=lambda row: row['order'])
    return [{key: value for key, value in row.items() if key != 'order'} for row in rows]


def request_detail(request_id):
    """One request to review: with what the tutor is owed now and its history. Bank details have their own endpoint."""
    asked = TutorPaymentRequest.objects.filter(pk=request_id).select_related(*WITH_PEOPLE).first()
    if asked is None:
        raise EarningsError(NOT_FOUND, 'No such payment request.', status=404)
    return {**request_row(asked), 'outstanding': money(payments.outstanding(asked.tutor_id)), 'timeline': timeline(asked)}


def requests_of(tutor):
    """Every request to pay ``tutor``, newest first, as served."""
    return [request_row(asked) for asked in tutor.payment_requests.select_related(*WITH_PEOPLE)]


def requests(status='', search=''):
    """
    The requests to page: ``status`` one of them, OPEN for those still to be
    paid, or every one. Open ones oldest first -- the longest waiting leads
    -- and otherwise newest first.
    """
    found = TutorPaymentRequest.objects.select_related(*WITH_PEOPLE)
    status = (status or '').upper()
    if status == OPEN:
        found = found.filter(status__in=OPEN_REQUESTS)
    elif status:
        if status not in PaymentRequestStatus.values:
            raise EarningsError(INVALID, 'No such payment request status.', field='status')
        found = found.filter(status=status)
    term = (search or '').strip()
    if term:
        found = found.filter(Q(tutor__full_name__icontains=term) | Q(tutor__email__icontains=term)
                             | Q(tutor__tutor_code__icontains=term) | Q(payment__reference__icontains=term))
    waiting = status in (OPEN, *OPEN_REQUESTS)
    return found.order_by('requested_at' if waiting else '-requested_at', 'id')


def status_totals():
    """How many requests stand at each status, and for how much was asked."""
    found = {row['status']: row for row in TutorPaymentRequest.objects.order_by().values('status')
             .annotate(count=Count('id'), amount=Sum('amount'))}
    return {status: {'count': found[status]['count'] if status in found else 0,
                     'amount': money(found[status]['amount'] if status in found else 0)}
            for status in PaymentRequestStatus.values}


DASHBOARD_ROWS = 5


def dashboard():
    """
    The Finance dashboard: what every tutor has earned, been paid and is owed
    in all, what waits on Finance, and the latest payments. Tutors and money
    only -- nothing about students, classes or anyone else.
    """
    live = TutorPayment.objects.filter(voided_at__isnull=True)
    earned = dict(EarningEntry.objects.order_by().values_list('tutor_id').annotate(total=Sum('amount')))
    paid = dict(live.order_by().values_list('tutor_id').annotate(total=Sum('amount')))
    owed = [earned.get(tutor, ZERO) - paid.get(tutor, ZERO) for tutor in {*earned, *paid}]
    month = live.filter(paid_on__gte=india_today().replace(day=1)).aggregate(count=Count('id'), amount=Sum('amount'))
    latest = live.select_related('tutor', 'recorded_by', 'voided_by', 'payment_request__requested_by')
    return {
        'currency': CURRENCY,
        'totals': {
            'earned': money(sum(earned.values(), ZERO)),
            'paid': money(sum(paid.values(), ZERO)),
            # As the overview adds it up: a tutor overpaid does not make another owed less.
            'outstanding': money(sum((balance for balance in owed if balance > 0), Decimal(0))),
            'tutors_with_balance': sum(1 for balance in owed if balance > 0),
            'payments': live.count(),
        },
        'this_month': {'payments': month['count'], 'paid': money(month['amount'])},
        'requests': status_totals(),
        # Each with what its tutor is owed now, the requested amount included.
        'open_requests': [
            {**request_row(asked), 'outstanding': money(earned.get(asked.tutor_id, ZERO) - paid.get(asked.tutor_id, ZERO))}
            for asked in requests(OPEN)[:DASHBOARD_ROWS]
        ],
        'recent_payments': [
            {**payment_row(payment, admin=True),
             'tutor': {'id': str(payment.tutor_id), 'name': name_of(payment.tutor), 'tutor_code': payment.tutor.tutor_code}}
            for payment in latest.order_by('-recorded_at')[:DASHBOARD_ROWS]
        ],
    }
