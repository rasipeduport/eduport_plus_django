"""
DEV booking test data (manage.py seed_dev_bookings): one date's Demo and
Diagnostic bookings, three in every slot, each taught by a different tutor,
made the way the application makes them -- never written around its rules:

* Six tutors (Demo Tutor 1-3, Diagnostic Tutor 1-3) are created through the
  Team API and given their permanent Meet links through its meet-link
  endpoint, and each booking is assigned through the bookings API -- the
  Hub's own endpoints, called in-process as the configured administrator
  (AdminApi), so their permission checks, validation and audit all apply.
* Each booking goes through the public booking pages' path: the page's
  payload through BookingRequestSerializer (less its letters-only names:
  SeedBookingSerializer), then booking_service.create_booking
  with the BDE's link token as ``ref`` -- slot capacity, the booking window,
  lead matching, BDE attribution, time zones and communication planning are
  that function's. A booking it refuses is reported, never forced.
* Meet links are never invented: the application has no Google Meet or
  Calendar integration, so the operator supplies one real link per tutor and
  the application's own validator (accounts.meet_links) checks each.
* Phone numbers come from the operator's configuration only, and a number
  already held by any lead that is not this seed's stops the run.

Everything is found again by a fixed identity -- a tutor by username, a
student and parent (their lead) by phone number and student name, a booking
by its lead and slot -- so a second run creates nothing new and an
interrupted one resumes where it stopped. Seeded leads carry SEED_MARKER in
``source_details``; seeded tutors' usernames start with TUTOR_USERNAME_PREFIX.

environment_problems() refuses anything that looks like production, and the
whole run needs COMMUNICATIONS_SENDING_ENABLED off so no message can go out.
Both runs check it themselves (_refuse_unless_dev), not only the command.

Historical mode (--historical, seed_historical) seeds a date the booking pages
no longer offer -- today, or a day already past -- to test a day under way or
over. It changes no rule. create_booking and assign_tutor run as they do for
everyone, given as their clock ``now`` the moment the pages last offered the
date: HISTORICAL_BOOKED_AT, Indian time, the day before (historical_as_of).
Both functions already take ``now`` and nothing serving a request passes one,
so the public pages' window and the Hub's checks stay exactly as they are.
The earlier clock decides only what a booking made at that moment would have
met: the window (the date was tomorrow) and assign_tutor's slot-ended check.
Slot capacity, the lead rules, the phone limit (which reads the real clock),
BDE attribution, time zones, tutor conflicts and the planning of each
booking's messages are the application's own. Those messages are planned as
of that moment, due before the slot starts, so none of them can go out after
it. The six tutors are reused as they are: none is created and no Meet link
is changed, since a change would reach their live bookings. The same 90
students and parents are reused, each booked for the other type
(build_historical_plan): a child holds one live booking per type
(LeadAlreadyBooked), and the normal run's bookings stay live until their
date. Those students' bookings on other dates, and their leads, are read
before and after the run and must come out unchanged.

A batch (the configuration's ``batch``: build_batch_plan, seed_batch) is
more test data beside those 180 bookings, never touching them. Its students
and parents are all new (Test Student/Parent/School 1, 2, 3, ...), from
India, the UAE, Oman and Bahrain in turn (BATCH_COUNTRIES). They are booked
on the active slots of one time range, one to three bookings a slot in a
fixed rotation (batch_occupancy). Each of a slot's bookings goes to a
different one of the six tutors, reused as they are. Its leads carry the
batch's id (SEED_BATCH_KEY), so a configured number any other lead holds --
another batch's included -- stops the run. Every column of the other seed
data (other batches' leads and their bookings, and the tutors) is read
before and after the run and must come out unchanged. A batch books by the
real clock and assigns through the Hub's Assign; with --historical, as of
the day before, as above.
"""
import hashlib
import json
import re
import secrets
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse
from rest_framework import serializers

from accounts.authz import has_app_permission
from accounts.meet_links import InvalidMeetLink, canonical_meet_link
from accounts.models import RoleChoices

from . import dev_seed_data as data
from .booking_service import BookingError, BookingRequest, assign_tutor, create_booking, tutor_commitments
from .leads import InvalidLeadDetails, name_key, normalize_phone
from .models import HOLDS_SEAT, SLOT_CAPACITY, BookingSlot, BookingType, Lead, SlotTime, booking_model
from .public_serializers import CLASSES, SYLLABI, BookingRequestSerializer
from .scheduling import BOOKING_TIMEZONE, booking_window, indian_today, slot_instants
from .services import active_links_by_type, links_for, owns_booking_links

User = get_user_model()

SEED_MARKER_KEY = 'dev_seed'
SEED_MARKER = 'dev-booking-seed'
# A batch's leads carry its id under this key too; the first seed's carry none
# and are called DEFAULT_BATCH wherever batches are named.
SEED_BATCH_KEY = 'dev_seed_batch'
DEFAULT_BATCH = 'default'
BATCH_ID_RE = re.compile(r'[a-z0-9][a-z0-9-]{2,47}')
TUTOR_USERNAME_PREFIX = 'devseed_'
DEFAULT_TUTOR_EMAIL_DOMAIN = 'example.com'
# The date seeded when the configuration names none: a Sunday. Bookable only
# while the Indian date is 29 November to 5 December 2026 (booking_window).
DEFAULT_TARGET_DATE = date(2026, 12, 6)
# Historical mode's date when the configuration names none, the clock it books
# by (this time, Indian, the day before the date), and how far back it reaches.
HISTORICAL_DEFAULT_DATE = date(2026, 11, 29)
HISTORICAL_BOOKED_AT = time(12, 0)
HISTORICAL_MAX_AGE_DAYS = 30

# The booking pages' slots: 07:30 to 21:30 Indian time, one hour each (the last ends at 22:30).
SLOT_TIMES = tuple(time(hour, 30) for hour in range(7, 22))
PER_SLOT = 3
TYPES = (BookingType.DEMO, BookingType.DIAGNOSTIC)
PATH_SEGMENTS = {BookingType.DEMO: 'demo', BookingType.DIAGNOSTIC: 'diagnostic'}
TYPE_LABELS = {BookingType.DEMO: 'Demo', BookingType.DIAGNOSTIC: 'Diagnostic'}

# Permissions the administrator's requests need: Team writes and tutor assignment.
ADMIN_PERMISSIONS = ('accounts.manage_team', 'accounts.assign_booking_tutor')
# Historical mode and the batches only assign: they create no tutor and change no Meet link.
HISTORICAL_ADMIN_PERMISSIONS = ('accounts.assign_booking_tutor',)

# A batch's bookings per slot, in turn along its slots (batch_occupancy).
OCCUPANCY_CYCLE = (1, 2, 3)

CONFIG_KEYS = {
    'target_date', 'expected_hub_host', 'admin_email', 'bde_email', 'tutor_email_domain', 'phone_numbers',
    'meet_links', 'batch', 'slot_range',
}
DEV_HOST_RE = re.compile(r'(^|[.-])dev([.-]|$)')
LOCAL_HOSTS = {'localhost', '127.0.0.1'}


# ------------------------------------------------------------------ the data

@dataclass(frozen=True)
class Region:
    code: str
    config_key: str
    label: str
    dial_code: str
    country: str
    timezone: str
    number_pattern: re.Pattern
    number_hint: str
    families: tuple
    schools: tuple
    diagnostic_syllabi: tuple


