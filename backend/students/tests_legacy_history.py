"""A prefilled student's payment history, imported from the enrollment and recurring sales sheets.

The sheets here have the real sheets' columns and the cohort's real payments (dates, amounts, classes, sales types,
remarks about free classes, a row with another mobile number, rows added months later), with made-up names, phone
numbers and screenshot links: the real files stay outside Git.
"""
import csv
import hashlib
import json
import os
import tempfile
import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from io import StringIO
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from activity.models import ActivityLog
from sales import additional_hours
from sales.account_models import Guardian, StudentGuardian
from sales.credit_models import PaymentClassCredit
from sales.imported_models import ImportedPaymentRecord
from sales.payment_models import Payment, Sale
from sales.pricing import plain
from sales.tests_quotes import QuoteTestCase
from sales import tests_payments as payment_helpers
from students import tests_legacy_import as base
from students.legacy_history import ENROLLMENT, RECURRING, HistoryRefused, _profile, histories, load_corrections, read_sheet
from students.legacy_import import ImportRefused, run
from students.models import Student, StudentNote

COHORT = base.COHORT
ENROLLMENT_HEADER = [
    'Sales Type', 'Student Name', 'Mobile Number', 'Email', 'Mother Toungue', 'Country', 'State/City/Emirate', 'School Name',
    'Grade', 'Syllabus ', 'Admission Date', 'Plan Type', 'Chapter Plan Details', 'Actual No of classes purchased',
    'No of classes paid for', 'Validity Period', 'Amount Paid (AED)', 'Payment Type', 'Payment Date', 'Payment Screenshot',
    'Expected Class Start Date (Token)', 'Tutor Name', 'Assigned', 'Added by', 'Added time', 'Remarks', 'Lead Source',
    'Unique ID', '', '', '', '', '', 'Phone last 7', 'grade number', '', 'Enroll BDE', 'Enroll Sale Value', 'Enroll Lead Code']
RECURRING_HEADER = [
    'Student Name', 'Sales Type', 'Unique ID', 'Mobile Number', 'Admission Date (Renewal/Token)', 'Plan Type (Renewal/Token)',
    'Chapter Plan Details (Renewal/Token)', 'Actual No of Classes Purchased (Token)', 'No. of Classes Paid For',
    'Validity Period', 'Amount Paid (AED)', 'Payment Type', 'Payment Date', 'Payment Screenshot', 'Lead Source (Token)',
    'Remarks', 'Added by ', 'Added time', *[''] * 16, 'bde', 'sale amount', 'lead']
FREE_C = ('Parent has paid in lumpsum, so we have given an additional 2-3 classes of revision in the end of the session '
          'for free.\nStudent will attend classes on Saturdays')
FREE_D = 'Student will attend classes on Mondays\nParent has paid amount in lump sum - so given free 2-3 classes of revision'
A, B, C, D_ = ('Legacy Student A', '971500000016'), ('Legacy Student B', '96890000051'), ('Legacy Student C', '97330000077'), \
    ('Legacy Student D', '96890000101')


def link(name):
    return f'https://example.slack.com/files/U000/{name}'


def enrollment(sales_type, student, code, admission, purchased, classes, amount, paid_on, shot, remarks='', value='0',
               added='', mobile=None, school='', state='', country='', email=''):
    return {'School Name': school, 'State/City/Emirate': state, 'Country': country, 'Email': email,
            'Sales Type': sales_type, 'Student Name': student[0], 'Mobile Number': mobile or student[1],
            'Admission Date': admission, 'Plan Type': 'Regular', 'Actual No of classes purchased': purchased,
            'No of classes paid for': classes, 'Amount Paid (AED)': amount, 'Payment Type': 'PG', 'Payment Date': paid_on,
            'Payment Screenshot': shot, 'Added time': added, 'Remarks': remarks, 'Unique ID': code, 'Enroll Sale Value': value}


def recurring(sales_type, student, code, classes, amount, paid_on, shot, added, purchased='', value='', remarks='', mobile=None):
    return {'Student Name': student[0], 'Sales Type': sales_type, 'Unique ID': code, 'Mobile Number': mobile or student[1],
            'Actual No of Classes Purchased (Token)': purchased, 'No. of Classes Paid For': classes,
            'Amount Paid (AED)': amount, 'Payment Type': 'PG', 'Payment Date': paid_on, 'Payment Screenshot': shot,
            'Remarks': remarks, 'Added time': added, 'sale amount': value}


ENROLLMENT_ROWS = [  # Rows 2-6 of the sheet; row 2 is another student's.
    enrollment('New', ('Someone Else', '971500000002'), 'EDP00002', '2026-01-02', '20', '20', '700', 'January 2, 2026', link('F000/x.jpeg')),
    enrollment('Token', A, 'EDP00016', '2026-01-29', '0', '0', '100', 'January 29, 2026', link('F001/a.jpeg'),
               added='Jan 29, 2026, 5:10:00 PM', school='Example English High School  Sharjah', state='Sharjah', country='UAE',
               email='parent.a@example.test'),
    enrollment('Token', B, 'EDP00051', '2026-03-19', '0', 'Token', '100', 'March 19, 2026', link('F002/b.jpeg'),
               remarks='Can start classes from April.\nTiming will be informed.', school='Example school muscat', state='Oman',
               country='Oman', email='parent.b@example.test'),
    enrollment('New', C, 'EDP00077', '2026-04-18', '43', '43', '1429', 'April 18, 2026', link('F003/c.jpeg'), FREE_C, '1505',
               school='The example new school', state='Bahrain', country='Bahrain'),
    enrollment('Token', D_, 'EDP00101', '2026-05-05', '79', 'NA', '100', 'May 5, 2026', link('F004/d.pdf'),
               'Parent will pay the lump sum (discounted amount) after the first class.', '2765', school='Example School OMAN',
               state='OMAN', country='Oman', email='parent.d@example.test'),
]
RECURRING_ROWS = [  # Rows 2-17 of the sheet; row 2 is another student's.
    recurring('EMI Payment', ('Someone Else', '971500000002'), 'EDP00002', '8', '280', '2026-02-02', link('F100/x.jpg'), 'Feb 2, 2026, 1:00:00 PM'),
    recurring('Token Balance Payment', A, 'EDP00016', '8', '180', '2026-03-04', link('F101/a.jpeg'), 'Mar 11, 2026, 12:55:54 PM', '72', '2520'),
    recurring('Token Balance Payment', B, 'EDP00051', '8', '180', '2026-04-14', link('F102/b.jpeg'), 'Apr 16, 2026, 11:44:10 AM', '85', '2975'),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-04-08', link('F103/a.jpg'), 'May 6, 2026, 5:36:49 PM'),
    recurring('Token Balance Payment', D_, 'EDP00101', '79', '2527', '2026-05-24', link('F104/d.pdf'), 'May 30, 2026, 7:07:06 PM',
              '79', '2765', FREE_D),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-05-08', link('F105/a.png'), 'Jun 6, 2026, 3:28:53 PM'),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-06-12', link('F106/a.jpg'), 'Jun 13, 2026, 4:18:05 PM',
              mobile='971500000017'),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-07-18', link('F107/a.jpg'), 'Jul 19, 2026, 4:10:17 PM'),
    recurring('EMI Payment', B, 'EDP00051', '8', '280', '2026-09-03', link('F108/b.jpg'), 'Sep 5, 2026, 11:58:48 PM'),
    recurring('EMI Payment', A, 'EDP00016', '8classes', '280', '2026-10-17', link('F109/a.jpg'), 'Oct 19, 2026, 3:18:43 PM'),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-11-07', link('F110/a.jpg'), 'Nov 9, 2026, 5:23:43 PM'),
    recurring('EMI Payment', B, 'EDP00051', '8', '280', '2026-11-12', link('F111/b.jpg'), 'Nov 13, 2026, 1:01:01 PM'),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-09-06', link('F112/a.jpg'), 'Nov 21, 2026, 6:13:22 PM'),
    recurring('EMI Payment', A, 'EDP00016', '8', '280', '2026-08-13', link('F113/a.jpg'), 'Nov 21, 2026, 6:17:06 PM'),
    recurring('EMI Payment', B, 'EDP00051', '8', '280', '2026-09-30', link('F114/b.jpg'), 'Nov 21, 2026, 9:16:39 PM'),
    recurring('EMI Payment', B, 'EDP00051', '8', '280', '2026-05-21', link('F115/b.jpg'), 'Nov 21, 2026, 9:24:18 PM'),
]
# code: [(date, role, amount, classes, sheet, row)] in the order paid.
LEDGER = {
    'EDP00016': [('2026-01-29', 'TOKEN', '100', '0', ENROLLMENT, 3), ('2026-03-04', 'INITIAL', '180', '8', RECURRING, 3),
                 ('2026-04-08', 'BALANCE', '280', '8', RECURRING, 5), ('2026-05-08', 'BALANCE', '280', '8', RECURRING, 7),
                 ('2026-06-12', 'BALANCE', '280', '8', RECURRING, 8), ('2026-07-18', 'BALANCE', '280', '8', RECURRING, 9),
                 ('2026-08-13', 'BALANCE', '280', '8', RECURRING, 15), ('2026-09-06', 'BALANCE', '280', '8', RECURRING, 14),
                 ('2026-10-17', 'BALANCE', '280', '8', RECURRING, 11), ('2026-11-07', 'BALANCE', '280', '8', RECURRING, 12)],
    'EDP00051': [('2026-03-19', 'TOKEN', '100', '0', ENROLLMENT, 4), ('2026-04-14', 'INITIAL', '180', '8', RECURRING, 4),
                 ('2026-05-21', 'BALANCE', '280', '8', RECURRING, 17), ('2026-09-03', 'BALANCE', '280', '8', RECURRING, 10),
                 ('2026-09-30', 'BALANCE', '280', '8', RECURRING, 16), ('2026-11-12', 'BALANCE', '280', '8', RECURRING, 13)],
    'EDP00077': [('2026-04-18', 'INITIAL', '1429', '43', ENROLLMENT, 5)],
    'EDP00101': [('2026-05-05', 'TOKEN', '100', '0', ENROLLMENT, 6), ('2026-05-24', 'INITIAL', '2527', '79', RECURRING, 6)],
}
NEWEST_TYPE = {'EDP00016': 'EMI Payment', 'EDP00051': 'EMI Payment', 'EDP00077': 'New', 'EDP00101': 'Token Balance Payment'}
TOTALS = {'EDP00016': ('2520', D(72), D(62)), 'EDP00051': ('1400', D(40), D(37)), 'EDP00077': ('1429', D(43), D(34)),
          'EDP00101': ('2627', D(79), D('61.5'))}


