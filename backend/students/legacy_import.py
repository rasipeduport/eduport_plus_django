"""Prefill students whose earlier class records were kept outside Eduport Plus.

Each student becomes an ordinary payment-managed student: a Learn login and its
invitation (invitations.credentials, as enrollment issues them), the Student
(quota_source PAYMENTS), a StudentAccount for Finance (no enquiry, no guardian),
and the mentor and tutor set through the Hub's reassign endpoint. What happened
before is one StudentOpeningBalance row, with the hours already attended: they
count as used (sessions.services.calculate_credits_used), so the student can
book paid minus attended. No quote, purchase, Stripe or session record is created.

The paid hours come one of two ways, never both:

- With the enrollment and recurring sales sheets (students.legacy_history), each
  payment the sheets record for the student's EDP ID is imported as it happened:
  its date, amount, payment type, classes and screenshot link, on one "imported
  history" sale, with the source row kept beside it. The token is money only;
  each tuition payment credits its own classes once, through the class-credit
  ledger (sales.class_credits), as any verified payment does. The opening
  balance's paid hours are then 0, and its ``details`` keep what the sheets say
  about the plan and everything the import flagged.
- Without the sheets, the opening balance holds the paid hours (no payment record
  stands behind them) and the payment history stays empty.

The whole file is checked before anything is written, and written in one
transaction: one problem anywhere and nothing is created. Without ``apply`` the
same writes are rehearsed and rolled back. A student already imported with the
same name, figures and imported payments is skipped, so a repeated run creates
nothing twice; one imported differently is refused, never topped up.
"""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

SOURCE = 'LEGACY_PREFILL'
CODE_RE = re.compile(r'^EDP[0-9]{5}$')
FIELDS = ('student_code', 'full_name', 'mobile', 'grade', 'country', 'curriculum', 'joined_date',
          'tutor', 'mentor', 'paid_classes', 'attended_classes')
HALF = Decimal('0.5')
ZERO = Decimal('0')
# Dashboards bucket sign-ups by Indian date; midday keeps the joined date the same in every zone the Hub is read in.
JOINED_AT = time(12, 0)
JOINED_ZONE = ZoneInfo('Asia/Kolkata')

# Country as enrollment stores it, its dial code and its one time zone.
COUNTRIES = {
    'india': ('India', '+91', 'Asia/Kolkata'),
    'uae': ('United Arab Emirates', '+971', 'Asia/Dubai'),
    'united arab emirates': ('United Arab Emirates', '+971', 'Asia/Dubai'),
    'oman': ('Oman', '+968', 'Asia/Muscat'),
    'bahrain': ('Bahrain', '+973', 'Asia/Bahrain'),
    'qatar': ('Qatar', '+974', 'Asia/Qatar'),
    'kuwait': ('Kuwait', '+965', 'Asia/Kuwait'),
    'saudi arabia': ('Saudi Arabia', '+966', 'Asia/Riyadh'),
}


class ImportRefused(Exception):
    """The file cannot be imported as it is. ``problems`` says why, one line each."""

    def __init__(self, problems):
        super().__init__('\n'.join(problems))
        self.problems = problems


class _Rehearsal(Exception):
    """Rolls back a check run after rehearsing every write."""


@dataclass
class Row:
    code: str
    full_name: str
    mobile: str
    grade: str
    country: str
    timezone: str
    curriculum: str
    joined: date
    tutor: object
    mentor: object
    paid: Decimal
    attended: Decimal
    # The payments the sheets record for this student (students.legacy_history.StudentHistory), if read.
    history: object = None

    @property
    def available(self):
        return self.paid - self.attended

    @property
    def opening_paid(self):
        """The paid hours no payment record stands behind: all of them, unless the payments are imported."""
        return ZERO if self.history else self.paid


