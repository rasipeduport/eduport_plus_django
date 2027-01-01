import uuid
from collections import Counter

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

from students.models import Student, StudentNote
from students.serializers import StudentNoteSerializer, serialize_notes
from students.services import (
    build_profile_stats,
    historical_hours,
    pending_assignment,
    profile_highlights,
    quota_stats,
    redact_student,
    serialize_student,
    serialize_students,
)
from students.quota_sync import (
    TARGETED_FAILED,
    TARGETED_NO_VALUE,
    TARGETED_UNCHANGED,
    TARGETED_UPDATED,
    sync_one_student_quota,
)
from invitations.models import Invitation, InvitationStatusChoices
from sessions.models import Session, SessionStatusChoices
from sessions.serializers import SessionSerializer, for_student
from sessions.lifecycle import ClassState
from sessions.services import (
    find_handover_conflict, handover_conflict_response_data, lock_scheduling, state_q, transferable_sessions,
)
from activity.utils import log_activity
from accounts.authz import has_any_app_permission, has_app_permission
from core.permissions import ByMethod, HasAnyAppPermission, HasAppPermission, IsStudentUser
from core.querysets import STUDENT_VIEW_PERMISSIONS, scope_students
from core.students import (
    access_ended_response_data, account_access_block, get_usable_students,
    resolve_selected_student,
)
from students import lifecycle
from core.pagination import paginate_list, paginate_queryset
from core.timezones import is_valid_timezone
from core.dashboard_dates import (
    INVALID_MESSAGE, bucket_start, instant_on_dates, read_span, shown_range, trend_buckets,
)
from bookings.notes import lead_of, notes_on_student
from bookings.scheduling import BOOKING_TIMEZONE, BOOKING_TIMEZONE_NAME

User = get_user_model()

# Free-text profile columns the Hub's "Edit Profile" sheet may change. The
# student_code (enrolment key + purge confirmation token) and the linked
# sign-in account are deliberately not in this list.
PROFILE_TEXT_FIELDS = (
    'full_name', 'mobile_number', 'country', 'state',
    'school_name', 'grade', 'syllabus', 'remarks_for_mentor',
)

# Who may save a student's time zone without change_student_details: scheduling in another zone stores it.
SCHEDULING_PERMISSIONS = ('accounts.create_session', 'accounts.create_exam')

# GET /api/students/?assignment=pending: the students still waiting for a mentor or a tutor.
PENDING_ASSIGNMENT = 'pending'


def _parse_uuid(value, field):
    """
    ``(uuid, None)`` for a valid id, ``(None, None)`` for null/empty, or
    ``(None, 400-response)`` for garbage -- a malformed value must never reach
    a UUIDField filter, where it would raise instead of returning 400.
    """
    if value in (None, ''):
        return None, None
    try:
        return uuid.UUID(str(value)), None
    except (ValueError, TypeError, AttributeError):
        return None, Response(
            {"error": "INVALID_INPUT", "message": f"{field} must be a valid id."},
            status=status.HTTP_400_BAD_REQUEST
        )


def _staff_display(user):
    return (user.full_name or user.email) if user else None


class StaffDashboardStatsView(APIView):
    """
    GET /api/dashboard/stats/?from=&to= or ?range=all
    The staff dashboard's figures: the numbers of students (those this caller
    may see), mentors, tutors and pending invitations; the latest five
    sign-ups; and the sign-ups over a span of Indian dates, read as every
    dashboard reads one (core.dashboard_dates: the last seven days without
    dates, every one up to today for range=all) -- their total and, bucket by
    bucket, how many fell in each, counted in the database. Bad dates answer
    400 INVALID_INPUT naming them.
    Visible to: accounts.view_staff_dashboard
    """
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.view_staff_dashboard')]

    def get(self, request, *args, **kwargs):
        (date_from, date_to), invalid = read_span(request.query_params, timezone.now())
        if invalid:
            return Response({'error': 'INVALID_INPUT', 'message': INVALID_MESSAGE, 'fields': invalid},
                            status=status.HTTP_400_BAD_REQUEST)

        # Only the students this caller may see count. A tutor's count keeps
        # the students who have since expired.
        student_qs = scope_students(Student.objects.all(), request.user, request, current_only=False)

        # Base counts
        students_count = student_qs.count()
        mentors_count = User.objects.filter(role='MENTOR').count()
        tutors_count = User.objects.filter(role='TUTOR').count()
        pending_invites_count = Invitation.objects.filter(status=InvitationStatusChoices.PENDING).count()

        # Recent 5 student signups
        recent = student_qs.select_related('profile').order_by('-created_at')[:5]
        recent_signups = [
            {
                "student_code": s.student_code,
                "full_name": s.full_name,
                "created_at": s.created_at.isoformat(),
                "avatar_url": s.profile.avatar_url if s.profile else None
            }
            for s in recent
        ]

        # Sign-ups per Indian date on the span, grouped in the database.
        per_day = dict(
            student_qs.filter(instant_on_dates('created_at', date_from, date_to)).order_by()
            .annotate(day=TruncDate('created_at', tzinfo=BOOKING_TIMEZONE))
            .values('day').annotate(signups=Count('pk')).values_list('day', 'signups')
        )
        first = min(per_day, default=None) if date_from is None else None
        unit, buckets = trend_buckets(date_from or first or date_to, date_to)
        in_bucket = Counter()
        for day, signups in per_day.items():
            in_bucket[bucket_start(day, unit)] += signups

        return Response({
            "students": students_count,
            "mentors": mentors_count,
            "tutors": tutors_count,
            "pending_invitations": pending_invites_count,
            "recent_signups": recent_signups,
            "timezone": BOOKING_TIMEZONE_NAME,
            "range": shown_range(date_from, date_to, first),
            "signups": {
                "total": sum(per_day.values()),
                "unit": unit,
                "buckets": [{"from": start_day.isoformat(), "to": last.isoformat(), "signups": in_bucket[start]}
                            for start, start_day, last in buckets],
            },
        }, status=status.HTTP_200_OK)

