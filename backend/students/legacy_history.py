"""A prefilled student's earlier payments, read from the enrollment and recurring-sales sheets.

Rows are matched to a student by their EDP Unique ID only (the sheet's "Unique ID" cell, exactly), never
by name or phone. Each matching row is one payment:

- the enrollment sheet's "Token" rows are the AED 100 reservation: money only, no classes;
- every other row (New, Renewal, Token Balance Payment, EMI Payment) is tuition for the classes it says
  were paid for.

Nothing is guessed. A file whose rows do not all have the header's width, a required column that appears
twice, a cell this module cannot read (a numeric date such as 04/03/2026 is ambiguous and refused), two rows
that may be the same payment, or a payment screenshot found on any other row of either sheet refuses the
whole import. What it notices but can read is flagged on the payment (and summed up on the student) and
reported: a mobile number that differs from the student's, a class count written as text, a remark about
free classes, a row added to the sheet long after the payment; and on the student, a plan larger than what
was paid or a sale value other than the amount paid.

Every cell of a matched row is kept as read (sales.ImportedPaymentRecord.cells), with the file's name and
SHA-256 and the row's number in the sheet. A payment's import key (student, sheet, date, amount, classes,
evidence link) lets a repeated import recognise it instead of adding it again.
"""
import csv
import hashlib
import io
import os
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone

ENROLLMENT = 'ENROLLMENT_SHEET'
RECURRING = 'RECURRING_SHEET'
SHEET_NAMES = {ENROLLMENT: 'enrollment sheet', RECURRING: 'recurring sales sheet'}
# The columns read from each sheet, by their header text (trimmed). Every other column is kept as read.
COLUMNS = {
    ENROLLMENT: {'id': 'Unique ID', 'sales_type': 'Sales Type', 'name': 'Student Name', 'mobile': 'Mobile Number',
                 'admission': 'Admission Date', 'plan': 'Plan Type', 'purchased': 'Actual No of classes purchased',
                 'classes': 'No of classes paid for', 'amount': 'Amount Paid (AED)', 'type': 'Payment Type',
                 'date': 'Payment Date', 'evidence': 'Payment Screenshot', 'remarks': 'Remarks',
                 'sale_value': 'Enroll Sale Value', 'added': 'Added time', 'school': 'School Name',
                 'state': 'State/City/Emirate', 'country': 'Country', 'email': 'Email'},
    RECURRING: {'id': 'Unique ID', 'sales_type': 'Sales Type', 'name': 'Student Name', 'mobile': 'Mobile Number',
                'plan': 'Plan Type (Renewal/Token)', 'purchased': 'Actual No of Classes Purchased (Token)',
                'classes': 'No. of Classes Paid For', 'amount': 'Amount Paid (AED)', 'type': 'Payment Type',
                'date': 'Payment Date', 'evidence': 'Payment Screenshot', 'remarks': 'Remarks',
                'sale_value': 'sale amount', 'added': 'Added time'},
}
# Each sheet's sales types: a token, or tuition. Any other type refuses the import.
SALES_TYPES = {
    ENROLLMENT: {'token': 'TOKEN', 'new': 'TUITION', 'renewal': 'TUITION'},
    RECURRING: {'token balance payment': 'TUITION', 'emi payment': 'TUITION', 'renewal': 'TUITION'},
}
TOKEN_AMOUNT = Decimal('100')
# What a token row's class cell may say: a token pays for no classes.
TOKEN_CLASS_CELLS = {'', '0', 'token', 'na', 'n/a'}
# Unambiguous dates only: 2026-03-04, March 4, 2026, Mar 4, 2026. A numeric 04/03/2026 could be either month first.
DATE_FORMATS = ('%Y-%m-%d', '%B %d, %Y', '%b %d, %Y')
ADDED_FORMAT = '%b %d, %Y, %I:%M:%S %p'
# A row added to the sheet more than this many days after its payment date is flagged.
LATE_DAYS = 31
TYPE_LIMIT = 100
URL_LIMIT = 2048
KEY_NAMESPACE = uuid.UUID('0b8e5c1e-6f43-4f5e-9d38-2a9b6c3f1d47')


class HistoryRefused(Exception):
    """The sheets cannot be imported as they are. ``problems`` says why, one line each."""

    def __init__(self, problems):
        super().__init__('\n'.join(problems))
        self.problems = problems


def flag(code, detail):
    return {'code': code, 'detail': detail}


@dataclass
class Sheet:
    source: str
    name: str
    sha256: str
    rows: list  # (row number in the sheet, {header: cell})