REGIONS = (
    Region(
        'IN', 'india', 'India', '+91', 'India', 'Asia/Kolkata', re.compile(r'[6-9][0-9]{9}'),
        '10 digits starting with 6-9', data.INDIA_FAMILIES, data.INDIA_SCHOOLS, data.INDIA_DIAGNOSTIC_SYLLABI,
    ),
    Region(
        'AE', 'uae', 'UAE', '+971', 'United Arab Emirates', 'Asia/Dubai', re.compile(r'5[0-9]{8}'),
        '9 digits starting with 5', data.UAE_FAMILIES, data.UAE_SCHOOLS, data.UAE_DIAGNOSTIC_SYLLABI,
    ),
)
# Bookings alternate between the regions, so each has half of the 90.
PER_REGION = len(TYPES) * len(SLOT_TIMES) * PER_SLOT // len(REGIONS)

# A batch's countries, in the order its bookings take them: the booking pages'
# names, dial codes and zones (eduport-plus lib/countries.ts), and the national
# mobile numbers of each. A batch names its own students, so no family lists.
INDIA, UAE = REGIONS
OMAN = Region(
    'OM', 'oman', 'Oman', '+968', 'Oman', 'Asia/Muscat', re.compile(r'[79][0-9]{7}'),
    '8 digits starting with 7 or 9', (), (), (),
)
BAHRAIN = Region(
    'BH', 'bahrain', 'Bahrain', '+973', 'Bahrain', 'Asia/Bahrain', re.compile(r'(3[0-9]|6[36])[0-9]{6}'),
    '8 digits starting with 3, 63 or 66', (), (), (),
)
BATCH_COUNTRIES = (INDIA, UAE, OMAN, BAHRAIN)


class SeedBookingSerializer(BookingRequestSerializer):
    """The booking pages' own checks, less their letters-only names: a batch numbers its students ("Test Student 12")."""
    parent_name = serializers.CharField(max_length=255)
    student_name = serializers.CharField(max_length=255)


@dataclass(frozen=True)
class TutorSpec:
    key: str
    full_name: str
    booking_type: str
    # Which of a slot's three bookings this tutor teaches.
    position: int

    @property
    def username(self):
        return f'{TUTOR_USERNAME_PREFIX}{self.key}'

    def email(self, domain):
        return f"devseed.{self.key.replace('_', '.')}@{domain}"


TUTORS = tuple(
    TutorSpec(f'{prefix}_tutor_{number}', f'{TYPE_LABELS[booking_type]} Tutor {number}', booking_type, number - 1)
    for booking_type, prefix in ((BookingType.DEMO, 'demo'), (BookingType.DIAGNOSTIC, 'diagnostic'))
    for number in range(1, PER_SLOT + 1)
)


@dataclass(frozen=True)
class BookingSpec:
    number: int
    booking_type: str
    local_date: date
    local_time: time
    region: Region
    student_name: str
    parent_name: str
    school: str
    student_class: str
    syllabus: str
    phone_number: str
    display_time: str
    tutor: TutorSpec

    @property
    def phone_key(self):
        return normalize_phone(self.region.dial_code, self.phone_number)[2]

    @property
    def student_key(self):
        return name_key(self.student_name)

    @property
    def label(self):
        return (f'#{self.number:02d} {TYPE_LABELS[self.booking_type]} {self.local_date} '
                f'{self.local_time:%H:%M} {self.student_name}')

    def payload(self, ref):
        """The booking as the marketing server sends it (eduport-plus lib/booking-backend/format.ts)."""
        return {
            'date': self.local_date.isoformat(),
            'time': self.local_time.strftime('%H:%M'),
            'parent_name': self.parent_name,
            'student_name': self.student_name,
            'school': self.school,
            'student_class': self.student_class,
            'syllabus': self.syllabus,
            'phone': {'dial_code': self.region.dial_code, 'number': self.phone_number},
            'country': self.region.country,
            'display_time': self.display_time,
            'student_timezone': self.region.timezone,
            'ref': ref,
        }


@dataclass(frozen=True)
class SeedConfig:
    target_date: date
    expected_hub_host: str
    admin_email: str
    bde_email: str
    tutor_email_domain: str
    # Region code -> PER_REGION national numbers (the first seed's).
    numbers: dict
    # Tutor key -> Meet link in its stored form.
    meet_links: dict
    # A batch: its id, its first and last slot times (Indian, both included),
    # and per country code where its numbers come from, taken in order:
    # ('first', a number and the ones after it) or ('numbers', a list).
    batch: str = None
    slot_range: tuple = None
    number_sources: dict = field(default_factory=dict)


class ConfigInvalid(Exception):
    def __init__(self, problems):
        super().__init__('; '.join(problems))
        self.problems = problems


def parse_config(raw, historical=False):
    """
    A SeedConfig from the operator's JSON object, or ConfigInvalid naming every
    problem. In historical mode the date defaults to HISTORICAL_DEFAULT_DATE and
    meet_links may be left out: the tutors' links are reused as they are. A
    batch (``batch``) has no defaults: it names its date, its slot_range and a
    number source for each of BATCH_COUNTRIES, and reuses the tutors too.
    """
    if not isinstance(raw, dict):
        raise ConfigInvalid(['The configuration must be a JSON object.'])
    problems = []
    unknown = sorted(set(raw) - CONFIG_KEYS)
    if unknown:
        problems.append(f"Unknown configuration keys: {', '.join(unknown)}.")
    is_batch = 'batch' in raw
    batch = _parse_batch(raw.get('batch'), problems) if is_batch else None

    target_date = None
    default_date = HISTORICAL_DEFAULT_DATE if historical else DEFAULT_TARGET_DATE
    if is_batch and 'target_date' not in raw:
        problems.append('A batch names its own target_date (YYYY-MM-DD): it has no default date.')
    else:
        try:
            target_date = datetime.strptime(str(raw.get('target_date', default_date.isoformat())), '%Y-%m-%d').date()
        except ValueError:
            problems.append('target_date must be a date, YYYY-MM-DD (or left out for the default date).')

    texts = {}
    for key in ('expected_hub_host', 'admin_email', 'bde_email'):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(f'{key} is required.')
        texts[key] = value.strip().lower() if isinstance(value, str) else ''
    domain = raw.get('tutor_email_domain', DEFAULT_TUTOR_EMAIL_DOMAIN)
    if not isinstance(domain, str) or not re.fullmatch(r'[a-z0-9-]+(\.[a-z0-9-]+)+', domain.strip().lower()):
        problems.append('tutor_email_domain must be a domain such as example.com.')
        domain = ''

    slot_range, number_sources, numbers = None, {}, {}
    if is_batch:
        slot_range = _parse_slot_range(raw.get('slot_range'), problems)
        number_sources = _parse_number_sources(raw.get('phone_numbers'), problems)
    else:
        if 'slot_range' in raw:
            problems.append('slot_range belongs to a batch: name the batch too, or leave slot_range out.')
        numbers = _parse_numbers(raw.get('phone_numbers'), problems)
    if (historical or is_batch) and raw.get('meet_links') is None:
        meet_links = {}
    else:
        meet_links = _parse_meet_links(raw.get('meet_links'), problems)
    if problems:
        raise ConfigInvalid(problems)
    return SeedConfig(
        target_date=target_date,
        expected_hub_host=texts['expected_hub_host'],
        admin_email=texts['admin_email'],
        bde_email=texts['bde_email'],
        tutor_email_domain=domain.strip().lower(),
        numbers=numbers,
        meet_links=meet_links,
        batch=batch,
        slot_range=slot_range,
        number_sources=number_sources,
    )


