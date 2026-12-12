"""
Learn login details on WhatsApp: the student's username and temporary
password, sent to the mobile number on their profile (the parent's WhatsApp
number, taken from the lead at enrollment).

Two ways a message is written, one way it is sent:

* An administrator presses Send WhatsApp (or Resend Invitation) on the
  Invitations page: the configured template is previewed with the password
  masked (preview), confirmed, then written and sent at once (send_manual).
* A credentials event whose trigger has auto_send on -- an enrollment's
  invitation created, a pending account's temporary password regenerated, an
  activated account's password reset -- writes a queued message in the very
  transaction that issued the credentials (credentials_issued); the
  dispatcher sends it within a minute (run_dispatch, Celery beat).

Both go through send_message, which hands the message to the WhatsApp
provider booking messages use (communications.providers), behind the same
safety gate (communications.safety: sending switched on, a provider
configured, the number allow-listed), with the same retry timings and the same
rule for an unknown outcome (communications.sending): a refusal the provider
marks retryable is tried again after 1, 5 and 15 minutes; a send whose outcome
nobody knows is Failed as OUTCOME_UNKNOWN and never sent again by itself.

The password. It is never stored with a message, logged or put in a task's
arguments: a message keeps its text with the password masked, and the
password is read from the sealed credentials (credentials.reveal_credentials)
under the account and invitation locks, only while the message is handed to
the provider. It goes to the provider exactly as issued (``verbatim``): the
plain-text cleaning other values get would swap its "_" for a look-alike.

Duplicates. At most one message per invitation is queued and one is being
sent (database constraints); a trigger's message carries a dedupe key --
event, invitation and password -- so the same event never writes two; and an
administrator must confirm a resend explicitly when these login details were
already sent, or may have been (an unknown outcome). A queued message whose
password was replaced, whose student already set their own password, or whose
trigger was switched off is cancelled instead of sent.

Delivery. Sent means the provider accepted the message: delivery receipts
are not collected (communications.webhooks was removed), exactly as for
booking messages.
"""
import logging
import re
import time
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from activity.utils import log_activity
from bookings.booking_service import BUSY_SQLSTATES, _set_lock_timeout
from communications.formatting import InvalidWhatsAppNumber, whatsapp_text, whatsapp_value, whatsapp_number
from communications.models import AttemptOutcome
from communications.providers import get_provider
from communications.providers import interakt, meta_templates
from communications.providers.base import OutgoingMessage
from communications.rendering import PLACEHOLDER, placeholders
from communications.safety import SendBlock, allowed_recipients, sending_block, sending_block_for_all
from communications.sending import ERROR_TEXT_LIMIT, MAX_ATTEMPTS, RETRY_DELAYS, STUCK_AFTER, _attempt_result

from .credentials import CredentialUnavailable, reveal_credentials
from .models import (
    QUEUED_MESSAGE_STATUSES,
    Invitation,
    InvitationMessage,
    InvitationMessageCancelReason,
    InvitationMessageStatus,
    InvitationMessageTemplate,
    InvitationMessageTrigger,
    MessageEvent,
)

logger = logging.getLogger(__name__)
User = get_user_model()

# ------------------------------------------------------------------ templates

# The placeholders a login-details template may use.
VARIABLES = ('student_name', 'student_code', 'username', 'temporary_password', 'learn_url')
# Values that go to the provider exactly as they are: a password, a username and a link the student types or opens.
VERBATIM = ('username', 'temporary_password', 'learn_url')
# What stands for the password in a preview and in the message kept on record.
PASSWORD_MASK = '••••••••'
# What Meta (and so Interakt) takes of a template's body.
BODY_LIMIT = meta_templates.BODY_LIMIT

STUDENT_INVITATION = 'STUDENT_INVITATION'
STUDENT_PASSWORD_RESET = 'STUDENT_PASSWORD_RESET'
# The wording approved in Interakt as student_invitation and student_password_reset, word for word. A
# provider takes the values by position, in the order the placeholders first appear here
# (meta_templates.template_ref): {{1}} username, {{2}} password, {{3}} Learn URL for the invitation;
# {{1}} student name, {{2}} username, {{3}} temporary password, {{4}} Learn URL for the reset.
DEFAULT_TEMPLATES = {
    STUDENT_INVITATION: ('Learn invitation', (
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
    )),
    STUDENT_PASSWORD_RESET: ('Learn password reset', (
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
    )),
}
# Each trigger's template as seeded; all off until an administrator switches one on.
DEFAULT_TRIGGERS = {
    MessageEvent.INVITATION_CREATED: STUDENT_INVITATION,
    MessageEvent.CREDENTIALS_REGENERATED: STUDENT_INVITATION,
    MessageEvent.PASSWORD_RESET: STUDENT_PASSWORD_RESET,
}
# Invitations an enabled "Invitation created" trigger sends for: an enrollment's. A bulk legacy import or
# transition (students.legacy_import, issue_learn_credentials) never messages every student it touches.
AUTO_SEND_SOURCES = ('INITIAL_SALE',)


