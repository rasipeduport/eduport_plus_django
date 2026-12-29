from django.urls import path

from .views import (
    EntryKeepView,
    EntryReverseView,
    FinanceDashboardView,
    InitialPricingView,
    MyEarningsView,
    MyEntriesView,
    OverviewView,
    PaymentRequestCancelView,
    PaymentRequestRecordView,
    PaymentRequestReviewView,
    PaymentRequestsView,
    PaymentRequestView,
    PaymentVoidView,
    RatesView,
    ReviewView,
    TutorAdjustmentsView,
    TutorBankDetailsView,
    TutorEarningsView,
    TutorEntriesView,
    TutorPaymentRequestsView,
    TutorPaymentsView,
    TutorRatesView,
)

app_name = 'earnings'

urlpatterns = [
    # Administrators: every tutor, the rates, what needs review.
    path('overview/', OverviewView.as_view(), name='overview'),
    path('rates/', RatesView.as_view(), name='rates'),
    path('rates/initial/', InitialPricingView.as_view(), name='rates-initial'),
    path('review/', ReviewView.as_view(), name='review'),
    # One tutor: their earnings, ledger, rates, payments and adjustments.
    path('tutors/<uuid:tutor_id>/', TutorEarningsView.as_view(), name='tutor'),
    path('tutors/<uuid:tutor_id>/entries/', TutorEntriesView.as_view(), name='tutor-entries'),
    path('tutors/<uuid:tutor_id>/rates/', TutorRatesView.as_view(), name='tutor-rates'),
    path('tutors/<uuid:tutor_id>/payments/', TutorPaymentsView.as_view(), name='tutor-payments'),
    path('tutors/<uuid:tutor_id>/adjustments/', TutorAdjustmentsView.as_view(), name='tutor-adjustments'),
    path('payments/<uuid:payment_id>/void/', PaymentVoidView.as_view(), name='payment-void'),
    path('entries/<uuid:entry_id>/reverse/', EntryReverseView.as_view(), name='entry-reverse'),
    path('entries/<uuid:entry_id>/keep/', EntryKeepView.as_view(), name='entry-keep'),
    # Paying through Finance: the requests, their review and payment, and where the tutor is paid.
    path('dashboard/', FinanceDashboardView.as_view(), name='dashboard'),
    path('payment-requests/', PaymentRequestsView.as_view(), name='payment-requests'),
    path('payment-requests/<uuid:request_id>/', PaymentRequestView.as_view(), name='payment-request'),
    path('payment-requests/<uuid:request_id>/review/', PaymentRequestReviewView.as_view(), name='payment-request-review'),
    path('payment-requests/<uuid:request_id>/record/', PaymentRequestRecordView.as_view(), name='payment-request-record'),
    path('payment-requests/<uuid:request_id>/cancel/', PaymentRequestCancelView.as_view(), name='payment-request-cancel'),
    path('tutors/<uuid:tutor_id>/payment-requests/', TutorPaymentRequestsView.as_view(), name='tutor-payment-requests'),
    path('tutors/<uuid:tutor_id>/bank-details/', TutorBankDetailsView.as_view(), name='tutor-bank-details'),
    # The signed-in tutor's own earnings.
    path('me/', MyEarningsView.as_view(), name='me'),
    path('me/entries/', MyEntriesView.as_view(), name='me-entries'),
]
