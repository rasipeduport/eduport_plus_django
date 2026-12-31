"""
Paying tutors through Finance (earnings.payment_requests): a request changes
no balance; one open a tutor, never for more than is owed; reviewed by one
account at a time; paid by one payment, recorded by every rule of
earnings.payments; and every step kept under the account that made it. And the
API: what an administrator, Finance and everyone else may do.
"""
import json
import threading
import uuid
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from activity.models import ActivityLog
from sessions.models import Session, SessionStatusChoices
from students.models import StatusChoices, Student

from . import bank_details, corrections, ledger, payment_requests, payments, rates, summaries
from .models import (
    PaymentRequestEvent,
    PaymentRequestStatus,
    TutorBankDetails,
    TutorBankDetailsChange,
    TutorEarningsActivation,
    TutorPayment,
    TutorPaymentRequest,
)
from .tests_payments import PaymentWorld, payment
from .values import EarningsError, india_today

User = get_user_model()

MEET_LINK = 'https://meet.google.com/abc-defg-hij'
BANK = {'bank_holder_name': 'Tutor A', 'bank_name': 'Federal Bank', 'ifsc_code': 'FDRL0001234', 'account_number': '00123456789012'}


def ask(**changes):
    return {'request_key': str(uuid.uuid4()), 'amount': '500.00', 'notes': 'November', **changes}


class FinanceWorld(PaymentWorld):
    """PaymentWorld -- the tutor is owed ₹600 -- with two Finance accounts and a second administrator."""

    def setUp(self):
        super().setUp()
        self.finance = self.staff('finance_01', 'Fathima Finance', 'FINANCE')
        self.finance2 = self.staff('finance_02', 'Farhan Finance', 'FINANCE')
        self.admin2 = self.staff('admin_02', 'Anu Admin', 'ADMIN')

    def staff(self, username, full_name, role, **extra):
        return User.objects.create_user(username=username, email=f'{username}@hub.test', password='pw', full_name=full_name,
                                        role=role, **extra)

    def ask(self, tutor=None, actor=None, **changes):
        return payment_requests.create(actor or self.admin, tutor or self.tutor, ask(**changes))[0]

    def reviewed(self, actor=None, **changes):
        asked = self.ask(**changes)
        return payment_requests.start_review(actor or self.finance, asked.pk, {})

    def refusal(self, call, code):
        with self.assertRaises(EarningsError) as raised:
            call()
        self.assertEqual(raised.exception.code, code, raised.exception.message)
        return raised.exception


class RequestTests(FinanceWorld):
    def test_a_request_pays_nothing_and_changes_no_balance(self):
        before = summaries.tutor_earnings(self.tutor)
        asked = self.ask()
        self.assertEqual((asked.status, asked.amount, asked.outstanding_at_request, asked.requested_by, asked.notes),
                         ('PENDING_FINANCE', Decimal('500.00'), Decimal('600.00'), self.admin, 'November'))
        self.assertFalse(TutorPayment.objects.exists())
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('600.00'))
        self.assertEqual(summaries.tutor_earnings(self.tutor), before)
        totals = payment_requests.dashboard()
        self.assertEqual((totals['totals']['outstanding'], totals['totals']['payments'], totals['requests']['PENDING_FINANCE']),
                         ('600.00', 0, {'count': 1, 'amount': '500.00'}))
        event = asked.events.get()
        self.assertEqual((event.kind, event.actor, event.actor_role), ('REQUESTED', self.admin, 'ADMIN'))
        log = ActivityLog.objects.get(action='earnings.request_payment')
        self.assertEqual((log.actor, log.entity_id), (self.admin, str(asked.pk)))

    def test_only_a_positive_amount_within_what_is_owed_now(self):
        for amount in ('0', '-5', '', 'ten', '10.005', None):
            with self.subTest(amount=amount):
                exc = self.refusal(lambda: self.ask(amount=amount), 'INVALID_INPUT')
                self.assertEqual(exc.extra['field'], 'amount')
        self.refusal(lambda: self.ask(amount='600.01'), payments.EXCEEDS_OUTSTANDING)
        self.pay(amount='200')
        exc = self.refusal(lambda: self.ask(amount='500'), payments.EXCEEDS_OUTSTANDING)
        self.assertEqual(exc.extra['outstanding'], '400.00')
        self.refusal(lambda: self.ask(tutor=self.other_tutor), payments.NOTHING_OUTSTANDING)
        self.assertFalse(TutorPaymentRequest.objects.exists())

    def test_one_open_request_a_tutor_until_it_is_paid_or_cancelled(self):
        asked = self.ask(amount='100')
        exc = self.refusal(lambda: self.ask(amount='100'), payment_requests.ALREADY_OPEN)
        self.assertEqual(exc.extra['payment_request_id'], str(asked.pk))
        payment_requests.start_review(self.finance, asked.pk, {})
        self.refusal(lambda: self.ask(amount='100'), payment_requests.ALREADY_OPEN)
        payment_requests.cancel(self.admin, asked.pk, {'reason': 'Wrong amount'})
        self.assertEqual(self.ask(amount='150').amount, Decimal('150.00'))

    def test_the_same_submission_asks_once(self):
        data = ask()
        first, created = payment_requests.create(self.admin, self.tutor, data)
        again, created_again = payment_requests.create(self.admin, self.tutor, dict(data))
        self.assertEqual((first.pk, created, created_again), (again.pk, True, False))
        self.refusal(lambda: payment_requests.create(self.admin, self.tutor, {**data, 'amount': '1'}), payments.IDEMPOTENCY_CONFLICT)
        self.refusal(lambda: payment_requests.create(self.admin2, self.tutor, data), payments.IDEMPOTENCY_CONFLICT)
        self.assertEqual((TutorPaymentRequest.objects.count(), PaymentRequestEvent.objects.count()), (1, 1))

    def test_no_payment_is_recorded_beside_an_open_request(self):
        asked = self.ask(amount='100')
        exc = self.refused(amount='500')
        self.assertEqual((exc.code, exc.extra['payment_request_id']), (payments.PAYMENT_REQUEST_OPEN, str(asked.pk)))
        payment_requests.cancel(self.admin, asked.pk, {'reason': 'Paid directly'})
        self.pay(amount='500')
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('100.00'))