def ensure_defaults(using='default'):
    """The seeded templates and triggers, written only where missing -- never over an administrator's edits."""
    for key, (name, body) in DEFAULT_TEMPLATES.items():
        InvitationMessageTemplate.objects.using(using).get_or_create(key=key, defaults={'name': name, 'body': body})
    for event, key in DEFAULT_TRIGGERS.items():
        InvitationMessageTrigger.objects.using(using).get_or_create(event=event, defaults={'template_id': key})


def template_problems(body):
    """What makes ``body`` unusable as a login-details template, as sentences; none when it is fine."""
    problems = []
    if not (body or '').strip():
        return ['The message is empty.']
    unknown = [name for name in placeholders(body) if name not in VARIABLES]
    if unknown:
        problems.append(f'Unknown placeholders: {", ".join(unknown)}. '
                        f'Use {", ".join("{{%s}}" % name for name in VARIABLES)}.')
    malformed = [match.group(0) for match in re.finditer(r'\{\{[^}]*\}\}', body) if not PLACEHOLDER.fullmatch(match.group(0))]
    if malformed:
        problems.append(f'Not a placeholder: {", ".join(malformed)}.')
    if re.match(r'\s*\{\{', body) or re.search(r'\}\}\s*$', body):
        problems.append('A placeholder at the very start or end of the message: WhatsApp templates refuse it.')
    if len(whatsapp_text(body)) > BODY_LIMIT:
        problems.append(f'The message is {len(whatsapp_text(body))} characters; WhatsApp templates take at most {BODY_LIMIT}.')
    return problems


def sample_values():
    """Values a template is previewed with when no student is in view (the Django admin)."""
    return {'student_name': 'Aarav Menon', 'student_code': 'EDP00123', 'username': 'edp00123',
            'temporary_password': PASSWORD_MASK, 'learn_url': learn_url() or 'https://learn.example'}


def learn_url():
    """Where students sign in to Learn: settings.LEARN_URL, as the environment sets it."""
    return (getattr(settings, 'LEARN_URL', '') or '').strip()


def render(body, values):
    """
    ``body`` filled from ``values`` as WhatsApp shows it: its **bold** as
    WhatsApp's, each value plain text but the VERBATIM ones, which go as they
    are. MissingValue for a placeholder with no value -- never a blank.
    """
    def value(match):
        name = match.group(1)
        text = values.get(name)
        if not isinstance(text, str) or not text.strip():
            raise MissingValue(name)
        return text.strip() if name in VERBATIM else whatsapp_value(text)

    return PLACEHOLDER.sub(value, whatsapp_text(body))


class MissingValue(Exception):
    def __init__(self, name):
        super().__init__(f'No value for {name}.')
        self.name = name


# ------------------------------------------------------------------ state

@dataclass(frozen=True)
class Problem:
    """Why a message cannot be sent now; ``status`` is the HTTP status the API refuses with."""
    code: str
    message: str
    status: int = 409


NO_ACCOUNT = Problem('CREDENTIALS_UNAVAILABLE', 'This invitation has no Learn account yet.', 404)
SAFETY_PROBLEMS = {
    SendBlock.SENDING_DISABLED: 'WhatsApp sending is switched off (COMMUNICATIONS_SENDING_ENABLED).',
    SendBlock.NO_PROVIDER: 'No WhatsApp provider is configured (COMMUNICATIONS_WHATSAPP_PROVIDER).',
    SendBlock.MISCONFIGURED: 'The WhatsApp settings are incomplete or invalid; run manage.py check for details.',
    SendBlock.INVALID_RECIPIENT: "The student's mobile number is not an international WhatsApp number "
                                 '(+, the country code, then the number).',
    SendBlock.RECIPIENT_NOT_ALLOWED: "The student's mobile number is not on the WhatsApp recipient allow-list "
                                     '(COMMUNICATIONS_RECIPIENT_ALLOWLIST).',
}


def current_event(invitation):
    """The credentials event whose template carries ``invitation``'s current temporary password."""
    if invitation.status == 'ACCEPTED':
        return MessageEvent.PASSWORD_RESET
    if invitation.password_reset_at:
        return MessageEvent.CREDENTIALS_REGENERATED
    return MessageEvent.INVITATION_CREATED


