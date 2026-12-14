import uuid
from django.db import models
from django.conf import settings
from django.utils import timezone

class InvitationRoleChoices(models.TextChoices):
    STUDENT = 'STUDENT', 'Student'
    MENTOR = 'MENTOR', 'Mentor'
    TUTOR = 'TUTOR', 'Tutor'
    ADMIN = 'ADMIN', 'Admin'

class InvitationStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    ACCEPTED = 'ACCEPTED', 'Accepted'
    EXPIRED = 'EXPIRED', 'Expired'

class Invitation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Retained only as optional contact data for historical invitations.
    email = models.EmailField(db_index=True, blank=True)
    student = models.OneToOneField('students.Student', on_delete=models.PROTECT,
                                  null=True, blank=True, related_name='learn_invitation')
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  null=True, blank=True, related_name='learn_invitation')
    credential_ciphertext = models.TextField(blank=True, editable=False)
    # When an administrator last gave the account a temporary password
    # (credentials.regenerate_credentials): regenerated while pending, or
    # reset once activated. NULL: never.
    password_reset_at = models.DateTimeField(null=True, blank=True, editable=False)
    activated_at = models.DateTimeField(null=True, blank=True)
    role = models.CharField(
        max_length=20,
        choices=InvitationRoleChoices.choices,
        db_index=True
    )
    extra_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_invitations'
    )
    status = models.CharField(
        max_length=20,
        choices=InvitationStatusChoices.choices,
        default=InvitationStatusChoices.PENDING,
        db_index=True
    )

    class Meta:
        db_table = 'whitelisted_emails'
        verbose_name = 'Invitation'
        verbose_name_plural = 'Invitations'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.email} ({self.role}) - {self.status}"


# ------------------------------------------------------- WhatsApp login details
#
# Learn login details sent to the student's WhatsApp (invitations.whatsapp):
# by an administrator from the Invitations page, or by an enabled trigger when
# credentials are issued. Booking messages live in communications, whose rows
# belong to a booking by constraint; these belong to an invitation. Both go
# through the same provider, safety gate and formatting (communications).

class MessageEvent(models.TextChoices):
    """What wrote an invitation message: an administrator, or the credentials event of an enabled trigger."""
    MANUAL = 'MANUAL', 'Sent by an administrator'
    INVITATION_CREATED = 'INVITATION_CREATED', 'Invitation created'
    CREDENTIALS_REGENERATED = 'CREDENTIALS_REGENERATED', 'Temporary password regenerated'
    PASSWORD_RESET = 'PASSWORD_RESET', 'Password reset'


# The events a trigger can send on: everything but an administrator's own send.
TRIGGER_EVENTS = (MessageEvent.INVITATION_CREATED, MessageEvent.CREDENTIALS_REGENERATED, MessageEvent.PASSWORD_RESET)


class InvitationMessageTemplate(models.Model):
    """
    The wording of one login-details message, {{placeholders}} and all
    (invitations.whatsapp.VARIABLES). Edited in the Django admin; each change
    of wording raises ``version``, and a version after the first goes only
    through a provider template named for it in ``provider_refs`` -- never
    through the one approved for earlier wording.
    """
    key = models.CharField(max_length=40, primary_key=True)
    name = models.CharField(max_length=100)
    body = models.TextField()
    version = models.PositiveIntegerField(default=1, editable=False)
    # The provider's approved template, per provider: {"interakt": {"name": ...}, "meta": {...}}.
    provider_refs = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    # NULL for the wording seeded with the app.
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', editable=False)

    class Meta:
        db_table = 'invitation_message_templates'
        verbose_name = 'Invitation WhatsApp template'
        verbose_name_plural = 'Invitation WhatsApp templates'
        ordering = ['key']
        constraints = [
            models.CheckConstraint(condition=models.Q(version__gte=1), name='invitation_message_templates_from_one'),
        ]

    def __str__(self):
        return f'{self.name} (v{self.version})'


class InvitationMessageTrigger(models.Model):
    """One credentials event: the template its message is written from, and whether it is sent by itself."""
    event = models.CharField(max_length=30, primary_key=True,
                             choices=[(event.value, event.label) for event in TRIGGER_EVENTS])
    template = models.ForeignKey(InvitationMessageTemplate, on_delete=models.PROTECT, related_name='triggers')
    # Off by default: the message is then only sent by an administrator.
    auto_send = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', editable=False)

    class Meta:
        db_table = 'invitation_message_triggers'
        verbose_name = 'Invitation WhatsApp trigger'
        verbose_name_plural = 'Invitation WhatsApp triggers'
        ordering = ['event']
        constraints = [
            models.CheckConstraint(condition=models.Q(event__in=TRIGGER_EVENTS), name='invitation_message_triggers_known'),
        ]

    def __str__(self):
        return f'{self.get_event_display()} ({"automatic" if self.auto_send else "manual only"})'


class InvitationMessageStatus(models.TextChoices):
    PENDING = 'PENDING', 'Queued'
    SENDING = 'SENDING', 'Sending'
    SENT = 'SENT', 'Sent'
    FAILED = 'FAILED', 'Failed'
    CANCELLED = 'CANCELLED', 'Cancelled'


