"""Bounded private reads. Raw Google records never enter LLM prompts or logs."""
import re
import html
import unicodedata
from email.utils import getaddresses
import time as clock
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import httpx
from backend.source.service.integrations.contracts import ProviderFailure
from backend.source.service.integrations.mail_query import MailQuery


def text(value, limit=250):
    if not isinstance(value, str):
        return ''
    # Gmail snippets frequently contain HTML entities and invisible newsletter
    # padding. Normalize without stripping ordinary international characters.
    value = html.unescape(value)
    value = ''.join(c for c in value if (unicodedata.category(c) not in ('Cf', 'Cc') or c.isspace()) and c != '\u034f')
    return ' '.join(value.split())[:limit]


def _date_bounds(start_date, end_date, zone):
    if start_date is None and end_date is None:
        return None, None
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        tz = ZoneInfo(zone)
        if end < start:
            raise ValueError()
        return (datetime.combine(start, time.min, tzinfo=tz),
                datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz))
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ProviderFailure('Choose a valid email date range.') from None


def _preview_digest(records, lines):
    """Group previews by sender into concise highlights, without an AI transfer."""
    groups = {}
    for record in records:
        sender = record['sender'].split('<', 1)[0].strip().strip('"') or 'Unknown sender'
        sender = sender[:80]
        groups.setdefault(sender, []).append(record)
    digest = []
    for sender, items in list(groups.items())[:lines]:
        subjects = list(dict.fromkeys(text(item['title'], 100) for item in items))
        topics = '; '.join(subjects[:3])
        if len(subjects) > 3:
            topics += f'; and {len(subjects)-3} other subjects'
        # The provider preview is an extract, not an assertion of what the
        # entire message says. No generated claims or invented next steps.
        preview = next((text(item.get('preview'), 160) for item in items if item.get('preview')), '')
        line = f'{sender} sent {len(items)} {"message" if len(items)==1 else "messages"} in the sample: {topics}.'
        if preview and preview.casefold() not in topics.casefold():
            line += f' Preview: “{preview}”'
        digest.append(line)
    return digest, len(groups) > len(digest) or any(len({r['title'] for r in items}) > 3 for items in groups.values())


def _attention_digest(records, lines):
    """Local subject-based cues, not claims about intent or full message bodies."""
    rules = (
        ('Security notices', re.compile(r'\b(?:security alert|unusual sign.in|password reset|verification code|account activity|shared .*account data)\b', re.I), 'Review if the activity is unfamiliar.'),
        ('Time-sensitive cues', re.compile(r'\b(?:action required|deadline|due today|overdue|urgent|expires|interview|invitation)\b', re.I), 'Check dates and whether a response is needed.'),
        ('Payments and orders', re.compile(r'\b(?:invoice|payment|receipt|order confirmation|bill)\b', re.I), 'Review if relevant.'),
        ('Job alerts', re.compile(r'\b(?:jobs?|hiring|career opportunities|recruiter)\b', re.I), 'Review roles relevant to your goals.'),
        ('News and updates', re.compile(r'\b(?:newsletter|updates?|early bird|announc|product news)\w*', re.I), ''),
    )
    groups = {label: [] for label, _, _ in rules}
    groups['Other unread mail'] = []
    for row in records:
        title = text(row.get('title'), 140)
        label = next((label for label, pattern, _ in rules if pattern.search(title)), 'Other unread mail')
        groups[label].append(title)
    entries, cues = [], []
    for label, items in groups.items():
        if not items:
            continue
        subjects = list(dict.fromkeys(items))[:2]
        note = next((note for key, _, note in rules if key == label), '')
        line = f'{label} ({len(items)} sampled): ' + '; '.join(subjects)
        if note:
            line += '. ' + note
        entries.append(line)
        cues.append({'category': label, 'sample_count': len(items)})
    return entries[:lines], len(entries) > lines, cues[:lines]


def _matches_address(value, header):
    # For precise address filters, confirm the displayed header really matches.
    # Gmail search may also match a name; that is not an exact address match.
    if not value or '@' not in value:
        return True
    return value.casefold() in {mail.casefold() for _, mail in getaddresses([header or ''])}