def _parse_batch(value, problems):
    batch = value.strip() if isinstance(value, str) else ''
    if not BATCH_ID_RE.fullmatch(batch) or batch == DEFAULT_BATCH:
        problems.append(
            'batch must be an id of 3 to 48 lowercase letters, digits and hyphens, such as "dec-03-four-country" '
            f'(not "{DEFAULT_BATCH}", the first seed\'s name).'
        )
        return None
    return batch


def _parse_slot_range(value, problems):
    """A batch's (first, last) slot times, Indian time, both included."""
    if not isinstance(value, dict) or set(value) != {'from', 'to'}:
        problems.append('A batch needs slot_range: {"from": "HH:MM", "to": "HH:MM"}, Indian time, both included.')
        return None
    found = []
    for key in ('from', 'to'):
        text = value[key]
        try:
            found.append(datetime.strptime(text.strip(), '%H:%M').time())
        except (AttributeError, ValueError):
            problems.append(f'slot_range.{key} must be a time, HH:MM (24-hour).')
            return None
    if found[0] > found[1]:
        problems.append('slot_range.from must not be later than slot_range.to.')
        return None
    return tuple(found)


def _number_problem(where, region, bad):
    return (
        f'{where}: {region.dial_code} numbers here are national numbers of {region.number_hint} '
        f'(without {region.dial_code}); not valid: {", ".join(map(str, bad[:5]))}.'
    )


def _parse_number_sources(value, problems):
    """Where a batch's numbers come from, per country of BATCH_COUNTRIES (SeedConfig.number_sources)."""
    names = ', '.join(region.config_key for region in BATCH_COUNTRIES)
    if not isinstance(value, dict):
        problems.append(
            f'phone_numbers is required: controlled test numbers for each country ({names}), '
            'each {"first": "<number>"} or {"numbers": [...]}.'
        )
        return {}
    unknown = sorted(set(value) - {region.config_key for region in BATCH_COUNTRIES})
    if unknown:
        problems.append(f"phone_numbers has unknown countries: {', '.join(unknown)} (a batch takes {names}).")
    sources = {}
    for region in BATCH_COUNTRIES:
        entry = value.get(region.config_key)
        where = f'phone_numbers.{region.config_key}'
        if isinstance(entry, dict) and set(entry) == {'first'} and isinstance(entry['first'], str):
            first = entry['first'].strip()
            if not region.number_pattern.fullmatch(first):
                problems.append(_number_problem(where, region, [first]))
                continue
            sources[region.code] = ('first', first)
        elif isinstance(entry, dict) and set(entry) == {'numbers'} and isinstance(entry['numbers'], list):
            found = [item.strip() if isinstance(item, str) else item for item in entry['numbers']]
            bad = [item for item in found if not isinstance(item, str) or not region.number_pattern.fullmatch(item)]
            if bad:
                problems.append(_number_problem(where, region, bad))
                continue
            if len(set(found)) != len(found):
                problems.append(f'{where}: the numbers must all be different.')
                continue
            sources[region.code] = ('numbers', tuple(found))
        else:
            problems.append(f'{where} must be {{"first": "<number>"}} or {{"numbers": [...]}}.')
    return sources


def _parse_numbers(value, problems):
    if not isinstance(value, dict):
        problems.append(
            'phone_numbers is required: controlled test numbers for each region, '
            '{"india": {"first": "..."} or {"numbers": [...]}, "uae": {...}}.'
        )
        return {}
    numbers = {}
    for region in REGIONS:
        entry = value.get(region.config_key)
        where = f'phone_numbers.{region.config_key}'
        if isinstance(entry, dict) and set(entry) == {'first'} and isinstance(entry['first'], str):
            first = entry['first'].strip()
            if not first.isdigit():
                problems.append(f'{where}.first must be digits only.')
                continue
            found = [str(int(first) + offset).zfill(len(first)) for offset in range(PER_REGION)]
        elif isinstance(entry, dict) and set(entry) == {'numbers'} and isinstance(entry['numbers'], list):
            found = [item.strip() if isinstance(item, str) else item for item in entry['numbers']]
            if len(found) != PER_REGION:
                problems.append(f'{where}.numbers must list exactly {PER_REGION} numbers, not {len(found)}.')
                continue
        else:
            problems.append(f'{where} must be {{"first": "<number>"}} or {{"numbers": [{PER_REGION} numbers]}}.')
            continue
        bad = [item for item in found if not isinstance(item, str) or not region.number_pattern.fullmatch(item)]
        if bad:
            problems.append(_number_problem(where, region, bad))
            continue
        if len(set(found)) != len(found):
            problems.append(f'{where}: the numbers must all be different.')
            continue
        numbers[region.code] = tuple(found)
    return numbers


def _parse_meet_links(value, problems):
    expected = [tutor.key for tutor in TUTORS]
    if not isinstance(value, dict):
        problems.append(
            'meet_links is required: one real Google Meet link per tutor '
            f"({', '.join(expected)}). The application has no Google Meet integration that could "
            'create them, so create each in Google Meet (or Google Calendar) and paste its link.'
        )
        return {}
    links = {}
    unknown = sorted(set(value) - set(expected))
    if unknown:
        problems.append(f"meet_links has unknown tutors: {', '.join(unknown)}.")
    missing = []
    for key in expected:
        try:
            link = canonical_meet_link(value.get(key))
        except InvalidMeetLink as exc:
            problems.append(f'meet_links.{key}: {exc.message}')
            continue
        if link is None:
            missing.append(key)
            continue
        links[key] = link
    if missing:
        problems.append(
            f"meet_links is missing a link for: {', '.join(missing)}. Each tutor needs a real Google Meet link; "
            'none is ever generated or invented here.'
        )
    if len(set(links.values())) != len(links):
        problems.append('meet_links: every tutor needs a Meet link of their own; two or more are the same.')
    return links


def build_plan(config):
    """The 90 bookings, in order: every Demo slot's three, then every Diagnostic slot's."""
    plan = []
    used = {region.code: 0 for region in REGIONS}
    number = 0
    for booking_type in TYPES:
        for local_time in SLOT_TIMES:
            for position in range(PER_SLOT):
                number += 1
                region = REGIONS[(number - 1) % len(REGIONS)]
                index = used[region.code]
                used[region.code] += 1
                student, parent = region.families[index]
                syllabus = 'CBSE' if booking_type == BookingType.DEMO else (
                    region.diagnostic_syllabi[index % len(region.diagnostic_syllabi)]
                )
                plan.append(BookingSpec(
                    number=number,
                    booking_type=booking_type,
                    local_date=config.target_date,
                    local_time=local_time,
                    region=region,
                    student_name=student,
                    parent_name=parent,
                    school=region.schools[index % len(region.schools)],
                    student_class=CLASSES[index % len(CLASSES)],
                    syllabus=syllabus,
                    phone_number=config.numbers[region.code][index],
                    display_time=display_time(config.target_date, local_time, region.timezone),
                    tutor=_tutor_for(booking_type, position),
                ))
    return plan


def display_time(local_date, local_time, zone_name):
    """The slot as the booking page shows it in the student's zone, as the marketing server sends it."""
    zone = ZoneInfo(zone_name)
    starts_at, ends_at = slot_instants(local_date, local_time)
    return ' - '.join(moment.astimezone(zone).strftime('%I:%M %p').lower() for moment in (starts_at, ends_at))


def _tutor_for(booking_type, position):
    return next(tutor for tutor in TUTORS if tutor.booking_type == booking_type and tutor.position == position)


