"""Convert to Ordinary Payment, and Add Payment on its EMIs (sales.billing, sales.student_finance). Prepared, not applied.

An administrator's conversion is an AutopayChange of kind CONVERT, applied at most once per agreement. It stops
automatic collection as a cancellation does and leaves the agreement CONVERTED (final); each unpaid EMI is then
collected with an ordinary payment (Payment.emi), one at a time, for exactly its own amount and classes.

Three trigger functions are replaced, each with one rule changed or added:
- sales_autopay_change_fixed: a change starts on an agreement whose first payment is verified, that is not
  converted or completed: a cancellation while collection runs, or once Stripe stopped it (until an administrator's
  cancellation is applied); a conversion while collection runs or once it is cancelled. An applied conversion
  needs its agreement CONVERTED.
- sales_autopay_installment_fixed: an EMI is settled by its own AutoPay payment, or by its ordinary payment, once
  either is received.
- sales_payment_balances: an ordinary EMI payment matches its own EMI (tuition of its purchase, same amount and
  classes) on a converted agreement, and an EMI is never paid twice. A converted Billing agreement's received
  payments still reconcile to its frozen EMIs.

No existing row is touched. Reversible while no conversion and no EMI payment exists.
"""
from importlib import import_module

import django.db.models.deletion
from django.db import migrations, models


def prior_function(module, name):
    """``name``'s definition in ``module``: the version this migration replaces."""
    source = import_module(f'sales.migrations.{module}').SQL
    start = source.index(f'FUNCTION {name}()')
    end = source.index('END $$;', start) + len('END $$;')
    return 'CREATE OR REPLACE ' + source[start:end]


def replaced(text, old, new):
    if old not in text:
        raise ValueError(f'The function this migration extends changed; review it: {old!r}')
    return text.replace(old, new)


PRIOR_CHANGE = prior_function('0026_autopay_change', 'sales_autopay_change_fixed')
PRIOR_INSTALLMENT = prior_function('0014_stripe_billing', 'sales_autopay_installment_fixed')
PRIOR_BALANCES = prior_function('0014_stripe_billing', 'sales_payment_balances')

CHANGE = replaced(replaced(PRIOR_CHANGE, """  IF TG_OP='INSERT' AND (NEW.status<>'SUBMITTING' OR NOT EXISTS(
    SELECT 1 FROM sales_autopayagreement a WHERE a.id=NEW.agreement_id AND a.initial_paid_at IS NOT NULL AND a.cancelled_at IS NULL
  )) THEN RAISE EXCEPTION 'an AutoPay change starts open, after the first payment is verified, on an agreement not cancelled yet'; END IF;
""", """  IF TG_OP='INSERT' AND (NEW.status<>'SUBMITTING' OR NOT EXISTS(
    SELECT 1 FROM sales_autopayagreement a WHERE a.id=NEW.agreement_id AND a.initial_paid_at IS NOT NULL
      AND a.status NOT IN ('COMPLETED', 'CONVERTED')
      AND (a.cancelled_at IS NULL OR NEW.kind='CONVERT' OR (a.cancellation_source='STRIPE' AND NOT EXISTS(
        SELECT 1 FROM sales_autopaychange c WHERE c.agreement_id=a.id AND c.kind='CANCEL' AND c.status='APPLIED')))
  )) THEN RAISE EXCEPTION 'an AutoPay change starts open, after the first payment is verified, on an agreement it can still change'; END IF;
"""), """  ) THEN RAISE EXCEPTION 'an applied cancellation needs its agreement cancelled'; END IF;
""", """  ) THEN RAISE EXCEPTION 'an applied cancellation needs its agreement cancelled'; END IF;
  IF NEW.status='APPLIED' AND NEW.kind='CONVERT' AND NOT EXISTS(
    SELECT 1 FROM sales_autopayagreement a WHERE a.id=NEW.agreement_id AND a.cancelled_at IS NOT NULL AND a.status='CONVERTED'
  ) THEN RAISE EXCEPTION 'an applied conversion needs its agreement converted'; END IF;
""")

