"""Simulate sends without logging recipients or message content."""
import logging

from ..models import MessageStatus
from .base import SendResult, WhatsAppProvider

logger = logging.getLogger(__name__)


class ConsoleProvider(WhatsAppProvider):
    name = 'console'

    def send(self, message, timeout):
        logger.info('WhatsApp (console, not sent): message %s.', message.message_id)
        return SendResult(accepted=True, status=MessageStatus.SENT, provider_message_id=f'console-{message.message_id}')