def build_historical_plan(config):
    """
    Historical mode's 90 bookings: build_plan's 90 students and parents --
    the same phone numbers and names, so the same leads -- each booked for the
    other type, in the same slot and seat order. A child the normal run gave
    a Demo gets a Diagnostic, and the other way round, because a child holds
    one live booking per type (booking_service.live_booking, LeadAlreadyBooked)
    and the normal run's bookings stay live until their date. Different dates
    never overlap (lead_conflict). A Demo stays CBSE, the one syllabus the
    Demo page offers; the lead keeps its own (leads.KEPT_ON_RESUBMISSION).
    """
    standard = build_plan(config)
    sources = {
        BookingType.DEMO: [spec for spec in standard if spec.booking_type == BookingType.DIAGNOSTIC],
        BookingType.DIAGNOSTIC: [spec for spec in standard if spec.booking_type == BookingType.DEMO],
    }
    plan = []
    for booking_type in TYPES:
        for spec in sources[booking_type]:
            plan.append(replace(
                spec,
                number=len(plan) + 1,
                booking_type=booking_type,
                syllabus='CBSE' if booking_type == BookingType.DEMO else spec.syllabus,
                tutor=_tutor_for(booking_type, spec.tutor.position),
            ))
    return plan


def historical_as_of(target_date):
    """
    The clock historical mode books and assigns by: HISTORICAL_BOOKED_AT,
    Indian time, on the day before ``target_date`` -- the last day the
    booking pages offered it, and a moment before every one of its slots.
    """
    return datetime.combine(target_date - timedelta(days=1), HISTORICAL_BOOKED_AT, tzinfo=BOOKING_TIMEZONE)


def batch_slot_times(booking_type, slot_range):
    """The active slot times of ``booking_type`` from the first to the last of ``slot_range``, ascending."""
    first, last = slot_range
    return tuple(SlotTime.objects.filter(
        booking_type=booking_type, is_active=True, start_time__gte=first, start_time__lte=last,
    ).order_by('start_time').values_list('start_time', flat=True))


def batch_occupancy(booking_type, index):
    """
    How many bookings a batch makes in the ``index``-th of its slots of
    ``booking_type``: OCCUPANCY_CYCLE in turn, Diagnostic one step ahead of
    Demo so the two types differ at the same time -- never more than a slot
    holds (SLOT_CAPACITY) or than there are tutors of the type to teach them.
    """
    step = OCCUPANCY_CYCLE[(index + TYPES.index(booking_type)) % len(OCCUPANCY_CYCLE)]
    return min(step, SLOT_CAPACITY, PER_SLOT)


def build_batch_plan(config):
    """
    A batch's bookings, in order: each Demo slot's, then each Diagnostic
    slot's, on the active slots of its slot_range (batch_occupancy of them in
    each). Booking N is Test Student N, Test Parent N and Test School N, of
    BATCH_COUNTRIES in turn (1 India, 2 the UAE, 3 Oman, 4 Bahrain, 5 India,
    ...), with that country's next configured number. The position-th booking
    of a type's index-th slot goes to tutor (index + position) mod 3, so each
    of a slot's bookings has its own tutor and the three share the day. The
    same configuration and active schedule give the same plan; ConfigInvalid
    when a type has no active slot in the range or a country too few numbers.
    """
    problems = []
    first, last = config.slot_range
    layout = []
    for booking_type in TYPES:
        times = batch_slot_times(booking_type, config.slot_range)
        if not times:
            problems.append(
                f'No active {TYPE_LABELS[booking_type]} slot time from {first:%H:%M} to {last:%H:%M} '
                '(manage.py booking_schedule show lists them).'
            )
        layout += [(booking_type, moment, index, batch_occupancy(booking_type, index))
                   for index, moment in enumerate(times)]
    total = sum(count for _type, _moment, _index, count in layout)
    countries = [BATCH_COUNTRIES[offset % len(BATCH_COUNTRIES)] for offset in range(total)]
    needed = Counter(region.code for region in countries)
    numbers = {
        region.code: _take_numbers(region, config.number_sources[region.code], needed[region.code], problems)
        for region in BATCH_COUNTRIES if needed[region.code]
    }
    if problems:
        raise ConfigInvalid(problems)

    plan, used = [], Counter()
    for booking_type, moment, index, count in layout:
        syllabi = SYLLABI[booking_type]
        for position in range(count):
            number = len(plan) + 1
            region = countries[number - 1]
            phone_number = numbers[region.code][used[region.code]]
            used[region.code] += 1
            plan.append(BookingSpec(
                number=number,
                booking_type=booking_type,
                local_date=config.target_date,
                local_time=moment,
                region=region,
                student_name=f'Test Student {number}',
                parent_name=f'Test Parent {number}',
                school=f'Test School {number}',
                student_class=CLASSES[(number - 1) % len(CLASSES)],
                syllabus=syllabi[(number - 1) % len(syllabi)],
                phone_number=phone_number,
                display_time=display_time(config.target_date, moment, region.timezone),
                tutor=_tutor_for(booking_type, (index + position) % PER_SLOT),
            ))
    return plan


def _take_numbers(region, source, count, problems):
    """``count`` numbers of ``region`` from ``source`` (SeedConfig.number_sources), in order."""
    where = f'phone_numbers.{region.config_key}'
    kind, value = source
    if kind == 'numbers':
        if len(value) < count:
            problems.append(f'{where}.numbers lists {len(value)} numbers; this batch needs {count}.')
            return ()
        return value[:count]
    found = tuple(str(int(value) + offset).zfill(len(value)) for offset in range(count))
    bad = [number for number in found if not region.number_pattern.fullmatch(number)]
    if bad:
        problems.append(
            f'{where}: the {count} numbers from {value} run out of {region.number_hint} '
            f'({", ".join(bad[:3])}): start lower.'
        )
        return ()
    return found


def slot_groups(plan):
    """``plan``'s bookings by (type, slot time), in plan order."""
    groups = {}
    for spec in plan:
        groups.setdefault((spec.booking_type, spec.local_time), []).append(spec)
    return groups


# ------------------------------------------------------------- the checks

def environment_problems(config, allow_local=False):
    """Why this process must not seed, or []: only a DEV stack (or, with allow_local, a local one) may."""
    problems = []
    if getattr(settings, 'STRIPE_LIVE_MODE', False):
        problems.append('STRIPE_LIVE_MODE is on: that is the production configuration.')
    database = settings.DATABASES.get('default', {})
    for name, value in (('DB_HOST', database.get('HOST')), ('DB_NAME', database.get('NAME'))):
        if 'prod' in str(value or '').lower():
            problems.append(f'{name} ({value}) names a production database.')
    if 'prod' in str(getattr(settings, 'CELERY_BROKER_URL', '')).lower():
        problems.append('CELERY_BROKER_URL names a production Redis.')
    if getattr(settings, 'COMMUNICATIONS_SENDING_ENABLED', False):
        problems.append(
            'COMMUNICATIONS_SENDING_ENABLED is on: the seeded bookings would be sent WhatsApp messages. '
            'Turn it off for this stack first.'
        )
    hub_host = (urlsplit(settings.HUB_URL or '').hostname or '').lower()
    if hub_host != config.expected_hub_host:
        problems.append(
            f'HUB_URL is {settings.HUB_URL!r}: its host is not expected_hub_host ({config.expected_hub_host}). '
            'Check you are in the intended stack.'
        )
    if 'prod' in hub_host:
        problems.append(f'HUB_URL ({hub_host}) names a production host.')
    elif hub_host in LOCAL_HOSTS:
        if not allow_local:
            problems.append('HUB_URL is a local address: pass --allow-local to seed a local stack.')
    elif not DEV_HOST_RE.search(hub_host):
        problems.append(f'HUB_URL ({hub_host}) does not name a DEV environment (no "dev" in its host).')
    return problems


