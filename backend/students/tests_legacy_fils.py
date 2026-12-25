"""
An imported payment to the fils (sales.0030): kept exactly as its source sheet states it (AED 892.50 is never
892 or 893), while every payment collected in Eduport Plus stays whole AED, as the database enforces.
"""
import importlib
import uuid
from decimal import Decimal as D
from types import SimpleNamespace
from unittest import mock

from django.apps import apps as django_apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient, APITestCase

from activity.models import ActivityLog
from sales import additional_hours
from sales.payment_models import Payment
from sales.tests_quotes import QuoteTestCase
# The module, not its classes: a TestCase imported here would run all its tests again as this module's.
from students import legacy_import, tests_legacy_history as history, tests_legacy_import as base
from students.legacy_history import RECURRING, _amount
from students.legacy_import import ImportRefused
from students.models import Student

SETTINGS = dict(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_WEBHOOK_SECRET='whsec_unit_only', STRIPE_LIVE_MODE=False,
                LEARN_INVITATION_KEYS=['MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA='])
BEFORE_FILS = [('sales', '0029_legacy_additional_hours')]
WITH_FILS = [('sales', '0030_imported_payment_fils')]


def fils_rows():
    """The recurring sales sheet with EDP00016's EMI of 2026-04-08 (row 5, 8 classes) paid as AED 280.50."""
    rows = [dict(row) for row in history.RECURRING_ROWS]
    rows[3]['Amount Paid (AED)'] = '280.50'
    return rows


