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
  payload through BookingRequestSerializer, then booking_service.create_booking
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
"""
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

from accounts.authz import has_app_permission
from accounts.meet_links import InvalidMeetLink, canonical_meet_link
from accounts.models import RoleChoices

from . import dev_seed_data as data
from .booking_service import BookingError, BookingRequest, create_booking
from .leads import InvalidLeadDetails, name_key, normalize_phone
from .models import HOLDS_SEAT, SLOT_CAPACITY, BookingSlot, BookingType, Lead, SlotTime, booking_model
from .public_serializers import CLASSES, BookingRequestSerializer
from .scheduling import booking_window, slot_instants
from .services import active_links_by_type, links_for, owns_booking_links

User = get_user_model()

SEED_MARKER_KEY = 'dev_seed'
SEED_MARKER = 'dev-booking-seed'
TUTOR_USERNAME_PREFIX = 'devseed_'
DEFAULT_TUTOR_EMAIL_DOMAIN = 'example.com'
# The date seeded when the configuration names none: a Sunday. Bookable only
# while the Indian date is 29 November to 5 December 2026 (booking_window).
DEFAULT_TARGET_DATE = date(2026, 12, 6)

# The booking pages' slots: 07:30 to 21:30 Indian time, one hour each (the last ends at 22:30).
SLOT_TIMES = tuple(time(hour, 30) for hour in range(7, 22))
PER_SLOT = 3
TYPES = (BookingType.DEMO, BookingType.DIAGNOSTIC)
PATH_SEGMENTS = {BookingType.DEMO: 'demo', BookingType.DIAGNOSTIC: 'diagnostic'}
TYPE_LABELS = {BookingType.DEMO: 'Demo', BookingType.DIAGNOSTIC: 'Diagnostic'}

# Permissions the administrator's requests need: Team writes and tutor assignment.
ADMIN_PERMISSIONS = ('accounts.manage_team', 'accounts.assign_booking_tutor')

CONFIG_KEYS = {
    'target_date', 'expected_hub_host', 'admin_email', 'bde_email', 'tutor_email_domain', 'phone_numbers',
    'meet_links',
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
    # Region code -> PER_REGION national numbers.
    numbers: dict
    # Tutor key -> Meet link in its stored form.
    meet_links: dict


class ConfigInvalid(Exception):
    def __init__(self, problems):
        super().__init__('; '.join(problems))
        self.problems = problems


def parse_config(raw):
    """A SeedConfig from the operator's JSON object, or ConfigInvalid naming every problem."""
    if not isinstance(raw, dict):
        raise ConfigInvalid(['The configuration must be a JSON object.'])
    problems = []
    unknown = sorted(set(raw) - CONFIG_KEYS)
    if unknown:
        problems.append(f"Unknown configuration keys: {', '.join(unknown)}.")

    target_date = None
    try:
        target_date = datetime.strptime(str(raw.get('target_date', DEFAULT_TARGET_DATE.isoformat())), '%Y-%m-%d').date()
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

    numbers = _parse_numbers(raw.get('phone_numbers'), problems)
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
    )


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
            problems.append(
                f'{where}: {region.dial_code} numbers here are national numbers of {region.number_hint} '
                f'(without {region.dial_code}); not valid: {", ".join(map(str, bad[:5]))}.'
            )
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
    problems: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def preflight(config, plan, now=None):
    """Every prerequisite of the run, checked before anything is written; ``problems`` empty when it may go."""
    checked = Checked()
    checked.admin = _check_admin(config, checked.problems)
    checked.bde = _check_bde(config, checked.problems, checked.notes)
    _check_window(config, now, checked.problems)
    _check_schedule(checked.problems)
    seed_leads = _check_numbers(plan, checked.problems)
    _check_slots(config, seed_leads, checked.problems)
    _check_tutors(config, checked.problems)
    return checked


def _active_account(email):
    return User.objects.filter(email__iexact=email).first()


def _check_admin(config, problems):
    admin = _active_account(config.admin_email)
    if admin is None:
        problems.append(f'No account has the admin email {config.admin_email}.')
        return None
    if not admin.is_active or admin.deactivated_at is not None:
        problems.append(f'The admin account {config.admin_email} is deactivated.')
    if admin.must_change_password:
        problems.append(f'The admin account {config.admin_email} must change its temporary password first.')
    lacking = [perm for perm in ADMIN_PERMISSIONS if not has_app_permission(admin, perm)]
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


def _check_numbers(plan, problems):
    """The ids of the leads this seed made already; a planned number another lead holds is a problem."""
    planned = {spec.phone_key: spec.student_key for spec in plan}
    if len(planned) != len(plan):
        problems.append('The configured phone numbers repeat: every booking needs a number of its own.')
    seed_leads = set()
    foreign = []
    for lead in Lead.objects.filter(phone_key__in=planned):
        if lead.student_name_key == planned[lead.phone_key]:
            seed_leads.add(lead.pk)
        else:
            foreign.append(lead.phone_key)
    if foreign:
        problems.append(
            f'{len(foreign)} configured phone number(s) already belong to leads that are not this seed '
            f"({', '.join(sorted(foreign)[:5])}{', ...' if len(foreign) > 5 else ''}). "
            'Choose other controlled test numbers: existing leads are never touched.'
        )
    return seed_leads


