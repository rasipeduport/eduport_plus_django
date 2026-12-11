"""
The student account lifecycle (Student.status).

    PENDING    enrolled, with Learn login details; the first sign-in is not completed yet
    ACTIVATED  completed the first sign-in (set their own password), or activated by an administrator
    INACTIVE   paused by an administrator: Learn refuses the student until reactivated
    EXPIRED    archived by an administrator, a reversible soft deletion: Learn refuses
               the student until restored

PENDING -> ACTIVATED happens by itself when the student completes their first
sign-in (``activate_on_first_sign_in``). Every other change is an
administrator's (``change_status``, accounts.change_student_status): one of
``ACTIONS``, with a reason, logged in the activity log.

Reactivate and Restore return the student to what they were before they were
blocked (``Student.restore_status``): Pending stays Pending, so nobody becomes
Activated without completing their first sign-in or being activated.

Kept apart from the invitation (invitations.Invitation.status), which tracks
the login details only: no status change here touches it, and accepting it
only moves a Pending student on. A status change writes the student's status,
reason and ``restore_status``, and the activity entry -- nothing else. Classes,
bookings, payments, quota, exams, homework and the invitation stay exactly as
they are, whether the student is paused, expired or brought back.

Learn enforces it in core.students (personas), accounts.middleware (any API
request of a signed-in account) and the Learn sign-in (accounts.views).
"""
from django.db import transaction

from activity.utils import log_activity

from .models import BLOCKED_STATUSES, ELIGIBLE_STATUSES, StatusChoices, Student

PENDING, ACTIVATED, INACTIVE, EXPIRED = (
    StatusChoices.PENDING, StatusChoices.ACTIVATED, StatusChoices.INACTIVE, StatusChoices.EXPIRED,
)

# Reactivate and Restore: back to the status the student had before being blocked.
RESTORE = 'RESTORE'

# action -> (the statuses it applies to, the status it leads to).
ACTIONS = {
    'activate': ((PENDING,), ACTIVATED),
    'inactivate': ((PENDING, ACTIVATED), INACTIVE),
    'expire': ((PENDING, ACTIVATED, INACTIVE), EXPIRED),
    'reactivate': ((INACTIVE,), RESTORE),
    'restore': ((EXPIRED,), RESTORE),
}

REASON_MAX_LENGTH = 500


