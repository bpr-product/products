"""Typed, bounded Gmail search contract shared by the model tools and adapter.

No arbitrary Gmail query expressions, URLs, credentials or account identifiers
are accepted from a model. Provider syntax is generated from validated fields.
"""
from typing import Literal
from datetime import date, timedelta
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class MailQuery(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    unread: bool = Field(default=False, description='Only unread messages, when explicitly requested')
    limit: int = Field(default=10, ge=1, le=20, description='Maximum messages in this page; at most 20')
    start_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$', description='Inclusive local start date; omit if no date was requested')
    end_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$', description='Inclusive local end date; omit if no date was requested')
    response: Literal['list', 'count', 'summary'] = 'list'
    summary_lines: int = Field(default=5, ge=1, le=10)
    mailbox: Literal['inbox', 'sent', 'all'] = 'inbox'
    sender: str | None = Field(default=None, max_length=254, description='Sender address or user-specified sender name')
    recipient: str | None = Field(default=None, max_length=254, description='Recipient address or user-specified recipient name')
    subject: str | None = Field(default=None, max_length=160, description='Literal subject phrase')
    keywords: str | None = Field(default=None, max_length=160, description='Literal search phrase, not Gmail query syntax')

    @field_validator('sender', 'recipient', 'subject', 'keywords')
    @classmethod
    def literal_phrase(cls, value):
        if value is None:
            return None
        value = value.strip()
        # Quoted literal only; no query operators, escapes, control chars or
        # grouping syntax. Permit international names and ordinary punctuation.
        if not value or any(c in value for c in '"\\:{}()[]<>\r\n\t\x00') or any(ord(c) < 32 for c in value):
            raise ValueError('Use a plain search phrase, not query syntax.')
        return value

    @model_validator(mode='after')
    def dates(self):
        if bool(self.start_date) != bool(self.end_date):
            raise ValueError('Provide both dates or neither.')
        if self.start_date and date.fromisoformat(self.start_date) > date.fromisoformat(self.end_date):
            raise ValueError('Invalid date range.')
        return self

    def provider_filters(self):
        labels = {'inbox': ['INBOX'], 'sent': ['SENT'], 'all': []}[self.mailbox]
        if self.unread:
            labels.append('UNREAD')
        parts = []
        for name, operator in [('sender', 'from:'), ('recipient', 'to:'), ('subject', 'subject:'), ('keywords', '')]:
            if value := getattr(self, name):
                parts.append(f'{operator}"{value}"')
        return labels, parts

    @property
    def filtered(self):
        return self.mailbox != 'inbox' or any((self.start_date, self.sender, self.recipient, self.subject, self.keywords))


class QueryClarification(ValueError):
    """A safe user-facing request for missing or contradictory parameters."""


DATE_CUE = re.compile(r"\b(?:today|yesterday(?:['’]s|s)?|tomorrow|this week|last week|next week|this month|last month|this year|last year|since|until|between|during)\b|\b(?:last|past|previous)\s+\d+\s+(?:days?|weeks?|months?|years?)\b|\b\d+\s+(?:days?|weeks?|months?|years?)\s+ago\b|\b(?:on|in|since|before|after|from)\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", re.I)

def explicit_dates(text, day):
    """Normalize common unambiguous local date expressions; model handles other dates."""
    if re.search(r'\byesterday(?:[\'’]s|s)?\s+(?:and|through|to)\s+today\b', text, re.I):
        return (day - timedelta(days=1)).isoformat(), day.isoformat()
    if re.search(r'\bday before yesterday\b', text, re.I):
        day -= timedelta(days=2)
    elif re.search(r'\byesterday(?:[\'’]s|s)?\b', text, re.I):
        day -= timedelta(days=1)
    elif not re.search(r'\btoday\b', text, re.I):
        return None
    return day.isoformat(), day.isoformat()
