"""SMTP adapter. Never log verification links or passwords."""
import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr
from backend.source.utils import config
from backend.source.service.accounts.security import app_origin
from backend.source.utils.encryption import CredentialStore,CredentialError

logger = logging.getLogger(__name__)

class DeliveryError(RuntimeError):
    pass


def validate_settings():
    origin = app_origin()
    if not config.SMTP_HOST or not config.MAIL_FROM:
        raise DeliveryError('Email delivery is not configured.')
    if not 1<=config.SMTP_PORT<=65535 or '@' not in parseaddr(config.MAIL_FROM)[1] or any(c in config.MAIL_FROM for c in '\r\n'):
        raise DeliveryError('Invalid email sender configuration.')
    if config.SMTP_SECURITY not in ('starttls','tls','local'):
        raise DeliveryError('Invalid SMTP security configuration.')
    if config.SMTP_SECURITY == 'local' and (origin.startswith('https:') or config.SMTP_HOST not in ('localhost','127.0.0.1','::1')):
        raise DeliveryError('Unencrypted SMTP is limited to a local development mail catcher.')
    try:CredentialStore()
    except CredentialError:raise DeliveryError('Configure a valid CREDENTIAL_KEYS encryption key for email delivery.') from None
    if bool(config.SMTP_USERNAME) != bool(config.SMTP_PASSWORD):
        raise DeliveryError('SMTP credentials are incomplete.')


def send(email, subject, text, link=None, action=None, message_id=None):
    validate_settings()
    message = EmailMessage()
    message['From'] = config.MAIL_FROM
    message['To'] = email
    message['Subject'] = subject
    if message_id:message['Message-ID']=message_id
    message.set_content(text + ('\n\n'+link if link else '')+'\n\nIf you did not request this, you can ignore this message or contact support.')
    button = f'<p><a style="display:inline-block;padding:12px 22px;background:#1b1e27;color:white;border-radius:8px;text-decoration:none" href="{html.escape(link,quote=True)}">{html.escape(action or "Continue")}</a></p>' if link else ''
    message.add_alternative(f'<div style="max-width:520px;margin:auto;padding:28px;font:16px/1.6 Arial,sans-serif;color:#1b1e27"><p style="letter-spacing:3px;font:600 20px Georgia,serif">HUSH</p><h1 style="font:26px Georgia,serif">{html.escape(subject)}</h1><p>{html.escape(text)}</p>{button}<hr><p style="color:#646b7e;font-size:13px">If you did not request this, you can ignore this message or contact support.</p></div>', subtype='html')
    try:
        cls = smtplib.SMTP_SSL if config.SMTP_SECURITY == 'tls' else smtplib.SMTP
        kwargs = {'context':ssl.create_default_context()} if config.SMTP_SECURITY == 'tls' else {}
        with cls(config.SMTP_HOST,config.SMTP_PORT,timeout=8,**kwargs) as smtp:
            if config.SMTP_SECURITY == 'starttls':
                smtp.starttls(context=ssl.create_default_context())
            if config.SMTP_USERNAME:
                smtp.login(config.SMTP_USERNAME,config.SMTP_PASSWORD)
            smtp.send_message(message)
    except (OSError,smtplib.SMTPException,ValueError):
        logger.warning('Account email delivery failed')
        raise DeliveryError('Email could not be delivered. Try again shortly.') from None


