"""
Exam API, ported from the Supabase Hub route handlers + the Learn submit route.

Who may do what (accounts.permission_catalogue): reading needs one of the
exam view permissions and is scoped by core.querysets.scope_exams (admins
every student's exams, mentors their allocated students'); each write needs
its own permission (create_exam, manage_exam, cancel_exam, record_exam_result,
score_additional_exam) and a student within that scope. Tutors hold no exam
permission at all. Students read their selected persona's exams and may submit
one answer sheet per additional exam.
"""
import uuid
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.clickjacking import xframe_options_exempt
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.permissions import IsAuthenticated

from students.models import Student, StatusChoices
from activity.utils import log_activity
from accounts.authz import has_app_permission
from core.permissions import ByMethod, HasAnyAppPermission, HasAppPermission, IsStudentUser, IsStudentUserFor
from core.querysets import EXAM_VIEW_PERMISSIONS, reaches, scope_exams
from core.students import get_account_students, get_usable_students, resolve_selected_student
from core.pagination import paginate_list, paginate_queryset
from sessions.views import SessionFileDownloadView
from .models import (
    EXAM_MAX_SCORE,
    Exam,
    ExamStatusChoices,
    ExamFile,
    AdditionalExam,
    AdditionalExamStatusChoices,
    AdditionalExamFile,
    ExamFileKind,
)
from .serializers import ExamSerializer, AdditionalExamSerializer
from . import lifecycle
from .services import (
    ExamStateError,
    derive_chapter_names,
    resolve_exam_slot,
    find_exam_conflict,
    validate_score,
    normalize_recording_link,
    validate_upload_batch,
    store_exam_files,
    store_additional_exam_files,
    discard_file_bytes,
    assert_exam_transition,
    assert_additional_exam_transition,
    collect_score_entries,
    RECENT_PAGE_SIZE,
    build_scorecard,
    entries_in_window,
    serialize_entry,
    student_zone,
    SCORECARD_RANGES,
)

FEEDBACK_MAX_LENGTH = 2000
TITLE_MAX_LENGTH = 200
RESCHEDULE_FIELDS = ('start_time', 'local_date', 'local_time', 'duration_hours')

# Staff reading exams, or the selected student reading their own.
READ_EXAMS = HasAnyAppPermission(*EXAM_VIEW_PERMISSIONS) | IsStudentUserFor('GET')


def _ctx(request):
    return {'request': request}


def _forbidden(message, code=None):
    body = {"error": "Forbidden", "message": message}
    if code:
        body["code"] = code
    return Response(body, status=status.HTTP_403_FORBIDDEN)


def _refusal(request, student, *perms, coded=False):
    """
    The 403 for a caller who lacks one of ``perms``, or whose exam scope does
    not reach ``student`` (admins reach every student, a mentor their
    allocated students); None when they may go ahead. ``coded`` adds the
    lifecycle refusal code (Start Exam / Mark as Completed); every other
    caller answers exactly as before.
    """
    if not all(has_app_permission(request.user, perm, request) for perm in perms):
        return _forbidden("You do not have permission to do this.", lifecycle.EXAM_NOT_ALLOWED if coded else None)
    if not reaches('exams', request.user, student, request):
        return _forbidden(
            "You can only manage exams for your allocated students.", lifecycle.EXAM_OUT_OF_SCOPE if coded else None
        )
    return None


def _student_persona_error(request):
    """The dashboard's trio for a student request with no usable persona."""
    if get_usable_students(request.user).exists():
        return Response(
            {"error": "STUDENT_NOT_SELECTED", "message": "Please select which student you want to view."},
            status=status.HTTP_409_CONFLICT
        )
    if get_account_students(request.user).exists():
        return Response(
            {"error": "STUDENT_ACCESS_ENDED", "message": "Your access to Eduport Plus has ended."},
            status=status.HTTP_403_FORBIDDEN
        )
    return Response(
        {"error": "STUDENT_PROFILE_NOT_FOUND", "message": "Your profile is waiting to be linked with student records."},
        status=status.HTTP_404_NOT_FOUND
    )