def load(path):
    """The student records of a JSON file: a list, or {"students": [...]}."""
    with open(path, encoding='utf-8') as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        data = data.get('students')
    if not isinstance(data, list) or not data:
        raise ImportRefused(['The file must hold a non-empty list of students, or {"students": [...]}.'])
    return data


def _text(record, key, limit, problems, label):
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        problems.append(f'{label}: {key} is required.')
        return ''
    value = ' '.join(value.split())
    if len(value) > limit:
        problems.append(f'{label}: {key} is longer than {limit} characters.')
    return value


def _hours(record, key, problems, label):
    raw = record.get(key)
    try:
        if isinstance(raw, bool) or raw is None:
            raise InvalidOperation
        value = Decimal(str(raw).strip())
        if not value.is_finite():
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        problems.append(f'{label}: {key} must be a number of class hours.')
        return None
    if value < 0 or value % HALF != 0 or value >= Decimal('100000000'):
        problems.append(f'{label}: {key} must be zero or more, in whole or half hours.')
        return None
    return value.quantize(Decimal('0.1'))


def _staff(name, role, problems, label):
    """The one active ``role`` account named ``name``: its username, else its full name (both case-insensitive)."""
    if not isinstance(name, str) or not name.strip():
        problems.append(f'{label}: {role.lower()} is required.')
        return None
    name = ' '.join(name.split())
    active = get_user_model().objects.filter(role=role, is_active=True, deactivated_at__isnull=True)
    found = list(active.filter(username__iexact=name)) or list(active.filter(full_name__iexact=name))
    if len(found) != 1:
        problems.append(f'{label}: {"no" if not found else "more than one"} active {role.lower()} is named "{name}".')
        return None
    return found[0]


def _mobile(raw, dial, problems, label):
    from bookings.leads import InvalidLeadDetails, normalize_phone
    # Text or a whole number only: a float (971500000016.0) would gain a digit when its ".0" is stripped.
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        problems.append(f'{label}: mobile must be text, such as "{dial[1:]}500000000".')
        return ''
    digits = re.sub(r'[^0-9]', '', str(raw))
    prefix = dial[1:]
    if not digits.startswith(prefix):
        problems.append(f'{label}: mobile must start with the country code {dial}.')
        return ''
    try:
        return normalize_phone(dial, digits[len(prefix):])[2]
    except InvalidLeadDetails as exc:
        problems.append(f'{label}: mobile: {exc.message}')
        return ''


def parse(record, index, problems):
    """One record as a Row, adding anything wrong with it to ``problems``."""
    label = f'Record {index}'
    if not isinstance(record, dict):
        problems.append(f'{label}: must be an object with the fields {", ".join(FIELDS)}.')
        return None
    unknown = sorted(set(record) - set(FIELDS))
    if unknown:
        problems.append(f'{label}: unknown fields {", ".join(unknown)}.')
    code = (record.get('student_code') or '').strip().upper() if isinstance(record.get('student_code'), str) else ''
    if not CODE_RE.match(code):
        problems.append(f'{label}: student_code must look like EDP00016.')
    else:
        label = code
    before = len(problems)
    full_name = _text(record, 'full_name', 255, problems, label)
    grade = _text(record, 'grade', 50, problems, label)
    curriculum = _text(record, 'curriculum', 100, problems, label)
    country_key = re.sub(r'\s+', ' ', re.sub(r'[^a-z ]', '', str(record.get('country') or '').lower())).strip()
    country = COUNTRIES.get(country_key)
    if country is None:
        problems.append(f'{label}: country "{record.get("country")}" is not one this import knows '
                        f'({", ".join(sorted({row[0] for row in COUNTRIES.values()}))}).')
    mobile = _mobile(record.get('mobile'), country[1], problems, label) if country else ''
    try:
        joined = date.fromisoformat(str(record.get('joined_date') or ''))
        if joined > timezone.localdate():
            problems.append(f'{label}: joined_date is in the future.')
    except ValueError:
        joined = None
        problems.append(f'{label}: joined_date must be a date (YYYY-MM-DD).')
    paid = _hours(record, 'paid_classes', problems, label)
    attended = _hours(record, 'attended_classes', problems, label)
    if paid is not None and attended is not None and attended > paid:
        problems.append(f'{label}: attended_classes ({attended}) is more than paid_classes ({paid}).')
    tutor = _staff(record.get('tutor'), 'TUTOR', problems, label)
    mentor = _staff(record.get('mentor'), 'MENTOR', problems, label)
    if len(problems) > before or not CODE_RE.match(code):
        return None
    return Row(code=code, full_name=full_name, mobile=mobile, grade=grade, country=country[0], timezone=country[2],
               curriculum=curriculum, joined=joined, tutor=tutor, mentor=mentor, paid=paid, attended=attended)


