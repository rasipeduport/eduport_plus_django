"""
Student presentation helpers shared by the list and the profile endpoints.

``serialize_students`` is the one place the Hub's student row is shaped, so the
list (`GET /api/students/`) and the profile header
(`GET /api/students/<id>/profile/`, through ``serialize_student``)
can never drift apart. ``build_profile_stats`` adds the cross-module counters
the profile's Overview tab reads: they are computed here rather than in the
browser so a profile is one request, and so the numbers can never exceed what
the caller is allowed to see -- every block goes through the same
``core.querysets`` scoping the list endpoints use.

What a caller is shown follows their permissions, never their role:
``accounts.view_full_student_record`` decides between the full row and the
cut-down one, and the exam permissions decide whether exam counters appear.
"""
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Count, Prefetch, Q, Sum
from django.utils import timezone

from core.querysets import EXAM_VIEW_PERMISSIONS, scope_exams
from sessions.models import Session, SessionStatusChoices
from sessions.lifecycle import ClassState
from sessions.services import apply_content_filter, calculate_credits_used, historical_attended_hours, state_q
from students.models import CURRENT_STATUSES, StudentOpeningBalance


# Without accounts.view_full_student_record (tutors) a student row carries no
# contact details, no quota and no assignment history -- "enough to identify a
# student and join their class". The list and the profile are cut to the same
# shape, server-side, because a tutor has no write path that could be confused
# by the missing keys (decision D2: the list used to hand tutors the full row
# and leave the hiding to the browser).
#
# Mentors hold the permission and keep the full row: their profile view hides
# email and state the way their columns do, but the payload must stay complete
# because "Edit Profile" posts back every field it knows -- a redacted mentor
# payload would blank the columns it could not see.
TUTOR_VISIBLE_FIELDS = (
    'id', 'student_code', 'full_name', 'status', 'status_note',
    'grade', 'syllabus', 'meet_link', 'created_at', 'timezone',
    'profile', 'mentor_profile', 'tutor_profile',
)


def _sees_full_record(user, request=None):
    """
    Whoever holds accounts.view_full_student_record gets the complete student
    record; everyone else the tutor's cut-down view, so an account without the
    permission gets the narrow view.
    """
    from accounts.authz import has_app_permission
    return has_app_permission(user, 'accounts.view_full_student_record', request)


def _sees_exams(user, request=None):
    from accounts.authz import has_any_app_permission
    return has_any_app_permission(user, EXAM_VIEW_PERMISSIONS, request)


def _profile_brief(user):
    if not user:
        return None
    return {
        "id": str(user.id),
        "full_name": user.full_name or "",
        "email": user.email,
    }


@dataclass(frozen=True)
class RowDetails:
    """What a student's row shows from other tables (``row_details``); empty for a quota synced from the sheet."""
    historical_hours: float | None = None
    additional_hours: dict | None = None
    # The plan they enrolled on, with its quote, chapters and AutoPay loaded.
    purchase: object | None = None
    # Received on that plan's sale so far; read only when it has an AutoPay.
    received_amount: Decimal = Decimal('0')


def row_details(students):
    """
    ``{student id: RowDetails}`` for ``students``, in a fixed number of queries
    however many there are. Anything a row needs from another table is loaded
    here for all of them at once: a query inside ``_serialize`` would run once
    per student in the list.
    """
    ids = [student.pk for student in students if student.quota_source == 'PAYMENTS']
    if not ids:
        return {}
    from sales.additional_hours import quota_summaries
    from sales.models import QuoteChapter
    from sales.payment_models import Payment, Purchase
    from sales.payments import received_payments

    # Hours a prefilled student attended before their classes were kept here:
    # used quota with no session rows, so the Hub's booking drawer adds them to the classes it lists.
    historical = dict(StudentOpeningBalance.objects.filter(student_id__in=ids).values_list('student_id', 'attended_hours'))
    # Hours an administrator added on top of the plans (sales.additional_hours): already in
    # total_class_quota, some perhaps still to be paid for.
    additional = quota_summaries(ids)
    purchases = {}
    for purchase in Purchase.objects.filter(
        student_id__in=ids, is_initial=True, sale__kind__in=['NEW', 'TOKEN'],
    ).select_related('quote__revision', 'autopay__created_by').prefetch_related(
        Prefetch('quote__chapters', queryset=QuoteChapter.objects.select_related('chapter').order_by('chapter__position')),
        'autopay__installments',
    ).order_by('pk'):
        purchases.setdefault(purchase.student_id, purchase)
    with_autopay = [purchase.sale_id for purchase in purchases.values() if hasattr(purchase, 'autopay')]
    received = dict(
        received_payments(Payment.objects.filter(sale_id__in=with_autopay))
        .order_by().values('sale_id').annotate(amount_received=Sum('amount')).values_list('sale_id', 'amount_received')
    ) if with_autopay else {}

    details = {}
    for pk in ids:
        purchase = purchases.get(pk)
        details[pk] = RowDetails(
            historical_hours=float(historical.get(pk) or 0) or None,
            additional_hours=additional.get(pk),
            purchase=purchase,
            received_amount=received.get(purchase.sale_id, Decimal('0')) if purchase else Decimal('0'),
        )
    return details


