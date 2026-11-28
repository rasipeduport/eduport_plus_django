"""
    python manage.py seed_dev_bookings --config PATH [--historical] [--apply] [--allow-local]

DEV test data: one date's 45 Demo and 45 Diagnostic bookings, three in each
of the 15 slots, taught by six test tutors, each booking with its own
student and parent -- made through the application's own booking, Team and
assignment paths (bookings.dev_seed). Without --apply only the checks run and
nothing is written. Safe to run again: what exists is found, not duplicated.

--historical seeds today or a recent day the booking pages no longer offer,
reusing the normal run's tutors and students, booked as of the day before.
See docs/dev-booking-seeder.md.
"""
import json
from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from bookings import dev_seed


class Command(BaseCommand):
    help = 'Seed a DEV stack with one date of Demo and Diagnostic test bookings (docs/dev-booking-seeder.md).'

    def add_arguments(self, parser):
        parser.add_argument('--config', required=True, help='The JSON configuration file.')
        parser.add_argument('--historical', action='store_true',
                            help='Seed today or a recent past date, as of the day before (default 2026-11-29).')
        parser.add_argument('--apply', action='store_true', help='Create the data; without it nothing is written.')
        parser.add_argument('--allow-local', action='store_true',
                            help='Accept a local stack (HUB_URL on localhost) as the target.')

    def handle(self, *args, **options):
        historical, allow_local = options['historical'], options['allow_local']
        config = self._config(options['config'], historical)
        refused = dev_seed.environment_problems(config, allow_local=allow_local)
        if refused:
            raise CommandError(self._listed('This is not a DEV stack this seed may write to', refused))

        plan = dev_seed.build_historical_plan(config) if historical else dev_seed.build_plan(config)
        checked = dev_seed.preflight(config, plan, historical=historical)
        for note in checked.notes:
            self.stdout.write(f'Note: {note}')
        if checked.problems:
            raise CommandError(self._listed('Missing prerequisites', checked.problems))
        self._plan(config, plan, checked)

        if not options['apply']:
            self.stdout.write(self.style.SUCCESS(
                'Dry run: every check passed and nothing was written. Run again with --apply to create the data.'
            ))
            return

        try:
            if historical:
                report = dev_seed.seed_historical(config, plan, checked, allow_local=allow_local)
            else:
                report = dev_seed.seed(config, plan, checked, allow_local=allow_local)
        except dev_seed.SeedRefused as exc:
            raise CommandError(self._listed('The run refused to start', exc.problems))
        self._report(report)
        problems = len(report.failures) + len(report.verification_problems)
        if problems:
            raise CommandError(
                f'{problems} problem(s), listed above. Fix the cause and run the same command again: '
                'what was created is kept and nothing is duplicated.'
            )
        self.stdout.write(self.style.SUCCESS(
            f'Done: {len(plan)} bookings in {report.complete_slot_groups} complete slot groups.'
        ))

    def _config(self, path, historical):
        try:
            with open(path, encoding='utf-8') as handle:
                raw = json.load(handle)
        except OSError as exc:
            raise CommandError(f'Cannot read {path}: {exc.strerror}.')
        except json.JSONDecodeError as exc:
            raise CommandError(f'{path} is not valid JSON: {exc}.')
        try:
            return dev_seed.parse_config(raw, historical=historical)
        except dev_seed.ConfigInvalid as exc:
            raise CommandError(self._listed('The configuration is incomplete', exc.problems))

    @staticmethod
    def _listed(title, problems):
        lines = '\n'.join(f'  - {problem}' for problem in problems)
        return f'{title}. Nothing was written.\n{lines}'

    def _plan(self, config, plan, checked):
        regions = Counter((spec.booking_type, spec.region.label) for spec in plan)
        self.stdout.write(f'Target date: {config.target_date} (Indian time), {len(dev_seed.SLOT_TIMES)} slots per type.')
        if checked.as_of is not None:
            self.stdout.write(
                f'Historical mode: booked and assigned as of {checked.as_of:%Y-%m-%d %H:%M} Indian time, the last '
                'day the booking pages offered this date; every other rule applies as it does today.'
            )
            self.stdout.write(
                'Reusing the six seeded tutors and their Meet links unchanged, and the same 90 students and parents, '
                'each booked for the type the normal run did not give them.'
            )
        for booking_type in dev_seed.TYPES:
            label = dev_seed.TYPE_LABELS[booking_type]
            mix = ', '.join(f'{regions[(booking_type, region.label)]} {region.label}' for region in dev_seed.REGIONS)
            tutors = ', '.join(spec.full_name for spec in dev_seed.TUTORS if spec.booking_type == booking_type)
            count = sum(1 for spec in plan if spec.booking_type == booking_type)
            self.stdout.write(f'{label}: {count} bookings ({mix}), taught by {tutors}.')

    def _report(self, report):
        write = self.stdout.write
        label = dev_seed.TYPE_LABELS
        write('')
        if report.historical:
            write('Tutors: 6 reused as they are (none created, no Meet link changed).')
        else:
            write(f'Tutors: {report.tutors_created} created, {report.tutors_existing} already there.')
            write(f'Meet links: {report.meet_links_set} set, {report.meet_links_unchanged} already set '
                  '(each checked by the application\'s Google Meet link validator; supplied by the operator).')
        if report.booking_links_issued:
            write(f"BDE booking links issued: {', '.join(report.booking_links_issued)}.")
        write(f'Students and parents (one lead each): {report.families_created} created, '
              f'{report.families_existing} {"reused" if report.historical else "already there"}.')
        for booking_type in dev_seed.TYPES:
            write(f'{label[booking_type]} bookings: {report.bookings_created[booking_type]} created, '
                  f'{report.bookings_existing[booking_type]} already there.')
        write(f'Tutor assignments: {report.tutors_assigned} made, {report.assignments_unchanged} already in place.')
        write(f'Slot groups complete (3 bookings, 3 different tutors): {report.complete_slot_groups} of '
              f'{len(dev_seed.TYPES) * len(dev_seed.SLOT_TIMES)}.')
        if report.historical:
            write(f'Compared before and after the run (any change is listed below): {report.other_bookings_checked} '
                  f'bookings of these students on other dates, {report.leads_checked} reused leads.')
        if report.failures:
            write(self.style.ERROR(f'Failed ({len(report.failures)}):'))
            for failure in report.failures:
                write(f'  - {failure.subject}: {failure.code} {failure.message}')
        if report.verification_problems:
            write(self.style.ERROR('Verification problems:'))
            for problem in report.verification_problems:
                write(f'  - {problem}')