def _existing(row, problems):
    """
    True when ``row`` was imported before with the same name, figures and imported payments; a problem when its
    ID is taken otherwise. An imported student is never topped up: a payment made since is recorded in Eduport Plus.
    """
    from invitations.models import Invitation
    from sales.imported_models import ImportedPaymentRecord
    from .models import Student, StudentOpeningBalance
    student = Student.objects.filter(student_code__iexact=row.code).first()
    if student is not None:
        opening = StudentOpeningBalance.objects.filter(student=student).first()
        keys = sorted(ImportedPaymentRecord.objects.filter(payment__sale__student=student).values_list('import_key', flat=True))
        wanted = row.history.keys if row.history else []
        if (opening is not None and opening.source == SOURCE and student.full_name == row.full_name
                and (opening.paid_hours, opening.attended_hours) == (row.opening_paid, row.attended) and keys == wanted):
            return True
        problems.append(f'{row.code}: {_difference(row, opening, keys, wanted)} Nothing is changed for it.')
        return False
    if get_user_model().objects.filter(username__iexact=row.code.lower()).exists():
        problems.append(f'{row.code}: a login named {row.code.lower()} already exists without this student.')
    if Invitation.objects.filter(extra_data__student_code__iexact=row.code).exists():
        problems.append(f'{row.code}: an invitation for this ID already exists.')
    return False


def _difference(row, opening, keys, wanted):
    """Why a student already in Eduport Plus is not the one this row would import."""
    if opening is None:
        return 'a student with this ID already exists without an opening balance.'
    if opening.source != SOURCE:
        return f'a student with this ID already exists with an opening balance from {opening.source}.'
    if row.history and not keys and opening.paid_hours == row.paid:
        return (f'was prefilled without its payment history ({opening.paid_hours} paid hours in its opening balance). '
                'Importing the payments now would count those classes twice.')
    if not row.history and keys:
        return 'was prefilled with its payment history; check it with the same enrollment and recurring sales sheets.'
    if keys != wanted:
        gone, added = sorted(set(keys) - set(wanted)), sorted(set(wanted) - set(keys))
        return ('its imported payments differ from the sheets'
                + (f'; imported but no longer in the sheets: {", ".join(gone)}' if gone else '')
                + (f'; in the sheets but not imported: {", ".join(added)}' if added else '')
                + '. A payment made since the import is recorded in Eduport Plus, not imported.')
    return 'a student with this ID already exists with other figures.'


def check(records, actor, sheets=None):
    """
    (rows to create, rows already imported) for the whole file, or ImportRefused naming every problem.
    With ``sheets`` (students.legacy_history.read_sheet, both sheets), each row carries its payment history.
    """
    from accounts.authz import has_app_permission
    from .legacy_history import HistoryRefused, histories
    problems = []
    if actor is None or not actor.is_active or not has_app_permission(actor, 'accounts.reassign_student_staff'):
        problems.append('The actor must be an active administrator (accounts.reassign_student_staff).')
    rows = [parse(record, index, problems) for index, record in enumerate(records, start=1)]
    codes = [str(record.get('student_code') or '').strip().upper() for record in records if isinstance(record, dict)]
    for code in sorted({code for code in codes if code and codes.count(code) > 1}):
        problems.append(f'{code}: appears more than once in the file.')
    rows = [row for row in rows if row is not None]
    if sheets is not None and rows:
        try:
            found = histories(rows, sheets)
        except HistoryRefused as refused:
            # Without every history, whether a student was imported before cannot be told: stop here.
            raise ImportRefused(problems + refused.problems)
        for row in rows:
            row.history = found[row.code]
    new, done = [], []
    for row in rows:
        (done if _existing(row, problems) else new).append(row)
    if problems:
        raise ImportRefused(problems)
    return new, done


