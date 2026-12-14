"""End-to-end booking communication with Celery tasks and a fake Meta sender."""
from dataclasses import replace
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from bookings.booking_service import cancel_booking, reschedule_booking
from bookings.models import CancelReason, RescheduleReason
from bookings.scheduling import indian_today
from bookings.tests_booking import MORNING, NOW

from . import planner, sending, tasks
from .models import (
    LATE_RESULT_PREFIX,
    NO_OUTCOME,
    OUTCOME_UNKNOWN,
    AttemptOutcome,
    Message,
    MessageAttempt,
    MessageCancelReason,
    MessageStatus,
    MessageStatusEvent,
    Step,
    TaskResolution,
    TaskStatus,
)
from .providers import PROVIDERS
from .providers.base import SendResult
from .safety import SendBlock
from .sending import SendOutcome
from .tests_planning import CommunicationTestCase
from .tests_providers import CLOSED, FakeProvider
from .tests_sending import RETRYABLE, SENDING

SENDING_THROUGH_META = {**SENDING, 'COMMUNICATIONS_WHATSAPP_PROVIDER': 'meta'}


def accept(wamid):
    return SendResult(accepted=True, status=MessageStatus.SENT, provider_message_id=wamid)


class FakeMeta(FakeProvider):
    name = 'meta'


@override_settings(**SENDING_THROUGH_META)
class IntegrationTestCase(CommunicationTestCase):
    def setUp(self):
        super().setUp()
        FakeMeta.reset()
        patcher = mock.patch.dict(PROVIDERS, {'meta': FakeMeta})
        patcher.start()
        self.addCleanup(patcher.stop)

    def live_booking(self, offset=2):
        """A booking still to come by the real clock, which the Celery jobs run on."""
        return self.book(day=indian_today() + timedelta(days=offset), now=timezone.now())

    @staticmethod
    def dispatch():
        return tasks.dispatch_messages.apply().get()

    @staticmethod
    def ack(booking):
        return booking.communication_messages.select_related('task').filter(template__step=Step.ACKNOWLEDGEMENT).first()


class HappyPathTests(IntegrationTestCase):
    def test_a_booking_is_sent_on_acceptance(self):
        booking = self.live_booking()
        self.assertEqual(booking.communication_tasks.count(), 5)
        self.assertEqual(self.ack(booking).status, MessageStatus.PENDING)
        FakeMeta.reset(accept('wamid.HAPPY'))

        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.SENT: 1})
        ack = self.ack(booking)
        self.assertEqual((ack.status, ack.task.status, ack.task.resolution),
                         (MessageStatus.SENT, TaskStatus.DONE, TaskResolution.SENT))
        outgoing, _timeout = FakeMeta.outbox[0]
        self.assertNotIn('**', outgoing.text)
        self.assertEqual(outgoing.to, booking.lead.phone_key[1:])

        self.assertEqual(ack.provider_message_id, 'wamid.HAPPY')
        self.assertEqual(ack.sent_at, ack.attempts.get().finished_at)
        self.assertFalse(ack.status_events.exists())
        # Nothing more to send.
        self.assertEqual(self.dispatch()['outcomes'], {})

    @override_settings(**CLOSED)
    def test_with_the_shipped_settings_nothing_is_sent(self):
        booking = self.live_booking()
        summary = self.dispatch()
        # Not even picked up: nothing claimed, attempted or written.
        self.assertEqual((summary['held_back'], summary['outcomes']), (SendBlock.SENDING_DISABLED, {}))
        ack = self.ack(booking)
        self.assertEqual((ack.status, ack.claimed_at, ack.attempt_count, FakeMeta.outbox),
                         (MessageStatus.PENDING, None, 0, []))