def serialize_students(students):
    """The rows of ``students`` in order, their details loaded together. What every list of students uses."""
    students = list(students)
    details = row_details(students)
    return [_serialize(student, details.get(student.pk, RowDetails())) for student in students]


def serialize_student(student):
    """One student's row, the same as in the list (``serialize_students``)."""
    return serialize_students([student])[0]


def _serialize(student, details):
    """
    The student row as both the Hub's students table and the profile header
    read it. Shape is load-bearing for the SPA -- extend, don't rename.
    Runs no query of its own: what it needs comes in ``details``.
    """
    learning_plan = None
    autopay_summary = None
    additional_hours = details.additional_hours
    historical_hours = details.historical_hours
    purchase = details.purchase
    if purchase:
        from sales.pricing import plain
        from sales import quotes
        quote = purchase.quote
        learning_plan = {'syllabus': quote.revision.title, 'revision': quote.revision.number,
                         'plan_type': quote.plan_type, 'class_mode': quotes._class_mode(quote),
                         'purchased_classes': plain(purchase.classes), 'paid_classes': plain(student.total_class_quota),
                         'chapters': [{'position': row.chapter.position, 'name': row.chapter.name, 'classes': plain(row.classes)}
                                      for row in quote.chapters.all()]}
        agreement = getattr(purchase, 'autopay', None)
        if agreement:
            from sales.autopay import attention_status as autopay_attention
            # In position order (AutopayInstallment.Meta).
            installments = list(agreement.installments.all())
            future = [row for row in installments if row.position > 0 and row.status != 'PAID']
            if agreement.collection_engine == 'STRIPE_BILLING':
                now = timezone.now()
                future = [row for row in future if row.due_at > now]
            # A cancelled AutoPay collects nothing more; what is left is paid by hand.
            next_row = None if agreement.cancelled_at or not future else future[0]
            attention_status = autopay_attention(agreement, [row.status for row in installments])
            autopay_summary = {'id': str(agreement.pk), 'status': agreement.status, 'setup_status': agreement.setup_status,
                'billing_timezone': agreement.billing_timezone, 'next_collection_at': next_row.due_at.isoformat() if next_row else None,
                'remaining_amount': plain(purchase.amount - details.received_amount),
                'creator': agreement.created_by.full_name or agreement.created_by.username, 'creator_role': agreement.creator_role, 'source': agreement.source,
                'attention_status': attention_status,
                'collection_engine': agreement.collection_engine, 'billing_status': agreement.billing_status,
                'stripe_subscription_id': agreement.stripe_subscription_id, 'stripe_subscription_status': agreement.stripe_subscription_status}
    return {
        **({'learning_plan': learning_plan} if learning_plan else {}),
        **({'autopay': autopay_summary} if autopay_summary else {}),
        **({'additional_hours': additional_hours} if additional_hours else {}),
        **({'historical_attended_hours': _round1(historical_hours)} if historical_hours else {}),
        "id": str(student.id),
        "student_code": student.student_code,
        "full_name": student.full_name,
        "mobile_number": student.mobile_number or "",
        "country": student.country or "",
        "state": student.state or "",
        "school_name": student.school_name or "",
        "grade": student.grade or "",
        "syllabus": student.syllabus or "",
        "admission_date": student.admission_date.isoformat() if student.admission_date else None,
        "created_at": student.created_at.isoformat(),
        "meet_link": student.meet_link or "",
        "total_class_quota": student.total_class_quota,
        "quota_source": student.quota_source,
        "remarks_for_mentor": student.remarks_for_mentor or "",
        "status": student.status.lower(),
        "status_note": student.status_note or "",
        # What Reactivate or Restore would return an Inactive or Expired student
        # to (students.lifecycle): 'pending' or 'activated'; None otherwise.
        "restores_to": _restores_to(student),
        # Raw value: the scheduling sheet tells "unset" (offer the IST
        # default, say it is unset) apart from an explicit choice.
        "timezone": student.timezone,
        "profile": {
            "email": student.profile.email if student.profile else "",
            "avatar_url": student.profile.avatar_url if student.profile else None
        } if student.profile else None,
        "mentor_profile": _profile_brief(student.mentor),
        "tutor_profile": _profile_brief(student.tutor),
    }