def has_temporary_password(invitation):
    """Whether ``invitation``'s account still has a temporary password to send (reveal's rule, without decrypting)."""
    return bool(invitation.status in ('PENDING', 'ACCEPTED') and invitation.account_id and invitation.student_id
                and invitation.student.profile_id == invitation.account_id
                and invitation.credential_ciphertext and invitation.account.must_change_password)


def recipient_of(invitation):
    """
    The number the login details go to: the student's mobile number -- the
    parent's WhatsApp number, from the lead at enrollment -- as "+<digits>"
    when it is an international number, else as their profile holds it.
    """
    phone = ((invitation.student.mobile_number if invitation.student_id else '') or '').strip()
    try:
        return f'+{whatsapp_number(phone)}'
    except InvalidWhatsAppNumber:
        return phone


def mapping_problem(provider, template):
    """
    Why ``provider`` has no approved template for ``template``'s current
    wording -- a Problem -- or None. Built offline, with sample values: no call is made.
    """
    if provider.name not in (interakt.PROVIDER_NAME, 'meta'):
        return None
    values = {**sample_values(), 'temporary_password': 'sample-password'}
    outgoing = OutgoingMessage(
        message_id='preview', to='0', text='', template_key=template.key, variables=values,
        provider_ref=dict((template.provider_refs or {}).get(provider.name, {}) or {}), body=template.body,
        template_version=template.version, verbatim=VERBATIM,
    )
    try:
        if provider.name == interakt.PROVIDER_NAME:
            interakt.send_payload(outgoing)
        else:
            meta_templates.send_payload(outgoing)
    except meta_templates.TemplateMappingError as exc:
        setting = f'COMMUNICATIONS_INTERAKT_TEMPLATE_{template.key}' if provider.name == interakt.PROVIDER_NAME else None
        hint = (f' Set {setting} to its approved code name.' if setting and template.version == 1
                else f' Name the approved template for version {template.version} in its provider_refs.')
        return Problem('TEMPLATE_NOT_APPROVED', f'No approved WhatsApp template for "{template.name}": {exc}{hint}')
    return None


def message_problem(invitation, template, provider=None):
    """
    Why ``invitation``'s login details cannot be sent now, as a Problem, or
    None -- the account, the number, the template, then the safety gate.
    Duplicates are duplicate_of's.
    """
    if not invitation.account_id or not invitation.student_id:
        return NO_ACCOUNT
    if not has_temporary_password(invitation):
        if invitation.status == 'ACCEPTED':
            return Problem('CREDENTIALS_ACTIVATED', 'The student has already set their own password, so there is no '
                                                    'temporary password to send. Reset the password first.')
        return Problem('CREDENTIALS_UNAVAILABLE', 'There is no temporary password to send. Reset the password first.')
    if template is None:
        return Problem('TEMPLATE_MISSING', 'No WhatsApp template is configured for these login details.')
    problems = template_problems(template.body)
    if problems:
        return Problem('TEMPLATE_INVALID', f'The "{template.name}" template cannot be used: {" ".join(problems)}')
    phone = recipient_of(invitation)
    if not phone:
        return Problem('NO_MOBILE_NUMBER', "The student's profile has no mobile number to send WhatsApp to.")
    provider = provider or get_provider()
    block = sending_block(phone, provider)
    if block:
        return Problem(block, SAFETY_PROBLEMS[block])
    return mapping_problem(provider, template)


def duplicate_of(invitation, messages=None):
    """
    Why sending ``invitation``'s login details again needs an explicit resend
    -- a Problem -- or None: they are queued already (never sent twice, not
    even on a resend), were sent, or may have been (an unknown outcome).
    """
    messages = list(messages if messages is not None else invitation.whatsapp_messages.all())
    if any(message.status in QUEUED_MESSAGE_STATUSES for message in messages):
        return Problem('ALREADY_QUEUED', 'A WhatsApp message with these login details is already queued or being sent.')
    current = [message for message in messages if message.credentials_issued_at == invitation.password_reset_at]
    sent = [message.sent_at for message in current if message.status == InvitationMessageStatus.SENT]
    if sent:
        return Problem('ALREADY_SENT', f'These login details were already sent on WhatsApp ({_when(max(sent))}). '
                                       'Sending again sends the same details a second time.')
    unknown = [message for message in current
               if message.status == InvitationMessageStatus.FAILED and message.failure_code == 'OUTCOME_UNKNOWN']
    if unknown:
        return Problem('OUTCOME_UNKNOWN', 'The last send may have reached the student: WhatsApp did not confirm '
                                          'whether it took it. Check with the student before sending again.')
    return None


