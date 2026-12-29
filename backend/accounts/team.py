"""
Team Management API: the staff accounts (Admin, Mentor, Tutor, BDE, Sales TL, Finance)
that administrators create and look after. Mounted at /api/team/ (team_urls.py).

The rules, enforced here whatever the client sends:

* Team managers hold ``accounts.manage_team`` -- the Admin role's group, and
  superusers. Staff holding ``accounts.view_team`` may read the directory,
  nothing more.
* Only staff accounts are targets. A student's id is not found, and no endpoint
  creates a student or gives anyone the STUDENT role.
* Nobody changes their own account here; a password is changed through
  /api/auth/change-password/.
* Admin-role, superuser and Django-admin (is_staff) accounts are managed by
  superusers only. Any team manager may give someone the ADMIN role, by
  creating the account or by changing the role of a non-admin account.
* The last active admin cannot be deactivated or demoted.
* Each endpoint accepts a fixed set of fields, so is_superuser, is_staff,
  groups and arbitrary permissions can never be set through it. Unknown fields
  are refused rather than ignored.
* Individual permissions come only from the catalogue
  (accounts.permission_catalogue), only within what the account's role may
  hold, and only someone who holds a permission (accounts.authz) may grant or
  revoke it. A role change clears the account's individual grants, audited.
* Temporary passwords are typed by the administrator, checked against
  AUTH_PASSWORD_VALIDATORS, and never returned, logged or audited. The account
  must replace the password before using the app (accounts.middleware).
* Team writes run one at a time (lock_team_changes), so the uniqueness and
  last-admin checks cannot race each other.
* A tutor's permanent Google Meet link has an endpoint of its own
  (TeamMemberMeetLinkView), never PATCH, since its change reaches the tutor's
  live bookings; team managers only, tutors only. A role change drops it.
* A tutor's Tutor ID (tutor_code, EPT0001...) is issued by the account itself
  when it is saved as a tutor (accounts.tutor_codes) and is read-only
  everywhere: no endpoint accepts it, and a role change keeps it.
* A new tutor may be given their Meet link and bank details with the account,
  all of it optional. After that the bank details are read and changed through
  the Tutor Earnings API (earnings.bank_details), never here, and no Team
  answer carries them; a role change keeps them, since a former tutor may
  still be owed money.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework import status
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from activity.utils import log_activity
from bookings.booking_service import BookingBusy, NotATutor, set_tutor_meet_link, upcoming_assignments
from communications import outbox
from core.pagination import paginate_queryset
from earnings import bank_details
from earnings.values import EarningsError
from invitations.models import Invitation, InvitationRoleChoices
from students.models import ELIGIBLE_STATUSES, Student

from .authz import clear_individual_permissions, has_app_permission, log_permissions_cleared
from .meet_links import InvalidMeetLink, canonical_meet_link
from .models import HUB_ROLES, USERNAME_MAX_LENGTH, RoleChoices, normalize_username
from .permission_catalogue import CATALOGUE, VIEW_TEAM, allowed_for_role, grantable_permissions

User = get_user_model()

# The permanent Google Meet link each role may have: a tutor's (bookings and
# normal sessions) and a mentor's (chapter exams). Set through PUT meet-link/.
MEET_LINK_FIELDS = ('tutor_meet_link', 'mentor_meet_link')

# Advisory-lock class for Team writes (sessions.services uses 1 and 2,
# accounts.tutor_codes 4).
_LOCK_CLASS_TEAM = 3


class TeamError(Exception):
    """A refusal, answered in the project's {"error", "message"} shape."""

    def __init__(self, code, message, http_status=status.HTTP_400_BAD_REQUEST, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.extra = extra

    def response(self):
        return Response({"error": self.code, "message": self.message, **self.extra}, status=self.http_status)


def _forbidden(code, message):
    return TeamError(code, message, status.HTTP_403_FORBIDDEN)


# ---------------------------------------------------------------- who may act

MANAGE_TEAM = 'accounts.manage_team'


def is_team_manager(user, request=None):
    """Whether ``user`` holds accounts.manage_team (inactive accounts hold nothing)."""
    return bool(user) and has_app_permission(user, MANAGE_TEAM, request)


class IsTeamManager(BasePermission):
    def has_permission(self, request, view):
        return is_team_manager(request.user, request)


class TeamAccess(BasePermission):
    """Team managers may do everything; staff holding view_team may read."""

    def has_permission(self, request, view):
        user = request.user
        if is_team_manager(user, request):
            return True
        return request.method in SAFE_METHODS and has_app_permission(user, VIEW_TEAM, request)


def check_may_change(actor, account):
    """Refuse changes to oneself, and to accounts beyond a plain admin's reach."""
    if account.pk == actor.pk:
        raise _forbidden('SELF_CHANGE_FORBIDDEN', 'You cannot change your own account here.')
    if not actor.is_superuser and (
        account.role == RoleChoices.ADMIN or account.is_superuser or account.is_staff
    ):
        raise _forbidden('SUPERUSER_REQUIRED', 'Only a superuser can change an administrator account.')


def is_last_active_admin(account):
    """Whether ``account`` is the only active admin left. Shared with the Django admin's user form."""
    if account.role != RoleChoices.ADMIN or not account.is_active:
        return False
    return not User.objects.filter(
        role=RoleChoices.ADMIN, is_active=True, deactivated_at__isnull=True
    ).exclude(pk=account.pk).exists()


def check_not_last_admin(account):
    """Refuse to deactivate or demote the last active admin."""
    if is_last_active_admin(account):
        raise TeamError('LAST_ADMIN', 'This is the last active administrator.', status.HTTP_409_CONFLICT)


# ------------------------------------------------------------- shared helpers

def lock_team_changes():
    """
    Serialise Team API writes for the rest of the current transaction, so a
    uniqueness or last-admin check cannot race another write. Must be called
    inside transaction.atomic(); a no-op off PostgreSQL.
    """
    if connection.vendor != 'postgresql':
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [_LOCK_CLASS_TEAM, 'team'])