@dataclass
class HistoryPayment:
    code: str
    source: str
    source_file: str
    source_sha256: str
    sheet_row: int
    cells: dict
    purpose: str
    amount: Decimal
    classes: Decimal
    paid_on: date
    original_type: str
    sales_type: str
    evidence_url: str
    remarks: str
    flags: list = field(default_factory=list)
    role: str = ''

    @property
    def key(self):
        evidence = hashlib.sha256(self.evidence_url.encode()).hexdigest()[:20] if self.evidence_url else 'no-evidence'
        return '|'.join([self.code, self.source, self.paid_on.isoformat(), _plain(self.amount), _plain(self.classes), evidence])

    @property
    def request_id(self):
        return uuid.uuid5(KEY_NAMESPACE, self.key)

    @property
    def where(self):
        return f'{SHEET_NAMES[self.source]} row {self.sheet_row}'


@dataclass
class StudentHistory:
    code: str
    payments: list
    sheets: list
    plan: dict = field(default_factory=dict)
    flags: list = field(default_factory=list)
    # The student's school and state from the enrollment sheet, and why anything there was not imported.
    profile: dict = field(default_factory=dict)

    @property
    def tuition(self):
        return [payment for payment in self.payments if payment.purpose == 'TUITION']

    @property
    def classes(self):
        return sum((payment.classes for payment in self.tuition), Decimal('0'))

    @property
    def amount(self):
        return sum((payment.amount for payment in self.payments), Decimal('0'))

    @property
    def keys(self):
        return sorted(payment.key for payment in self.payments)

    def all_flags(self):
        """The student's own flags (the plan's), then every payment's flag with the row it is on."""
        return self.flags + [flag(item['code'], f'{payment.where} ({payment.paid_on}, AED {_plain(payment.amount)}): {item["detail"]}')
                             for payment in self.payments for item in payment.flags]

    def details(self):
        """What the student's opening balance keeps about the history: totals, sources, plan and every flag."""
        token = sum((payment.amount for payment in self.payments if payment.purpose == 'TOKEN'), Decimal('0'))
        return {
            'payment_history': {'payments': len(self.payments), 'tuition_payments': len(self.tuition),
                                'classes': _plain(self.classes), 'amount': _plain(self.amount), 'token_amount': _plain(token)},
            'sheets': self.sheets, 'plan': self.plan, 'flags': self.all_flags(), 'profile': self.profile,
        }


def _plain(value):
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def read_sheet(path, source):
    """A sheet as read: each row's number in the sheet (header = row 1) and its cells by header."""
    with open(path, 'rb') as handle:
        raw = handle.read()
    name = os.path.basename(path)
    try:
        # newline='' as the csv module requires: only CR and LF end a record, and a quoted cell may hold them.
        records = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline='')))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise HistoryRefused([f'{name}: cannot be read as a UTF-8 CSV file ({exc}).'])
    if not records:
        raise HistoryRefused([f'{name}: the file is empty.'])
    required = set(COLUMNS[source].values())
    titles = [title.strip() for title in records[0]]
    twice = sorted({title for title in titles if title in required and titles.count(title) > 1})
    if twice:
        raise HistoryRefused([f'{name}: the column {", ".join(twice)} appears more than once; which one holds the payments '
                              'cannot be told.'])
    header = [title or f'column {position}' for position, title in enumerate(titles, start=1)]
    header = [label if header.count(label) == 1 else f'{label} (column {position})' for position, label in enumerate(header, start=1)]
    missing = sorted(required - set(header))
    if missing:
        raise HistoryRefused([f'{name}: is not the {SHEET_NAMES[source]}; it has no column {", ".join(missing)}.'])
    # A blank line holds no cells at all: it keeps its number but is no row. Any other row has the header's width.
    ragged = [number for number, cells in enumerate(records[1:], start=2) if cells and len(cells) != len(header)]
    if ragged:
        raise HistoryRefused([f'{name}: {len(ragged)} row(s) do not have the header\'s {len(header)} cells (row '
                              f'{", ".join(map(str, ragged[:10]))}{" ..." if len(ragged) > 10 else ""}); the file may be cut or '
                              'badly exported.'])
    rows = [(number, dict(zip(header, cells))) for number, cells in enumerate(records[1:], start=2) if cells]
    return Sheet(source=source, name=name, sha256=hashlib.sha256(raw).hexdigest(), rows=rows)


def _digits(value):
    return re.sub(r'[^0-9]', '', value or '')