@dataclass
class Checked:
    admin: object = None
    bde: object = None
    # Historical mode's clock (historical_as_of); None in the normal mode.
    as_of: object = None
    problems: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def preflight(config, plan, now=None, historical=False):
    """Every prerequisite of the run, checked before anything is written; ``problems`` empty when it may go."""
    checked = Checked()
    reuses_tutors = historical or config.batch is not None
    permissions = HISTORICAL_ADMIN_PERMISSIONS if reuses_tutors else ADMIN_PERMISSIONS
    checked.admin = _check_admin(config, checked.problems, permissions)
    checked.bde = _check_bde(config, checked.problems, checked.notes)
    if historical:
        checked.as_of = historical_as_of(config.target_date)
        _check_historical_date(config, now, checked.problems)
    else:
        _check_window(config, now, checked.problems)
    if reuses_tutors:
        _check_seeded_tutors(config, checked.problems, 'A batch' if config.batch else 'Historical mode')
    else:
        _check_tutors(config, checked.problems)
    if config.batch is None:
        # The first seed books every slot of the day; a batch plans only active ones (build_batch_plan).
        _check_schedule(checked.problems)
    seed_leads = _check_numbers(plan, checked.problems, config.batch)
    _check_slots(config, plan, seed_leads, checked.problems)
    if config.batch is not None:
        _check_tutors_free(plan, seed_leads, checked.problems)
    return checked


def _active_account(email):
    return User.objects.filter(email__iexact=email).first()


def _check_admin(config, problems, permissions=ADMIN_PERMISSIONS):
    admin = _active_account(config.admin_email)
    if admin is None:
        problems.append(f'No account has the admin email {config.admin_email}.')
        return None
    if not admin.is_active or admin.deactivated_at is not None:
        problems.append(f'The admin account {config.admin_email} is deactivated.')
    if admin.must_change_password:
        problems.append(f'The admin account {config.admin_email} must change its temporary password first.')
    lacking = [perm for perm in permissions if not has_app_permission(admin, perm)]
    if lacking:
        problems.append(f"The admin account {config.admin_email} lacks {', '.join(lacking)}.")
    return admin


def _check_bde(config, problems, notes):
    bde = _active_account(config.bde_email)
    if bde is None:
        problems.append(f'No account has the BDE email {config.bde_email}.')
        return None
    if not owns_booking_links(bde):
        problems.append(f'{config.bde_email} is not an active BDE, so its booking links attribute nothing.')
        return bde
    missing = [TYPE_LABELS[booking_type] for booking_type in TYPES if booking_type not in active_links_by_type(bde)]
    if missing:
        notes.append(
            f"{config.bde_email} has no active {' or '.join(missing)} booking link yet: it will be issued, "
            "as the BDE Hub's Booking links page issues it."
        )
    return bde


def _check_window(config, now, problems):
    for booking_type in TYPES:
        window = booking_window(booking_type, now)
        if config.target_date not in window:
            problems.append(
                f'{config.target_date} is outside the {TYPE_LABELS[booking_type]} booking window '
                f'({window[0]} to {window[-1]}, Indian time): the booking pages take tomorrow through '
                f'{len(window) - 1} days on, so this date can be seeded only while the Indian date is '
                f'one to {len(window)} days before it.'
            )


def _check_historical_date(config, now, problems):
    """Historical mode is for today or a recent day: the dates the booking pages no longer offer."""
    today = indian_today(now)
    if config.target_date > today:
        problems.append(
            f'{config.target_date} has not come yet (Indian time). Historical mode is only for today or an '
            'earlier date, which the booking pages no longer offer: seed a coming date with the normal mode '
            '(without --historical).'
        )
    elif config.target_date < today - timedelta(days=HISTORICAL_MAX_AGE_DAYS):
        problems.append(
            f'{config.target_date} is more than {HISTORICAL_MAX_AGE_DAYS} days ago: historical mode goes back '
            f'{HISTORICAL_MAX_AGE_DAYS} days at most.'
        )


def _check_seeded_tutors(config, problems, mode='Historical mode'):
    """
    Historical mode and the batches (``mode`` names which) reuse the six tutors
    the normal mode created, as they are: they create none and never change a
    Meet link, since set_tutor_meet_link would carry a new one to the tutor's
    live bookings -- the normal run's among them.
    """
    for spec in TUTORS:
        tutor = User.objects.filter(username=spec.username).first()
        if tutor is None:
            problems.append(
                f'{spec.username} ({spec.full_name}) does not exist. {mode} reuses the tutors the normal '
                'mode creates: run the normal mode first.'
            )
            continue
        if tutor.role != RoleChoices.TUTOR or not tutor.is_active or tutor.deactivated_at is not None:
            problems.append(f'{spec.username} exists but is not an active tutor; it is never changed here.')
        if not tutor.tutor_meet_link:
            problems.append(
                f"{spec.username} has no Meet link. Set one from the Hub's Team page (or run the normal mode), "
                'then run this again.'
            )
        elif config.meet_links and config.meet_links.get(spec.key) != tutor.tutor_meet_link:
            problems.append(
                f"meet_links.{spec.key} is not {spec.username}'s current Meet link. {mode} never changes "
                "a link (the change would reach the tutor's live bookings): leave meet_links out of the "
                'configuration, or make it match.'
            )


def _check_schedule(problems):
    for booking_type in TYPES:
        active = set(SlotTime.objects.filter(booking_type=booking_type, is_active=True).values_list('start_time', flat=True))
        missing = [moment.strftime('%H:%M') for moment in SLOT_TIMES if moment not in active]
        if missing:
            problems.append(
                f"{TYPE_LABELS[booking_type]} slot times not offered: {', '.join(missing)}. Set the schedule with "
                f"manage.py booking_schedule set {PATH_SEGMENTS[booking_type]} "
                f"{' '.join(moment.strftime('%H:%M') for moment in SLOT_TIMES)} --apply"
            )


def _check_numbers(plan, problems, batch=None):
    """
    The ids of the leads this seed -- or ``batch`` -- made already; a planned
    number any other lead holds is a problem (own_lead says which are its own).
    """
    planned = {spec.phone_key: spec.student_key for spec in plan}
    if len(planned) != len(plan):
        problems.append('The configured phone numbers repeat: every booking needs a number of its own.')
    seed_leads = set()
    foreign = []
    for lead in Lead.objects.filter(phone_key__in=planned):
        if own_lead(lead, planned, batch):
            seed_leads.add(lead.pk)
        else:
            foreign.append(lead.phone_key)
    if foreign:
        owner = f'batch {batch}' if batch else 'this seed'
        problems.append(
            f'{len(foreign)} configured phone number(s) already belong to leads that are not {owner} '
            f"({', '.join(sorted(foreign)[:5])}{', ...' if len(foreign) > 5 else ''}). "
            'Choose other controlled test numbers: existing leads are never touched.'
        )
    return seed_leads


def lead_batch(lead):
    """The seed batch ``lead`` belongs to: a batch's id, DEFAULT_BATCH for the first seed's, None for any other lead."""
    details = lead.source_details if isinstance(lead.source_details, dict) else {}
    if details.get(SEED_MARKER_KEY) != SEED_MARKER:
        return None
    return details.get(SEED_BATCH_KEY) or DEFAULT_BATCH


def own_lead(lead, planned, batch=None):
    """
    Whether ``lead`` is the one a plan's booking makes -- ``planned`` maps its
    phone keys to their student name keys. For a batch its marker must be the
    batch's own: a lead of the first seed, of another batch, or of no seed at
    all (one made by hand with the same number and name) is never taken over.
    A batch marks each lead in the transaction that books it (_ensure_booking),
    so none of its own is ever left unmarked.
    """
    if lead.student_name_key != planned.get(lead.phone_key):
        return False
    return batch is None or lead_batch(lead) == batch