def _when(moment):
    return timezone.localtime(moment).strftime('%d %b %Y, %I:%M %p')


@sensitive_variables()
def masked_text(invitation, template):
    """``template`` filled for ``invitation`` with the password masked, or None when it cannot be filled."""
    if template is None or template_problems(template.body) or not invitation.account_id or not invitation.student_id:
        return None
    try:
        return render(template.body, values_for(invitation, PASSWORD_MASK))
    except MissingValue:
        return None


@sensitive_variables('password')
def values_for(invitation, password):
    return {
        'student_name': (invitation.student.full_name or '').strip(),
        'student_code': invitation.student.student_code,
        'username': invitation.account.username,
        'temporary_password': password,
        'learn_url': learn_url(),
    }


def template_for(event):
    trigger = InvitationMessageTrigger.objects.select_related('template').filter(event=event).first()
    return trigger.template if trigger else None


def preview(invitation):
    """
    What Send WhatsApp would send for ``invitation`` now: the template, the
    message with the password masked, the number, and why it cannot go
    (``problem``) or needs an explicit resend (``duplicate``).
    """
    event = current_event(invitation)
    template = template_for(event)
    messages = list(invitation.whatsapp_messages.all())
    problem = message_problem(invitation, template)
    duplicate = duplicate_of(invitation, messages) if invitation.account_id else None
    return {
        'event': event.value,
        'event_label': event.label,
        'template': {'key': template.key, 'name': template.name, 'version': template.version} if template else None,
        'recipient': recipient_of(invitation) or None,
        'preview': masked_text(invitation, template),
        'problem': _problem_data(problem),
        'duplicate': _problem_data(duplicate),
        'whatsapp': summary(invitation, messages),
    }


def _problem_data(problem):
    return {'code': problem.code, 'message': problem.message} if problem else None


# ------------------------------------------------------------------ list summary

def summary(invitation, messages):
    """
    Where ``invitation``'s WhatsApp stands, for the list: QUEUED while a
    message waits or is being sent, SENT once its current login details were
    sent, FAILED when the last try of them failed, NOT_SENT otherwise -- and
    how many of its messages went and wait.
    """
    queued = [message for message in messages if message.status in QUEUED_MESSAGE_STATUSES]
    sent = [message for message in messages if message.status == InvitationMessageStatus.SENT]
    current = sorted((message for message in messages if message.credentials_issued_at == invitation.password_reset_at
                      and message.status != InvitationMessageStatus.CANCELLED), key=lambda message: message.created_at)
    failure = None
    if queued:
        status = 'QUEUED'
    elif any(message.status == InvitationMessageStatus.SENT for message in current):
        status = 'SENT'
    elif current and current[-1].status == InvitationMessageStatus.FAILED:
        status, failure = 'FAILED', current[-1].failure_reason or current[-1].failure_code
    else:
        status = 'NOT_SENT'
    return {
        'status': status,
        'sent_count': len(sent),
        'queued_count': len(queued),
        'last_sent_at': max((message.sent_at for message in sent), default=None),
        'failure_reason': failure,
    }


def summaries(invitations):
    """summary() of each of ``invitations``, by invitation id, from one query."""
    by_invitation = {invitation.pk: [] for invitation in invitations}
    for message in InvitationMessage.objects.filter(invitation_id__in=list(by_invitation)).only(
        'invitation_id', 'status', 'credentials_issued_at', 'sent_at', 'failure_code', 'failure_reason', 'created_at',
    ):
        by_invitation[message.invitation_id].append(message)
    return {invitation.pk: summary(invitation, by_invitation[invitation.pk]) for invitation in invitations}


# ------------------------------------------------------------------ writing messages

class Refused(Exception):
    def __init__(self, problem):
        super().__init__(problem.message)
        self.problem = problem


def _locked_invitation(invitation_id):
    """``invitation_id`` with its account and then itself locked -- the order reveal, regenerate and activation take."""
    invitation = Invitation.objects.filter(pk=invitation_id).first()
    if invitation is None or not invitation.account_id:
        return None
    User.objects.select_for_update().filter(pk=invitation.account_id).first()
    return Invitation.objects.select_for_update(of=('self',)).select_related('account', 'student').get(pk=invitation_id)


