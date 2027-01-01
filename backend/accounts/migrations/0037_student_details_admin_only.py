"""
Only administrators edit a student's details (accounts.change_student_details):
the name, contact, academic details, admission date and remarks behind the
Hub's Edit Profile. The Mentor role group gives the permission up. Mentors
still choose the time zone they schedule a class or an exam in, which their
scheduling permissions cover (students.views.StudentListView).

Reversed, the Mentor group gets it back; while the catalogue keeps the
permission to administrators, the group's hold counts for nothing. No account
or student is touched. Prepared, not applied.
"""
from django.db import migrations

CODENAME = 'change_student_details'


def _mentor_group_and_permission(apps, schema_editor):
    db = schema_editor.connection.alias
    permission = apps.get_model('auth', 'Permission').objects.using(db).filter(
        content_type__app_label='accounts', content_type__model='hubpermission', codename=CODENAME).first()
    # A database whose role groups were emptied (a test flush) has no Mentor group.
    role_group = apps.get_model('accounts', 'RoleGroup').objects.using(db).filter(role='MENTOR').select_related('group').first()
    return (role_group.group if role_group else None), permission


def take_from_mentors(apps, schema_editor):
    group, permission = _mentor_group_and_permission(apps, schema_editor)
    if group and permission:
        group.permissions.remove(permission)


def give_back_to_mentors(apps, schema_editor):
    group, permission = _mentor_group_and_permission(apps, schema_editor)
    if group and permission:
        group.permissions.add(permission)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0036_finance_role'),
    ]

    operations = [
        migrations.RunPython(take_from_mentors, give_back_to_mentors),
    ]
