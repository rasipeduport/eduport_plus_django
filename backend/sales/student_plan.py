"""The tuition plan behind a student's class quota, for whoever schedules their sessions.

A student's plan is the quote their purchase bought (Purchase.quote), frozen when
the plan was chosen. Its PDF is that quote's own PDF (downloads.quote_pdf_response):
drawn from the quote alone for each request and never stored, so it is the
document the parent was given, whatever has been published or priced since.

The plan is the newest purchase whose classes are in the student's quota: one of
its verified payments credited its classes (sales.class_credits). That is the
initial plan, or an additional purchase once it is paid. A purchase still unpaid
has added nothing yet. A student whose quota came from elsewhere (the sheets, an
imported history) has no quote at all, so they have no plan PDF.
"""
from .payment_models import Purchase


def current_plan_purchase(student):
    """The purchase (with its quote) whose plan ``student`` is on now, or None when no quoted plan is in their quota."""
    return (Purchase.objects.select_related('quote')
            .filter(payments__class_credit__student=student)
            .order_by('-created_at', '-pk')
            .first())