# Waiting to go, or being handed over now: the WhatsApp queue.
QUEUED_MESSAGE_STATUSES = (InvitationMessageStatus.PENDING, InvitationMessageStatus.SENDING)


class InvitationMessageCancelReason(models.TextChoices):
    SUPERSEDED = 'SUPERSEDED', 'Newer login details were issued'
    ACTIVATED = 'ACTIVATED', 'The student already set their own password'
    TRIGGER_OFF = 'TRIGGER_OFF', 'Its trigger was switched off'
    NO_CREDENTIALS = 'NO_CREDENTIALS', 'The account has no temporary password to send'


class InvitationMessage(models.Model):
    """
    One WhatsApp message of a Learn account's login details. It never holds
    the password: ``body`` is the message with the password masked, and the
    password is read from the sealed credentials only while it is handed to
    the provider. ``credentials_issued_at`` names the temporary password it
    carries (the invitation's password_reset_at; NULL for the first one), so a
    message whose password was replaced before it went is cancelled, and the
    list can tell whether the current login details were sent.

    At most one is queued and one is being sent per invitation (constraints):
    a double click, a retried event or a trigger and an administrator at once
    never send twice. An automatic one also has its ``dedupe_key`` -- event,
    invitation and password -- so the same event never writes a second.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invitation = models.ForeignKey(Invitation, on_delete=models.PROTECT, related_name='whatsapp_messages')
    event = models.CharField(max_length=30, choices=MessageEvent.choices)
    template = models.ForeignKey(InvitationMessageTemplate, on_delete=models.PROTECT, related_name='messages')
    template_version = models.PositiveIntegerField()
    credentials_issued_at = models.DateTimeField(null=True, blank=True)
    # An administrator sent the same login details again on purpose (Resend Invitation).
    resend = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=InvitationMessageStatus.choices,
                              default=InvitationMessageStatus.PENDING)
    # "+<country code><number>", the student's mobile number as it was when last tried.
    recipient_phone = models.CharField(max_length=20, blank=True, default='')
    # The message as sent, the temporary password masked.
    body = models.TextField(blank=True, default='')
    provider = models.CharField(max_length=50, blank=True, default='')
    provider_message_id = models.CharField(max_length=255, blank=True, default='')
    attempt_count = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    # Set while it is being handed to the provider.
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    failure_code = models.CharField(max_length=50, blank=True, default='')
    failure_reason = models.TextField(blank=True, default='')
    cancel_reason = models.CharField(max_length=30, choices=InvitationMessageCancelReason.choices, blank=True,
                                     default='')
    dedupe_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    # The administrator who sent it; NULL for a trigger's.
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name='invitation_messages')
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'invitation_messages'
        verbose_name = 'Invitation WhatsApp message'
        verbose_name_plural = 'Invitation WhatsApp messages'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['invitation'], condition=models.Q(status=InvitationMessageStatus.PENDING),
                                    name='invitation_messages_one_queued'),
            models.UniqueConstraint(fields=['invitation'], condition=models.Q(status=InvitationMessageStatus.SENDING),
                                    name='invitation_messages_one_sending'),
            models.UniqueConstraint(fields=['provider', 'provider_message_id'],
                                    condition=~models.Q(provider_message_id=''),
                                    name='invitation_messages_one_per_provider_id'),
            models.CheckConstraint(condition=models.Q(status__in=InvitationMessageStatus.values),
                                   name='invitation_messages_known_status'),
            models.CheckConstraint(condition=models.Q(event__in=MessageEvent.values),
                                   name='invitation_messages_known_event'),
            # An administrator's message names them; a trigger's has its dedupe key.
            models.CheckConstraint(
                condition=(models.Q(event=MessageEvent.MANUAL, requested_by__isnull=False, dedupe_key__isnull=True)
                           | (~models.Q(event=MessageEvent.MANUAL) & models.Q(dedupe_key__isnull=False))),
                name='invitation_messages_source_recorded',
            ),
            models.CheckConstraint(
                condition=~models.Q(status=InvitationMessageStatus.SENDING) | models.Q(claimed_at__isnull=False),
                name='invitation_messages_sending_claimed',
            ),
            models.CheckConstraint(
                condition=(~models.Q(status=InvitationMessageStatus.SENT)
                           | (models.Q(sent_at__isnull=False) & ~models.Q(provider_message_id=''))),
                name='invitation_messages_sent_recorded',
            ),
            models.CheckConstraint(
                condition=(~models.Q(status=InvitationMessageStatus.FAILED)
                           | (models.Q(failed_at__isnull=False) & ~models.Q(failure_code=''))),
                name='invitation_messages_failure_recorded',
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(status=InvitationMessageStatus.CANCELLED) & models.Q(cancelled_at__isnull=False)
                     & models.Q(cancel_reason__in=InvitationMessageCancelReason.values))
                    | (~models.Q(status=InvitationMessageStatus.CANCELLED) & models.Q(cancel_reason=''))
                ),
                name='invitation_messages_cancel_reason_with_status',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'next_attempt_at'], name='invitation_messages_due_idx'),
            models.Index(fields=['invitation', 'created_at'], name='invitation_messages_inv_idx'),
        ]

    def __str__(self):
        return f'{self.get_event_display()} ({self.get_status_display()})'
