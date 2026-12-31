"""
Where each tutor is paid: the bank holder's name, the bank, its IFSC and the
account number -- each optional, so a tutor may have some, all or none.

Administrators and Finance (accounts.manage_tutor_bank_details) read and
correct them, and nobody else: they are served by one endpoint of their own,
never with an account, in Team, in the earnings or to the tutor. Every change
is kept whole (TutorBankDetailsChange): who made it, with the role they held,
when, and each field's old and new value. The general activity log only ever
gets the end of an account number.
"""
import re

from django.db import transaction
from django.utils import timezone

from activity.utils import log_activity

from .models import (
    ACCOUNT_NUMBER_PATTERN,
    IFSC_PATTERN,
    OPEN_REQUESTS,
    TutorBankDetails,
    TutorBankDetailsChange,
    TutorPaymentRequest,
)
from .summaries import account, iso, name_of
from .values import EarningsError, lock_tutor, text

FIELDS = ('bank_holder_name', 'bank_name', 'ifsc_code', 'account_number')
NAME_MAX_LENGTH = 150
# Typed or pasted with an IFSC or account number, and no part of it.
SEPARATORS = re.compile(r'[\s-]+')
HISTORY_LENGTH = 50

INVALID = 'INVALID_INPUT'
BANK_DETAILS_CHANGED = 'BANK_DETAILS_CHANGED'


def _clean_field(field, value):
    if field in ('bank_holder_name', 'bank_name'):
        return ' '.join(text(value, field, max_length=NAME_MAX_LENGTH, required=False, message='').split())
    # As text, never a number: an account number may start with zeros.
    value = SEPARATORS.sub('', text(value, field, max_length=100, required=False, message='')).upper()
    if not value:
        return ''
    if field == 'ifsc_code' and not re.fullmatch(IFSC_PATTERN, value):
        raise EarningsError(INVALID, 'An IFSC is 11 characters: four letters, a zero, then six letters or digits.',
                            field=field)
    if field == 'account_number' and not re.fullmatch(ACCOUNT_NUMBER_PATTERN, value):
        raise EarningsError(INVALID, 'Enter the account number: 4 to 34 digits or letters.', field=field)
    return value


def clean(data):
    """The bank details ``data`` gives, in their stored form; a field it leaves out is left out here too."""
    return {field: _clean_field(field, data[field]) for field in FIELDS if field in data}


def masked(account_number):
    """An account number as the activity log carries it: its last four characters."""
    return f'••••{account_number[-4:]}' if account_number else ''


def _row(tutor_id):
    return TutorBankDetails.objects.filter(tutor_id=tutor_id).select_related('updated_by').first()


def snapshot(tutor_id):
    """The four values on file for ``tutor_id`` now ('' where not given)."""
    row = _row(tutor_id)
    return {field: getattr(row, field) if row else '' for field in FIELDS}


def change_row(change):
    return {
        'id': str(change.id),
        'changed_by': account(change.actor, change.actor_role),
        'changed_at': iso(change.created_at),
        'changes': change.changes,
        'payment_request_id': str(change.payment_request_id) if change.payment_request_id else None,
    }


def details(tutor):
    """``tutor``'s bank details as served, who last changed them, and their latest changes."""
    row = _row(tutor.pk)
    changes = TutorBankDetailsChange.objects.filter(tutor=tutor).select_related('actor')[:HISTORY_LENGTH]
    return {
        'tutor': {'id': str(tutor.pk), 'name': name_of(tutor), 'tutor_code': tutor.tutor_code},
        **{field: getattr(row, field) if row else '' for field in FIELDS},
        'updated_at': iso(row.updated_at) if row else None,
        'updated_by': account(row.updated_by) if row else None,
        'history': [change_row(change) for change in changes],
    }


def write(actor, tutor, given):
    """
    Give ``tutor`` the cleaned bank details ``given`` and keep the change; its
    TutorBankDetailsChange, or None when nothing changes. Inside an atomic
    block holding the tutor's lock; the caller logs it (log_change) after.
    """
    row = TutorBankDetails.objects.select_for_update().filter(tutor=tutor).first()
    changes = {}
    for field, new in given.items():
        old = getattr(row, field) if row else ''
        if new != old:
            changes[field] = {'old': old, 'new': new}
    if not changes:
        return None
    now = timezone.now()
    TutorBankDetails.objects.update_or_create(
        tutor=tutor,
        defaults={**{field: change['new'] for field, change in changes.items()}, 'updated_by': actor, 'updated_at': now},
    )
    return TutorBankDetailsChange.objects.create(
        tutor=tutor, changes=changes, actor=actor, actor_role=actor.role, created_at=now,
        payment_request=TutorPaymentRequest.objects.filter(tutor=tutor, status__in=OPEN_REQUESTS).first(),
    )


def log_change(actor, tutor, change, request=None):
    changes = {
        field: {key: masked(value) for key, value in change_of.items()} if field == 'account_number' else change_of
        for field, change_of in change.changes.items()
    }
    log_activity(
        action='earnings.update_bank_details',
        entity_type='profile',
        entity_id=str(tutor.pk),
        entity_label=name_of(tutor),
        changes=changes,
        context={'tutor_id': str(tutor.pk),
                 'payment_request_id': str(change.payment_request_id) if change.payment_request_id else None},
        request=request,
        actor=actor,
    )


def update(actor, tutor, data, request=None):
    """
    Change ``tutor``'s bank details to those ``data`` gives, keeping the ones it
    leaves out; '' removes one. ``data['seen']`` is the updated_at of the
    details the change was made from (null: there were none): when someone else
    has changed them since, BANK_DETAILS_CHANGED, so neither correction is
    lost unnoticed. Returns whether anything changed.
    """
    if not isinstance(data, dict):
        raise EarningsError(INVALID, 'Expected a JSON object.')
    unknown = sorted(set(data) - {*FIELDS, 'seen'})
    if unknown:
        raise EarningsError(INVALID, f"These fields cannot be set here: {', '.join(unknown)}.", fields=unknown)
    if 'seen' not in data:
        raise EarningsError(INVALID, 'Say which details this change was made from.', field='seen')
    given = clean(data)
    if not given:
        raise EarningsError(INVALID, 'Nothing to change.')
    with transaction.atomic():
        lock_tutor(tutor.pk)
        row = _row(tutor.pk)
        if data['seen'] != (iso(row.updated_at) if row else None):
            who = name_of(row.updated_by) if row else 'someone'
            raise EarningsError(BANK_DETAILS_CHANGED,
                                f'{who} changed these bank details since you opened them. Check them again.', status=409)
        change = write(actor, tutor, given)
    if change is not None:
        log_change(actor, tutor, change, request=request)
    return change is not None
