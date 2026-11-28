# DEV booking test data seeder

`manage.py seed_dev_bookings` fills a DEV stack with one day of realistic
Demo and Diagnostic bookings, so the Admin Hub, the BDE Hub and the booking
pages can be checked against a full calendar. It is for DEV only and refuses
anything that looks like production.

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
  partway carries on from where it stopped. One case is different: if you
  cancel a seeded booking in the Hub, the next run books that student again,
  because the application lets a cancelled booking's student book again.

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

`target_date` is optional and defaults to `2026-12-06`. The six `meet_links`
are required: the run stops when any is missing, malformed or shared, and it
never makes one up.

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

## Tests

```sh
docker compose run --rm --no-deps -T -v "$PWD/backend:/app" --entrypoint python backend \
  manage.py test bookings.tests_seed_dev_bookings
```
