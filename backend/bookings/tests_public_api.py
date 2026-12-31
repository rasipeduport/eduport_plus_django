"""
The public booking API (DEVT-5935): service-key authentication, the calendar
and booking contracts, the error codes and the rate limits.
"""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from .booking_service import BookingBusy
from .models import BookingSlot, BookingStatus, BookingType, DemoBooking, Lead, ReferralStatus
from .public_serializers import MOBILE_DIGITS, BookingRequestSerializer
from .scheduling import booking_window
from .tests_booking import account, booking_count, get_booking, link, schedule
from .throttles import BookingCreateThrottle

KEY = 'k' * 40
OTHER_KEY = 'o' * 40
CALENDAR = '/api/public/booking-calendar/{}/'
BOOK = '/api/public/bookings/{}/'


@override_settings(BOOKING_SERVICE_API_KEYS=[KEY])
class PublicApiTestCase(APITestCase):
    def setUp(self):
        cache.clear()  # the rate limits count here
        schedule()
        self.window = booking_window(BookingType.DEMO)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {KEY}', HTTP_X_BOOKING_CLIENT_IP='203.0.113.7')

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def body(self, **overrides):
        values = {
            'date': self.window[0].isoformat(), 'time': '19:30', 'parent_name': 'Asha Nair', 'student_name': 'Riya',
            'phone': {'dial_code': '+971', 'number': '0501234567'}, 'school': 'Delhi Private School',
            'student_class': 'Class 8', 'syllabus': 'CBSE', 'country': 'United Arab Emirates',
            'display_time': '06:00 pm - 07:00 pm',
        }
        values.update(overrides)
        return values

    def post(self, booking_type='demo', **overrides):
        return self.client.post(BOOK.format(booking_type), self.body(**overrides), format='json')