class LifecycleRefused(Exception):
    """A status change refused: ``code`` and ``message`` for the API, and its HTTP status."""

    def __init__(self, code, message, http_status=409, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.extra = extra


def available_actions(status):
    """The administrator's actions for a student in ``status``, in menu order."""
    return [action for action, (sources, _target) in ACTIONS.items() if status in sources]


def completed_first_sign_in(student):
    """
    Whether the student's account has completed a first sign-in: their Learn
    invitation was accepted (they set their own password), or the account
    signed in holding no temporary password (accounts from before Learn
    invitations). students.0007 uses the same rule.
    """
    invitation = getattr(student, 'learn_invitation', None) if student.pk else None
    if invitation is not None and (invitation.status == 'ACCEPTED' or invitation.activated_at is not None):
        return True
    account = student.profile
    return bool(account and account.last_login and not account.must_change_password)


def restore_target(student):
    """What Reactivate or Restore returns a blocked student to: what they were before, Pending or Activated."""
    if student.restore_status in ELIGIBLE_STATUSES:
        return StatusChoices(student.restore_status)
    # Blocked before restore_status was kept for them: their own sign-in decides.
    return ACTIVATED if completed_first_sign_in(student) else PENDING


def clean_reason(raw):
    """The reason as stored, or a refusal: required, at most REASON_MAX_LENGTH characters."""
    reason = raw.strip() if isinstance(raw, str) else ''
    if not reason:
        raise LifecycleRefused('REASON_REQUIRED', 'Give a reason for this status change.', 400, fields=['reason'])
    if len(reason) > REASON_MAX_LENGTH:
        raise LifecycleRefused('REASON_TOO_LONG', f'Keep the reason to {REASON_MAX_LENGTH} characters.', 400,
                               fields=['reason'])
    return reason


def change_status(student_id, action, reason, current_status, actor, request=None):
    """
    An administrator's status change: ``action`` (ACTIONS) applied to the student
    whose status the administrator saw as ``current_status``, with ``reason``.

    The student's row is locked for the change, so two administrators cannot
    both act on the same status: the second is told it changed (STATUS_CHANGED).
    The activity entry is written in the same transaction and the change is
    undone if it cannot be, so no status change goes unrecorded. Returns the
    student as saved.
    """
    if not isinstance(action, str) or action not in ACTIONS:
        raise LifecycleRefused('INVALID_ACTION', 'Unknown status action.', 400, fields=['action'])
    seen = current_status.upper() if isinstance(current_status, str) else None
    if seen not in StatusChoices.values:
        raise LifecycleRefused('INVALID_INPUT', 'current_status must be the status the change was made from.', 400,
                               fields=['current_status'])
    reason = clean_reason(reason)
    sources, target = ACTIONS[action]

    with transaction.atomic():
        student = Student.objects.select_for_update(of=('self',)).select_related('profile').filter(pk=student_id).first()
        if student is None:
            raise LifecycleRefused('NOT_FOUND', 'Student not found.', 404)
        before = StatusChoices(student.status)
        if before != seen:
            raise LifecycleRefused(
                'STATUS_CHANGED', f'This student is now {before.label}: their status changed since you opened it.',
                status=before.lower())
        if before not in sources:
            raise LifecycleRefused('TRANSITION_NOT_ALLOWED', f'A {before.label} student cannot be given that action.',
                                   status=before.lower())

        if target == RESTORE:
            target = restore_target(student)
        if target in BLOCKED_STATUSES:
            # Inactive -> Expired keeps what the student was before the pause.
            if before in ELIGIBLE_STATUSES:
                student.restore_status = before
            elif student.restore_status not in ELIGIBLE_STATUSES:
                student.restore_status = restore_target(student)
            student.status_note = reason
        else:
            student.restore_status = None
            student.status_note = None
        student.status = target
        student.save(update_fields=['status', 'status_note', 'restore_status', 'updated_at'])

        context = {'action': action}
        if target in BLOCKED_STATUSES:
            context['restores_to'] = student.restore_status.lower()
        entry = log_activity(
            action='student.update_status',
            entity_type='student',
            entity_id=str(student.id),
            entity_label=student.full_name,
            student=student,
            changes={'status': {'old': before.lower(), 'new': target.lower()}, 'reason': {'new': reason}},
            context=context,
            request=request,
            actor=actor,
        )
        if entry is None:
            # Rolls the change back: no status change without its audit entry.
            raise LifecycleRefused('AUDIT_FAILED', 'The status change could not be recorded, so it was not made. '
                                                   'Try again.', 503)
    return student


def activate_on_first_sign_in(account, request=None):
    """
    Pending -> Activated for the students of ``account`` once it completes its
    first sign-in: the student sets their own password (accounts.views
    ChangePasswordView), or signs in to Learn with no temporary password to
    replace. Only Pending students move; a blocked student cannot sign in. Each
    move is logged, with the student's own account as the actor. Run it inside
    the caller's transaction.
    """
    activated = []
    for student in Student.objects.select_for_update().filter(profile=account, status=PENDING).order_by('created_at'):
        student.status = ACTIVATED
        student.save(update_fields=['status', 'updated_at'])
        log_activity(
            action='student.update_status',
            entity_type='student',
            entity_id=str(student.id),
            entity_label=student.full_name,
            student=student,
            changes={'status': {'old': PENDING.lower(), 'new': ACTIVATED.lower()}},
            context={'action': 'first_sign_in', 'automatic': True},
            request=request,
            actor=account,
        )
        activated.append(student)
    return activated
