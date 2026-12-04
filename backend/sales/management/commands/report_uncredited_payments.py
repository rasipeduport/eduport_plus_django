"""List verified tuition payments whose classes were never added to a student's quota. Read-only.

These are payments verified before every tuition payment credited its classes
(sales.class_credits): remaining balances paid after enrollment, and additional
purchases, were then recorded money only. Nothing credits them automatically:
each one needs a separately approved reconciliation. Also reports payments the
earlier rules did credit but the ledger has no row for yet (fixed, without
changing any quota, by backfill_payment_class_credits).
"""
import csv
from decimal import Decimal

from django.apps import apps
from django.core.management.base import BaseCommand

from sales.autopay_models import AutopayInstallment
from sales.class_credits import backfill_rows, uncredited_payments
from sales.pricing import plain
from sales.student_finance import payment_type

COLUMNS = ('student_code', 'student_name', 'quota_hours', 'payment_id', 'payment_type', 'purchase_kind', 'classes',
           'amount', 'currency', 'method', 'payment_date', 'verified_at', 'refunds', 'disputes')


class Command(BaseCommand):
    help = 'List verified tuition payments recorded money only (classes never credited). Read-only.'

    def add_arguments(self, parser):
        parser.add_argument('--student', help='One student code only.')
        parser.add_argument('--csv', action='store_true', help='Write CSV instead of text.')

    def handle(self, *args, **options):
        rows = uncredited_payments()
        if options['student']:
            code = options['student'].strip().upper()
            rows = [payment for payment in rows if payment.sale.student.student_code.upper() == code]
        instalments = {row.payment_id: row for row in AutopayInstallment.objects.filter(payment__in=rows)}
        records = []
        for payment in rows:
            student = payment.sale.student
            records.append({
                'student_code': student.student_code, 'student_name': student.full_name,
                'quota_hours': plain(student.total_class_quota), 'payment_id': str(payment.pk),
                'payment_type': payment_type(payment, instalments.get(payment.pk)), 'purchase_kind': payment.sale.kind,
                'classes': plain(payment.classes), 'amount': plain(payment.amount), 'currency': payment.currency,
                'method': payment.method, 'payment_date': payment.payment_date.isoformat(),
                'verified_at': payment.verified_at.isoformat() if payment.verified_at else '',
                'refunds': payment.refunds.count(), 'disputes': payment.disputes.count(),
            })
        if options['csv']:
            writer = csv.DictWriter(self.stdout, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(records)
        else:
            for row in records:
                self.stdout.write(f'{row["student_code"]} {row["student_name"]}: {row["payment_type"]} '
                                  f'({row["purchase_kind"]}) {row["classes"]} classes, {row["currency"]} {row["amount"]} '
                                  f'by {row["method"]} on {row["payment_date"]} -- payment {row["payment_id"]}; quota now '
                                  f'{row["quota_hours"]} h; refunds {row["refunds"]}, disputes {row["disputes"]}')
            total = sum((payment.classes for payment in rows), Decimal('0'))
            self.stdout.write(f'{len(records)} payment(s) recorded money only, {plain(total)} classes in all. '
                              'Nothing was changed; crediting any of them needs a separate, approved reconciliation.')
        missing = backfill_rows(apps)
        if missing:
            self.stderr.write(f'{len(missing)} payment(s) credited by the earlier rules have no ledger row: run '
                              'backfill_payment_class_credits (it changes no quota).')
