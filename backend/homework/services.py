"""
Homework domain rules (the Supabase homework RLS + trigger, with the tutor as
grader). The assignment is the session's homework content; everything here is
about the row that follows it.
"""
import os
from django.db import transaction
from django.utils import timezone

from activity.utils import log_activity
from exams.services import score_entry, validate_score
from sessions.models import SessionStatusChoices
from .models import HOMEWORK_MAX_SCORE, Homework, HomeworkStatusChoices, HomeworkFile


class HomeworkStateError(Exception):
    """A transition or edit the lifecycle refuses. The view answers 409."""


# correct_homework_score: the request did not mention feedback, so it stays.
KEEP_FEEDBACK = object()


# ------------------------------------------------------------ assignment

def has_homework_content(session):
    """Whether the session carries an assignment (a URL or an uploaded file)."""
    return bool((session.homework_link or '').strip())


def _staff(actor):
    return actor if (actor is not None and getattr(actor, 'is_authenticated', False)) else None


def sync_homework_for_session(session, actor=None, request=None, source='links'):
    """
    Keep the Homework row in step with the session's homework content. One
    row per session, never deleted:

    - an ATTENDED session with homework content gets an ASSIGNED row the
      first time that is true (homework.assign);
    - content removed while the row is still ASSIGNED (nothing submitted)
      WITHDRAWS it: the student no longer sees or submits it, no one grades
      it, no API serves it (homework.withdraw);
    - content added again to a WITHDRAWN row reinstates it as ASSIGNED
      (homework.assign, context reinstated);
    - a SUBMITTED or SCORED row is never touched: its assignment is locked
      (assert_assignment_editable) and the student's work stays.

    Returns the row it created, withdrew or reinstated, or None.
    """
    has_content = has_homework_content(session)
    with transaction.atomic():
        # Under the row's lock: a submission racing the removal either lands
        # first (the row is SUBMITTED and stays) or finds it withdrawn.
        homework = Homework.objects.select_for_update().filter(session=session).first()
        if homework is None:
            if session.status != SessionStatusChoices.ATTENDED or not has_content:
                return None
            homework = Homework.objects.create(session=session, student=session.student, assigned_by=_staff(actor))
            action, changes, context = 'homework.assign', None, {}
        elif not has_content and homework.status == HomeworkStatusChoices.ASSIGNED:
            homework.status = HomeworkStatusChoices.WITHDRAWN
            homework.withdrawn_at = timezone.now()
            homework.withdrawn_by = _staff(actor)
            homework.save(update_fields=['status', 'withdrawn_at', 'withdrawn_by', 'updated_at'])
            action, changes, context = 'homework.withdraw', {"status": {"old": "assigned", "new": "withdrawn"}}, {}
        elif has_content and homework.status == HomeworkStatusChoices.WITHDRAWN:
            homework.status = HomeworkStatusChoices.ASSIGNED
            homework.assigned_by = _staff(actor)
            homework.assigned_at = timezone.now()
            homework.withdrawn_at = None
            homework.withdrawn_by = None
            homework.save(update_fields=['status', 'assigned_by', 'assigned_at', 'withdrawn_at', 'withdrawn_by', 'updated_at'])
            action = 'homework.assign'
            changes, context = {"status": {"old": "withdrawn", "new": "assigned"}}, {"reinstated": True}
        else:
            return None

    log_activity(
        action=action,
        entity_type='homework',
        entity_id=str(homework.id),
        entity_label=session.title,
        student=session.student,
        changes=changes,
        context={"session_id": str(session.id), "source": source, **context},
        request=request,
        actor=actor,
    )
    return homework


def assert_assignment_editable(session):
    """
    The assignment may change while the homework is still ASSIGNED (or
    WITHDRAWN, which re-adding reinstates); once the student has submitted
    (or the tutor has scored) it is locked.
    """
    homework = Homework.objects.filter(session=session).only('status').first()
    if homework and homework.status in (HomeworkStatusChoices.SUBMITTED, HomeworkStatusChoices.SCORED):
        raise HomeworkStateError(
            "The homework has already been submitted; its assignment can no longer be changed."
        )


# ------------------------------------------------------------ lifecycle

def assert_homework_transition(homework, new_status):
    allowed = {
        (HomeworkStatusChoices.ASSIGNED, HomeworkStatusChoices.SUBMITTED),
        (HomeworkStatusChoices.SUBMITTED, HomeworkStatusChoices.SCORED),
    }
    if (homework.status, new_status) in allowed:
        return
    raise HomeworkStateError(
        f'Illegal homework status transition: {homework.status.lower()} -> {new_status.lower()}'
    )


def _basename(name, fallback):
    return os.path.basename(name or '')[:255] or fallback


def store_submission_files(homework, validated, user):
    rows = []
    for upload, content_type, ext in validated:
        row = HomeworkFile(
            homework=homework,
            kind=HomeworkFile.SUBMISSION,
            file_name=_basename(upload.name, f'submission{ext}'),
            content_type=content_type,
            size_bytes=upload.size,
            extension=ext,
            uploaded_by=user,
        )
        row.file.save(f'{row.id}{ext}', upload, save=False)
        row.save()
        rows.append(row)
    return rows


