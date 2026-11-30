"""
What parents write back (communications.inbound, the webhook's replies): kept once
however often Meta delivers a callback, matched to the message of ours it answers,
shown per booking, never acted on, never logged, removed after the retention period,
and read only by the people who read the messages themselves. Meta's calls are mocks;
nothing here reaches Meta.
"""
import json
import logging
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from bookings.tests_booking import NOW

from bookings.models import Lead

from . import inbound, tasks
from .models import CommunicationEvent, CommunicationTask, InboundMessage, Message, MessageStatus, Step
from .providers.meta_inbound import incoming_messages, log_template_updates
from .sending import send_message
from .tests_api import CommunicationApiTestCase
from .tests_meta import PHONE_NUMBER_ID, FlowTestCase, accepted
from .tests_webhooks import T1, sign, status


class InboundParsingTests(SimpleTestCase):
    @staticmethod
    def with_messages(*messages, field='messages'):
        return {'object': 'whatsapp_business_account', 'entry': [{'id': 'WABA-1', 'changes': [{'field': field, 'value': {
            'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': PHONE_NUMBER_ID},
            'contacts': [{'profile': {'name': 'Parent'}, 'wa_id': '971501234567'}], 'messages': list(messages),
        }}]}]}

    @staticmethod
    def text(body='Yes, confirmed', wamid='wamid.IN1', **extra):
        return {'from': '971501234567', 'id': wamid, 'timestamp': str(T1), 'type': 'text', 'text': {'body': body}, **extra}

    def test_a_text_reply(self):
        [message] = incoming_messages(self.with_messages(self.text(context={'from': '971500000000', 'id': 'wamid.OURS'})))
        self.assertEqual(
            (message.provider_message_id, message.sender_phone, message.message_type, message.text, message.in_reply_to),
            ('wamid.IN1', '+971501234567', 'text', 'Yes, confirmed', 'wamid.OURS'))
        self.assertEqual(int(message.sent_at.timestamp()), T1)

    def test_a_quick_reply_button_and_the_interactive_replies(self):
        button = {**self.text(wamid='wamid.B'), 'type': 'button', 'button': {'payload': 'Yes', 'text': 'Confirm'}}
        del button['text']
        reply = {**self.text(wamid='wamid.R'), 'type': 'interactive',
                 'interactive': {'type': 'button_reply', 'button_reply': {'id': 'c', 'title': 'Confirm'}}}
        del reply['text']
        row = {**self.text(wamid='wamid.L'), 'type': 'interactive',
               'interactive': {'type': 'list_reply', 'list_reply': {'id': 'r', 'title': '7 PM', 'description': 'd'}}}
        del row['text']
        texts = {m.provider_message_id: m.text for m in incoming_messages(self.with_messages(button, reply, row))}
        self.assertEqual(texts, {'wamid.B': 'Confirm', 'wamid.R': 'Confirm', 'wamid.L': '7 PM'})

    def test_a_message_without_text_is_kept_by_its_type(self):
        photo = {'from': '971501234567', 'id': 'wamid.P', 'timestamp': str(T1), 'type': 'image',
                 'image': {'id': 'media-1', 'mime_type': 'image/jpeg'}}
        [message] = incoming_messages(self.with_messages(photo))
        self.assertEqual((message.message_type, message.text), ('image', ''))

    def test_what_is_not_a_reply_is_skipped(self):
        reaction = {**self.text(wamid='wamid.X'), 'type': 'reaction', 'reaction': {'emoji': '👍'}}
        hidden = {k: v for k, v in self.text(wamid='wamid.Y').items() if k != 'from'}
        bad_number = {**self.text(wamid='wamid.Z'), 'from': '0501234567'}
        no_id = {k: v for k, v in self.text().items() if k != 'id'}
        found = incoming_messages(self.with_messages(reaction, hidden, bad_number, no_id, 'junk', None, self.text()))
        self.assertEqual([m.provider_message_id for m in found], ['wamid.IN1'])

    def test_other_changes_and_other_objects_have_no_replies(self):
        self.assertEqual(incoming_messages(self.with_messages(self.text(), field='message_template_status_update')), [])
        self.assertEqual(incoming_messages({'object': 'page', 'entry': []}), [])
        self.assertEqual(incoming_messages([]), [])
        self.assertEqual(incoming_messages({'object': 'whatsapp_business_account', 'entry': 'x'}), [])

    def test_only_what_was_written_to_our_number_is_kept(self):
        payload = self.with_messages(self.text())
        self.assertEqual(len(incoming_messages(payload, PHONE_NUMBER_ID)), 1)
        self.assertEqual(len(incoming_messages(payload)), 1)
        payload['entry'][0]['changes'][0]['value']['metadata']['phone_number_id'] = '555555555555555'
        self.assertEqual(incoming_messages(payload, PHONE_NUMBER_ID), [])

    def test_a_messages_value_that_is_not_a_list_is_skipped_not_raised(self):
        for odd in (5, 'x', {'a': 1}, None):
            with self.subTest(odd=odd):
                payload = self.with_messages()
                payload['entry'][0]['changes'][0]['value']['messages'] = odd
                self.assertEqual(incoming_messages(payload), [])

    def test_what_postgresql_cannot_hold_is_removed_from_a_reply(self):
        [message] = incoming_messages(self.with_messages(self.text('ye\x00s \ud800 ok')))
        self.assertEqual(message.text, 'yes  ok')
        message.text.encode('utf-8')

    def test_a_long_reply_is_cut_to_what_whatsapp_allows(self):
        [message] = incoming_messages(self.with_messages(self.text('x' * 5000)))
        self.assertEqual(len(message.text), 4096)

    def test_template_reviews_are_logged_without_changing_anything(self):
        payload = {'object': 'whatsapp_business_account', 'entry': [{'changes': [
            {'field': 'message_template_status_update', 'value': {
                'event': 'PAUSED', 'message_template_name': 'demo_confirmed', 'message_template_language': 'en',
                'reason': 'LOW_QUALITY'}},
            {'field': 'message_template_status_update', 'value': {
                'event': 'APPROVED', 'message_template_name': 'demo_acknowledgement', 'message_template_language': 'en',
                'reason': 'NONE'}},
        ]}]}
        with self.assertLogs('communications.providers.meta_inbound', 'INFO') as logs:
            self.assertEqual(log_template_updates(payload), 2)
        self.assertEqual([record.levelno for record in logs.records], [logging.WARNING, logging.INFO])
        self.assertIn('demo_confirmed', logs.output[0])
        self.assertIn('LOW_QUALITY', logs.output[0])
        self.assertNotIn('NONE', logs.output[1])
        self.assertEqual(log_template_updates({'object': 'x'}), 0)


