import uuid
from django.db import models
from django.db.models import Q
from django.conf import settings
from django.utils import timezone

class StatusChoices(models.TextChoices):
    """
    The student account lifecycle (students.lifecycle). Kept apart from the
    Learn invitation's own status (invitations.Invitation.status), which tracks
    the login details only.
    """
    # Enrolled, with Learn login details, but the first sign-in is not completed yet.
    PENDING = 'PENDING', 'Pending'
    # Completed the first sign-in (set their own password), or activated by an administrator.
    ACTIVATED = 'ACTIVATED', 'Activated'
    # Paused by an administrator: Learn refuses the student until reactivated.
    INACTIVE = 'INACTIVE', 'Inactive'
    # Archived by an administrator, a reversible soft deletion: Learn refuses the
    # student until restored. Every record of theirs is kept.
    EXPIRED = 'EXPIRED', 'Expired'


# In good standing: Learn lets them in. What ACTIVE meant before the lifecycle
# had four statuses (students.0007), and what Reactivate and Restore return to.
ELIGIBLE_STATUSES = (StatusChoices.PENDING, StatusChoices.ACTIVATED)
# Set by an administrator; Learn refuses the student (core.students).
BLOCKED_STATUSES = (StatusChoices.INACTIVE, StatusChoices.EXPIRED)
# Still enrolled: every status but the Expired archive.
CURRENT_STATUSES = (*ELIGIBLE_STATUSES, StatusChoices.INACTIVE)

class Student(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='students'
    )
    student_code = models.CharField(max_length=50, unique=True, db_index=True)
    full_name = models.CharField(max_length=255)
    mobile_number = models.CharField(max_length=20, blank=True, null=True)
    country = models.CharField(max_length=100, blank=True, null=True)
    state = models.CharField(max_length=100, blank=True, null=True)
    school_name = models.CharField(max_length=255, blank=True, null=True)
    grade = models.CharField(max_length=50, blank=True, null=True)
    syllabus = models.CharField(max_length=100, blank=True, null=True)
    admission_date = models.DateField(blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    
    mentor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mentored_students'
    )
    tutor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tutored_students'
    )
    meet_link = models.URLField(max_length=1024, blank=True, null=True)
    # IANA zone the student's sessions are scheduled and displayed in
    # (e.g. Asia/Dubai). NULL means unset; callers fall back to
    # core.timezones.DEFAULT_TIMEZONE (IST), which is how sessions were
    # always entered before the column existed.
    timezone = models.CharField(
        max_length=64,
        blank=True,
        null=True,
        help_text="IANA time zone identifier (e.g. Asia/Dubai) used to schedule and display this student's sessions. Blank means unset; callers fall back to Asia/Kolkata.",
    )
    total_class_quota = models.DecimalField(max_digits=9, decimal_places=1, default=0)
    quota_source = models.CharField(max_length=10, choices=[('SHEET', 'Sheet'), ('PAYMENTS', 'Payments')], default='SHEET')
    remarks_for_mentor = models.TextField(blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING,
        db_index=True
    )
    # The reason given for the current Inactive or Expired status; empty otherwise.
    status_note = models.TextField(blank=True, null=True)
    # What Reactivate (from Inactive) and Restore (from Expired) return the
    # student to: the status they had before an administrator blocked them,
    # Pending or Activated. Set only while blocked (students.lifecycle), so a
    # student never becomes Activated without completing their first sign-in
    # or an administrator activating them.
    restore_status = models.CharField(
        max_length=20,
        choices=[(status.value, status.label) for status in ELIGIBLE_STATUSES],
        blank=True,
        null=True,
        editable=False,
        help_text='The status Reactivate or Restore returns this student to. Set only while Inactive or Expired.',
    )

    class Meta:
        db_table = 'students'
        verbose_name = 'Student'
        verbose_name_plural = 'Students'
        ordering = ['student_code']
        constraints = [
            # A write of an unknown status (ACTIVE, from before students.0007) fails loudly.
            models.CheckConstraint(condition=Q(status__in=StatusChoices.values), name='students_status_known'),
            models.CheckConstraint(
                condition=Q(restore_status__isnull=True)
                | Q(restore_status__in=[status.value for status in ELIGIBLE_STATUSES],
                    status__in=[status.value for status in BLOCKED_STATUSES]),
                name='students_restore_status_only_while_blocked',
            ),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.student_code})"


class StudentOpeningBalance(models.Model):
    """
    Class hours a student brought from records kept before Eduport Plus.
    Recorded once, by the prefill import (students.legacy_import), and never
    changed or deleted (a trigger, students.0006).

    ``attended_hours`` are the hours already attended: they count as used
    (sessions.services.calculate_credits_used), never as Session rows.
    ``paid_hours`` are the paid hours NO payment record stands behind: they are
    in Student.total_class_quota from the start. When the student's earlier
    payments are imported (sales.ImportedPaymentRecord), each payment credits
    its own classes and ``paid_hours`` is 0, so no hour is counted twice.
    ``details`` keeps what the source said beyond the figures: the declared
    paid classes, the plan as written, and anything the import flagged.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.OneToOneField(Student, on_delete=models.PROTECT, related_name='opening_balance')
    paid_hours = models.DecimalField(max_digits=9, decimal_places=1)
    attended_hours = models.DecimalField(max_digits=9, decimal_places=1)
    # Where the figures came from, e.g. LEGACY_PREFILL.
    source = models.CharField(max_length=30)
    details = models.JSONField(default=dict, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        db_table = 'student_opening_balances'
        constraints = [
            models.CheckConstraint(condition=Q(paid_hours__gte=0, attended_hours__gte=0), name='student_opening_balance_hours'),
        ]

    def __str__(self):
        return f"{self.student_id}: paid {self.paid_hours} h, attended {self.attended_hours} h"


class StudentNote(models.Model):
    """
    An internal, staff-written note about a student.

    Written on the Hub's student profile: every staff role (admin, mentor,
    tutor) may read and write the notes of a student they can already open. The
    enquiry the student enrolled from lists them too, as the profile lists that
    enquiry's (bookings.notes, which says who reads them there), and
    nothing in the Learn app ever exposes them -- they are the staff's own
    running commentary, not something the student or their parent reads. That
    is also why they are kept apart from ``remarks_for_mentor`` (a single field
    the enrolment flow fills in) and from ``status_note`` (the reason attached
    to one status change).

    Deliberately not append-only, unlike the activity log: an author may fix
    their own note, and an admin may remove any. Each of those is logged.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='notes')
    body = models.TextField()
    # The note outlives its author's account (SET_NULL), so the display name is
    # snapshotted alongside -- the same trick the activity log uses.
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_notes',
    )
    author_name = models.CharField(max_length=255, blank=True, null=True)
    author_role = models.CharField(max_length=20, blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    edited_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        db_table = 'student_notes'
        verbose_name = 'Student Note'
        verbose_name_plural = 'Student Notes'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['student', '-created_at'], name='student_notes_student_idx'),
        ]

    def __str__(self):
        return f"Note on {self.student_id} by {self.author_name or 'unknown'}"
