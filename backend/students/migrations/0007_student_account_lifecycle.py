"""
The student account lifecycle: Pending, Activated, Inactive, Expired
(students.lifecycle). Prepared, not applied.

ACTIVE splits in two. A student who has completed the first sign-in becomes
ACTIVATED: their Learn invitation was accepted (they set their own password),
or their account signed in and holds no temporary password (accounts from
before Learn invitations). Every other ACTIVE student becomes PENDING.

INACTIVE and EXPIRED students keep their status and reason. They gain
``restore_status``, what Reactivate or Restore will return them to, by the
same rule. Note that INACTIVE changes meaning with the code shipped beside
this migration: it used to keep full Learn access, and now blocks it.

Reversed, PENDING and ACTIVATED are both ACTIVE again and ``restore_status``
goes. An administrator's activation of a student who never signed in is not
kept by the reverse: re-applied, that student is Pending again.

No session, booking, payment, exam, homework, quota, invitation or activity
row is read for anything but the invitation's status, or written.
"""
from django.db import migrations, models
from django.db.models import Q

ELIGIBLE = ['PENDING', 'ACTIVATED']
BLOCKED = ['INACTIVE', 'EXPIRED']
STATUSES = ['PENDING', 'ACTIVATED', 'INACTIVE', 'EXPIRED']

# Completed the first sign-in: the invitation was accepted, or the account
# signed in without a temporary password waiting to be replaced.
COMPLETED_SIGN_IN = (
    Q(learn_invitation__status='ACCEPTED')
    | Q(learn_invitation__activated_at__isnull=False)
    | Q(profile__last_login__isnull=False, profile__must_change_password=False)
)


def split_active(apps, schema_editor):
    Student = apps.get_model('students', 'Student')
    rows = Student.objects.using(schema_editor.connection.alias)
    completed = list(rows.filter(COMPLETED_SIGN_IN).values_list('pk', flat=True).distinct())
    rows.filter(status='ACTIVE', pk__in=completed).update(status='ACTIVATED')
    rows.filter(status='ACTIVE').update(status='PENDING')
    rows.filter(status__in=BLOCKED, restore_status__isnull=True, pk__in=completed).update(restore_status='ACTIVATED')
    rows.filter(status__in=BLOCKED, restore_status__isnull=True).update(restore_status='PENDING')


def join_active(apps, schema_editor):
    Student = apps.get_model('students', 'Student')
    rows = Student.objects.using(schema_editor.connection.alias)
    # Each row is written once: Postgres refuses to drop restore_status afterwards if a row this
    # transaction already changed is updated again (that queues a deferred foreign-key check).
    rows.filter(status__in=BLOCKED).update(restore_status=None)
    rows.filter(status__in=ELIGIBLE).update(status='ACTIVE', restore_status=None)


class Migration(migrations.Migration):

    dependencies = [
        ('students', '0006_student_opening_balance'),
        # The invitation's status and the account's sign-in fields, read by the data step.
        ('invitations', '0005_invitation_password_reset_at'),
        ('accounts', '0003_user_username_password_lifecycle'),
    ]

    operations = [
        migrations.AddField(
            model_name='student',
            name='restore_status',
            field=models.CharField(
                blank=True, choices=[('PENDING', 'Pending'), ('ACTIVATED', 'Activated')], editable=False,
                help_text='The status Reactivate or Restore returns this student to. Set only while Inactive or Expired.',
                max_length=20, null=True,
            ),
        ),
        migrations.AlterField(
            model_name='student',
            name='status',
            field=models.CharField(
                choices=[('PENDING', 'Pending'), ('ACTIVATED', 'Activated'), ('INACTIVE', 'Inactive'), ('EXPIRED', 'Expired')],
                db_index=True, default='PENDING', max_length=20,
            ),
        ),
        migrations.RunPython(split_active, join_active),
        migrations.AddConstraint(
            model_name='student',
            constraint=models.CheckConstraint(condition=Q(status__in=STATUSES), name='students_status_known'),
        ),
        migrations.AddConstraint(
            model_name='student',
            constraint=models.CheckConstraint(
                condition=Q(restore_status__isnull=True) | Q(restore_status__in=ELIGIBLE, status__in=BLOCKED),
                name='students_restore_status_only_while_blocked',
            ),
        ),
    ]