class ParentReplyTests(FlowTestCase):
    @staticmethod
    def reply(body='Yes, we confirm', wamid='wamid.IN1', sender='971501234567', context=None):
        item = {'from': sender, 'id': wamid, 'timestamp': str(T1), 'type': 'text', 'text': {'body': body}}
        if context:
            item['context'] = {'from': '971500000000', 'id': context}
        return item

    @staticmethod
    def payload(*messages):
        return {'object': 'whatsapp_business_account', 'entry': [{'id': 'WABA-1', 'changes': [{'field': 'messages', 'value': {
            'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': PHONE_NUMBER_ID}, 'messages': list(messages),
        }}]}]}

    def sent_ack(self, booking, wamid='wamid.OURS'):
        self.program(accepted(wamid))
        send_message(self.ack(booking).pk, now=NOW)

    def parent(self):
        """A booking, and the digits of its lead's number: a sender the system knows."""
        booking = self.book()
        return booking, booking.lead.phone_key[1:]

    def test_a_reply_to_our_message_is_kept_against_it(self):
        booking = self.book()
        self.sent_ack(booking)
        booking.lead.phone_key = '+971501234567'
        booking.lead.save(update_fields=['phone_key'])
        res = self.post(self.payload(self.reply(context='wamid.OURS')))
        self.assertEqual((res.status_code, res.json()), (200, {'received': 0}))
        kept = InboundMessage.objects.get()
        self.assertEqual((kept.provider, kept.sender_phone, kept.text, kept.message_type),
                         ('meta', '+971501234567', 'Yes, we confirm', 'text'))
        self.assertEqual(kept.in_reply_to_id, self.ack(booking).pk)
        self.assertEqual(kept.sent_at.timestamp(), T1)

    def test_meta_delivering_a_reply_again_keeps_it_once(self):
        _booking, digits = self.parent()
        item = self.reply(sender=digits)
        for _delivery in range(3):
            self.assertEqual(self.post(self.payload(item)).status_code, 200)
        self.assertEqual(InboundMessage.objects.count(), 1)
        self.assertEqual(inbound.store('meta', incoming_messages(self.payload(item))[0]), inbound.InboundResult.DUPLICATE)

    def test_statuses_and_replies_in_one_callback_are_both_handled(self):
        booking = self.book()
        self.sent_ack(booking, 'wamid.BOTH')
        both = self.payload(self.reply(wamid='wamid.IN2', sender=booking.lead.phone_key[1:]))
        both['entry'][0]['changes'][0]['value']['statuses'] = [status('wamid.BOTH', 'sent', T1)]
        self.assertEqual(self.post(both).json(), {'received': 1})
        self.assertEqual((self.ack(booking).status, InboundMessage.objects.count()), (MessageStatus.SENT, 1))

    def test_one_reply_the_database_refuses_does_not_cost_the_rest_of_the_callback(self):
        from django.db import DataError

        real = inbound.store
        calls = []

        def store(provider, incoming, now=None):
            calls.append(incoming.provider_message_id)
            if incoming.provider_message_id == 'wamid.POISON':
                raise DataError('a string literal cannot contain NUL (0x00) characters')
            return real(provider, incoming, now)

        _booking, digits = self.parent()
        payload = self.payload(self.reply('first', 'wamid.A', digits), self.reply('poison', 'wamid.POISON', digits),
                               self.reply('third', 'wamid.C', digits))
        with mock.patch.object(inbound, 'store', side_effect=store), \
                self.assertLogs('communications.webhooks', 'WARNING') as logs:
            res = self.post(payload)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(list(InboundMessage.objects.order_by('provider_message_id').values_list('text', flat=True)),
                         ['first', 'third'])
        self.assertIn('DataError', logs.output[0])
        self.assertNotIn('poison', ' '.join(logs.output))

    def test_a_reply_with_a_nul_character_is_kept_cleaned_not_lost(self):
        _booking, digits = self.parent()
        self.assertEqual(self.post(self.payload(self.reply('a\x00b', sender=digits))).status_code, 200)
        self.assertEqual(InboundMessage.objects.get().text, 'ab')

    def test_a_reply_to_another_number_of_the_same_account_is_not_kept(self):
        _booking, digits = self.parent()
        payload = self.payload(self.reply(sender=digits))
        payload['entry'][0]['changes'][0]['value']['metadata']['phone_number_id'] = '555555555555555'
        self.assertEqual(self.post(payload).status_code, 200)
        self.assertEqual(InboundMessage.objects.count(), 0)

    def test_a_reply_needs_a_valid_signature_like_everything_else(self):
        _booking, digits = self.parent()
        res = self.post(self.payload(self.reply(sender=digits)), signature='sha256=' + '0' * 64)
        self.assertEqual(res.status_code, 403)
        self.assertEqual(InboundMessage.objects.count(), 0)

    def test_a_booking_shows_its_own_replies_and_its_parent_s_unmatched_ones(self):
        mine, other = self.book(), self.book()
        self.sent_ack(mine, 'wamid.MINE')
        self.sent_ack(other, 'wamid.OTHER')
        phone = mine.lead.phone_key
        digits = phone[1:]
        self.post(self.payload(
            self.reply('to mine', 'wamid.R1', digits, context='wamid.MINE'),
            self.reply('to the other', 'wamid.R2', other.lead.phone_key[1:], context='wamid.OTHER'),
            self.reply('free text from my parent', 'wamid.R3', digits),
            self.reply('a stranger', 'wamid.R4', '971599999999'),
        ))
        self.assertEqual([reply.text for reply in inbound.replies_for(mine)], ['to mine', 'free text from my parent'])
        self.assertEqual([reply.text for reply in inbound.replies_for(other)], ['to the other'])

    def test_replies_from_before_the_booking_belong_to_no_booking(self):
        booking = self.book()
        InboundMessage.objects.create(provider='meta', provider_message_id='old', sender_phone=booking.lead.phone_key,
                                      message_type='text', text='long ago', received_at=booking.created_at - timedelta(days=1))
        self.assertEqual(inbound.replies_for(booking), [])

    def test_replies_are_removed_after_the_retention_period(self):
        InboundMessage.objects.create(provider='meta', provider_message_id='old', sender_phone='+971501234567',
                                      message_type='text', text='old', received_at=NOW)
        self.assertEqual(inbound.purge(NOW + inbound.INBOUND_RETENTION - timedelta(days=1)), 0)
        self.assertEqual(inbound.purge(NOW + inbound.INBOUND_RETENTION + timedelta(days=1)), 1)

    def test_a_reply_is_never_acted_on(self):
        booking = self.book()
        self.post(self.payload(self.reply('NO, cancel it', sender=booking.lead.phone_key[1:])))
        booking.refresh_from_db()
        self.assertEqual((booking.status, booking.parent_confirmation), ('BOOKED', 'AWAITING'))

    def test_the_reply_template_review_and_other_noise_in_a_signed_callback_is_accepted(self):
        noise = {'object': 'whatsapp_business_account', 'entry': [{'changes': [
            {'field': 'message_template_status_update', 'value': {'event': 'APPROVED', 'message_template_name': 'x'}},
            {'field': 'account_update', 'value': {}},
        ]}]}
        with self.assertLogs('communications.providers.meta_inbound', 'INFO'):
            self.assertEqual(self.post(noise).status_code, 200)

    def test_what_a_parent_wrote_is_not_in_the_logs(self):
        _booking, digits = self.parent()
        with self.assertLogs('communications', 'INFO') as logs:
            self.post(self.payload(self.reply('my secret answer', sender=digits)))
            self.post(self.payload(self.reply('a stranger\'s secret', 'wamid.S', sender='971588888888')))
        joined = ' '.join(logs.output)
        for secret in ('my secret answer', "a stranger's secret", digits, '971588888888'):
            self.assertNotIn(secret, joined)