def _check_slots(config, plan, seed_leads, problems):
    """Each planned slot open, with a free seat for each booking the plan makes there."""
    needed = Counter((spec.booking_type, spec.local_time) for spec in plan)
    for booking_type in TYPES:
        model = booking_model(booking_type)
        slots = BookingSlot.objects.filter(
            booking_type=booking_type, local_date=config.target_date,
            local_time__in=[moment for kind, moment in needed if kind == booking_type],
        )
        for slot in slots:
            label = f'{TYPE_LABELS[booking_type]} {slot.local_date} {slot.local_time:%H:%M}'
            if slot.closed_at is not None:
                problems.append(f'{label} is closed. Reopen it with manage.py booking_schedule reopen, or the Hub.')
                continue
            others = model.objects.filter(slot=slot, status__in=HOLDS_SEAT).exclude(lead_id__in=seed_leads).count()
            free = min(slot.capacity, SLOT_CAPACITY) - others
            wanted = needed[(booking_type, slot.local_time)]
            if free < wanted:
                problems.append(
                    f'{label}: {others} other booking(s) already hold its seats, leaving {max(free, 0)} of the '
                    f'{wanted} this seed books there. This seed never moves or cancels existing bookings.'
                )


def _check_tutors_free(plan, seed_leads, problems):
    """
    Each of a batch's tutors free at each planned time -- no class, and no
    booking but the batch's own (booking_service.tutor_commitments) -- so a run
    never stops halfway on an assignment the Hub would refuse.
    """
    tutors = {account.username: account for account in User.objects.filter(username__in=[t.username for t in TUTORS])}
    own = {
        booking_id
        for booking_type in TYPES
        for booking_id in booking_model(booking_type).objects.filter(lead_id__in=seed_leads).values_list('pk', flat=True)
    }
    busy = []
    for spec in plan:
        tutor = tutors.get(spec.tutor.username)
        if tutor is None:
            continue  # _check_seeded_tutors names it.
        starts_at, ends_at = slot_instants(spec.local_date, spec.local_time)
        if any(conflict.id not in own for conflict in tutor_commitments(tutor, starts_at, ends_at)):
            busy.append(f'{spec.tutor.full_name} at {TYPE_LABELS[spec.booking_type]} {spec.local_time:%H:%M}')
    if busy:
        problems.append(
            f"Already teaching at a planned time, so the Hub would refuse these assignments: {', '.join(busy)}. "
            'This seed never moves a tutor\'s classes or bookings.'
        )


def _check_tutors(config, problems):
    for spec in TUTORS:
        account = User.objects.filter(username=spec.username).first()
        email = spec.email(config.tutor_email_domain)
        if account is None:
            if User.objects.filter(email__iexact=email).exists():
                problems.append(f'{email} already belongs to an account that is not {spec.username}.')
        elif account.role != RoleChoices.TUTOR or not account.is_active or account.deactivated_at is not None:
            problems.append(f'{spec.username} exists but is not an active tutor; it is never changed here.')
        link = config.meet_links[spec.key]
        holders = User.objects.filter(tutor_meet_link=link).exclude(username=spec.username)
        if holders.exists():
            problems.append(f"The Meet link for {spec.key} is already another tutor's permanent link.")


# ------------------------------------------------------------- the run

@dataclass
class Failure:
    subject: str
    code: str
    message: str


@dataclass
class SeedReport:
    tutors_created: int = 0
    tutors_existing: int = 0
    meet_links_set: int = 0
    meet_links_unchanged: int = 0
    booking_links_issued: list = field(default_factory=list)
    families_created: int = 0
    families_existing: int = 0
    bookings_created: dict = field(default_factory=lambda: {booking_type: 0 for booking_type in TYPES})
    bookings_existing: dict = field(default_factory=lambda: {booking_type: 0 for booking_type in TYPES})
    tutors_assigned: int = 0
    assignments_unchanged: int = 0
    failures: list = field(default_factory=list)
    complete_slot_groups: int = 0
    verification_problems: list = field(default_factory=list)
    # Historical mode: what it read before and after the run, and found unchanged.
    historical: bool = False
    other_bookings_checked: int = 0
    leads_checked: int = 0
    # A batch: its id, its planned slot groups, and how many rows of the other
    # seed data it compared before and after the run (existing_seed_rows).
    batch: str = None
    planned_slot_groups: int = 0
    existing_seed_checked: dict = field(default_factory=dict)

    def fail(self, subject, code, message):
        self.failures.append(Failure(subject, code or 'ERROR', message or ''))


class SeedRefused(Exception):
    def __init__(self, problems):
        super().__init__('; '.join(problems))
        self.problems = problems


def _refuse_unless_dev(config, allow_local):
    """Each run checks the stack itself, whoever calls it: the command's check is never the only one."""
    refused = environment_problems(config, allow_local)
    if refused:
        raise SeedRefused(refused)


class AdminApi:
    """
    The Hub's API, called in-process as ``admin``: the same URL routing,
    middleware, permission classes, validation and audit as a request the
    Hub sends, with the administrator already signed in.
    """

    def __init__(self, admin):
        # A test utility by name, but only a client: imported here, not at module load.
        from rest_framework.test import APIClient

        self.client = APIClient()
        self.client.force_authenticate(user=admin)
        self.host = api_host()

    def post(self, path, body):
        return self._send('post', path, body)

    def put(self, path, body):
        return self._send('put', path, body)

    def _send(self, method, path, body):
        response = getattr(self.client, method)(path, body, format='json', secure=True, HTTP_HOST=self.host)
        try:
            answer = response.json()
        except (TypeError, ValueError):
            answer = {}
        return response.status_code, answer if isinstance(answer, dict) else {}


def api_host():
    """A host this process's ALLOWED_HOSTS accepts, for AdminApi's requests."""
    hosts = [host.lstrip('.') for host in settings.ALLOWED_HOSTS if host and host != '*']
    for preferred in ('localhost', 'testserver'):
        if preferred in hosts:
            return preferred
    return hosts[0] if hosts else 'localhost'


def seed(config, plan, checked, api=None, allow_local=False):
    """Create what ``plan`` needs and does not exist yet; ``checked`` is a preflight with no problems."""
    _refuse_unless_dev(config, allow_local)
    report = SeedReport()
    api = api or AdminApi(checked.admin)
    tokens = _booking_link_tokens(checked.bde, report)
    tutors = {}
    for spec in TUTORS:
        tutor = _ensure_tutor(api, spec, config, report)
        if tutor is not None:
            tutors[spec.key] = tutor
    if len(tutors) != len(TUTORS):
        report.fail('Bookings', 'TUTORS_NOT_READY', 'No booking was made: every tutor must be ready first.')
        return report
    assign = _assign_through_api(api)
    for spec in plan:
        _ensure_booking(spec, tokens, tutors, report, book=lambda request: create_booking(request), assign=assign)
    report.complete_slot_groups, report.verification_problems = verify(config, plan, checked.bde)
    return report