def send_manual(invitation_id, actor, *, resend=False, template_version=None, request=None):
    """
    An administrator's Send WhatsApp: check, write and send ``invitation_id``'s
    login details now. Raises Refused for what stops it (nothing written);
    otherwise returns (message, SendReport) -- the message as the send left it.
    """
    with transaction.atomic():
        _set_lock_timeout()
        invitation = _locked_invitation(invitation_id)
        if invitation is None:
            raise Refused(NO_ACCOUNT)
        template = template_for(current_event(invitation))
        problem = message_problem(invitation, template)
        if problem:
            raise Refused(problem)
        if template_version is not None and template_version != template.version:
            raise Refused(Problem('TEMPLATE_CHANGED', 'The template was changed after the preview was shown. '
                                                      'Look at the new preview before sending.'))
        duplicate = duplicate_of(invitation)
        if duplicate and (duplicate.code == 'ALREADY_QUEUED' or not resend):
            raise Refused(duplicate)
        try:
            with transaction.atomic():
                message = InvitationMessage.objects.create(
                    invitation=invitation, event=MessageEvent.MANUAL, template=template,
                    template_version=template.version, credentials_issued_at=invitation.password_reset_at,
                    resend=bool(duplicate), recipient_phone=recipient_of(invitation),
                    body=masked_text(invitation, template) or '', requested_by=actor,
                )
        except IntegrityError:
            raise Refused(duplicate_of(invitation) or Problem('ALREADY_QUEUED', 'A WhatsApp message is already queued.')) from None
    report = send_message(message.pk, triggered_by=actor, request=request)
    message.refresh_from_db()
    return message, report


def credentials_issued(invitation, event, actor=None):
    """
    ``invitation`` was given new credentials by ``event`` (in the caller's
    transaction, which holds it): queued messages carrying an older password
    are cancelled, and -- when ``event``'s trigger sends by itself -- its
    message is queued for the dispatcher. Never raises: the enrollment,
    regeneration or reset goes on whatever happens here (logged).
    """
    try:
        with transaction.atomic():
            return _credentials_issued(invitation, event, timezone.now())
    except Exception:
        logger.exception('Invitation %s: the WhatsApp trigger for %s could not run.', invitation.pk, event)
        return None


def _credentials_issued(invitation, event, now):
    _cancel(InvitationMessage.objects.filter(invitation=invitation, status=InvitationMessageStatus.PENDING).exclude(
        credentials_issued_at=invitation.password_reset_at), InvitationMessageCancelReason.SUPERSEDED, now)
    trigger = InvitationMessageTrigger.objects.select_related('template').filter(event=event).first()
    if trigger is None or not trigger.auto_send:
        return None
    if event == MessageEvent.INVITATION_CREATED and (invitation.extra_data or {}).get('source') not in AUTO_SEND_SOURCES:
        return None
    stamp = invitation.password_reset_at.isoformat() if invitation.password_reset_at else 'first'
    try:
        with transaction.atomic():
            message = InvitationMessage.objects.create(
                invitation=invitation, event=event, template=trigger.template,
                template_version=trigger.template.version, credentials_issued_at=invitation.password_reset_at,
                recipient_phone=recipient_of(invitation), body=masked_text(invitation, trigger.template) or '',
                dedupe_key=f'{event}:{invitation.pk}:{stamp}',
            )
    except IntegrityError:
        # This event's message exists already (a retried event), or another is queued: nothing is written twice.
        return None
    _log('invitation.whatsapp_queued', message, invitation)
    return message


def _cancel(messages, reason, now):
    return messages.update(status=InvitationMessageStatus.CANCELLED, cancel_reason=reason, cancelled_at=now,
                           next_attempt_at=None, updated_at=now)


# ------------------------------------------------------------------ sending

@dataclass(frozen=True)
class SendReport:
    outcome: str
    detail: str = ''


@dataclass(frozen=True)
class _Claim:
    message_id: object
    provider: object
    outgoing: OutgoingMessage
    claimed_at: object


OUTCOME_TEXT = {
    'SENT': 'Sent: WhatsApp accepted the message.',
    'RETRYING': 'WhatsApp refused it for now; it is tried again automatically.',
    'FAILED': 'WhatsApp refused the message.',
    'UNKNOWN': 'WhatsApp did not confirm whether it took the message. It is not sent again by itself.',
    'CANCELLED': 'Not sent: it is no longer needed.',
    'BLOCKED': 'Held back by the WhatsApp settings; it stays queued.',
    'BUSY': 'It is being handled right now; it stays queued.',
    'NOT_PENDING': 'Already handled.',
    'NOT_DUE': 'Not due yet.',
    'NOT_FOUND': 'No such message.',
}
RECORD_TRIES = 3