def read_mail(provider, token, unread=True, limit=10, *, start_date=None, end_date=None,
              zone='UTC', response='list', summary_lines=5, mailbox='inbox', sender=None,
              recipient=None, subject=None, keywords=None, page_token=None, digest_style='normal'):
    """Bounded Gmail search with exact filter scope and honest completeness.

    The provider cursor is supplied by the server from an immediately prior
    authorized search, never by an LLM. Lists fetch one page; filtered counts
    enumerate at most 200 IDs. Summary previews are processed locally.
    """
    try:
        query = MailQuery(unread=unread, limit=limit, start_date=start_date, end_date=end_date,
                          response=response, summary_lines=summary_lines, mailbox=mailbox,
                          sender=sender, recipient=recipient, subject=subject, keywords=keywords)
    except ValueError:
        raise ProviderFailure('Choose valid email search filters.') from None
    lower, upper = _date_bounds(start_date, end_date, zone)
    dated = lower is not None
    base = 'https://gmail.googleapis.com/gmail/v1/users/me'
    labels, parts = query.provider_filters()
    if dated:
        parts.append(f'after:{int(lower.timestamp())} before:{int(upper.timestamp())}')
    deadline = clock.monotonic() + 20
    records, raw, seen, cursors = [], [], set(), set()
    complete, details_complete, count = True, True, None
    next_page = None
    fetch_limit = (min(limit, 12) if digest_style == 'priority' else 30) if response == 'summary' else min(limit, 20)
    # Keep the fast exact inbox label count path. Any search filter must use
    # messages.list, never the total inbox count or resultSizeEstimate as exact.
    plain_inbox = not query.filtered
    params = {'labelIds': labels, 'maxResults': 100 if response == 'count' else fetch_limit,
              'fields': 'messages(id,threadId),nextPageToken,resultSizeEstimate'}
    if parts:
        params['q'] = ' '.join(parts)
    if page_token:
        if response != 'list' or not isinstance(page_token, str) or not 0 < len(page_token) <= 2048:
            raise ProviderFailure('This search page is no longer valid.')
        params['pageToken'] = page_token
        cursors.add(page_token)
    with httpx.Client() as client:
        if response == 'count' and plain_inbox:
            inbox = provider.get(token, base + '/labels/INBOX', {'fields': 'messagesUnread,messagesTotal'}, client=client)
            count = inbox.get('messagesUnread' if unread else 'messagesTotal')
            if type(count) is not int or count < 0:
                raise ProviderFailure('Gmail did not return a valid inbox count.')
        else:
            while True:
                listing = provider.get(token, base + '/messages', params, client=client)
                page = listing.get('messages', [])
                if not isinstance(page, list) or ('messages' not in listing and listing.get('resultSizeEstimate') != 0):
                    raise ProviderFailure('Gmail returned an unexpected response.')
                for row in page:
                    mid = row.get('id') if isinstance(row, dict) else None
                    if not isinstance(mid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', mid):
                        raise ProviderFailure('Gmail returned an invalid message reference.')
                    if mid not in seen:
                        seen.add(mid); raw.append(mid)
                next_page = listing.get('nextPageToken')
                if next_page is not None and (not isinstance(next_page, str) or not 0 < len(next_page) <= 2048 or next_page in cursors):
                    next_page, complete = None, False
                    break
                if not next_page:
                    break
                if response != 'count' or len(raw) >= 200 or clock.monotonic() >= deadline:
                    complete = False
                    break
                cursors.add(next_page)
                params['pageToken'] = next_page
            if plain_inbox:
                inbox = provider.get(token, base + '/labels/INBOX', {'fields': 'messagesUnread,messagesTotal'}, client=client)
                count = inbox.get('messagesUnread' if unread else 'messagesTotal')
                if type(count) is not int or count < 0:
                    count = None
            elif complete and not page_token:
                count = len(raw)
            if response != 'count':
                for mid in raw[:fetch_limit]:
                    if clock.monotonic() >= deadline:
                        details_complete = False
                        break
                    fields = 'id,threadId,labelIds,payload(headers),internalDate'
                    args = {'format': 'metadata', 'metadataHeaders': ['From', 'To', 'Subject', 'Date'], 'fields': fields}
                    if response == 'summary' and digest_style != 'priority':
                        args = {'format': 'full', 'fields': fields + ',snippet'}
                    item = provider.get(token, base + '/messages/' + mid, args, client=client)
                    if dated:
                        try:
                            received = datetime.fromtimestamp(int(item['internalDate']) / 1000, tz=timezone.utc)
                        except (ValueError, TypeError, KeyError, OverflowError, OSError):
                            details_complete = False
                            continue
                        if not lower <= received < upper:
                            details_complete = False
                            continue
                        received_text = received.astimezone(ZoneInfo(zone)).isoformat(timespec='seconds')
                    else:
                        received_text = None
                    headers = {str(h.get('name', '')).lower(): text(h.get('value'), 1000) for h in item.get('payload', {}).get('headers', []) if isinstance(h, dict)}
                    if not _matches_address(sender, headers.get('from')) or not _matches_address(recipient, headers.get('to')):
                        details_complete = False
                        continue
                    record = {'title': text(headers.get('subject')) or '(No subject)', 'sender': text(headers.get('from'), 300),
                              'date': received_text or text(headers.get('date'), 100), 'unread': 'UNREAD' in item.get('labelIds', [])}
                    if mailbox == 'sent':
                        record['recipient'] = text(headers.get('to'), 300)
                    if response == 'summary' and digest_style != 'priority':
                        record['preview'] = text(item.get('snippet'), 350)
                    records.append(record)
                if len(raw) > fetch_limit:
                    details_complete = False
    if query.filtered and not details_complete:
        count = None
    noun = ('unread ' if unread else '') + {'inbox': 'inbox messages', 'sent': 'sent messages', 'all': 'messages'}[mailbox]
    title = 'Email search results' if query.filtered else ('Unread inbox messages' if unread else 'Recent inbox messages')
    limited = not complete or not details_complete or (response != 'count' and ((count is not None and count > len(records)) or len(raw) > len(records)))
    result = {'provider': 'gmail', 'kind': 'messages', 'title': title, 'response': response,
              'count': count, 'records': records, 'limited': limited, 'query': query.model_dump(),
              'start_date': start_date, 'end_date': end_date, 'timezone': zone,
              'observed_at': datetime.now(timezone.utc).isoformat()}
    if next_page and response == 'list' and details_complete:
        result['next_page_token'] = next_page
    period = f' on {start_date}' if dated and start_date == end_date else f' from {start_date} through {end_date}' if dated else ''
    scope = ''.join(f' {label} {value}' for label, value in (('from', sender), ('to', recipient), ('with subject', subject), ('matching', keywords)) if value)
    suffix = scope + period
    if response == 'count':
        result['answer'] = f'You have {count} {noun}{suffix}.' if count is not None else f'I found at least {len(raw)} matching {noun}{suffix}; the search reached its limit.'
    elif response == 'summary':
        if digest_style == 'priority':
            digest, omitted, cues = _attention_digest(records, max(1, summary_lines - 1))
            result['attention_cues'] = cues
        else:
            digest, omitted = _preview_digest(records, max(1, summary_lines - 1))
        result['records'] = []
        result['title'] = 'Email digest'
        result['limited'] = limited or omitted
        result['summary_basis'] = 'sampled subjects' if digest_style == 'priority' else 'sampled previews'
        if digest:
            intro = f'{count} {noun}{suffix}.' if count is not None else f'Email highlights{suffix}.'
            result['answer'] = (intro + '\n\n' + '\n'.join('- ' + entry for entry in digest)) if summary_lines > 1 else intro + ' ' + digest[0]
        else:
            result['answer'] = f'No matching {noun}{suffix} to summarise.' if count == 0 else 'I could not retrieve enough matching emails to make a digest.'
    elif query.filtered or page_token:
        if count == 0:
            result['answer'] = f'No matching {noun}{suffix}.'
        elif count is not None and count == len(records):
            result['answer'] = f'I found {count} matching {noun}{suffix}.'
        else:
            result['answer'] = f'Showing {len(records)} matching {noun}{suffix}.'
            if result.get('next_page_token'):
                result['answer'] += ' Ask for the next page to see more.'
            elif limited:
                result['answer'] += ' The search is incomplete; open Gmail or narrow the filters.'
    elif count == 0:
        result['answer'] = 'No matching inbox messages.'
    return result


def read_calendar(provider, token, start_date, end_date, zone='UTC', future_only=False):
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        tz = ZoneInfo(zone)
        if end < start or (end - start).days > 30:
            raise ValueError()
        lower = datetime.combine(start, time.min, tzinfo=tz)
        upper = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)
        if future_only:
            lower = max(lower, datetime.now(tz))
        if lower >= upper:
            raise ValueError()
    except (ValueError, KeyError, OverflowError):
        raise ProviderFailure('Choose a valid calendar date range of at most 31 days.') from None
    data = provider.get(token, 'https://www.googleapis.com/calendar/v3/calendars/primary/events', {
        'timeMin': lower.isoformat(), 'timeMax': upper.isoformat(), 'timeZone': zone,
        'singleEvents': 'true', 'orderBy': 'startTime', 'showDeleted': 'false', 'maxResults': 30,
        'fields': 'items(summary,status,start,end),nextPageToken'})
    items = data.get('items')
    if not isinstance(items, list):
        raise ProviderFailure('Calendar returned an unexpected response.')
    records = []
    for item in items[:30]:
        if not isinstance(item, dict) or item.get('status') == 'cancelled':
            continue
        begin, finish = item.get('start', {}), item.get('end', {})
        if not isinstance(begin, dict) or not isinstance(finish, dict):
            continue
        records.append({'title': text(item.get('summary')) or '(Untitled event)', 'start': text(begin.get('dateTime') or begin.get('date'), 60),
                        'end': text(finish.get('dateTime') or finish.get('date'), 60), 'all_day': bool(begin.get('date'))})
    return {'provider': 'calendar', 'kind': 'events', 'title': 'Calendar events', 'start_date': start_date,
            'end_date': end_date, 'timezone': zone, 'records': records, 'limited': bool(data.get('nextPageToken')),
            'observed_at': datetime.now(timezone.utc).isoformat()}