def _restores_to(student):
    from students.lifecycle import restore_target
    from students.models import BLOCKED_STATUSES
    return restore_target(student).lower() if student.status in BLOCKED_STATUSES else None


def redact_student(data, user, request=None):
    """
    Cut the student row down to what this caller may see of it. Keys are
    removed rather than blanked so the SPA can tell "not visible to you" from
    "empty on the student".
    """
    from accounts.authz import has_app_permission
    if not (has_app_permission(user, 'accounts.view_all_students', request) and has_app_permission(user, 'accounts.manage_initial_sales', request)):
        data.pop('autopay', None)
    if not _sees_full_record(user, request):
        kept = {key: value for key, value in data.items() if key in TUTOR_VISIBLE_FIELDS}
        if kept.get('profile'):
            # The tutor's column set carries the avatar but no contact details.
            kept['profile'] = {"avatar_url": kept['profile'].get('avatar_url')}
        return kept
    return data


# CURRENT_STATUSES (students.models): the students still enrolled -- Pending,
# Activated or Inactive; the Expired are the archive.


def pending_assignment(students):
    """
    ``students`` narrowed to the current ones still waiting for a mentor, a
    tutor or both -- each student once, whichever is missing. This is what the
    Admin Hub sidebar counts beside Enrolled Students (GET
    /api/students/?assignment=pending).
    """
    return students.filter(status__in=CURRENT_STATUSES).filter(Q(mentor__isnull=True) | Q(tutor__isnull=True))


def _round1(value):
    """One decimal place, with -0.0 and 7.000000001 normalised away."""
    return round(value + 0.0, 1)


def _session_stats(student):
    counts = Session.objects.filter(student=student).aggregate(
        total=Count('id'),
        scheduled=Count('id', filter=Q(status=SessionStatusChoices.SCHEDULED)),
        attended=Count('id', filter=Q(status=SessionStatusChoices.ATTENDED)),
        cancelled=Count('id', filter=Q(status=SessionStatusChoices.CANCELLED)),
        upcoming=Count('id', filter=Q(
            status=SessionStatusChoices.SCHEDULED, start_time__gte=timezone.now()
        )),
    )
    # "Pending" is derived from the link columns, never stored -- the same
    # definition Session.display_status and the ?content= filter use.
    counts['pending'] = apply_content_filter(
        Session.objects.filter(student=student), 'missing_content'
    ).count()
    # Where the classes stand (sessions.lifecycle.class_state): recorded as
    # not conducted, and ended with their notes due or never started.
    now = timezone.now()
    counts.update(Session.objects.filter(student=student).aggregate(
        not_conducted=Count('id', filter=state_q(ClassState.NOT_CONDUCTED, now)),
        notes_due=Count('id', filter=state_q(ClassState.NOTES_DUE, now)),
        not_started=Count('id', filter=state_q(ClassState.NOT_STARTED, now)),
    ))
    return counts


def _quota_stats(student):
    purchased = float(student.total_class_quota or 0)
    used = calculate_credits_used(student)
    historical = historical_attended_hours(student)
    return {
        "purchased": student.total_class_quota or 0,
        # Includes a prefilled student's historical hours (students.StudentOpeningBalance).
        "used_hours": _round1(used),
        # Can go negative only if a quota was lowered after booking; the UI
        # shows the overdraft rather than clamping it away.
        "remaining_hours": _round1(purchased - used),
        **({"historical_attended_hours": _round1(historical)} if historical else {}),
    }


def _hours_number(value):
    """Hours as JSON shows them: 3 for a whole number, 61.5 otherwise."""
    value = _round1(value)
    return int(value) if value.is_integer() else value


def historical_hours(student):
    """
    The hours a prefilled student attended before Eduport Plus (students.StudentOpeningBalance), as JSON shows
    hours, or 0. They are always reported on their own, beside the classes attended in Eduport Plus.
    """
    return _hours_number(historical_attended_hours(student))


def quota_stats(student):
    """
    The profile's quota block on its own -- what the manual "Sync from sheet"
    action returns so the cards can repaint without a second profile fetch.
    Same function, same numbers as ``build_profile_stats()['quota']``.
    """
    return _quota_stats(student)