def send_message(message_id, triggered_by=None, request=None, now=None):
    """
    Hand queued message ``message_id`` to the WhatsApp provider now, as
    communications.sending does a booking's: claimed under locks with every
    check made again, sent with no lock held, its result recorded. Returns a
    SendReport. ``triggered_by`` is the administrator who asked (None: the
    dispatcher). The password lives only in this call.
    """
    claim = _claim(message_id, now or timezone.now())
    if isinstance(claim, SendReport):
        return claim
    started_at = timezone.now()
    try:
        result, error = claim.provider.send(claim.outgoing, timeout=settings.COMMUNICATIONS_PROVIDER_TIMEOUT), None
    except Exception as exc:  # The provider may or may not have taken the message.
        result, error = None, exc
    claim = _Claim(claim.message_id, claim.provider, None, claim.claimed_at)  # Let the password go.
    for number in range(1, RECORD_TRIES + 1):
        try:
            return _record(claim, result, error, started_at, now or timezone.now(), triggered_by, request)
        except OperationalError as exc:
            if getattr(exc.__cause__, 'sqlstate', None) not in BUSY_SQLSTATES or number == RECORD_TRIES:
                logger.error('Invitation message %s: the result could not be recorded; recovery will mark it unknown.',
                             claim.message_id)
                raise
            time.sleep(0.2 * number)


@sensitive_variables()
def _claim(message_id, now):
    try:
        with transaction.atomic():
            _set_lock_timeout()
            found = InvitationMessage.objects.filter(pk=message_id).values_list('invitation_id', flat=True).first()
            if found is None:
                return SendReport('NOT_FOUND')
            invitation = _locked_invitation(found)
            message = InvitationMessage.objects.select_for_update(of=('self',), skip_locked=True).select_related(
                'template').filter(pk=message_id).first()
            if message is None:
                return SendReport('BUSY')
            if message.status != InvitationMessageStatus.PENDING or message.claimed_at is not None:
                return SendReport('NOT_PENDING')
            if message.next_attempt_at and message.next_attempt_at > now:
                return SendReport('NOT_DUE')
            if invitation is None:
                return _close_unsendable(message, None, InvitationMessageCancelReason.NO_CREDENTIALS, now)
            reason = _stale(message, invitation)
            if reason:
                return _close_unsendable(message, invitation, reason, now)
            if InvitationMessage.objects.filter(invitation=invitation, status=InvitationMessageStatus.SENDING).exists():
                return SendReport('BUSY')
            # The wording and number as they are now: an edited template or a corrected number goes.
            template = InvitationMessageTemplate.objects.get(pk=message.template_id) if message.event == MessageEvent.MANUAL \
                else template_for(message.event) or message.template
            message.recipient_phone = recipient_of(invitation)
            provider = get_provider()
            block = sending_block(message.recipient_phone, provider) if message.recipient_phone else SendBlock.INVALID_RECIPIENT
            if block == SendBlock.INVALID_RECIPIENT:
                return _fail_now(message, invitation, 'INVALID_RECIPIENT', SAFETY_PROBLEMS[block] if message.recipient_phone
                                 else "The student's profile has no mobile number.", now)
            if block:
                return SendReport('BLOCKED', block)
            problems = template_problems(template.body)
            if problems:
                return _fail_now(message, invitation, 'TEMPLATE_INVALID', ' '.join(problems), now)
            try:
                password = reveal_credentials(invitation)
            except CredentialUnavailable:
                return _fail_now(message, invitation, 'CREDENTIALS_UNREADABLE',
                                 'The stored temporary password cannot be read (LEARN_INVITATION_KEYS). '
                                 'Reset the password, then send again.', now)
            if password is None:
                return _close_unsendable(message, invitation, InvitationMessageCancelReason.NO_CREDENTIALS, now)
            values = values_for(invitation, password)
            try:
                text = render(template.body, values)
                masked = render(template.body, {**values, 'temporary_password': PASSWORD_MASK})
            except MissingValue as exc:
                return _fail_now(message, invitation, 'MISSING_VALUE', f'{exc} Complete the student profile.', now)
            outgoing = OutgoingMessage(
                message_id=str(message.pk), to=whatsapp_number(message.recipient_phone), text=text,
                template_key=template.key, variables=values,
                provider_ref=dict((template.provider_refs or {}).get(provider.name, {}) or {}),
                body=template.body, template_version=template.version, verbatim=VERBATIM,
            )
            message.template, message.template_version, message.body = template, template.version, masked
            message.status, message.claimed_at, message.provider = InvitationMessageStatus.SENDING, now, provider.name
            message.save()
    except OperationalError as exc:
        if getattr(exc.__cause__, 'sqlstate', None) in BUSY_SQLSTATES:
            return SendReport('BUSY')
        raise
    except InvalidWhatsAppNumber:  # sending_block checked it; never reached.
        return SendReport('BLOCKED', SendBlock.INVALID_RECIPIENT)
    return _Claim(message_id=message.pk, provider=provider, outgoing=outgoing, claimed_at=now)