def _amount(text):
    try:
        value = Decimal((text or '').replace(',', '').strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 and value == value.to_integral_value() else None


def _classes(text, purpose):
    """(classes, flag or None) for a row's class cell, or (None, None) when it cannot be read."""
    cell = (text or '').strip()
    if purpose == 'TOKEN':
        if cell.lower() not in TOKEN_CLASS_CELLS:
            return None, None
        return Decimal('0'), (flag('TOKEN_CLASS_CELL', f'The class count reads "{cell}"; a token pays for no classes.')
                              if cell.lower() not in ('', '0') else None)
    match = re.fullmatch(r'(\d+(?:\.5)?)\s*(classes|class)?', cell, re.IGNORECASE)
    if not match or Decimal(match.group(1)) <= 0:
        return None, None
    value = Decimal(match.group(1))
    return value, (flag('CLASSES_WRITTEN_AS_TEXT', f'The class count reads "{cell}"; read as {_plain(value)}.')
                   if match.group(2) else None)


def _date(text):
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime((text or '').strip(), pattern).date()
        except ValueError:
            continue
    return None


def _added(text):
    try:
        return datetime.strptime((text or '').strip(), ADDED_FORMAT).date()
    except ValueError:
        return None


def _number(text):
    try:
        value = Decimal((text or '').replace(',', '').strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def _payment(sheet, number, cells, student, problems):
    """One matched row as a HistoryPayment, or None after adding what is wrong with it to ``problems``."""
    names = COLUMNS[sheet.source]
    label = f'{student.code}: {SHEET_NAMES[sheet.source]} row {number}'
    sales_type = cells[names['sales_type']].strip()
    purpose = SALES_TYPES[sheet.source].get(sales_type.lower())
    if purpose is None:
        problems.append(f'{label}: the sales type "{sales_type}" is not one this import knows '
                        f'({", ".join(sorted(SALES_TYPES[sheet.source]))}).')
        return None
    before = len(problems)
    amount = _amount(cells[names['amount']])
    classes, classes_flag = _classes(cells[names['classes']], purpose)
    paid_on = _date(cells[names['date']])
    original_type = cells[names['type']].strip()
    evidence = cells[names['evidence']].strip()
    if amount is None:
        problems.append(f'{label}: the amount "{cells[names["amount"]]}" is not a whole number of AED.')
    elif purpose == 'TOKEN' and amount != TOKEN_AMOUNT:
        problems.append(f'{label}: a token is AED {TOKEN_AMOUNT}; this row says AED {amount}.')
    if classes is None:
        problems.append(f'{label}: the class count "{cells[names["classes"]]}" cannot be read for a {sales_type} row.')
    if paid_on is None:
        problems.append(f'{label}: the payment date "{cells[names["date"]]}" cannot be read.')
    elif paid_on > timezone.localdate():
        problems.append(f'{label}: the payment date {paid_on} is in the future.')
    if not original_type or len(original_type) > TYPE_LIMIT:
        problems.append(f'{label}: the payment type must be given, in at most {TYPE_LIMIT} characters.')
    if evidence and (not re.match(r'^https?://\S+$', evidence) or len(evidence) > URL_LIMIT):
        problems.append(f'{label}: the payment screenshot "{evidence[:80]}" is not a link.')
    if len(problems) > before:
        return None
    flags = [classes_flag] if classes_flag else []
    mobile = cells[names['mobile']].strip()
    if _digits(mobile) != _digits(student.mobile):
        flags.append(flag('MOBILE_DIFFERS', f'The row\'s mobile number is {mobile or "blank"}; the student\'s is '
                                            f'{student.mobile}. The row was matched by its EDP ID only.'))
    name = cells[names['name']].strip()
    if name.casefold() != student.full_name.casefold():
        flags.append(flag('NAME_DIFFERS', f'The row names the student "{name}".'))
    remarks = cells[names['remarks']].strip()
    if re.search(r'\bfree\b', remarks, re.IGNORECASE):
        flags.append(flag('FREE_CLASSES_MENTIONED', f'The remarks promise free classes: "{" ".join(remarks.split())}". They '
                                                    'are not paid classes and were not added to the quota.'))
    if sheet.source == ENROLLMENT:
        admission = _date(cells[names['admission']])
        if admission and admission != student.joined:
            flags.append(flag('ADMISSION_DATE_DIFFERS', f'The sheet\'s admission date is {admission}; the student '
                                                        f'joined on {student.joined}.'))
    if paid_on < student.joined:
        flags.append(flag('PAID_BEFORE_JOINING', f'Paid on {paid_on}, before the joined date {student.joined}.'))
    added = _added(cells[names['added']])
    if added and (added - paid_on).days > LATE_DAYS:
        flags.append(flag('RECORDED_LATE', f'Added to the sheet on {added}, {(added - paid_on).days} days after the '
                                           'payment date. The payment date is imported as the sheet records it.'))
    elif added and added < paid_on:
        flags.append(flag('RECORDED_BEFORE_PAYMENT_DATE', f'Added to the sheet on {added}, before its payment date.'))
    if not evidence:
        flags.append(flag('NO_EVIDENCE', 'The row has no payment screenshot.'))
    return HistoryPayment(code=student.code, source=sheet.source, source_file=sheet.name, source_sha256=sheet.sha256,
                          sheet_row=number, cells=cells, purpose=purpose, amount=amount, classes=classes, paid_on=paid_on,
                          original_type=original_type, sales_type=sales_type, evidence_url=evidence, remarks=remarks,
                          flags=flags)


def histories(students, sheets):
    """
    {code: StudentHistory} for ``students`` (students.legacy_import Row objects), from both sheets (read_sheet),
    or HistoryRefused naming every problem. Every row whose Unique ID is a student's code is used, and only those.
    """
    problems = []
    if len({sheet.sha256 for sheet in sheets}) < len(sheets):
        raise HistoryRefused(['The enrollment and recurring sales sheets are the same file.'])
    wanted = {student.code: student for student in students}
    found, plan_cells, matched, profile_cells = defaultdict(list), defaultdict(list), set(), defaultdict(list)
    # Every screenshot on every row of both sheets, whoever's row it is: one payment's screenshot is never on two rows.
    screenshots = defaultdict(list)
    for sheet in sheets:
        names = COLUMNS[sheet.source]
        for number, cells in sheet.rows:
            if cells[names['evidence']].strip():
                screenshots[cells[names['evidence']].strip()].append((sheet.source, number, cells[names['id']].strip().upper()))
    for sheet in sheets:
        names = COLUMNS[sheet.source]
        for number, cells in sheet.rows:
            code = cells[names['id']].strip().upper()
            if code not in wanted:
                continue
            matched.add(code)
            payment = _payment(sheet, number, cells, wanted[code], problems)
            if payment is not None:
                found[code].append(payment)
                for source, other, owner in screenshots.get(payment.evidence_url, []):
                    if (source, other) != (sheet.source, number):
                        problems.append(f'{code}: {payment.where} has the same payment screenshot as {SHEET_NAMES[source]} '
                                        f'row {other} (Unique ID {owner or "blank"}); which row it belongs to cannot be told.')
            plan_cells[code].append({'sheet': sheet.source, 'row': number, 'plan_type': cells[names['plan']].strip(),
                                     'classes_purchased': cells[names['purchased']].strip(),
                                     'sale_value': cells[names['sale_value']].strip()})
            if sheet.source == ENROLLMENT:
                profile_cells[code].append((number, cells))
    result = {}
    sources = [{'source': sheet.source, 'file': sheet.name, 'sha256': sheet.sha256} for sheet in sheets]
    for code, student in wanted.items():
        if code not in matched:
            problems.append(f'{code}: no row in either sheet has this Unique ID.')
            continue
        payments = sorted(found[code], key=lambda item: (item.paid_on, item.source != ENROLLMENT, item.sheet_row))
        _duplicates(code, payments, problems)
        tokens = [payment for payment in payments if payment.purpose == 'TOKEN']
        if len(tokens) > 1:
            problems.append(f'{code}: {len(tokens)} token rows ({", ".join(p.where for p in tokens)}); a student pays one token.')
        tuition = [payment for payment in payments if payment.purpose == 'TUITION']
        if not tuition:
            problems.append(f'{code}: the sheets record no tuition payment that can be read.')
            continue
        for payment in payments:
            payment.role = 'TOKEN' if payment.purpose == 'TOKEN' else ('INITIAL' if payment is tuition[0] else 'BALANCE')
        history = StudentHistory(code=code, payments=payments, sheets=sources)
        if history.classes != student.paid:
            problems.append(f'{code}: the sheets record {_plain(history.classes)} paid classes; the import file says '
                            f'{_plain(student.paid)}. They must agree.')
        _plan(history, plan_cells[code])
        history.profile = _profile(profile_cells[code], student)
        result[code] = history
    if problems:
        raise HistoryRefused(problems)
    return result


def _duplicates(code, payments, problems):
    """Two rows that may record one payment: the same date, amount and classes (a shared screenshot is checked across both sheets)."""
    seen = {}
    for payment in payments:
        same = (payment.paid_on, payment.amount, payment.classes)
        if same in seen:
            problems.append(f'{code}: {seen[same].where} and {payment.where} may be the same payment '
                            f'({payment.paid_on}, AED {payment.amount}, {_plain(payment.classes)} classes).')
        seen.setdefault(same, payment)


SCHOOL_LIMIT = 255
STATE_LIMIT = 100


def _profile(rows, student):
    """
    The school and state the enrollment sheet gives for the student. A state cell that only repeats the country (Oman,
    UAE...) is no state and is left out; two different values in the student's rows are left out too, never chosen
    between. The sheet's email is never imported: whether it is the student's or a parent's is not known.
    """
    from .legacy_import import COUNTRIES
    names = COLUMNS[ENROLLMENT]

    def norm(value):
        return re.sub(r'\s+', ' ', re.sub(r'[^a-z ]', ' ', value.lower())).strip()

    country = {norm(student.country)} | {key for key, value in COUNTRIES.items() if value[0] == student.country}
    profile, notes = {'school_name': '', 'state': ''}, []
    schools = {' '.join(cells[names['school']].split()): number for number, cells in rows if cells[names['school']].strip()}
    states = {}
    for number, cells in rows:
        value = ' '.join(cells[names['state']].split())
        if not value:
            continue
        if norm(value) in country | {norm(cells[names['country']])}:
            notes.append(f'State not imported: enrollment sheet row {number} gives "{value}", which repeats the country.')
            continue
        states[value] = number
    for key, found, limit in (('school_name', schools, SCHOOL_LIMIT), ('state', states, STATE_LIMIT)):
        label = 'School' if key == 'school_name' else 'State'
        if len({value.casefold() for value in found}) > 1:
            notes.append(f'{label} not imported: the enrollment sheet gives more than one ({", ".join(sorted(found))}).')
        elif found:
            value = next(iter(found))
            if len(value) > limit:
                notes.append(f'{label} not imported: "{value[:60]}..." is longer than {limit} characters.')
            else:
                profile[key] = value
                profile[f'{key}_from'] = f'enrollment sheet row {found[value]}'
    if any(cells[names['email']].strip() for _number, cells in rows):
        notes.append('Email not imported: the enrollment sheet gives one, but whether it is the student\'s or a parent\'s '
                     'is not confirmed. No login email or guardian was created from it.')
    profile['notes'] = notes
    return profile


def _plan(history, cells):
    """What the sheets say about the plan beyond the payments: a plan larger than what was paid, or another sale value."""
    purchased = [value for value in (_number(row['classes_purchased']) for row in cells) if value]
    values = [value for value in (_number(row['sale_value']) for row in cells) if value]
    classes, amount = history.classes, history.amount
    plan_classes = max(purchased) if purchased else None
    sale_value = max(values) if values else None
    history.plan = {'classes_purchased': _plain(plan_classes) if plan_classes else None,
                    'sale_value': _plain(sale_value) if sale_value else None,
                    'paid_classes': _plain(classes), 'paid_amount': _plain(amount), 'rows': cells}
    if len(set(purchased)) > 1 or len(set(values)) > 1:
        history.flags.append(flag('PLAN_FIGURES_DIFFER', 'The sheets give more than one plan size or sale value: '
                                  f'classes {sorted(set(map(_plain, purchased)))}, sale value '
                                  f'{sorted(set(map(_plain, values)))}. The largest is reported.'))
    if plan_classes and plan_classes > classes:
        detail = (f'The sheets record a plan of {_plain(plan_classes)} classes; {_plain(classes)} are paid. The other '
                  f'{_plain(plan_classes - classes)} are not recorded as owed: no purchase or balance was created.')
        if sale_value:
            detail += f' The sale value is AED {_plain(sale_value)}; AED {_plain(amount)} is paid.'
        history.flags.append(flag('PLAN_LARGER_THAN_PAID', detail))
    elif sale_value and sale_value > amount:
        history.flags.append(flag('PAID_LESS_THAN_SALE_VALUE', (
            f'All {_plain(classes)} classes are paid, with AED {_plain(amount)}; the sheets give a sale value of AED '
            f'{_plain(sale_value)} (AED {_plain(sale_value - amount)} more). The payments are imported as paid.')))
    elif sale_value and sale_value < amount:
        history.flags.append(flag('PAID_MORE_THAN_SALE_VALUE', (
            f'AED {_plain(amount)} is paid; the sheets give a sale value of AED {_plain(sale_value)}.')))