class ReviewTests(FinanceWorld):
    def test_starting_a_review_keeps_who_and_when_and_is_not_a_payment(self):
        asked = self.reviewed()
        self.assertEqual((asked.status, asked.reviewed_by), ('UNDER_REVIEW', self.finance))
        self.assertIsNotNone(asked.reviewed_at)
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('600.00'))
        # Again: nothing changes, and no second step is written.
        again = payment_requests.start_review(self.finance, asked.pk, {})
        self.assertEqual((again.reviewed_at, asked.events.count()), (asked.reviewed_at, 2))

    def test_another_reviewer_takes_over_only_knowingly_and_both_are_kept(self):
        asked = self.reviewed()
        for data in ({}, {'take_over': 'yes'}, {'take_over': 1}):
            exc = self.refusal(lambda data=data: payment_requests.start_review(self.finance2, asked.pk, data),
                               payment_requests.REVIEWED_BY_ANOTHER)
            self.assertEqual(exc.extra['reviewed_by']['username'], 'finance_01')
        asked = payment_requests.start_review(self.finance2, asked.pk, {'take_over': True})
        self.assertEqual(asked.reviewed_by, self.finance2)
        self.assertEqual([(row['kind'], row['by']['username']) for row in payment_requests.timeline(asked)],
                         [('REQUESTED', self.admin.username), ('REVIEW_STARTED', 'finance_01'), ('REVIEW_TAKEN_OVER', 'finance_02')])

    def test_only_its_reviewer_records_the_payment(self):
        asked = self.ask()
        self.refusal(lambda: payment_requests.record(self.finance, asked.pk, payment(amount='500')), payment_requests.NOT_UNDER_REVIEW)
        payment_requests.start_review(self.finance, asked.pk, {})
        for someone in (self.finance2, self.admin):
            self.refusal(lambda who=someone: payment_requests.record(who, asked.pk, payment(amount='500')),
                         payment_requests.REVIEWED_BY_ANOTHER)
        self.assertFalse(TutorPayment.objects.exists())