def _check_slots(config, seed_leads, problems):
    for booking_type in TYPES:
        model = booking_model(booking_type)
        slots = BookingSlot.objects.filter(
            booking_type=booking_type, local_date=config.target_date, local_time__in=SLOT_TIMES,
        )
        for slot in slots:
            label = f'{TYPE_LABELS[booking_type]} {slot.local_date} {slot.local_time:%H:%M}'
            if slot.closed_at is not None:
                problems.append(f'{label} is closed. Reopen it with manage.py booking_schedule reopen, or the Hub.')
                continue
            others = model.objects.filter(slot=slot, status__in=HOLDS_SEAT).exclude(lead_id__in=seed_leads).count()
            free = min(slot.capacity, SLOT_CAPACITY) - others
            if free < PER_SLOT:
                problems.append(
                    f'{label}: {others} other booking(s) already hold its seats, leaving {max(free, 0)} of '
                    f'{PER_SLOT}. This seed never moves or cancels existing bookings.'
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

    def fail(self, subject, code, message):
        self.failures.append(Failure(subject, code or 'ERROR', message or ''))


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


def seed(config, plan, checked, api=None):
    """Create what ``plan`` needs and does not exist yet; ``checked`` is a preflight with no problems."""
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
    for spec in plan:
        _ensure_booking(api, spec, tokens, tutors, report)
    report.complete_slot_groups, report.verification_problems = verify(config, plan, checked.bde)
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


def _ensure_booking(api, spec, tokens, tutors, report):
    payload = spec.payload(tokens[spec.booking_type])
    # The public booking endpoint's own steps (public_views.PublicBookingCreateView), less its service key and rate limit.
    serializer = BookingRequestSerializer(data=payload, context={'booking_type': spec.booking_type})
    if not serializer.is_valid():
        report.fail(spec.label, 'VALIDATION_ERROR', json.dumps(serializer.errors))
        return
    valid = serializer.validated_data
    lead_existed = Lead.objects.filter(phone_key=spec.phone_key, student_name_key=spec.student_key).exists()
    try:
        booking, created = create_booking(BookingRequest(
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
    mark_lead(booking.lead_id)

    tutor = tutors[spec.tutor.key]
    if booking.assigned_tutor_id == tutor.pk:
        report.assignments_unchanged += 1
        return
    status_code, answer = api.put(
        reverse('booking_management:tutor', args=[PATH_SEGMENTS[spec.booking_type], booking.pk]),
        {'tutor_id': str(tutor.pk)},
    )
    if status_code != 200:
        report.fail(f'{spec.label} -> {spec.tutor.full_name}', answer.get('error'),
                    answer.get('message') or f'HTTP {status_code}')
        return
    report.tutors_assigned += 1


def mark_lead(lead_id):
    """Tag a seeded lead in ``source_details`` (the Hub shows only its utm_* keys), once."""
    lead = Lead.objects.only('source_details').get(pk=lead_id)
    details = lead.source_details if isinstance(lead.source_details, dict) else {}
    if details.get(SEED_MARKER_KEY) != SEED_MARKER:
        Lead.objects.filter(pk=lead_id).update(source_details={**details, SEED_MARKER_KEY: SEED_MARKER})


def seed_lead_ids(plan):
    planned = {spec.phone_key: spec.student_key for spec in plan}
    return {
        lead.pk for lead in Lead.objects.filter(phone_key__in=planned).only('phone_key', 'student_name_key')
        if lead.student_name_key == planned[lead.phone_key]
    }


def verify(config, plan, bde):
    """
    (complete slot groups, problems) read back from the database: each of the
    30 slots holds three of this seed's bookings, taught by its type's three
    tutors, each with its tutor's Meet link and attributed to the BDE, and no
    tutor teaches two overlapping bookings.
    """
    leads = seed_lead_ids(plan)
    accounts = {account.username: account for account in User.objects.filter(
        username__in=[spec.username for spec in TUTORS])}
    problems = []
    complete = 0
    for booking_type in TYPES:
        model = booking_model(booking_type)
        expected = {accounts[spec.username].pk for spec in TUTORS
                    if spec.booking_type == booking_type and spec.username in accounts}
        for local_time in SLOT_TIMES:
            rows = list(model.objects.filter(
                slot__booking_type=booking_type, slot__local_date=config.target_date, slot__local_time=local_time,
                status__in=HOLDS_SEAT, lead_id__in=leads,
            ).select_related('assigned_tutor'))
            issues = []
            if len(rows) != PER_SLOT:
                issues.append(f'{len(rows)} of {PER_SLOT} bookings')
            tutor_ids = [row.assigned_tutor_id for row in rows]
            if set(tutor_ids) != expected or len(set(tutor_ids)) != len(tutor_ids):
                issues.append('not taught by its three tutors, one each')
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
