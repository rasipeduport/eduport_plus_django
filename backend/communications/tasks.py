"""
Scheduled jobs for parent WhatsApp messages (Phase 2B, step 4), run by Celery
beat (settings.CELERY_BEAT_SCHEDULE). Thin by design: the work lives in
communications.sending and communications.planner, which these only call.

    dispatch_messages             every minute: due Pending messages to allowed
                                  numbers first, then a bounded check of Waiting
                                  messages (the fallback for a change no hook sees).
                                  Each due message is
                                  handed to send_message -- which makes every
                                  check again under its locks, the safety gate
                                  included; none at all while sending is off,
                                  the WhatsApp settings are invalid (logged as
                                  a warning on each run) or the provider sends
                                  nothing
    recover_stuck_sends           every 5 minutes: messages claimed for more than
                                  5 minutes taken back as unknown
    close_expired_communications  every 5 minutes: tasks whose time ran out
                                  Missed -- the pre-activity call's reminder
                                  done instead, never Missed -- unsent
                                  messages past their window --
                                  a retry left Pending included -- cancelled,
                                  never one whose outcome is unknown; a run
                                  that meets a lock past the outbox's lock
                                  timeout does nothing, the next one does it
    process_communication_events  every 15 seconds: the business changes the
                                  outbox recorded applied to the plan, in
                                  order, stuck claims taken back first
                                  (communications.outbox)
    purge_communication_events    nightly: applied events older than 30 days removed

Each job runs once at a time across every worker and process: a run holds a
PostgreSQL advisory lock for its job, and a run that cannot take it does
nothing (single_run). Beat's ticks expire when no worker takes them in time
(the schedule's ``expires``), so a worker that was down does not come back to
a pile of runs. One message's trouble is logged and never stops the rest of a
run, nor one part of a run the next. Nothing is sent, or even picked up for
sending, while COMMUNICATIONS_SENDING_ENABLED is off.
"""
import logging
import time
from collections import Counter
from contextlib import contextmanager

from celery import shared_task
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from bookings.booking_service import BUSY_SQLSTATES

from . import outbox, planner, sending
from .safety import SendBlock, sending_block_for_all, sending_problems

logger = logging.getLogger(__name__)

# The advisory-lock class of these jobs, beside sessions.services (1 student,
# 2 tutor) and accounts.team (3 team); the key is the job's name.
_LOCK_CLASS_JOBS = 4
# Messages one dispatch run hands to the sender at most, and the seconds it
# keeps doing so -- well inside the minute, so runs do not overlap.
DISPATCH_BATCH = 100
DISPATCH_TIME_BUDGET = 45
# Waiting messages one dispatch run checks again at most, per booking type --
# above all a week's bookings can hold (7 days x 15 slots x 3 seats each).
REFRESH_BATCH = 1000
WAITING_REFRESH_SECONDS = 2
ACK_RECOVERY_BATCH = 40
ACK_RECOVERY_SECONDS = 2


@contextmanager
def single_run(job):
    """
    Whether this run is the only one of ``job`` (yields True), or another holds
    it (False). A session advisory lock, taken without waiting and released at
    the end -- or by PostgreSQL itself if the worker's connection dies.
    """
    if connection.vendor != 'postgresql':
        yield True
        return
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s, hashtext(%s))', [_LOCK_CLASS_JOBS, job])
        held = cursor.fetchone()[0]
    try:
        yield held
    finally:
        if held:
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_advisory_unlock(%s, hashtext(%s))', [_LOCK_CLASS_JOBS, job])
            except Exception:  # A lost connection releases it anyway.
                logger.exception('Could not release the %s lock.', job)


@shared_task(name='communications.tasks.dispatch_messages')
def dispatch_messages():
    with single_run('dispatch_messages') as only_run:
        if not only_run:
            logger.info('WhatsApp dispatch skipped: another run is in progress.')
            return {'skipped': True}
        return run_dispatch()


