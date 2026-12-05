"""Durable plan outcomes and actionable update inbox. No connector calls."""
from planning import stable_id
from verify_results import parse_time
from datetime import timedelta


def upcoming_event(saved, at, day):
    """Only verified bookings that constrain work now; never suggested slots."""
    sync = saved.get('work_sync', {})
    checked = sync.get('agenda_checked_at')
    agenda = sync.get('agenda')
    fresh = (agenda and checked and not sync.get('agenda_issue') and not sync.get('issues', {}).get('calendar')
             and at - parse_time(checked) <= timedelta(hours=2)
             and parse_time(agenda['start']) <= at < parse_time(agenda['end']))
    key = lambda event:(event.get('calendar_id'), event.get('event_id'))
    events = {key(e):{**e, 'checked_at':checked} for e in agenda['events']} if fresh else {}
    confirmed = [(e,e.get('confirmed_at')) for e in saved.get('task_bookings', {}).values()]
    confirmed += [(entry['event'],entry.get('confirmed_at') or entry['event'].get('confirmed_at'))
                  for name in ('calendar_adds','calendar_moves') for entry in saved.get(name, {}).values() if entry.get('event')]
    for event, stamp in confirmed:
        if stamp and not event.get('cancelled') and at - parse_time(stamp) <= timedelta(hours=2):
            if key(event) not in events or parse_time(stamp) > parse_time(events[key(event)]['checked_at']):
                events[key(event)] = {**event, 'checked_at':stamp}
    task = saved.get('tasks', {}).get(day.get('current'), {})
    minutes = task.get('minutes', 25)
    block = day.get('links', {}).get(day.get('current'))
    if block and not block.get('cancelled'):
        minutes = max(0, (parse_time(block['end']) - parse_time(block['start'])).total_seconds() / 60)
    if (day.get('focus') or {}).get('started_at'):
        minutes = max(0, minutes - day.get('focus_seconds', 0) / 60)
    horizon = at + timedelta(minutes=max(15, min(120, minutes)))
    links = {(e['calendar_id'], e['event_id']):(ident, e) for ident,e in day.get('links', {}).items()}
    candidates = []
    for event in events.values():
        if len(event['start']) == 10 or event.get('status') == 'cancelled' or event.get('response_status') == 'declined':
            continue
        start, end = parse_time(event['start']), parse_time(event['end'])
        if end <= at or start > horizon:
            continue
        ident, link = links.get((event.get('calendar_id'), event.get('event_id')), (None, {}))
        if link.get('completed') or (day.get('focus') and ident == day.get('current')):
            continue
        gap = max(0, int((start - at).total_seconds() // 60))
        candidates.append({**event, 'ongoing':start <= at,
            'reason':'In progress now' if start <= at else f'Starts in {gap} min · keep this block under {gap} min',
            'checked_at':event['checked_at']})
    return min(candidates, key=lambda e:parse_time(e['start'])) if candidates else None


def plan_outcome(previous, plan, generated):
    def signature(value):
        return [(row['task_id'], row['title'], row['first_action'], row.get('start'))
                for row in (value or {}).get('priorities', []) if not row.get('dismissed')]
    count = len(plan['priorities'])
    kind = 'empty' if not count else 'unchanged' if previous and signature(previous) == signature(plan) else 'updated'
    failed = [source['name'] for source in plan['sources'] if source['status'] in {'cached', 'unavailable'}]
    text = ('No new tasks found.' if not count else f'{count} new ' + ('suggestion is' if count == 1 else 'suggestions are') + ' ready to review.')
    if kind == 'unchanged':
        text = f'{count} untracked '+('suggestion remains' if count==1 else 'suggestions remain')+' available for review.'
    if plan.get('reconciliation_pending'):
        text='New-work reconciliation is incomplete; unverified candidates are not displayed.'
    if failed and not count:
        kind = 'incomplete'
        text = 'Source checking is incomplete; no new-work conclusion is available.'
    if failed:
        text += ' Some sources could not refresh; saved context is labeled below.'
    return {'kind':kind, 'count':count, 'summary':text, 'failed_sources':failed, 'generated_at':generated}


def actionable_updates(saved):
    tasks, rows = saved.get('tasks', {}), []
    seen = set(saved.get('updates_read', []))
    for signal in saved.get('work_mail_signals', []):
        if signal.get('kind') not in {'action','commitment','deadline'}:
            continue
        task = tasks.get(signal.get('task_id'))
        if not task:
            continue
        ident = 'mail:' + signal['id']
        rows.append({'id':ident,'title':signal['title'],'reason':signal['reason'], 'at':signal['at'],
                     'source':signal.get('source','Gmail'),'url':signal.get('url'),'task_id':task['id'],
                     'effect':f'{task["title"]} · ' + {'pending':'Open','waiting':'Waiting','done':'Done'}.get(task['status'],task['status']),
                     'unread':ident not in seen and not signal.get('read_at'),
                     'decision_required':bool(signal.get('deadline') and not signal.get('read_at'))})
    for item in saved.get('calendar_changes', []):
        if item.get('origin') == 'jarvis' or item.get('reason','').startswith('Booked a focus block'):
            continue
        ident = 'calendar:' + stable_id(item.get('event_id','') + item['title'] + item['at'] + item['reason'])
        rows.append({'id':ident,'title':item['title'],'reason':item['reason'],'at':item['at'],
                     'source':'Google Calendar','url':item.get('url'),'task_id':item.get('task_id'),
                     'effect':item.get('effect') or 'Calendar changed. Your current task stays selected.',
                     'unread':ident not in seen,'decision_required':False})
    rows.sort(key=lambda row:parse_time(row['at']),reverse=True)
    return {'items':rows[:50],'unread_count':sum(row['unread'] for row in rows),
            'decision_count':sum(row['unread'] and row['decision_required'] for row in rows)}


def acknowledge_updates(saved, ids):
    if not isinstance(ids,list) or len(ids)>50 or any(not isinstance(item,str) for item in ids):
        raise ValueError('Choose the updates you reviewed.')
    valid = {row['id'] for row in actionable_updates(saved)['items']}
    saved['updates_read'] = list(dict.fromkeys(saved.get('updates_read', []) + [item for item in ids if item in valid]))[-200:]
