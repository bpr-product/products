"""Local, evidence-based synthesis. Do not forward private results to an LLM.

Local attention ranking is intentionally conservative: unread does not
mean urgent, recorded TODO does not prove unfinished, and open does not mean
assigned. Recommendations are reviews, not claims of completed work.
"""
import re
from datetime import date, datetime, timedelta
from backend.source.service.agents.briefing.collectors import SOURCES
from backend.source.service.agents.briefing.state import BriefingState
from backend.source.service.integrations.providers.google_data import text

LABELS = {'memory': 'Saved commitments', 'calendar': 'Calendar', 'gmail': 'Gmail', 'github': 'GitHub'}


def _event_time(record, key, now):
    value = record.get(key)
    try:
        if record.get('all_day'):
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=now.tzinfo)
        dt = datetime.fromisoformat(value)
        return dt.astimezone(now.tzinfo) if dt.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def synthesize(state: BriefingState, runtime=None) -> dict:
    # Reducer arrival order is not deterministic; always render in a stable order.
    by_source = {f['source']: f for f in state.get('findings', [])}
    findings = [by_source.get(k, {'source': k, 'status': 'unavailable', 'reason': 'No result returned.'}) for k in SOURCES]
    now = datetime.fromisoformat(state['as_of'])
    sections, suggestions, citations, private, external, fact_refs = [], [], [], [], [], set()
    repository = None
    for source in ('calendar', 'memory', 'gmail', 'github'):
        f = next(f for f in findings if f['source'] == source)
        if f['status'] == 'unavailable':
            continue
        data = f['data']
        if source == 'calendar':
            rows = data['records']
            remaining = [(r, _event_time(r, 'start', now)) for r in rows if isinstance(r, dict) and (_event_time(r, 'end', now) or now) > now]
            timed = sorted(((r, t) for r, t in remaining if t is not None and not r.get('all_day')), key=lambda p: p[1])
            label = f'{len(rows)} calendar events returned for today' + (' (limited results)' if data.get('limited') else '') + '.'
            if timed:
                event, when = timed[0]
                label += f' {"In progress" if when <= now else "Next"}: {text(event.get("title"), 120)} at {when:%H:%M}.'
                suggestions.append((5 if when <= now + timedelta(hours=1) else 25, f'Prepare for {text(event.get("title"), 100)} at {when:%H:%M}.'))
            elif remaining:
                suggestions.append((30, 'Review today’s all-day commitments.'))
            sections.append('**Calendar:** ' + label)
            private.append({k: v for k, v in data.items() if k != 'answer'})
        elif source == 'memory':
            rows = {}
            for r in data['commitments']:
                if not isinstance(r, dict) or r.get('status') != 'active' or not re.fullmatch(r'F\d+', str(r.get('ref'))):
                    continue
                if r.get('kind') not in ('TODO', 'PLAN') or (r.get('kind') == 'PLAN' and not r.get('when_date')):
                    continue
                rows[r['ref']] = r
            # All candidates affect the summary and must retain Forget dependencies.
            fact_refs.update(int(ref[1:]) for ref in rows)
            ordered = sorted(rows.values(), key=lambda r: (str(r.get('when_date') or '9999'), r['ref']))
            due = [r for r in ordered if isinstance(r.get('when_date'), str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', r['when_date']) and r['when_date'] <= state['day']]
            label = (f'{len(ordered)} recorded {"commitment" if len(ordered) == 1 else "commitments"}; completion has not been verified.' if ordered else 'No dated plans or recorded tasks found in the bounded sample.')
            for r in (due or ordered)[:3]:
                citations.append(r['ref'])
                value = text(r.get('value'), 160) or text(r.get('relation'), 160)
                label += f'\n- {value}' + (f' — {text(r.get("when_date"), 10)}' if r.get('when_date') else '') + f' [{r["ref"]}]'
            sections.append('**Saved commitments:** ' + label)
            if due:
                suggestions.append((15, 'Review commitments due today or earlier; confirm whether they are still pending.'))
            elif ordered:
                suggestions.append((50, 'Review recorded tasks and confirm their current status.'))
        elif source == 'gmail':
            sections.append('**Gmail (unread inbox):** ' + data['answer'])
            if data.get('limited'):
                sections.append('The digest covers ' + data.get('summary_basis', 'sampled previews') + ', not the complete inbox or full email bodies.')
            private.append({k: v for k, v in data.items() if k != 'answer'})
            cues = {c.get('category'): c.get('sample_count', 0) for c in data.get('attention_cues', []) if isinstance(c, dict)}
            if cues.get('Security notices'):
                suggestions.append((10, 'Review the sampled security notices if you do not recognize the activity.'))
            if cues.get('Time-sensitive cues'):
                suggestions.append((20, 'Check the time-sensitive email subjects for deadlines or required replies.'))
            if cues.get('Job alerts'):
                suggestions.append((45, 'Review the sampled job alerts for roles that match your current goals.'))
            if type(data.get('count')) is int and data['count'] > 0 and not cues:
                suggestions.append((60, 'Review unread messages for anything that needs a reply.'))
        elif source == 'github':
            lines = []
            for key, noun in (('get_github_issues', 'open issues'), ('get_github_pull_requests', 'open pull requests')):
                if key not in data:
                    lines.append(f'{noun}: not verified')
                    continue
                result = data[key]
                repository = result.get('repository') or repository
                snap = result['snapshot']
                ref = snap.get('ref')
                if not isinstance(ref, str) or not re.fullmatch(r'G:[A-Z0-9_]+', ref):
                    lines.append(f'{noun}: not verified')
                    continue
                lines.append(f'{snap["returned_count"]} {noun} returned [{ref}]')
                citations.append(ref)
                external.append(snap)
                prefix = 'I' if key == 'get_github_issues' else 'P'
                sample = []
                for row in result['records'][:2]:
                    if not isinstance(row, dict) or not re.fullmatch(r'G:' + prefix + r'\d+', str(row.get('ref'))):
                        continue
                    if row.get('state') != 'open':
                        continue
                    sample.append(f'{text(row.get("title"), 100)} [{row["ref"]}]')
                    citations.append(row['ref'])
                    external.append(row)
                if sample:
                    lines[-1] += ' — ' + ', '.join(sample)
                if snap['returned_count'] > 0:
                    suggestions.append((40, f'Review {noun} in the selected repository.'))
            sections.append('**GitHub' + (f' ({text(repository, 150)})' if repository else '') + ':** ' + '; '.join(lines) + '. First page only; not a count of all repository activity or work assigned to you.')
    if suggestions:
        sections.append('**Suggested next steps**\n' + '\n'.join(f'{i+1}. {s}' for i, (_, s) in enumerate(sorted(suggestions, key=lambda item: item[0])[:4])))
    missing = [f for f in findings if f['status'] == 'unavailable' or f.get('reason')]
    if missing:
        sections.append('**Not fully checked**\n' + '\n'.join(f'- {LABELS[f["source"]]}: {f.get("reason", "Unavailable")}' for f in missing))
    if not any(f['status'] != 'unavailable' for f in findings):
        sections.insert(0, 'I could not verify any sources for this briefing.')
    pending = [f['action'] for f in findings if f.get('action')]
    # Offer one actionable continuation using the existing UI. Do not block other sources.
    pending.sort(key=lambda a: (a['kind'] == 'unavailable', a['kind'] == 'retry'))
    return {'result': {'answer': f'Your daily briefing — {state["day"]} ({state["timezone_name"]})\n\n' + '\n\n'.join(sections),
                       'cited': citations, 'supplied_fact_refs': sorted(fact_refs), 'supplied_source_refs': [],
                       'external_sources': external, 'private_results': private,
                       'investigation_status': 'incomplete' if missing else 'complete',
                       'briefing_sources': [{'source': f['source'], 'status': f['status']} for f in findings],
                       **({'connection_action': pending[0]} if pending else {}), **({'repository': repository} if repository else {})}}