def codes(flags):
    return sorted(flag['code'] for flag in flags)


@override_settings(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only', STRIPE_LIVE_MODE=False,
                   LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])
class LegacyHistoryTests(QuoteTestCase, APITestCase):
    payment_setup = payment_helpers.InitialPaymentTests.setUp
    new_lead = payment_helpers.InitialPaymentTests.new_lead
    setUp = base.LegacyImportTests.setUp
    file = base.LegacyImportTests.file
    as_user = base.LegacyImportTests.as_user
    learn = base.LegacyImportTests.learn
    counts = base.LegacyImportTests.counts
    student = base.LegacyImportTests.student

    def sheet(self, header, rows, name):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, name)
        with open(path, 'w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for row in rows:
                writer.writerow([row.get(title.strip(), '') if title.strip() else '' for title in header])
        self.addCleanup(lambda: (os.unlink(path), os.rmdir(folder)))
        return path

    def sheets(self, enrollment_rows=ENROLLMENT_ROWS, recurring_rows=RECURRING_ROWS):
        return (self.sheet(ENROLLMENT_HEADER, enrollment_rows, 'Enrollment Data - enrollment data.csv'),
                self.sheet(RECURRING_HEADER, recurring_rows, 'Enrollment Data - Recuring sales.csv'))

    def read(self, enrollment_rows=ENROLLMENT_ROWS, recurring_rows=RECURRING_ROWS):
        first, second = self.sheets(enrollment_rows, recurring_rows)
        return [read_sheet(first, ENROLLMENT), read_sheet(second, RECURRING)]

    def command(self, records=COHORT, *args, sheets=None):
        first, second = sheets or self.sheets()
        out = StringIO()
        call_command('import_legacy_students', self.file(records), '--actor', self.admin.username,
                     '--enrollment-sheet', first, '--recurring-sheet', second, *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def problems(self, enrollment_rows=ENROLLMENT_ROWS, recurring_rows=RECURRING_ROWS, records=COHORT, corrections=None):
        with self.assertRaises(ImportRefused) as refused:
            run(records, self.admin, apply=True, sheets=self.read(enrollment_rows, recurring_rows), corrections=corrections)
        return '\n'.join(refused.exception.problems)

    def approved(self, enrollment_rows=ENROLLMENT_ROWS, recurring_rows=RECURRING_ROWS, pins=None, **sections):
        """(the two sheets as paths, an approved-corrections file for them, pinned to their SHA-256 unless ``pins`` says otherwise)."""
        paths = self.sheets(enrollment_rows, recurring_rows)
        shas = {os.path.basename(path): hashlib.sha256(open(path, 'rb').read()).hexdigest() for path in paths}
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', prefix='corrections-', delete=False)
        json.dump({'sheets': shas if pins is None else pins, **sections}, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return paths, handle.name

    def run_with(self, paths, corrections, records=COHORT, apply=True):
        return run(records, self.admin, apply=apply, sheets=[read_sheet(paths[0], ENROLLMENT), read_sheet(paths[1], RECURRING)],
                   corrections=load_corrections(corrections) if corrections else None)

    # --- the import ---------------------------------------------------------------

    def test_a_check_run_rehearses_the_history_and_keeps_nothing(self):
        before = self.counts()
        out = self.command()
        self.assertEqual(self.counts(), before)
        self.assertEqual(ImportedPaymentRecord.objects.count(), 0)
        self.assertIn('Check only: 4 student(s) would be created, 0 already imported. Nothing was written', out)
        self.assertIn('    2026-01-29  TOKEN    AED   100    0 classes  quota   0  enrollment sheet row 3, Token, PG', out)
        self.assertIn('    2026-11-07  BALANCE  AED   280    8 classes  quota  72  recurring sales sheet row 12, EMI Payment, PG', out)
        self.assertIn('    total: 10 payments, AED 2520, 72 classes credited; opening paid hours 0', out)
        self.assertIn('    total: 1 payment, AED 1429, 43 classes credited; opening paid hours 0', out)
        self.assertIn("        ! MOBILE_DIFFERS: The row's mobile number is 971500000017; the student's is +971500000016. The row "
                      'was matched by its EDP ID only.', out)
        self.assertIn('    ! PLAN_LARGER_THAN_PAID: The sheets record a plan of 85 classes; 40 are paid.', out)

    ENR, REC = 'Enrollment Data - enrollment data.csv', 'Enrollment Data - Recuring sales.csv'

    def test_a_student_with_only_the_token_and_no_paid_classes_is_imported_with_that_token(self):
        recurring_rows = [row for row in RECURRING_ROWS if row['Unique ID'] != 'EDP00016']
        token_only = {**COHORT[0], 'paid_classes': 0, 'attended_classes': 0, 'status': 'EXPIRED',
                      'status_reason': 'Imported from verified One-on-One legacy student data. Original status: Expired.'}
        sheets = self.sheets(ENROLLMENT_ROWS, recurring_rows)
        out = self.command([token_only], '--apply', sheets=sheets)
        self.assertIn('1 student(s) created, 0 already imported.', out)
        student = self.student('EDP00016')
        payment = Payment.objects.get(sale__student=student)
        self.assertEqual((Payment.objects.filter(sale__student=student).count(), payment.purpose, payment.amount, payment.classes,
                          payment.imported_record.payment_role, payment.imported_record.sheet_row),
                         (1, 'TOKEN', D(100), D(0), 'TOKEN', 3))
        self.assertEqual((student.total_class_quota, student.opening_balance.paid_hours, student.opening_balance.attended_hours,
                          student.status, PaymentClassCredit.objects.filter(payment=payment).count()), (D(0), D(0), D(0), 'EXPIRED', 0))
        self.assertEqual(student.opening_balance.details['payment_history'],
                         {'payments': 1, 'tuition_payments': 0, 'classes': '0', 'amount': '100', 'token_amount': '100'})
        self.assertEqual(additional_hours.reconciliation(student)['reconciles'], True)
        self.assertIn('0 student(s) created, 1 already imported.', self.command([token_only], '--apply', sheets=sheets))
        # Only when the file itself says nothing was paid: paid classes the sheets do not show, or no row at all, still refuse.
        text = self.problems(ENROLLMENT_ROWS, recurring_rows, [{**token_only, 'paid_classes': 8}, {**COHORT[0], 'student_code': 'EDP00200'}])
        self.assertIn('EDP00016: the sheets record no tuition payment that can be read.', text)
        self.assertIn('EDP00200: no row in either sheet has this Unique ID.', text)

    def test_a_mobile_of_another_known_country_is_kept_with_a_flag(self):
        self.command([COHORT[0], {**COHORT[1], 'mobile': '971500000051'}, *COHORT[2:]], '--apply')
        student = self.student('EDP00051')
        self.assertEqual(student.mobile_number, '+971500000051')
        flags = student.opening_balance.details['flags']
        self.assertIn(('MOBILE_COUNTRY_DIFFERS', 'The mobile number +971500000051 starts with +971; the student\'s country is Oman (+968). '
                                                 'It was imported as given.'), [(item['code'], item['detail']) for item in flags])
        self.assertNotIn('MOBILE_COUNTRY_DIFFERS', codes(self.student('EDP00016').opening_balance.details['flags']))

    def test_hours_attended_beyond_those_paid_keep_the_payments_as_they_are_and_are_flagged(self):
        over = {**COHORT[2], 'attended_classes': '45.5', 'attended_classes_unrounded': '45.4', 'attended_beyond_paid_hours': '2.5'}
        out = self.command([over], '--apply')
        self.assertIn('1 student(s) created, 0 already imported.', out)
        self.assertIn('attended beyond paid 2.5 h | attended 45.4 h in the source, rounded to 45.5 h', out)
        student = self.student('EDP00077')
        opening = student.opening_balance
        self.assertEqual((student.total_class_quota, opening.paid_hours, opening.attended_hours), (D(43), D(0), D('45.5')))
        # The one payment the sheets record, crediting its own classes; nothing charged or credited for the extra hours.
        self.assertEqual(Payment.objects.filter(sale__student=student).count(), 1)
        self.assertEqual(list(PaymentClassCredit.objects.filter(student=student).values_list('hours', flat=True)), [D(43)])
        self.assertFalse(student.additional_hours.exists())
        self.assertEqual((opening.details['attended_beyond_paid_hours'], opening.details['attended_classes_unrounded'],
                          opening.details['payment_history']['classes']), ('2.5', '45.4', '43'))
        flags = {item['code']: item['detail'] for item in opening.details['flags']}
        self.assertEqual(flags['ATTENDED_MORE_THAN_PAID'], '45.5 hours attended, 43.0 paid: 2.5 hours attended beyond the paid '
                                                           'quota. Nothing is charged or added for them here; add the hours '
                                                           'to charge as Additional Hours.')
        self.assertEqual(flags['ATTENDED_ROUNDED'], 'The source gives 45.4 hours attended; imported as 45.5, rounded to the '
                                                    'nearest half hour.')
        self.assertTrue(additional_hours.reconciliation(student)['reconciles'])
        stats = self.as_user(self.mentor).get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']
        self.assertEqual((stats['used_hours'], stats['remaining_hours']), (45.5, -2.5))
        again = self.counts()
        self.assertIn('0 student(s) created, 1 already imported.', self.command([over], '--apply'))
        self.assertEqual(self.counts(), again)

    def test_approved_corrections_read_the_sheet_as_approved_and_keep_it_as_it_is(self):
        enrollment_rows = [dict(row) for row in ENROLLMENT_ROWS]
        recurring_rows = [dict(row) for row in RECURRING_ROWS]
        enrollment_rows[3]['Unique ID'] = 'Niranjana EDP00077'                           # C's only row names no ID.
        recurring_rows[10]['No. of Classes Paid For'] = '> 8'                            # A: "> 8" reads no number.
        enrollment_rows.append(enrollment('New', A, 'EDP00016', '2026-02-01', '0', '0', '0', 'February 1, 2026',
                                          link('F300/a.jpg'), remarks='Duplicate Entry'))  # A: a row that is no payment (row 7).
        paths, file = self.approved(
            enrollment_rows, recurring_rows,
            cell_corrections=[{'file': self.ENR, 'row': 5, 'column': 'Unique ID', 'from': 'Niranjana EDP00077', 'to': 'EDP00077',
                               'reason': 'The ID cell holds the name too.'},
                              {'file': self.REC, 'row': 12, 'column': 'No. of Classes Paid For', 'from': '> 8', 'to': '8',
                               'reason': 'The amount (AED 280) is a standard 8-class payment.'}],
            excluded_rows=[{'file': self.ENR, 'row': 7, 'unique_id': 'EDP00016', 'reason': 'A zero-value duplicate entry.'}])
        # Without the approval the sheets are refused, each row for its own reason.
        text = self.problems(enrollment_rows, recurring_rows)
        for expected in ('EDP00077: no row in either sheet has this Unique ID.',
                         'EDP00016: recurring sales sheet row 12: the class count "> 8" cannot be read for a EMI Payment row.',
                         'EDP00016: enrollment sheet row 7: the amount "0" is not a valid AED amount: more than 0, '
                         'with at most 2 decimal places (fils).'):
            self.assertIn(expected, text)
        before = self.counts()
        rows = self.run_with(paths, file, apply=False)
        self.assertEqual((len(rows), self.counts()), (4, before))
        self.run_with(paths, file)
        self.assertEqual(dict(Payment.objects.filter(sale__student__student_code='EDP00016').values_list('payment_date', 'classes')
                              )[date(2026, 11, 7)], D(8))
        for code, count in (('EDP00016', 10), ('EDP00077', 1)):
            self.assertEqual(Payment.objects.filter(sale__student__student_code=code).count(), count)
        # The cells are kept exactly as the sheet has them; the corrections are flagged, with their reason and the file.
        record = ImportedPaymentRecord.objects.get(payment__sale__student__student_code='EDP00077')
        self.assertEqual((record.cells['Unique ID'], record.sheet_row), ('Niranjana EDP00077', 5))
        self.assertEqual([(item['code'], item['detail']) for item in record.flags if item['code'] == 'SOURCE_CORRECTED'],
                         [('SOURCE_CORRECTED', 'Approved correction, read as: Unique ID "Niranjana EDP00077" as "EDP00077" (The ID cell '
                                               'holds the name too.). The row is kept exactly as the sheet has it.')])
        record = ImportedPaymentRecord.objects.get(payment__sale__student__student_code='EDP00016', sheet_row=12)
        self.assertEqual((record.cells['No. of Classes Paid For'], record.payment.classes), ('> 8', D(8)))
        details = self.student('EDP00016').opening_balance.details
        self.assertEqual(details['corrections'], {'file': os.path.basename(file), 'sha256': hashlib.sha256(open(file, 'rb').read()).hexdigest()})
        left_out = [item for item in details['flags'] if item['code'] == 'SOURCE_ROW_EXCLUDED']
        self.assertEqual(len(left_out), 1)
        self.assertIn('enrollment sheet row 7 is not imported (A zero-value duplicate entry.)', left_out[0]['detail'])
        self.assertIn('remarks "Duplicate Entry"', left_out[0]['detail'])
        # The same files imported again create nothing twice.
        before = self.counts()
        self.assertEqual({row['status'] for row in self.run_with(paths, file)}, {'ALREADY_IMPORTED'})
        self.assertEqual(self.counts(), before)

    def test_two_rows_approved_as_separate_payments_are_two_payments_and_flagged_on_both(self):
        recurring_rows = [*RECURRING_ROWS, dict(RECURRING_ROWS[7], **{'Payment Screenshot': link('F200/a.jpg')})]   # A's 18 July twice.
        records = [{**COHORT[0], 'paid_classes': 80}, *COHORT[1:]]
        self.assertIn('EDP00016: recurring sales sheet row 9 and recurring sales sheet row 18 may be the same payment '
                      '(2026-07-18, AED 280, 8 classes).', self.problems(ENROLLMENT_ROWS, recurring_rows, records))
        pair = {'student_code': 'EDP00016', 'rows': [{'file': self.REC, 'row': 9}, {'file': self.REC, 'row': 18}],
                'reason': 'Two renewals paid on one day; the screenshots differ.'}
        paths, file = self.approved(ENROLLMENT_ROWS, recurring_rows, separate_payments=[pair])
        self.run_with(paths, file, records)
        student = self.student('EDP00016')
        self.assertEqual((student.total_class_quota, Payment.objects.filter(sale__student=student).count()), (D(80), 11))
        flagged = [record for record in ImportedPaymentRecord.objects.filter(payment__sale__student=student)
                   if 'APPROVED_SEPARATE_PAYMENT' in codes(record.flags)]
        self.assertEqual(sorted(record.sheet_row for record in flagged), [9, 18])
        self.assertIn('approved as a separate payment: Two renewals paid on one day; the screenshots differ.',
                      next(item['detail'] for item in flagged[0].flags if item['code'] == 'APPROVED_SEPARATE_PAYMENT'))
        # Alike in every way that identifies a payment (the same screenshot too), they cannot be two.
        same = [*RECURRING_ROWS, dict(RECURRING_ROWS[7])]
        paths, file = self.approved(ENROLLMENT_ROWS, same, separate_payments=[pair])
        with self.assertRaises(ImportRefused) as refused:
            self.run_with(paths, file, records)
        self.assertIn('are approved as separate payments, but nothing tells them apart', '\n'.join(refused.exception.problems))

    def test_a_correction_that_no_longer_matches_its_sheet_refuses_the_whole_import(self):
        fix = {'file': self.ENR, 'row': 5, 'column': 'Unique ID', 'from': 'EDP00077', 'to': 'EDP00077', 'reason': 'Test.'}
        pair = {'student_code': 'EDP00016', 'rows': [{'file': self.REC, 'row': 9}, {'file': self.REC, 'row': 10}], 'reason': 'Test.'}

        def refused(sections, pins=None):
            paths, file = self.approved(**{'pins': pins, **sections})
            with self.assertRaises((ImportRefused, HistoryRefused)) as caught:
                self.run_with(paths, file)
            return '\n'.join(caught.exception.problems)
        self.assertEqual(Student.objects.count(), 0)
        text = refused({'cell_corrections': [{**fix, 'from': 'EDP00099'}]})
        self.assertIn('Enrollment Data - enrollment data.csv row 5: Unique ID reads "EDP00077", not "EDP00099"; the correction was '
                      'approved for the cell as it was.', text)
        self.assertIn('row 400 does not exist.', refused({'cell_corrections': [{**fix, 'row': 400}]}))
        self.assertIn('the sheet has no column "Nope".', refused({'cell_corrections': [{**fix, 'column': 'Nope'}]}))
        self.assertIn('its Unique ID reads "EDP00077", not "EDP00016".',
                      refused({'excluded_rows': [{'file': self.ENR, 'row': 5, 'unique_id': 'EDP00016', 'reason': 'Test.'}]}))
        self.assertIn('names the sheet "Other.csv", which is not one of the sheets given',
                      refused({'cell_corrections': [{**fix, 'file': 'Other.csv'}]}, pins={'Other.csv': 'a' * 64}))
        self.assertIn(f'were written for the file with SHA-256 {"b" * 64}; the file given has',
                      refused({'cell_corrections': [fix]}, pins={self.ENR: 'b' * 64}))
        self.assertIn('the approval no longer applies', refused({'separate_payments': [pair]}))
        self.assertEqual((Student.objects.count(), Payment.objects.count(), ImportedPaymentRecord.objects.count()), (0, 0, 0))
        # A file that is not in the agreed shape is refused before the sheets are looked at.
        for bad, message in (({'surprise': []}, 'unknown section "surprise"'),
                             ({'cell_corrections': [{**fix, 'reason': ' '}]}, 'reason missing or of the wrong kind'),
                             ({'cell_corrections': [{**{k: v for k, v in fix.items() if k != 'to'}}]}, 'must have exactly'),
                             ({'separate_payments': [{**pair, 'rows': [pair['rows'][0]]}]}, 'needs a student_code such as EDP00048 and two different rows'),
                             ({'excluded_rows': 'row 5'}, '"excluded_rows" must be a list')):
            paths, file = self.approved(**bad)
            with self.assertRaises(HistoryRefused) as caught:
                load_corrections(file)
            self.assertIn(message, '\n'.join(caught.exception.problems))

    def test_the_command_takes_the_corrections_with_both_sheets_only(self):
        recurring_rows = [*RECURRING_ROWS, dict(RECURRING_ROWS[7], **{'Payment Screenshot': link('F200/a.jpg')})]
        pair = {'student_code': 'EDP00016', 'rows': [{'file': self.REC, 'row': 9}, {'file': self.REC, 'row': 18}], 'reason': 'Test.'}
        paths, file = self.approved(ENROLLMENT_ROWS, recurring_rows, separate_payments=[pair])
        out = StringIO()
        call_command('import_legacy_students', self.file([{**COHORT[0], 'paid_classes': 80}]), '--actor', self.admin.username,
                     '--enrollment-sheet', paths[0], '--recurring-sheet', paths[1], '--corrections', file, '--apply', stdout=out, stderr=StringIO())
        self.assertIn('1 student(s) created, 0 already imported.', out.getvalue())
        self.assertIn('! APPROVED_SEPARATE_PAYMENT: The same date, amount and classes as recurring sales sheet row 18', out.getvalue())
        with self.assertRaisesMessage(CommandError, '--corrections fixes the sheets: give both --enrollment-sheet and --recurring-sheet with it.'):
            call_command('import_legacy_students', self.file(COHORT), '--actor', self.admin.username, '--without-payment-history',
                         '--corrections', file, stdout=StringIO(), stderr=StringIO())

    def test_each_payment_is_imported_as_it_happened_and_credits_its_classes_once(self):
        before = self.counts()
        self.command(COHORT, '--apply')
        after = self.counts()
        added = {name: after[name] - before[name] for name in after}
        self.assertEqual(added, {'User': 4, 'Student': 4, 'StudentOpeningBalance': 4, 'StudentAccount': 4, 'Invitation': 4,
                                 'ActivityLog': 22, 'Guardian': 0, 'StudentGuardian': 0, 'Quote': 0, 'Sale': 4, 'Purchase': 0,
                                 'Payment': 19, 'PaymentClassCredit': 16, 'StripeCustomer': 0, 'Session': 0})
        for code, ledger in LEDGER.items():
            amount, paid, attended = TOTALS[code]
            with self.subTest(code=code):
                student = self.student(code)
                self.assertEqual((student.total_class_quota, student.opening_balance.paid_hours,
                                  student.opening_balance.attended_hours), (paid, D(0), attended))
                sale = Sale.objects.get(student=student)
                self.assertEqual((sale.kind, sale.account_id, sale.enquiry_id, sale.original_bde_id, sale.enrolled_at),
                                 ('HISTORICAL', student.account.pk, None, None, None))
                rows = list(Payment.objects.filter(sale=sale).select_related('imported_record').order_by('created_at'))
                self.assertEqual([(str(row.payment_date), row.imported_record.payment_role, plain(row.amount), f'{row.classes:f}'.rstrip('0').rstrip('.'),
                                   row.imported_record.source, row.imported_record.sheet_row) for row in rows], ledger)
                for row in rows:
                    record = row.imported_record
                    self.assertEqual((row.method, row.status, row.received_confirmed, row.purchase_id, row.proof.name or '',
                                      row.transaction_reference, row.stripe_payment_intent, row.stripe_checkout_id,
                                      row.stripe_charge_id, row.payment_url, row.payer_details, row.recorded_by_id),
                                     ('IMPORTED', 'SUCCEEDED', True, None, '', '', None, None, '', '', {}, self.admin.pk))
                    self.assertEqual((record.original_payment_type, record.imported_by_id, len(record.source_sha256)), ('PG', self.admin.pk, 64))
                    self.assertTrue(record.evidence_url.startswith('https://example.slack.com/files/'))
                    self.assertEqual(record.cells['Unique ID'], code)
                    credit = PaymentClassCredit.objects.filter(payment=row).first()
                    if row.purpose == 'TOKEN':
                        self.assertIsNone(credit)  # Money only: a token credits no classes.
                    else:
                        self.assertEqual((credit.source, credit.hours, credit.student_id), ('IMPORTED', row.classes, student.pk))
                self.assertEqual(sum((row.amount for row in rows), D(0)), D(amount))
                self.assertEqual(additional_hours.reconciliation(student)['reconciles'], True)
        # Every cell is kept as read, a multi-line remark included, and the sheet's row numbers count records.
        record = ImportedPaymentRecord.objects.get(payment__payment_date=date(2026, 4, 18))
        self.assertEqual((record.sheet_row, record.cells['Remarks'], record.cells['Enroll Sale Value'], record.cells['column 29']),
                         (5, FREE_C, '1505', ''))
        self.assertEqual(record.source_file, 'Enrollment Data - enrollment data.csv')
        self.assertEqual(sorted(ActivityLog.objects.filter(entity_id=str(self.student('EDP00051').pk)).values_list('action', flat=True)),
                         ['student.opening_balance_recorded', 'student.payment_history_imported', 'student.reassign_mentor',
                          'student.reassign_tutor'])

    def test_finance_lists_the_imported_payments_and_learn_the_same_quota(self):
        self.command(COHORT, '--apply')
        mentor = self.as_user(self.mentor)
        for code, ledger in LEDGER.items():
            amount, paid, attended = TOTALS[code]
            with self.subTest(code=code):
                student = self.student(code)
                finance = mentor.get(f'/api/sales/students/{student.pk}/finance/').json()
                summary = finance['summary']
                self.assertEqual((summary['purchased_classes'], summary['paid_classes'], summary['pending_classes'],
                                  summary['class_quota'], summary['total_amount'], summary['paid_amount'],
                                  summary['pending_amount'], summary['classes_not_credited']),
                                 (str(paid), str(paid), '0', str(paid), amount, amount, '0', '0'))
                self.assertEqual((finance['purchases'], finance['can_add'], finance['opening_balance']),
                                 ([], True, {'paid_hours': '0', 'attended_hours': plain(attended)}))
                # Read-only, beside the purchases (never one of them): what was paid, when, and the sale to filter the history by.
                self.assertEqual(finance['imported_history'], {
                    'sale_id': str(Sale.objects.get(student=student).pk), 'payments': len(ledger),
                    'tuition_payments': sum(1 for item in ledger if item[1] != 'TOKEN'), 'classes': str(paid), 'amount': amount,
                    'token_amount': '100' if any(item[1] == 'TOKEN' for item in ledger) else '0',
                    'first_payment_date': min(item[0] for item in ledger), 'last_payment_date': max(item[0] for item in ledger)})
                only = mentor.get(f'/api/sales/students/{student.pk}/payments/', {'sale': finance['imported_history']['sale_id']}).json()
                self.assertEqual(only['count'], len(ledger))
                history = mentor.get(f'/api/sales/students/{student.pk}/payments/', {'page_size': 50}).json()
                self.assertEqual(history['count'], len(ledger))
                newest = history['results'][0]
                self.assertEqual((newest['payment_date'], newest['payment_type'], newest['purchase_kind'], newest['purchase_reference'],
                                  newest['method'], newest['method_label'], newest['collection_source'], newest['classes_credited'],
                                  newest['proof_url'], newest['transaction_reference']),
                                 (max(item[0] for item in ledger), ledger[-1][1], 'HISTORICAL', f'Imported history · {NEWEST_TYPE[code]}',
                                  'IMPORTED', 'Imported record · PG', 'IMPORTED', True, None, ''))
                self.assertEqual(sorted(newest['imported']), ['evidence_url', 'flags', 'original_payment_type', 'sales_type',
                                                              'sheet_row', 'source', 'source_file'])
                self.assertEqual(newest['imported']['sales_type'], NEWEST_TYPE[code])
                self.assertEqual([row['payment_date'] for row in history['results']], sorted((item[0] for item in ledger), reverse=True))
                stats = mentor.get(f'/api/students/{student.pk}/profile/').json()['stats']['quota']
                self.assertEqual((D(str(stats['purchased'])), stats['used_hours'], stats['remaining_hours']),
                                 (paid, float(attended), float(paid - attended)))
                learn = self.learn(student)
                self.assertEqual(D(learn.get('/api/auth/me/').json()['student_profile']['total_class_quota']), paid)
                dashboard = learn.get('/api/student/dashboard/').json()
                self.assertEqual((dashboard['attended_count'], dashboard['historical_attended_hours'], 'attended_sessions' in dashboard),
                                 (0, float(attended), False))
        # The sales dashboard counts what Eduport Plus sold and collected: none of the imported history.
        board = self.as_user(self.admin).get('/api/sales/dashboard/', {'from': '2026-01-01', 'to': timezone.localdate().isoformat()}).json()
        self.assertEqual((board['summary']['payments'], board['summary']['collected'], board['summary']['sales_count'],
                          board['recent_payments']), (0, '0', 0, []))

    def test_what_the_sheets_say_beyond_the_payments_is_flagged_not_guessed(self):
        self.command(COHORT, '--apply')
        flags = {code: codes(self.student(code).opening_balance.details['flags']) for code in LEDGER}
        self.assertEqual(flags, {
            'EDP00016': ['CLASSES_WRITTEN_AS_TEXT', 'MOBILE_DIFFERS', 'RECORDED_LATE', 'RECORDED_LATE'],
            'EDP00051': ['PLAN_LARGER_THAN_PAID', 'RECORDED_LATE', 'RECORDED_LATE', 'TOKEN_CLASS_CELL'],
            'EDP00077': ['FREE_CLASSES_MENTIONED', 'PAID_LESS_THAN_SALE_VALUE'],
            'EDP00101': ['FREE_CLASSES_MENTIONED', 'PAID_LESS_THAN_SALE_VALUE', 'TOKEN_CLASS_CELL']})
        mobile = next(item for item in self.student('EDP00016').opening_balance.details['flags'] if item['code'] == 'MOBILE_DIFFERS')
        self.assertEqual(mobile['detail'], "recurring sales sheet row 8 (2026-06-12, AED 280): The row's mobile number is 971500000017; "
                                           "the student's is +971500000016. The row was matched by its EDP ID only.")
        free = next(item for item in self.student('EDP00077').opening_balance.details['flags'] if item['code'] == 'FREE_CLASSES_MENTIONED')
        self.assertIn('2-3 classes of revision in the end of the session for free. Student will attend classes on Saturdays', free['detail'])
        details = self.student('EDP00051').opening_balance.details
        self.assertEqual((details['plan']['classes_purchased'], details['plan']['sale_value'], details['plan']['paid_classes'],
                          details['plan']['paid_amount']), ('85', '2975', '40', '1400'))
        self.assertIn('The other 45 are not recorded as owed', details['flags'][0]['detail'])
        self.assertEqual(details['payment_history'], {'payments': 6, 'tuition_payments': 5, 'classes': '40', 'amount': '1400',
                                                      'token_amount': '100'})
        self.assertEqual([sheet['file'] for sheet in details['sheets']],
                         ['Enrollment Data - enrollment data.csv', 'Enrollment Data - Recuring sales.csv'])
        per_payment = {(str(record.payment.payment_date), record.payment.sale.student.student_code): codes(record.flags)
                       for record in ImportedPaymentRecord.objects.select_related('payment__sale__student') if record.flags}
        self.assertEqual(per_payment, {
            ('2026-06-12', 'EDP00016'): ['MOBILE_DIFFERS'], ('2026-10-17', 'EDP00016'): ['CLASSES_WRITTEN_AS_TEXT'],
            ('2026-09-06', 'EDP00016'): ['RECORDED_LATE'], ('2026-08-13', 'EDP00016'): ['RECORDED_LATE'],
            ('2026-03-19', 'EDP00051'): ['TOKEN_CLASS_CELL'], ('2026-09-30', 'EDP00051'): ['RECORDED_LATE'],
            ('2026-05-21', 'EDP00051'): ['RECORDED_LATE'], ('2026-04-18', 'EDP00077'): ['FREE_CLASSES_MENTIONED'],
            ('2026-05-05', 'EDP00101'): ['TOKEN_CLASS_CELL'], ('2026-05-24', 'EDP00101'): ['FREE_CLASSES_MENTIONED']})
        # Each remark promising free classes is kept, word for word, as a staff note -- never as quota.
        notes = {code: list(StudentNote.objects.filter(student__student_code=code).values_list('body', flat=True)) for code in LEDGER}
        self.assertEqual({code: len(bodies) for code, bodies in notes.items()},
                         {'EDP00016': 0, 'EDP00051': 0, 'EDP00077': 1, 'EDP00101': 1})
        self.assertTrue(notes['EDP00077'][0].startswith('Imported remark from the enrollment sheet, row 5 (payment of 2026-04-18, '
                                                        'AED 1429):\n\n' + FREE_C + '\n\n'))
        self.assertTrue(notes['EDP00101'][0].startswith('Imported remark from the recurring sales sheet, row 6 (payment of '
                                                        '2026-05-24, AED 2527):\n\n' + FREE_D + '\n\n'))
        self.assertIn('not part of the class quota', notes['EDP00101'][0])
        note = StudentNote.objects.get(student__student_code='EDP00077')
        self.assertEqual((note.author_id, note.author_role), (self.admin.pk, self.admin.role))
        # Free classes promised in a remark are not paid classes: the quota is the paid classes only.
        self.assertEqual((self.student('EDP00077').total_class_quota, self.student('EDP00101').total_class_quota), (D(43), D(79)))

    def test_school_and_a_genuine_state_come_from_the_sheet_and_the_email_never_does(self):
        guardians = (Guardian.objects.count(), StudentGuardian.objects.count())
        self.command(COHORT, '--apply')
        profiles = {code: (self.student(code).school_name, self.student(code).state, bool(self.student(code).profile.email))
                    for code in LEDGER}
        self.assertEqual(profiles, {
            'EDP00016': ('Example English High School Sharjah', 'Sharjah', False),
            # "Oman", "Bahrain" and "OMAN" only repeat the country: no state.
            'EDP00051': ('Example school muscat', None, False),
            'EDP00077': ('The example new school', None, False),
            'EDP00101': ('Example School OMAN', None, False)})
        details = self.student('EDP00051').opening_balance.details
        self.assertEqual((details['profile']['school_name_from'], details['profile']['notes']), ('enrollment sheet row 4', [
            'State not imported: enrollment sheet row 4 gives "Oman", which repeats the country.',
            "Email not imported: the enrollment sheet gives one, but whether it is the student's or a parent's is not "
            'confirmed. No login email or guardian was created from it.']))
        self.assertNotIn('parent.b@example.test', json.dumps(details))  # The address stays only in the source row's cells.
        self.assertEqual(self.student('EDP00077').opening_balance.details['profile']['notes'],
                         ['State not imported: enrollment sheet row 5 gives "Bahrain", which repeats the country.'])
        self.assertEqual((Guardian.objects.count(), StudentGuardian.objects.count()), guardians)
        # Two different values in one student's rows are never chosen between; one value given twice is kept.
        cells = lambda school, state: {'School Name': school, 'State/City/Emirate': state, 'Country': 'Oman', 'Email': ''}
        profile = _profile([(2, cells('School One', 'Muscat')), (3, cells('School Two', 'Muscat'))], SimpleNamespace(country='Oman'))
        self.assertEqual((profile['school_name'], profile['state'], profile['notes']), ('', 'Muscat', [
            'School not imported: the enrollment sheet gives more than one (School One, School Two).']))

    def test_a_repeated_run_creates_nothing_twice(self):
        sheets = self.sheets()
        self.command(COHORT, '--apply', sheets=sheets)
        before = self.counts()
        records = ImportedPaymentRecord.objects.count()
        notes = StudentNote.objects.count()
        out = self.command(COHORT, '--apply', sheets=sheets)
        self.assertIn('0 student(s) created, 4 already imported.', out)
        self.assertEqual((self.counts(), ImportedPaymentRecord.objects.count(), StudentNote.objects.count()), (before, records, notes))
        # The same payments re-exported in another order, with other students' rows added, are still the same payments.
        reordered = self.sheets(list(reversed(ENROLLMENT_ROWS)), [RECURRING_ROWS[0], *reversed(RECURRING_ROWS[1:])])
        self.assertIn('4 already imported.', self.command(COHORT, '--apply', sheets=reordered))
        self.assertEqual((self.counts(), self.student('EDP00016').total_class_quota), (before, D(72)))

    def test_a_student_is_never_topped_up_or_given_its_classes_twice(self):
        # Prefilled before without the sheets: importing the payments now would count the paid hours twice.
        base.LegacyImportTests.command(self, COHORT[:1], '--apply')
        text = self.problems(records=COHORT[:1])
        self.assertIn('EDP00016: was prefilled without its payment history (72.0 paid hours in its opening balance). '
                      'Importing the payments now would count those classes twice. Nothing is changed for it.', text)
        self.assertEqual((self.student('EDP00016').total_class_quota, Payment.objects.count()), (D(72), 0))
        # Prefilled with the sheets: a row whose details changed since is reported, never imported beside the original.
        self.command(COHORT[1:], '--apply')
        changed = [dict(row, **{'Payment Screenshot': link('F999/b.jpg')}) if row['Payment Date'] == '2026-09-03' else row
                   for row in RECURRING_ROWS]
        text = self.problems(recurring_rows=changed, records=COHORT[1:2])
        self.assertIn('EDP00051: its imported payments differ from the sheets; imported but no longer in the sheets: '
                      'EDP00051|RECURRING_SHEET|2026-09-03|280|8|', text)
        self.assertIn('A payment made since the import is recorded in Eduport Plus, not imported. Nothing is changed for it.', text)
        # And checked without the sheets, it is not mistaken for a student prefilled without them.
        with self.assertRaises(ImportRefused) as refused:
            run(COHORT[1:2], self.admin)
        self.assertIn('was prefilled with its payment history; check it with the same enrollment and recurring sales sheets',
                      refused.exception.problems[0])
        self.assertEqual(self.student('EDP00051').total_class_quota, D(40))

    def test_unreadable_or_ambiguous_rows_refuse_the_whole_import(self):
        enrollment_rows = [dict(row) for row in ENROLLMENT_ROWS]
        recurring_rows = [dict(row) for row in RECURRING_ROWS]
        enrollment_rows[1]['Amount Paid (AED)'] = '50'                     # A's token: not AED 100.
        enrollment_rows[3]['No of classes paid for'] = 'forty-three'       # C: unreadable classes.
        recurring_rows[1]['Payment Date'] = '04/03/2026'                   # A: 4 March or 3 April? Refused, never guessed.
        recurring_rows[2]['Sales Type'] = 'Refund'                         # B: unknown type.
        recurring_rows[3]['Amount Paid (AED)'] = '280.505'                 # A: finer than the fils.
        recurring_rows[4]['Payment Screenshot'] = 'see WhatsApp'           # D: not a link.
        recurring_rows[6]['Payment Date'] = (timezone.localdate() + timedelta(days=400)).isoformat()
        text = self.problems(enrollment_rows, recurring_rows)
        for expected in ('EDP00016: enrollment sheet row 3: a token is AED 100; this row says AED 50.',
                         'EDP00077: enrollment sheet row 5: the class count "forty-three" cannot be read for a New row.',
                         'EDP00016: recurring sales sheet row 3: the payment date "04/03/2026" cannot be read.',
                         'EDP00051: recurring sales sheet row 4: the sales type "Refund" is not one this import knows',
                         'EDP00016: recurring sales sheet row 5: the amount "280.505" is not a valid AED amount: more than 0, '
                         'with at most 2 decimal places (fils).',
                         'EDP00101: recurring sales sheet row 6: the payment screenshot "see WhatsApp" is not a link.',
                         'EDP00016: recurring sales sheet row 8: the payment date', 'is in the future.'):
            self.assertIn(expected, text)
        # Rows that may be one payment twice, a second token, a student the sheets do not know, totals that disagree.
        twice = [*RECURRING_ROWS, dict(RECURRING_ROWS[7], **{'Payment Screenshot': link('F200/a.jpg')}),
                 dict(RECURRING_ROWS[8], **{'Payment Date': '2026-09-04'})]
        text = self.problems(recurring_rows=twice)
        self.assertIn('EDP00016: recurring sales sheet row 9 and recurring sales sheet row 18 may be the same payment '
                      '(2026-07-18, AED 280, 8 classes).', text)
        self.assertIn('EDP00051: recurring sales sheet row 10 has the same payment screenshot as recurring sales sheet row 19 '
                      '(Unique ID EDP00051); which row it belongs to cannot be told.', text)
        # A screenshot on another student's row is refused too, whoever that student is.
        borrowed = [dict(RECURRING_ROWS[0], **{'Payment Screenshot': RECURRING_ROWS[3]['Payment Screenshot']}), *RECURRING_ROWS[1:]]
        self.assertIn('EDP00016: recurring sales sheet row 5 has the same payment screenshot as recurring sales sheet row 2 '
                      '(Unique ID EDP00002); which row it belongs to cannot be told.', self.problems(recurring_rows=borrowed))
        tokens = [*ENROLLMENT_ROWS, dict(ENROLLMENT_ROWS[1], **{'Payment Date': 'February 1, 2026', 'Payment Screenshot': link('F201/a.jpg')})]
        self.assertIn('EDP00016: 2 token rows (enrollment sheet row 3, enrollment sheet row 7); a student pays one token.',
                      self.problems(enrollment_rows=tokens))
        unknown = [*COHORT, {**COHORT[0], 'student_code': 'EDP00200'}]
        self.assertIn('EDP00200: no row in either sheet has this Unique ID.', self.problems(records=unknown))
        self.assertIn('EDP00051: the sheets record 40 paid classes; the import file says 41. They must agree.',
                      self.problems(records=[COHORT[0], {**COHORT[1], 'paid_classes': 41}, *COHORT[2:]]))
        self.assertEqual((Student.objects.count(), Payment.objects.count(), ImportedPaymentRecord.objects.count()), (0, 0, 0))

    def test_the_wrong_files_are_refused_before_anything_is_read(self):
        first, second = self.sheets()
        with self.assertRaises(HistoryRefused) as refused:
            read_sheet(second, ENROLLMENT)
        self.assertIn('Enrollment Data - Recuring sales.csv: is not the enrollment sheet; it has no column', refused.exception.problems[0])
        with self.assertRaises(HistoryRefused) as refused:
            histories([], [read_sheet(first, ENROLLMENT), read_sheet(first, ENROLLMENT)])
        self.assertEqual(refused.exception.problems, ['The enrollment and recurring sales sheets are the same file.'])
        cut = self.sheet(RECURRING_HEADER, RECURRING_ROWS, 'cut.csv')
        with open(cut) as handle:
            lines = handle.read().splitlines()
        with open(cut, 'w') as handle:
            handle.write('\n'.join(lines[:3] + [lines[3].rsplit(',', 5)[0]] + lines[4:]) + '\n')
        with self.assertRaises(HistoryRefused) as refused:
            read_sheet(cut, RECURRING)
        self.assertEqual(refused.exception.problems, ["cut.csv: 1 row(s) do not have the header's 37 cells (row 4); the file may be cut "
                                                      'or badly exported.'])
        twice = self.sheet([*ENROLLMENT_HEADER[:-1], 'Amount Paid (AED)'], ENROLLMENT_ROWS, 'twice.csv')
        with self.assertRaises(HistoryRefused) as refused:
            read_sheet(twice, ENROLLMENT)
        self.assertEqual(refused.exception.problems, ['twice.csv: the column Amount Paid (AED) appears more than once; which one holds '
                                                      'the payments cannot be told.'])
        flags = {'enrollment': ('--enrollment-sheet', first), 'recurring': ('--recurring-sheet', second)}
        for args, message in (([*flags['enrollment']], 'Give both --enrollment-sheet and --recurring-sheet, each with a file.'),
                              (['--enrollment-sheet', '', '--recurring-sheet', ''], 'Give both --enrollment-sheet and --recurring-sheet, each with a file.'),
                              ([], 'Give both --enrollment-sheet and --recurring-sheet to import the payment history, or --without-payment-history'),
                              ([*flags['enrollment'], *flags['recurring'], '--without-payment-history'], 'Give the two sheets or --without-payment-history, not both.')):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, message):
                call_command('import_legacy_students', self.file(COHORT), '--actor', self.admin.username, *args, '--apply',
                             stdout=StringIO(), stderr=StringIO())
        self.assertEqual(Student.objects.count(), 0)

    def test_a_line_break_character_inside_an_unquoted_cell_keeps_its_row_whole(self):
        # U+2028 (a phone's line separator) is no record end in a CSV file: the token keeps its row and every row its number.
        rows = [dict(row) for row in ENROLLMENT_ROWS]
        rows[1]['Remarks'] = 'Parent will pay\u2028after the first class'
        self.command(COHORT, '--apply', sheets=self.sheets(enrollment_rows=rows))
        token = ImportedPaymentRecord.objects.get(payment__sale__student__student_code='EDP00016', payment__purpose='TOKEN')
        self.assertEqual((token.sheet_row, token.cells['Remarks'], token.cells['Unique ID']),
                         (3, 'Parent will pay\u2028after the first class', 'EDP00016'))
        self.assertEqual(ImportedPaymentRecord.objects.get(payment__sale__student__student_code='EDP00077').sheet_row, 5)
        self.assertEqual(Payment.objects.filter(sale__student__student_code='EDP00016').count(), 10)

    # --- the database keeps imported history apart and unchanged -----------------------------

    def test_the_database_keeps_imported_payments_on_their_history_and_unchanged(self):
        self.command(COHORT, '--apply')
        student = self.student('EDP00077')
        sale = Sale.objects.get(student=student)
        payment = Payment.objects.get(sale=sale)
        record = payment.imported_record

        def refused(**fields):
            values = {'sale': sale, 'purpose': 'TUITION', 'method': 'IMPORTED', 'collection_mode': 'FULL', 'amount': D(10),
                      'classes': D(1), 'status': 'SUCCEEDED', 'received_confirmed': True, 'verified_at': timezone.now(),
                      'recorded_by': self.admin, **fields}
            with self.assertRaises(DatabaseError), transaction.atomic():
                key = uuid.uuid4()
                Payment.objects.create(id=key, request_id=key, **values)
                with connection.cursor() as cursor:
                    cursor.execute('SET CONSTRAINTS sales_imported_payment_has_record IMMEDIATE')
        refused()                                               # No source record by the end of its transaction.
        refused(status='PENDING', verified_at=None)             # Imported payments are received payments.
        refused(received_confirmed=False)
        refused(payment_url='https://pay.example/x')            # No provider record, link or receipt file.
        refused(stripe_charge_id='ch_1')
        refused(proof='sales/payments/x.png')
        refused(transaction_reference='UTR-123')                # Nothing the sheet does not say.
        refused(payer_details={'name': 'Someone'})
        refused(failure_message='Declined')
        refused(method='TRANSFER', proof='sales/payments/x.png', purpose='TOKEN', amount=D(100), classes=D(0), status='PENDING',
                verified_at=None)                               # A history holds imported payments only.
        with self.assertRaises(DatabaseError), transaction.atomic():
            Payment.objects.filter(pk=payment.pk).update(amount=D(1430))
        with self.assertRaises(DatabaseError), transaction.atomic():
            Payment.objects.filter(pk=payment.pk).update(payer_details={'card_last4': '4242'})
        with self.assertRaises(DatabaseError), transaction.atomic():
            ImportedPaymentRecord.objects.filter(pk=record.pk).update(flags=[])
        with self.assertRaises(DatabaseError), transaction.atomic():
            ImportedPaymentRecord.objects.filter(pk=record.pk).delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            PaymentClassCredit.objects.filter(payment=payment).delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sale.objects.create(account=student.account, created_by=self.admin, kind='HISTORICAL', student=student)
        self.assertEqual(self.student('EDP00077').total_class_quota, D(43))

    def test_imported_history_cannot_be_collected_on_or_recorded_through_the_api(self):
        self.command(COHORT, '--apply')
        student = self.student('EDP00101')
        sale = Sale.objects.get(student=student)
        admin = self.as_user(self.admin)
        receipt = {'request_id': str(uuid.uuid4()), 'method': 'TRANSFER', 'classes': '1', 'amount': '35', 'received_confirmed': True,
                   'transaction_reference': 'UTR-1', 'proof': SimpleUploadedFile('receipt.png', base.PNG, content_type='image/png')}
        collected = admin.post(f'/api/sales/purchases/{sale.pk}/payments/', receipt, format='multipart')
        self.assertEqual((collected.status_code, collected.json()['error']), (404, 'NOT_FOUND'))
        self.assertEqual(admin.get(f'/api/sales/purchases/{sale.pk}/').status_code, 404)
        imported = admin.post(f'/api/sales/purchases/{sale.pk}/payments/', {
            **receipt, 'request_id': str(uuid.uuid4()), 'method': 'IMPORTED',
            'proof': SimpleUploadedFile('receipt.png', base.PNG, content_type='image/png')}, format='multipart')
        self.assertEqual((imported.status_code, imported.json()['error'], imported.json()['fields']['method']),
                         (400, 'VALIDATION_ERROR', ['"IMPORTED" is not a valid choice.']))
        self.assertEqual(Payment.objects.filter(sale=sale).count(), 2)

    # --- afterwards: the same workflow as every student ------------------------------------

    def test_a_new_purchase_after_the_history_credits_on_top_of_it(self):
        self.command(COHORT[:1], '--apply')
        student = self.student('EDP00016')
        mentor = self.as_user(self.mentor)
        # Before any purchase, additional hours go against the imported history (sales.additional_hours.legacy_history).
        before = additional_hours.eligibility(student)
        self.assertEqual(([plan['kind'] for plan in before['plans']], before['problems']), (['HISTORICAL'], []))
        created = mentor.post(f'/api/sales/students/{student.pk}/purchases/', {
            'syllabus': str(self.bridge.pk), 'revision': 1, 'plan_type': 'BRIDGE_COURSE', 'collection_mode': 'FULL',
            'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(created.status_code, 201, created.content)
        sale_id = created.json()['sale']['id']
        paid = mentor.post(f'/api/sales/purchases/{sale_id}/payments/', {
            'request_id': str(uuid.uuid4()), 'method': 'TRANSFER', 'classes': '10', 'amount': '500', 'received_confirmed': True,
            'transaction_reference': 'UTR-LEGACY', 'proof': SimpleUploadedFile('receipt.png', base.PNG, content_type='image/png')},
            format='multipart')
        self.assertEqual(paid.status_code, 201, paid.content)
        student = Student.objects.get(pk=student.pk)
        self.assertEqual(student.total_class_quota, D(82))
        self.assertEqual(sorted(PaymentClassCredit.objects.filter(student=student).values_list('source', flat=True)),
                         ['IMPORTED'] * 9 + ['PAYMENT'])
        finance = mentor.get(f'/api/sales/students/{student.pk}/finance/').json()
        self.assertEqual((finance['summary']['purchased_classes'], finance['summary']['paid_classes'], finance['summary']['paid_amount'],
                          finance['summary']['total_amount'], len(finance['purchases'])), ('82', '82', '3020', '3020', 1))
        quota = additional_hours.reconciliation(student)
        self.assertEqual((quota['quota'], quota['credited_plan_classes'], 'opening_paid_hours' in quota, quota['reconciles']),
                         ('82', '82', False, True))
        after = additional_hours.eligibility(student)
        self.assertNotIn('NO_PLAN', [problem['code'] for problem in after['problems']])
        # With a purchase, hours go against a plan, as every student's: the imported history is offered no more.
        self.assertEqual([plan['kind'] for plan in after['plans']], ['ADDITIONAL'])
        # An imported payment never stands in for one recorded on a purchase.
        with self.assertRaises(DatabaseError), transaction.atomic():
            key = uuid.uuid4()
            Payment.objects.create(id=key, request_id=key, sale_id=sale_id, purpose='TUITION', method='IMPORTED', collection_mode='FULL',
                                   amount=D(10), classes=D(1), status='SUCCEEDED', received_confirmed=True,
                                   verified_at=timezone.now(), recorded_by=self.admin)
        # Nothing imported is reported as paid but uncredited.
        out = StringIO()
        call_command('report_uncredited_payments', stdout=out)
        self.assertNotIn('EDP00016', out.getvalue())