def run_dispatch(now=None, time_budget=DISPATCH_TIME_BUDGET):
    """
    One dispatch run (see dispatch_messages); returns what it did -- with
    ``held_back``, the SendBlock, when nothing at all could be sent. ``now``
    fixes the clock for the whole run (tests); otherwise each message is sent
    on the clock as it is then.
    """
    deadline = time.monotonic() + time_budget
    summary = {'refreshed': 0, 'errors': 0, 'stopped_early': False, 'held_back': ''}
    outcomes = Counter()
    attempted = set()
    summary['held_back'] = sending_block_for_all() or ''
    if summary['held_back'] == SendBlock.MISCONFIGURED:
        logger.warning('WhatsApp dispatch: nothing sent, the WhatsApp settings are invalid -- %s',
                       '; '.join(f'{check_id}: {problem}' for check_id, problem in sending_problems()))
    if not summary['held_back']:
        _dispatch_due(now, deadline, summary, outcomes, attempted)
    remaining = deadline - time.monotonic()
    if remaining > 0:
        try:
            summary['refreshed'] = planner.refresh_waiting(
                now or timezone.now(), limit=REFRESH_BATCH, time_budget=min(remaining, WAITING_REFRESH_SECONDS),
            )
        except Exception as exc:
            summary['errors'] += 1
            logger.error('WhatsApp dispatch: Waiting messages could not be checked again (%s).', type(exc).__name__)
    if summary['refreshed'] and not summary['held_back'] and time.monotonic() < deadline:
        _dispatch_due(now, deadline, summary, outcomes, attempted)
    remaining = deadline - time.monotonic()
    if remaining > 0:
        try:
            summary['refreshed'] += planner.refresh_suppressed_acknowledgements(
                now or timezone.now(), limit=ACK_RECOVERY_BATCH, time_budget=min(remaining, ACK_RECOVERY_SECONDS),
            )
        except Exception as exc:
            summary['errors'] += 1
            logger.error('WhatsApp dispatch: acknowledgement recovery paused (%s).', type(exc).__name__)
    summary['outcomes'] = dict(outcomes)
    if outcomes or summary['errors'] or summary['refreshed'] or summary['stopped_early']:
        logger.info('WhatsApp dispatch: %s', summary)
    return summary


def _dispatch_due(now, deadline, summary, outcomes, attempted):
    limit = DISPATCH_BATCH - len(attempted)
    if limit <= 0:
        return
    for message_id in sending.due_message_ids(now or timezone.now(), limit=limit, exclude=attempted):
        if time.monotonic() >= deadline:
            summary['stopped_early'] = True
            break
        attempted.add(message_id)
        try:
            outcomes[sending.send_message(message_id, now=now).outcome] += 1
        except Exception as exc:  # One message's trouble never stops the batch.
            summary['errors'] += 1
            logger.error('WhatsApp dispatch: message %s could not be sent (%s).', message_id, type(exc).__name__)


@shared_task(name='communications.tasks.recover_stuck_sends')
def recover_stuck_sends():
    with single_run('recover_stuck_sends') as only_run:
        if not only_run:
            logger.info('Stuck-send recovery skipped: another run is in progress.')
            return {'skipped': True}
        recovered = sending.recover_stuck_sends(timezone.now())
        if recovered:
            logger.warning('Stuck-send recovery: %d message(s) recovered as unknown.', len(recovered))
        return {'recovered': len(recovered)}


@shared_task(name='communications.tasks.close_expired_communications')
def close_expired_communications():
    with single_run('close_expired_communications') as only_run:
        if not only_run:
            logger.info('Expiry sweep skipped: another run is in progress.')
            return {'skipped': True}
        try:
            # One transaction, giving up at the outbox's lock timeout: a message or task another
            # transaction holds is left for the next run, never waited for without end.
            with transaction.atomic():
                outbox._set_lock_timeout()
                missed, expired = planner.close_expired(timezone.now())
        except OperationalError as exc:
            if getattr(exc.__cause__, 'sqlstate', None) not in BUSY_SQLSTATES:
                raise
            logger.info('Expiry sweep skipped: a message or task is locked; the next run does it.')
            return {'busy': True}
        if missed or expired:
            # ``missed`` counts every task closed: the call reminders closed as done among them.
            logger.info('Expiry sweep: %d task(s) closed, %d message(s) expired.', missed, expired)
        return {'missed': missed, 'expired': expired}


@shared_task(name='communications.tasks.process_communication_events')
def process_communication_events():
    with single_run('process_communication_events') as only_run:
        if not only_run:
            logger.info('Communication events skipped: another run is in progress.')
            return {'skipped': True}
        return outbox.run()


@shared_task(name='communications.tasks.purge_communication_events')
def purge_communication_events():
    with single_run('purge_communication_events') as only_run:
        if not only_run:
            return {'skipped': True}
        purged = outbox.purge_done()
        if purged:
            logger.info('Communication events: %d applied event(s) purged.', purged)
        return {'purged': purged}