UNKNOWN = '971588888888'  # nobody's lead


class KeptOrIgnoredTests(FlowTestCase):
    """
    Which messages to the business number are kept: one that answers a message of ours (linked to it), or one
    from a lead's number; every other is ignored -- no row -- and the callback is still answered 200.
    """
    reply = staticmethod(ParentReplyTests.reply)
    payload = staticmethod(ParentReplyTests.payload)
    sent_ack = ParentReplyTests.sent_ack
    parent = ParentReplyTests.parent

    def test_an_unknown_sender_with_no_reply_context_is_ignored_completely(self):
        self.parent()  # leads exist -- just not this number
        with self.assertLogs('communications.webhooks', 'INFO') as logs:
            res = self.post(self.payload(self.reply('hello? who is this', sender=UNKNOWN)))
        self.assertEqual((res.status_code, res.json()), (200, {'received': 0}))
        self.assertEqual(InboundMessage.objects.count(), 0)
        self.assertIn('IGNORED', ' '.join(logs.output))

    def test_a_message_from_an_existing_lead_with_no_reply_context_is_stored(self):
        booking, digits = self.parent()
        res = self.post(self.payload(self.reply('Can we do 7pm?', sender=digits)))
        self.assertEqual(res.status_code, 200)
        kept = InboundMessage.objects.get()
        self.assertEqual((kept.text, kept.sender_phone, kept.in_reply_to_id), ('Can we do 7pm?', f'+{digits}', None))
        self.assertEqual([reply.text for reply in inbound.replies_for(booking)], ['Can we do 7pm?'])

    def test_an_unknown_sender_answering_one_of_our_messages_is_stored_and_linked_to_its_one_booking(self):
        booking = self.book()
        self.sent_ack(booking, 'wamid.ASKED')
        self.assertEqual(self.post(self.payload(
            self.reply('the mother here, from my other phone', sender=UNKNOWN, context='wamid.ASKED'))).status_code, 200)
        kept = InboundMessage.objects.get()
        ack = self.ack(booking)
        self.assertEqual((kept.sender_phone, kept.in_reply_to_id), (f'+{UNKNOWN}', ack.pk))
        # A message belongs to exactly one booking (a database rule), so what answers it is never ambiguous.
        self.assertEqual([ack.demo_booking_id is not None, ack.diagnostic_booking_id is not None].count(True), 1)
        self.assertEqual([reply.text for reply in inbound.replies_for(booking)], ['the mother here, from my other phone'])

    def test_a_repeat_delivery_is_stored_once_whichever_way_it_qualified_and_an_ignored_one_stays_ignored(self):
        booking, digits = self.parent()
        self.sent_ack(booking, 'wamid.ASKED')
        items = {
            'a lead\'s number': self.reply('from the lead', 'wamid.D1', digits),
            'an unknown number answering us': self.reply('from elsewhere', 'wamid.D2', UNKNOWN, context='wamid.ASKED'),
            'an unknown number answering nothing': self.reply('who', 'wamid.D3', UNKNOWN),
        }
        for name, item in items.items():
            for _delivery in range(3):
                self.assertEqual(self.post(self.payload(item)).status_code, 200, name)
        kept = {row.provider_message_id for row in InboundMessage.objects.all()}
        self.assertEqual(kept, {'wamid.D1', 'wamid.D2'})
        self.assertEqual(InboundMessage.objects.count(), 2)

    def test_a_forged_unsigned_or_tampered_callback_stores_nothing_whoever_it_claims_to_be_from(self):
        booking, digits = self.parent()
        self.sent_ack(booking, 'wamid.ASKED')
        body = self.payload(self.reply('from the lead', 'wamid.F1', digits),
                            self.reply('answering us', 'wamid.F2', UNKNOWN, context='wamid.ASKED'),
                            self.reply('answering nothing', 'wamid.F3', UNKNOWN))
        for name, signature in {'wrong signature': 'sha256=' + '0' * 64, 'empty': 'sha256=', 'wrong scheme': 'md5=abc',
                                'no header at all': False}.items():
            with self.subTest(name):
                res = self.post(body, signature=signature)
                self.assertEqual(res.status_code, 403)
        # A valid signature of a different body does not vouch for this one.
        original = json.dumps(self.payload(self.reply('harmless', 'wamid.F9', digits))).encode()
        tampered = json.dumps(body).encode()
        self.assertEqual(self.post(None, signature=sign(original), raw=tampered).status_code, 403)
        self.assertEqual(InboundMessage.objects.count(), 0)

    def test_ignoring_a_message_never_fails_the_callback_nor_costs_the_others(self):
        booking, digits = self.parent()
        self.sent_ack(booking, 'wamid.BOTH')
        mixed = self.payload(self.reply('who is this', 'wamid.U1', UNKNOWN), self.reply('hi', 'wamid.K1', digits),
                             'junk', None, self.reply('also unknown', 'wamid.U2', '971577777777'))
        mixed['entry'][0]['changes'][0]['value']['statuses'] = [status('wamid.BOTH', 'sent', T1)]
        res = self.post(mixed)
        # 200: Meta is told it arrived, so it is never sent again for the sake of what was ignored.
        self.assertEqual((res.status_code, res.json()), (200, {'received': 1}))
        self.assertEqual(self.ack(booking).status, MessageStatus.SENT)
        self.assertEqual(list(InboundMessage.objects.values_list('provider_message_id', flat=True)), ['wamid.K1'])
        # A callback of nothing but ignorable messages is acknowledged just the same.
        only_strangers = self.payload(self.reply('x', 'wamid.U3', UNKNOWN), self.reply('y', 'wamid.U4', '971566666666'))
        res = self.post(only_strangers)
        self.assertEqual((res.status_code, res.json()), (200, {'received': 0}))

    def test_a_reply_is_linked_only_to_the_message_it_names(self):
        a, a_digits = self.parent()
        b, b_digits = self.parent()
        self.sent_ack(a, 'wamid.A')
        self.sent_ack(b, 'wamid.B')
        # A message of ours under another provider's name must not be mistaken for a Meta one.
        foreign = a.communication_messages.get(template__step=Step.PARENT_CONFIRMATION)
        Message.objects.filter(pk=foreign.pk).update(provider='twilio', provider_message_id='wamid.FOREIGN')
        self.post(self.payload(
            self.reply('B\'s parent quotes A\'s message', 'wamid.R1', b_digits, context='wamid.A'),
            self.reply('names nothing of ours', 'wamid.R2', b_digits, context='wamid.NOPE'),
            self.reply('names another provider\'s message', 'wamid.R3', b_digits, context='wamid.FOREIGN'),
        ))
        rows = {row.provider_message_id: row for row in InboundMessage.objects.all()}
        self.assertEqual(rows['wamid.R1'].in_reply_to_id, self.ack(a).pk)
        self.assertIsNone(rows['wamid.R2'].in_reply_to_id)
        self.assertIsNone(rows['wamid.R3'].in_reply_to_id)
        # What answers A's message shows on A -- never on B, whose number sent it -- and B keeps only its own.
        self.assertEqual([r.text for r in inbound.replies_for(a)], ["B's parent quotes A's message"])
        self.assertEqual([r.text for r in inbound.replies_for(b)],
                         ['names nothing of ours', "names another provider's message"])

    def test_the_nightly_job_removes_replies_older_than_180_days_and_only_those(self):
        booking, digits = self.parent()
        self.sent_ack(booking, 'wamid.ASKED')
        ack, now = self.ack(booking), timezone.now()
        make = lambda wamid, days, **extra: InboundMessage.objects.create(  # noqa: E731
            provider='meta', provider_message_id=wamid, sender_phone=f'+{digits}', message_type='text', text=wamid,
            received_at=now - timedelta(days=days), **extra)
        make('too-old', 181)
        make('too-old-and-linked', 200, in_reply_to=ack)
        make('recent', 179)
        make('today', 0)
        result = tasks.purge_communication_events.apply().get()
        self.assertEqual(result['replies_purged'], 2)
        self.assertEqual(set(InboundMessage.objects.values_list('provider_message_id', flat=True)), {'recent', 'today'})

    def test_no_reply_confirms_or_cancels_anything(self):
        booking, digits = self.parent()
        self.sent_ack(booking, 'wamid.ASKED')

        def state():
            booking.refresh_from_db()
            return (booking.status, booking.parent_confirmation, booking.parent_confirmation_at,
                    sorted(CommunicationTask.objects.filter(**self.field(booking)).values_list('step', 'status', 'resolution')),
                    sorted(Message.objects.filter(**self.field(booking)).values_list('template_id', 'status')),
                    CommunicationEvent.objects.count())

        before = state()
        self.post(self.payload(
            self.reply('YES I CONFIRM', 'wamid.Y', digits, context='wamid.ASKED'),
            self.reply('NO please cancel the demo', 'wamid.N', digits),
            self.reply('cancel', 'wamid.C', UNKNOWN, context='wamid.ASKED'),
        ))
        self.assertEqual(InboundMessage.objects.count(), 3)
        self.assertEqual(state(), before)
        self.assertEqual((booking.status, booking.parent_confirmation), ('BOOKED', 'AWAITING'))

    @staticmethod
    def field(booking):
        from .planner import booking_field

        return booking_field(booking)

    def test_the_decision_costs_at_most_two_reads_and_an_ignored_message_writes_nothing(self):
        booking, digits = self.parent()
        self.sent_ack(booking, 'wamid.ASKED')
        leads = Lead._meta.db_table

        def run(item):
            incoming = incoming_messages(self.payload(item), PHONE_NUMBER_ID)[0]
            with CaptureQueriesContext(connection) as captured:
                result = inbound.store('meta', incoming)
            sql = [query['sql'] for query in captured.captured_queries]
            return result, [q for q in sql if q.lstrip().upper().startswith('SELECT')], [q for q in sql if 'INSERT' in q.upper()]

        result, selects, inserts = run(self.reply('x', 'wamid.Q1', UNKNOWN))
        self.assertEqual((result, len(selects), inserts), (inbound.InboundResult.IGNORED, 1, []))
        self.assertIn(leads, selects[0])
        result, selects, inserts = run(self.reply('x', 'wamid.Q2', UNKNOWN, context='wamid.ASKED'))
        self.assertEqual((result, len(selects), len(inserts)), (inbound.InboundResult.STORED, 1, 1))
        self.assertNotIn(leads, selects[0])      # it answered one of ours: no need to look for a lead
        result, selects, inserts = run(self.reply('x', 'wamid.Q3', digits))
        self.assertEqual((result, len(selects), len(inserts)), (inbound.InboundResult.STORED, 1, 1))
        self.assertIn(leads, selects[0])         # no reply context: no look for a message at all
        result, selects, _inserts = run(self.reply('x', 'wamid.Q3', digits))
        self.assertEqual((result, len(selects)), (inbound.InboundResult.DUPLICATE, 1))


