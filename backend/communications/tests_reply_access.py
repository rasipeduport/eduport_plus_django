"""
Who can read what a parent wrote back (communications.inbound, the overview's
``replies``): checked for every role, a superuser of each role and an
anonymous caller, on both endpoints that return a booking's communication --
GET /api/communications/bookings/<type>/<id>/ and the answer of POST
…/parent-confirmation/. The same people who read the messages themselves, and
nobody else:

* the Admin (accounts.view_all_communications) and any superuser (who holds every
  permission) -- every booking's;
* a BDE (accounts.view_own_lead_communications) -- only the leads they own;
* mentors, tutors, Sales TLs, students and anonymous callers -- nothing.

A reply carries a marker text; for every caller who may not see it, the marker
must appear nowhere in the answer, whatever its status.
"""
from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import RoleChoices
from bookings.models import ParentConfirmation
from bookings.scheduling import indian_today
from bookings.tests_booking import EVENING, MORNING, account

from .models import InboundMessage, Message
from .tests_api import CommunicationApiTestCase

MARKER = 'REPLY-MARKER-0f7c2a'
# A slot holds three bookings: spread them over days and times.
SEATS = 3


class ReplyAccessTests(CommunicationApiTestCase):
    def setUp(self):
        super().setUp()
        self.sales_tl = account('sales_tl_x', role=RoleChoices.SALES_TL)
        self.mentor = account('mentor_x', role=RoleChoices.MENTOR)
        self.student = account('student_x', role=RoleChoices.STUDENT)
        self.superusers = {
            role: account(f'super_{role.lower()}', role=role, is_superuser=True) for role in RoleChoices.values
        }
        self.made = 0

    def booking(self, owned=True):
        slot = self.made // SEATS
        self.made += 1
        return self.book(owned=owned, day=indian_today() + timedelta(days=1 + slot // 2),
                         at=MORNING if slot % 2 else EVENING, now=timezone.now())

    def booking_with_reply(self, owned=True):
        booking = self.booking(owned)
        InboundMessage.objects.create(
            provider='meta', provider_message_id=f'wamid.{booking.pk}', sender_phone=booking.lead.phone_key,
            message_type='text', text=MARKER, received_at=timezone.now())
        return booking

    def get(self, user, booking):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client.get(f'/api/communications/bookings/demo/{booking.pk}/')

    def confirm(self, user, booking):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client.post(f'/api/communications/bookings/demo/{booking.pk}/parent-confirmation/',
                           {'outcome': ParentConfirmation.CONFIRMED}, format='json')

    def assert_sees(self, response, who):
        self.assertEqual(response.status_code, 200, f'{who}: {response.content[:200]}')
        replies = response.json()['replies']
        self.assertEqual([reply['text'] for reply in replies], [MARKER], who)

    def assert_blind(self, response, who):
        self.assertIn(response.status_code, (401, 403, 404), f'{who}: {response.status_code}')
        self.assertNotIn(MARKER.encode(), response.content, f'{who} was shown a reply')
        self.assertNotIn(b'replies', response.content, f'{who} was shown the replies key')

    # ------------------------------------------------------------ who may read

    def test_the_admin_every_superuser_and_the_owning_bde_read_the_replies(self):
        readers = {'admin': self.admin, 'owning BDE': self.bde,
                   **{f'superuser ({role})': user for role, user in self.superusers.items()}}
        for who, user in readers.items():
            with self.subTest(who=who):
                self.assert_sees(self.get(user, self.booking_with_reply()), who)

    def test_the_admin_every_superuser_and_the_owning_bde_get_them_with_the_answer_to_a_confirmation_too(self):
        for who, user in {'admin': self.admin, 'owning BDE': self.bde, 'superuser (BDE)': self.superusers['BDE']}.items():
            with self.subTest(who=who):
                response = self.confirm(user, self.booking_with_reply())
                self.assert_sees(response, who)

    # --------------------------------------------------------- who may not read

    def test_nobody_else_is_shown_a_reply_by_the_overview(self):
        booking = self.booking_with_reply()
        outsiders = {
            'another BDE': self.other_bde, 'mentor': self.mentor, 'tutor': self.tutor,
            'Sales TL': self.sales_tl, 'student': self.student, 'anonymous': None,
        }
        for who, user in outsiders.items():
            with self.subTest(who=who):
                self.assert_blind(self.get(user, booking), who)

    def test_nobody_else_is_shown_a_reply_by_the_answer_to_a_confirmation(self):
        outsiders = {
            'another BDE': self.other_bde, 'mentor': self.mentor, 'tutor': self.tutor,
            'Sales TL': self.sales_tl, 'student': self.student, 'anonymous': None,
        }
        for who, user in outsiders.items():
            with self.subTest(who=who):
                booking = self.booking_with_reply()
                self.assert_blind(self.confirm(user, booking), who)
                booking.refresh_from_db()
                self.assertEqual(booking.parent_confirmation, ParentConfirmation.AWAITING, f'{who} changed the booking')

    def test_a_bde_never_reads_the_replies_of_a_lead_they_do_not_own(self):
        booking = self.booking_with_reply(owned=False)  # no BDE at all: nobody's but the Admin's
        for who, user in {'BDE with another lead': self.bde, 'other BDE': self.other_bde}.items():
            with self.subTest(who=who):
                self.assert_blind(self.get(user, booking), who)
        self.assert_sees(self.get(self.admin, booking), 'admin')

    def test_a_reply_from_an_unknown_number_to_one_of_our_messages_is_read_only_by_that_booking_s_people(self):
        booking = self.booking()
        ack = booking.communication_messages.first()
        Message.objects.filter(pk=ack.pk).update(provider='meta', provider_message_id='wamid.ASKED')
        InboundMessage.objects.create(
            provider='meta', provider_message_id='wamid.UNKNOWN1', sender_phone='+971588888888', message_type='text',
            text=MARKER, received_at=timezone.now(), in_reply_to=Message.objects.get(pk=ack.pk))
        for who, user in {'admin': self.admin, 'owning BDE': self.bde}.items():
            self.assert_sees(self.get(user, booking), who)
        for who, user in {'another BDE': self.other_bde, 'mentor': self.mentor, 'tutor': self.tutor,
                          'Sales TL': self.sales_tl, 'student': self.student, 'anonymous': None}.items():
            self.assert_blind(self.get(user, booking), who)

    def test_a_lead_s_bde_loses_the_replies_when_the_lead_moves_to_another_bde(self):
        booking = self.booking_with_reply()
        self.assert_sees(self.get(self.bde, booking), 'owning BDE')
        booking.lead.owner_bde = self.other_bde
        booking.lead.save(update_fields=['owner_bde'])
        self.assert_blind(self.get(self.bde, booking), 'previous BDE')
        self.assert_sees(self.get(self.other_bde, booking), 'new owning BDE')

    # -------------------------------------------------------------- what is shown

    def test_a_reply_never_carries_the_parent_s_number_or_another_booking_s_reply(self):
        mine, other = self.booking_with_reply(), self.booking_with_reply()
        body = self.get(self.admin, mine).content.decode()
        self.assertEqual(body.count(MARKER), 1, 'only this booking\'s own reply')
        for reply in self.get(self.admin, mine).json()['replies']:
            self.assertNotIn('sender_phone', reply)
        self.assertNotIn(other.lead.phone_key, str(self.get(self.admin, mine).json()['replies']))

    def test_the_only_new_key_is_replies_and_the_reply_fields_are_fixed(self):
        data = self.get(self.admin, self.booking_with_reply()).json()
        self.assertIn('replies', data)
        self.assertEqual(set(data['replies'][0]),
                         {'id', 'message_type', 'text', 'sent_at', 'received_at', 'in_reply_to'})
