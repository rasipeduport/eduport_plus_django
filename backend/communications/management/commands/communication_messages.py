"""
Parent WhatsApp messages that did not go, for an operator:

    manage.py communication_messages                    counts by status, and the Failed ones: id, template, code, verdict
    manage.py communication_messages --requeue ID ...   put these Failed messages back to Pending
    manage.py communication_messages --requeue-failed   the same for every one that may be put back
    manage.py communication_messages --apply            ... for real: without it, only what would change is shown
    manage.py communication_messages ... --apply --by you@example.com    who is doing it, for the audit record

This command never contacts the WhatsApp provider (Meta or Interakt) and never sends
anything. Putting a message back only
returns it to the queue: the normal dispatcher sends it later, if sending is on, the
recipient is allowed and its sending window is still open, after the sender has checked
once more that the booking still wants it.

Which Failed messages may be put back (``verdict``). Only one that is CONFIRMED not to
have been accepted by the provider, and for which a retry can change the outcome:

* every try it had was a definite refusal, or never left this server -- never one whose
  outcome is unknown, never one the provider accepted (it has the provider's message id, or a
  historical status report, or was ever accepted), and never one a sender is handling right now;
* the failure is one a retry may mend -- a temporary one (busy, rate limit, outage) or one an
  operator fixes (an expired token or a rejected API key, a template not approved yet, a wrong
  phone-number id, a mis-mapped template) -- not the provider refusing the message itself (not a
  WhatsApp number, a parameter that does not fit, a parent who opted out), which fails the same way again;
* its sending window has not closed.

How many tries it may have had (ATTEMPT_CEILING). The sender stops retrying by itself after
MAX_ATTEMPTS (4) tries. An operator may grant MANUAL_RETRIES more -- one -- so a message
whose four tries all failed within minutes, say on an expired token, can be rescued once the
token is fixed: it is then tried once more (the 5th try), and if the provider refuses it again it is
Failed for good and can never be put back again. A message with fewer tries has the rest of its
four left, and gets no extra. Set MANUAL_RETRIES to 0 and the four are a hard limit.

Every message put back is recorded in the Activity Log (communication.message_requeued_manually):
its id and template, the status before and after, the provider's last failure code, when, and who -- the
account named by --by, else the operating-system user and host of the shell. Never a credential, a
phone number or any message text. If that record cannot be written, the message is not put back.

--by is a DECLARED identity, not an authenticated one. The command is run from a shell on the server
and checks only that the email names an active account -- it cannot tell whether the person typing
is that account's owner. It attributes the action; it does not prove who took it. What controls who
may re-queue anything is who can run commands in the backend container. Without --by, the record
carries no account at all, only the shell's user and host.
"""
import getpass
import socket
import uuid

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Q, TextChoices
from django.utils import timezone

from accounts.models import User
from activity.utils import log_activity
from communications.models import AUTOMATED_MESSAGE_STEPS, OUTCOME_UNKNOWN, AttemptOutcome, Message, MessageStatus
from communications.overview import message_status_counts
from communications.providers import meta_api
from communications.providers.base import CREDENTIALS_REJECTED
from communications.sending import INVALID_RECIPIENT, MAX_ATTEMPTS

# Tries an operator may grant beyond the sender's own MAX_ATTEMPTS, and so the most a message may have
# had to be put back: a message that has had this many is never put back again.
MANUAL_RETRIES = 1
ATTEMPT_CEILING = MAX_ATTEMPTS + MANUAL_RETRIES
# The provider-neutral codes our senders record when a try never reached the provider, or was refused without
# a provider code of its own.
NETWORK_ERROR = 'NETWORK_ERROR'      # no connection could be made: the provider never saw it
NOT_CONFIGURED = 'NOT_CONFIGURED'    # the provider's settings were incomplete: nothing was sent
TEMPLATE_MAPPING = 'TEMPLATE_MAPPING'  # the message could not be put into its template: nothing was sent
HTTP_429 = 'HTTP_429'                # the provider asked us to slow down
# CREDENTIALS_REJECTED (providers.base): the provider rejected the API key -- final for the sender, put back once fixed.
# A retry may change the outcome of: Meta's temporary codes and those an operator mends, and the provider-neutral
# codes above. Every other code -- the provider refusing the message itself, an unrecognised code -- is refused for
# good; that includes an empty HTTP 401 or 403 from Meta, which its sender records as final.
RETRYABLE_CODES = frozenset(
    meta_api.TRANSIENT | meta_api.OPERATOR
    | {NETWORK_ERROR, NOT_CONFIGURED, TEMPLATE_MAPPING, HTTP_429, CREDENTIALS_REJECTED}
)
INTERNAL_FAILURE_CODES = (
    RETRYABLE_CODES | {OUTCOME_UNKNOWN, INVALID_RECIPIENT, meta_api.UNSPECIFIED_ERROR}
    | {f'HTTP_{status}' for status in range(400, 500)}
)
ACTION = 'communication.message_requeued_manually'
# An attempt whose result is not a definite refusal: the provider may have the message.
DOUBTFUL_OUTCOMES = (AttemptOutcome.UNKNOWN, AttemptOutcome.ACCEPTED)


