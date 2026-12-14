"""
Is WhatsApp messaging ready? Run after setting the environment (and any time
something looks wrong):

    manage.py whatsapp_check              settings, the safety gate, and -- with
                                          Meta credentials -- Meta's own view of the sending
                                          number and of the six automated templates
    manage.py whatsapp_check --offline    the same without any call to Meta

Nothing is ever sent to a parent, and the access token is never printed.
It exits with an error when the configuration chosen -- provider `meta` -- cannot
send as set (a missing token, a template not approved), whether or not sending
is switched on yet, so it can gate a deployment. With the shipped settings
(provider `none`) there is nothing to be wrong, and it reports Ready.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from communications import meta_ops, outbox, safety
from communications.models import Message
from communications.overview import message_status_counts
from communications.providers import PROVIDERS, meta_api, meta_templates
from communications.sending import STUCK_AFTER

class Command(BaseCommand):
    help = 'Check the WhatsApp messaging configuration, and optionally Meta\'s view of it.'

    def add_arguments(self, parser):
        parser.add_argument('--offline', action='store_true', help='Make no call to Meta.')

    def handle(self, *args, **options):
        failures = []
        self._settings(failures)
        if settings.COMMUNICATIONS_WHATSAPP_PROVIDER.strip().lower() == 'meta' and not options['offline']:
            self._meta(failures)
        self._backlog()
        if failures:
            raise CommandError('Not ready: ' + ' | '.join(failures))
        self.stdout.write(self.style.SUCCESS('Ready.'))

    # ------------------------------------------------------------ parts

    def _heading(self, text):
        self.stdout.write(f'\n{self.style.MIGRATE_HEADING(text)}')

    def _settings(self, failures):
        self._heading('Settings')
        provider = settings.COMMUNICATIONS_WHATSAPP_PROVIDER.strip().lower()
        self.stdout.write(f'  provider ............ {provider if provider in PROVIDERS else "invalid"}')
        self.stdout.write(f'  sending enabled ..... {settings.COMMUNICATIONS_SENDING_ENABLED}')
        every = settings.COMMUNICATIONS_ALLOW_ALL_RECIPIENTS
        listed = len([entry for entry in settings.COMMUNICATIONS_RECIPIENT_ALLOWLIST if entry.strip()])
        self.stdout.write(f'  recipients .......... {"EVERY number (production)" if every else f"allow-list of {listed}"}')
        timeout = settings.COMMUNICATIONS_PROVIDER_TIMEOUT
        self.stdout.write(f'  provider timeout .... {timeout if type(timeout) is int and timeout in safety.TIMEOUT_RANGE else "invalid"}')
        if provider == 'meta':
            config = meta_api.MetaConfig.from_settings()
            self.stdout.write(f'  access token ........ {"set" if config.access_token else "NOT SET"}')
            self.stdout.write(f'  phone number id ..... {"set" if config.phone_number_id else "NOT SET"}')
            self.stdout.write(f'  WABA id ............. {"set" if config.waba_id else "not set (only template checks need it)"}')
            version = config.api_version
            language = settings.COMMUNICATIONS_META_TEMPLATE_LANGUAGE
            parameter_format = settings.COMMUNICATIONS_META_PARAMETER_FORMAT
            self.stdout.write(f'  API version ......... {version if meta_api.VERSION.fullmatch(version) else "invalid"}')
            self.stdout.write(f'  template language ... {language if meta_templates.LANGUAGE_CODE.fullmatch(language or "") else "invalid"}')
            self.stdout.write(f'  parameter format .... {parameter_format if parameter_format in meta_templates.PARAMETER_FORMATS else "invalid"}')
        problems = safety.configuration_problems()
        for check_id, problem in problems:
            held = safety.blocks_sending(check_id)
            style = self.style.ERROR if held else self.style.WARNING
            self.stdout.write(style(f'  {check_id}: {problem}'))
            if held:
                failures.append(f'{check_id}: {problem}')
        block = safety.sending_block_for_all()
        if block:
            self.stdout.write(f'  gate ................ closed ({block.label})')
        else:
            self.stdout.write(self.style.SUCCESS('  gate ................ open: due messages are sent'))
        if settings.COMMUNICATIONS_SENDING_ENABLED and not every and not listed:
            self.stdout.write(self.style.WARNING(
                '  Sending is on but the allow-list is empty and not every number is allowed: nothing will go.'))

    def _meta(self, failures):
        self._heading('Meta (read-only calls)')
        config = meta_api.MetaConfig.from_settings()
        if config.sending_problems():
            self.stdout.write('  skipped: the sending settings above are incomplete.')
            return
        try:
            number = meta_ops.sending_number(config)
        except meta_ops.MetaOpsError as exc:
            self.stdout.write(self.style.ERROR(f'  sending number: {exc}'))
            failures.append('Meta did not accept the access token and phone number id')
            return
        self.stdout.write(self.style.SUCCESS(
            f'  sending number ...... {number.get("display_phone_number", "?")} '
            f'({number.get("verified_name", "?")}), quality {number.get("quality_rating", "?")}, '
            f'verification {number.get("code_verification_status", "?")}'))
        if not config.waba_id:
            self.stdout.write('  templates ........... not checked (COMMUNICATIONS_META_WABA_ID is not set)')
            failures.append('COMMUNICATIONS_META_WABA_ID is required to check template approvals online')
            return
        if config.waba_problem():
            failures.append(config.waba_problem())
            return
        try:
            states = meta_ops.template_states(config=config)
        except meta_ops.MetaOpsError as exc:
            self.stdout.write(self.style.ERROR(f'  templates: {exc}'))
            failures.append('Meta did not list the templates')
            return
        for item, status in states:
            if item.broken:
                self.stdout.write(self.style.ERROR(f'  {item.key} ..... cannot be mapped: {" ".join(item.problems)}'))
                failures.append(f'template {item.key} cannot be mapped')
                continue
            usable = status == meta_ops.APPROVED
            text = f'  {item.ref.name} [{item.ref.language}] ..... {status or "NOT SUBMITTED"}'
            self.stdout.write(self.style.SUCCESS(text) if usable else self.style.WARNING(text))
            if not usable:
                failures.append(f'template {item.ref.name} is {status or "not submitted"}')

    def _backlog(self):
        self._heading('Messages now')
        self.stdout.write('  by status ........... ' + message_status_counts(Message.objects.all()))
        stuck = Message.objects.filter(claimed_at__lt=timezone.now() - STUCK_AFTER).count()
        self.stdout.write(f'  stuck sends ......... {stuck}')
        health = outbox.health()
        self.stdout.write(f'  outbox .............. {health["counts"]}; oldest unfinished '
                          f'{health["oldest_unfinished_age_seconds"]} s; stuck {health["stuck"]}')