class RecordTests(FinanceWorld):
    def record(self, asked, actor=None, **changes):
        return payment_requests.record(actor or self.finance, asked.pk, payment(**{'amount': '500', **changes}))

    def test_the_payment_is_recorded_under_the_account_that_made_it(self):
        bank_details.update(self.admin, self.tutor, {**BANK, 'seen': None})
        asked, paid, created = self.record(self.reviewed(), reference='UTR 5521', notes='NEFT, morning batch')
        self.assertTrue(created)
        self.assertEqual((asked.status, asked.payment, asked.difference_reason), ('PAID', paid, ''))
        self.assertEqual((paid.recorded_by, paid.amount, paid.reference), (self.finance, Decimal('500.00'), 'UTR 5521'))
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('100.00'))
        row = summaries.tutor_earnings(self.tutor)['payments'][0]
        self.assertEqual((row['recorded_by']['username'], row['amount'], row['payment_request']['id']),
                         ('finance_01', '500.00', str(asked.pk)))
        event = asked.events.get(kind='PAID')
        self.assertEqual((event.actor, event.actor_role), (self.finance, 'FINANCE'))
        self.assertEqual((event.details['outstanding_before'], event.details['outstanding_after'], event.details['bank_details']),
                         ('600.00', '100.00', BANK))
        log = ActivityLog.objects.get(action='earnings.record_payment')
        self.assertEqual((log.actor, log.context['payment_request_id']), (self.finance, str(asked.pk)))

    def test_an_administrator_does_all_of_it_by_the_same_steps(self):
        asked, paid, _created = self.record(self.reviewed(actor=self.admin), actor=self.admin)
        self.assertEqual((asked.status, asked.reviewed_by, paid.recorded_by), ('PAID', self.admin, self.admin))

    def test_paid_once_however_often_and_by_whoever_it_is_sent(self):
        asked = self.reviewed()
        data = payment(amount='500')
        _asked, first, created = payment_requests.record(self.finance, asked.pk, data)
        _asked, again, created_again = payment_requests.record(self.finance, asked.pk, dict(data))
        self.assertEqual((first.pk, created, created_again), (again.pk, True, False))
        self.refusal(lambda: self.record(asked, reference='UTR 2'), payment_requests.ALREADY_PAID)
        self.refusal(lambda: payment_requests.cancel(self.admin, asked.pk, {'reason': 'x'}), payment_requests.ALREADY_PAID)
        self.refusal(lambda: payment_requests.start_review(self.finance2, asked.pk, {'take_over': True}), payment_requests.ALREADY_PAID)
        # The submission of one request never answers for another, nor a direct payment's for a request.
        second = self.reviewed(amount='50')
        self.refusal(lambda: payment_requests.record(self.finance, second.pk, data), payments.IDEMPOTENCY_CONFLICT)
        self.assertEqual((TutorPayment.objects.count(), asked.events.count()), (1, 3))

    def test_less_than_asked_needs_a_reason_and_the_rest_stays_owed(self):
        asked = self.reviewed()
        exc = self.refusal(lambda: self.record(asked, amount='300'), 'INVALID_INPUT')
        self.assertEqual(exc.extra['field'], 'difference_reason')
        asked, paid, _created = self.record(asked, amount='300', difference_reason='Bank daily limit')
        self.assertEqual((asked.status, asked.amount, paid.amount, asked.difference_reason),
                         ('PAID', Decimal('500.00'), Decimal('300.00'), 'Bank daily limit'))
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('300.00'))
        self.assertEqual(self.ask(amount='300').outstanding_at_request, Decimal('300.00'))

    def test_what_is_left_after_each_part_payment_is_exactly_what_was_not_paid(self):
        left = Decimal('600.00')
        for part in ('199.99', '150.01', '0.01', '249.99'):
            asked = self.reviewed(amount=str(left))
            why = '' if Decimal(part) == left else 'Bank daily limit'
            asked, paid, _created = self.record(asked, amount=part, reference=f'UTR {part}', difference_reason=why)
            event = asked.events.get(kind='PAID')
            self.assertEqual((asked.outstanding_at_request, event.details['outstanding_before']), (left, str(left)))
            left -= Decimal(part)
            self.assertEqual(event.details['outstanding_after'], str(left))
            shown = summaries.tutor_earnings(self.tutor)['summary']
            self.assertEqual((payments.outstanding(self.tutor.pk), payment_requests.dashboard()['totals']['outstanding'],
                              shown['outstanding'], shown['paid_all_time'], shown['earned_all_time']),
                             (left, str(left), str(left), str(600 - left), '600.00'))
        self.assertEqual((left, TutorPayment.objects.count()), (Decimal('0.00'), 4))
        self.refusal(lambda: self.ask(amount='0.01'), payments.NOTHING_OUTSTANDING)

    def test_more_than_asked_is_refused_even_when_it_is_owed(self):
        asked = self.reviewed()
        exc = self.refusal(lambda: self.record(asked, amount='550', difference_reason='Rounded up'), payment_requests.EXCEEDS_REQUEST)
        self.assertEqual(exc.extra['requested'], '500.00')
        self.assertFalse(TutorPayment.objects.exists())

    def test_what_is_owed_is_read_again_when_it_is_paid(self):
        asked = self.reviewed()
        corrections.add_adjustment(self.admin, self.tutor, {'amount': '-200', 'reason': 'Class not taught'})
        self.refusal(lambda: self.record(asked), payments.EXCEEDS_OUTSTANDING)
        self.record(asked, amount='400', difference_reason='₹200 deducted since')
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('0.00'))

    def test_every_rule_of_a_payment_holds(self):
        self.pay(amount='50', reference='UTR 1')
        asked = self.reviewed(amount='50')
        self.refusal(lambda: self.record(asked, amount='50', reference='utr-1'), payments.DUPLICATE_REFERENCE)
        self.refusal(lambda: self.record(asked, amount='50', reference='UTR 2'), payments.POSSIBLE_DUPLICATE)
        for changes, field in (({'method': 'CASH'}, 'method'), ({'reference': ' '}, 'reference'), ({'amount': '0'}, 'amount'),
                               ({'paid_on': (india_today() + timedelta(days=1)).isoformat()}, 'paid_on')):
            with self.subTest(changes=changes):
                exc = self.refusal(lambda changes=changes: self.record(asked, **{'amount': '50', **changes}), 'INVALID_INPUT')
                self.assertEqual(exc.extra['field'], field)
        self.record(asked, amount='50', reference='UTR 2', confirm_duplicate=True)
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('500.00'))

    def test_nothing_is_kept_when_a_step_of_it_fails(self):
        asked = self.reviewed()
        with mock.patch.object(payment_requests, '_event', side_effect=RuntimeError('lost')), self.assertRaises(RuntimeError):
            self.record(asked)
        asked.refresh_from_db()
        self.assertEqual((asked.status, asked.payment_id, TutorPayment.objects.count()), ('UNDER_REVIEW', None, 0))
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('600.00'))
        self.assertFalse(ActivityLog.objects.filter(action='earnings.record_payment').exists())

    def test_a_voided_payment_stays_on_its_request_and_is_owed_again(self):
        asked, paid, _created = self.record(self.reviewed())
        payments.void_payment(self.admin, paid.pk, {'reason': 'Returned by the bank'})
        row = payment_requests.request_detail(asked.pk)
        self.assertEqual((row['status'], row['payment']['voided'], row['payment']['voided_by']['username'], row['outstanding']),
                         ('PAID', True, self.admin.username, '600.00'))
        self.assertEqual(row['timeline'][-1]['kind'], 'PAYMENT_VOIDED')
        self.assertEqual(self.ask(amount='600').status, 'PENDING_FINANCE')


