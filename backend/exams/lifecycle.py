"""
Chapter-exam lifecycle: Start Exam and Mark as Completed, and the rules every
other chapter-exam write checks against them.

    Scheduled -> In Progress -> Completed -> Scored

* Start Exam: the student's mentor or an administrator (the exam views check
  ``accounts.record_exam_result`` within the caller's exam scope), only while
  the exam is SCHEDULED, from START_EARLY (the same 5 minutes classes use)
  before its scheduled start until its scheduled end, by the server's clock.
  It records ``started_at`` / ``started_by``; the status stays SCHEDULED and the
  Hub shows the exam In Progress. Starting again changes nothing.
* Mark as Completed: only once started, at any time after -- before or after
  the scheduled end. It records ``completed_at`` / ``completed_by`` and moves
  the exam to ATTENDED, without a score yet. Completing again changes nothing.
  Nothing completes an exam on its own, and one never started is never
  completed: it stays Not Started until it is cancelled.
* The result (score X/Y, recording link, question papers) is recorded only on
  a completed (ATTENDED) exam, and edited there afterwards.
* Rescheduling and cancelling stop at the start.

Every write here re-reads the exam row under SELECT ... FOR UPDATE, so two
clicks -- a mentor's and an administrator's -- can never both act. Additional
exams have their own lifecycle (assigned -> submitted -> scored); nothing here
touches them.
"""
from django.utils import timezone

from sessions.lifecycle import START_EARLY
from .models import Exam, ExamStatusChoices

# Refusal codes, answered as {"error": <message>, "code": <code>, ...}.
EXAM_NOT_ALLOWED = 'EXAM_NOT_ALLOWED'              # the caller lacks the permission (403)
EXAM_OUT_OF_SCOPE = 'EXAM_OUT_OF_SCOPE'            # not a student of theirs (403)
EXAM_CANCELLED = 'EXAM_CANCELLED'
EXAM_COMPLETED = 'EXAM_COMPLETED'
EXAM_STARTED = 'EXAM_STARTED'
EXAM_NOT_STARTED = 'EXAM_NOT_STARTED'
EXAM_NOT_COMPLETED = 'EXAM_NOT_COMPLETED'
EXAM_START_TOO_EARLY = 'EXAM_START_TOO_EARLY'
EXAM_START_WINDOW_CLOSED = 'EXAM_START_WINDOW_CLOSED'

# Kept word for word from before the lifecycle: the refusals a client already knows.
NOT_SCHEDULED_MESSAGE = 'Only a scheduled exam can be rescheduled or cancelled'
CANCELLED_RESULT_MESSAGE = 'A cancelled exam has no result to record'


class ExamLifecycleError(Exception):
    """A refusal with its API code, HTTP status and message; exams.views answers it as it is."""

    def __init__(self, code, message, status=409, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra

    def response_data(self):
        return {'error': self.message, 'code': self.code, **self.extra}


def start_opens_at(exam):
    """The first moment ``exam`` may be started: START_EARLY before its scheduled start."""
    return exam.start_time - START_EARLY


def locked(exam):
    """``exam``'s row, re-read under FOR UPDATE (that row only)."""
    return Exam.objects.select_for_update().get(pk=exam.pk)


def start_exam(exam, user, now=None):
    """
    Record that ``user`` has started ``exam``; returns (exam, changed). Call
    inside ``transaction.atomic()``, after the caller's permission and scope
    are checked. Only a SCHEDULED exam (EXAM_CANCELLED, EXAM_COMPLETED), only
    from START_EARLY before its start (EXAM_START_TOO_EARLY) until its end
    (EXAM_START_WINDOW_CLOSED). An exam already started is left as it is,
    keeping who started it first.
    """
    exam = locked(exam)
    at = now or timezone.now()
    if exam.status == ExamStatusChoices.CANCELLED:
        raise ExamLifecycleError(EXAM_CANCELLED, 'This exam was cancelled, so it cannot be started.')
    if exam.status == ExamStatusChoices.ATTENDED:
        raise ExamLifecycleError(EXAM_COMPLETED, 'This exam is already completed.')
    if exam.started_at is not None:
        return exam, False
    if at < start_opens_at(exam):
        raise ExamLifecycleError(
            EXAM_START_TOO_EARLY,
            'It is too early to start this exam. You can start it from 5 minutes before its scheduled time.',
            opens_at=start_opens_at(exam).isoformat(),
        )
    if at >= exam.end_time:
        raise ExamLifecycleError(
            EXAM_START_WINDOW_CLOSED, "This exam's scheduled time has passed, so it can no longer be started."
        )
    exam.started_at = at
    exam.started_by = user
    exam.save(update_fields=['started_at', 'started_by', 'updated_at'])
    return exam, True


def complete_exam(exam, user, now=None):
    """
    Record that ``user`` has marked ``exam`` completed; returns (exam, changed).
    Call inside ``transaction.atomic()``, after the caller's permission and
    scope are checked. Only once started (EXAM_NOT_STARTED), never on a
    cancelled exam (EXAM_CANCELLED) or on one whose result was recorded before
    the lifecycle existed (EXAM_COMPLETED). A completed exam is left as it is,
    keeping who completed it first. The score, recording and files are not
    touched.
    """
    exam = locked(exam)
    at = now or timezone.now()
    if exam.status == ExamStatusChoices.CANCELLED:
        raise ExamLifecycleError(EXAM_CANCELLED, 'This exam was cancelled, so it cannot be completed.')
    if exam.status == ExamStatusChoices.ATTENDED:
        if exam.completed_at is not None:
            return exam, False
        raise ExamLifecycleError(EXAM_COMPLETED, 'This exam is already completed.')
    if exam.started_at is None:
        raise ExamLifecycleError(
            EXAM_NOT_STARTED, 'This exam was never started, so it cannot be marked completed.'
        )
    exam.status = ExamStatusChoices.ATTENDED
    # Never before the start it follows, should the clock have stepped back.
    exam.completed_at = max(at, exam.started_at)
    exam.completed_by = user
    exam.save(update_fields=['status', 'completed_at', 'completed_by', 'updated_at'])
    return exam, True


def check_changeable(exam):
    """Whether ``exam`` may still be rescheduled or cancelled: scheduled and not started."""
    if exam.status == ExamStatusChoices.CANCELLED:
        raise ExamLifecycleError(EXAM_CANCELLED, NOT_SCHEDULED_MESSAGE)
    if exam.status == ExamStatusChoices.ATTENDED:
        raise ExamLifecycleError(EXAM_COMPLETED, NOT_SCHEDULED_MESSAGE)
    if exam.started_at is not None:
        raise ExamLifecycleError(
            EXAM_STARTED, 'This exam has started, so it can no longer be rescheduled or cancelled.'
        )


def check_result_allowed(exam):
    """Whether ``exam``'s result may be recorded or edited: only once it is completed (ATTENDED)."""
    if exam.status == ExamStatusChoices.CANCELLED:
        raise ExamLifecycleError(EXAM_CANCELLED, CANCELLED_RESULT_MESSAGE)
    if exam.status != ExamStatusChoices.ATTENDED:
        raise ExamLifecycleError(
            EXAM_NOT_COMPLETED, 'Mark the exam as completed before recording its result.'
        )
