"""
The Learn login-details templates take the wording approved in Interakt as
student_invitation and student_password_reset (invitations.whatsapp.DEFAULT_TEMPLATES).

The templates are seeded after migrate only where missing, so a database seeded
with the first wording keeps it: this moves version 1 of each from that
wording to the new one. The version stays 1: the first wording was never
approved with a provider or sent. A template whose wording an administrator
changed is left as it is. Both wordings are copied here as they stood.
"""
from django.db import migrations

FIRST_WORDING = {
    'STUDENT_INVITATION': (
        'Hi {{student_name}},\n\n'
        'Welcome to Eduport Plus!\n\n'
        'Your Learn account is ready.\n\n'
        'Learn URL: {{learn_url}}\n'
        'Username: {{username}}\n'
        'Temporary Password: {{temporary_password}}\n\n'
        'Please log in and change your password after your first login.'
    ),
    'STUDENT_PASSWORD_RESET': (
        'Hi {{student_name}},\n\n'
        'Your Eduport Plus Learn password has been reset.\n\n'
        'Learn URL: {{learn_url}}\n'
        'Username: {{username}}\n'
        'Temporary Password: {{temporary_password}}\n\n'
        'Please log in and choose a new password when asked.'
    ),
}

INTERAKT_WORDING = {
    'STUDENT_INVITATION': (
        '🎉 **Welcome to Eduport Plus – One-on-One Tuition!**\n\n'
        'We’re excited to have you on board! Your personalised learning journey starts here.\n\n'
        'Your Eduport Plus student account has been created successfully. '
        'Please find your login details below:\n\n'
        '🔐 **Your Login Credentials**\n\n'
        '👤 Username: {{username}}\n'
        '🔑 Password: {{temporary_password}}\n\n'
        '🌐 **Login Here:** {{learn_url}}\n\n'
        'You can access your learning resources and other academic materials through your student portal.\n\n'
        'If you need any assistance logging in, please contact your mentor.\n\n'
        'Wishing you a successful learning journey!\n\n'
        '**Eduport Plus**\n'
        '**We Make Your Child MathPro!** 📚'
    ),
    'STUDENT_PASSWORD_RESET': (
        '🎉 **Eduport Plus – Password Reset**\n\n'
        'Hi {{student_name}},\n\n'
        'Your Eduport Plus student account password has been reset successfully.\n\n'
        'Please find your updated login credentials below:\n\n'
        '🔐 **Your Updated Login Credentials**\n\n'
        '👤 Username: {{username}}\n'
        '🔑 Temporary Password: {{temporary_password}}\n\n'
        '🌐 **Login Here:** {{learn_url}}\n\n'
        'Please log in using your updated credentials and change your temporary password when prompted.\n\n'
        'You can continue accessing your learning resources and academic materials through your student portal.\n\n'
        'If you need any assistance logging in, please contact your mentor.\n\n'
        'Wishing you a successful learning journey!\n\n'
        '**Eduport Plus**\n'
        '**We Make Your Child MathPro!** 📚'
    ),
}


def _move(apps, frm, to):
    template = apps.get_model('invitations', 'InvitationMessageTemplate')
    for key, body in frm.items():
        template.objects.filter(pk=key, version=1, body=body).update(body=to[key])


def to_interakt_wording(apps, schema_editor):
    _move(apps, FIRST_WORDING, INTERAKT_WORDING)


def to_first_wording(apps, schema_editor):
    _move(apps, INTERAKT_WORDING, FIRST_WORDING)


class Migration(migrations.Migration):

    dependencies = [
        ('invitations', '0006_invitation_whatsapp_messages'),
    ]

    operations = [
        migrations.RunPython(to_interakt_wording, to_first_wording),
    ]