class Helpers:
    """The legacy-history test helpers, shared without running LegacyHistoryTests' own tests again."""
    payment_setup = history.LegacyHistoryTests.payment_setup
    new_lead = history.LegacyHistoryTests.new_lead
    setUp = history.LegacyHistoryTests.setUp
    file = history.LegacyHistoryTests.file
    as_user = history.LegacyHistoryTests.as_user
    counts = history.LegacyHistoryTests.counts
    student = history.LegacyHistoryTests.student
    sheet = history.LegacyHistoryTests.sheet
    sheets = history.LegacyHistoryTests.sheets
    read = history.LegacyHistoryTests.read
    problems = history.LegacyHistoryTests.problems
    approved = history.LegacyHistoryTests.approved
    run_with = history.LegacyHistoryTests.run_with

    def fils_payment(self):
        return Payment.objects.select_related('imported_record').get(
            sale__student__student_code='EDP00016', imported_record__source=RECURRING, imported_record__sheet_row=5)

    def stored_amounts(self):
        """Every payment's amount as the database holds it, read past the model."""
        with connection.cursor() as cursor:
            cursor.execute('SELECT id::text, amount FROM sales_payment')
            return dict(cursor.fetchall())

    def amount_column(self):
        """(decimal places of sales_payment.amount, whether the whole-AED constraint exists)."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT numeric_scale FROM information_schema.columns WHERE table_schema = current_schema() "
                           "AND table_name = 'sales_payment' AND column_name = 'amount'")
            scale = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM pg_constraint WHERE conname = 'sales_payment_whole_aed_unless_imported'")
            return scale, cursor.fetchone()[0] == 1


class AmountTests(SimpleTestCase):
    def test_a_sheet_amount_is_read_to_the_fils_and_never_finer(self):
        for text, expected in (('892.50', '892.50'), ('892.5', '892.50'), ('1,872.50', '1872.50'), ('892.500', '892.50'),
                               ('0.01', '0.01'), ('420', '420'), ('2,520', '2520'), (' 100 ', '100')):
            with self.subTest(text=text):
                self.assertEqual(str(_amount(text)), expected)
        # A whole amount is returned exactly as before: Decimal('420'), not Decimal('420.00').
        self.assertEqual(str(_amount('420')), '420')
        for text in ('892.505', '0.001', '280.125', '0', '0.00', '-5', '-892.50', '', 'NA', 'AED 280', 'NaN', 'Infinity'):
            with self.subTest(text=text):
                self.assertIsNone(_amount(text))


@override_settings(**SETTINGS)
class ImportedFilsTests(Helpers, QuoteTestCase, APITestCase):
    def test_a_payment_to_the_fils_is_imported_exactly_and_every_total_keeps_its_fils(self):
        paths, corrections = self.approved(recurring_rows=fils_rows())
        self.run_with(paths, corrections)
        payment = self.fils_payment()
        self.assertEqual((payment.amount, str(payment.amount), payment.classes, payment.method),
                         (D('280.50'), '280.50', D(8), 'IMPORTED'))
        self.assertEqual(self.stored_amounts()[str(payment.pk)], D('280.50'))
        self.assertEqual(payment.imported_record.import_key.split('|')[3], '280.5')
        # The fils change no classes: the same 72 paid hours, each payment credited once.
        student = self.student('EDP00016')
        self.assertEqual(student.total_class_quota, D(72))
        mentor = self.as_user(self.mentor)
        finance = mentor.get(f'/api/sales/students/{student.pk}/finance/').json()
        self.assertEqual((finance['summary']['total_amount'], finance['summary']['paid_amount'], finance['summary']['pending_amount'],
                          finance['imported_history']['amount'], finance['imported_history']['token_amount']),
                         ('2520.5', '2520.5', '0', '2520.5', '100'))
        listed = mentor.get(f'/api/sales/students/{student.pk}/payments/', {'page_size': 50}).json()['results']
        self.assertEqual([row['amount'] for row in listed if row['payment_date'] == '2026-04-08'], ['280.5'])
        self.assertEqual(sorted({row['amount'] for row in listed}), ['100', '180', '280', '280.5'])
        # Additional hours see the same history, and the import's audit entry its exact total.
        plans = additional_hours.eligibility(student)['plans']
        self.assertEqual([(plan['kind'], plan['package_amount'], plan['paid_classes']) for plan in plans], [('HISTORICAL', '2520.5', '72')])
        log = ActivityLog.objects.get(action='student.payment_history_imported', entity_id=str(student.pk))
        self.assertEqual(log.context['amount'], '2520.50')
        # The other students' payments are whole AED, exactly as before.
        others = Payment.objects.exclude(sale__student=student)
        self.assertTrue(all(row.amount == row.amount.to_integral_value() for row in others))
        # Imported again from the same sheets, every student is found as it is: nothing is created or changed.
        before, amounts = self.counts(), self.stored_amounts()
        rows = self.run_with(paths, corrections)
        self.assertEqual(sorted(row['status'] for row in rows), ['ALREADY_IMPORTED'] * 4)
        self.assertEqual((self.counts(), self.stored_amounts()), (before, amounts))

    def test_the_whole_import_is_refused_for_an_amount_finer_than_the_fils(self):
        rows = fils_rows()
        rows[3]['Amount Paid (AED)'] = '280.505'
        before = self.counts()
        self.assertIn('EDP00016: recurring sales sheet row 5: the amount "280.505" is not a valid AED amount: more than 0, '
                      'with at most 2 decimal places (fils).', self.problems(recurring_rows=rows))
        self.assertEqual(self.counts(), before)

    def test_only_an_imported_payment_may_keep_fils(self):
        paths, corrections = self.approved()
        self.run_with(paths, corrections, records=history.COHORT[:1])
        student = self.student('EDP00016')
        mentor = self.as_user(self.mentor)
        created = mentor.post(f'/api/sales/students/{student.pk}/purchases/', {
            'syllabus': str(self.bridge.pk), 'revision': 1, 'plan_type': 'BRIDGE_COURSE', 'collection_mode': 'FULL',
            'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(created.status_code, 201, created.content)
        sale_id = created.json()['sale']['id']

        def pay(amount):
            return mentor.post(f'/api/sales/purchases/{sale_id}/payments/', {
                'request_id': str(uuid.uuid4()), 'method': 'TRANSFER', 'classes': '10', 'amount': amount, 'received_confirmed': True,
                'transaction_reference': f'UTR-{amount}', 'proof': SimpleUploadedFile('receipt.png', base.PNG, content_type='image/png')},
                format='multipart')
        # A payment collected here is whole AED, as it always was: fils are refused before anything is recorded.
        refused = pay('500.50')
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertIn('no more than 0 decimal places', refused.content.decode())
        self.assertFalse(Payment.objects.filter(sale_id=sale_id).exists())
        paid = pay('500')
        self.assertEqual(paid.status_code, 201, paid.content)
        payment = Payment.objects.get(sale_id=sale_id)
        self.assertEqual((payment.amount, payment.method, int(payment.amount) * 100), (D(500), 'TRANSFER', 50000))
        listed = mentor.get(f'/api/sales/students/{student.pk}/payments/', {'sale': sale_id}).json()['results']
        self.assertEqual([row['amount'] for row in listed], ['500'])
        self.assertEqual(Student.objects.get(pk=student.pk).total_class_quota, D(82))
        # And the database refuses fils on any payment that is not imported, whatever writes it.
        fields = {field.attname: getattr(payment, field.attname) for field in Payment._meta.concrete_fields}
        fields.update(id=uuid.uuid4(), request_id=uuid.uuid4(), amount=D('500.50'))
        with self.assertRaisesMessage(IntegrityError, 'sales_payment_whole_aed_unless_imported'), transaction.atomic():
            Payment.objects.bulk_create([Payment(**fields)])
        self.assertEqual(Payment.objects.filter(sale_id=sale_id).count(), 1)


@override_settings(**SETTINGS)
class ImportedFilsMigrationTests(Helpers, QuoteTestCase, TransactionTestCase):
    """Sales 0030 on the disposable test database: every amount kept, and no way back while a payment keeps fils."""
    client_class = APIClient

    def setUp(self):
        # A TransactionTestCase empties the database between tests, the role groups seeded by migrations included
        # (the importer's actor needs ADMIN's accounts.reassign_student_staff): seed them again, a no-op if present.
        for migration in ('0008_role_groups', '0009_hub_roles_bde_sales_tl'):
            importlib.import_module(f'accounts.migrations.{migration}').seed_role_groups(
                django_apps, SimpleNamespace(connection=connection))
        Helpers.setUp(self)

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_0030_keeps_every_amount_and_cannot_be_reversed_while_a_payment_keeps_fils(self):
        paths, corrections = self.approved()
        self.run_with(paths, corrections, records=history.COHORT[1:])
        amounts = self.stored_amounts()
        self.assertEqual((len(amounts), self.amount_column()), (9, (2, True)))
        # Reversed while every amount is whole: whole AED again, every amount as it was.
        self.migrate(BEFORE_FILS)
        self.assertEqual((self.amount_column(), self.stored_amounts()), ((0, False), amounts))
        self.assertEqual(legacy_import._payment_amount_scale(), 0)
        # A database without 0030 refuses a sheet to the fils before anything is written ...
        before = self.counts()
        text = self.problems(recurring_rows=fils_rows(), records=history.COHORT[:1])
        self.assertIn('EDP00016: recurring sales sheet row 5 states AED 280.50, to the fils. This database keeps whole AED only '
                      'until migration sales.0030 is applied, and would round it: apply it first.', text)
        self.assertEqual(self.counts(), before)
        # ... and, were that check ever skipped, the amount it rounded refuses the whole import, which keeps nothing.
        fils_paths, fils_corrections = self.approved(recurring_rows=fils_rows())
        with mock.patch.object(legacy_import, '_fils_storable'), self.assertRaises(ImportRefused) as refused:
            self.run_with(fils_paths, fils_corrections, records=history.COHORT[:1])
        self.assertEqual(refused.exception.problems,
                         ['EDP00016: recurring sales sheet row 5 states AED 280.50; the database stored AED 281.'])
        self.assertEqual((self.counts(), self.stored_amounts()), (before, amounts))
        # Applied again: two decimal places, the same amounts, and the sheet imports to the fils.
        self.migrate(WITH_FILS)
        self.assertEqual((self.amount_column(), self.stored_amounts()), ((2, True), amounts))
        self.assertEqual(legacy_import._payment_amount_scale(), 2)
        self.run_with(fils_paths, fils_corrections, records=history.COHORT[:1])
        payment = self.fils_payment()
        self.assertEqual(self.stored_amounts()[str(payment.pk)], D('280.50'))
        # Reversing now would round it: refused, and nothing changes.
        kept = self.stored_amounts()
        with self.assertRaisesMessage(DatabaseError, 'sales.0030 cannot be reversed: 1 payment(s) keep fils that whole AED would round'):
            self.migrate(BEFORE_FILS)
        self.assertEqual((self.amount_column(), self.stored_amounts()), ((2, True), kept))
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM django_migrations WHERE app = 'sales' AND name = '0030_imported_payment_fils'")
            self.assertEqual(cursor.fetchone()[0], 1)