class Verdict(TextChoices):
    ELIGIBLE = 'ELIGIBLE', 'may be requeued'
    MANUAL_ONLY = 'MANUAL_ONLY', 'confirmation requests are sent by hand'
    BEING_SENT = 'BEING_SENT', 'a sender is handling it now'
    # The provider (Meta or another) may have it; the name is kept from when Meta was the only provider.
    META_HAS_IT = 'META_HAS_IT', 'historical provider acceptance evidence'
    UNKNOWN_OUTCOME = 'UNKNOWN_OUTCOME', 'unknown outcome: check WhatsApp'
    DOUBTFUL_HISTORY = 'DOUBTFUL_HISTORY', 'an earlier try is unknown or was accepted: check WhatsApp'
    INVALID_NUMBER = 'INVALID_NUMBER', 'not a WhatsApp number'
    WINDOW_CLOSED = 'WINDOW_CLOSED', 'its sending window has closed'
    LIMIT_REACHED = 'LIMIT_REACHED', 'had all the tries it may have'
    REFUSED_FOR_GOOD = 'REFUSED_FOR_GOOD', 'the provider refused the message itself: fix the cause first'


def failed_messages():
    """The Failed messages, oldest failure first, each with the facts the verdict needs counted in one query."""
    return Message.objects.filter(status=MessageStatus.FAILED).select_related('template').annotate(
        tries=Count('attempts', distinct=True),
        doubtful=Count('attempts', filter=Q(attempts__outcome__in=DOUBTFUL_OUTCOMES), distinct=True),
        reports=Count('status_events', distinct=True),
    ).order_by('failed_at', 'pk')


def facts(message):
    """(tries, doubtful tries, provider reports) of ``message``: as annotated by failed_messages(), else counted."""
    if hasattr(message, 'tries'):
        return message.tries, message.doubtful, message.reports
    return (message.attempts.count(), message.attempts.filter(outcome__in=DOUBTFUL_OUTCOMES).count(),
            message.status_events.count())


def verdict(message, now=None):
    """
    Whether Failed ``message`` may be put back, and if not why not -- a Verdict. For automated messages,
    uncertainty is judged
    from three independent sources (the message's own record, every try's result, the provider's reports): any hint
    that the provider may have the message makes it ineligible.
    """
    now = now or timezone.now()
    if message.template.step not in AUTOMATED_MESSAGE_STEPS:
        return Verdict.MANUAL_ONLY
    tries, doubtful, reports = facts(message)
    if message.claimed_at is not None:
        return Verdict.BEING_SENT
    if message.has_handoff_evidence or reports:
        return Verdict.META_HAS_IT
    if message.failure_code == OUTCOME_UNKNOWN:
        return Verdict.UNKNOWN_OUTCOME
    if doubtful:
        return Verdict.DOUBTFUL_HISTORY
    if message.failure_code == INVALID_RECIPIENT:
        return Verdict.INVALID_NUMBER
    if message.send_before is not None and message.send_before <= now:
        return Verdict.WINDOW_CLOSED
    # The sender counts its tries from the attempt rows; the message keeps a count too. The higher is believed.
    if max(tries, message.attempt_count) >= ATTEMPT_CEILING:
        return Verdict.LIMIT_REACHED
    if message.failure_code not in RETRYABLE_CODES:
        return Verdict.REFUSED_FOR_GOOD
    return Verdict.ELIGIBLE


def normalised(identifier):
    """``identifier`` as ids are kept (lower-case UUID); anything that is not a UUID is left as typed, to be refused."""
    try:
        return str(uuid.UUID(str(identifier).strip()))
    except ValueError:
        return str(identifier).strip()


def operator_context():
    """Where the command ran, as far as is known: never anything secret."""
    try:
        os_user = getpass.getuser()
    except Exception:  # No passwd entry for the uid in a container is common.
        os_user = 'unknown'
    return {'os_user': os_user, 'host': socket.gethostname()}