def _assign(student, row, actor):
    """Mentor and tutor through the Hub's own reassign endpoint: its checks and its activity entries."""
    from rest_framework.test import APIRequestFactory, force_authenticate
    from .views import StudentReassignView
    request = APIRequestFactory().post('/api/students/reassign/', {
        'id': str(student.pk), 'mentor': str(row.mentor.pk), 'tutor': str(row.tutor.pk)}, format='json')
    force_authenticate(request, user=actor)
    response = StudentReassignView.as_view()(request)
    if response.status_code != 200 or not response.data.get('success'):
        raise ImportRefused([f'{row.code}: assigning the mentor and tutor failed: {response.data}'])


def _create(row, actor):
    from activity.utils import log_activity
    from invitations.credentials import create_invitation, new_account
    from sales.account_models import StudentAccount
    from sales.student_accounts import next_reference
    from .models import Student, StudentOpeningBalance
    login, password = new_account(row.code, row.full_name, actor)
    # School and a genuine state from the enrollment sheet (students.legacy_history._profile); never its email.
    sheet = row.history.profile if row.history else {}
    student = Student.objects.create(
        profile=login, student_code=row.code, full_name=row.full_name, mobile_number=row.mobile, country=row.country,
        state=sheet.get('state') or None, school_name=sheet.get('school_name') or None,
        grade=row.grade, syllabus=row.curriculum, timezone=row.timezone, admission_date=row.joined,
        created_at=datetime.combine(row.joined, JOINED_AT, tzinfo=JOINED_ZONE),
        total_class_quota=row.opening_paid, quota_source='PAYMENTS',
    )
    StudentOpeningBalance.objects.create(student=student, paid_hours=row.opening_paid, attended_hours=row.attended,
                                         source=SOURCE, recorded_by=actor,
                                         details=row.history.details() if row.history else {})
    # Money is already attached (the paid hours), so the identity is locked as after any first payment: a later
    # name fix goes through the audited identity correction, which updates the student and the account together.
    account = StudentAccount.objects.create(reference=next_reference(), student=student, student_name=row.full_name,
                                            created_by=actor, identity_locked_at=timezone.now())
    create_invitation(student, login, password, actor, extra_data={'source': SOURCE})
    log_activity(action='student.opening_balance_recorded', entity_type='student', entity_id=str(student.pk),
                 entity_label=row.full_name, student=student, actor=actor,
                 context={'source': SOURCE, 'paid_hours': str(row.opening_paid), 'attended_hours': str(row.attended),
                          'available_hours': str(row.available), 'account': account.reference})
    if row.history:
        _import_history(student, account, row, actor)
    _assign(student, row, actor)
    return student, account