class CancelTests(FinanceWorld):
    def test_cancelled_with_a_reason_and_final(self):
        asked = self.reviewed()
        self.refusal(lambda: payment_requests.cancel(self.admin, asked.pk, {'reason': ' '}), 'INVALID_INPUT')
        asked = payment_requests.cancel(self.admin2, asked.pk, {'reason': 'Sent for the wrong tutor'})
        self.assertEqual((asked.status, asked.cancelled_by, asked.reviewed_by), ('CANCELLED', self.admin2, self.finance))
        for call in (lambda: payment_requests.record(self.finance, asked.pk, payment(amount='500')),
                     lambda: payment_requests.start_review(self.finance, asked.pk, {}),
                     lambda: payment_requests.cancel(self.admin, asked.pk, {'reason': 'Again'})):
            self.refusal(call, payment_requests.ALREADY_CANCELLED)
        self.assertEqual((payments.outstanding(self.tutor.pk), TutorPayment.objects.count()), (Decimal('600.00'), 0))

    def test_who_cancelled_it_when_and_why_are_all_kept(self):
        for reviewed, who, why in ((False, self.admin, 'Wrong amount'), (True, self.admin2, 'Tutor asked to wait')):
            with self.subTest(reviewed=reviewed):
                asked = self.reviewed() if reviewed else self.ask()
                before = timezone.now()
                payment_requests.cancel(who, asked.pk, {'reason': f'  {why} ', 'cancelled_by': str(self.finance.pk)})
                after = timezone.now()
                asked = TutorPaymentRequest.objects.get(pk=asked.pk)
                self.assertEqual((asked.status, asked.cancelled_by, asked.cancel_reason), ('CANCELLED', who, why))
                self.assertTrue(before <= asked.cancelled_at <= after)
                event = asked.events.get(kind='CANCELLED')
                self.assertEqual((event.actor, event.actor_role, event.created_at, event.details),
                                 (who, 'ADMIN', asked.cancelled_at, {'reason': why}))
                log = ActivityLog.objects.get(action='earnings.cancel_payment_request', entity_id=str(asked.pk))
                self.assertEqual((log.actor, log.context['reason']), (who, why))
                row = payment_requests.request_detail(asked.pk)
                self.assertEqual((row['cancelled_by']['username'], row['cancelled_at'], row['cancel_reason'], row['outstanding']),
                                 (who.username, asked.cancelled_at.isoformat(), why, '600.00'))

    def test_the_tables_refuse_a_cancellation_without_its_admin_time_or_reason(self):
        asked = self.ask()
        rows = TutorPaymentRequest.objects.filter(pk=asked.pk)
        whole = {'status': 'CANCELLED', 'cancelled_by': self.admin, 'cancelled_at': timezone.now(), 'cancel_reason': 'Wrong amount'}
        for missing in ({'cancelled_by': None}, {'cancelled_at': None}, {'cancel_reason': ''}, {'cancel_reason': '  '}):
            with self.subTest(missing=missing), self.assertRaises((DatabaseError, IntegrityError)), transaction.atomic():
                rows.update(**{**whole, **missing})
        self.assertEqual(rows.update(**whole), 1)

    def test_an_unknown_request_is_404(self):
        for call in (payment_requests.start_review, payment_requests.cancel, payment_requests.record):
            exc = self.refusal(lambda call=call: call(self.admin, uuid.uuid4(), payment(reason='x')), payment_requests.NOT_FOUND)
            self.assertEqual(exc.status, 404)


class DatabaseGuardTests(FinanceWorld):
    """What the tables themselves refuse, whatever writes to them."""

    def refused_by_the_database(self, call):
        with self.assertRaises((DatabaseError, IntegrityError)), transaction.atomic():
            call()

    def test_a_request_only_moves_forwards_and_never_asks_for_anything_else(self):
        asked = self.ask()
        rows = TutorPaymentRequest.objects.filter(pk=asked.pk)
        for changes in ({'amount': 1}, {'tutor': self.other_tutor}, {'requested_by': self.admin2}, {'notes': 'x'},
                        {'outstanding_at_request': 900}, {'status': 'PAID'}, {'status': 'UNDER_REVIEW'}):
            with self.subTest(changes=changes):
                self.refused_by_the_database(lambda changes=changes: rows.update(**changes))
        self.refused_by_the_database(rows.delete)
        payment_requests.start_review(self.finance, asked.pk, {})
        self.refused_by_the_database(lambda: rows.update(status='PENDING_FINANCE', reviewed_by=None, reviewed_at=None))
        payment_requests.cancel(self.admin, asked.pk, {'reason': 'Wrong'})
        self.refused_by_the_database(lambda: rows.update(cancel_reason='Another'))

    def test_one_open_request_a_tutor(self):
        self.ask(amount='100')
        self.refused_by_the_database(lambda: TutorPaymentRequest.objects.create(
            request_key=uuid.uuid4(), tutor=self.tutor, amount=1, outstanding_at_request=600, requested_by=self.admin))

    def test_paid_only_by_a_payment_to_its_tutor_of_at_most_what_it_asks(self):
        self.completed(timedelta(days=1), tutor=self.other_tutor)
        ledger.reconcile()
        another, _created = self.pay(tutor=self.other_tutor, amount='10', reference='UTR other')
        more, _created = self.pay(amount='90', reference='UTR more')
        voided, _created = self.pay(amount='50', reference='UTR void')
        payments.void_payment(self.admin, voided.pk, {'reason': 'x'})
        less, _created = self.pay(amount='20', reference='UTR less')
        asked = self.reviewed(amount='50')
        rows = TutorPaymentRequest.objects.filter(pk=asked.pk)
        for paid, why in ((another, 'x'), (more, ''), (voided, ''), (less, '')):
            with self.subTest(paid=paid.reference):
                self.refused_by_the_database(lambda paid=paid, why=why: rows.update(status='PAID', payment=paid, difference_reason=why))
        self.assertEqual(rows.update(status='PAID', payment=less, difference_reason='Part'), 1)

    def test_a_paid_request_its_payment_and_their_audit_never_change(self):
        asked = self.reviewed(amount='500')
        asked, paid, _created = payment_requests.record(
            self.finance, asked.pk, payment(amount='300', difference_reason='Bank daily limit'))
        requests = TutorPaymentRequest.objects.filter(pk=asked.pk)
        rows = TutorPayment.objects.filter(pk=paid.pk)
        log = ActivityLog.objects.filter(action='earnings.record_payment')
        self.assertEqual((log.count(), asked.events.count()), (1, 3))
        for found, changes in (
            (requests, {'status': 'CANCELLED'}), (requests, {'payment': None}), (requests, {'difference_reason': 'Another'}),
            (requests, {'reviewed_by': self.admin}), (rows, {'amount': 500}), (rows, {'recorded_by': self.admin}),
            (rows, {'reference': 'UTR 2'}), (rows, {'paid_on': india_today() - timedelta(days=9)}), (rows, {'notes': 'x'}),
            (asked.events.all(), {'details': {}}), (asked.events.all(), {'actor_role': 'ADMIN'}), (log, {'actor': self.admin}),
        ):
            with self.subTest(table=found.model.__name__, changes=changes):
                self.refused_by_the_database(lambda found=found, changes=changes: found.update(**changes))
        for found in (requests, rows, asked.events.all(), log):
            self.refused_by_the_database(lambda found=found: found._raw_delete(found.db))
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('300.00'))

    def test_the_history_is_only_added_to(self):
        asked = self.ask()
        bank_details.update(self.finance, self.tutor, {**BANK, 'seen': None})
        for rows, changes in ((PaymentRequestEvent.objects.filter(payment_request=asked), {'actor': self.finance}),
                              (TutorBankDetailsChange.objects.filter(tutor=self.tutor), {'actor': self.admin})):
            self.refused_by_the_database(lambda rows=rows, changes=changes: rows.update(**changes))
            self.refused_by_the_database(rows.delete)


