"""Plan an email, never execute it. The model has no credentials or send authority."""
import json
import re
from pydantic import BaseModel, ConfigDict, Field
from email_validator import validate_email, EmailNotValidError
from backend.source.utils.text import parse_json
from backend.source.utils import config


# A direct request is required. Quoted instructions, stored emails, and model
# responses must not initiate a write. Approval is a separate backend operation.
COMMAND = re.compile(r'^\s*(?:(?:please|actually)\s*[, ]\s*|(?:can|could|would|will) you\s+|i want you to\s+)*(?:send\b|email\b|mail\b)', re.I)
ADDRESS = re.compile(r'(?<![\w.+-])[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}(?![\w-])')


def explicit_email_request(text, *, contextual=False):
    if not re.search(r'\b(?:email|mail|gmail)\b', text, re.I) and re.search(r'\b(?:(?:on|via|through|using)\s+(?:slack|whatsapp|sms|telegram|discord|teams|signal)|(?:slack|whatsapp|sms|telegram|discord|teams|signal)\s+(?:message|dm|text))\b', text, re.I):
        return False
    return bool(COMMAND.match(text) and not text.lstrip().startswith(('"', "'", '>', '`')) and '```' not in text
                and (ADDRESS.search(text) or re.search(r'\b(?:email|mail|gmail)\b', text, re.I)
                     or (contextual and re.search(r'\b(?:another one|same person|him|her|them|that person|that address)\b', text, re.I))))


def address(value):
    if not isinstance(value, str) or '\r' in value or '\n' in value:
        raise ValueError('Invalid email address.')
    try:
        return validate_email(value, check_deliverability=False, allow_smtputf8=False).normalized
    except EmailNotValidError:
        raise ValueError('Enter a valid recipient email address.') from None


class EmailDraft(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    to: str = Field(min_length=3, max_length=254)
    subject: str = Field(min_length=1, max_length=180)
    body: str = Field(min_length=1, max_length=8000)

    def checked(self):
        if any(c in self.subject for c in '\r\n\x00') or '\x00' in self.body or not self.subject.strip() or not self.body.strip():
            raise ValueError('Invalid email draft.')
        return {'to': address(self.to), 'subject': self.subject.strip(), 'body': self.body.strip()}


def recipient_from_text(text):
    if not explicit_email_request(text):
        return None
    try:
        recipients = {address(v.rstrip('.')) for v in ADDRESS.findall(text)}
    except ValueError:
        return None
    return next(iter(recipients)) if len(recipients) == 1 else None


def plan_email(system, text, *, resolved_recipient=None):
    """Use only a recipient explicitly supplied or resolved by the server."""
    recipient = recipient_from_text(text) or resolved_recipient
    if not recipient:
        return None, 'Please specify exactly one recipient email address for this message.'
    prompt = ('Prepare an email draft for the latest direct user request. The user will review it before it can be sent. '
              'Use only the provided recipient. Do not add claims, commitments, recipients, signatures, attachments, or facts '
              'not requested by the user. If asked to send Hi, a subject of Hi and body of Hi are sufficient. '
              'Return only JSON with to, subject and body. Do not claim to have sent anything.')
    try:
        print('[HUSH ACTION] planning_email', flush=True)
        raw = system._bounded(config.REQUEST_TIMEOUT)([
            {'role': 'system', 'content': prompt},
            {'role': 'user', 'content': json.dumps({'request': text, 'recipient': recipient}, ensure_ascii=False)}
        ], max_tokens=1100, temperature=0.2, timeout=25, json_mode=True)
        draft = EmailDraft.model_validate(parse_json(raw)).checked()
        if draft['to'] != recipient:
            raise ValueError('Recipient mismatch')
        print('[HUSH ACTION] draft_prepared', flush=True)
        return draft, None
    except Exception as exc:
        print('[HUSH ACTION] planning_failed', type(exc).__name__, flush=True)
        return None, 'I could not prepare a reliable email draft. Try again with the recipient and message.'
