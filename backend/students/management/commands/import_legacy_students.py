"""Prefill students whose earlier class records were kept outside Eduport Plus (students.legacy_import).

    manage.py import_legacy_students <file.json> --actor <admin> \\
        --enrollment-sheet <enrollment.csv> --recurring-sheet <recurring.csv>        # check: rehearse, roll back
    manage.py import_legacy_students ... --apply                                      # create
    manage.py import_legacy_students <file.json> --actor <admin> --without-payment-history [--apply]

The file is a JSON list (or {"students": [...]}) of objects with exactly these
fields: student_code, full_name, mobile, grade, country, curriculum,
joined_date (YYYY-MM-DD), tutor and mentor (username or full name),
paid_classes and attended_classes (class hours, whole or half). Keep it and the
sheets outside Git: they hold real names and phone numbers.

With both sheets, every payment they record for a student's EDP ID is imported
as it happened (students.legacy_history) and credits its own classes; their
classes must add up to paid_classes. Only with --without-payment-history is
paid_classes kept as an opening balance with no payment history instead. That
choice is final for the student (a later run cannot add the payments without
counting the classes twice), so it is never made by leaving the sheets out.

Nothing is written unless every record is valid. A student already imported
with the same figures and payments is skipped. Learn passwords are never
printed: staff retrieve them through the Hub's Learn invitation workflow.
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from students.legacy_history import ENROLLMENT, RECURRING, SHEET_NAMES, HistoryRefused, read_sheet
from students.legacy_import import ImportRefused, load, run


def _plain(value):
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


class Command(BaseCommand):
    help = 'Prefill students from earlier records: check by default, --apply to create.'

    def add_arguments(self, parser):
        parser.add_argument('path', help='The JSON file of students (kept outside Git).')
        parser.add_argument('--actor', required=True, help='Username of the administrator recording the import.')
        parser.add_argument('--enrollment-sheet', help='The enrollment sheet, as CSV: tokens and first payments.')
        parser.add_argument('--recurring-sheet', help='The recurring sales sheet, as CSV: balance, EMI and renewal payments.')
        parser.add_argument('--without-payment-history', action='store_true',
                            help='Keep paid_classes as an opening balance with no payments. Final for each student created.')
        parser.add_argument('--apply', action='store_true', help='Create the students. Without it, nothing is written.')

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(username__iexact=options['actor'].strip()).first()
        given = [options['enrollment_sheet'], options['recurring_sheet']]
        named = [value is not None for value in given]
        if any(named) and options['without_payment_history']:
            raise CommandError('Give the two sheets or --without-payment-history, not both.')
        if any(named) and not all(value and value.strip() for value in given):
            raise CommandError('Give both --enrollment-sheet and --recurring-sheet, each with a file.')
        if not any(named) and not options['without_payment_history']:
            raise CommandError('Give both --enrollment-sheet and --recurring-sheet to import the payment history, or '
                               '--without-payment-history to keep paid_classes as an opening balance with no payments.')
        try:
            sheets = [read_sheet(given[0], ENROLLMENT), read_sheet(given[1], RECURRING)] if all(named) else None
            rows = run(load(options['path']), actor, apply=options['apply'], sheets=sheets)
        except (ImportRefused, HistoryRefused) as refused:
            for problem in refused.problems:
                self.stderr.write(f'  - {problem}')
            raise CommandError(f'Nothing was written: {len(refused.problems)} problem(s) in the file'
                               f'{" and sheets" if all(named) else ""}.')
        except (OSError, ValueError) as exc:
            raise CommandError(f'Cannot read the input: {exc}')
        for item in rows:
            self._student(item)
        created = sum(1 for item in rows if item['status'] == 'CREATED')
        planned = sum(1 for item in rows if item['status'] == 'WOULD_CREATE')
        skipped = sum(1 for item in rows if item['status'] == 'ALREADY_IMPORTED')
        if options['apply']:
            self.stdout.write(self.style.SUCCESS(f'{created} student(s) created, {skipped} already imported.'))
        else:
            self.stdout.write(f'Check only: {planned} student(s) would be created, {skipped} already imported. '
                              'Nothing was written (account references above were rehearsed). Add --apply to create.')

    def _student(self, item):
        row = item['row']
        self.stdout.write(
            f'{item["status"]:<16} {row.code} {row.full_name} | {row.grade}, {row.curriculum} | {row.country} '
            f'({row.timezone}) {row.mobile} | joined {row.joined.isoformat()} | paid {row.paid} h, attended '
            f'{row.attended} h, available {row.available} h | mentor '
            f'{row.mentor.full_name or row.mentor.username}, tutor {row.tutor.full_name or row.tutor.username}'
            + (f' | account {item["account"]}' if item['account'] else ''))
        history = row.history
        if history is None:
            self.stdout.write(f'    opening balance: {_plain(row.paid)} paid h (no payment history)')
            return
        quota = 0
        for payment in history.payments:
            quota += payment.classes
            self.stdout.write(
                f'    {payment.paid_on}  {payment.role:<8} AED {_plain(payment.amount):>5}  {_plain(payment.classes):>3} classes'
                f'  quota {_plain(quota):>3}  {SHEET_NAMES[payment.source]} row {payment.sheet_row}, {payment.sales_type}, '
                f'{payment.original_type}'
                + ''.join(f'\n        ! {flag["code"]}: {flag["detail"]}' for flag in payment.flags))
        count = len(history.payments)
        profile = history.profile
        self.stdout.write(f'    profile: school {profile.get("school_name") or "(none)"}; state {profile.get("state") or "(none)"}'
                          + ''.join(f'\n        - {note}' for note in profile.get('notes', [])))
        self.stdout.write(f'    total: {count} payment{"" if count == 1 else "s"}, AED {_plain(history.amount)}, '
                          f'{_plain(history.classes)} classes credited; opening paid hours 0')
        for flag in history.flags:
            self.stdout.write(f'    ! {flag["code"]}: {flag["detail"]}')
