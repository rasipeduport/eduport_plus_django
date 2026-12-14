"""The class-credit ledger: which verified tuition payments added their classes to a student's quota.

One row per payment, written by sales.class_credits in the same transaction that
adds the payment's classes to Student.total_class_quota. A payment with no row
has credited nothing. Database triggers (sales.0024) keep the ledger history:
a row is never changed or deleted, and it always matches its payment (verified
tuition, same student, exactly its classes).
"""
import uuid

from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class CreditSource(models.TextChoices):
    # The first verified tuition, which enrolled the student.
    ENROLLMENT = 'ENROLLMENT', 'Enrollment'
    # An AutoPay instalment after enrollment.
    AUTOPAY_INSTALLMENT = 'AUTOPAY_INSTALLMENT', 'AutoPay instalment'
    # Any other verified tuition after enrollment: a remaining balance or an additional purchase.
    PAYMENT = 'PAYMENT', 'Payment after enrollment'
    # Credited by the rules in force before this ledger existed (enrollment or an AutoPay
    # instalment). Recorded without changing the quota, which already holds those classes.
    BACKFILL = 'BACKFILL', 'Credited before the ledger'
    # A payment received before Eduport Plus kept its records, imported with its evidence
    # (students.legacy_import): credited once, at import, like any verified payment.
    IMPORTED = 'IMPORTED', 'Imported historical payment'


class PaymentClassCredit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payment = models.OneToOneField('sales.Payment', on_delete=models.PROTECT, related_name='class_credit')
    student = models.ForeignKey('students.Student', on_delete=models.PROTECT, related_name='payment_class_credits')
    hours = models.DecimalField(max_digits=9, decimal_places=1)
    source = models.CharField(max_length=20, choices=CreditSource.choices)
    # The student's quota either side of this credit. Unknown for a backfilled row.
    quota_before = models.DecimalField(max_digits=9, decimal_places=1, null=True, blank=True)
    quota_after = models.DecimalField(max_digits=9, decimal_places=1, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        db_table = 'sales_payment_class_credits'
        ordering = ['created_at', 'id']
        constraints = [
            models.CheckConstraint(condition=Q(hours__gt=0), name='sales_class_credit_positive'),
            models.CheckConstraint(
                condition=(Q(source='BACKFILL', quota_before__isnull=True, quota_after__isnull=True)
                           | (~Q(source='BACKFILL') & Q(quota_before__isnull=False, quota_after=F('quota_before') + F('hours')))),
                name='sales_class_credit_quota_moves_by_hours',
            ),
        ]

    def __str__(self):
        return f'{self.hours} h for payment {self.payment_id} ({self.source})'