def seed_historical(config, plan, checked, allow_local=False):
    """
    Historical mode's run: ``plan`` (build_historical_plan) booked through
    create_booking and assigned through assign_tutor, both as of
    ``checked.as_of`` -- a historical preflight with no problems -- then read
    back (verify) and checked against what the run must leave as it was: the
    same students' bookings on other dates, and their leads.
    """
    _refuse_unless_dev(config, allow_local)
    if checked.as_of is None or checked.problems:
        raise SeedRefused(checked.problems or ['Historical mode needs preflight(..., historical=True) first.'])
    as_of = checked.as_of
    report = SeedReport(historical=True)
    tokens = _booking_link_tokens(checked.bde, report)
    tutors = {spec.key: User.objects.get(username=spec.username) for spec in TUTORS}
    lead_ids = seed_lead_ids(plan)
    elsewhere_before, leads_before = bookings_elsewhere(lead_ids, config.target_date), lead_rows(lead_ids)

    def book(request):
        return create_booking(request, now=as_of)

    assign = _assign_as_of(checked.admin, as_of)
    for spec in plan:
        _ensure_booking(spec, tokens, tutors, report, book=book, assign=assign)
    report.complete_slot_groups, report.verification_problems = verify(config, plan, checked.bde)
    report.other_bookings_checked, report.leads_checked = len(elsewhere_before), len(leads_before)
    if bookings_elsewhere(lead_ids, config.target_date) != elsewhere_before:
        report.verification_problems.append('A booking of these students on another date changed during the run.')
    if lead_rows(lead_ids) != leads_before:
        report.verification_problems.append("A reused student's lead changed during the run.")
    return report


def _booking_link_tokens(bde, report):
    before = active_links_by_type(bde)
    links = {link.booking_type: link for link in links_for(bde)}
    report.booking_links_issued = [TYPE_LABELS[booking_type] for booking_type in TYPES if booking_type not in before]
    return {booking_type: links[booking_type].token for booking_type in TYPES}


def _ensure_tutor(api, spec, config, report):
    tutor = User.objects.filter(username=spec.username).first()
    if tutor is None:
        status_code, answer = api.post(reverse('team:list'), {
            'username': spec.username,
            'email': spec.email(config.tutor_email_domain),
            'full_name': spec.full_name,
            'role': RoleChoices.TUTOR.value,
            # Never shown or kept: a tutor who should sign in gets an admin's password reset.
            'temporary_password': secrets.token_urlsafe(32),
        })
        if status_code != 201:
            report.fail(spec.full_name, answer.get('error'), answer.get('message') or f'HTTP {status_code}')
            return None
        tutor = User.objects.get(pk=answer['id'])
        report.tutors_created += 1
    else:
        report.tutors_existing += 1

    link = config.meet_links[spec.key]
    if tutor.tutor_meet_link == link:
        report.meet_links_unchanged += 1
        return tutor
    status_code, answer = api.put(reverse('team:meet-link', args=[tutor.pk]), {'tutor_meet_link': link})
    if status_code != 200:
        report.fail(f'{spec.full_name} Meet link', answer.get('error'), answer.get('message') or f'HTTP {status_code}')
        return None
    report.meet_links_set += 1
    tutor.refresh_from_db()
    return tutor


def seed_batch(config, plan, checked, allow_local=False):
    """
    A batch's run: ``plan`` (build_batch_plan) booked through create_booking,
    each booking then given its planned tutor -- by the real clock through the
    Hub's Assign as the administrator, or with --historical both as of
    ``checked.as_of`` -- then read back (verify, _outside_plan) and checked
    against what it must leave exactly as it was: the other seed data
    (existing_seed_rows). ``checked`` is the batch's preflight, with no problems.
    """
    _refuse_unless_dev(config, allow_local)
    if config.batch is None or checked.problems:
        raise SeedRefused(checked.problems or ['seed_batch needs a configuration that names a batch.'])
    as_of = checked.as_of
    report = SeedReport(batch=config.batch)
    tokens = _booking_link_tokens(checked.bde, report)
    tutors = {spec.key: User.objects.get(username=spec.username) for spec in TUTORS}
    before = existing_seed_rows(config.batch)
    if as_of is None:
        assign = _assign_through_api(AdminApi(checked.admin))

        def book(request):
            return create_booking(request)
    else:
        assign = _assign_as_of(checked.admin, as_of)

        def book(request):
            return create_booking(request, now=as_of)

    for spec in plan:
        _ensure_booking(spec, tokens, tutors, report, book=book, assign=assign, batch=config.batch)
    report.planned_slot_groups = len(slot_groups(plan))
    report.complete_slot_groups, report.verification_problems = verify(config, plan, checked.bde, config.batch)
    report.verification_problems += _outside_plan(config, plan)
    report.existing_seed_checked = {name: len(rows) for name, rows in before.items()}
    if existing_seed_rows(config.batch) != before:
        report.verification_problems.append(
            "The other seed data -- the earlier seeds' leads and bookings, or the six tutors -- changed during the run."
        )
    return report


def _assign_as_of(admin, as_of):
    """
    Assignment through assign_tutor as of ``as_of``: the Hub's Assign
    (BookingTutorView) is assign_tutor by the real clock, which refuses an
    ended slot (SlotEnded). Its permission, accounts.assign_booking_tutor, is
    checked in preflight.
    """
    def assign(booking, tutor):
        try:
            assign_tutor(booking, tutor, actor=admin, now=as_of)
        except BookingError as exc:
            return exc.code, exc.message
        return None
    return assign


def _assign_through_api(api):
    """Assignment as the Hub's Assign makes it: PUT /api/bookings/<type>/<id>/tutor/ as the administrator."""
    def assign(booking, tutor):
        status_code, answer = api.put(
            reverse('booking_management:tutor', args=[PATH_SEGMENTS[booking.booking_type], booking.pk]),
            {'tutor_id': str(tutor.pk)},
        )
        if status_code != 200:
            return answer.get('error'), answer.get('message') or f'HTTP {status_code}'
        return None
    return assign


def _ensure_booking(spec, tokens, tutors, report, book, assign, batch=None):
    """
    ``spec`` booked (``book``: create_booking, which finds a booking it made
    already) and given its tutor (``assign``: None once assigned, else the
    refusal's code and message), each counted in ``report``; its lead marked
    as seed data -- of ``batch``, for a batch.
    """
    payload = spec.payload(tokens[spec.booking_type])
    # The public booking endpoint's own steps (public_views.PublicBookingCreateView), less its service key and rate limit.
    serializer = SeedBookingSerializer(data=payload, context={'booking_type': spec.booking_type})
    if not serializer.is_valid():
        report.fail(spec.label, 'VALIDATION_ERROR', json.dumps(serializer.errors))
        return
    valid = serializer.validated_data
    lead_existed = Lead.objects.filter(phone_key=spec.phone_key, student_name_key=spec.student_key).exists()
    try:
        # A batch marks its lead in the transaction that books it, so it never leaves one unmarked (own_lead).
        with transaction.atomic() if batch else nullcontext():
            booking, created = book(BookingRequest(
                booking_type=spec.booking_type,
                date=valid['date'],
                time=valid['time'],
                parent_name=valid['parent_name'],
                phone_dial_code=valid['phone']['dial_code'],
                phone_number=valid['phone']['number'],
                student_name=valid['student_name'],
                school=valid['school'],
                student_class=valid['student_class'],
                syllabus=valid['syllabus'],
                country=valid['country'],
                display_time=valid['display_time'],
                ref=payload['ref'],
                student_timezone=payload['student_timezone'],
            ))
            if batch:
                mark_lead(booking.lead_id, batch)
    except BookingError as exc:
        report.fail(spec.label, exc.code, exc.message)
        return
    except InvalidLeadDetails as exc:
        report.fail(spec.label, 'VALIDATION_ERROR', exc.message)
        return

    if lead_existed:
        report.families_existing += 1
    else:
        report.families_created += 1
    (report.bookings_created if created else report.bookings_existing)[spec.booking_type] += 1
    if not batch:
        mark_lead(booking.lead_id)

    tutor = tutors[spec.tutor.key]
    if booking.assigned_tutor_id == tutor.pk:
        report.assignments_unchanged += 1
        return
    refusal = assign(booking, tutor)
    if refusal is not None:
        report.fail(f'{spec.label} -> {spec.tutor.full_name}', *refusal)
        return
    report.tutors_assigned += 1


