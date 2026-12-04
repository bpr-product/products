"""Gmail write adapter. Only the approved action service can call this adapter."""
import base64
import re
from email.message import EmailMessage
from email.utils import make_msgid
import httpx
from backend.source.service.actions.email import EmailDraft, address


class DeliveryError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def send_mail(token, sender, draft):
    """Send exactly one approved plain-text message; never retry a write.

    Gmail's send endpoint does not guarantee idempotency. Network timeouts,
    malformed success responses and server errors are therefore UNKNOWN, not
    safe-to-retry failures. No token, address, body or response text is logged.
    """
    try:
        values = EmailDraft.model_validate(draft).checked()
        message = EmailMessage()
        message['From'] = address(sender)
        message['To'] = values['to']
        message['Subject'] = values['subject']
        message['Message-ID'] = make_msgid()
        message.set_content(values['body'])
        payload = {'raw': base64.urlsafe_b64encode(message.as_bytes()).decode('ascii')}
    except (ValueError, TypeError):
        raise DeliveryError('failed', 'The email draft is invalid. Nothing was sent.') from None
    try:
        response = httpx.post('https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
                              headers={'Authorization': 'Bearer ' + token}, json=payload,
                              timeout=20, follow_redirects=False)
        print('[HUSH ACTION] gmail_send_response', {'status': response.status_code}, flush=True)
    except httpx.HTTPError:
        raise DeliveryError('unknown', 'Delivery could not be confirmed. Check Gmail Sent before sending again.') from None
    if response.status_code in (400, 401, 403, 404, 429):
        raise DeliveryError('failed', 'Gmail rejected the send request. Check the connection and permissions.')
    if response.status_code != 200:
        raise DeliveryError('unknown', 'Delivery could not be confirmed. Check Gmail Sent before sending again.')
    try:
        message_id = response.json()['id']
        if not isinstance(message_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', message_id):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise DeliveryError('unknown', 'Gmail returned an unexpected receipt. Check Gmail Sent before sending again.') from None
    return message_id
