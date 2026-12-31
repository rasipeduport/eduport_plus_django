"""
Payments to tutors: an administrator records here a payment already made to a
tutor outside Eduport Plus -- by account transfer or UPI, in rupees. Nothing
here moves money.

A payment (record_payment):
- is at most what the tutor is owed: their earnings less what has been paid
  them, read under the tutor's lock, so two payments made at once can never
  pay more than that together. A part of it is fine; nothing is paid before
  pricing has started, or to a tutor owed nothing (or overpaid).
- is recorded once: the recording dialog's own ``request_id`` makes a
  repeated request answer with the payment it already recorded; the same id
  with anything else is refused.
- has a reference no other payment still counting has -- compared by its
  letters and digits alone, whatever the case, spaces or punctuation; and the
  same amount to the same tutor on the same day must be confirmed as a second
  payment.
- is never edited or deleted. A payment recorded by mistake is voided, with a
  reason (void_payment): it stays in the history, no longer counts as paid,
  and its reference is free again. Voiding is final.

A payment Finance was asked to make (earnings.payment_requests) is recorded
for its request by the same rules -- clean, recorded_before and record_locked
below -- and while a tutor has such a request open, no other payment to them
is recorded here, so the same money is never paid twice.
"""
import re
import uuid
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from activity.utils import log_activity

from .eligibility import activated_at
from .models import OPEN_REQUESTS, EarningEntry, PaymentMethod, TutorEarningsPricing, TutorPayment, TutorPaymentRequest
from .values import (
    INDIA,
    NOTES_MAX_LENGTH,
    REFERENCE_MAX_LENGTH,
    EarningsError,
    india_today,
    lock_tutor,
    parse_date,
    reason as clean_reason,
    rupees,
    text,
)

NOT_FOUND = 'PAYMENT_NOT_FOUND'
PRICING_NOT_STARTED = 'PRICING_NOT_STARTED'
NOTHING_OUTSTANDING = 'NOTHING_OUTSTANDING'
EXCEEDS_OUTSTANDING = 'EXCEEDS_OUTSTANDING'
DUPLICATE_REFERENCE = 'DUPLICATE_REFERENCE'
POSSIBLE_DUPLICATE = 'POSSIBLE_DUPLICATE'
IDEMPOTENCY_CONFLICT = 'IDEMPOTENCY_CONFLICT'
ALREADY_VOIDED = 'ALREADY_VOIDED'
PAYMENT_REQUEST_OPEN = 'PAYMENT_REQUEST_OPEN'
INVALID = 'INVALID_INPUT'


def reference_key(reference):
    """A reference as compared: its letters and digits alone, upper-cased."""
    return re.sub(r'[^A-Z0-9]', '', (reference or '').upper())


def earned_total(tutor_id):
    return EarningEntry.objects.filter(tutor_id=tutor_id).aggregate(total=Sum('amount'))['total'] or 0


def paid_total(tutor_id):
    return (TutorPayment.objects.filter(tutor_id=tutor_id, voided_at__isnull=True)
            .aggregate(total=Sum('amount'))['total'] or 0)


def outstanding(tutor_id):
    """What ``tutor_id`` is owed: everything earned less every payment that counts (negative: overpaid)."""
    return earned_total(tutor_id) - paid_total(tutor_id)