class BankDetailsTests(FinanceWorld):
    def seen(self):
        return bank_details.details(self.tutor)['updated_at']

    def test_every_field_is_optional_and_a_tutor_without_any_works(self):
        self.assertEqual({field: bank_details.details(self.tutor)[field] for field in BANK}, dict.fromkeys(BANK, ''))
        self.assertFalse(TutorBankDetails.objects.exists())
        bank_details.update(self.admin, self.tutor, {'bank_name': 'Federal Bank', 'seen': None})
        self.assertEqual(bank_details.snapshot(self.tutor.pk), {**dict.fromkeys(BANK, ''), 'bank_name': 'Federal Bank'})

    def test_kept_as_typed_but_for_case_and_separators(self):
        for given, stored in (
            ({'account_number': '0012 3456-7890'}, {'account_number': '001234567890'}),
            ({'account_number': '1234'}, {'account_number': '1234'}),
            ({'account_number': 'gb29 nwbk 6016 1331 9268 19'}, {'account_number': 'GB29NWBK60161331926819'}),
            ({'ifsc_code': ' sbin 0-000 691 '}, {'ifsc_code': 'SBIN0000691'}),
            ({'ifsc_code': 'HDFC0BR0AB1'}, {'ifsc_code': 'HDFC0BR0AB1'}),
            ({'bank_holder_name': "  Mary   O'Neil "}, {'bank_holder_name': "Mary O'Neil"}),
            ({'bank_name': None}, {'bank_name': ''}),
        ):
            with self.subTest(given=given):
                self.assertEqual(bank_details.clean(given), stored)
        for given in ({'account_number': '123'}, {'account_number': '1' * 35}, {'account_number': '12/34567'}, {'account_number': 12345678},
                      {'account_number': '१२३४५६७८'}, {'ifsc_code': 'SBIN1000691'}, {'ifsc_code': 'SBIN000069'}, {'ifsc_code': '12340000691'},
                      {'bank_name': 'x' * 151}, {'bank_holder_name': ['x']}):
            with self.subTest(given=given):
                exc = self.refusal(lambda given=given: bank_details.clean(given), 'INVALID_INPUT')
                self.assertEqual(exc.extra['field'], next(iter(given)))

    def test_a_correction_keeps_who_made_it_and_what_it_replaced(self):
        bank_details.update(self.admin, self.tutor, {**BANK, 'seen': None})
        asked = self.reviewed()
        bank_details.update(self.finance, self.tutor, {'account_number': '99887766554433', 'seen': self.seen()})
        latest = bank_details.details(self.tutor)
        self.assertEqual((latest['account_number'], latest['bank_name'], latest['updated_by']['username']),
                         ('99887766554433', 'Federal Bank', 'finance_01'))
        change = latest['history'][0]
        self.assertEqual((change['changed_by']['username'], change['changed_by']['role'], change['payment_request_id'], change['changes']),
                         ('finance_01', 'FINANCE', str(asked.pk),
                          {'account_number': {'old': '00123456789012', 'new': '99887766554433'}}))
        self.assertEqual(len(latest['history']), 2)
        self.assertIn('BANK_DETAILS_CHANGED', [row['kind'] for row in payment_requests.request_detail(asked.pk)['timeline']])
        # The activity log is told of it, without the account number.
        logs = ActivityLog.objects.filter(action='earnings.update_bank_details').order_by('created_at')
        self.assertEqual((logs[1].actor, logs[1].changes), (self.finance, {'account_number': {'old': '••••9012', 'new': '••••4433'}}))
        self.assertNotIn('99887766554433', json.dumps([(log.changes, log.context) for log in logs]))
        # Saved again as it is: nothing changed, nothing written.
        self.assertFalse(bank_details.update(self.finance, self.tutor, {'account_number': '99887766554433', 'seen': self.seen()}))
        self.assertEqual(TutorBankDetailsChange.objects.count(), 2)

    def test_a_correction_made_from_details_changed_since_is_refused(self):
        bank_details.update(self.admin, self.tutor, {**BANK, 'seen': None})
        seen = self.seen()
        bank_details.update(self.finance, self.tutor, {'bank_name': 'SBI', 'seen': seen})
        for stale in (seen, None):
            self.refusal(lambda stale=stale: bank_details.update(self.admin, self.tutor, {**BANK, 'seen': stale}),
                         bank_details.BANK_DETAILS_CHANGED)
        self.assertEqual(bank_details.snapshot(self.tutor.pk)['bank_name'], 'SBI')
        self.refusal(lambda: bank_details.update(self.admin, self.tutor, {'bank_name': 'x'}), 'INVALID_INPUT')
        self.refusal(lambda: bank_details.update(self.admin, self.tutor, {'updated_by': 'x', 'seen': None}), 'INVALID_INPUT')


