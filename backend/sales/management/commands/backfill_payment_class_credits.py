"""Record in the class-credit ledger the payments the earlier rules credited. Changes no quota.

Migration sales.0024 does this once. Run it again after a deploy in case a worker
on the previous code settled a payment meanwhile: enrollment and AutoPay
instalments credited by those rules are recorded as BACKFILL, their classes
being in the quota already. Payments recorded money only are never touched
(report_uncredited_payments lists them). Dry run unless --apply.
"""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

from sales.class_credits import backfill, backfill_rows
from sales.pricing import plain


class Command(BaseCommand):
    help = 'Record payments the earlier rules credited in the class-credit ledger, without changing any quota.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write the rows. Without it, only list them.')

    def handle(self, *args, **options):
        rows = backfill_rows(apps)
        for row in rows:
            self.stdout.write(f'payment {row.payment_id}: {plain(row.hours)} h for student {row.student_id}')
        if not options['apply']:
            self.stdout.write(f'{len(rows)} row(s) missing. Nothing was written; add --apply to record them.')
            return
        with transaction.atomic():
            written = backfill(apps)
        self.stdout.write(self.style.SUCCESS(f'{len(written)} row(s) recorded; no quota changed.'))
