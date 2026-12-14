"""A prefilled student's history: the class hours attended (and any paid hours no payment record stands behind)
before Eduport Plus kept them.

Written once by the prefill import (students.legacy_import); a trigger keeps it history (never changed or deleted).
No existing row is touched. Reversible while no opening balance exists.
"""
import uuid

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

SQL = """
CREATE FUNCTION student_opening_balance_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'an opening balance is history: it is never changed or deleted';
END $$;
CREATE TRIGGER student_opening_balance_fixed BEFORE UPDATE OR DELETE ON student_opening_balances
  FOR EACH ROW EXECUTE FUNCTION student_opening_balance_fixed();
"""

REVERSE = """
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM student_opening_balances) THEN
    RAISE EXCEPTION 'opening balances exist: removing them would change those students'' quotas';
  END IF;
END $$;
DROP TRIGGER student_opening_balance_fixed ON student_opening_balances;
DROP FUNCTION student_opening_balance_fixed();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('students', '0005_student_quota_source_alter_student_total_class_quota'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='StudentOpeningBalance',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('paid_hours', models.DecimalField(decimal_places=1, max_digits=9)),
                ('attended_hours', models.DecimalField(decimal_places=1, max_digits=9)),
                ('source', models.CharField(max_length=30)),
                ('details', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('recorded_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('student', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='opening_balance', to='students.student')),
            ],
            options={
                'db_table': 'student_opening_balances',
                'constraints': [models.CheckConstraint(condition=models.Q(('attended_hours__gte', 0), ('paid_hours__gte', 0)), name='student_opening_balance_hours')],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