class FinanceApiTests(FinanceWorld):
    def setUp(self):
        super().setUp()
        User.objects.filter(pk=self.tutor.pk).update(tutor_meet_link=MEET_LINK)
        self.tutor.refresh_from_db()

    def call(self, user, method, name, *args, data=None, params=None):
        client = APIClient()
        client.force_authenticate(user=user)
        url = reverse(f'earnings:{name}', args=args)
        if method == 'get':
            return client.get(url, params or {})
        return getattr(client, method)(url, data or {}, format='json')

    def workflow_calls(self, asked):
        tutor, asked = str(self.tutor.pk), str(asked.pk)
        return {
            'dashboard': ('get', 'dashboard', (), None),
            'list': ('get', 'payment-requests', (), None),
            'read': ('get', 'payment-request', (asked,), None),
            'review': ('post', 'payment-request-review', (asked,), {}),
            'record': ('post', 'payment-request-record', (asked,), payment(amount='500')),
            'bank': ('get', 'tutor-bank-details', (tutor,), None),
            'bank_edit': ('put', 'tutor-bank-details', (tutor,), {**BANK, 'seen': None}),
            'ask': ('post', 'tutor-payment-requests', (tutor,), ask()),
            'cancel': ('post', 'payment-request-cancel', (asked,), {'reason': 'x'}),
        }

    def test_nobody_else_reaches_any_of_it(self):
        asked = self.ask()
        sales_tl = self.staff('salestl9', 'Sales TL', 'SALES_TL')
        for user in (self.tutor, self.mentor, self.bde, sales_tl, self.student_user, None):
            for name, (method, view, args, data) in self.workflow_calls(asked).items():
                with self.subTest(user=getattr(user, 'role', 'anonymous'), call=name):
                    self.assertEqual(self.call(user, method, view, *args, data=data).status_code, status.HTTP_403_FORBIDDEN)
        asked.refresh_from_db()
        self.assertEqual((asked.status, TutorBankDetails.objects.count(), TutorPayment.objects.count()), ('PENDING_FINANCE', 0, 0))

    def test_finance_reads_every_tutor_and_does_nothing_kept_for_administrators(self):
        tutor = str(self.tutor.pk)
        for name, args in (('overview', ()), ('rates', ()), ('review', ()), ('tutor', (tutor,)), ('tutor-entries', (tutor,))):
            with self.subTest(read=name):
                self.assertEqual(self.call(self.finance, 'get', name, *args).status_code, status.HTTP_200_OK)
        paid, _created = self.pay(amount='10')
        entry = str(uuid.uuid4())
        for name, args, data in (
            ('rates', (), {'rates': {'SESSION': '1'}, 'reason': 'x'}), ('rates-initial', (), {'confirm': True}),
            ('tutor-rates', (tutor,), {'rates': {'DEMO': '1'}, 'reason': 'x'}), ('tutor-payments', (tutor,), payment(reference='UTR 9')),
            ('tutor-adjustments', (tutor,), {'amount': '10', 'reason': 'x'}), ('payment-void', (str(paid.pk),), {'reason': 'x'}),
            ('entry-reverse', (entry,), {'reason': 'x'}), ('entry-keep', (entry,), {'reason': 'x'}),
            ('tutor-payment-requests', (tutor,), ask(amount='10')),
        ):
            with self.subTest(write=name):
                self.assertEqual(self.call(self.finance, 'post', name, *args, data=data).status_code, status.HTTP_403_FORBIDDEN)
        asked = self.ask()
        res = self.call(self.finance, 'post', 'payment-request-cancel', str(asked.pk), data={'reason': 'x'})
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        for name in ('me', 'me-entries'):
            self.assertEqual(self.call(self.finance, 'get', name).status_code, status.HTTP_403_FORBIDDEN)

    def test_the_whole_workflow_from_request_to_paid(self):
        tutor = str(self.tutor.pk)
        self.assertEqual(self.call(self.admin, 'put', 'tutor-bank-details', tutor, data={**BANK, 'seen': None}).status_code, 200)
        res = self.call(self.admin, 'post', 'tutor-payment-requests', tutor, data=ask(requested_by=str(self.finance.pk)))
        self.assertEqual((res.status_code, res.data['created'], res.data['request']['requested_by']['username']),
                         (201, True, self.admin.username))
        asked = res.data['request']['id']
        overview = self.call(self.finance, 'get', 'overview').data
        row = next(row for row in overview['tutors'] if row['id'] == tutor)
        self.assertEqual((row['open_request'], row['outstanding'], row['paid']),
                         ({'id': asked, 'status': 'PENDING_FINANCE', 'amount': '500.00',
                           'requested_at': res.data['request']['requested_at']}, '600.00', '0.00'))
        to_pay = self.call(self.finance, 'get', 'dashboard').data['open_requests']
        self.assertEqual([(row['id'], row['amount'], row['outstanding']) for row in to_pay], [(asked, '500.00', '600.00')])
        waiting = self.call(self.finance2, 'get', 'payment-requests', params={'status': 'open'}).data
        self.assertEqual((waiting['count'], waiting['results'][0]['id']), (1, asked))

        res = self.call(self.finance, 'post', 'payment-request-review', asked, data={'reviewed_by': str(self.admin.pk)})
        self.assertEqual((res.data['request']['status'], res.data['request']['reviewed_by']['username']), ('UNDER_REVIEW', 'finance_01'))
        details = self.call(self.finance, 'get', 'tutor-bank-details', tutor).data
        self.assertEqual({field: details[field] for field in BANK}, BANK)
        res = self.call(self.finance, 'put', 'tutor-bank-details', tutor, data={'bank_name': 'SBI', 'seen': details['updated_at']})
        self.assertEqual((res.status_code, res.data['bank_name'], res.data['updated_by']['username']), (200, 'SBI', 'finance_01'))

        data = payment(amount='500', reference='UTR 77', recorded_by=str(self.admin.pk))
        res = self.call(self.finance, 'post', 'payment-request-record', asked, data=data)
        self.assertEqual((res.status_code, res.data['outstanding'], res.data['payment']['recorded_by']['username']),
                         (201, '100.00', 'finance_01'))
        again = self.call(self.finance, 'post', 'payment-request-record', asked, data=data)
        self.assertEqual((again.status_code, again.data['created'], TutorPayment.objects.count()), (200, False, 1))

        seen = self.call(self.admin, 'get', 'tutor', tutor).data
        self.assertEqual((seen['summary']['paid'], seen['summary']['outstanding'], seen['payments'][0]['recorded_by']['username']),
                         ('500.00', '100.00', 'finance_01'))
        self.assertEqual((seen['payment_requests'][0]['status'], seen['payment_requests'][0]['payment']['reference']), ('PAID', 'UTR 77'))
        history = self.call(self.admin, 'get', 'payment-request', asked).data['timeline']
        self.assertEqual([(row['kind'], row['by']['username'], row['by']['role']) for row in history],
                         [('REQUESTED', self.admin.username, 'ADMIN'), ('REVIEW_STARTED', 'finance_01', 'FINANCE'),
                          ('BANK_DETAILS_CHANGED', 'finance_01', 'FINANCE'), ('PAID', 'finance_01', 'FINANCE')])
        dash = self.call(self.finance, 'get', 'dashboard').data
        self.assertEqual((dash['totals']['outstanding'], dash['totals']['payments'], dash['requests']['PAID']['count'],
                          dash['open_requests'], dash['recent_payments'][0]['tutor']['id']), ('100.00', 1, 1, [], tutor))

    def test_finance_is_never_sent_a_meet_link_or_whose_class_it_was(self):
        asked = self.reviewed()
        student = self.earnings().first().details['student_name']
        self.assertTrue(student)
        tutor = str(self.tutor.pk)
        reads = [('dashboard', ()), ('overview', ()), ('rates', ()), ('review', ()), ('tutor', (tutor,)), ('tutor-entries', (tutor,)),
                 ('payment-requests', ()), ('payment-request', (str(asked.pk),)), ('tutor-bank-details', (tutor,))]
        self.make(-timedelta(hours=3), started=True)  # notes due: a class not counted yet
        for name, args in reads:
            with self.subTest(read=name):
                body = json.dumps(self.call(self.finance, 'get', name, *args).json())
                for hidden in ('meet.google.com', 'meet_link', 'student_name', 'student_id', 'lead_id', student):
                    self.assertNotIn(hidden, body)
        entry = self.call(self.finance, 'get', 'tutor-entries', tutor).data['results'][0]
        self.assertEqual((entry['amount'], entry['rate'], 'completed_at' in entry['details']), ('600.00', '400.00', True))
        self.assertEqual(self.call(self.finance, 'get', 'tutor', tutor).data['not_counted'][0]['reason'], 'NOTES_DUE')
        # An administrator still reads them.
        self.assertIn(student, json.dumps(self.call(self.admin, 'get', 'tutor-entries', tutor).json()))

    def test_a_tutor_is_told_nothing_of_requests_or_bank_details(self):
        payment_requests.record(self.finance, self.reviewed().pk, payment(amount='500'))
        bank_details.update(self.finance, self.tutor, {**BANK, 'seen': None})
        body = json.dumps(self.call(self.tutor, 'get', 'me').json())
        for hidden in ('payment_request', 'finance_01', 'Fathima', 'FDRL0001234', '00123456789012', 'recorded_by'):
            self.assertNotIn(hidden, body)

    def test_the_list_filters_searches_and_pages(self):
        self.completed(timedelta(days=1), tutor=self.other_tutor)
        ledger.reconcile()
        first, second = self.ask(amount='100'), self.ask(tutor=self.other_tutor, amount='100')
        payment_requests.start_review(self.finance, second.pk, {})

        def ids(**params):
            return [row['id'] for row in self.call(self.finance, 'get', 'payment-requests', params=params).data['results']]
        self.assertEqual(ids(status='open'), [str(first.pk), str(second.pk)])
        self.assertEqual(ids(), [str(second.pk), str(first.pk)])
        self.assertEqual(ids(status='under_review'), [str(second.pk)])
        self.assertEqual(ids(status='paid'), [])
        self.assertEqual(ids(search=self.tutor.tutor_code), [str(first.pk)])
        self.assertEqual(ids(page='2', page_size='1'), [str(first.pk)])
        self.assertEqual(self.call(self.finance, 'get', 'payment-requests', params={'status': 'nope'}).status_code, 400)
        totals = self.call(self.finance, 'get', 'payment-requests').data['totals']
        self.assertEqual((totals['PENDING_FINANCE']['count'], totals['UNDER_REVIEW']['count']), (1, 1))

    def test_a_list_costs_the_same_however_long_it_is(self):
        self.ask(amount='100')
        with CaptureQueriesContext(connection) as one:
            self.call(self.finance, 'get', 'payment-requests')
        self.completed(timedelta(days=1), tutor=self.other_tutor)
        ledger.reconcile()
        self.ask(tutor=self.other_tutor, amount='100')
        with CaptureQueriesContext(connection) as two:
            self.call(self.finance, 'get', 'payment-requests')
        self.assertEqual(len(one), len(two))

    def test_reading_writes_nothing(self):
        asked = self.reviewed()
        tutor = str(self.tutor.pk)
        for name, args in (('dashboard', ()), ('payment-requests', ()), ('payment-request', (str(asked.pk),)), ('tutor-bank-details', (tutor,))):
            with self.subTest(read=name), CaptureQueriesContext(connection) as captured:
                self.assertEqual(self.call(self.finance, 'get', name, *args).status_code, 200)
            self.assertEqual([q['sql'] for q in captured.captured_queries
                              if q['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE'))], [])


