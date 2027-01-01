"""
Notes on a lead (bookings.models.LeadNote): the plain running discussion staff
keep on one enquiry, read and added from three places, each of which finds the
lead the way its own workspace already does:

    GET/POST /api/bde/enquiries/<lead_id>/notes/       its owner BDE (bookings.views)
    GET/POST /api/tutor/bookings/<type>/<id>/notes/    a tutor assigned to one of its bookings now --
                                                       that booking's lead's notes (bookings.tutor_views)
    GET/POST /api/leads/<lead_id>/notes/               the administrators (bookings.lead_views)

So whoever may read the lead there may read its notes and add one, and anyone
else is answered as that workspace answers a lead or booking that does not
exist. A note belongs to the lead, never to a booking: the lead's Diagnostic
and Demo bookings share one discussion. Notes are staff's words only -- no
parent or student page, booking history, activity log or notification carries
them -- and are kept as written, never edited or deleted.

Once the lead's child enrolls, its notes and those on the student's profile
(students.models.StudentNote) are one discussion, shown whole in both places:
here (notes_of) and in the profile's Notes tab (notes_on_student). Each note
stays in the table it was written to, under that table's rules, and the two are
only put together when read. Here the student's notes are given to the lead's
owner BDE, and to an administrator or a tutor who may read them on the profile.
A tutor who may not -- they taught the Demo, and the student is not theirs --
keeps what was written before the enrollment, and their own notes.
"""
from django.db.models import Q

from accounts.authz import has_app_permission
from accounts.models import RoleChoices
from core.querysets import scope_students

from .models import LeadNote, LeadNoteRole
from .scheduling import BOOKING_TIMEZONE_NAME

NOTE_MAX_LENGTH = 2000
INVALID_NOTE = f'Write the note, in {NOTE_MAX_LENGTH} characters at most.'
VIEW_STUDENT_NOTES = 'accounts.view_student_notes'


def student_of(lead):
    """The student enrolled from ``lead``, or None while nobody is."""
    from sales.account_models import StudentAccount
    account = StudentAccount.objects.filter(origin_lead=lead, student__isnull=False).select_related('student').first()
    return account.student if account else None


def lead_of(student):
    """The lead ``student`` enrolled from, or None (a student brought in without an enquiry)."""
    from sales.account_models import StudentAccount
    account = StudentAccount.objects.filter(student=student, origin_lead__isnull=False).select_related('origin_lead').first()
    return account.origin_lead if account else None


def before_enrollment(note, student):
    """Whether ``note`` was written before ``student`` enrolled: a student's record is created by the enrollment."""
    return student is not None and note.created_at < student.created_at


def note_row(note, student=None):
    """
    One note as the API gives it: what it says, who wrote it, in which role,
    and when -- and, once the lead's ``student`` has enrolled, whether that
    was before. A StudentNote may lack its author's name or role.
    """
    role = note.author_role or ''
    return {
        'id': str(note.id),
        'body': note.body,
        'author': {'full_name': note.author_name or 'Unknown'},
        'author_role': role,
        'author_role_label': dict(RoleChoices.choices).get(role, role),
        'created_at': note.created_at.isoformat(),
        'edited': bool(getattr(note, 'edited_at', None)),
        'before_enrollment': before_enrollment(note, student),
    }


def notes_of(lead, user, role, request=None):
    """
    The notes on ``lead`` as ``user`` reads them in ``role`` (a LeadNoteRole:
    the workspace asking, which has checked they may open the lead), oldest
    first, with its student's once enrolled: {"results", "count", "timezone"}.
    """
    student = student_of(lead)
    notes = LeadNote.objects.filter(lead=lead)
    shared = []
    if student is not None:
        if role == LeadNoteRole.BDE or _reads_student_notes(user, student, request):
            shared = student.notes.all()
        elif role == LeadNoteRole.TUTOR:
            notes = notes.filter(Q(created_at__lt=student.created_at) | Q(author=user))
    rows = [note_row(note, student) for note in sorted([*notes, *shared], key=_written)]
    return {'results': rows, 'count': len(rows), 'timezone': BOOKING_TIMEZONE_NAME}


def notes_on_student(student, lead):
    """
    Every note on ``student``, newest first: the StudentNotes of their profile
    and the LeadNotes of ``lead``, the one they enrolled from (lead_of), if any.
    """
    enquiry = LeadNote.objects.filter(lead=lead) if lead else []
    return sorted([*student.notes.all(), *enquiry], key=_written, reverse=True)


def add_note(lead, author, role, body):
    """Add ``body`` to ``lead``'s notes, written by ``author`` in ``role`` (a LeadNoteRole)."""
    return LeadNote.objects.create(
        lead=lead, body=body, author=author, author_name=author.full_name or author.email, author_role=role,
    )


def _written(note):
    return note.created_at, str(note.id)


def _reads_student_notes(user, student, request):
    """Whether ``user`` may read ``student``'s notes on the profile itself (students.views.StudentNoteListView)."""
    return has_app_permission(user, VIEW_STUDENT_NOTES, request) and scope_students(
        type(student).objects.filter(pk=student.pk), user, request
    ).exists()