class ReplyVisibilityTests(CommunicationApiTestCase):
    """What a parent wrote is read by the people who read the messages themselves, and nobody else."""

    def test_the_lead_s_bde_and_the_admin_read_the_replies_and_no_one_else(self):
        booking = self.live()
        answered = booking.communication_messages.get(template__step=Step.ACKNOWLEDGEMENT)
        Message.objects.filter(pk=answered.pk).update(provider='meta', provider_message_id='wamid.ASKED')
        InboundMessage.objects.create(provider='meta', provider_message_id='wamid.R1', sender_phone=booking.lead.phone_key,
                                      message_type='text', text='Yes, confirmed', sent_at=timezone.now(),
                                      in_reply_to=Message.objects.get(pk=answered.pk))
        InboundMessage.objects.create(provider='meta', provider_message_id='wamid.R2', sender_phone=booking.lead.phone_key,
                                      message_type='image', text='')
        for user in (self.bde, self.admin):
            with self.subTest(user=user.username):
                replies = self.ok(user, booking)['replies']
                self.assertEqual([(reply['message_type'], reply['text']) for reply in replies],
                                 [('text', 'Yes, confirmed'), ('image', '')])
                self.assertEqual(replies[0]['in_reply_to'], {'id': str(answered.pk), 'step': 'ACKNOWLEDGEMENT',
                                                              'step_label': 'Initial acknowledgement'})
                self.assertIsNone(replies[1]['in_reply_to'])
                self.assertEqual(set(replies[0]), {'id', 'message_type', 'text', 'sent_at', 'received_at', 'in_reply_to'})
                # Never the parent's number: the booking already names it for those allowed to see it.
                self.assertNotIn(booking.lead.phone_key, str(replies))
        # Another BDE's lead, or a tutor: no booking communication at all, so no replies.
        self.assertEqual(self.read(self.other_bde, booking).status_code, 404)
        self.assertIn(self.read(self.tutor, booking).status_code, (403, 404))

    def test_a_booking_with_no_reply_has_an_empty_list(self):
        self.assertEqual(self.ok(self.admin, self.live())['replies'], [])
