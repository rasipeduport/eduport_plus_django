"""The class-credit ledger: one row per verified tuition payment that added its classes to a student's quota.

Every verified tuition payment now credits its own classes, once (sales.class_credits): enrollment, AutoPay
instalments, remaining balances and additional purchases alike. Triggers keep the ledger history: a row is never
changed or deleted, and always matches its payment (verified tuition, the sale's student, exactly its classes).

Then every payment the earlier rules credited (enrollment and AutoPay instalments) is recorded as BACKFILL,
WITHOUT changing any quota: those classes are in it already. Payments those rules recorded money only (balances
after enrollment, additional purchases) get no row and stay uncredited; report_uncredited_payments lists them for
a separately approved reconciliation.

Reversible while the ledger holds BACKFILL rows only.
"""
import uuid

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

from sales.class_credits import backfill

SQL = """
CREATE FUNCTION sales_class_credit_checked() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'class credits are history and cannot be deleted'; END IF;
  IF TG_OP = 'UPDATE' THEN RAISE EXCEPTION 'a class credit never changes'; END IF;
  IF NOT EXISTS(
    SELECT 1 FROM sales_payment p JOIN sales_sale s ON s.id = p.sale_id
    WHERE p.id = NEW.payment_id AND p.purpose = 'TUITION' AND p.status = 'SUCCEEDED'
      AND p.classes = NEW.hours AND s.student_id = NEW.student_id) THEN
    RAISE EXCEPTION 'a class credit is its own verified tuition payment''s classes, for the sale''s student';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER sales_class_credit_checked BEFORE INSERT OR UPDATE OR DELETE ON sales_payment_class_credits
  FOR EACH ROW EXECUTE FUNCTION sales_class_credit_checked();
"""

REVERSE = """
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM sales_payment_class_credits WHERE source <> 'BACKFILL') THEN
    RAISE EXCEPTION 'classes were credited through the ledger; removing it would lose which payments credited them';
  END IF;
END $$;
DROP TRIGGER sales_class_credit_checked ON sales_payment_class_credits;
DROP FUNCTION sales_class_credit_checked();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0023_additional_hours_stripe'),
        ('students', '0005_student_quota_source_alter_student_total_class_quota'),
    ]

    operations = [
        migrations.CreateModel(
            name='PaymentClassCredit',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('hours', models.DecimalField(decimal_places=1, max_digits=9)),
                ('source', models.CharField(choices=[('ENROLLMENT', 'Enrollment'), ('AUTOPAY_INSTALLMENT', 'AutoPay instalment'), ('PAYMENT', 'Payment after enrollment'), ('BACKFILL', 'Credited before the ledger')], max_length=20)),
                ('quota_before', models.DecimalField(blank=True, decimal_places=1, max_digits=9, null=True)),
                ('quota_after', models.DecimalField(blank=True, decimal_places=1, max_digits=9, null=True)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('payment', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='class_credit', to='sales.payment')),
                ('student', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='payment_class_credits', to='students.student')),
            ],
            options={
                'db_table': 'sales_payment_class_credits',
                'ordering': ['created_at', 'id'],
                'constraints': [
                    models.CheckConstraint(condition=models.Q(('hours__gt', 0)), name='sales_class_credit_positive'),
                    models.CheckConstraint(condition=models.Q(models.Q(('quota_after__isnull', True), ('quota_before__isnull', True), ('source', 'BACKFILL')), models.Q(models.Q(('source', 'BACKFILL'), _negated=True), ('quota_after', django.db.models.expressions.CombinedExpression(models.F('quota_before'), '+', models.F('hours'))), ('quota_before__isnull', False)), _connector='OR'), name='sales_class_credit_quota_moves_by_hours'),
                ],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