INSTALLMENT = replaced(PRIOR_INSTALLMENT,
    "NOT EXISTS(SELECT 1 FROM sales_payment p WHERE p.id=NEW.payment_id AND p.status='SUCCEEDED')",
    "NOT EXISTS(SELECT 1 FROM sales_payment p WHERE (p.id=NEW.payment_id OR p.emi_id=NEW.id) AND p.status='SUCCEEDED')")

BALANCES = replaced(replaced(PRIOR_BALANCES,
    "          WHERE i.payment_id=p.id AND a.purchase_id=bought.id AND p.amount=i.amount AND p.classes=i.classes\n",
    "          WHERE (i.payment_id=p.id OR i.id=p.emi_id) AND a.purchase_id=bought.id AND p.amount=i.amount AND p.classes=i.classes\n"),
    "  IF native THEN\n", """  IF NEW.emi_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM sales_autopayinstallment i JOIN sales_autopayagreement a ON a.id=i.agreement_id
      WHERE i.id=NEW.emi_id AND i.position>0 AND a.purchase_id=bought.id AND a.status='CONVERTED'
      AND NEW.purchase_id=bought.id AND NEW.purpose='TUITION' AND NEW.collection_scope='INITIAL'
      AND NEW.amount=i.amount AND NEW.classes=i.classes
  ) THEN RAISE EXCEPTION 'an EMI payment must match its own EMI of an AutoPay converted to ordinary payment'; END IF;
  IF EXISTS(
    SELECT 1 FROM sales_autopayinstallment i JOIN sales_autopayagreement a ON a.id=i.agreement_id
      JOIN sales_payment own ON own.id=i.payment_id JOIN sales_payment ordinary ON ordinary.emi_id=i.id
      WHERE a.purchase_id=bought.id AND own.status='SUCCEEDED' AND ordinary.status='SUCCEEDED'
  ) THEN RAISE EXCEPTION 'an EMI is paid once: by AutoPay or by one ordinary payment'; END IF;
  IF native THEN
""")

SQL = '\n'.join([CHANGE, INSTALLMENT, BALANCES])

REVERSE = """
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM sales_autopaychange WHERE kind='CONVERT') OR EXISTS(SELECT 1 FROM sales_payment WHERE emi_id IS NOT NULL) THEN
    RAISE EXCEPTION 'AutoPay conversions or EMI payments exist; they cannot be removed';
  END IF;
END $$;
""" + '\n'.join([PRIOR_CHANGE, PRIOR_INSTALLMENT, PRIOR_BALANCES])


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0026_autopay_change'),
    ]

    operations = [
        migrations.AlterField(
            model_name='autopaychange',
            name='kind',
            field=models.CharField(choices=[('CANCEL', 'Cancel AutoPay'), ('CONVERT', 'Convert to ordinary payment')], max_length=20),
        ),
        migrations.RemoveConstraint(model_name='autopaychange', name='autopay_change_kind'),
        migrations.AddConstraint(
            model_name='autopaychange',
            constraint=models.CheckConstraint(condition=models.Q(('kind__in', ['CANCEL', 'CONVERT'])), name='autopay_change_kind'),
        ),
        migrations.AddConstraint(
            model_name='autopaychange',
            constraint=models.UniqueConstraint(condition=models.Q(('kind', 'CONVERT'), ('status', 'APPLIED')), fields=('agreement',),
                                               name='autopay_converted_once'),
        ),
        migrations.AddField(
            model_name='payment',
            name='emi',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='ordinary_payments',
                                    to='sales.autopayinstallment'),
        ),
        migrations.AddConstraint(
            model_name='payment',
            constraint=models.UniqueConstraint(condition=models.Q(('status__in', ['PENDING', 'SUCCEEDED'])), fields=('emi',),
                                               name='sales_one_live_emi_payment'),
        ),
        migrations.AddConstraint(
            model_name='payment',
            constraint=models.CheckConstraint(condition=models.Q(('emi__isnull', True), models.Q(('collection_scope', 'INITIAL'),
                                                                                                  ('purchase__isnull', False),
                                                                                                  ('purpose', 'TUITION')),
                                                                 _connector='OR'),
                                              name='sales_emi_payment_shape'),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
