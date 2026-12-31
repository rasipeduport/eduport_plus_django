# DEV booking test data seeder

`manage.py seed_dev_bookings` fills a DEV stack with one day of realistic
Demo and Diagnostic bookings, so the Admin Hub, the BDE Hub and the booking
pages can be checked against a full calendar. It is for DEV only and refuses
anything that looks like production. Its `--historical` mode seeds today or a
recent past day, which the booking pages no longer offer; see
[Historical mode](#historical-mode---historical). A config that names a
`batch` seeds a further, separate batch of fresh students from four
countries; see [Batches](#batches-a-configs-batch).

Code: `backend/bookings/dev_seed.py` (logic), `backend/bookings/dev_seed_data.py`
(names and schools), `backend/bookings/management/commands/seed_dev_bookings.py`
(the command), `backend/bookings/tests_seed_dev_bookings.py` (tests).

## What it creates

For the target date: **Sunday 6 December 2026** by default, or the config's
`target_date` when it names another:

| | Demo | Diagnostic |
|---|---|---|
| Slots (Indian time) | 15: 07:30 to 21:30, one hour each | the same 15 |
| Bookings per slot | 3, one per Demo tutor | 3, one per Diagnostic tutor |
| Bookings | 45 (23 India, 22 UAE) | 45 (22 India, 23 UAE) |
| Tutors | Demo Tutor 1, 2, 3 | Diagnostic Tutor 1, 2, 3 |

- **6 tutors**, with usernames `devseed_demo_tutor_1` … `devseed_diagnostic_tutor_3`
  and emails `devseed.demo.tutor.1@<tutor_email_domain>`. Each one has its own
  permanent Google Meet link. Every tutor teaches one booking per slot, one
  after another, so no tutor has two bookings at the same time.
- **90 students, each with a parent.** In this application a booking's student
  and parent are held together in one **lead**: parent name, student name,
  phone, school, class, syllabus, country and time zone. There is no separate
  Parent table, and `students.Student` is only for enrolled students, so the
  seeder creates no `Student` rows. Indian students get Indian names, `+91`,
  `India` and `Asia/Kolkata`. UAE students get Emirati, Arab and international
  names, `+971`, `United Arab Emirates` and `Asia/Dubai`. Demo bookings are
  CBSE, since that is all the Demo page offers. Diagnostic bookings mix CBSE,
  ICSE, IGCSE, IB and Others. Classes run from 5 to 10. `display_time` is the
  slot in the student's own time zone, as the booking page sends it, for
  example `06:00 am - 07:00 am` for 07:30 IST in Dubai.
- **90 bookings.** All of them are attributed to one BDE through that BDE's
  booking links, and each is assigned to its tutor by one Admin.

## How it uses the application

The seeder never inserts a booking or an account directly into the database:

- **Bookings** follow the public booking endpoint's own steps
  (`PublicBookingCreateView`). The page's payload goes through
  `BookingRequestSerializer` and then `booking_service.create_booking`, with
  the BDE's link token as `ref`. Slot capacity, the booking window, lead
  matching, BDE attribution, time zones and communication planning are all
  that function's work. The only parts skipped are the endpoint's service key
  and its rate limit of 10 bookings an hour per IP.
- **Tutors** are created through `POST /api/team/`, and their links are set
  through `PUT /api/team/<id>/meet-link/`. **Assignments** go through
  `PUT /api/bookings/<type>/<id>/tutor/`, the endpoint behind the Hub's
  Assign button. These are the Hub's own endpoints, called in-process as the
  configured Admin, so their permission checks, validation, tutor-conflict
  checks and activity log all apply.
- If the application refuses a booking (slot full, tutor busy and so on), the
  refusal is reported with its code. The seeder never forces one through.

## Safety

- **DEV only.** The run stops before writing anything when any of these is
  true:
  - `STRIPE_LIVE_MODE` is on.
  - The database host or name, or the Celery broker URL, contains `prod`.
  - The `HUB_URL` host differs from the config's `expected_hub_host`.
  - The `HUB_URL` host has no `dev` in it.
  - `COMMUNICATIONS_SENDING_ENABLED` is on.

  A `localhost` Hub needs `--allow-local`.
- **Dry run by default.** Without `--apply`, only the checks run and nothing
  is written.
- **No messages, emails or payments.** WhatsApp is the only channel these
  bookings could reach, and the run refuses while sending is on. Tutor
  creation sends no email, and nothing here touches Stripe.
- **Existing data is never changed or deleted.** The run stops in any of
  these cases:
  - A configured phone number already belongs to a lead that is not this
    seed's.
  - A target slot is closed, or other bookings already hold its seats.
  - A `devseed_` username exists but is not an active tutor.
  - A Meet link is already another tutor's.
- **Marker.** Seeded leads carry `source_details["dev_seed"] = "dev-booking-seed"`.
  The Hub shows only the `utm_*` keys of that field, so the marker stays out of
  the UI. Seeded tutors' usernames start with `devseed_`.
- **Idempotent and resumable.** A tutor is found again by username, a student
  and parent by phone number and student name, and a booking by its lead and
  slot. Running the command again creates nothing new. A run that stopped
  partway carries on from where it stopped. Two cases are different:
  - If you cancel a seeded booking in the Hub, the next run books that student
    again, because the application lets a cancelled booking's student book
    again.
  - If you change a seeded booking's tutor by hand, the next run assigns the
    planned tutor back, unless the application refuses (for example, once the
    booking has started).

## Prerequisites (on DEV)

1. **The code is deployed.** DEV builds from the `dev` branch, so merge this
   branch into `dev` and redeploy before running.
2. **The booking date is in the booking window.** The pages take bookings
   from tomorrow through six days later, in Indian time. The default date,
   Sunday 6 December 2026, can therefore only be seeded while the Indian date
   is 29 November to 5 December 2026. On 6 December or later, set another
   `target_date` in the config. Outside the window the checks stop the run and
   name the dates that would work.
3. **The schedule is set.** All 15 times must be active for both booking
   types (a fresh DEV database has none):
   ```sh
   python manage.py booking_schedule set demo 07:30 08:30 09:30 10:30 11:30 12:30 13:30 14:30 15:30 16:30 17:30 18:30 19:30 20:30 21:30 --apply
   python manage.py booking_schedule set diagnostic 07:30 08:30 09:30 10:30 11:30 12:30 13:30 14:30 15:30 16:30 17:30 18:30 19:30 20:30 21:30 --apply
   ```
4. **An Admin account** that holds `accounts.manage_team` and
   `accounts.assign_booking_tutor` (the Admin role has both) and has no
   temporary password still waiting to be changed.
5. **An active BDE account.** If it has no Demo or Diagnostic booking link
   yet, the run issues one, exactly as the BDE Hub's Booking links page does.
6. **Six real Google Meet links**, one per tutor. The application has no
   Google Meet or Calendar integration, so links cannot be generated here.
   Create each one in Google Meet (`meet.google.com` → *New meeting* → *Create
   a meeting for later*) or in Google Calendar, then paste it into the config.
   The application's own validator checks each link's form
   (`https://meet.google.com/abc-defg-hij`). Whether the room exists can only
   be confirmed by opening the link.
7. **90 controlled test phone numbers**: 45 Indian (10 digits, starting with
   6–9) and 45 UAE (9 digits, starting with 5). Use numbers your team owns or
   has reserved for testing. Booking needs no OTP, so the numbers never need
   to answer.
8. **`COMMUNICATIONS_SENDING_ENABLED` is off.** `docker-compose.dev.yml` pins
   it off. Keep it off until the seeded date has passed: each booking's
   acknowledgement and confirmation messages stay pending until their slot
   starts.

No new environment variables are needed. The run reads the stack's own
`HUB_URL`, `STRIPE_LIVE_MODE`, `COMMUNICATIONS_SENDING_ENABLED`, `DB_*` and
`CELERY_BROKER_URL`.

## Configuration

A JSON file. The phone numbers are national numbers, without the country code.
Each region takes either `{"first": "<number>"}`, which uses that number and
the 44 after it, or `{"numbers": [45 numbers]}`.

`target_date` is optional: it defaults to `2026-12-06`, or to `2026-11-29`
with `--historical`. The six `meet_links` are required in the normal mode:
the run stops when any is missing, malformed or shared, and it never makes
one up. With `--historical`, `meet_links` may be left out.

```json
{
  "target_date": "2026-12-06",
  "expected_hub_host": "hub-dev.eduportplus.com",
  "admin_email": "<DEV admin's email>",
  "bde_email": "<DEV BDE's email>",
  "tutor_email_domain": "example.com",
  "phone_numbers": {
    "india": {"first": "<10-digit number>"},
    "uae": {"first": "<9-digit number starting with 5>"}
  },
  "meet_links": {
    "demo_tutor_1": "https://meet.google.com/<code>",
    "demo_tutor_2": "https://meet.google.com/<code>",
    "demo_tutor_3": "https://meet.google.com/<code>",
    "diagnostic_tutor_1": "https://meet.google.com/<code>",
    "diagnostic_tutor_2": "https://meet.google.com/<code>",
    "diagnostic_tutor_3": "https://meet.google.com/<code>"
  }
}
```

`tutor_email_domain` is optional and defaults to `example.com`, a domain
reserved for examples, so the tutors' addresses can never reach anyone.

## Running it

In Dokploy, open a terminal on the DEV **backend** container. Write the
config to a file, for example with `cat > /tmp/dev-seed.json`, then run:

```sh
# 1. Checks only: lists every missing prerequisite and writes nothing.
python manage.py seed_dev_bookings --config /tmp/dev-seed.json

# 2. Create the data.
python manage.py seed_dev_bookings --config /tmp/dev-seed.json --apply
```

The report lists:

- tutors created or already there;
- Meet links set;
- BDE booking links issued;
- students and parents (leads) created or already there;
- Demo and Diagnostic bookings created or already there;
- tutor assignments made;
- slot groups complete, out of 30;
- every failed booking, with the application's refusal code and message;
- any verification problem found when the data is read back.

The command exits non-zero when anything is missing or failed. After fixing
the cause, run the same command again.

## Afterwards

- The worker plans each booking's communication steps, as for any booking, so
  the BDE's follow-ups show the 90 bookings. Their messages wait unsent.
- The seeded tutors' temporary passwords are random and are never shown. To
  sign in as one, use the Hub's Team page → *Reset password*.
- Nothing is ever deleted. To clear the data later, cancel the bookings in the
  Hub, then deactivate the tutors from Team. Team refuses to deactivate a
  tutor who still has upcoming bookings.

## Historical mode (`--historical`)

Use this mode to test a day that is under way or already over: **Sunday 29
November 2026** by default, or the config's `target_date`. The booking pages
only offer dates from tomorrow through six days on, so the normal mode cannot
book today or a past day.

### How it books a past date

The mode books and assigns **as of 12:00 noon IST on the day before the
date**, the last day the booking pages offered it. It hands that moment as
the clock (`now`) to the application's own `booking_service.create_booking`
and `booking_service.assign_tutor`. Both functions already accept a clock.
The web endpoints never pass one: the booking pages and the Hub's Assign
button always use the real time. No application code is changed, so the
pages' date window and every production check stay exactly as they are.

The earlier clock decides only two things, the same two any booking made at
that moment would have met:

- **The booking window.** As of the day before, the date was "tomorrow".
- **Assign's slot-ended check.** On the real clock, the Hub refuses to change
  the tutor of a slot that has ended (`SLOT_ENDED`).

Everything else is checked exactly as for a real booking:

- the slot times on offer;
- slot capacity and closed slots;
- one live booking per child per booking type, with no overlapping times;
- the phone number's daily booking limit, counted on the real clock;
- BDE attribution through the BDE's link;
- the student's time zone;
- tutor conflicts;
- how the booking's messages are planned. They are planned as of that moment
  and are all due before the slot starts, so none of them can go out
  afterwards.

### What it reuses

- **The six tutors, unchanged.** They must already exist; this mode creates
  none. It never changes a Meet link, because a new link is copied to the
  tutor's live bookings, including the 6 December ones. `meet_links` may be
  left out of the config. If it is given, it must match the tutors' current
  links.
- **The same 90 students and parents**, from the same config phone numbers.
  Each one is booked for the other type:

  | Booked on 6 December | Gets on 29 November |
  |---|---|
  | Demo (45 students) | a Diagnostic |
  | Diagnostic (45 students) | a Demo |

  This is not a choice. A child may hold one live booking per type, and the
  6 December bookings stay live until 6 December, so the application refuses
  a second booking of the same type (`LEAD_ALREADY_BOOKED`). The seeder never
  works around that rule.

  A 29 November Demo is booked as CBSE, the only syllabus the Demo page
  offers. The student's lead keeps its own syllabus, because the application
  never overwrites a lead's syllabus.

### What it leaves alone

Before and after the run, it reads every column of these students' bookings
on other dates and every column of their leads. Any difference is reported
as a problem. It deletes nothing and cancels or moves no booking.

### What you will see

- **Lead status.** A lead's status (BDE *My Leads*, Admin *Leads*) shows its
  soonest booking that is still to come. Until each 29 November slot ends,
  that student shows the 29 November booking, for example "Diagnostic
  booked", and *Next booking* points to it. Once the slot has ended with no
  Start, the 6 December booking decides again, for example "Demo booked".
  Lead pages list both bookings.
- **Past slots** show *Not started*. Their tutors can no longer press Start.
  Slots later today can be started as usual.
- **Created times.** Each booking's created time and history show when the
  run happened, not the noon-the-day-before moment. That moment only drives
  the checks above and the message plan.
- **Communication tasks.** Within five minutes, the worker's expiry job
  closes the tasks of slots that have passed. They close as Missed, except
  the pre-activity call reminder, which closes as Done. The job also cancels
  those slots' unsent messages as expired.

### Prerequisites

1. The normal mode has run for some date (here 6 December), so the six tutors
   exist with their Meet links.
2. Use the same config file, so the phone numbers and names match the
   students already seeded. Set `target_date` to `2026-11-29`, or leave it
   out.
3. The admin holds `accounts.assign_booking_tutor`. Historical mode does not
   need `accounts.manage_team`.
4. Every 29 November slot has its 3 seats free of other bookings. As in the
   normal mode, the run stops if not.
5. The date is today or up to 30 days ago, Indian time. A coming date is
   refused: use the normal mode for it.

### Running it

```sh
python manage.py seed_dev_bookings --config /tmp/dev-seed.json --historical            # checks only
python manage.py seed_dev_bookings --config /tmp/dev-seed.json --historical --apply    # create
```

Running it again creates nothing new, and an interrupted run carries on where
it stopped.

It refuses production in exactly the same way as the normal mode. On top of
that, `seed_historical()` checks the environment again itself, so even code
that calls it directly, bypassing the command, cannot run it against
production.

## Batches (a config's `batch`)

A batch is a further, separate set of test bookings beside the first seed's
180. It never reuses or changes them, apart from teaching through the same six
tutors. Name the batch in the config with `batch`, an id of 3 to 48 lowercase
letters, digits and hyphens. Every lead the batch makes carries that id.

### What a batch creates

- **Its slots.** Only the **active** slot times of `slot_range`, both ends
  included, for Demo and Diagnostic. Nothing is booked outside the range.
- **Variable occupancy.** One to three bookings per slot, in a fixed
  rotation along the day: Demo 1, 2, 3, 1, …; Diagnostic one step ahead,
  2, 3, 1, 2, …. A slot never gets more than its capacity or more than there
  are tutors.
- **A different tutor for each booking in a slot.** The tutor that takes a
  slot's first booking rotates from slot to slot, so the three tutors of each
  type share the day.
- **Fresh students and parents.** Booking N is Test Student N, Test Parent N
  and Test School N, numbered in booking order: Demo slots first, then
  Diagnostic.
- **Four countries in turn.** Booking 1 is India, 2 the UAE, 3 Oman, 4
  Bahrain, 5 India, and so on. Each booking takes its country's next
  configured number. Country names, dial codes and time zones are the booking
  pages' own:

  | Country | Dial code | Time zone | National number |
  |---|---|---|---|
  | India | +91 | Asia/Kolkata | 10 digits, starting 6–9 |
  | United Arab Emirates | +971 | Asia/Dubai | 9 digits, starting 5 |
  | Oman | +968 | Asia/Muscat | 8 digits, starting 7 or 9 |
  | Bahrain | +973 | Asia/Bahrain | 8 digits, starting 3, 63 or 66 |

  Each booking's `display_time` is its slot in the student's own zone, as the
  booking page sends it.
- **Example.** From 09:30 to 19:30 with all eleven slots active, a batch makes
  21 Demo and 23 Diagnostic bookings: 44 students, 11 per country.

The same config and the same active schedule always give the same plan. The
dry run prints it slot by slot.

### How it books

A batch books through the same path as the normal mode
(`BookingRequestSerializer`, less its letters-only names because a batch
numbers its students, then `create_booking`, with the BDE's link token). It
assigns tutors through the Hub's Assign endpoint, as the config's
admin, by the real clock.

With `--historical`, it books and assigns as of 12:00 noon IST on the day
before the date, the same mechanism as
[Historical mode](#historical-mode---historical). Use this once the date has
come: the booking pages never offer today.

A batch reuses the six tutors as they are. It creates none and never changes
a Meet link. `meet_links` may be left out of the config; if given, it must
match. The admin needs only `accounts.assign_booking_tutor`.

### What stops a batch before it writes anything

- A config without `target_date` or `slot_range`. A batch has no defaults.
- A badly formatted number, or too few numbers for a country.
- A configured number that belongs to **any** other lead. That includes the
  first seed's students, another batch's "Test Student N", and a lead made by
  hand with the same number and name. A batch only ever continues with leads
  that carry its own id, and it marks each lead in the same transaction that
  books it.
- A planned slot that is closed, or without free seats for the bookings the
  plan puts there.
- One of the six tutors already teaching at a time the plan gives them.
- Everything the normal mode refuses: production settings, WhatsApp sending
  on, a date outside the booking window, a missing account or permission.

After the run, it reads back every planned slot and checks that the batch's
students hold no booking outside the plan. It also compares every column of
the other seed data (the first seed's leads and their bookings, and the six
tutors) before and after the run, and reports any difference.

### Example config (3 December 2026)

```json
{
  "batch": "dec-03-four-country",
  "target_date": "2026-12-03",
  "slot_range": {"from": "09:30", "to": "19:30"},
  "expected_hub_host": "hub-dev.eduportplus.com",
  "admin_email": "suhair@gmail.com",
  "bde_email": "testbde@gmail.com",
  "phone_numbers": {
    "india": {"first": "<10-digit number>"},
    "uae": {"first": "<9-digit number starting with 5>"},
    "oman": {"first": "<8-digit number starting with 7 or 9>"},
    "bahrain": {"first": "<8-digit number starting with 3>"}
  }
}
```

Use controlled test numbers for every country, as for the first seed. A
country takes `{"first": …}` (that number and the ones after it) or
`{"numbers": [...]}` (at least as many as the batch books there).

### Running it, and checking the earlier data stays unchanged

```sh
python manage.py seed_dev_bookings --fingerprint > /tmp/before.txt     # read-only
python manage.py seed_dev_bookings --config /tmp/dec-03.json            # dry run
python manage.py seed_dev_bookings --config /tmp/dec-03.json --apply
python manage.py seed_dev_bookings --fingerprint > /tmp/after.txt
diff /tmp/before.txt /tmp/after.txt
```

Once the date has come, add `--historical` to the dry run and the apply.

`--fingerprint` only reads. It prints one line per group of seed rows: the
six tutors, each batch's leads, and each batch's bookings by type and date,
each with a row count and a SHA-256 of every column. The `diff` must show
only added lines, the new batch's. Every line for 29 November, 6 December,
`leads [default]` and `tutors` must be byte-identical. Take the two
fingerprints close together: anything that changes seed rows in the
meantime also changes a line. That includes staff confirming a parent on a
seeded booking, and a seeded tutor signing in (which updates their last
login).

Running a batch again creates nothing new, and an interrupted run carries on
where it stopped.

## Tests

```sh
docker compose run --rm --no-deps -T -v "$PWD/backend:/app" --entrypoint python backend \
  manage.py test bookings.tests_seed_dev_bookings
```
