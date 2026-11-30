"""
The templates Meta must approve before WhatsApp messages can go out -- the
eight parent messages, in the wording Eduport Plus sends them (the latest version
of each MessageTemplate), written the way Meta wants them:

    manage.py whatsapp_templates               show each: its Meta name, language, text and parameters
    manage.py whatsapp_templates --json        the exact JSON body of Meta's create-template call, for each
    manage.py whatsapp_templates --status      ask Meta where each stands (needs the WABA id and token)
    manage.py whatsapp_templates --submit      submit those Meta does not have yet, for review

--submit is the one command here that writes to Meta's side: it creates
templates in the WhatsApp Business Account of COMMUNICATIONS_META_WABA_ID, for
Meta to review. It never sends a message to anyone. Templates Meta already has
are left as they are, and Meta may take minutes to days to review.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from communications import meta_ops
from communications.providers import meta_api


class Command(BaseCommand):
    help = 'Show, check and submit the WhatsApp templates Meta must approve.'

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true', help='Print each template as Meta\'s create-template JSON.')
        parser.add_argument('--status', action='store_true', help='Ask Meta where each template stands.')
        parser.add_argument('--submit', action='store_true', help='Submit the templates Meta does not have yet.')

    def handle(self, *args, **options):
        expected = meta_ops.expected_templates()
        if not expected:
            raise CommandError('There are no message templates (run migrate).')
        if options['status'] or options['submit']:
            self._remote(expected, submit=options['submit'])
            return
        for item in expected:
            if item.broken:
                self.stdout.write(self.style.ERROR(f'{item.key} (version {item.version}): {" ".join(item.problems)}'))
                continue
            if options['json']:
                self.stdout.write(json.dumps({'template': item.key, 'POST': item.payload}, indent=2, ensure_ascii=False))
                continue
            self._show(item)

    def _show(self, item):
        ref, component = item.ref, item.payload['components'][0]
        self.stdout.write(self.style.MIGRATE_HEADING(f'\n{item.key} (version {item.version})'))
        self.stdout.write(f'  Meta name ....... {ref.name}')
        self.stdout.write(f'  language ........ {ref.language}')
        self.stdout.write(f'  category ........ {item.payload["category"]}')
        self.stdout.write(f'  parameters ({ref.parameter_format}) .. {", ".join(ref.parameters) or "none"}')
        for problem in item.problems:
            self.stdout.write(self.style.ERROR(f'  PROBLEM: {problem}'))
        self.stdout.write('  body:')
        for line in component['text'].splitlines():
            self.stdout.write(f'    {line}')

    def _remote(self, expected, submit):
        config = meta_api.MetaConfig.from_settings()
        problems = config.sending_problems()
        if problems or not config.waba_id:
            raise CommandError(' '.join(problems) or 'COMMUNICATIONS_META_WABA_ID is not set.')
        try:
            states = meta_ops.template_states(expected, config)
        except meta_ops.MetaOpsError as exc:
            raise CommandError(str(exc)) from None
        failed = 0
        for item, status in states:
            if item.broken:
                failed += 1
                self.stdout.write(self.style.ERROR(f'{item.key}: not submitted -- {" ".join(item.problems)}'))
                continue
            line = f'{item.ref.name} [{item.ref.language}]'
            if status:
                self.stdout.write(f'{line}: {status}')
                continue
            if not submit:
                self.stdout.write(self.style.WARNING(f'{line}: not submitted'))
                continue
            if item.problems:
                failed += 1
                self.stdout.write(self.style.ERROR(f'{line}: not submitted -- {" ".join(item.problems)}'))
                continue
            try:
                answer = meta_ops.submit(item, config)
            except meta_ops.MetaOpsError as exc:
                failed += 1
                self.stdout.write(self.style.ERROR(f'{line}: {exc}'))
                continue
            self.stdout.write(self.style.SUCCESS(
                f'{line}: submitted, Meta says {answer.get("status", "?")} (id {answer.get("id", "?")})'))
        if failed:
            raise CommandError(f'{failed} template(s) were not submitted.')
