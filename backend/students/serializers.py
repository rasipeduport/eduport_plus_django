from rest_framework import serializers

from bookings.models import LeadNote
from bookings.notes import before_enrollment

from .models import StudentNote


class StudentNoteSerializer(serializers.ModelSerializer):
    """
    One internal note as the profile's Notes tab renders it. The author is
    read from the snapshot columns, not the FK, so a note written by a staff
    member who has since been deleted still says who wrote it.
    """
    author_id = serializers.UUIDField(read_only=True)
    can_edit = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()
    # A student has no profile to write on until they enroll.
    before_enrollment = serializers.ReadOnlyField(default=False)

    class Meta:
        model = StudentNote
        fields = [
            'id', 'body', 'author_id', 'author_name', 'author_role',
            'created_at', 'edited_at', 'can_edit', 'can_delete', 'before_enrollment',
        ]
        read_only_fields = fields

    def _user(self):
        request = self.context.get('request')
        return getattr(request, 'user', None)

    def get_can_edit(self, obj):
        user = self._user()
        return bool(user) and obj.author_id == user.id

    def get_can_delete(self, obj):
        from accounts.authz import has_app_permission
        user = self._user()
        if not user:
            return False
        return obj.author_id == user.id or has_app_permission(
            user, 'accounts.delete_any_student_note', self.context.get('request')
        )


class EnquiryNoteSerializer(serializers.ModelSerializer):
    """
    A note from the enquiry the student (``context['student']``) enrolled from
    (bookings.LeadNote), in the same shape, beside the profile's own. Kept as
    written there, so nobody edits or deletes it here either.
    """
    edited_at = serializers.ReadOnlyField(default=None)
    can_edit = serializers.ReadOnlyField(default=False)
    can_delete = serializers.ReadOnlyField(default=False)
    before_enrollment = serializers.SerializerMethodField()

    class Meta:
        model = LeadNote
        fields = StudentNoteSerializer.Meta.fields
        read_only_fields = fields

    def get_before_enrollment(self, obj):
        return before_enrollment(obj, self.context['student'])


def serialize_notes(notes, student, request):
    """A student's notes (bookings.notes.notes_on_student), whichever of the two tables each is from."""
    context = {'request': request, 'student': student}
    return [
        (StudentNoteSerializer if isinstance(note, StudentNote) else EnquiryNoteSerializer)(note, context=context).data
        for note in notes
    ]
