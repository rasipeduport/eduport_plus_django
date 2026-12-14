"""
Helpers for the multi-profile (one parent account -> many students) model.

A parent account (``User`` with role STUDENT) may own several ``Student`` rows.
Which one the learn frontend is currently acting on is stored in the
``ep-student-id`` cookie. These helpers centralise reading that selection so
every student-facing endpoint scopes to the same child.

The student account lifecycle (students.lifecycle) gates self-access: an
administrator's ``INACTIVE`` (paused) and ``EXPIRED`` (archived) both block
(``BLOCKING_STATUSES``); ``PENDING`` and ``ACTIVATED`` use Learn. Blocked
personas are still *returned* by ``get_account_students`` -- the frontend
needs them to tell "access ended" apart from "no account yet" -- but they are
never usable: they cannot be selected and no student-facing endpoint operates
on them. An account all of whose personas are blocked cannot sign in to Learn
(accounts.views) and is refused every other API request
(accounts.middleware.StudentAccessMiddleware): ``account_access_block``.
"""

EP_STUDENT_COOKIE = 'ep-student-id'

# students.models.BLOCKED_STATUSES: set by an administrator, refused by Learn.
BLOCKING_STATUSES = ('INACTIVE', 'EXPIRED')

# What a blocked account is told, by the status that blocks it.
ACCESS_ENDED_MESSAGES = {
    'INACTIVE': 'Your Eduport Plus account is inactive. Please contact your mentor or our support team to '
                'reactivate it.',
    'EXPIRED': 'Your access to Eduport Plus has ended. Please contact your mentor or our support team if you '
               'think this is a mistake.',
}


def get_account_students(user):
    """All students owned by this account (any status), oldest admission first."""
    from students.models import Student
    return Student.objects.filter(profile=user).order_by('created_at')


def get_usable_students(user):
    """The account's students that may act in the Learn app (neither inactive nor expired)."""
    return get_account_students(user).exclude(status__in=BLOCKING_STATUSES)


def account_access_block(user):
    """
    'INACTIVE' or 'EXPIRED' when the account has students and every one of them
    is blocked -- 'INACTIVE' if any is only paused -- else None (one usable, or
    none linked yet: the waiting room).
    """
    statuses = set(get_account_students(user).values_list('status', flat=True))
    if not statuses or statuses - set(BLOCKING_STATUSES):
        return None
    return 'INACTIVE' if 'INACTIVE' in statuses else 'EXPIRED'


def access_ended_response_data(block):
    """The body of every refusal of a blocked account (``block``: account_access_block)."""
    return {
        'error': 'STUDENT_ACCESS_ENDED',
        'status': block.lower(),
        'message': ACCESS_ENDED_MESSAGES[block],
    }


def resolve_selected_student(request):
    """
    Return the ``Student`` the request is acting on, or ``None`` if it cannot
    be resolved unambiguously. Only usable (neither inactive nor expired)
    personas are ever resolved — a cookie pointing at a blocked persona is
    ignored, and an
    account whose sole usable persona remains is auto-selected onto it
    (mirrors the original Learn layout's ``usable`` handling).

    Resolution order:
      1. The usable student named by the ``ep-student-id`` cookie, if it
         belongs to this account.
      2. The sole usable student, when the account has exactly one.
      3. ``None`` -- several usable students and none selected, so the caller
         should prompt the user to pick one (or no usable students at all).
    """
    students = list(get_usable_students(request.user))
    if not students:
        return None

    selected_id = request.COOKIES.get(EP_STUDENT_COOKIE)
    if selected_id:
        for student in students:
            if str(student.id) == selected_id:
                return student

    if len(students) == 1:
        return students[0]

    return None
