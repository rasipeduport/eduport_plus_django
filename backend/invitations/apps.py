from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _ensure_whatsapp_defaults(sender, using='default', **kwargs):
    from .whatsapp import ensure_defaults

    ensure_defaults(using)


class InvitationsConfig(AppConfig):
    name = 'invitations'

    def ready(self):
        # The default login-details templates and their (switched-off) triggers exist wherever invitations is
        # migrated: after every `migrate`, and after a test flushes the tables. Never over an administrator's edits.
        post_migrate.connect(_ensure_whatsapp_defaults, sender=self, dispatch_uid='invitations.whatsapp_defaults')