def staff_accounts():
    return User.objects.filter(role__in=HUB_ROLES)


def locked_staff_account(pk):
    """Staff account ``pk`` with its row locked for the transaction, else 404."""
    account = staff_accounts().select_for_update(no_key=True).filter(pk=pk).first()
    if account is None:
        raise TeamError('NOT_FOUND', 'Staff account not found.', status.HTTP_404_NOT_FOUND)
    return account


def active_student_count(account):
    """
    Active students -- Pending or Activated, neither paused nor expired -- still
    assigned to ``account`` as mentor or tutor: the ones a handover must move.
    """
    return Student.objects.filter(status__in=ELIGIBLE_STATUSES).filter(Q(mentor=account) | Q(tutor=account)).count()


def upcoming_booking_refusal(account, action):
    """
    Why ``account`` may not stop being an active tutor (``action``, e.g.
    "deactivating") while Demo/Diagnostic bookings still to come are assigned
    to them, or None. Unlike students and classes there is no handover for
    bookings yet, so they are never moved or dropped here: the refusal says
    what to do. The caller holds the account's row lock, which
    bookings.booking_service.assign_tutor takes too.
    """
    assigned = len(upcoming_assignments(account))
    if not assigned:
        return None
    return (
        f"This tutor is assigned {assigned} upcoming Demo/Diagnostic booking(s). "
        f"Assign them to another tutor, or unassign them, before {action}."
    )


def set_account_active(account, active, actor=None, reason=None):
    """
    Deactivate or reactivate ``account``; the caller holds its row lock and has
    applied its own guards. ``is_active`` mirrors ``deactivated_at``, so a
    deactivated account's existing sessions stop working on their next request.
    Shared with StaffStatusView.
    """
    account.deactivated_at = None if active else timezone.now()
    account.deactivated_by = None if active else actor
    account.deactivation_reason = None if active else reason
    account.is_active = active
    account.save(update_fields=['deactivated_at', 'deactivated_by', 'deactivation_reason', 'is_active', 'updated_at'])


def log_status_change(request, account, active, was_deactivated, reason):
    log_activity(
        action='user.reactivate' if active else 'user.deactivate',
        entity_type='profile',
        entity_id=str(account.id),
        entity_label=account.full_name or account.email,
        changes={
            "status": {
                "old": "deactivated" if was_deactivated else "active",
                "new": "active" if active else "deactivated",
            }
        },
        context={"reason": reason},
        request=request,
    )


def granted_permissions(account):
    """
    The individually grantable permissions granted to ``account`` directly (not
    via the role). Iterates the relation, so the list view's prefetch is used.
    """
    names = {f'{perm.content_type.app_label}.{perm.codename}' for perm in account.user_permissions.all()}
    return sorted(names & grantable_permissions())


