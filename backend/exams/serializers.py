from rest_framework import serializers
from sessions.serializers import ProfileBriefSerializer, StudentBriefSerializer
from .lifecycle import start_opens_at
from .models import Exam, ExamFile, AdditionalExam, AdditionalExamFile, ExamFileKind


class _FileSerializer(serializers.ModelSerializer):
    """Common shape for both file tables; ``url`` is the authenticated download view."""
    url = serializers.SerializerMethodField()

    def get_url(self, obj):
        path = obj.link_path()
        request = self.context.get('request')
        return request.build_absolute_uri(path) if request else path


class ExamFileSerializer(_FileSerializer):
    class Meta:
        model = ExamFile
        fields = ['id', 'kind', 'file_name', 'content_type', 'size_bytes', 'created_at', 'url']


class AdditionalExamFileSerializer(_FileSerializer):
    class Meta:
        model = AdditionalExamFile
        fields = ['id', 'kind', 'file_name', 'content_type', 'size_bytes', 'created_at', 'url']


class ExamSerializer(serializers.ModelSerializer):
    student_id = serializers.PrimaryKeyRelatedField(source='student', read_only=True)
    students = StudentBriefSerializer(source='student', read_only=True)
    mentor_profile = ProfileBriefSerializer(source='mentor', read_only=True)
    # Where the chapter exam is held: the permanent Google Meet link of the
    # mentor it is assigned to (accounts.meet_links), as it is now, or null when
    # that mentor has none or no mentor is assigned. Never the student's link or
    # a tutor's. A change of mentor hands over the exams still scheduled
    # (exams.services.handover_open_exams), and with them this link.
    mentor_meet_link = serializers.CharField(source='mentor.mentor_meet_link', read_only=True, default=None)
    files = ExamFileSerializer(many=True, read_only=True)
    file_count = serializers.SerializerMethodField()
    # The lifecycle (exams.lifecycle): Start Exam opens at start_opens_at (5
    # minutes before start_time, by the server's rule -- clients never count
    # the 5 minutes themselves); started_at / completed_at say it is in
    # progress / completed, and the staff see who did each.
    start_opens_at = serializers.SerializerMethodField()
    started_by_profile = ProfileBriefSerializer(source='started_by', read_only=True)
    completed_by_profile = ProfileBriefSerializer(source='completed_by', read_only=True)

    # Who started or completed an exam is for the staff: a student's own read leaves them out.
    STAFF_ONLY_FIELDS = ('started_by_profile', 'completed_by_profile')

    class Meta:
        model = Exam
        fields = [
            'id', 'student_id', 'students', 'mentor', 'mentor_profile', 'type', 'chapter_name',
            'start_time', 'end_time', 'status', 'score', 'max_score', 'recording_link',
            'cancellation_reason', 'created_at', 'updated_at', 'files', 'file_count', 'mentor_meet_link',
            'start_opens_at', 'started_at', 'started_by_profile', 'completed_at', 'completed_by_profile',
        ]
        read_only_fields = fields

    def get_file_count(self, obj):
        return len(obj.files.all())

    def get_start_opens_at(self, obj):
        return start_opens_at(obj).isoformat()

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # Lowercase on the wire, uppercase in the database (sessions convention).
        for key in ('status', 'type'):
            if ret.get(key):
                ret[key] = ret[key].lower()
        request = self.context.get('request')
        if request is not None and getattr(request.user, 'role', None) == 'STUDENT':
            for key in self.STAFF_ONLY_FIELDS:
                ret.pop(key, None)
        return ret


class AdditionalExamSerializer(serializers.ModelSerializer):
    student_id = serializers.PrimaryKeyRelatedField(source='student', read_only=True)
    students = StudentBriefSerializer(source='student', read_only=True)
    mentor_profile = ProfileBriefSerializer(source='mentor', read_only=True)
    scored_by_profile = ProfileBriefSerializer(source='scored_by', read_only=True)
    question_paper = serializers.SerializerMethodField()
    answer_sheet = serializers.SerializerMethodField()

    class Meta:
        model = AdditionalExam
        fields = [
            'id', 'student_id', 'students', 'mentor', 'mentor_profile', 'title', 'status',
            'submitted_at', 'scored_by', 'scored_by_profile', 'scored_at', 'score', 'max_score',
            'feedback', 'created_at', 'updated_at', 'question_paper', 'answer_sheet',
        ]
        read_only_fields = fields

    def _files(self, obj, kind):
        rows = [f for f in obj.files.all() if f.kind == kind]
        return AdditionalExamFileSerializer(rows, many=True, context=self.context).data

    def get_question_paper(self, obj):
        return self._files(obj, ExamFileKind.QUESTION_PAPER)

    def get_answer_sheet(self, obj):
        return self._files(obj, ExamFileKind.ANSWER_SHEET)

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        if ret.get('status'):
            ret['status'] = ret['status'].lower()
        return ret
