"""AutoPay cancellation as a recorded change (sales.billing.cancel_agreement). Prepared, not applied.

Each cancellation by an administrator becomes one AutopayChange row, written before Stripe is
called: who decided, why, at whose request, and which open Stripe invoices they confirmed for
voiding. Whoever finishes it -- the request, a retry, the background job or Stripe's own
"collection stopped" event -- records it as the administrator's cancellation, and Stripe's
verified outcome is kept on the row.

The trigger keeps that history honest:
- a change starts open (SUBMITTING), on an agreement whose first payment is verified and which is
  not cancelled yet;
- its request (agreement, kind, administrator, reason, requester, confirmed voids, the state it
  saw and when) never changes; only its status, outcome and note may, while it is open;
- an APPLIED cancellation needs its agreement cancelled, and is final;
- nothing is ever deleted.

No existing row is touched: earlier cancellations keep their agreement fields, and installments an
earlier cancellation marked CANCELLED stay as they are. Reversible while no change exists.
"""
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

SQL = """
CREATE FUNCTION sales_autopay_change_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'AutoPay change history cannot be deleted'; END IF;
  IF TG_OP='INSERT' AND (NEW.status<>'SUBMITTING' OR NOT EXISTS(
    SELECT 1 FROM sales_autopayagreement a WHERE a.id=NEW.agreement_id AND a.initial_paid_at IS NOT NULL AND a.cancelled_at IS NULL
  )) THEN RAISE EXCEPTION 'an AutoPay change starts open, after the first payment is verified, on an agreement not cancelled yet'; END IF;
  IF TG_OP='UPDATE' AND (OLD.status<>'SUBMITTING'
    OR (to_jsonb(NEW)-ARRAY['status','result','message','completed_at']) IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['status','result','message','completed_at'])
  ) THEN RAISE EXCEPTION 'an AutoPay change keeps its request, and is final once applied'; END IF;
  IF NEW.status='APPLIED' AND NEW.kind='CANCEL' AND NOT EXISTS(
    SELECT 1 FROM sales_autopayagreement a WHERE a.id=NEW.agreement_id AND a.cancelled_at IS NOT NULL
  ) THEN RAISE EXCEPTION 'an applied cancellation needs its agreement cancelled'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER sales_autopay_change_fixed BEFORE INSERT OR UPDATE OR DELETE ON sales_autopaychange
  FOR EACH ROW EXECUTE FUNCTION sales_autopay_change_fixed();
"""

REVERSE = """
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM sales_autopaychange) THEN
    RAISE EXCEPTION 'AutoPay change history exists; it cannot be removed';
  END IF;
END $$;
DROP TRIGGER sales_autopay_change_fixed ON sales_autopaychange;
DROP FUNCTION sales_autopay_change_fixed();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0025_imported_payment_history'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AutopayChange',
            fields=[
                ('id', models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ('kind', models.CharField(choices=[('CANCEL', 'Cancel AutoPay')], max_length=20)),
                ('status', models.CharField(choices=[('SUBMITTING', 'Awaiting Stripe confirmation'), ('APPLIED', 'Applied')],
                                            default='SUBMITTING', max_length=20)),
                ('source', models.CharField(choices=[('ADMIN', 'Administrator'), ('PARENT_REQUEST', 'Parent request')], max_length=20)),
                ('reason', models.TextField()),
                ('void_invoice_ids', models.JSONField(blank=True, default=list)),
                ('previous_state', models.JSONField(default=dict)),
                ('result', models.JSONField(blank=True, default=dict)),
                ('message', models.CharField(blank=True, max_length=255)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('agreement', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='changes',
                                                to='sales.autopayagreement')),
                ('requested_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+',
                                                   to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['created_at'],
                'constraints': [
                    models.UniqueConstraint(condition=models.Q(('status', 'SUBMITTING')), fields=('agreement',),
                                            name='autopay_one_open_change'),
                    models.UniqueConstraint(condition=models.Q(('kind', 'CANCEL'), ('status', 'APPLIED')), fields=('agreement',),
                                            name='autopay_cancelled_once'),
                    models.CheckConstraint(condition=models.Q(('kind__in', ['CANCEL'])), name='autopay_change_kind'),
                    models.CheckConstraint(condition=models.Q(('source__in', ['ADMIN', 'PARENT_REQUEST'])), name='autopay_change_source'),
                    models.CheckConstraint(condition=models.Q(('reason', ''), _negated=True), name='autopay_change_reason'),
                    models.CheckConstraint(condition=models.Q(models.Q(('completed_at__isnull', True), ('status', 'SUBMITTING')),
                                                              models.Q(('completed_at__isnull', False), ('status', 'APPLIED')),
                                                              _connector='OR'),
                                           name='autopay_change_completion'),
                ],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