def _iso(value):
    return value.isoformat() if value else None


def member_payload(account, full=True):
    """
    A staff account as the Team API returns it. Never carries the password
    hash; ``full`` adds the fields only team managers see.
    """
    data = {
        "id": str(account.id),
        "username": account.username,
        "email": account.email,
        "full_name": account.full_name or "",
        "mobile_number": account.mobile_number or "",
        "role": account.role,
        # The tutor's permanent Tutor ID; a former tutor keeps theirs. Null if never a tutor.
        "tutor_code": account.tutor_code,
        "is_active": account.is_active,
        "deactivated_at": _iso(account.deactivated_at),
        "created_at": _iso(account.created_at),
    }
    if full:
        locked = account.locked_until if account.locked_until and account.locked_until > timezone.now() else None
        data.update({
            "is_superuser": account.is_superuser,
            "deactivation_reason": account.deactivation_reason,
            "must_change_password": account.must_change_password,
            "has_password": account.has_usable_password(),
            "locked_until": _iso(locked),
            "last_login": _iso(account.last_login),
            "invited_by": {
                "id": str(account.invited_by.id),
                "full_name": account.invited_by.full_name or "",
                "email": account.invited_by.email,
            } if account.invited_by_id else None,
            "permissions": granted_permissions(account),
            # A tutor's permanent Google Meet link, or null (always null for other roles).
            "tutor_meet_link": account.tutor_meet_link,
            # A mentor's, where their students' chapter exams are held (always null for other roles).
            "mentor_meet_link": account.mentor_meet_link,
        })
    return data


# ------------------------------------------------------------- input checking

def request_fields(request, allowed, required=()):
    """The JSON body, refusing fields this endpoint does not accept."""
    data = request.data
    if not isinstance(data, dict):
        raise TeamError('INVALID_INPUT', 'Expected a JSON object.')
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise TeamError('UNKNOWN_FIELDS', f"These fields cannot be set here: {', '.join(unknown)}.", fields=unknown)
    missing = [name for name in required if data.get(name) in (None, '')]
    if missing:
        raise TeamError('INVALID_INPUT', f"Required: {', '.join(missing)}.", fields=missing)
    return data


def clean_username(value, account=None):
    if not isinstance(value, str) or not normalize_username(value):
        raise TeamError('INVALID_INPUT', 'username is required.')
    username = normalize_username(value)
    if len(username) > USERNAME_MAX_LENGTH:
        raise TeamError('INVALID_INPUT', f'username must be {USERNAME_MAX_LENGTH} characters or fewer.')
    try:
        UnicodeUsernameValidator()(username)
    except ValidationError:
        raise TeamError('INVALID_INPUT', 'username may contain only letters, digits and @/./+/-/_.')
    taken = User.objects.filter(username=username)
    if account is not None:
        taken = taken.exclude(pk=account.pk)
    if taken.exists():
        raise TeamError('USERNAME_TAKEN', 'That username is already in use.')
    return username


def staff_email_conflict(email, account=None):
    """
    Why ``email`` may not become a staff account's address, or None when it
    may. The one rule for a staff email, shared by this API (clean_email) and
    the Django admin's user forms. ``account`` is the account being edited.

    Sign-in, sessions and permissions never use a staff email (staff sign in by
    username), so it may change as long as it stays unique whatever its letter
    case, and clear of student invitations.
    """
    # The account's own address, perhaps in other letter case, is no conflict.
    if account is not None and email.lower() == (account.email or '').lower():
        return None
    if User.objects.filter(email__iexact=email).exists():
        return 'That email already belongs to an account.'
    # A student invitation is redeemed by Google sign-in, which finds the
    # account by its email and refuses staff accounts. A staff account holding
    # an email with a student invitation -- a parent's, whatever its status --
    # would block that invitation for good, so it must never be created. Staff
    # invitations are retired and never redeemed, so one left over from before
    # does not block: it is left as it is, and Team creates the account.
    if Invitation.objects.filter(email__iexact=email, role=InvitationRoleChoices.STUDENT).exists():
        return 'That email has a student invitation. Withdraw the invitation first.'
    return None