class CalendarTests(PublicApiTestCase):
    def test_the_calendar(self):
        self.post()
        res = self.client.get(CALENDAR.format('demo'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Cache-Control'], 'no-store')
        data = res.json()
        self.assertEqual(
            {key: data[key] for key in ('booking_type', 'timezone', 'slot_minutes', 'capacity')},
            {'booking_type': 'DEMO', 'timezone': 'Asia/Kolkata', 'slot_minutes': 60, 'capacity': 3},
        )
        self.assertEqual([day['date'] for day in data['dates']], [day.isoformat() for day in self.window])
        self.assertEqual(data['dates'][0], {
            'date': self.window[0].isoformat(), 'status': 'Filling Fast',
            'slots': [{'time': '10:00', 'status': 'Available'}, {'time': '19:30', 'status': 'Filling Fast'}],
        })
        self.assertEqual(self.client.get(CALENDAR.format('diagnostic')).json()['dates'][0]['status'], 'Available')

    def test_completed_bookings_keep_their_seat_and_moved_ones_free_it(self):
        ids = [self.post(student_name=name).json()['booking_id'] for name in ('A', 'B', 'C')]

        def first_day():
            return self.client.get(CALENDAR.format('demo')).json()['dates'][0]['slots'][1]['status']

        self.assertEqual(first_day(), 'Fully Booked')
        now = timezone.now()
        DemoBooking.objects.filter(pk=ids[0]).update(
            status=BookingStatus.COMPLETED, completed_at=now, assigned_tutor=account('tutor_one', role='TUTOR'),
            tutor_assigned_at=now,
        )
        self.assertEqual(first_day(), 'Fully Booked')
        DemoBooking.objects.filter(pk=ids[1]).update(status=BookingStatus.RESCHEDULED, rescheduled_at=now, reschedule_reason_code='OTHER')
        self.assertEqual(first_day(), 'Only a Few Left')
        DemoBooking.objects.filter(pk=ids[2]).update(status=BookingStatus.CANCELLED, cancelled_at=now, cancel_reason_code='OTHER')
        self.assertEqual(first_day(), 'Filling Fast')
        # A Demo booking is never counted in the Diagnostic calendar.
        self.assertEqual(self.client.get(CALENDAR.format('diagnostic')).json()['dates'][0]['status'], 'Available')

    def test_an_unknown_booking_type_is_not_found(self):
        self.assertEqual(self.client.get(CALENDAR.format('webinar')).status_code, 404)
        self.assertEqual(self.post('webinar').status_code, 404)


class BookingTests(PublicApiTestCase):
    def test_a_booking_and_its_repeat(self):
        first = self.post()
        self.assertEqual(first.status_code, 201)
        self.assertEqual(set(first.json()), {'booking_id', 'created'})
        again = self.post(phone={'dial_code': '+971', 'number': '501234567'})
        self.assertEqual((again.status_code, again.json()), (200, {'booking_id': first.json()['booking_id'], 'created': False}))
        self.assertEqual(booking_count(), 1)

    def test_only_the_ref_token_attributes_and_forged_fields_are_ignored(self):
        bde, other = account('bde_one'), account('bde_two')
        forged = {'bde_id': str(other.pk), 'attributed_bde': str(other.pk), 'owner_bde': str(other.pk),
                  'referral_status': 'ATTRIBUTED'}
        for path, booking_type in [('demo', BookingType.DEMO), ('diagnostic', BookingType.DIAGNOSTIC)]:
            with self.subTest(booking_type=booking_type):
                referral = link(bde, booking_type)
                res = self.post(path, ref=referral.token, student_name=f'Riya {path}', **forged)
                self.assertEqual(res.status_code, 201)
                booking = get_booking(pk=res.json()['booking_id'])
                self.assertEqual((booking.attributed_bde, booking.lead.owner_bde), (bde, bde))
                self.assertEqual(booking.referral_link, referral)

                res = self.post(path, student_name=f'Ali {path}', **forged)
                self.assertEqual(res.status_code, 201)
                booking = get_booking(pk=res.json()['booking_id'])
                self.assertEqual((booking.referral_status, booking.attributed_bde), (ReferralStatus.NO_REF, None))

    def test_an_invalid_referral_is_rejected_before_any_booking_or_lead_write(self):
        revoked = link(account('bde_revoked'), revoked_at=timezone.now())
        inactive = link(account('bde_inactive', is_active=False, deactivated_at=timezone.now()))
        demo_link = link(account('bde_demo'))
        diagnostic_link = link(account('bde_diagnostic'), BookingType.DIAGNOSTIC)
        cases = [
            ('demo', ''), ('demo', 12345), ('demo', {'token': 'x'}), ('demo', 'x' * 500),
            ('demo', 'UnknownToken'), ('demo', revoked.token), ('demo', inactive.token),
            ('demo', diagnostic_link.token), ('diagnostic', demo_link.token),
        ]
        for booking_type, ref in cases:
            with self.subTest(booking_type=booking_type, ref=ref):
                res = self.post(booking_type, ref=ref)
                self.assertEqual(res.status_code, 400, res.content)
                self.assertEqual(res.json()['error'], 'INVALID_REFERRAL')
        self.assertEqual(booking_count(), 0)
        self.assertFalse(Lead.objects.exists())
        self.assertFalse(BookingSlot.objects.exists())

    def test_invalid_details_are_refused_with_their_fields(self):
        cases = [
            ({'student_name': ''}, 'student_name'),
            # 255 characters, but NFKC makes each of these 18 letters long.
            ({'student_name': 'ﷺ' * 255}, 'student_name'),
            ({'student_class': 'Class 4'}, 'student_class'),
            ({'syllabus': 'IB'}, 'syllabus'),
            ({'phone': {'dial_code': '+971', 'number': '123'}}, 'phone'),
            ({'phone': {'dial_code': '971', 'number': '0501234567'}}, 'phone'),
            ({'date': '28/10/2026'}, 'date'),
            ({'time': '7:30 pm'}, 'time'),
        ]
        for overrides, field in cases:
            with self.subTest(field=field, overrides=overrides):
                res = self.post(**overrides)
                self.assertEqual((res.status_code, res.json()['error']), (400, 'VALIDATION_ERROR'))
                self.assertIn(field, res.json()['fields'])
        body = self.body()
        del body['school']
        self.assertIn('school', self.client.post(BOOK.format('demo'), body, format='json').json()['fields'])
        # The Diagnostic page offers more syllabi than the Demo page.
        self.assertEqual(self.post('diagnostic', syllabus='IB').status_code, 201)
        self.assertEqual(booking_count(), 1)

    def test_a_phone_number_has_its_countrys_length(self):
        for dial, number in [
            ('+91', '123456789'), ('+91', '98765432101'), ('+91', '987654321012345'),
            ('+91', '919876543210'),  # +91 typed again inside the number
            ('+91', '0987654321'), ('+971', '50123456'), ('+971', '5012345678'),
        ]:
            with self.subTest(dial=dial, number=number):
                res = self.post(phone={'dial_code': dial, 'number': number})
                self.assertEqual((res.status_code, res.json()['error']), (400, 'VALIDATION_ERROR'))
                self.assertEqual(list(res.json()['fields']), ['phone'])
        self.assertFalse(Lead.objects.exists())
        # Every country the pages offer, at each length; a leading 0 is not counted.
        for dial, lengths in MOBILE_DIGITS.items():
            for length in lengths:
                for number in ('5' * length, '0' + '5' * length):
                    data = self.body(phone={'dial_code': dial, 'number': number})
                    serializer = BookingRequestSerializer(data=data, context={'booking_type': BookingType.DEMO})
                    self.assertTrue(serializer.is_valid(), (dial, number, serializer.errors))

    def test_names_are_letters_only(self):
        res = self.post(student_name='12345', parent_name='1234567890-=')
        self.assertEqual((res.status_code, res.json()['error']), (400, 'VALIDATION_ERROR'))
        self.assertEqual(set(res.json()['fields']), {'student_name', 'parent_name'})
        self.assertFalse(Lead.objects.exists())

        def refused(name):
            serializer = BookingRequestSerializer(
                data=self.body(student_name=name, parent_name=name), context={'booking_type': BookingType.DEMO},
            )
            serializer.is_valid()
            return set(serializer.errors)

        for name in ('12345', 'Rahul123', '@#$%', '<b>Rahul</b>', 'Rahul!', '1234567890-=', 'asdfghjkl;', '.', "- '",
                     'Rahul 😀', '١٢٣'):
            with self.subTest(name=name):
                self.assertEqual(refused(name), {'student_name', 'parent_name'})
        for name in ('Rahul', 'K. Rahul', "O'Brien", 'O’Brien', 'Al-Farsi', 'José', 'രാഹുൽ', 'രാഹുല്\u200d', 'रानी', 'محمد علي'):
            with self.subTest(name=name):
                self.assertEqual(refused(name), set())

    def test_the_error_codes(self):
        today = self.post(date=(self.window[0] - timedelta(days=1)).isoformat())
        self.assertEqual((today.status_code, today.json()), (400, {
            'error': 'DATE_OUT_OF_WINDOW', 'message': 'That date is not available for booking. Please pick another.',
        }))
        not_offered = self.post(time='11:00')
        self.assertEqual((not_offered.status_code, not_offered.json()['error']), (409, 'SLOT_UNAVAILABLE'))
        for name in ('A', 'B', 'C'):
            self.post(student_name=name)
        full = self.post(student_name='D')
        self.assertEqual((full.status_code, full.json()), (409, {
            'error': 'SLOT_FULL', 'message': 'This slot is fully booked. Please choose another time.',
        }))
        with mock.patch('bookings.public_views.create_booking', side_effect=BookingBusy()):
            busy = self.post(student_name='E')
        self.assertEqual((busy.status_code, busy.json()['error']), (503, 'CAPACITY_CHECK_UNAVAILABLE'))

    @override_settings(BOOKING_PHONE_DAILY_LIMIT=1)
    def test_one_phone_number_has_a_daily_limit(self):
        self.assertEqual(self.post().status_code, 201)
        res = self.post(student_name='Ali', time='10:00')
        self.assertEqual((res.status_code, res.json()['error']), (429, 'TOO_MANY_BOOKINGS'))

    def test_bookings_are_rate_limited_per_parent_address(self):
        with mock.patch.object(BookingCreateThrottle, 'rate', '2/min', create=True):
            allowed = [self.post(student_name=name).status_code for name in ('A', 'B')]
            limited = self.post(student_name='C')
            self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {KEY}', HTTP_X_BOOKING_CLIENT_IP='198.51.100.9')
            elsewhere = self.post(student_name='C')
        self.assertEqual((allowed, limited.status_code, elsewhere.status_code), ([201, 201], 429, 201))


class ServiceAuthTests(PublicApiTestCase):
    def test_no_key_or_a_wrong_one_is_refused(self):
        for header in (None, 'Bearer wrong', f'Bearer {KEY} extra', f'Token {KEY}', f'bearer{KEY}'):
            with self.subTest(header=header and header[:12]):
                self.client.credentials(**({'HTTP_AUTHORIZATION': header} if header else {}))
                for res in (self.client.get(CALENDAR.format('demo')), self.post()):
                    self.assertEqual(res.status_code, 401)
                    self.assertIn('Bearer', res['WWW-Authenticate'])
        self.assertEqual(booking_count(), 0)

    def test_signed_in_accounts_are_refused(self):
        self.client.credentials()
        for role in ('ADMIN', 'BDE'):
            with self.subTest(role=role):
                self.client.force_authenticate(account(f'signed_{role.lower()}', role=role, is_superuser=role == 'ADMIN'))
                self.assertEqual(self.client.get(CALENDAR.format('demo')).status_code, 403)
                self.assertEqual(self.post().status_code, 403)
        self.assertEqual(booking_count(), 0)

    def test_keys_rotate_and_no_usable_key_refuses_everyone(self):
        with override_settings(BOOKING_SERVICE_API_KEYS=[OTHER_KEY, KEY]):
            for key in (OTHER_KEY, KEY):
                self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {key}')
                self.assertEqual(self.client.get(CALENDAR.format('demo')).status_code, 200)
        with override_settings(BOOKING_SERVICE_API_KEYS=[]):
            self.assertEqual(self.client.get(CALENDAR.format('demo')).status_code, 401)
        with override_settings(BOOKING_SERVICE_API_KEYS=['short']), self.assertLogs('bookings.authentication', 'WARNING'):
            self.client.credentials(HTTP_AUTHORIZATION='Bearer short')
            self.assertEqual(self.client.get(CALENDAR.format('demo')).status_code, 401)