class Command(BaseCommand):
    help = 'List the WhatsApp messages that failed, and put refused ones back to be tried again.'

    def add_arguments(self, parser):
        parser.add_argument('--requeue', nargs='+', metavar='ID', help='Put these Failed messages back to Pending.')
        parser.add_argument('--requeue-failed', action='store_true', help='Put every message that may be put back.')
        parser.add_argument('--apply', action='store_true', help='Actually change them (otherwise a dry run).')
        parser.add_argument(
            '--by', metavar='EMAIL',
            help='Optional. The email of an active account, recorded in the audit entry as who did this. '
                 'A declared identity, NOT independently authenticated: the command only checks the account exists. '
                 'Without it the entry carries only the shell\'s user and host.')

    def handle(self, *args, **options):
        now = timezone.now()
        self.stdout.write('By status: ' + message_status_counts(Message.objects.all()))
        verdicts = {}
        for message in failed_messages():
            verdicts[str(message.pk)] = verdict(message, now)
            code = message.failure_code
            if code not in INTERNAL_FAILURE_CODES:
                # Meta's own codes are shown when known; any other stored value as META_ERROR, never echoed.
                code = meta_api.safe_error_code(code)
            self.stdout.write(
                f'{message.pk} {message.template_id} tries={max(message.tries, message.attempt_count)}/{ATTEMPT_CEILING} '
                f'code={code} [{verdicts[str(message.pk)].label}]'
            )
        wanted = {normalised(identifier) for identifier in options['requeue'] or []}
        if options['requeue_failed']:
            wanted |= {pk for pk, found in verdicts.items() if found == Verdict.ELIGIBLE}
        if not wanted:
            return
        eligible = sorted(pk for pk in wanted if verdicts.get(pk) == Verdict.ELIGIBLE)
        for pk in sorted(wanted - set(eligible)):
            why = verdicts[pk].label if pk in verdicts else 'not a Failed message'
            self.stdout.write(self.style.WARNING(f'{pk}: not requeued ({why}).'))
        if not options['apply']:
            self.stdout.write(f'Dry run: would requeue {len(eligible)} message(s). Add --apply to do it.')
            return
        operator = self._operator(options['by'])
        context = operator_context()
        done = 0
        for pk in eligible:
            done += self._requeue(pk, operator, context)
        self.stdout.write(self.style.SUCCESS(f'Requeued {done} message(s); the dispatcher picks them up within a minute.'))

    def _operator(self, email):
        """The account named by --by, checked before anything changes; None when no one is named."""
        if not email:
            self.stdout.write(self.style.WARNING(
                'No --by given: the audit record will name only the shell\'s user and host.'))
            return None
        account = User.objects.filter(email__iexact=email.strip(), is_active=True).first()
        if account is None:
            raise CommandError(f'--by {email!r}: no active account with that email. Nothing was changed.')
        return account

    def _requeue(self, pk, operator, context):
        """Put message ``pk`` back, with its audit record, in one transaction; returns 1 if it did, else 0."""
        with transaction.atomic():
            # Locked, and judged again on what it is now: a sender may have moved it since it was listed.
            message = Message.objects.select_for_update(of=('self',)).select_related('template').filter(
                pk=pk, status=MessageStatus.FAILED,
            ).first()
            if message is None:
                return 0
            found = verdict(message)
            if found != Verdict.ELIGIBLE:
                self.stdout.write(self.style.WARNING(f'{pk}: not requeued ({found.label}).'))
                return 0
            tries, _doubtful, _reports = facts(message)
            previous_code = message.failure_code
            message.status = MessageStatus.PENDING
            message.failed_at = None
            message.failure_code = ''
            message.failure_reason = ''
            message.next_attempt_at = None
            message.save(update_fields=['status', 'failed_at', 'failure_code', 'failure_reason', 'next_attempt_at',
                                        'updated_at'])
            # Ids, codes and counts only: no credential, no phone number, no message text, no failure text.
            entry = log_activity(
                action=ACTION,
                entity_type='communication_message',
                entity_id=message.pk,
                entity_label=message.template_id,
                changes={'status': {'old': MessageStatus.FAILED, 'new': MessageStatus.PENDING}},
                context={
                    'message_id': str(message.pk),
                    'booking_type': 'DEMO' if message.demo_booking_id else 'DIAGNOSTIC',
                    'booking_id': str(message.demo_booking_id or message.diagnostic_booking_id),
                    'previous_failure_code': previous_code,
                    'tries_so_far': max(tries, message.attempt_count),
                    'via': 'manage.py communication_messages',
                    **context,
                },
                actor=operator,
            )
            if entry is None:
                # log_activity gives up quietly; an audit record that did not get written must not let the change stand.
                raise CommandError('The Activity Log could not be written, so the message was not requeued. '
                                   'Nothing further was changed.')
        return 1