def clean_email(value, account=None):
    """A new or changed staff email, checked by staff_email_conflict."""
    if not isinstance(value, str) or not value.strip():
        raise TeamError('INVALID_INPUT', 'email is required.', fields=['email'])
    email = value.strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        raise TeamError('INVALID_INPUT', 'Enter a valid email address.', fields=['email'])
    if len(email) > 254:
        raise TeamError('INVALID_INPUT', 'email must be 254 characters or fewer.', fields=['email'])
    conflict = staff_email_conflict(email, account)
    if conflict:
        raise TeamError('EMAIL_IN_USE', conflict)
    return email


def clean_full_name(value):
    if not isinstance(value, str) or not value.strip():
        raise TeamError('INVALID_INPUT', 'full_name is required.')
    if len(value.strip()) > 255:
        raise TeamError('INVALID_INPUT', 'full_name must be 255 characters or fewer.')
    return value.strip()


def clean_mobile_number(value):
    if value in (None, ''):
        return None
    if not isinstance(value, str):
        raise TeamError('INVALID_INPUT', 'mobile_number must be text.')
    if len(value.strip()) > 20:
        raise TeamError('INVALID_INPUT', 'mobile_number must be 20 characters or fewer.')
    return value.strip() or None


def clean_meet_link(value, field):
    """A tutor's or mentor's permanent Meet link in its stored form, or None (null or "" removes it)."""
    try:
        return canonical_meet_link(value)
    except InvalidMeetLink as exc:
        raise TeamError('INVALID_MEET_LINK', exc.message, fields=[field])


def clean_role(value):
    role = value.strip().upper() if isinstance(value, str) else None
    if role not in HUB_ROLES:
        raise TeamError('INVALID_ROLE', 'role must be Admin, Mentor, Tutor, BDE, Sales TL or Finance.')
    return role


def clean_reason(value):
    if value is not None and not isinstance(value, str):
        raise TeamError('INVALID_INPUT', 'reason must be text.')
    reason = (value or '').strip() or None
    if reason and len(reason) > 500:
        raise TeamError('INVALID_INPUT', 'reason must be 500 characters or fewer.')
    return reason


@sensitive_variables('password')
def check_temporary_password(password, account):
    """Apply AUTH_PASSWORD_VALIDATORS to a password an administrator typed."""
    if not isinstance(password, str) or not password:
        raise TeamError('INVALID_INPUT', 'temporary_password is required.')
    try:
        validate_password(password, user=account)
    except ValidationError as exc:
        raise TeamError(
            'PASSWORD_POLICY',
            'The temporary password does not meet the password policy.',
            details=list(exc.messages),
        )