def _stale(message, invitation):
    """Why queued ``message`` must no longer go -- an InvitationMessageCancelReason -- or ''."""
    if message.credentials_issued_at != invitation.password_reset_at:
        return InvitationMessageCancelReason.SUPERSEDED
    if not has_temporary_password(invitation):
        return (InvitationMessageCancelReason.ACTIVATED if invitation.status == 'ACCEPTED' and invitation.account_id
                and not invitation.account.must_change_password else InvitationMessageCancelReason.NO_CREDENTIALS)
    if message.event != MessageEvent.MANUAL:
        trigger = InvitationMessageTrigger.objects.filter(event=message.event).first()
        if trigger is None or not trigger.auto_send:
            return InvitationMessageCancelReason.TRIGGER_OFF
    return ''


def _close_unsendable(message, invitation, reason, now):
    message.status, message.cancel_reason, message.cancelled_at = InvitationMessageStatus.CANCELLED, reason, now
    message.next_attempt_at = None
    message.save()
    _log('invitation.whatsapp_cancelled', message, invitation, context={'reason': reason})
    return SendReport('CANCELLED', InvitationMessageCancelReason(reason).label)


def _fail_now(message, invitation, code, reason, now):
    """A failure found before any provider was asked: final, no attempt made."""
    _fail(message, code, reason, now)
    message.save()
    _log('invitation.whatsapp_failed', message, invitation, context={'error_code': code, 'attempt': message.attempt_count})
    return SendReport('FAILED', reason)


def _fail(message, code, reason, at):
    message.status, message.failed_at, message.next_attempt_at = InvitationMessageStatus.FAILED, at, None
    message.failure_code, message.failure_reason = code, reason[:ERROR_TEXT_LIMIT]


def _record(claim, result, error, started_at, now, triggered_by, request):
    """The result of a claim, in one transaction: the message as the provider left it, and the Activity Log."""
    with transaction.atomic():
        _set_lock_timeout()
        message = InvitationMessage.objects.select_for_update(of=('self',)).select_related(
            'invitation', 'invitation__student').get(pk=claim.message_id)
        outcome, code, text = _attempt_result(result, error)
        finished_at = timezone.now()
        if message.claimed_at != claim.claimed_at:
            # Recovery took it back as unknown meanwhile: an acceptance is still the truth; nothing else changes it.
            message.attempt_count += 1
            if outcome == AttemptOutcome.ACCEPTED and message.failure_code == 'OUTCOME_UNKNOWN':
                _accepted(message, result, finished_at)
            message.save()
            return SendReport('SENT' if message.status == InvitationMessageStatus.SENT else 'UNKNOWN')
        message.claimed_at = None
        message.attempt_count += 1
        context = {'attempt': message.attempt_count, 'provider': claim.provider.name}
        if outcome == AttemptOutcome.ACCEPTED:
            _accepted(message, result, finished_at)
            report = SendReport('SENT', OUTCOME_TEXT['SENT'])
            action = 'invitation.whatsapp_sent'
            context['provider_message_id'] = result.provider_message_id
        elif outcome == AttemptOutcome.UNKNOWN:
            _fail(message, 'OUTCOME_UNKNOWN', f'{text} -- WhatsApp may have taken it: check with the student before '
                                              'sending it again.', finished_at)
            report, action = SendReport('UNKNOWN', OUTCOME_TEXT['UNKNOWN']), 'invitation.whatsapp_failed'
            context['error_code'] = 'OUTCOME_UNKNOWN'
        else:
            number = message.attempt_count
            retry = result.retryable and number < MAX_ATTEMPTS
            context['error_code'] = code
            if retry:
                message.status = InvitationMessageStatus.PENDING
                message.next_attempt_at = now + RETRY_DELAYS[number - 1]
                message.failure_code, message.failure_reason = code, text
                report, action = SendReport('RETRYING', OUTCOME_TEXT['RETRYING']), 'invitation.whatsapp_retry'
                context['next_attempt_at'] = message.next_attempt_at.isoformat()
            else:
                reason = text if not result.retryable else f'{text} (refused {number} times; not tried again)'.strip()
                _fail(message, code, reason or code, finished_at)
                report, action = SendReport('FAILED', message.failure_reason), 'invitation.whatsapp_failed'
        message.save()
        _log(action, message, message.invitation, actor=triggered_by, request=request, context=context)
    logger.info('Invitation message %s: %s (attempt %s, %s).', message.pk, report.outcome, message.attempt_count,
                claim.provider.name)
    return report