def _related(model):
    """What a row's serializer reads: the chapter exam also names who started and completed it."""
    related = ['student', 'student__profile', 'student__mentor', 'mentor']
    if model is Exam:
        related += ['started_by', 'completed_by']
    return related


def _lookup(model, pk):
    """Row by id, tolerating a malformed id (-> None, the view answers 404)."""
    try:
        return model.objects.select_related(*_related(model)).get(id=pk)
    except (model.DoesNotExist, ValidationError, ValueError, TypeError):
        return None


def _visible_queryset(model, request):
    """Rows the caller may read: selected persona for students, exam scope for staff."""
    qs = model.objects.select_related(*_related(model)).prefetch_related('files')
    if request.user.role == 'STUDENT':
        student = resolve_selected_student(request)
        return qs.filter(student=student) if student else qs.none()
    return scope_exams(qs, request.user, request)


def _status_filter(queryset, raw, choices):
    values = [v.strip().upper() for v in raw.split(',') if v.strip()]
    for v in values:
        if v not in choices.values:
            raise ValueError(f"status must be one of {', '.join(c.lower() for c in choices.values)}")
    return queryset.filter(status__in=values) if values else queryset


def _apply_common_filters(queryset, params, choices, chapter_field):
    from django.db.models import Q
    student_id = params.get('student_id')
    if student_id:
        queryset = queryset.filter(student_id=student_id)
    raw_status = params.get('status')
    if raw_status:
        queryset = _status_filter(queryset, raw_status, choices)
    mentor = params.get('mentor')
    if mentor:
        queryset = queryset.filter(mentor_id=mentor)
    q = (params.get('q') or '').strip()
    if q:
        queryset = queryset.filter(Q(**{f'{chapter_field}__icontains': q}) | Q(student__full_name__icontains=q))
    return queryset


# ============================================================ chapter exams