def submit_homework(homework, validated, student_user):
    """ASSIGNED -> SUBMITTED with the student's files. Caller holds the row lock."""
    if homework.status == HomeworkStatusChoices.WITHDRAWN:
        raise HomeworkStateError('This homework was withdrawn and can no longer be submitted')
    if homework.status != HomeworkStatusChoices.ASSIGNED:
        raise HomeworkStateError('This homework has already been submitted')
    assert_homework_transition(homework, HomeworkStatusChoices.SUBMITTED)
    rows = store_submission_files(homework, validated, student_user)
    homework.status = HomeworkStatusChoices.SUBMITTED
    homework.submitted_at = timezone.now()
    homework.save(update_fields=['status', 'submitted_at', 'updated_at'])
    return rows


def score_homework(homework, score, max_score, feedback, actor):
    """SUBMITTED -> SCORED by the tutor or an admin. Caller holds the row lock."""
    if homework.status != HomeworkStatusChoices.SUBMITTED:
        raise HomeworkStateError('Only a submitted homework can be scored')
    score_val, max_val = validate_score(score, max_score, limit=HOMEWORK_MAX_SCORE)
    assert_homework_transition(homework, HomeworkStatusChoices.SCORED)
    homework.status = HomeworkStatusChoices.SCORED
    homework.score = score_val
    homework.max_score = max_val
    homework.feedback = feedback or None
    homework.scored_by = actor
    homework.scored_at = timezone.now()
    homework.save()
    return homework


def correct_homework_score(homework, score, max_score, feedback=KEEP_FEEDBACK):
    """
    Correct the result of a SCORED homework in place (same row, status stays
    SCORED). Caller holds the row lock. ``feedback``: KEEP_FEEDBACK leaves it
    as it is, None or text replaces it.

    ``scored_by`` / ``scored_at`` keep recording the original grading, so the
    scorecard keeps the entry where it was; who corrected what, and when, is
    the ``homework.correct_score`` activity entry the caller writes from the
    returned changes. Returns that changes dict -- the previous and new score
    and maximum always, the feedback only when it changed -- or {} when the
    request changes nothing (no write, nothing to log).
    """
    if homework.status != HomeworkStatusChoices.SCORED:
        raise HomeworkStateError('Only a scored homework can have its score corrected')
    score_val, max_val = validate_score(score, max_score, limit=HOMEWORK_MAX_SCORE)
    new_feedback = homework.feedback if feedback is KEEP_FEEDBACK else (feedback or None)

    if (score_val, max_val, new_feedback) == (homework.score, homework.max_score, homework.feedback):
        return {}
    changes = {
        'score': {'old': homework.score, 'new': score_val},
        'max_score': {'old': homework.max_score, 'new': max_val},
    }
    if new_feedback != homework.feedback:
        changes['feedback'] = {'old': homework.feedback, 'new': new_feedback}

    homework.score = score_val
    homework.max_score = max_val
    homework.feedback = new_feedback
    homework.save(update_fields=['score', 'max_score', 'feedback', 'updated_at'])
    return changes


# ------------------------------------------------------------ permissions

def can_grade(user, student, request=None):
    """
    Whoever holds accounts.score_homework, for a student within their homework
    scope: admins any student, a tutor their allocated students. Mentors do not
    hold it.
    """
    from accounts.authz import has_app_permission
    from core.querysets import reaches
    return has_app_permission(user, 'accounts.score_homework', request) and reaches('homework', user, student, request)


def can_view_submission(user, homework, request=None):
    """
    Submission files: the owning student, and whoever holds
    accounts.view_homework_submissions (admins, tutors), always; anyone else
    who may see the homework (mentors) only once it is scored -- the Supabase
    rule. Callers scope the homework row itself first.
    """
    from accounts.authz import has_any_app_permission, has_app_permission
    from core.querysets import HOMEWORK_VIEW_PERMISSIONS
    if user.role == 'STUDENT':
        return True
    if has_app_permission(user, 'accounts.view_homework_submissions', request):
        return True
    return homework.status == HomeworkStatusChoices.SCORED and has_any_app_permission(
        user, HOMEWORK_VIEW_PERMISSIONS, request
    )


def active_homework(queryset=None):
    """Homework any API may serve: everything but WITHDRAWN rows."""
    qs = Homework.objects.all() if queryset is None else queryset
    return qs.exclude(status=HomeworkStatusChoices.WITHDRAWN)


def homework_history_exists(student):
    return Homework.objects.filter(student=student).exists()


# ------------------------------------------------------------ scorecard

def collect_homework_entries(student):
    """Scored homework as scorecard entries, timestamped by scored_at (Learn getScorecard)."""
    entries = []
    rows = Homework.objects.filter(
        student=student, status=HomeworkStatusChoices.SCORED, scored_at__isnull=False
    ).only('score', 'max_score', 'scored_at')
    for row in rows:
        entry = score_entry('homework', 'Homework', row.score, row.max_score, row.scored_at, entry_id=row.id)
        if entry:
            entries.append(entry)
    return entries
