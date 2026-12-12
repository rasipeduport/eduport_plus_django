"""Review items filed against an AutoPay agreement (sales.review). Prepared, not applied.

A payment Stripe took for an EMI that was already paid (kind EMI_PAID_TWICE) is filed against the agreement Django
matched it to, and is shown on the student's Finance tab until an administrator resolves it. The 0016 trigger
sales_review_fixed already keeps every column but the resolution ones as filed, so it needs no change: the
agreement an item was filed against stays fixed.

No existing row is touched. Reversible while no item is filed against an agreement.
"""
import django.db.models.deletion
from django.db import migrations, models

# Reversed first: an item filed against an agreement is that student's Finance issue, and its history.
REVERSE = """
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM sales_stripereviewitem WHERE agreement_id IS NOT NULL) THEN
    RAISE EXCEPTION 'Review items filed against AutoPay agreements exist; they cannot be removed';
  END IF;
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0027_convert_to_ordinary_payment'),
    ]

    operations = [
        migrations.AddField(
            model_name='stripereviewitem',
            name='agreement',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='review_items',
                                    to='sales.autopayagreement'),
        ),
        migrations.AlterField(
            model_name='stripereviewitem',
            name='kind',
            field=models.CharField(choices=[
                ('INCONSISTENT', 'Rejected: does not match its Django record'), ('PAYMENT_LINK_PAYMENT', 'Payment through a Stripe Payment Link'),
                ('PAYMENT_LINK_CREATED', 'Stripe Payment Link created or changed'), ('UNMATCHED_CHECKOUT', 'Checkout payment not created by Django'),
                ('UNMATCHED_INVOICE', 'Invoice paid outside a Django agreement'), ('UNMATCHED_SUBSCRIPTION', 'Subscription not created by Django'),
                ('UNMATCHED_PAYMENT', 'Payment not created by Django'), ('UNMATCHED_REFUND', 'Refund of an unknown payment'),
                ('UNMATCHED_DISPUTE', 'Dispute of an unknown payment'),
                ('EMI_PAID_TWICE', 'EMI paid twice: the second payment was not credited')], max_length=30),
        ),
        migrations.AddConstraint(
            model_name='stripereviewitem',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('kind', 'EMI_PAID_TWICE'), _negated=True), ('agreement__isnull', False),
                                                                 _connector='OR'), name='sales_review_paid_twice_agreement'),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE),
    ]