class FailureTests(IntegrationTestCase):
    def test_a_temporary_failure_is_retried_by_the_dispatcher(self):
        booking = self.live_booking()
        FakeMeta.reset(RETRYABLE, accept('wamid.RETRY'))
        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.RETRYING: 1})
        retry_at = self.ack(booking).next_attempt_at
        self.assertEqual(self.dispatch()['outcomes'], {})  # not due yet
        self.assertEqual(tasks.run_dispatch(now=retry_at)['outcomes'], {SendOutcome.SENT: 1})
        ack = self.ack(booking)
        self.assertEqual((ack.status, ack.attempt_count, ack.task.resolution),
                         (MessageStatus.SENT, 2, TaskResolution.SENT))

    def test_a_permanent_failure_stays_failed(self):
        booking = self.live_booking()
        FakeMeta.reset(SendResult(accepted=False, error_code='131026', error_message='Not a WhatsApp user'))
        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.FAILED: 1})
        self.assertEqual(tasks.run_dispatch(now=timezone.now() + timedelta(hours=1))['outcomes'], {})
        ack = self.ack(booking)
        self.assertEqual((ack.status, ack.failure_code, ack.task.status), (MessageStatus.FAILED, '131026', TaskStatus.OPEN))

    def test_an_unknown_outcome_and_a_stuck_send_are_never_resent(self):
        timed_out, stuck = self.live_booking(), self.live_booking()
        FakeMeta.reset(TimeoutError('read timed out'))
        sending.send_message(self.ack(timed_out).pk)
        self.assertEqual(self.ack(timed_out).failure_code, OUTCOME_UNKNOWN)
        # A sender that stopped mid-call: its claim ages past 5 minutes.
        sending._claim(self.ack(stuck).pk, timezone.now())
        Message.objects.filter(pk=self.ack(stuck).pk).update(claimed_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(tasks.recover_stuck_sends.apply().get(), {'recovered': 1})
        self.assertEqual((self.ack(stuck).status, self.ack(stuck).failure_code), (MessageStatus.FAILED, OUTCOME_UNKNOWN))
        self.assertEqual(tasks.recover_stuck_sends.apply().get(), {'recovered': 0})
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertEqual(len(FakeMeta.outbox), 1)


class RescheduleTests(IntegrationTestCase):
    def move(self, booking, offset=3):
        return reschedule_booking(
            booking, indian_today() + timedelta(days=offset), MORNING,
            reason_code=RescheduleReason.PARENT_REQUEST, actor=self.admin, now=timezone.now(),
        ).booking

    def legacy_delivery_failure(self, booking):
        ack = self.ack(booking)
        Message.objects.filter(pk=ack.pk).update(
            status=MessageStatus.FAILED, failed_at=timezone.now(), failure_code='131026',
        )
        self.archive(booking, MessageStatus.FAILED)

    def archive(self, booking, status):
        ack = self.ack(booking)
        MessageStatusEvent.objects.create(message=ack, provider=ack.provider, status=status,
                                          dedupe_key=f'{ack.pk}:{status}')

    def test_meta_acceptance_suppresses_a_replacement_even_without_a_callback(self):
        old = self.live_booking()
        FakeMeta.reset(accept('wamid.OLD'))
        self.dispatch()
        new = self.move(old)
        self.assertEqual(new.communication_tasks.get(step=Step.ACKNOWLEDGEMENT).resolution,
                         TaskResolution.ALREADY_ACKNOWLEDGED)
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertIsNone(self.ack(new))
        self.assertEqual(len(FakeMeta.outbox), 1)

    def test_a_historical_delivery_failure_before_rescheduling_allows_a_replacement(self):
        old = self.live_booking()
        FakeMeta.reset(accept('wamid.OLD'), accept('wamid.NEW'))
        self.dispatch()
        self.legacy_delivery_failure(old)
        new = self.move(old)
        self.assertEqual(self.ack(new).status, MessageStatus.PENDING)
        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.SENT: 1})
        self.assertTrue(self.ack(old).is_delivery_failure)
        self.assertEqual(self.ack(new).provider_message_id, 'wamid.NEW')

    def test_a_previously_suppressed_replacement_is_restored_once_from_historical_evidence(self):
        old = self.live_booking()
        FakeMeta.reset(accept('wamid.OLD'), accept('wamid.NEW'))
        self.dispatch()
        new = self.move(old)
        self.assertIsNone(self.ack(new))
        self.legacy_delivery_failure(old)
        recovery = self.dispatch()
        self.assertEqual((recovery['outcomes'], recovery['refreshed']), ({}, 1))
        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.SENT: 1})
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertEqual(self.ack(new).provider_message_id, 'wamid.NEW')
        self.assertEqual(len(FakeMeta.outbox), 2)

    def test_a_suppressed_replacement_waits_if_an_earlier_outcome_is_unknown(self):
        first = self.live_booking()
        FakeMeta.reset(accept('wamid.OLD'))
        self.dispatch()
        second = self.move(first)
        # A historically inconsistent chain recorded another ambiguous send.
        first_ack = self.ack(first)
        second_task = second.communication_tasks.get(step=Step.ACKNOWLEDGEMENT)
        Message.objects.filter(pk=first_ack.pk).update(failed_at=timezone.now(), failure_code=OUTCOME_UNKNOWN, status=MessageStatus.FAILED)
        self.dispatch()
        second_task.refresh_from_db()
        self.assertEqual(second_task.status, TaskStatus.OPEN)
        self.assertEqual(self.ack(second).status, MessageStatus.WAITING)
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertEqual(len(FakeMeta.outbox), 1)


    def test_archived_delivery_or_read_blocks_restoration_even_after_failure(self):
        for status in (MessageStatus.DELIVERED, MessageStatus.READ):
            with self.subTest(receipt=status):
                old = self.live_booking()
                FakeMeta.reset(accept(f'wamid.{status}'))
                sending.send_message(self.ack(old).pk)
                new = self.move(old)
                self.legacy_delivery_failure(old)
                self.archive(old, status)
                result = self.dispatch()
                self.assertEqual((result['refreshed'], result['outcomes']), (0, {}))
                self.assertEqual(self.ack(old).status, MessageStatus.FAILED)
                self.assertEqual(set(self.ack(old).status_events.values_list('status', flat=True)),
                                 {MessageStatus.FAILED, status})
                self.assertIsNone(self.ack(new))
                self.assertEqual(len(FakeMeta.outbox), 1)

    def test_late_acceptance_settles_the_recovered_attempt_and_archived_failure_releases_replacement(self):
        old = self.live_booking()
        at = timezone.now()
        ack = self.ack(old)
        claim = sending._claim(ack.pk, at)
        new = self.move(old)
        self.assertEqual(sending.recover_stuck_sends(now=at + timedelta(minutes=6)), [ack.pk])
        self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
        outcome = sending._finish(claim, accept('wamid.LATE'), None, claim.claimed_at, at, at, None)
        self.assertEqual(outcome.outcome, SendOutcome.LATE)
        self.assertEqual(list(ack.attempts.values_list('outcome', flat=True)),
                         [AttemptOutcome.UNKNOWN, AttemptOutcome.ACCEPTED])
        skipped = self.ack(new)
        self.assertEqual((skipped.status, skipped.cancel_reason), (MessageStatus.CANCELLED, MessageCancelReason.NOT_NEEDED))
        self.legacy_delivery_failure(old)
        self.assertEqual(self.dispatch()['refreshed'], 1)
        self.assertEqual((self.ack(new).pk, self.ack(new).status), (skipped.pk, MessageStatus.PENDING))
        FakeMeta.reset(accept('wamid.REPLACEMENT'))
        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.SENT: 1})
        self.assertEqual(self.ack(old).provider_message_id, 'wamid.LATE')
        self.assertEqual(len(FakeMeta.outbox), 1)

    def test_late_definitive_refusal_releases_replacement_without_retrying_original(self):
        old = self.live_booking()
        at = timezone.now()
        claim = sending._claim(self.ack(old).pk, at)
        new = self.move(old)
        sending.recover_stuck_sends(now=at + timedelta(minutes=6))
        self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
        outcome = sending._finish(claim, RETRYABLE, None, claim.claimed_at, at, at, None)
        self.assertEqual(outcome.outcome, SendOutcome.LATE)
        self.assertEqual((self.ack(old).status, self.ack(old).next_attempt_at), (MessageStatus.FAILED, None))
        self.assertEqual(self.ack(new).status, MessageStatus.PENDING)
        FakeMeta.reset(accept('wamid.REPLACEMENT'))
        self.assertEqual(self.dispatch()['outcomes'], {SendOutcome.SENT: 1})
        self.assertEqual(len(FakeMeta.outbox), 1)

    def test_a_late_result_for_a_different_claim_does_not_settle_the_recovery(self):
        for result in (RETRYABLE, accept('wamid.UNRELATED')):
            with self.subTest(accepted=result.accepted):
                old = self.live_booking()
                at = timezone.now()
                ack = self.ack(old)
                claim = sending._claim(ack.pk, at)
                new = self.move(old)
                sending.recover_stuck_sends(now=at + timedelta(minutes=6))
                other = replace(claim, claimed_at=at - timedelta(minutes=1))
                self.assertEqual(sending._finish(other, result, None, other.claimed_at, at, at, None).outcome,
                                 SendOutcome.LATE)
                late = ack.attempts.get(number=2)
                self.assertFalse(late.error_message.startswith(LATE_RESULT_PREFIX))
                self.assertEqual(self.ack(old).failure_code, OUTCOME_UNKNOWN)
                self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
                self.assertEqual(self.dispatch()['outcomes'], {})
                self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
        self.assertEqual(FakeMeta.outbox, [])

    def test_a_legacy_late_marker_does_not_make_a_different_claim_match(self):
        old = self.live_booking()
        at = timezone.now()
        ack = self.ack(old)
        sending._claim(ack.pk, at)
        new = self.move(old)
        sending.recover_stuck_sends(now=at + timedelta(minutes=6))
        MessageAttempt.objects.create(
            message=ack, number=2, provider='meta', channel='WHATSAPP', started_at=at - timedelta(minutes=1),
            finished_at=at, outcome=AttemptOutcome.FAILED, error_code='131000', error_message=LATE_RESULT_PREFIX,
        )
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
        self.assertEqual(FakeMeta.outbox, [])

    def test_a_matched_refusal_does_not_release_an_overlapping_unresolved_claim(self):
        old = self.live_booking()
        at = timezone.now()
        ack = self.ack(old)
        claim = sending._claim(ack.pk, at)
        MessageAttempt.objects.create(
            message=ack, number=1, provider='meta', channel='WHATSAPP', started_at=at - timedelta(minutes=1),
            finished_at=at, outcome=AttemptOutcome.UNKNOWN, error_code=NO_OUTCOME,
        )
        new = self.move(old)
        sending.recover_stuck_sends(now=at + timedelta(minutes=6))
        outcome = sending._finish(claim, RETRYABLE, None, at + timedelta(milliseconds=30), at, at, None)
        self.assertEqual(outcome.outcome, SendOutcome.LATE)
        late = ack.attempts.get(number=3)
        self.assertTrue(late.error_message.startswith(LATE_RESULT_PREFIX))
        self.assertEqual(late.started_at, ack.attempts.get(number=2).started_at)
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
        self.assertEqual(FakeMeta.outbox, [])

    def test_timestamp_only_evidence_blocks_an_ancestor_and_a_restored_message(self):
        old = self.live_booking()
        ack = self.ack(old)
        at = timezone.now()
        Message.objects.filter(pk=ack.pk).update(
            status=MessageStatus.CANCELLED, cancel_reason=MessageCancelReason.EXPIRED, cancelled_at=at, sent_at=at,
        )
        new = self.move(old)
        self.assertEqual(self.ack(new).status, MessageStatus.WAITING)
        self.assertEqual(self.dispatch()['outcomes'], {})
        replacement = self.ack(new)
        Message.objects.filter(pk=ack.pk).update(sent_at=None)
        Message.objects.filter(pk=replacement.pk).update(
            status=MessageStatus.CANCELLED, cancel_reason=MessageCancelReason.NOT_NEEDED, cancelled_at=at, queued_at=at,
        )
        new.communication_tasks.filter(step=Step.ACKNOWLEDGEMENT).update(
            status=TaskStatus.DONE, resolution=TaskResolution.ALREADY_ACKNOWLEDGED, resolved_at=at,
        )
        self.assertEqual(self.dispatch()['outcomes'], {})
        self.assertEqual(self.ack(new).status, MessageStatus.CANCELLED)
        self.assertEqual(FakeMeta.outbox, [])

    def test_recovery_counts_accepted_chains_towards_its_limit_and_rotates(self):
        now = timezone.now()
        for index in range(3):
            old = self.live_booking()
            FakeMeta.reset(accept(f'wamid.BATCH{index}'))
            sending.send_message(self.ack(old).pk)
            self.move(old)
        with mock.patch.object(planner, 'earlier_acknowledgement', wraps=planner.earlier_acknowledgement) as check:
            for minute in range(3):
                self.assertEqual(planner.refresh_suppressed_acknowledgements(
                    now + timedelta(minutes=minute * 2), limit=1, time_budget=2,
                ), 0)
            self.assertEqual(len(check.call_args_list), 3)
            self.assertEqual(len({call.args[0].pk for call in check.call_args_list}), 3)