def _request_id(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise EarningsError(INVALID, 'The request is missing its key. Reload and try again.', field='request_id') from None


class Given(NamedTuple):
    """A payment as asked to be recorded, checked and in its stored form."""
    request_id: uuid.UUID
    amount: Decimal
    paid_on: date
    method: str
    reference: str
    reference_key: str
    notes: str
    confirmed: bool


def _same(payment, tutor, given):
    return (payment.tutor_id == tutor.pk and payment.amount == given.amount and payment.paid_on == given.paid_on
            and payment.method == given.method and payment.reference == given.reference and payment.notes == given.notes)


def clean(data):
    """``data`` -- request_id, amount, paid_on, method, reference, notes and confirm_duplicate -- as a Given."""
    request_id = _request_id(data.get('request_id'))
    amount = rupees(data.get('amount'), 'amount')
    paid_on = parse_date(data.get('paid_on'), 'paid_on')
    if paid_on > india_today():
        raise EarningsError(INVALID, 'The payment date cannot be in the future.', field='paid_on')
    since = activated_at()
    if since is not None and paid_on < timezone.localtime(since, INDIA).date():
        raise EarningsError(INVALID, 'The payment date cannot be before Tutor Earnings started.', field='paid_on')
    method = data.get('method')
    if method not in PaymentMethod.values:
        raise EarningsError(INVALID, 'Choose Account Transfer or UPI.', field='method')
    reference = text(data.get('reference'), 'reference', max_length=REFERENCE_MAX_LENGTH, required=True,
                     message='Enter the transaction reference: the bank UTR or the UPI transaction ID.')
    key = reference_key(reference)
    if not key:
        raise EarningsError(INVALID, 'The reference needs letters or digits.', field='reference')
    notes = text(data.get('notes'), 'notes', max_length=NOTES_MAX_LENGTH, required=False, message='')
    return Given(request_id, amount, paid_on, method, reference, key, notes, data.get('confirm_duplicate') is True)


def recorded_before(tutor, given):
    """
    The payment this very submission already recorded, or None. The same
    request_id with anything else is refused. Under the tutor's lock.
    """
    earlier = TutorPayment.objects.filter(request_id=given.request_id).first()
    if earlier is None or _same(earlier, tutor, given):
        return earlier
    raise EarningsError(IDEMPOTENCY_CONFLICT, 'This request was already used for another payment. Reload and try again.',
                        status=409)


def balance_owed(tutor):
    """What ``tutor`` is owed, which must be something: pricing has started and they are not paid up. Under their lock."""
    if not TutorEarningsPricing.objects.exists():
        raise EarningsError(PRICING_NOT_STARTED, 'Pricing has not started yet, so nothing is owed.', status=409)
    balance = outstanding(tutor.pk)
    if balance <= 0:
        message = (f'{tutor.full_name or "This tutor"} is overpaid by ₹{-balance:,.2f}.' if balance < 0
                   else f'{tutor.full_name or "This tutor"} is owed nothing.')
        raise EarningsError(NOTHING_OUTSTANDING, message, status=409, outstanding=str(balance))
    return balance


def record_locked(actor, tutor, given):
    """
    Record the payment ``given`` to ``tutor``, by every rule above. Returns
    (payment, what was owed before it). Inside an atomic block holding the
    tutor's lock, once recorded_before says it is new; the caller logs it
    (log_recorded) after.
    """
    balance = balance_owed(tutor)
    if given.amount > balance:
        raise EarningsError(EXCEEDS_OUTSTANDING, f'The payment is more than the ₹{balance:,.2f} outstanding.',
                            status=409, outstanding=str(balance), field='amount')
    clash = (TutorPayment.objects.filter(reference_key=given.reference_key, voided_at__isnull=True)
             .select_related('tutor').first())
    if clash is not None:
        raise EarningsError(
            DUPLICATE_REFERENCE,
            f'This reference is already recorded for a payment to {clash.tutor.full_name or clash.tutor.email} '
            f'on {clash.paid_on:%d %b %Y}.',
            status=409, field='reference', payment_id=str(clash.pk),
        )
    if not given.confirmed:
        twin = (TutorPayment.objects.filter(tutor=tutor, amount=given.amount, paid_on=given.paid_on, voided_at__isnull=True)
                .select_related('recorded_by').first())
        if twin is not None:
            raise EarningsError(
                POSSIBLE_DUPLICATE,
                f'A payment of ₹{given.amount:,.2f} to {tutor.full_name or tutor.email} dated {given.paid_on:%d %b %Y} '
                f'was already recorded by {twin.recorded_by.full_name or twin.recorded_by.email}.',
                status=409, payment_id=str(twin.pk), recorded_at=twin.recorded_at.isoformat(),
            )
    try:
        with transaction.atomic():
            payment = TutorPayment.objects.create(
                request_id=given.request_id, tutor=tutor, amount=given.amount, paid_on=given.paid_on, method=given.method,
                reference=given.reference, reference_key=given.reference_key, notes=given.notes, recorded_by=actor,
            )
    except IntegrityError:
        # A payment with this reference -- to another tutor -- was recorded at the same moment.
        raise EarningsError(DUPLICATE_REFERENCE, 'This reference was just recorded for another payment.',
                            status=409, field='reference') from None
    return payment, balance


def log_recorded(actor, tutor, payment, balance, request=None, **context):
    log_activity(
        action='earnings.record_payment',
        entity_type='tutor_payment',
        entity_id=str(payment.pk),
        entity_label=tutor.full_name or tutor.email,
        changes={'paid': {'old': None, 'new': str(payment.amount)}},
        context={'tutor_id': str(tutor.pk), 'paid_on': payment.paid_on.isoformat(), 'method': payment.method,
                 'reference': payment.reference, 'outstanding_before': str(balance), **context},
        request=request,
        actor=actor,
    )


def record_payment(actor, tutor, data, request=None):
    """
    Record a payment to ``tutor`` from ``data`` (clean). Returns (payment,
    created) -- created false when the same request was recorded before.
    Refused (PAYMENT_REQUEST_OPEN) while Finance has a request to pay the
    tutor: that payment is recorded for the request, or the request cancelled.
    """
    given = clean(data)
    with transaction.atomic():
        lock_tutor(tutor.pk)
        earlier = recorded_before(tutor, given)
        if earlier is not None:
            return earlier, False
        asked = TutorPaymentRequest.objects.filter(tutor=tutor, status__in=OPEN_REQUESTS).first()
        if asked is not None:
            raise EarningsError(
                PAYMENT_REQUEST_OPEN,
                f'A request to pay {tutor.full_name or "this tutor"} ₹{asked.amount:,.2f} is open with Finance. '
                'Record the payment for that request, or cancel the request first.',
                status=409, payment_request_id=str(asked.pk),
            )
        payment, balance = record_locked(actor, tutor, given)
    log_recorded(actor, tutor, payment, balance, request=request)
    return payment, True


def void_payment(actor, payment_id, data, request=None):
    """Void the payment ``payment_id`` for ``data['reason']``; returns it."""
    why = clean_reason(data.get('reason'))
    payment = TutorPayment.objects.filter(pk=payment_id).first()
    if payment is None:
        raise EarningsError(NOT_FOUND, 'No such payment.', status=404)
    with transaction.atomic():
        lock_tutor(payment.tutor_id)
        payment = TutorPayment.objects.select_for_update().select_related('tutor').get(pk=payment.pk)
        if payment.voided_at is not None:
            raise EarningsError(ALREADY_VOIDED, 'This payment is already voided.', status=409)
        payment.voided_at = timezone.now()
        payment.voided_by = actor
        payment.void_reason = why
        payment.save(update_fields=['voided_at', 'voided_by', 'void_reason'])
    log_activity(
        action='earnings.void_payment',
        entity_type='tutor_payment',
        entity_id=str(payment.pk),
        entity_label=payment.tutor.full_name or payment.tutor.email,
        changes={'paid': {'old': str(payment.amount), 'new': '0'}},
        context={'tutor_id': str(payment.tutor_id), 'paid_on': payment.paid_on.isoformat(),
                 'reference': payment.reference, 'reason': why},
        request=request,
        actor=actor,
    )
    return payment
