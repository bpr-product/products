"""Ground tool arguments in the current request and safe conversation references.

Schema validation checks shape; these policies check supported user constraints
before any network operation. Unknown/ambiguous requests fail closed, rather
than broadening searches or inventing a date. Model plans remain proposals.
"""
import re
from datetime import date
from backend.source.service.conversation.references import ReferenceContext, addresses, FOLLOW_UP
from backend.source.service.integrations.mail_query import MailQuery, QueryClarification, DATE_CUE, explicit_dates
from backend.source.service.actions.email import ADDRESS

SENDER = re.compile(r'\bfrom\s+([\w.@+-]+)', re.I)
RECIPIENT = re.compile(r'\b(?:sent to|emails? to|mails? to|messages? to)\s+([\w.@+-]+)', re.I)
SUMMARY = re.compile(r'\b(?:summari[sz]e|summary|digest|highlights|briefing)\b', re.I)
COUNT = re.compile(r'\b(?:how many|count)\b', re.I)
PAGE = re.compile(r'\b(?:next page|more results|next batch)\b', re.I)


def read_follow_up(text, context):
    return bool(context.prior_mail and (PAGE.search(text) or (FOLLOW_UP.search(text) and re.search(r'\b(?:summari[sz]e|summary|digest|count|how many|show|list|find|more|only|unread|latest)\b', text, re.I))) and not re.search(r'\b(?:github|calendar|meeting|send|write|draft)\b', text, re.I))


def mail_plan(proposed, question, day: date, context=None):
    """Return validated effective query and server-owned cursor, not raw model q."""
    context = context or ReferenceContext()
    q = question or ''
    intent_text = ADDRESS.sub(' address ', q)
    args = MailQuery.model_validate(proposed).model_dump()
    model_args = dict(args)
    prior = context.prior_mail or {}
    follow = read_follow_up(q, context)
    if not prior and (PAGE.search(q) or (FOLLOW_UP.search(q) and re.search(r'\b(?:summari[sz]e|summary|count|how many|show|list|more)\b', q, re.I))) and not addresses(q):
        raise QueryClarification('Which email search should I continue? Please describe the messages you want me to check.')
    cursor = None
    if follow:
        previous = MailQuery.model_validate({k: v for k, v in prior.items() if k in MailQuery.model_fields}).model_dump()
        # Retain original scope on format changes; a current explicit constraint
        # overrides it. Do not trust an invented filter from the next model call.
        for k in ('sender', 'recipient', 'subject', 'keywords', 'mailbox', 'start_date', 'end_date', 'unread', 'limit'):
            args[k] = previous[k]
        if PAGE.search(q):
            if not prior.get('next_page_token'):
                raise QueryClarification('There is no next page for the previous search. Try a new search.')
            if SUMMARY.search(q) or DATE_CUE.search(intent_text) or re.search(r'\b(?:from|to|subject|about|unread|sent)\b', q, re.I):
                raise QueryClarification('For a changed search, ask for the new results rather than the next page.')
            args = previous
            cursor = prior['next_page_token']
    # No invented temporal constraints on an undated request. Preserve dates
    # only if the user asked for them or a genuine continuation carries them.
    if q:
        dates = explicit_dates(intent_text, day)
        if dates:
            args['start_date'], args['end_date'] = dates
        elif not DATE_CUE.search(intent_text) and not follow:
            args['start_date'] = args['end_date'] = None
        elif DATE_CUE.search(intent_text):
            if not model_args['start_date']:
                raise QueryClarification('Which date range should I check?')
            args['start_date'], args['end_date'] = model_args['start_date'], model_args['end_date']
    explicit = addresses(q)
    if len(explicit) > 1:
        raise QueryClarification('Which single email address should I use for this search?')
    resolved_fields = {}
    for field, pattern in [('sender', SENDER), ('recipient', RECIPIENT)]:
        match = pattern.search(q)
        if match:
            alias = match[1].rstrip('.,?!')
            # "from yesterday" is a date, not an identity.
            if DATE_CUE.fullmatch(alias) or re.fullmatch(r'(?i)(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)', alias) or alias.isdigit() or alias.lower() in ('the', 'last', 'this', 'a', 'my', 'inbox', 'gmail'):
                continue
            if len([a for a in context.contacts if a.split('@', 1)[0].casefold() == alias.casefold()]) > 1 and not explicit:
                raise QueryClarification('More than one known email address matches that name. Which one should I use?')
            resolved = context.resolve_contact(q, alias=alias)
            if resolved and (not explicit or alias.casefold() == resolved.casefold() or alias.casefold() == resolved.split('@')[0].casefold()):
                args[field] = resolved
                resolved_fields[field] = resolved
            elif alias.casefold() in ('him', 'her', 'them', 'same', 'that'):
                if not resolved:
                    raise QueryClarification('Which sender or recipient do you mean?')
                args[field] = resolved
                resolved_fields[field] = resolved
            elif not args[field] or (explicit and alias.casefold() == explicit[0].casefold()):
                args[field] = alias
    if explicit and explicit[0] not in (args['sender'], args['recipient']):
        raise QueryClarification('Should I search emails from this address or emails sent to it?')
    if q and not follow:
        for field in ('sender', 'recipient', 'subject', 'keywords'):
            value = args[field]
            if value and value.casefold() not in q.casefold() and value != resolved_fields.get(field):
                raise QueryClarification('I could not verify the requested email search filter. Please specify it more clearly.')
    if re.search(r'\b(?:about|regarding|containing|subject)\b', q, re.I):
        if follow:
            # A new phrase is a new filter; never silently keep an old topic.
            for field in ('subject', 'keywords'):
                value = model_args[field]
                args[field] = value if value and value.casefold() in q.casefold() else None
        if not (args['subject'] or args['keywords']):
            raise QueryClarification('What subject or keyword should I search for?')
    if not cursor:
        if re.search(r'\b(?:sent emails?|sent mails?|emails? (?:i|we) sent|mails? (?:i|we) sent|messages? (?:i|we) sent|sent to)\b', q, re.I):
            args['mailbox'] = 'sent'
        elif re.search(r'\binbox\b', q, re.I):
            args['mailbox'] = 'inbox'
        elif re.search(r'\ball mail\b|\b(?:archived|entire mailbox)\b', q, re.I):
            args['mailbox'] = 'all'
        elif q and not follow:
            args['mailbox'] = 'all' if args['sender'] else 'sent' if args['recipient'] else 'inbox'
        if SUMMARY.search(q):
            args['response'] = 'summary'
        elif COUNT.search(q) and not re.search(r'\b(?:show|list|include)\b', q, re.I):
            args['response'] = 'count'
        elif q and re.search(r'\b(?:show|list|get|find)\b', q, re.I):
            args['response'] = 'list'
        if re.search(r'\b(?:last one|latest|most recent|last mail|last email)\b', q, re.I) and args['response'] == 'list':
            args['limit'] = 1
        elif re.search(r'\ball (?:the )?(?:emails?|mails?|messages?)\b', q, re.I) and args['response'] == 'list':
            args['limit'] = 20
        if q and not follow:
            args['unread'] = bool(re.search(r'\bunread\b', q, re.I))
        elif re.search(r'\bunread\b', q, re.I):
            args['unread'] = True
        lines = re.search(r'\b(\d{1,2})\s+lines?\b', q, re.I)
        if lines and args['response'] == 'summary':
            args['summary_lines'] = max(1, min(10, int(lines[1])))
    return MailQuery.model_validate(args), cursor