class CancellationTests(IntegrationTestCase):
    def test_cancelled_while_being_sent(self):
        accepted, refused = self.live_booking(), self.live_booking()

        def cancel_then(booking, result):
            def run(_outgoing):
                cancel_booking(booking, reason_code=CancelReason.PARENT_REQUEST, actor=self.admin, now=timezone.now())
                return result
            return run

        FakeMeta.reset(cancel_then(accepted, accept('wamid.TOOK')),
                       cancel_then(refused, SendResult(accepted=False, error_code='131000')))
        self.dispatch()
        took, closed = self.ack(accepted), self.ack(refused)
        # Sent is the truth once the provider took it; its step stays as the cancellation closed it.
        self.assertEqual((took.status, took.task.status), (MessageStatus.SENT, TaskStatus.CANCELLED))
        self.assertEqual((closed.status, closed.cancel_reason), (MessageStatus.CANCELLED, MessageCancelReason.BOOKING_CANCELLED))


class ExpiryTests(IntegrationTestCase):
    def test_expired_messages_and_missed_tasks(self):
        # Made at NOW, days ago by the real clock the expiry job runs on.
        retrying, unknown = self.book(), self.book()
        FakeMeta.reset(RETRYABLE)
        sending.send_message(self.ack(retrying).pk, now=NOW)
        Message.objects.filter(pk=self.ack(unknown).pk).update(status=MessageStatus.FAILED, failed_at=NOW,
                                                              failure_code=OUTCOME_UNKNOWN)
        result = tasks.close_expired_communications.apply().get()
        self.assertGreater(result['missed'], 0)
        self.assertEqual((self.ack(retrying).status, self.ack(retrying).cancel_reason),
                         (MessageStatus.CANCELLED, MessageCancelReason.EXPIRED))
        self.assertEqual(self.ack(unknown).failure_code, OUTCOME_UNKNOWN)
        self.assertEqual(tasks.close_expired_communications.apply().get(), {'missed': 0, 'expired': 0})