class StudentDashboardView(APIView):
    """
    GET /api/student/dashboard/
    Returns the student's dashboard details including session summaries.
    Visible to: Student
    """
    permission_classes = [IsAuthenticated, IsStudentUser]

    def get(self, request, *args, **kwargs):
        student = resolve_selected_student(request)
        if not student:
            # Distinguish "several usable students, none selected" (pick one)
            # from "every persona is inactive or expired" (access ended) from
            # "no students yet" (waiting room).
            if get_usable_students(request.user).exists():
                return Response(
                    {
                        "error": "STUDENT_NOT_SELECTED",
                        "message": "Please select which student you want to view."
                    },
                    status=status.HTTP_409_CONFLICT
                )
            block = account_access_block(request.user)
            if block:
                return Response(access_ended_response_data(block), status=status.HTTP_403_FORBIDDEN)
            return Response(
                {
                    "error": "STUDENT_PROFILE_NOT_FOUND",
                    "message": "Your profile is waiting to be linked with student records."
                },
                status=status.HTTP_404_NOT_FOUND
            )

        now = timezone.now()

        # Count of scheduled and attended sessions. Scheduled = still to come
        # or under way (sessions.lifecycle): a class over with nothing
        # recorded yet is no longer "scheduled" for the student.
        scheduled_count = Session.objects.filter(
            state_q(ClassState.UPCOMING, now) | state_q(ClassState.IN_PROGRESS, now), student=student,
        ).count()
        attended_count = Session.objects.filter(student=student, status=SessionStatusChoices.ATTENDED).count()
        # Hours a prefilled student attended before Eduport Plus: shown on their own, never added to the classes above.
        historical = historical_hours(student)

        # Next class: scheduled and not yet ended, so a class under way stays
        # (and stays joinable) until its scheduled end -- unless its tutor has
        # completed it (it still holds its booked time until it is attended).
        next_sess = Session.objects.filter(
            student=student,
            status=SessionStatusChoices.SCHEDULED,
            end_time__gt=now,
            completed_at__isnull=True,
        ).order_by('start_time').first()

        # Last completed class (attended, sorted desc)
        last_sess = Session.objects.filter(
            student=student,
            status=SessionStatusChoices.ATTENDED
        ).order_by('-start_time').first()

        # Exams for the "Up next" / "Recent" slots (Learn compares them with
        # the next/last session client-side). Like the next class, the next
        # exam stays until its scheduled end, so it is joinable through its
        # whole window (from 5 minutes before it) -- unless it is completed
        # (ATTENDED) first.
        from exams.models import Exam, ExamStatusChoices
        from exams.serializers import ExamSerializer
        next_exam = Exam.objects.filter(
            student=student, status=ExamStatusChoices.SCHEDULED, end_time__gt=now
        ).order_by('start_time').first()
        last_exam = Exam.objects.filter(
            student=student, status=ExamStatusChoices.ATTENDED
        ).order_by('-start_time').first()

        return Response({
            # Which student these are: the selection is a cookie every tab
            # shares, so a tab can tell when another one switched student.
            "student_id": str(student.id),
            "student_name": student.full_name or request.user.full_name or "",
            "mentor": student.mentor.full_name if student.mentor else None,
            "mentor_email": student.mentor.email if student.mentor else None,
            "mentor_phone": student.mentor.mobile_number if student.mentor else None,
            "tutor": student.tutor.full_name if student.tutor else None,
            "quota": student.total_class_quota,
            # Purchased / used / remaining hours: the Hub profile's quota card
            # (students.services.quota_stats), so the student sees the same numbers.
            "quota_hours": quota_stats(student),
            "meet_link": student.meet_link or "",
            "scheduled_count": scheduled_count,
            "attended_count": attended_count,
            **({"historical_attended_hours": historical} if historical else {}),
            "next_session": for_student(SessionSerializer(next_sess).data) if next_sess else None,
            "last_session": for_student(SessionSerializer(last_sess).data) if last_sess else None,
            "next_exam": ExamSerializer(next_exam, context={'request': request}).data if next_exam else None,
            "last_exam": ExamSerializer(last_exam, context={'request': request}).data if last_exam else None,
        }, status=status.HTTP_200_OK)


