"""
System checks on the WhatsApp settings. A misconfiguration is a warning --
printed by `check` in the entrypoint and by `migrate` -- and never stops the
backend, its worker or beat: WhatsApp is not what the rest of the backend
runs on. While it lasts, no WhatsApp message is sent: the safety gate holds
every one back as MISCONFIGURED, and the dispatcher logs why on each run
(communications.safety, communications.tasks).
"""
from django.core import checks

from .safety import WABA_PROBLEM, WEBHOOK_PROBLEM, blocks_sending, configuration_problems

HELD_BACK = 'No WhatsApp message is sent until this is fixed (held back as MISCONFIGURED); nothing else is affected.'
NOT_READ = 'The allow-list is not read while COMMUNICATIONS_ALLOW_ALL_RECIPIENTS is on, so nothing is held back for it.'
SENDING_GOES_ON = (
    'Sending can run independently. Get the app secret from Meta and configure a matching verify token '
    'in the backend and Meta (see docs/whatsapp-messaging-setup.md).'
)
OPTIONAL_ID = 'Messages still go out; only `manage.py whatsapp_templates` and `whatsapp_check` read this id.'


def _hint(check_id):
    if blocks_sending(check_id):
        return HELD_BACK
    if check_id == WEBHOOK_PROBLEM:
        return SENDING_GOES_ON
    return OPTIONAL_ID if check_id == WABA_PROBLEM else NOT_READ


def check_whatsapp_settings(app_configs=None, **kwargs):
    return [
        checks.Warning(problem, hint=_hint(check_id), id=check_id)
        for check_id, problem in configuration_problems()
    ]