class ExamsView(APIView):
    """
    GET: list chapter exams (admin: all, mentor: allocated students, student:
         the selected persona). POST: schedule (create_exam). PUT: reschedule
         (manage_exam) or cancel (cancel_exam).
    """
    permission_classes = [IsAuthenticated, ByMethod(
        GET=READ_EXAMS,
        POST=HasAppPermission('accounts.create_exam'),
        PUT=HasAnyAppPermission('accounts.manage_exam', 'accounts.cancel_exam'),
    )]

    def get(self, request, *args, **kwargs):
        queryset = _visible_queryset(Exam, request).order_by('-start_time')
        params = request.query_params
        try:
            queryset = _apply_common_filters(queryset, params, ExamStatusChoices, 'chapter_name')
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if params.get('from'):
            queryset = queryset.filter(start_time__gte=params['from'])
        if params.get('to'):
            queryset = queryset.filter(start_time__lte=params['to'])

        page_items, meta = paginate_queryset(request, queryset)
        source = queryset if page_items is None else page_items
        data = ExamSerializer(source, many=True, context=_ctx(request)).data
        if meta is not None:
            return Response({"exams": data, **meta}, status=status.HTTP_200_OK)
        return Response({"exams": data}, status=status.HTTP_200_OK)

    def post(self, request, *args, **kwargs):
        data = request.data
        student_id = data.get("student_id")
        chapter_name = (data.get("chapter_name") or "").strip() if isinstance(data.get("chapter_name"), str) else ""
        if not student_id:
            return Response({"error": "student_id is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not chapter_name:
            return Response({"error": "A chapter name is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            student = Student.objects.select_related('mentor').get(id=student_id)
        except (Student.DoesNotExist, ValidationError, ValueError):
            return Response({"error": "Student not found"}, status=status.HTTP_404_NOT_FOUND)
        refusal = _refusal(request, student, 'accounts.create_exam')
        if refusal:
            return refusal
        if student.status == StatusChoices.EXPIRED:
            return _forbidden("This student's enrollment has expired.")

        if chapter_name not in derive_chapter_names(student):
            return Response(
                {"error": "Chapter must be one of the student's sessions"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            start_time, end_time, duration = resolve_exam_slot(data, data.get("timezone"))
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        conflict = find_exam_conflict(student, student.mentor, start_time, end_time)
        if conflict:
            return Response(
                {"error": f"This exam conflicts with {conflict}. Choose a different time."},
                status=status.HTTP_409_CONFLICT
            )

        with transaction.atomic():
            exam = Exam.objects.create(
                student=student,
                mentor=student.mentor,
                chapter_name=chapter_name,
                start_time=start_time,
                end_time=end_time,
                status=ExamStatusChoices.SCHEDULED,
            )

        log_activity(
            action='exam.create',
            entity_type='exam',
            entity_id=str(exam.id),
            entity_label=chapter_name,
            student=student,
            context={
                "type": "chapter",
                "start_time": start_time.isoformat(),
                "end_time": end_time.isoformat(),
                "duration_hours": duration,
                "timezone": data.get("timezone"),
            },
            request=request,
        )
        return Response({"success": True, "exam": ExamSerializer(exam, context=_ctx(request)).data}, status=status.HTTP_200_OK)

    def put(self, request, *args, **kwargs):
        data = request.data
        exam_id = data.get("id")
        if not exam_id:
            return Response({"error": "Exam id is required"}, status=status.HTTP_400_BAD_REQUEST)
        exam = _lookup(Exam, exam_id)
        if not exam:
            return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
        needed = (['accounts.cancel_exam'] if 'status' in data else []) + (
            ['accounts.manage_exam'] if any(k in data for k in RESCHEDULE_FIELDS) else []
        )
        refusal = _refusal(request, exam.student, *needed)
        if refusal:
            return refusal

        new_status = None
        if 'status' in data:
            raw = data.get("status")
            new_status = raw.strip().upper() if isinstance(raw, str) else None
            if new_status != ExamStatusChoices.CANCELLED:
                return Response(
                    {"error": "status may only be set to cancelled; results are recorded through the result endpoint"},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if not (data.get("cancellation_reason") or "").strip():
                return Response({"error": "A cancellation reason is required"}, status=status.HTTP_400_BAD_REQUEST)

        # Only a scheduled exam nobody has started (exams.lifecycle).
        try:
            lifecycle.check_changeable(exam)
        except lifecycle.ExamLifecycleError as exc:
            return Response(exc.response_data(), status=exc.status)

        wants_reschedule = any(k in data for k in RESCHEDULE_FIELDS)
        new_start = new_end = None
        if wants_reschedule:
            has_time = any(k in data for k in ('start_time', 'local_date', 'local_time'))
            if not has_time or 'duration_hours' not in data:
                return Response(
                    {"error": "Both start_time and duration_hours are required to reschedule"},
                    status=status.HTTP_400_BAD_REQUEST
                )
            try:
                new_start, new_end, _ = resolve_exam_slot(data, data.get("timezone"))
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            conflict = find_exam_conflict(exam.student, exam.mentor, new_start, new_end, exclude_exam_id=exam.id)
            if conflict:
                return Response(
                    {"error": f"This exam conflicts with {conflict}. Choose a different time."},
                    status=status.HTTP_409_CONFLICT
                )

        if not wants_reschedule and new_status is None:
            return Response({"error": "No valid fields to update"}, status=status.HTTP_400_BAD_REQUEST)

        before = {
            "status": exam.status.lower(),
            "start_time": exam.start_time.isoformat(),
            "end_time": exam.end_time.isoformat(),
        }
        # Re-read under lock and write only what changes: a Start landing
        # meanwhile is refused here, never overwritten.
        try:
            with transaction.atomic():
                exam = lifecycle.locked(exam)
                lifecycle.check_changeable(exam)
                fields = ['updated_at']
                if new_start:
                    exam.start_time = new_start
                    exam.end_time = new_end
                    fields += ['start_time', 'end_time']
                if new_status:
                    assert_exam_transition(exam, new_status)
                    exam.status = new_status
                    exam.cancellation_reason = data.get("cancellation_reason").strip()
                    fields += ['status', 'cancellation_reason']
                exam.save(update_fields=fields)
        except lifecycle.ExamLifecycleError as exc:
            return Response(exc.response_data(), status=exc.status)
        except ExamStateError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_409_CONFLICT)
        exam = _lookup(Exam, exam.id)

        after = {
            "status": exam.status.lower(),
            "start_time": exam.start_time.isoformat(),
            "end_time": exam.end_time.isoformat(),
        }
        changes = {k: {"old": before[k], "new": after[k]} for k in before if before[k] != after[k]}
        if changes:
            context = {}
            if new_status == ExamStatusChoices.CANCELLED:
                context["reason"] = exam.cancellation_reason
            if new_start and data.get("timezone"):
                context["timezone"] = data.get("timezone")
            log_activity(
                action='exam.cancel' if new_status == ExamStatusChoices.CANCELLED else 'exam.reschedule',
                entity_type='exam',
                entity_id=str(exam.id),
                entity_label=exam.chapter_name,
                student=exam.student,
                changes=changes,
                context=context,
                request=request,
            )
        return Response({"success": True, "exam": ExamSerializer(exam, context=_ctx(request)).data}, status=status.HTTP_200_OK)


class ChapterNamesView(APIView):
    """GET /api/exams/chapter-names/?student_id= -- the dropdown behind New Chapter Exam."""
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.create_exam')]

    def get(self, request, *args, **kwargs):
        student_id = request.query_params.get('student_id')
        if not student_id:
            return Response({"error": "student_id is required"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            student = Student.objects.get(id=student_id)
        except (Student.DoesNotExist, ValidationError, ValueError):
            return Response({"error": "Student not found"}, status=status.HTTP_404_NOT_FOUND)
        refusal = _refusal(request, student, 'accounts.create_exam')
        if refusal:
            return refusal
        return Response({"chapter_names": derive_chapter_names(student)}, status=status.HTTP_200_OK)


class ExamDetailView(APIView):
    """GET /api/exams/<id>/ -- one exam with its question-paper files."""
    permission_classes = [IsAuthenticated, READ_EXAMS]

    def get(self, request, exam_id, *args, **kwargs):
        exam = _visible_queryset(Exam, request).filter(id=exam_id).first()
        if not exam:
            return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response({"exam": ExamSerializer(exam, context=_ctx(request)).data}, status=status.HTTP_200_OK)


class ExamResultView(APIView):
    """
    POST /api/exams/<id>/result/ (multipart): record or edit the result.
    score + max_score (required), optional recording_link, optional `files`
    (question paper), optional `remove_file_ids`. Only on a completed exam
    (Mark as Completed made it ATTENDED; exams.lifecycle): the first call
    records the result, later calls edit it. New uploads are rolled back on
    failure; existing files are only removed after the row update succeeds.
    """
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.record_exam_result')]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, exam_id, *args, **kwargs):
        exam = _lookup(Exam, exam_id)
        if not exam:
            return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
        refusal = _refusal(request, exam.student, 'accounts.record_exam_result')
        if refusal:
            return refusal
        try:
            lifecycle.check_result_allowed(exam)
        except lifecycle.ExamLifecycleError as exc:
            return Response(exc.response_data(), status=exc.status)

        data = request.data
        try:
            score, max_score = validate_score(data.get("score"), data.get("max_score"), limit=EXAM_MAX_SCORE)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        # Absent field = unchanged; present-but-blank = clear.
        recording_link = exam.recording_link
        if 'recording_link' in data:
            try:
                recording_link = normalize_recording_link(data.get("recording_link"))
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        uploads = request.FILES.getlist('files')
        try:
            validated = validate_upload_batch(uploads)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        raw_remove = data.getlist('remove_file_ids') if hasattr(data, 'getlist') else (data.get('remove_file_ids') or [])
        if isinstance(raw_remove, str):
            raw_remove = [raw_remove]
        remove_ids = []
        for value in raw_remove:
            if not value:
                continue
            try:
                remove_ids.append(uuid.UUID(str(value)))
            except (ValueError, TypeError):
                return Response({"error": "remove_file_ids must be valid ids"}, status=status.HTTP_400_BAD_REQUEST)
        to_remove = list(ExamFile.objects.filter(exam=exam, id__in=remove_ids)) if remove_ids else []
        if len(to_remove) != len(set(remove_ids)):
            return Response({"error": "A file to remove does not belong to this exam"}, status=status.HTTP_400_BAD_REQUEST)

        stored = []
        try:
            with transaction.atomic():
                # Re-read under lock: completed still, and only the result
                # columns written -- the start and completion stay as they are.
                exam = lifecycle.locked(exam)
                lifecycle.check_result_allowed(exam)
                first_result = exam.score is None
                if 'recording_link' not in data:
                    recording_link = exam.recording_link
                before = {"score": exam.score, "max_score": exam.max_score, "recording_link": exam.recording_link}
                stored = store_exam_files(exam, validated, request.user)
                exam.score = score
                exam.max_score = max_score
                exam.recording_link = recording_link
                exam.save(update_fields=['score', 'max_score', 'recording_link', 'updated_at'])
        except lifecycle.ExamLifecycleError as exc:
            discard_file_bytes(stored)
            return Response(exc.response_data(), status=exc.status)
        except Exception:
            discard_file_bytes(stored)
            return Response(
                {"error": "Failed to save the exam result. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # Removals only after the row update succeeded.
        for row in to_remove:
            row.delete()

        after = {"score": score, "max_score": max_score, "recording_link": recording_link}
        changes = {k: {"old": before[k], "new": after[k]} for k in before if before[k] != after[k]}

        log_activity(
            action='exam.record_result' if first_result else 'exam.update_result',
            entity_type='exam',
            entity_id=str(exam.id),
            entity_label=exam.chapter_name,
            student=exam.student,
            changes=changes,
            context={"added_files": len(stored), "removed_files": len(to_remove)},
            request=request,
        )
        exam = _lookup(Exam, exam.id)
        return Response({"success": True, "exam": ExamSerializer(exam, context=_ctx(request)).data}, status=status.HTTP_200_OK)


class _ExamLifecycleView(APIView):
    """
    Start Exam / Mark as Completed (exams.lifecycle). Reached with
    accounts.record_exam_result -- the administrators and mentors who run
    chapter exams -- and then only for a student within the caller's exam
    scope (an administrator every student, a mentor their own). Answers the
    exam as it now stands, with ``changed`` false when it was already started
    (or completed): a repeat changes nothing and logs nothing.
    """
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.record_exam_result')]

    def transition(self, exam, user):
        raise NotImplementedError

    def log(self, exam, request):
        raise NotImplementedError

    def post(self, request, exam_id, *args, **kwargs):
        exam = _lookup(Exam, exam_id)
        if not exam:
            return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
        refusal = _refusal(request, exam.student, 'accounts.record_exam_result', coded=True)
        if refusal:
            return refusal
        try:
            with transaction.atomic():
                exam, changed = self.transition(exam, request.user)
        except lifecycle.ExamLifecycleError as exc:
            return Response(exc.response_data(), status=exc.status)
        exam = _lookup(Exam, exam.id)
        if changed:
            self.log(exam, request)
        return Response(
            {"success": True, "changed": changed, "exam": ExamSerializer(exam, context=_ctx(request)).data},
            status=status.HTTP_200_OK,
        )


class ExamStartView(_ExamLifecycleView):
    """POST /api/exams/<id>/start/ -- from 5 minutes before the exam until it ends (server clock)."""

    def transition(self, exam, user):
        return lifecycle.start_exam(exam, user)

    def log(self, exam, request):
        log_activity(
            action='exam.start',
            entity_type='exam',
            entity_id=str(exam.id),
            entity_label=exam.chapter_name,
            student=exam.student,
            changes={"started_at": {"old": None, "new": exam.started_at.isoformat()}},
            context={"start_time": exam.start_time.isoformat(), "end_time": exam.end_time.isoformat()},
            request=request,
        )


class ExamCompleteView(_ExamLifecycleView):
    """POST /api/exams/<id>/complete/ -- once started; the exam becomes ATTENDED, its result still to record."""

    def transition(self, exam, user):
        return lifecycle.complete_exam(exam, user)

    def log(self, exam, request):
        log_activity(
            action='exam.complete',
            entity_type='exam',
            entity_id=str(exam.id),
            entity_label=exam.chapter_name,
            student=exam.student,
            changes={
                "status": {"old": "scheduled", "new": "attended"},
                "completed_at": {"old": None, "new": exam.completed_at.isoformat()},
            },
            context={"started_at": exam.started_at.isoformat(), "end_time": exam.end_time.isoformat()},
            request=request,
        )


class _FileDownloadBase(APIView):
    """Streams an uploaded exam file to anyone allowed to see its exam.

    Learn renders PDFs inside an iframe, so the concrete download views below
    are the only endpoints exempt from the global ``X-Frame-Options: DENY``.
    Open to every signed-in account on purpose: the exam scope decides, and a
    refusal reads "no access to this file".
    """
    permission_classes = [IsAuthenticated]
    model = None
    parent_model = None
    parent_attr = None

    def _allowed(self, request, row):
        parent = getattr(row, self.parent_attr)
        user = request.user
        if user.role == 'STUDENT':
            return get_usable_students(user).filter(id=parent.student_id).exists()
        return scope_exams(self.parent_model.objects.filter(id=parent.id), user, request).exists()

    def get(self, request, file_id, *args, **kwargs):
        try:
            row = self.model.objects.select_related(self.parent_attr, f'{self.parent_attr}__student').get(id=file_id)
        except self.model.DoesNotExist:
            return Response({"error": "File not found"}, status=status.HTTP_404_NOT_FOUND)
        if not self._allowed(request, row):
            return _forbidden("You do not have access to this file.")
        try:
            size = row.file.size
        except (FileNotFoundError, OSError):
            return Response({"error": "File not found"}, status=status.HTTP_404_NOT_FOUND)
        response = SessionFileDownloadView._ranged_response(request, row, size)
        response['Accept-Ranges'] = 'bytes'
        response['Content-Disposition'] = f'inline; filename="{SessionFileDownloadView._ascii_name(row.file_name)}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private, max-age=0'
        return response


@method_decorator(xframe_options_exempt, name='dispatch')
class ExamFileDownloadView(_FileDownloadBase):
    """GET /api/exams/files/<file_id>/"""
    model = ExamFile
    parent_model = Exam
    parent_attr = 'exam'


@method_decorator(xframe_options_exempt, name='dispatch')
class AdditionalExamFileDownloadView(_FileDownloadBase):
    """GET /api/additional-exams/files/<file_id>/ -- question papers and answer sheets."""
    model = AdditionalExamFile
    parent_model = AdditionalExam
    parent_attr = 'additional_exam'


# ============================================================ additional exams

class AdditionalExamsView(APIView):
    """GET: list additional exams. POST (multipart, create_exam): assign one with its question paper."""
    permission_classes = [IsAuthenticated, ByMethod(GET=READ_EXAMS, POST=HasAppPermission('accounts.create_exam'))]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request, *args, **kwargs):
        queryset = _visible_queryset(AdditionalExam, request).order_by('-created_at')
        try:
            queryset = _apply_common_filters(queryset, request.query_params, AdditionalExamStatusChoices, 'title')
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        page_items, meta = paginate_queryset(request, queryset)
        source = queryset if page_items is None else page_items
        data = AdditionalExamSerializer(source, many=True, context=_ctx(request)).data
        if meta is not None:
            return Response({"additional_exams": data, **meta}, status=status.HTTP_200_OK)
        return Response({"additional_exams": data}, status=status.HTTP_200_OK)

    def post(self, request, *args, **kwargs):
        data = request.data
        student_id = data.get("student_id")
        title = data.get("title")
        title = title.strip() if isinstance(title, str) else ""
        if not student_id:
            return Response({"error": "student_id is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not title:
            return Response({"error": "A title is required"}, status=status.HTTP_400_BAD_REQUEST)
        if len(title) > TITLE_MAX_LENGTH:
            return Response({"error": "Title is too long"}, status=status.HTTP_400_BAD_REQUEST)

        uploads = request.FILES.getlist('files')
        try:
            validated = validate_upload_batch(
                uploads, required=True, required_message='At least one question paper file is required'
            )
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            student = Student.objects.select_related('mentor').get(id=student_id)
        except (Student.DoesNotExist, ValidationError, ValueError):
            return Response({"error": "Student not found"}, status=status.HTTP_404_NOT_FOUND)
        refusal = _refusal(request, student, 'accounts.create_exam')
        if refusal:
            return refusal
        if student.status == StatusChoices.EXPIRED:
            return _forbidden("This student's enrollment has expired.")

        stored = []
        try:
            with transaction.atomic():
                exam = AdditionalExam.objects.create(student=student, mentor=student.mentor, title=title)
                stored = store_additional_exam_files(exam, ExamFileKind.QUESTION_PAPER, validated, request.user)
        except Exception:
            discard_file_bytes(stored)
            return Response(
                {"error": "Failed to create the exam. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        log_activity(
            action='additional_exam.create',
            entity_type='additional_exam',
            entity_id=str(exam.id),
            entity_label=title,
            student=student,
            context={"file_count": len(stored)},
            request=request,
        )
        exam = _lookup(AdditionalExam, exam.id)
        return Response(
            {"success": True, "additional_exam": AdditionalExamSerializer(exam, context=_ctx(request)).data},
            status=status.HTTP_200_OK
        )


class AdditionalExamDetailView(APIView):
    """GET /api/additional-exams/<id>/ -- with files split into question paper / answer sheet."""
    permission_classes = [IsAuthenticated, READ_EXAMS]

    def get(self, request, exam_id, *args, **kwargs):
        exam = _visible_queryset(AdditionalExam, request).filter(id=exam_id).first()
        if not exam:
            return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {"additional_exam": AdditionalExamSerializer(exam, context=_ctx(request)).data},
            status=status.HTTP_200_OK
        )


class AdditionalExamSubmitView(APIView):
    """
    POST /api/additional-exams/<id>/submit/ (multipart `files`): the student
    uploads their answer sheet ONCE. Only the owning (selected) student, only
    while the exam is still assigned.
    """
    permission_classes = [IsAuthenticated, IsStudentUser]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, exam_id, *args, **kwargs):
        student = resolve_selected_student(request)
        if not student:
            return _student_persona_error(request)

        uploads = request.FILES.getlist('files')
        try:
            validated = validate_upload_batch(uploads, required=True, required_message='Add at least one photo')
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        stored = []
        try:
            with transaction.atomic():
                exam = AdditionalExam.objects.select_for_update().filter(id=exam_id, student=student).first()
                if not exam:
                    return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
                if exam.status != AdditionalExamStatusChoices.ASSIGNED:
                    return Response(
                        {"error": "This exam has already been submitted"},
                        status=status.HTTP_409_CONFLICT
                    )
                assert_additional_exam_transition(exam, AdditionalExamStatusChoices.SUBMITTED)
                stored = store_additional_exam_files(exam, ExamFileKind.ANSWER_SHEET, validated, request.user)
                exam.status = AdditionalExamStatusChoices.SUBMITTED
                exam.submitted_at = timezone.now()
                exam.save(update_fields=['status', 'submitted_at', 'updated_at'])
        except Exception:
            discard_file_bytes(stored)
            return Response({"error": "Failed to submit. Please try again."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        log_activity(
            action='additional_exam.submit',
            entity_type='additional_exam',
            entity_id=str(exam.id),
            entity_label=exam.title,
            student=student,
            changes={"status": {"old": "assigned", "new": "submitted"}},
            context={"file_count": len(stored)},
            request=request,
        )
        exam = _lookup(AdditionalExam, exam.id)
        return Response(
            {"success": True, "additional_exam": AdditionalExamSerializer(exam, context=_ctx(request)).data},
            status=status.HTTP_200_OK
        )


class AdditionalExamScoreView(APIView):
    """POST /api/additional-exams/<id>/score/ (JSON): the mentor/admin scores a submitted exam."""
    permission_classes = [IsAuthenticated, HasAppPermission('accounts.score_additional_exam')]

    def post(self, request, exam_id, *args, **kwargs):
        exam = _lookup(AdditionalExam, exam_id)
        if not exam:
            return Response({"error": "Exam not found"}, status=status.HTTP_404_NOT_FOUND)
        refusal = _refusal(request, exam.student, 'accounts.score_additional_exam')
        if refusal:
            return refusal
        if exam.status != AdditionalExamStatusChoices.SUBMITTED:
            return Response({"error": "Only a submitted exam can be scored"}, status=status.HTTP_409_CONFLICT)

        data = request.data
        try:
            score, max_score = validate_score(data.get("score"), data.get("max_score"), limit=EXAM_MAX_SCORE)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        feedback = data.get("feedback")
        if feedback is not None and not isinstance(feedback, str):
            return Response({"error": "feedback must be text"}, status=status.HTTP_400_BAD_REQUEST)
        feedback = (feedback or "").strip() or None
        if feedback and len(feedback) > FEEDBACK_MAX_LENGTH:
            return Response({"error": "Feedback is too long"}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            locked = AdditionalExam.objects.select_for_update().get(id=exam.id)
            if locked.status != AdditionalExamStatusChoices.SUBMITTED:
                return Response({"error": "Only a submitted exam can be scored"}, status=status.HTTP_409_CONFLICT)
            assert_additional_exam_transition(locked, AdditionalExamStatusChoices.SCORED)
            locked.status = AdditionalExamStatusChoices.SCORED
            locked.score = score
            locked.max_score = max_score
            locked.feedback = feedback
            locked.scored_by = request.user
            locked.scored_at = timezone.now()
            locked.save()

        changes = {
            "status": {"old": "submitted", "new": "scored"},
            "score": {"old": None, "new": score},
            "max_score": {"old": None, "new": max_score},
        }
        if feedback:
            changes["feedback"] = {"old": None, "new": feedback}
        log_activity(
            action='additional_exam.score',
            entity_type='additional_exam',
            entity_id=str(exam.id),
            entity_label=exam.title,
            student=exam.student,
            changes=changes,
            request=request,
        )
        exam = _lookup(AdditionalExam, exam.id)
        return Response(
            {"success": True, "additional_exam": AdditionalExamSerializer(exam, context=_ctx(request)).data},
            status=status.HTTP_200_OK
        )


# ============================================================ scorecard

class ScorecardView(APIView):
    """GET /api/student/scorecard/?range=week|month|all -- the Learn progress numbers."""
    permission_classes = [IsAuthenticated, IsStudentUser]

    def get(self, request, *args, **kwargs):
        student = resolve_selected_student(request)
        if not student:
            return _student_persona_error(request)
        range_key = request.query_params.get('range') or 'month'
        if range_key not in SCORECARD_RANGES:
            range_key = 'month'
        entries = collect_score_entries(student)
        return Response(build_scorecard(entries, range_key, zone=student_zone(student)), status=status.HTTP_200_OK)


class StudentScoresView(APIView):
    """
    GET /api/student/scores/?range=week|month|all&page=&page_size= -- the
    scorecard's completed results (chapter exams, additional exams, homework)
    merged, newest first, paged. Same persona and window rules as the
    scorecard; page 1 with the default size equals the scorecard's ``recent``.
    """
    permission_classes = [IsAuthenticated, IsStudentUser]

    def get(self, request, *args, **kwargs):
        student = resolve_selected_student(request)
        if not student:
            return _student_persona_error(request)
        range_key = request.query_params.get('range') or 'month'
        if range_key not in SCORECARD_RANGES:
            range_key = 'month'
        entries = entries_in_window(collect_score_entries(student), range_key, zone=student_zone(student))
        page_items, meta = paginate_list(request, entries, default_page_size=RECENT_PAGE_SIZE)
        return Response({**meta, "results": [serialize_entry(e) for e in page_items]}, status=status.HTTP_200_OK)