class StudentListView(APIView):
    """
    GET /api/students/ - List students (core.querysets.scope_students):
      view_all_students -> every student; view_mentored_students -> the ones
      they mentor; view_tutored_students -> the ones they tutor while Pending,
      Activated or Inactive. Rows are cut down without view_full_student_record.
      ?assignment=pending narrows them to the current students still missing
      a mentor or a tutor (students.services.pending_assignment); with
      ?page=1&page_size=1 its count is the Admin Hub sidebar's badge beside
      Enrolled Students. Any other value answers 400 INVALID_INPUT.
    PUT /api/students/ - Update student details (meet link, timezone, and the
      profile fields behind the Hub's "Edit Profile" sheet). Class quota is NOT
      settable here -- it is synced from the enrolment sheet
      (students.quota_sync) -- nor is the account status, which only an
      administrator changes, through POST /api/students/<id>/status/
      (StudentStatusView); a request carrying either is refused.
      Needs change_student_details, the administrators' alone, and the
      student within the caller's scope. Whoever schedules classes or exams
      (mentors) may send the time zone by itself: the New Session and New Exam
      sheets save the zone they schedule in on the student.
    """
    permission_classes = [IsAuthenticated, HasAnyAppPermission(
        *STUDENT_VIEW_PERMISSIONS, 'accounts.change_student_details',
    )]

    def get(self, request, *args, **kwargs):
        queryset = scope_students(
            # The invitation: what a blocked student returns to may be read from it (lifecycle.restore_target).
            Student.objects.select_related('profile', 'mentor', 'tutor', 'learn_invitation'), request.user, request
        ).order_by('student_code')

        assignment = (request.query_params.get('assignment') or '').strip().lower()
        if assignment:
            if assignment != PENDING_ASSIGNMENT:
                return Response(
                    {"error": "INVALID_INPUT", "message": "assignment must be 'pending'.", "fields": ["assignment"]},
                    status=status.HTTP_400_BAD_REQUEST
                )
            queryset = pending_assignment(queryset)

        # Opt-in pagination: full list by default, sliced when ?page= is given.
        page_items, meta = paginate_queryset(request, queryset)
        source = queryset if page_items is None else page_items

        data = [redact_student(row, request.user, request) for row in serialize_students(source)]

        if meta is not None:
            return Response({"results": data, **meta}, status=status.HTTP_200_OK)
        return Response(data, status=status.HTTP_200_OK)

    def put(self, request, *args, **kwargs):
        may_update = has_app_permission(request.user, 'accounts.change_student_details', request) or (
            set(request.data) == {"id", "timezone"}
            and has_any_app_permission(request.user, SCHEDULING_PERMISSIONS, request)
        )
        if not may_update:
            return Response(
                {"error": "FORBIDDEN", "message": "You do not have permission to update student details."},
                status=status.HTTP_403_FORBIDDEN
            )
            
        student_id = request.data.get("id")
        if not student_id:
            return Response(
                {"error": "INVALID_INPUT", "message": "student id is required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # The account status is an administrator's audited action with its own
        # endpoint (students.lifecycle); refused here before anything is
        # read or written, so a caller still sending it finds out at once.
        if "status" in request.data or "status_note" in request.data:
            return Response(
                {
                    "error": "STATUS_READ_ONLY",
                    "message": "A student's account status is changed through its own status actions "
                               "(POST /api/students/<id>/status/), not here.",
                    "fields": [field for field in ("status", "status_note") if field in request.data],
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        student = Student.objects.filter(id=student_id).first()
        if not student:
            return Response(
                {"error": "NOT_FOUND", "message": "Student not found."},
                status=status.HTTP_404_NOT_FOUND
            )
        # The values as read, to save only what this request changes: a class credit or an Additional Hours
        # allocation committed meanwhile changes total_class_quota, and a full save would write it back.
        loaded = {field.attname: getattr(student, field.attname) for field in Student._meta.concrete_fields}

        if not scope_students(Student.objects.filter(pk=student.pk), request.user, request).exists():
            return Response(
                {"error": "FORBIDDEN", "message": "You can only update details for your allocated students."},
                status=status.HTTP_403_FORBIDDEN
            )
            
        # Capture before-state for activity logging
        before_meet_link = student.meet_link
        before_timezone = student.timezone

        # Update fields if present in request.data
        if "meet_link" in request.data:
            student.meet_link = request.data.get("meet_link")

        # Class quota is no longer typed in. It is synced from the enrolment
        # sheet's "No of classes paid for" column (students.quota_sync, run
        # hourly by Celery beat), so a value accepted here would survive only
        # until the next tick. The attempt is refused rather than silently
        # discarded, so a caller still sending it finds out straight away.
        if "total_class_quota" in request.data:
            return Response(
                {
                    "error": "QUOTA_READ_ONLY",
                    "message": (
                        "Class quota is synced from the enrolment sheet and cannot be set "
                        "here. Update \"No of classes paid for\" in the sheet instead; the "
                        "change is picked up within the hour."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # IANA zone the student's sessions are scheduled in (the "New Session"
        # sheet writes it back when the mentor picks a different one). Checked
        # against the runtime's zone database, not an enum; blank/null clears.
        if "timezone" in request.data:
            raw_tz = request.data.get("timezone")
            if raw_tz in (None, ""):
                student.timezone = None
            elif isinstance(raw_tz, str) and is_valid_timezone(raw_tz.strip()):
                student.timezone = raw_tz.strip()
            else:
                return Response(
                    {"error": "INVALID_TIMEZONE", "message": "Unknown time zone."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        # Profile details (Edit Profile). Only fields present in the payload
        # are touched; blank text clears the column (null), except the name,
        # which is required.
        profile_changes = {}
        for field in PROFILE_TEXT_FIELDS:
            if field not in request.data:
                continue
            raw = request.data.get(field)
            value = raw.strip() if isinstance(raw, str) else ("" if raw is None else str(raw).strip())
            if field == 'full_name':
                if not value:
                    return Response(
                        {"error": "INVALID_INPUT", "message": "Name cannot be empty."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                student_account = getattr(student, 'account', None)
                if value != student.full_name and student_account is not None and student_account.identity_locked_at:
                    return Response(
                        {"error": "IDENTITY_LOCKED", "account_reference": student_account.reference,
                         "message": "This student's name is protected by their payment records. An administrator can "
                                    "correct it with a reason through the audited identity correction."},
                        status=status.HTTP_409_CONFLICT
                    )
            else:
                value = value or None
            old = getattr(student, field) or None
            if value != old:
                profile_changes[field] = {"old": old, "new": value}
                setattr(student, field, value)

        if "admission_date" in request.data:
            raw = request.data.get("admission_date")
            if raw in (None, ""):
                new_date = None
            else:
                try:
                    new_date = parse_date(str(raw))
                except ValueError:
                    new_date = None
                if new_date is None:
                    return Response(
                        {"error": "INVALID_INPUT", "message": "admission_date must be a date in YYYY-MM-DD format."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
            if new_date != student.admission_date:
                profile_changes["admission_date"] = {
                    "old": student.admission_date.isoformat() if student.admission_date else None,
                    "new": new_date.isoformat() if new_date else None,
                }
                student.admission_date = new_date

        student.save(update_fields=[name for name, value in loaded.items() if getattr(student, name) != value
                                    and name != 'updated_at'] + ['updated_at'])

        if profile_changes:
            log_activity(
                action='student.update_details',
                entity_type='student',
                entity_id=str(student.id),
                entity_label=student.full_name,
                student=student,
                changes=profile_changes,
                request=request,
            )

        # Activity logging (best-effort) — one entry per kind of change
        if "meet_link" in request.data and student.meet_link != before_meet_link:
            log_activity(
                action='student.update_meet_link',
                entity_type='student',
                entity_id=str(student.id),
                entity_label=student.full_name,
                student=student,
                changes={"meet_link": {"old": before_meet_link or "", "new": student.meet_link or ""}},
                request=request,
            )

        if "timezone" in request.data and student.timezone != before_timezone:
            log_activity(
                action='student.update_timezone',
                entity_type='student',
                entity_id=str(student.id),
                entity_label=student.full_name,
                student=student,
                changes={"timezone": {"old": before_timezone, "new": student.timezone}},
                request=request,
            )

        return Response({
            "status": "updated",
            "message": "Student updated successfully."
        }, status=status.HTTP_200_OK)


class StudentReassignView(APIView):
    """
    POST /api/students/reassign/ — change ONE student's mentor and/or tutor.

    Needs accounts.reassign_student_staff (admins), mirroring the Hub's
    reassign_student_staff RPC: the client
    always sends both desired final values (null = unassign). Completed and
    cancelled sessions keep their tutor snapshot for attribution, and so do
    classes already started or whose time has passed; only classes still to
    come that nobody started (sessions.services.transferable_sessions) are
    handed over to the new tutor. Replacements must
    be assignable (right role, not deactivated) — the same rule the slim
    /api/mentors and /api/tutors dropdown lists apply. The bulk staff-exit
    handover is a different flow: accounts.StaffReassignView.
    """
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.reassign_student_staff')]

    def post(self, request, *args, **kwargs):
        student_id, err = _parse_uuid(request.data.get("id"), "id")
        if err:
            return err
        if not student_id:
            return Response(
                {"error": "INVALID_INPUT", "message": "student id is required."},
                status=status.HTTP_400_BAD_REQUEST
            )
        new_mentor_id, err = _parse_uuid(request.data.get("mentor"), "mentor")
        if err:
            return err
        new_tutor_id, err = _parse_uuid(request.data.get("tutor"), "tutor")
        if err:
            return err

        sessions_repointed = 0
        exams_repointed = 0
        additional_exams_repointed = 0
        with transaction.atomic():
            # The scheduling locks of this student and the new tutor
            # (sessions.services.lock_scheduling) come before any row lock, in
            # the order every class and booking write takes them: a class or a
            # booking assignment for either waits for this reassignment, or it
            # for them, so the tutor check below stays true until the move.
            lock_scheduling(student_id, new_tutor_id)
            # Row lock on the student serialises two admins reassigning at once.
            student = Student.objects.select_for_update().filter(id=student_id).first()
            if not student:
                return Response(
                    {"error": "NOT_FOUND", "message": "Student not found."},
                    status=status.HTTP_404_NOT_FOUND
                )

            old_mentor = student.mentor
            old_tutor = student.tutor
            mentor_changed = new_mentor_id != student.mentor_id
            tutor_changed = new_tutor_id != student.tutor_id
            if not mentor_changed and not tutor_changed:
                return Response({"success": True, "unchanged": True}, status=status.HTTP_200_OK)

            # Validate BOTH replacements before moving anything (one
            # transaction, no half-reassigned state). Locking the replacement
            # rows serialises this against a concurrent deactivation.
            new_mentor = None
            if mentor_changed and new_mentor_id:
                new_mentor = User.objects.select_for_update().filter(
                    pk=new_mentor_id, role='MENTOR',
                    deactivated_at__isnull=True, is_active=True
                ).first()
                if not new_mentor:
                    return Response(
                        {"error": "INVALID_MENTOR", "message": "Selected mentor is not an active mentor."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
            new_tutor = None
            if tutor_changed and new_tutor_id:
                new_tutor = User.objects.select_for_update().filter(
                    pk=new_tutor_id, role='TUTOR',
                    deactivated_at__isnull=True, is_active=True
                ).first()
                if not new_tutor:
                    return Response(
                        {"error": "INVALID_TUTOR", "message": "Selected tutor is not an active tutor."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
            # The open classes the new tutor takes over must fit their
            # schedule: one student at a time, classes and Demo/Diagnostic
            # bookings alike. Checked before anything moves.
            open_sessions = transferable_sessions(Session.objects.filter(student=student))
            if new_tutor is not None:
                clash = find_handover_conflict(open_sessions, new_tutor)
                if clash is not None:
                    return Response(handover_conflict_response_data(*clash, new_tutor), status=status.HTTP_409_CONFLICT)

            update_fields = ['updated_at']
            if mentor_changed:
                # Open mentor work (scheduled chapter exams, assigned/submitted
                # additional exams) follows the new mentor; completed work keeps
                # its snapshot -- the Hub's reassign_student_staff RPC.
                from django.db.models import Q as _Q
                from exams.services import handover_open_exams
                exams_repointed, additional_exams_repointed = handover_open_exams(_Q(student=student), new_mentor)
                student.mentor = new_mentor
                update_fields.append('mentor')
            if tutor_changed:
                sessions_repointed = open_sessions.update(tutor=new_tutor)
                student.tutor = new_tutor
                update_fields.append('tutor')
            student.save(update_fields=update_fields)

        # One audit entry per role that changed; display names in `changes`
        # (they outlive a later staff deletion), ids and counts in `context`.
        label = student.full_name or student.student_code
        if mentor_changed:
            log_activity(
                action='student.reassign_mentor',
                entity_type='student',
                entity_id=str(student.id),
                entity_label=label,
                student=student,
                changes={"mentor": {"old": _staff_display(old_mentor), "new": _staff_display(new_mentor)}},
                context={
                    "old_mentor_id": str(old_mentor.id) if old_mentor else None,
                    "new_mentor_id": str(new_mentor.id) if new_mentor else None,
                    "exams_repointed": exams_repointed,
                    "additional_exams_repointed": additional_exams_repointed,
                },
                request=request,
            )
        if tutor_changed:
            log_activity(
                action='student.reassign_tutor',
                entity_type='student',
                entity_id=str(student.id),
                entity_label=label,
                student=student,
                changes={"tutor": {"old": _staff_display(old_tutor), "new": _staff_display(new_tutor)}},
                context={
                    "old_tutor_id": str(old_tutor.id) if old_tutor else None,
                    "new_tutor_id": str(new_tutor.id) if new_tutor else None,
                    "sessions_repointed": sessions_repointed,
                },
                request=request,
            )

        return Response({
            "success": True,
            "result": {
                "old_mentor": str(old_mentor.id) if old_mentor else None,
                "new_mentor": str(student.mentor_id) if student.mentor_id else None,
                "old_tutor": str(old_tutor.id) if old_tutor else None,
                "new_tutor": str(student.tutor_id) if student.tutor_id else None,
                "sessions_repointed": sessions_repointed,
                "exams_repointed": exams_repointed,
                "additional_exams_repointed": additional_exams_repointed,
            }
        }, status=status.HTTP_200_OK)


class StudentDetailView(APIView):
    """
    DELETE /api/students/<id>/ — permanently remove a student created by
    mistake (the Hub's "Delete permanently").

    Needs accounts.purge_student (admins), and narrow on purpose: the caller
    must retype the student_code,
    and the request is refused (409) when the student has ANY history — today
    that means sessions, chapter exams and additional exams (extend for homework). For
    a real student who has left, the status flow (expired) is the right tool.
    The linked sign-in account is left untouched (a parent account may own
    other students). The append-only activity log takes a snapshot in the
    same transaction; its student FK carries no DB constraint, so the entry
    outlives the row.
    """
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.purge_student')]

    def delete(self, request, pk, *args, **kwargs):
        student = Student.objects.filter(pk=pk).first()
        if not student:
            return Response(
                {"error": "NOT_FOUND", "message": "Student not found."},
                status=status.HTTP_404_NOT_FOUND
            )

        confirm_raw = request.data.get("confirm_code")
        confirm = confirm_raw.strip() if isinstance(confirm_raw, str) else ""
        if not confirm:
            return Response(
                {"error": "INVALID_INPUT", "message": "Confirmation is required."},
                status=status.HTTP_400_BAD_REQUEST
            )
        if confirm != student.student_code:
            return Response(
                {"error": "CODE_MISMATCH", "message": "The student code you entered does not match."},
                status=status.HTTP_400_BAD_REQUEST
            )

        from exams.services import exam_history_exists
        from homework.services import homework_history_exists
        if hasattr(student, 'learn_invitation'):
            return Response({'error': 'HAS_HISTORY',
                             'message': 'This student has retained enrollment credentials. Set their status to "expired" instead.'},
                            status=status.HTTP_409_CONFLICT)
        if (Session.objects.filter(student=student).exists() or exam_history_exists(student)
                or homework_history_exists(student)):
            return Response(
                {
                    "error": "HAS_HISTORY",
                    "message": 'This student has sessions or exams and cannot be permanently deleted. '
                               'Set their status to "expired" instead.'
                },
                status=status.HTTP_409_CONFLICT
            )

        with transaction.atomic():
            log_activity(
                action='student.purge',
                entity_type='student',
                entity_id=str(student.id),
                entity_label=student.full_name or student.student_code,
                student=student,
                changes={"student": {"old": f"{student.full_name} ({student.student_code})", "new": None}},
                context={
                    "student_code": student.student_code,
                    "status": student.status.lower(),
                    "mentor": str(student.mentor_id) if student.mentor_id else None,
                    "tutor": str(student.tutor_id) if student.tutor_id else None,
                },
                request=request,
            )
            student.delete()

        return Response({"success": True}, status=status.HTTP_200_OK)


# ---------------------------------------------------------------- profile

def _visible_student(request, pk):
    """
    The student behind a profile URL, or None when this caller may not open
    it. Deliberately the same scope as the students list: a mentor reaches
    their allocated students, a tutor theirs and only while they are
    not expired, whoever may view all students everyone.
    """
    return scope_students(
        Student.objects.select_related('profile', 'mentor', 'tutor'), request.user, request
    ).filter(pk=pk).first()


def _not_found():
    return Response(
        {"error": "NOT_FOUND", "message": "Student not found."},
        status=status.HTTP_404_NOT_FOUND
    )


class StudentProfileView(APIView):
    """
    GET /api/students/<id>/profile/ — the header and Overview tab of the Hub's
    student profile in one request.

    The per-tab lists are NOT included: the profile's Sessions, Exams,
    Homework and Activity tabs each read the module's own endpoint with
    ``?student_id=``, so the permission rules stay in one place per module and
    opening the Overview does not pay for data nobody looked at. What this
    endpoint adds is the cross-module arithmetic no single module owns: quota
    balance, the status counters and the "next up" slots.

    Fields a caller without view_full_student_record may not see are
    stripped here rather than hidden in the browser (see
    students.services.redact_student).
    """
    permission_classes = [IsAuthenticated, HasAnyAppPermission(*STUDENT_VIEW_PERMISSIONS)]

    def get(self, request, pk, *args, **kwargs):
        student = _visible_student(request, pk)
        if not student:
            return _not_found()

        return Response({
            "student": redact_student(serialize_student(student), request.user, request),
            "stats": build_profile_stats(student, request.user, request),
            "highlights": profile_highlights(student, request.user, request),
        }, status=status.HTTP_200_OK)


class StudentStatusView(APIView):
    """
    POST /api/students/<id>/status/ -- an administrator's status action on a
    student's account (students.lifecycle): {"action": "activate" |
    "inactivate" | "expire" | "reactivate" | "restore", "reason": "...",
    "current_status": the status the action was chosen from}.

    Needs accounts.change_student_status (administrators), and the student
    within the caller's scope (404 otherwise, as the profile). Refusals:
    400 INVALID_ACTION / INVALID_INPUT / REASON_REQUIRED / REASON_TOO_LONG,
    409 TRANSITION_NOT_ALLOWED (not an action for the current status) and
    STATUS_CHANGED (someone changed it first; both name the status now),
    503 AUDIT_FAILED (nothing changed). Answers the student's row as the
    list and profile read it, and a message saying what the change means.
    """
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.change_student_status')]

    MESSAGES = {
        'activate': '{name} is now Activated.',
        'inactivate': '{name} is now Inactive and cannot sign in to Learn until reactivated.',
        'expire': '{name} is now Expired and cannot sign in to Learn. Every record is kept, and they can be restored.',
        'reactivate': '{name} is reactivated and now {status}; they can sign in to Learn again.',
        'restore': '{name} is restored and now {status}; they can sign in to Learn again.',
    }

    def post(self, request, pk, *args, **kwargs):
        if not _visible_student(request, pk):
            return _not_found()
        action = request.data.get("action")
        try:
            student = lifecycle.change_status(
                pk, action, request.data.get("reason"), request.data.get("current_status"),
                actor=request.user, request=request,
            )
        except lifecycle.LifecycleRefused as refused:
            return Response({"error": refused.code, "message": refused.message, **refused.extra},
                            status=refused.http_status)
        student = _visible_student(request, pk) or student
        return Response({
            "status": "updated",
            "message": self.MESSAGES[action].format(name=student.full_name, status=student.get_status_display()),
            "student": redact_student(serialize_student(student), request.user, request),
        }, status=status.HTTP_200_OK)


class StudentQuotaSyncView(APIView):
    """
    POST /api/students/<id>/sync-quota/ -- the profile's "Sync from sheet"
    button. Re-reads the enrolment sheet for this one student, stores what
    column O ("No of classes paid for") now says, and returns the refreshed
    quota block.

    Thin on purpose: the read, the duplicate-row sum, the "Token" rule and the
    write are all ``students.quota_sync.sync_one_student_quota`` -- the same
    code the hourly sync and enrolment run -- and the returned numbers come
    from the same ``quota_stats`` the profile renders. Nothing in the request
    body is read: the sheet is the only source of the figure.

    Synchronous, unlike the scheduled path: a person is waiting on the button
    and wants the number back, and one Sheets call per click is cheap.

    Needs accounts.sync_student_quota, which tutors do not hold: the profile
    already strips the quota block from their view, so letting them trigger a
    sync would be an action on a number they are not shown.
    """
    permission_classes = [IsAuthenticated, HasAnyAppPermission(
        *STUDENT_VIEW_PERMISSIONS, 'accounts.sync_student_quota',
    )]

    def post(self, request, pk, *args, **kwargs):
        if not has_app_permission(request.user, 'accounts.sync_student_quota', request):
            return Response(
                {"error": "FORBIDDEN", "message": "Tutors cannot sync a student's class quota."},
                status=status.HTTP_403_FORBIDDEN
            )

        student = _visible_student(request, pk)
        if not student:
            return _not_found()

        if student.quota_source == 'PAYMENTS':
            return Response({'error': 'PAYMENT_MANAGED_QUOTA', 'message': 'This student’s quota comes from verified payments and cannot be overwritten by the sheet.'}, status=409)
        outcome = sync_one_student_quota(student.student_code)

        if outcome == TARGETED_FAILED:
            return Response(
                {
                    "error": "SHEETS_API_ERROR",
                    "message": "The enrolment sheet could not be read. The quota was left unchanged; try again in a moment.",
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # sync_one_student_quota wrote through its own query; reload so the
        # block below reflects the stored value, not this view's stale copy.
        student.refresh_from_db(fields=['total_class_quota'])
        messages = {
            TARGETED_UPDATED: f"Quota updated from the enrolment sheet: {student.total_class_quota} hrs.",
            TARGETED_UNCHANGED: f"Already up to date with the enrolment sheet ({student.total_class_quota} hrs).",
            TARGETED_NO_VALUE: (
                "The enrolment sheet has no numeric \"No of classes paid for\" value for "
                f"{student.student_code}; the quota was left at {student.total_class_quota} hrs."
            ),
        }
        return Response({
            "status": outcome,
            "message": messages.get(outcome, "Quota sync finished."),
            "quota": quota_stats(student),
        }, status=status.HTTP_200_OK)


# ------------------------------------------------------------------ notes

# Long enough for a real handover note, short enough that the column stays a
# note rather than a document.
NOTE_MAX_LENGTH = 4000
# What the activity log keeps of a note's text: enough to recognise the entry
# without turning the audit trail into a second copy of every note.
NOTE_EXCERPT_LENGTH = 500


def _note_excerpt(body):
    if not body:
        return None
    return body if len(body) <= NOTE_EXCERPT_LENGTH else f"{body[:NOTE_EXCERPT_LENGTH]}…"


def _clean_note_body(raw):
    """``(body, None)`` or ``(None, 400-response)``."""
    if not isinstance(raw, str):
        return None, Response(
            {"error": "INVALID_INPUT", "message": "A note must be text."},
            status=status.HTTP_400_BAD_REQUEST
        )
    body = raw.strip()
    if not body:
        return None, Response(
            {"error": "INVALID_INPUT", "message": "A note cannot be empty."},
            status=status.HTTP_400_BAD_REQUEST
        )
    if len(body) > NOTE_MAX_LENGTH:
        return None, Response(
            {
                "error": "INVALID_INPUT",
                "message": f"A note cannot be longer than {NOTE_MAX_LENGTH} characters."
            },
            status=status.HTTP_400_BAD_REQUEST
        )
    return body, None


class StudentNoteListView(APIView):
    """
    GET  /api/students/<id>/notes/ — the student's internal notes, newest first,
         with those of the enquiry they enrolled from (bookings.notes), which
         are read-only here. ``shared_with_bde``: that enquiry has an owner BDE,
         who reads them all.
    POST /api/students/<id>/notes/ — add one (``{"body": "..."}``).

    Hub-only: reading needs accounts.view_student_notes and writing
    accounts.add_student_note (every staff role holds both), on a student the
    caller can already open; no student-facing endpoint ever returns them.
    Visibility therefore follows the profile itself — a mentor cannot reach
    another mentor's student, so neither can they reach their notes.
    """
    permission_classes = [IsAuthenticated, ByMethod(
        GET=HasAppPermission('accounts.view_student_notes'),
        POST=HasAppPermission('accounts.add_student_note'),
    )]

    def get(self, request, pk, *args, **kwargs):
        student = _visible_student(request, pk)
        if not student:
            return _not_found()

        lead = lead_of(student)
        notes, meta = notes_on_student(student, lead), {}
        if request.query_params.get('page') is not None:
            notes, meta = paginate_list(request, notes)
        return Response({
            "notes": serialize_notes(notes, student, request),
            "shared_with_bde": bool(lead and lead.owner_bde_id),
            **meta,
        }, status=status.HTTP_200_OK)

    def post(self, request, pk, *args, **kwargs):
        student = _visible_student(request, pk)
        if not student:
            return _not_found()

        body, err = _clean_note_body(request.data.get("body"))
        if err:
            return err

        note = StudentNote.objects.create(
            student=student,
            body=body,
            author=request.user,
            # Snapshotted so the note still says who wrote it after the
            # author's account is gone (the activity log's trick).
            author_name=request.user.full_name or request.user.email,
            author_role=request.user.role,
        )
        log_activity(
            action='student.note_add',
            entity_type='student_note',
            entity_id=str(note.id),
            entity_label=student.full_name or student.student_code,
            student=student,
            changes={"note": {"old": None, "new": _note_excerpt(body)}},
            request=request,
        )
        return Response(
            {"note": StudentNoteSerializer(note, context={'request': request}).data},
            status=status.HTTP_201_CREATED
        )


class StudentNoteDetailView(APIView):
    """
    PATCH  /api/students/notes/<note_id>/ — the author corrects their own note.
    DELETE /api/students/notes/<note_id>/ — the author, or whoever holds
    accounts.delete_any_student_note (admins), removes it.

    Both re-check that the note's student is still one this caller may open,
    so a reassignment immediately closes the door on the old mentor or tutor.
    """
    permission_classes = [IsAuthenticated, ByMethod(
        PATCH=HasAppPermission('accounts.add_student_note'),
        DELETE=HasAnyAppPermission('accounts.add_student_note', 'accounts.delete_any_student_note'),
    )]

    def _resolve(self, request, note_id):
        """``(note, None)`` or ``(None, response)``."""
        note = StudentNote.objects.select_related('student').filter(pk=note_id).first()
        if not note:
            return None, Response(
                {"error": "NOT_FOUND", "message": "Note not found."},
                status=status.HTTP_404_NOT_FOUND
            )
        if not _visible_student(request, note.student_id):
            return None, Response(
                {"error": "NOT_FOUND", "message": "Note not found."},
                status=status.HTTP_404_NOT_FOUND
            )
        return note, None

    def patch(self, request, note_id, *args, **kwargs):
        note, err = self._resolve(request, note_id)
        if err:
            return err
        # Editing is the author's alone -- an admin who disagrees with a note
        # can delete it, but must not rewrite someone else's words.
        if note.author_id != request.user.id:
            return Response(
                {"error": "FORBIDDEN", "message": "Only the author can edit a note."},
                status=status.HTTP_403_FORBIDDEN
            )

        body, berr = _clean_note_body(request.data.get("body"))
        if berr:
            return berr
        if body == note.body:
            return Response(
                {"note": StudentNoteSerializer(note, context={'request': request}).data},
                status=status.HTTP_200_OK
            )

        before = note.body
        note.body = body
        note.edited_at = timezone.now()
        note.save(update_fields=['body', 'edited_at', 'updated_at'])
        log_activity(
            action='student.note_update',
            entity_type='student_note',
            entity_id=str(note.id),
            entity_label=note.student.full_name or note.student.student_code,
            student=note.student,
            changes={"note": {"old": _note_excerpt(before), "new": _note_excerpt(body)}},
            request=request,
        )
        return Response(
            {"note": StudentNoteSerializer(note, context={'request': request}).data},
            status=status.HTTP_200_OK
        )

    def delete(self, request, note_id, *args, **kwargs):
        note, err = self._resolve(request, note_id)
        if err:
            return err
        may_delete_any = has_app_permission(request.user, 'accounts.delete_any_student_note', request)
        if note.author_id != request.user.id and not may_delete_any:
            return Response(
                {"error": "FORBIDDEN", "message": "You can only delete your own notes."},
                status=status.HTTP_403_FORBIDDEN
            )

        student = note.student
        body = note.body
        note_id_str = str(note.id)
        note.delete()
        log_activity(
            action='student.note_delete',
            entity_type='student_note',
            entity_id=note_id_str,
            entity_label=student.full_name or student.student_code,
            student=student,
            changes={"note": {"old": _note_excerpt(body), "new": None}},
            request=request,
        )
        return Response({"success": True}, status=status.HTTP_200_OK)