def mark_lead(lead_id, batch=None):
    """
    Tag a seeded lead in ``source_details`` -- and with ``batch``'s id, for a
    batch -- once (the Hub shows only its utm_* keys).
    """
    lead = Lead.objects.only('source_details').get(pk=lead_id)
    details = lead.source_details if isinstance(lead.source_details, dict) else {}
    marks = {SEED_MARKER_KEY: SEED_MARKER, **({SEED_BATCH_KEY: batch} if batch else {})}
    if any(details.get(key) != value for key, value in marks.items()):
        Lead.objects.filter(pk=lead_id).update(source_details={**details, **marks})


def seed_lead_ids(plan, batch=None):
    planned = {spec.phone_key: spec.student_key for spec in plan}
    leads = Lead.objects.filter(phone_key__in=planned).only('phone_key', 'student_name_key', 'source_details')
    return {lead.pk for lead in leads if own_lead(lead, planned, batch)}


def _outside_plan(config, plan):
    """A batch's bookings where its plan has none -- another date or slot time -- as problems."""
    leads = seed_lead_ids(plan, config.batch)
    planned = set(slot_groups(plan))
    stray = sorted(
        f'{TYPE_LABELS[booking_type]} {row.slot.local_date} {row.slot.local_time:%H:%M}'
        for booking_type in TYPES
        for row in booking_model(booking_type).objects.filter(lead_id__in=leads, status__in=HOLDS_SEAT).select_related('slot')
        if row.slot.local_date != config.target_date or (booking_type, row.slot.local_time) not in planned
    )
    return [f"This batch's students hold bookings outside its plan: {', '.join(stray)}."] if stray else []


def existing_seed_rows(batch):
    """
    Every column of the seed data that is not ``batch``'s -- every other
    seed-marked lead (the first seed's and other batches'), all of their
    bookings, and the six tutors -- which a batch must leave exactly as it was.
    """
    lead_ids = [lead.pk for lead in Lead.objects.filter(source_details__has_key=SEED_MARKER_KEY)
                if lead_batch(lead) not in (None, batch)]
    rows = {'bookings': {}, 'leads': {}, 'tutors': {}}
    for booking_type in TYPES:
        for row in booking_model(booking_type).objects.filter(lead_id__in=lead_ids).values():
            rows['bookings'][(booking_type, row.pop('id'))] = row
    for row in Lead.objects.filter(pk__in=lead_ids).values():
        rows['leads'][row.pop('id')] = row
    for row in User.objects.filter(username__in=[spec.username for spec in TUTORS]).values():
        rows['tutors'][row.pop('id')] = row
    return rows


def fingerprint():
    """
    Read-only: for each group of seed rows -- the six tutors; each batch's
    leads (DEFAULT_BATCH for the first seed's); each batch's bookings by type
    and date -- (rows, SHA-256 of every column of them). Taken before and after
    a run, every group the run left alone keeps its line exactly.
    """
    groups = {'tutors': list(User.objects.filter(username__in=[spec.username for spec in TUTORS]).values())}
    by_batch = {}
    for lead in Lead.objects.filter(source_details__has_key=SEED_MARKER_KEY):
        name = lead_batch(lead)
        if name is not None:
            by_batch.setdefault(name, []).append(lead.pk)
    for name, lead_ids in by_batch.items():
        groups[f'leads [{name}]'] = list(Lead.objects.filter(pk__in=lead_ids).values())
        for booking_type in TYPES:
            model = booking_model(booking_type)
            columns = [column.attname for column in model._meta.concrete_fields]
            for row in model.objects.filter(lead_id__in=lead_ids).values(*columns, 'slot__local_date'):
                day = row.pop('slot__local_date')
                groups.setdefault(f'bookings [{name}] {TYPE_LABELS[booking_type]} {day}', []).append(row)
    return {name: (len(rows), _digest(rows)) for name, rows in sorted(groups.items())}


def _digest(rows):
    text = json.dumps(sorted(rows, key=lambda row: str(row['id'])), sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def bookings_elsewhere(lead_ids, local_date):
    """Every column of every booking these leads hold on a date other than ``local_date``, by (type, id)."""
    rows = {}
    for booking_type in TYPES:
        bookings = booking_model(booking_type).objects.filter(lead_id__in=lead_ids).exclude(slot__local_date=local_date)
        for row in bookings.values():
            rows[(booking_type, row.pop('id'))] = row
    return rows


def lead_rows(lead_ids):
    """Every column of these leads, by id -- their source_details without the seed's own marker."""
    rows = {}
    for row in Lead.objects.filter(pk__in=lead_ids).values():
        details = row.get('source_details')
        if isinstance(details, dict):
            row['source_details'] = {key: value for key, value in details.items() if key != SEED_MARKER_KEY}
        rows[row.pop('id')] = row
    return rows


def verify(config, plan, bde, batch=None):
    """
    (complete slot groups, problems) read back from the database: each slot
    the plan books (slot_groups) holds exactly the plan's bookings there --
    three in each of the first seed's 30 -- each taught by its planned tutor,
    a different one each, with that tutor's Meet link, and attributed to the
    BDE; and no tutor teaches two overlapping bookings.
    """
    leads = seed_lead_ids(plan, batch)
    accounts = {account.username: account for account in User.objects.filter(
        username__in=[spec.username for spec in TUTORS])}
    problems = []
    complete = 0
    for (booking_type, local_time), specs in slot_groups(plan).items():
        model = booking_model(booking_type)
        expected = {accounts[spec.tutor.username].pk for spec in specs if spec.tutor.username in accounts}
        rows = list(model.objects.filter(
            slot__booking_type=booking_type, slot__local_date=config.target_date, slot__local_time=local_time,
            status__in=HOLDS_SEAT, lead_id__in=leads,
        ).select_related('assigned_tutor'))
        issues = []
        if len(rows) != len(specs):
            issues.append(f'{len(rows)} of {len(specs)} bookings')
        tutor_ids = [row.assigned_tutor_id for row in rows]
        if set(tutor_ids) != expected or len(set(tutor_ids)) != len(tutor_ids):
            issues.append('not taught by its planned tutors, a different one each')
        if any(row.assigned_tutor and row.tutor_meet_link != row.assigned_tutor.tutor_meet_link for row in rows):
            issues.append("a booking lacks its tutor's Meet link")
        if any(row.attributed_bde_id != bde.pk for row in rows):
            issues.append('a booking is not attributed to the BDE')
        if issues:
            problems.append(f"{TYPE_LABELS[booking_type]} {local_time:%H:%M}: {'; '.join(issues)}.")
        else:
            complete += 1
    for username, account in accounts.items():
        taught = sorted(
            (row.slot.starts_at, row.slot.ends_at)
            for model in map(booking_model, TYPES)
            for row in model.objects.filter(
                assigned_tutor=account, slot__local_date=config.target_date, status__in=HOLDS_SEAT,
            ).select_related('slot')
        )
        if any(later_start < earlier_end for (_s, earlier_end), (later_start, _e) in zip(taught, taught[1:])):
            problems.append(f'{username} teaches overlapping bookings on {config.target_date}.')
    return complete, problems