def _exam_stats(student, user, request=None):
    """
    Chapter + additional exam counters, or ``None`` for a caller with no exam
    access at all (tutors). Scoped through the same helper the exams endpoints
    use, so the counts can never describe rows the caller cannot open.
    """
    from exams.models import (
        AdditionalExam,
        AdditionalExamStatusChoices,
        Exam,
        ExamStatusChoices,
    )

    if not _sees_exams(user, request):
        # Tutors are scoped to no exams at all, and "0 exams" would read as a
        # fact about the student rather than about the caller's access.
        return None

    exams = scope_exams(Exam.objects.filter(student=student), user, request)
    additional = scope_exams(AdditionalExam.objects.filter(student=student), user, request)

    chapter = exams.aggregate(
        total=Count('id'),
        scheduled=Count('id', filter=Q(status=ExamStatusChoices.SCHEDULED)),
        attended=Count('id', filter=Q(status=ExamStatusChoices.ATTENDED)),
        cancelled=Count('id', filter=Q(status=ExamStatusChoices.CANCELLED)),
        upcoming=Count('id', filter=Q(
            status=ExamStatusChoices.SCHEDULED, start_time__gte=timezone.now()
        )),
    )
    # Unweighted mean of the per-exam percentages, matching the Learn
    # scorecard's arithmetic (each item rounded, then averaged).
    scored = exams.filter(
        status=ExamStatusChoices.ATTENDED, score__isnull=False, max_score__gt=0
    ).values_list('score', 'max_score')
    percentages = [round(score / max_score * 100) for score, max_score in scored]
    chapter['scored'] = len(percentages)
    chapter['average_pct'] = _round1(sum(percentages) / len(percentages)) if percentages else None

    extra = additional.aggregate(
        total=Count('id'),
        assigned=Count('id', filter=Q(status=AdditionalExamStatusChoices.ASSIGNED)),
        submitted=Count('id', filter=Q(status=AdditionalExamStatusChoices.SUBMITTED)),
        scored=Count('id', filter=Q(status=AdditionalExamStatusChoices.SCORED)),
    )
    return {"chapter": chapter, "additional": extra}


def _homework_stats(student):
    from homework.models import Homework, HomeworkStatusChoices

    # Homework rows only ever exist for this student's own sessions, so the
    # mentor/tutor scoping that core.querysets applies to the list endpoint is
    # already satisfied by the student filter.
    return Homework.objects.filter(student=student).exclude(status=HomeworkStatusChoices.WITHDRAWN).aggregate(
        total=Count('id'),
        assigned=Count('id', filter=Q(status=HomeworkStatusChoices.ASSIGNED)),
        submitted=Count('id', filter=Q(status=HomeworkStatusChoices.SUBMITTED)),
        scored=Count('id', filter=Q(status=HomeworkStatusChoices.SCORED)),
    )


def build_profile_stats(student, user, request=None):
    """
    The Overview tab's numbers in one pass. ``exams`` is ``None`` when the
    caller has no exam access (tutor), which is how the SPA decides whether to
    render the Exams tab at all.
    """
    stats = {
        "quota": _quota_stats(student),
        "sessions": _session_stats(student),
        "homework": _homework_stats(student),
        "exams": _exam_stats(student, user, request),
    }
    if not _sees_full_record(user, request):
        # The tutor's students table deliberately omits quota.
        stats.pop('quota')
    return stats


def profile_highlights(student, user, request=None):
    """
    The "Next up" strip: the next scheduled class (one under way included,
    until its scheduled end), the last attended one and the next scheduled
    exam. Serialized with the same serializers the list endpoints use so the
    SPA renders them with its existing helpers.
    """
    from sessions.serializers import SessionSerializer

    now = timezone.now()
    base = Session.objects.filter(student=student).select_related(
        'student', 'student__profile', 'tutor', 'homework'
    ).prefetch_related('files')
    # A class its tutor has completed is no longer next, though it holds its booked time until attended.
    next_session = base.filter(
        status=SessionStatusChoices.SCHEDULED, end_time__gt=now, completed_at__isnull=True
    ).order_by('start_time').first()
    last_session = base.filter(
        status=SessionStatusChoices.ATTENDED
    ).order_by('-start_time').first()

    out = {
        "next_session": SessionSerializer(next_session).data if next_session else None,
        "last_session": SessionSerializer(last_session).data if last_session else None,
        "next_exam": None,
    }

    from exams.models import Exam, ExamStatusChoices
    from exams.serializers import ExamSerializer
    next_exam = scope_exams(
        Exam.objects.filter(
            student=student, status=ExamStatusChoices.SCHEDULED, start_time__gte=now
        ), user, request
    ).select_related('student', 'student__profile', 'mentor').prefetch_related('files').order_by('start_time').first()
    if next_exam:
        out['next_exam'] = ExamSerializer(next_exam).data
    return out