class ConcurrentRequestTests(TransactionTestCase):
    """Two people at once, on real connections."""

    def setUp(self):
        make = User.objects.create_user
        self.tutor = make(username='race_t', email='race_t@hub.test', password='pw', full_name='Race Tutor', role='TUTOR')
        self.admins = [make(username=f'race_a{i}', email=f'race_a{i}@hub.test', password='pw', role='ADMIN') for i in range(2)]
        self.finance = [make(username=f'race_f{i}', email=f'race_f{i}@hub.test', password='pw', role='FINANCE') for i in range(2)]
        parent = make(username='race_p', email='race_p@learn.test', password='pw', role='STUDENT')
        student = Student.objects.create(profile=parent, student_code='EDPRACE1', full_name='Race Student', tutor=self.tutor,
                                         total_class_quota=10, status=StatusChoices.ACTIVATED)
        now = timezone.now().replace(microsecond=0)
        TutorEarningsActivation.objects.update_or_create(id=1, defaults={'activated_at': now - timedelta(days=10)})
        start = now - timedelta(days=1)
        end = start + timedelta(hours=1)
        Session.objects.create(student=student, tutor=self.tutor, title='Race', start_time=start, end_time=end,
                               status=SessionStatusChoices.ATTENDED, started_at=start, started_by=self.tutor, completed_at=end,
                               completed_by=self.tutor, notes_link='https://example.com/notes')
        rates.start_pricing(self.admins[0], {
            'global': {'DIAGNOSTIC': '300', 'DEMO': '300', 'SESSION': '600', 'DEMO_CONVERSION': '700'}, 'confirm': True})
        ledger.reconcile()
        self.assertEqual(payments.outstanding(self.tutor.pk), Decimal('600.00'))

    def at_once(self, *calls):
        barrier, outcomes = threading.Barrier(len(calls)), []

        def run(call):
            try:
                barrier.wait(timeout=10)
                call()
                outcomes.append('done')
            except EarningsError as exc:
                outcomes.append(exc.code)
            except Exception as exc:  # noqa: BLE001 - reported by the assertion
                outcomes.append(repr(exc))
            finally:
                connection.close()
        threads = [threading.Thread(target=run, args=(call,)) for call in calls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return sorted(outcomes)

    def test_two_administrators_ask_at_once(self):
        outcomes = self.at_once(*(lambda admin=admin: payment_requests.create(admin, self.tutor, ask()) for admin in self.admins))
        self.assertEqual(outcomes, sorted(['done', payment_requests.ALREADY_OPEN]))
        self.assertEqual(TutorPaymentRequest.objects.count(), 1)

    def test_two_reviewers_start_at_once(self):
        asked, _created = payment_requests.create(self.admins[0], self.tutor, ask())
        outcomes = self.at_once(*(lambda who=who: payment_requests.start_review(who, asked.pk, {}) for who in self.finance))
        self.assertEqual(outcomes, sorted(['done', payment_requests.REVIEWED_BY_ANOTHER]))

    def test_the_payment_is_recorded_once_from_two_tabs(self):
        asked, _created = payment_requests.create(self.admins[0], self.tutor, ask())
        payment_requests.start_review(self.finance[0], asked.pk, {})
        outcomes = self.at_once(*(lambda ref=ref: payment_requests.record(self.finance[0], asked.pk, payment(amount='500', reference=ref))
                                  for ref in ('UTR 1', 'UTR 2')))
        self.assertEqual(outcomes, sorted(['done', payment_requests.ALREADY_PAID]))
        self.assertEqual((TutorPayment.objects.count(), payments.outstanding(self.tutor.pk)), (1, Decimal('100.00')))

    def test_paid_and_cancelled_at_once_ends_as_one_of_them(self):
        asked, _created = payment_requests.create(self.admins[0], self.tutor, ask())
        payment_requests.start_review(self.finance[0], asked.pk, {})
        outcomes = self.at_once(lambda: payment_requests.record(self.finance[0], asked.pk, payment(amount='500')),
                                lambda: payment_requests.cancel(self.admins[0], asked.pk, {'reason': 'Changed my mind'}))
        asked.refresh_from_db()
        self.assertEqual(outcomes.count('done'), 1, outcomes)
        self.assertEqual(TutorPayment.objects.count(), 1 if asked.status == PaymentRequestStatus.PAID else 0)

    def test_a_direct_payment_and_a_request_never_ask_for_the_same_money(self):
        outcomes = self.at_once(lambda: payments.record_payment(self.admins[0], self.tutor, payment(amount='600')),
                                lambda: payment_requests.create(self.admins[1], self.tutor, ask(amount='600')))
        self.assertEqual(outcomes.count('done'), 1, outcomes)


class MigrationTests(TransactionTestCase):
    """earnings.0004 reverses and applies again while its tables are empty, and never drops what they hold."""

    BEFORE = [('earnings', '0003_demo_conversion')]

    def restore(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes('earnings'))

    def test_it_reverses_and_reapplies_while_nothing_uses_it(self):
        try:
            MigrationExecutor(connection).migrate(self.BEFORE)
            self.assertNotIn('tutor_payment_requests', connection.introspection.table_names())
        finally:
            self.restore()
        self.assertFalse(TutorPaymentRequest.objects.exists())

    def test_it_refuses_to_reverse_once_it_holds_history(self):
        admin = User.objects.create_user(username='mig_admin', email='mig_admin@hub.test', password='pw', role='ADMIN')
        tutor = User.objects.create_user(username='mig_tutor', email='mig_tutor@hub.test', password='pw', role='TUTOR')
        bank_details.update(admin, tutor, {**BANK, 'seen': None})
        try:
            with self.assertRaises(DatabaseError):
                MigrationExecutor(connection).migrate(self.BEFORE)
        finally:
            self.restore()
        self.assertEqual(TutorBankDetailsChange.objects.get().actor, admin)