def _accepted(message, result, at):
    message.status, message.provider_message_id, message.sent_at = InvitationMessageStatus.SENT, result.provider_message_id, at
    message.next_attempt_at, message.failed_at, message.failure_code, message.failure_reason = None, None, '', ''


def _log(action, message, invitation, actor=None, request=None, context=None):
    """The Activity Log entry of ``message``: ids, event and outcome only -- never the number, text or password."""
    student = invitation.student if invitation is not None and invitation.student_id else None
    log_activity(action, 'invitation', message.invitation_id, student=student,
                 entity_label=student.student_code if student else None, actor=actor, request=request,
                 context={'message_id': str(message.pk), 'event': message.event, 'resend': message.resend,
                          **(context or {})})


# ------------------------------------------------------------------ dispatcher

DISPATCH_BATCH = 100
DISPATCH_TIME_BUDGET = 45


def due_message_ids(now=None, limit=DISPATCH_BATCH):
    """Queued messages due now that nobody is sending, oldest first -- only to allowed numbers, unless all are."""
    now = now or timezone.now()
    messages = InvitationMessage.objects.filter(
        status=InvitationMessageStatus.PENDING, claimed_at__isnull=True,
    ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
    recipients = allowed_recipients()
    if recipients is not None:
        messages = messages.filter(recipient_phone__in=recipients)
    return list(messages.order_by(Coalesce('next_attempt_at', 'created_at'), 'pk').values_list('pk', flat=True)[:limit])


def cancel_stale(now=None):
    """Cancel queued messages that must no longer go, even while sending is off, so the queue stays true. Returns how many."""
    now = now or timezone.now()
    cancelled = 0
    for message_id in InvitationMessage.objects.filter(status=InvitationMessageStatus.PENDING,
                                                        claimed_at__isnull=True).values_list('pk', flat=True):
        try:
            with transaction.atomic():
                _set_lock_timeout()
                message = InvitationMessage.objects.select_for_update(of=('self',), skip_locked=True).select_related(
                    'invitation', 'invitation__account', 'invitation__student').filter(
                    pk=message_id, status=InvitationMessageStatus.PENDING).first()
                if message is None:
                    continue
                invitation = message.invitation
                reason = _stale(message, invitation) if invitation.account_id else InvitationMessageCancelReason.NO_CREDENTIALS
                if reason:
                    _close_unsendable(message, invitation, reason, now)
                    cancelled += 1
        except Exception as exc:  # One message's trouble never stops the rest.
            logger.error('Invitation message %s: stale check failed (%s).', message_id, type(exc).__name__)
    return cancelled


def recover_stuck(now=None):
    """Messages claimed for more than STUCK_AFTER with no result: Failed as OUTCOME_UNKNOWN, never sent again by themselves."""
    now = now or timezone.now()
    recovered = 0
    for message_id in InvitationMessage.objects.filter(status=InvitationMessageStatus.SENDING,
                                                        claimed_at__lt=now - STUCK_AFTER).values_list('pk', flat=True):
        with transaction.atomic():
            message = InvitationMessage.objects.select_for_update(of=('self',), skip_locked=True).select_related(
                'invitation', 'invitation__student').filter(
                pk=message_id, status=InvitationMessageStatus.SENDING, claimed_at__lt=now - STUCK_AFTER).first()
            if message is None:
                continue
            message.attempt_count += 1
            # Not claimed any more: a result that still comes is recorded as late (send_message).
            message.claimed_at = None
            _fail(message, 'OUTCOME_UNKNOWN', 'The send stopped before its outcome was known -- WhatsApp may have '
                                              'taken it: check with the student before sending it again.', now)
            message.save()
            _log('invitation.whatsapp_failed', message, message.invitation,
                 context={'error_code': 'OUTCOME_UNKNOWN', 'attempt': message.attempt_count})
            recovered += 1
    return recovered


def run_dispatch(now=None, time_budget=DISPATCH_TIME_BUDGET):
    """One dispatcher run: stale messages cancelled, stuck sends recovered, then due messages sent while the gate is open."""
    deadline = time.monotonic() + time_budget
    summary_ = {'cancelled': cancel_stale(now), 'recovered': recover_stuck(now), 'held_back': '', 'outcomes': {},
                'errors': 0}
    summary_['held_back'] = sending_block_for_all() or ''
    if summary_['held_back']:
        return summary_
    for message_id in due_message_ids(now):
        if time.monotonic() > deadline:
            break
        try:
            outcome = send_message(message_id, now=now).outcome
        except Exception:
            logger.exception('Invitation message %s could not be sent.', message_id)
            summary_['errors'] += 1
            continue
        summary_['outcomes'][outcome] = summary_['outcomes'].get(outcome, 0) + 1
    return summary_
