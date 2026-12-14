"""Class credit for verified tuition: every successful tuition payment adds its own classes to the quota, once.

One rule for every student, however they enrolled or whatever they bought
(sales.payments.succeed applies it):

- the first verified tuition enrolls the student and credits its classes
  (sales.enrollment.enroll);
- every later verified tuition payment -- a remaining balance, an AutoPay
  instalment or an additional purchase -- credits exactly its own
  ``Payment.classes``: the class allocation it was collected for
  (sales.payments.allocation), never a figure worked back from its amount.

A credit is its PaymentClassCredit row and the quota increase together, in the
caller's transaction: the caller holds the sale lock, the student row is locked
here, and the row's unique payment makes a second credit for one payment
impossible. A payment that is pending, failed, expired or unverified never
reaches this module, because only a verified success calls it.

Payments verified before this ledger existed keep exactly what the earlier rules
gave them. The ones those rules credited (enrollment and AutoPay instalments)
are recorded as BACKFILL without touching the quota, which already holds their
classes (sales.0024; ``backfill_payment_class_credits`` repeats it). The rest
were recorded money only (balances paid after enrollment, additional purchases)
and stay uncredited until a separately approved reconciliation.
``report_uncredited_payments`` lists them.
"""
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

ZERO = Decimal('0')


def is_credited(payment):
    """Whether ``payment`` added its classes to the quota (it has a ledger row)."""
    return hasattr(payment, 'class_credit')


def credit(payment, source, student_id=None):
    """Add ``payment``'s classes to its student's quota, once. Caller holds the sale lock; ``payment`` is verified."""
    from students.models import Student
    from .credit_models import PaymentClassCredit
    from .payment_models import PaymentStatus, Sale
    from .payments import refusal
    if payment.purpose != 'TUITION' or payment.status != PaymentStatus.SUCCEEDED or payment.classes <= 0:
        return None
    existing = PaymentClassCredit.objects.filter(payment_id=payment.pk).first()
    if existing is not None:
        return existing
    student_id = student_id or Sale.objects.values_list('student_id', flat=True).get(pk=payment.sale_id)
    student = Student.objects.select_for_update().get(pk=student_id)
    if student.quota_source != 'PAYMENTS':
        raise refusal('QUOTA_SOURCE_CONFLICT', 'This payment-managed student’s quota needs administrative review.', 409)
    before = student.total_class_quota
    student.total_class_quota = before + payment.classes
    student.save(update_fields=['total_class_quota', 'updated_at'])
    return PaymentClassCredit.objects.create(payment=payment, student=student, hours=payment.classes, source=source,
                                             quota_before=before, quota_after=student.total_class_quota)


def credited_hours(student):
    """Every class hour verified tuition has credited to ``student``, from the ledger."""
    from .credit_models import PaymentClassCredit
    return PaymentClassCredit.objects.filter(student=student).aggregate(n=Sum('hours'))['n'] or ZERO


# ------------------------------------------------- payments verified before the ledger

def _credited_by_earlier_rules(payment, sale, instalment):
    """The rules before the ledger: enrollment credited the tuition received up to then, and AutoPay instalments their own."""
    if instalment:
        return True
    return bool(sale.kind != 'ADDITIONAL' and sale.enrolled_at and payment.verified_at
                and payment.verified_at <= sale.enrolled_at)


def _unrecorded(apps):
    """
    Verified tuition of enrolled students that has no ledger row, each with whether the earlier rules credited it.

    One query decides all three facts (verified, no ledger row, an AutoPay instalment), so a payment verified and
    credited while this runs is never seen as verified without its row.
    """
    from django.db.models import Exists, OuterRef
    Payment = apps.get_model('sales', 'Payment')
    AutopayInstallment = apps.get_model('sales', 'AutopayInstallment')
    rows = (Payment.objects.filter(purpose='TUITION', status='SUCCEEDED', classes__gt=0, sale__student__isnull=False,
                                   class_credit__isnull=True)
            .annotate(instalment=Exists(AutopayInstallment.objects.filter(payment=OuterRef('pk'), position__gt=0)))
            .select_related('sale').order_by('verified_at', 'created_at', 'pk'))
    for payment in rows:
        yield payment, _credited_by_earlier_rules(payment, payment.sale, payment.instalment)


def backfill_rows(apps):
    """BACKFILL rows still missing: tuition the earlier rules credited. The quota already holds their classes."""
    PaymentClassCredit = apps.get_model('sales', 'PaymentClassCredit')
    return [PaymentClassCredit(payment_id=payment.pk, student_id=payment.sale.student_id, hours=payment.classes,
                               source='BACKFILL', created_at=payment.verified_at or timezone.now())
            for payment, credited in _unrecorded(apps) if credited]


def backfill(apps, schema_editor=None):
    """Record what the earlier rules credited, without changing any quota. Safe to repeat."""
    PaymentClassCredit = apps.get_model('sales', 'PaymentClassCredit')
    # A row another run wrote meanwhile is left as it is.
    return PaymentClassCredit.objects.bulk_create(backfill_rows(apps), ignore_conflicts=True)


def uncredited_payments():
    """Verified tuition recorded money only: no ledger row, and the earlier rules did not credit it either."""
    from django.apps import apps
    return [payment for payment, credited in _unrecorded(apps) if not credited]