def permission_objects(names):
    objects = []
    for name in names:
        app_label, codename = name.split('.', 1)
        objects.append(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return objects


# ---------------------------------------------------------------------- views

class TeamView(APIView):
    """Answers a TeamError raised anywhere in a handler with its response."""

    def handle_exception(self, exc):
        if isinstance(exc, TeamError):
            return exc.response()
        return super().handle_exception(exc)


class TeamListView(TeamView):
    """
    GET  /api/team/ -- staff accounts, newest first. Filters: ?role=,
         ?status=active|deactivated, ?q= (username, email, name or Tutor ID). Opt-in
         paging with ?page= (core.pagination).
    POST /api/team/ -- create a staff account holding a temporary password. A
         TUTOR's may also carry their Meet link and bank details, each
         optional: they are saved with the account, or neither is.
    """
    permission_classes = [IsAuthenticated, TeamAccess]
    create_fields = ('username', 'email', 'full_name', 'role', 'mobile_number', 'temporary_password')
    tutor_fields = ('tutor_meet_link', *bank_details.FIELDS)

    def get(self, request, *args, **kwargs):
        accounts = staff_accounts().select_related('invited_by').prefetch_related('user_permissions__content_type')
        if request.query_params.get('role'):
            accounts = accounts.filter(role=clean_role(request.query_params['role']))
        state = request.query_params.get('status')
        if state == 'active':
            accounts = accounts.filter(is_active=True, deactivated_at__isnull=True)
        elif state == 'deactivated':
            accounts = accounts.filter(Q(is_active=False) | Q(deactivated_at__isnull=False))
        elif state:
            raise TeamError('INVALID_INPUT', "status must be 'active' or 'deactivated'.")
        search = (request.query_params.get('q') or '').strip()
        if search:
            accounts = accounts.filter(
                Q(username__icontains=search) | Q(email__icontains=search) | Q(full_name__icontains=search)
                | Q(tutor_code__icontains=search)
            )
        accounts = accounts.order_by('-created_at', 'id')

        full = is_team_manager(request.user, request)
        page, meta = paginate_queryset(request, accounts)
        rows = [member_payload(account, full=full) for account in (accounts if page is None else page)]
        return Response(rows if meta is None else {"results": rows, **meta}, status=status.HTTP_200_OK)

    @sensitive_variables('data', 'temporary_password')
    def post(self, request, *args, **kwargs):
        data = request_fields(
            request, self.create_fields + self.tutor_fields,
            required=('username', 'email', 'full_name', 'role', 'temporary_password'),
        )
        role = clean_role(data['role'])
        meet_link, bank = self.clean_tutor_fields(request, role, data)
        temporary_password = data['temporary_password']

        with transaction.atomic():
            lock_team_changes()
            account = User(
                username=clean_username(data['username']),
                email=clean_email(data['email']),
                full_name=clean_full_name(data['full_name']),
                mobile_number=clean_mobile_number(data.get('mobile_number')),
                role=role,
                tutor_meet_link=meet_link,
                invited_by=request.user,
                is_staff=False,
                must_change_password=True,
            )
            check_temporary_password(temporary_password, account)
            account.set_password(temporary_password)
            try:
                account.save()
            except IntegrityError:
                raise TeamError('CONFLICT', 'That username or email was just taken.', status.HTTP_409_CONFLICT)
            bank_change = bank_details.write(request.user, account, bank) if bank else None

        log_activity(
            action='staff.create',
            entity_type='profile',
            entity_id=str(account.id),
            entity_label=account.full_name or account.username,
            context={
                "role": account.role,
                "username": account.username,
                # The Tutor ID the new tutor was issued (accounts.tutor_codes).
                **({"tutor_code": account.tutor_code} if account.tutor_code else {}),
                # That they were given a Meet link, never the link.
                **({"meet_link_set": True} if meet_link else {}),
            },
            request=request,
        )
        if bank_change is not None:
            bank_details.log_change(request.user, account, bank_change, request=request)
        return Response(member_payload(account), status=status.HTTP_201_CREATED)

    def clean_tutor_fields(self, request, role, data):
        """The (Meet link, bank details given) of a new account: only a tutor has either."""
        meet_link = clean_meet_link(data.get('tutor_meet_link'), 'tutor_meet_link')
        try:
            bank = {field: value for field, value in bank_details.clean(data).items() if value}
        except EarningsError as exc:
            raise TeamError('INVALID_BANK_DETAILS', exc.message, fields=[exc.extra['field']])
        given = [*(['tutor_meet_link'] if meet_link else []), *bank]
        if given and role != RoleChoices.TUTOR:
            raise TeamError('NOT_A_TUTOR', 'Only a tutor has a Meet link and bank details here.', fields=given)
        if bank and not has_app_permission(request.user, 'accounts.manage_tutor_bank_details', request):
            raise TeamError('FORBIDDEN', "You cannot set a tutor's bank details.", status.HTTP_403_FORBIDDEN, fields=list(bank))
        return meet_link, bank


class TeamMemberView(TeamView):
    """
    GET   /api/team/<id>/ -- one staff account.
    PATCH /api/team/<id>/ -- full_name, mobile_number, username, email, role.
          A changed email passes the same checks as a new account's
          (clean_email); the username and password stay as they are.
    """
    permission_classes = [IsAuthenticated, TeamAccess]
    update_fields = ('username', 'full_name', 'mobile_number', 'email', 'role')

    def get(self, request, pk, *args, **kwargs):
        account = staff_accounts().select_related('invited_by').filter(pk=pk).first()
        if account is None:
            raise TeamError('NOT_FOUND', 'Staff account not found.', status.HTTP_404_NOT_FOUND)
        return Response(member_payload(account, full=is_team_manager(request.user, request)), status=status.HTTP_200_OK)

    def patch(self, request, pk, *args, **kwargs):
        data = request_fields(request, self.update_fields)
        if not data:
            raise TeamError('INVALID_INPUT', 'Nothing to change.')

        with transaction.atomic():
            lock_team_changes()
            account = locked_staff_account(pk)
            check_may_change(request.user, account)
            before = {field: getattr(account, field) for field in self.update_fields}
            cleared = []
            meet_link_removed = []

            if 'username' in data:
                account.username = clean_username(data['username'], account=account)
            if 'full_name' in data:
                account.full_name = clean_full_name(data['full_name'])
            if 'mobile_number' in data:
                account.mobile_number = clean_mobile_number(data['mobile_number'])
            if 'email' in data:
                account.email = clean_email(data['email'], account=account)
            if 'role' in data:
                role = clean_role(data['role'])
                if role != account.role:
                    check_not_last_admin(account)
                    # Students point at their mentor and tutor by account, so
                    # a role change waits for the same handover as deactivation.
                    assigned = active_student_count(account)
                    if assigned:
                        raise TeamError(
                            'HANDOVER_REQUIRED',
                            f"Reassign this staff member's {assigned} active student(s) before changing their role.",
                            status.HTTP_409_CONFLICT,
                        )
                    refusal = upcoming_booking_refusal(account, 'changing their role')
                    if refusal:
                        raise TeamError('BOOKING_HANDOVER_REQUIRED', refusal, status.HTTP_409_CONFLICT)
                    account.role = role
                    # Grants made for the old role do not ride along. Rolled
                    # back with everything else if the save below fails.
                    cleared = clear_individual_permissions(account)
                    # Only a tutor or a mentor has a Meet link, and it goes
                    # with the role. No live booking holds a tutor's (refused
                    # above); past bookings keep their own copies.
                    for field in MEET_LINK_FIELDS:
                        if getattr(account, field):
                            setattr(account, field, None)
                            meet_link_removed.append(field)

            changed = [field for field in self.update_fields if getattr(account, field) != before[field]]
            if changed:
                try:
                    account.save(update_fields=changed + meet_link_removed + ['updated_at'])
                except IntegrityError:
                    raise TeamError('CONFLICT', 'That username or email was just taken.', status.HTTP_409_CONFLICT)
                # A BDE's parent messages sign with their name and phone: the
                # unsent ones are checked again with the new details.
                if {'full_name', 'mobile_number'} & set(changed):
                    outbox.sender_contact_changed(account, timezone.now())

        details = {
            field: {"old": before[field], "new": getattr(account, field)}
            for field in changed if field != 'role'
        }
        if details:
            log_activity(
                action='user.update_details',
                entity_type='profile',
                entity_id=str(account.id),
                entity_label=account.full_name or account.username,
                changes=details,
                request=request,
            )
        if 'role' in changed:
            context = {}
            # That the tutor's or mentor's Meet link went with the role, never the link.
            if meet_link_removed:
                context["meet_link_removed"] = True
            # Which Tutor ID a new or returning tutor holds (accounts.tutor_codes).
            if account.role == RoleChoices.TUTOR:
                context["tutor_code"] = account.tutor_code
            log_activity(
                action='user.role_change',
                entity_type='profile',
                entity_id=str(account.id),
                entity_label=account.full_name or account.username,
                changes={"role": {"old": before['role'], "new": account.role}},
                context=context or None,
                request=request,
            )
        if cleared:
            log_permissions_cleared(account, cleared, via='team', request=request)
        return Response(member_payload(account), status=status.HTTP_200_OK)


class TeamMemberMeetLinkView(TeamView):
    """
    PUT /api/team/<id>/meet-link/ {"tutor_meet_link": "<Google Meet link>" | null}
                               or {"mentor_meet_link": "<Google Meet link>" | null}

    A tutor's or a mentor's permanent Google Meet link: set or changed, or
    removed with null or "". Only a Google Meet meeting link is accepted
    (accounts.meet_links, INVALID_MEET_LINK). ``tutor_meet_link`` only for a
    TUTOR account (NOT_A_TUTOR): the room of their bookings and normal
    sessions. ``mentor_meet_link`` only for a MENTOR account (NOT_A_MENTOR): the
    room of their students' chapter exams. One per request. Team managers only
    -- the Admin role, and superusers -- under the same check_may_change as
    every Team write; the Hub's booking sheet uses this endpoint too. A
    tutor's live bookings take the new link and every other booking keeps the
    one it had (bookings.booking_service.set_tutor_meet_link); sessions and
    exams read the link as it is now. The activity log records that the link
    changed, never the link.
    """
    permission_classes = [IsAuthenticated, IsTeamManager]

    def put(self, request, pk, *args, **kwargs):
        data = request_fields(request, MEET_LINK_FIELDS)
        if len(data) != 1:
            raise TeamError('INVALID_INPUT', 'Send tutor_meet_link or mentor_meet_link (null removes the link).',
                            fields=list(MEET_LINK_FIELDS))
        (field, value), = data.items()
        link = clean_meet_link(value, field)

        with transaction.atomic():
            lock_team_changes()
            account = staff_accounts().filter(pk=pk).first()
            if account is None:
                raise TeamError('NOT_FOUND', 'Staff account not found.', status.HTTP_404_NOT_FOUND)
            check_may_change(request.user, account)
            before = getattr(account, field)
            bookings = []
            if field == 'mentor_meet_link':
                account, changed = set_mentor_meet_link(account, link)
            else:
                try:
                    account, changed, bookings = set_tutor_meet_link(account, link, actor=request.user)
                except NotATutor as exc:
                    raise TeamError(exc.code, exc.message)
                except BookingBusy:
                    raise TeamError('MEET_LINK_BUSY', 'Could not update the Meet link right now. Please try again.',
                                    status.HTTP_503_SERVICE_UNAVAILABLE)

        if changed:
            # How it changed (and, for a tutor, how many live bookings took it) -- never the link itself.
            context = {"change": 'added' if before is None else 'removed' if link is None else 'changed'}
            if field == 'mentor_meet_link':
                context["role"] = RoleChoices.MENTOR.value
            else:
                context["live_bookings_updated"] = len(bookings)
            log_activity(
                action='user.meet_link_update',
                entity_type='profile',
                entity_id=str(account.id),
                entity_label=account.full_name or account.username,
                context=context,
                request=request,
            )
        return Response(member_payload(account), status=status.HTTP_200_OK)


def set_mentor_meet_link(mentor, meet_link):
    """
    Make ``meet_link`` -- in its stored form, or None to remove it -- the
    permanent Google Meet link of ``mentor``, a MENTOR account (else
    NOT_A_MENTOR). Returns (account, changed). Every chapter exam of theirs
    joins it as it is now; nothing else holds a copy.
    """
    account = User.objects.select_for_update(no_key=True).filter(pk=mentor.pk).first()
    if account is None or account.role != RoleChoices.MENTOR:
        raise TeamError('NOT_A_MENTOR', 'Only a mentor has an exam Meet link.')
    if account.mentor_meet_link == meet_link:
        return account, False
    account.mentor_meet_link = meet_link
    account.save(update_fields=['mentor_meet_link', 'updated_at'])
    return account, True


class TeamMemberStatusView(TeamView):
    """
    POST /api/team/<id>/deactivate/ {reason?} and /api/team/<id>/reactivate/.

    The same lifecycle as /api/users/<id>/status/: deactivation waits until the
    account's active (Pending or Activated) students are handed over (/api/users/<id>/reassign/), and
    ends its existing sessions. ``activate`` is set in team_urls.py.
    """
    permission_classes = [IsAuthenticated, IsTeamManager]
    activate = None

    def post(self, request, pk, *args, **kwargs):
        data = request_fields(request, () if self.activate else ('reason',))
        reason = None if self.activate else clean_reason(data.get('reason'))

        with transaction.atomic():
            lock_team_changes()
            account = locked_staff_account(pk)
            check_may_change(request.user, account)
            was_deactivated = account.deactivated_at is not None or not account.is_active
            if self.activate:
                if not was_deactivated:
                    raise TeamError('ALREADY_ACTIVE', 'This account is already active.', status.HTTP_409_CONFLICT)
            else:
                if was_deactivated:
                    raise TeamError('ALREADY_DEACTIVATED', 'This account is already deactivated.', status.HTTP_409_CONFLICT)
                check_not_last_admin(account)
                assigned = active_student_count(account)
                if assigned:
                    raise TeamError(
                        'HANDOVER_REQUIRED',
                        f"Reassign this staff member's {assigned} active student(s) before deactivating.",
                        status.HTTP_409_CONFLICT,
                    )
                refusal = upcoming_booking_refusal(account, 'deactivating')
                if refusal:
                    raise TeamError('BOOKING_HANDOVER_REQUIRED', refusal, status.HTTP_409_CONFLICT)
            set_account_active(account, self.activate, actor=request.user, reason=reason)

        log_status_change(request, account, self.activate, was_deactivated, reason)
        return Response(member_payload(account), status=status.HTTP_200_OK)


class TeamPasswordResetView(TeamView):
    """
    POST /api/team/<id>/reset-password/ {temporary_password}

    The account must replace the password at its next sign-in, any lockout is
    cleared, and every existing session of the account ends (the session hash
    Django stores is derived from the old password).
    """
    permission_classes = [IsAuthenticated, IsTeamManager]

    @sensitive_variables('data', 'temporary_password')
    def post(self, request, pk, *args, **kwargs):
        data = request_fields(request, ('temporary_password',), required=('temporary_password',))
        temporary_password = data['temporary_password']

        with transaction.atomic():
            lock_team_changes()
            account = locked_staff_account(pk)
            check_may_change(request.user, account)
            check_temporary_password(temporary_password, account)
            was_locked = bool(account.locked_until and account.locked_until > timezone.now())
            account.set_password(temporary_password)
            account.must_change_password = True
            account.failed_login_count = 0
            account.locked_until = None
            account.save(update_fields=[
                'password', 'must_change_password', 'failed_login_count', 'locked_until', 'updated_at',
            ])

        log_activity(
            action='user.password_reset',
            entity_type='profile',
            entity_id=str(account.id),
            entity_label=account.full_name or account.username,
            context={"must_change_password": True, "unlocked": was_locked},
            request=request,
        )
        return Response(member_payload(account), status=status.HTTP_200_OK)


class TeamMemberPermissionsView(TeamView):
    """
    PUT /api/team/<id>/permissions/ {permissions: ["app_label.codename", ...]}

    Replaces the account's directly granted permissions. Only the catalogue's
    individually grantable ones may be named; role groups carry the rest.
    """
    permission_classes = [IsAuthenticated, IsTeamManager]

    def put(self, request, pk, *args, **kwargs):
        data = request_fields(request, ('permissions',), required=('permissions',))
        requested = data['permissions']
        if not isinstance(requested, list) or not all(isinstance(name, str) for name in requested):
            raise TeamError('INVALID_INPUT', 'permissions must be a list of permission names.')
        requested = set(requested)
        unknown = sorted(requested - grantable_permissions())
        if unknown:
            raise TeamError(
                'UNKNOWN_PERMISSION',
                f"Only approved permissions can be assigned: {', '.join(unknown)} is not one.",
                permissions=unknown,
            )

        with transaction.atomic():
            lock_team_changes()
            account = locked_staff_account(pk)
            check_may_change(request.user, account)
            current = set(granted_permissions(account))
            added, removed = requested - current, current - requested
            # The catalogue's ceiling for the account's role. Removing a grant
            # beyond it is always allowed: that only tidies up.
            beyond_role = sorted(added - allowed_for_role(account.role))
            if beyond_role:
                raise TeamError(
                    'PERMISSION_NOT_ALLOWED_FOR_ROLE',
                    f"{account.get_role_display()} accounts cannot hold: {', '.join(beyond_role)}.",
                    permissions=beyond_role,
                )
            not_held = sorted(name for name in added | removed if not has_app_permission(request.user, name, request))
            if not_held:
                raise TeamError(
                    'PERMISSION_NOT_GRANTABLE',
                    'You can only grant or revoke permissions you hold yourself.',
                    status.HTTP_403_FORBIDDEN,
                    permissions=not_held,
                )
            if added:
                account.user_permissions.add(*permission_objects(added))
            if removed:
                account.user_permissions.remove(*permission_objects(removed))

        if added or removed:
            log_activity(
                action='user.permissions_update',
                entity_type='profile',
                entity_id=str(account.id),
                entity_label=account.full_name or account.username,
                changes={"permissions": {"old": sorted(current), "new": sorted(requested)}},
                context={"added": sorted(added), "removed": sorted(removed)},
                request=request,
            )
        return Response(member_payload(account), status=status.HTTP_200_OK)


class TeamPermissionCatalogueView(TeamView):
    """GET /api/team/permissions/ -- the individually grantable permissions, and what the caller may grant."""
    permission_classes = [IsAuthenticated, IsTeamManager]

    def get(self, request, *args, **kwargs):
        return Response(
            [
                {
                    "permission": name,
                    "label": CATALOGUE[name]['label'],
                    "module": CATALOGUE[name]['module'],
                    "can_grant": has_app_permission(request.user, name, request),
                }
                for name in sorted(grantable_permissions())
            ],
            status=status.HTTP_200_OK,
        )