def _import_history(student, account, row, actor):
    """
    The payments the sheets record, as they happened, on the student's one imported-history sale. Each tuition
    payment credits its own classes through the class-credit ledger, exactly as a verified payment does.
    """
    from activity.utils import log_activity
    from sales import class_credits
    from sales.credit_models import CreditSource
    from sales.imported_models import ImportedPaymentRecord
    from sales.payment_models import CollectionMode, Payment, PaymentMethod, PaymentStatus, Sale, SaleKind
    from .models import Student
    history, now = row.history, timezone.now()
    sale = Sale.objects.create(account=account, created_by=actor, kind=SaleKind.HISTORICAL, student=student, created_at=now)
    mode = CollectionMode.FULL if len(history.tuition) == 1 else CollectionMode.PARTIAL
    for position, item in enumerate(history.payments):
        # Recorded now, in the order they were paid: the payment history lists them by when they were recorded.
        payment = Payment.objects.create(
            id=item.request_id, request_id=item.request_id, sale=sale, purpose=item.purpose,
            method=PaymentMethod.IMPORTED, collection_mode=mode, amount=item.amount, classes=item.classes,
            status=PaymentStatus.SUCCEEDED, payment_date=item.paid_on, recorded_by=actor, received_confirmed=True,
            verified_at=now, created_at=now + timedelta(microseconds=position))
        ImportedPaymentRecord.objects.create(
            payment=payment, source=item.source, source_file=item.source_file, source_sha256=item.source_sha256,
            sheet_row=item.sheet_row, cells=item.cells, import_key=item.key, original_payment_type=item.original_type,
            payment_role=item.role, evidence_url=item.evidence_url, flags=item.flags, imported_by=actor, imported_at=now)
        class_credits.credit(payment, CreditSource.IMPORTED, student_id=student.pk)
    _remark_notes(student, history, actor)
    quota = Student.objects.values_list('total_class_quota', flat=True).get(pk=student.pk)
    if quota != row.paid:
        raise ImportRefused([f'{row.code}: the imported payments credited {quota} hours, not {row.paid}.'])
    log_activity(action='student.payment_history_imported', entity_type='student', entity_id=str(student.pk),
                 entity_label=row.full_name, student=student, actor=actor,
                 context={'source': SOURCE, 'sale': str(sale.pk), 'payments': len(history.payments),
                          'classes': str(history.classes), 'amount': str(history.amount),
                          'sheets': [sheet['file'] for sheet in history.sheets]})


def _remark_notes(student, history, actor):
    """
    Each source remark promising free classes, as a staff note on the student (students.StudentNote): word for
    word, with where it came from. The classes it promises are never added to the quota.
    """
    from activity.utils import log_activity
    from .legacy_history import SHEET_NAMES
    from .models import StudentNote
    for payment in history.payments:
        if not any(flag['code'] == 'FREE_CLASSES_MENTIONED' for flag in payment.flags):
            continue
        body = (f'Imported remark from the {SHEET_NAMES[payment.source]}, row {payment.sheet_row} (payment of '
                f'{payment.paid_on.isoformat()}, AED {payment.amount}):\n\n{payment.remarks}\n\n'
                'The free revision classes it mentions are not part of the class quota: add them only once they are '
                'approved and given.')
        note = StudentNote.objects.create(student=student, body=body, author=actor,
                                          author_name=actor.full_name or actor.email, author_role=actor.role)
        log_activity(action='student.note_add', entity_type='student_note', entity_id=str(note.pk),
                     entity_label=student.full_name or student.student_code, student=student, actor=actor,
                     changes={'note': {'old': None, 'new': body[:120]}}, context={'source': SOURCE})


def run(records, actor, apply=False, sheets=None):
    """Check the file, then create its new students (or rehearse and roll back). Returns the report rows."""
    new, done = check(records, actor, sheets)
    report = [{'row': row, 'status': 'ALREADY_IMPORTED', 'account': None} for row in done]
    created = []
    try:
        with transaction.atomic():
            # Every tutor's scheduling lock first, in one order: each reassignment below then waits on no
            # scheduling lock while holding row locks, the order every class and handover write keeps.
            from sessions.services import lock_tutor_schedule
            for tutor_id in sorted({str(row.tutor.pk) for row in new}):
                lock_tutor_schedule(tutor_id)
            for row in new:
                _student, account = _create(row, actor)
                created.append({'row': row, 'status': 'CREATED' if apply else 'WOULD_CREATE', 'account': account.reference})
            if not apply:
                raise _Rehearsal
    except _Rehearsal:
        pass
    return created + report
