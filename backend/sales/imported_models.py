"""Where an imported payment came from: the source sheet's row, kept exactly as it was read.

A prefilled student's earlier payments (students.legacy_import) are ordinary Payment rows on one
"imported history" sale (SaleKind.HISTORICAL), with method PaymentMethod.IMPORTED: the Payment holds
the money and, through sales.class_credits, the classes it credited, exactly as any other payment.
This row is only the evidence: which file, which row, every cell as read, and what the import noticed.
It is written in the same transaction as its payment (a deferred trigger refuses an imported payment
without one, sales.0025) and is never changed or deleted.
"""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class ImportSource(models.TextChoices):
    ENROLLMENT_SHEET = 'ENROLLMENT_SHEET', 'Enrollment sheet'
    RECURRING_SHEET = 'RECURRING_SHEET', 'Recurring sales sheet'


class PaymentRole(models.TextChoices):
    # The AED 100 reservation: money only, no classes.
    TOKEN = 'TOKEN', 'Token'
    # The student's first tuition payment.
    INITIAL = 'INITIAL', 'Initial payment'
    # Every later tuition payment (a token balance, an EMI, a renewal).
    BALANCE = 'BALANCE', 'Balance payment'


class ImportedPaymentRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payment = models.OneToOneField('sales.Payment', on_delete=models.PROTECT, related_name='imported_record')
    source = models.CharField(max_length=20, choices=ImportSource.choices)
    source_file = models.CharField(max_length=255)
    source_sha256 = models.CharField(max_length=64)
    # The row's number in the sheet, counting the header as row 1 (a cell's line breaks do not count).
    sheet_row = models.PositiveIntegerField()
    # Every column of the row as read: header (trimmed; a blank one is "column N") -> cell, blank cells included.
    cells = models.JSONField()
    # The payment's identity across files and re-exports: student, sheet, date, amount, classes, evidence.
    import_key = models.CharField(max_length=512, unique=True)
    original_payment_type = models.CharField(max_length=100)
    payment_role = models.CharField(max_length=10, choices=PaymentRole.choices)
    evidence_url = models.URLField(max_length=2048, blank=True)
    # What the import noticed about the row, e.g. {"code": "MOBILE_DIFFERS", "detail": "..."}.
    flags = models.JSONField(default=list, blank=True)
    imported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    imported_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        db_table = 'sales_imported_payment_records'
        ordering = ['imported_at', 'id']
        constraints = [
            models.CheckConstraint(condition=Q(sheet_row__gte=2) & ~Q(source_sha256='') & ~Q(original_payment_type=''),
                                   name='sales_imported_record_has_source'),
        ]

    def __str__(self):
        return f'{self.get_source_display()} row {self.sheet_row} -> payment {self.payment_id}'
