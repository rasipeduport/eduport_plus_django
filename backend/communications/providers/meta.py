"""Send approved templates through the Meta WhatsApp Cloud API."""
import logging

from django.conf import settings

from ..models import MessageStatus
from . import meta_api, meta_templates
from .base import SendResult, WhatsAppProvider, valid_provider_message_id

logger = logging.getLogger(__name__)

PROVIDER_NAME = 'meta'
ACCEPTANCE_STATUSES = ('accepted', 'paused', 'held_for_quality_assessment')


class MetaCloudProvider(WhatsAppProvider):
    """Send approved templates and return the synchronous acceptance or refusal."""
    name = PROVIDER_NAME

    def configuration_problems(self):
        problems = meta_api.MetaConfig.from_settings().sending_problems()
        if settings.COMMUNICATIONS_META_PARAMETER_FORMAT not in meta_templates.PARAMETER_FORMATS:
            problems.append('COMMUNICATIONS_META_PARAMETER_FORMAT must be "named" or "positional".')
        if not meta_templates.LANGUAGE_CODE.fullmatch(settings.COMMUNICATIONS_META_TEMPLATE_LANGUAGE or ''):
            problems.append('COMMUNICATIONS_META_TEMPLATE_LANGUAGE must be a Meta language code such as "en" or "en_GB".')
        return problems

    def send(self, message, timeout):
        """
        Send the approved template ``message`` maps onto (meta_templates) and
        return what Meta did with it. A message that cannot be mapped, or that
        Meta refused for good, is a final SendResult; one Meta refused for a
        reason of the moment, or an operator's to mend, is retryable; a call
        that may have reached Meta raises, for an unknown outcome
        (communications.sending).
        """
        config = meta_api.MetaConfig.from_settings()
        problems = self.configuration_problems()
        if problems:
            return SendResult(accepted=False, error_code='NOT_CONFIGURED', error_message=' '.join(problems)[:1000],
                              retryable=True)
        try:
            payload = meta_templates.send_payload(message)
        except meta_templates.TemplateMappingError:
            return SendResult(accepted=False, error_code='TEMPLATE_MAPPING',
                              error_message='Check the WhatsApp template mapping.')
        try:
            answer = meta_api.call('POST', f'{config.phone_number_id}/messages', config, json=payload, timeout=timeout)
        except meta_api.NotSent as exc:
            logger.warning('WhatsApp (Meta): message %s not sent, no connection: %s', message.message_id, exc)
            return SendResult(accepted=False, error_code='NETWORK_ERROR', error_message=str(exc), retryable=True)
        return self._result(answer, message)

    def _result(self, answer, message):
        status, body = answer.status, answer.body
        if 200 <= status < 300:
            if (not isinstance(body, dict) or body.keys() & {'error', 'errors'}
                    or body.get('success', True) is not True or body.get('messaging_product', 'whatsapp') != 'whatsapp'):
                raise meta_api.MetaApiError('Meta returned an incomplete or contradictory success response.')
            messages = body.get('messages')
            # Each request has one recipient. Additional entries or conflicting outcomes cannot be attributed safely.
            if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict):
                raise meta_api.MetaApiError('Meta returned an incomplete or contradictory success response.')
            entry = messages[0]
            wamid = entry.get('id')
            state = entry.get('message_status', 'accepted')
            if (not valid_provider_message_id(wamid) or state not in ACCEPTANCE_STATUSES
                    or entry.keys() & {'error', 'errors'} or entry.get('success', True) is not True):
                raise meta_api.MetaApiError('Meta did not confirm acceptance with a valid message ID.')
            if state != 'accepted':
                logger.warning('WhatsApp (Meta): message %s accepted but %s -- its template needs attention.',
                               message.message_id, state)
            return SendResult(accepted=True, status=MessageStatus.SENT, provider_message_id=wamid)

        # A request or gateway timeout leaves open whether Meta processed the POST.
        if status in (408, 504) or not 400 <= status < 600:
            raise meta_api.MetaApiError(f'Meta returned HTTP {status} without a definite send outcome.')
        if isinstance(body, dict) and (
            body.keys() & {'messages', 'contacts', 'id', 'message_id', 'message_status', 'errors'}
            or body.get('success') is True
        ):
            raise meta_api.MetaApiError('Meta returned send result fields alongside an HTTP error.')
        error = meta_api.error_of(answer)
        if error is not None:
            code = meta_api.error_code(error)
            if code is None or not isinstance(error.get('message'), str) or not error['message'].strip():
                raise meta_api.MetaApiError('Meta returned an incomplete Graph error.')
            retryable, operator = meta_api.classify(code)
            if status >= 500 and not retryable:
                # A server error whose code does not say the message was refused: Meta may have taken it.
                raise meta_api.MetaApiError(f'Meta answered HTTP {status} with code {code}, which does not '
                                            'say whether the message was refused.')
            if operator:
                logger.error('WhatsApp (Meta) refused message %s for a reason only an operator can fix -- '
                             'code %s.', message.message_id, code)
            else:
                logger.warning('WhatsApp (Meta) refused message %s -- code %s%s.', message.message_id, code,
                               ' (will be tried again)' if retryable else '')
            reason = 'Check the Meta credentials or template setup.' if operator else 'Meta refused the send.'
            return SendResult(accepted=False, error_code=code, error_message=reason, retryable=retryable)
        if status == 429 and answer.empty:
            return SendResult(accepted=False, error_code='HTTP_429', error_message='Meta asked us to slow down.',
                              retryable=True)
        if 400 <= status < 500 and answer.empty:
            return SendResult(accepted=False, error_code=f'HTTP_{status}',
                              error_message=f'Meta refused the call (HTTP {status}).')
        raise meta_api.MetaApiError(f'Meta returned HTTP {status} without a readable refusal.')
