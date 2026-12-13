"""
The WhatsApp login-details dispatcher (invitations.whatsapp.run_dispatch),
run every minute by Celery beat (settings.CELERY_BEAT_SCHEDULE). One run at a
time across every worker: it shares the advisory-lock guard of the booking
message jobs (communications.tasks.single_run). It takes message ids only from
the database -- no password or number ever travels through the broker.
"""
import logging

from celery import shared_task

from communications.tasks import single_run

from . import whatsapp

logger = logging.getLogger(__name__)


@shared_task(name='invitations.tasks.dispatch_invitation_messages')
def dispatch_invitation_messages():
    with single_run('dispatch_invitation_messages') as only_run:
        if not only_run:
            logger.info('Invitation WhatsApp dispatch skipped: another run is in progress.')
            return {'skipped': True}
        summary = whatsapp.run_dispatch()
        if summary['outcomes'] or summary['cancelled'] or summary['recovered'] or summary['errors']:
            logger.info('Invitation WhatsApp dispatch: %s', summary)
        return summary
