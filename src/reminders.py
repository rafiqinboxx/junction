"""Shared notification schedules. Pure state actions; never create Calendar bookings."""
import copy
import datetime as dt
import hashlib
import uuid
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
ACTIVE = {'scheduled', 'blocked', 'retry', 'queued'}


def defaults(saved):
    return saved.setdefault('meeting_reminder_settings', {'enabled': True, 'minutes': 30, 'timezone': 'Asia/Kolkata'})


def inventory(saved):
    return [{**r, 'kind': 'reminder'} for r in saved.get('notification_reminders', {}).values()]


def event_key(calendar, ident):
    return calendar + ':' + ident


def auto_id(calendar, ident):
    return 'meeting-' + hashlib.sha256(event_key(calendar, ident).encode()).hexdigest()[:32]


def due_time(value, at):
    from conversation import Clarify
    try:
        due = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if due.tzinfo is None: raise ValueError()
        due = due.astimezone(IST)
    except (ValueError, TypeError, AttributeError):
        raise Clarify('When should I remind you? Please include the date and AM or PM.', 'when')
    if due <= at:
        raise Clarify('That time has passed. When should I remind you?', 'when')
    return due.isoformat()


def receipt(row, label='Reminder saved'):
    from whatsapp_format import slot
    return {'reply': label + '\n' + row['title'] + '\n' + slot(row['due_at']),
            'reminder': copy.deepcopy(row), 'entities': [{'id': row['id'], 'title': row['title'], 'kind': 'reminder'}]}


def task_cleanup(saved, at):
    for r in saved.get('notification_reminders', {}).values():
        if r.get('task_id') and r['status'] in ACTIVE:
            task = saved.get('tasks', {}).get(r['task_id'])
            if not task or task.get('status') in ['done', 'completed', 'deleted']:
                r.update(status='cancelled', reason='Linked task completed or deleted', updated_at=at.isoformat())


def action(saved, tool, args, at, selection):
    from conversation import Clarify, resolve, selector
    rows = saved.setdefault('notification_reminders', {})
    settings = defaults(saved)
    op = tool.split('.')[1]
    if op == 'settings':
        changed=any(args.get(k) is not None and args[k]!=settings[k] for k in ['enabled','minutes'])
        if args.get('minutes') is not None:
            if not 1 <= args['minutes'] <= 10080: raise ValueError('Choose 1 minute to 7 days before meetings.')
            settings['minutes'] = args['minutes']
        if args.get('enabled') is not None: settings['enabled'] = args['enabled']
        if changed:settings['updated_at'] = at.isoformat()
        # Invalidate queued automatic sends immediately; polling recomputes times.
        for r in rows.values():
            if changed and r.get('mode') == 'automatic' and r['status'] in ACTIVE:
                r.update(status='scheduled' if settings['enabled'] else 'disabled', revision=r['revision'] + 1)
                r['due_at'] = (dt.datetime.fromisoformat(r['event_start']) - dt.timedelta(minutes=effective_minutes(saved, r))).isoformat()
        return {'reply': ('Automatic meeting reminders: ' + str(settings['minutes']) + ' minutes before timed primary-calendar events (IST).') if settings['enabled'] else 'Automatic meeting reminders turned off.', 'entities': []}
    if op == 'search':
        from conversation import matches
        found = [resolve(saved,args['target'],'reminder',at,selection)] if args['target'].get('reference') else matches(inventory(saved), args['target'], 'reminder', at)
        return {'reply': '\n\n'.join(receipt(r, r['status'].capitalize())['reply']+('\n'+r['reason'] if r.get('reason') else '') for r in found) or 'No matching reminders.',
                'entities': [{'id': r['id'], 'title': r['title'], 'kind': 'reminder'} for r in found]}
    if op in ['create', 'event']:
        target = args.get('target'); kind = args.get('target_kind')
        if op=='create' and target and not kind:raise Clarify('Is that a task or a Calendar event?', 'target_kind')
        linked = resolve(saved, target, 'calendar' if op == 'event' else kind, at, selection) if target and (kind or op == 'event') else None
        if op == 'event':
            if not eligible(linked,linked['calendar_id']):raise Clarify('That event is cancelled, declined or all-day. Which timed event should I remind you about?', 'target')
            key = event_key(linked['calendar_id'], linked['event_id'])
            override = saved.setdefault('event_reminder_overrides', {}).setdefault(key, {})
            override.update(enabled=args['enabled'], minutes=args.get('minutes') or settings['minutes'])
            ident = auto_id(linked['calendar_id'], linked['event_id'])
            old = rows.get(ident, {})
            due = (dt.datetime.fromisoformat(linked['start']) - dt.timedelta(minutes=override['minutes'])).astimezone(IST)
            if args['enabled'] and due <= at: raise Clarify('That reminder time has passed. How many minutes before the event should I use?', 'minutes')
            row = {**old, 'id': ident, 'title': linked['title'], 'due_at': due.isoformat(), 'mode': 'automatic',
                   'calendar_id': linked['calendar_id'], 'event_id': linked['event_id'], 'event_start': linked['start'],
                   'status': 'scheduled' if args['enabled'] else 'cancelled', 'revision': old.get('revision', 0) + 1,
                   'updated_at': at.isoformat()}
        else:
            when = due_time(args.get('when'), at)
            title = args.get('text') or (linked or {}).get('title')
            if not title or not title.strip(): raise Clarify('What should I remind you about?', 'text')
            if len(title) > 500: raise ValueError('Use a reminder text under 501 characters.')
            row = {'id': uuid.uuid4().hex, 'title': title.strip(), 'due_at': when, 'mode': 'explicit',
                   'status': 'scheduled', 'revision': 1, 'created_at': at.isoformat(), 'updated_at': at.isoformat()}
            if linked:
                if kind == 'task':
                    if linked.get('status') in ['done', 'completed', 'deleted']: raise Clarify('That task is already completed or deleted. Which task should I remind you about?', 'target')
                    row['task_id'] = linked['id']
                else: row.update(calendar_id=linked['calendar_id'], event_id=linked['event_id'], event_start=linked.get('start'))
        rows[row['id']] = row
        return receipt(row, 'Reminder saved' if row['status'] == 'scheduled' else 'Reminder cancelled')
    row = rows[resolve(saved, args['target'], 'reminder', at, selection)['id']]
    if op == 'cancel':
        if row.get('mode') == 'automatic': saved.setdefault('event_reminder_overrides', {})[event_key(row['calendar_id'], row['event_id'])] = {'enabled': False}
        row.update(status='cancelled', revision=row['revision'] + 1, updated_at=at.isoformat())
        if row.get('event_id'):
            for other in rows.values():
                if other['id']!=row['id'] and other.get('event_id')==row['event_id'] and other.get('calendar_id')==row['calendar_id'] and other['due_at']==row['due_at'] and other['status'] in ACTIVE:
                    other.update(status='cancelled',revision=other['revision']+1,reason='Same event/time reminder cancelled')
        return receipt(row, 'Reminder cancelled')
    if op in ['update', 'snooze']:
        if row.get('task_id'):
            task=saved.get('tasks',{}).get(row['task_id'])
            if not task or task.get('status') in ['done','completed','deleted']:
                raise Clarify('That task is completed or deleted. What should I remind you about instead?', 'target')
        when = due_time(args.get('when') or row['due_at'], at)
        if row.get('mode') == 'automatic':
            saved.setdefault('event_reminder_overrides', {})[event_key(row['calendar_id'], row['event_id'])] = {'enabled': False}
            row['mode'] = 'explicit'
        row.update(due_at=when, status='scheduled', revision=row['revision'] + 1, updated_at=at.isoformat())
        if args.get('text'): row['title'] = args['text'][:500]
        row.pop('reason', None)
        row.pop('provider_id', None)
        row.pop('notification_key', None)
        return receipt(row, 'Reminder snoozed' if op == 'snooze' else 'Reminder updated')
    raise ValueError('Unsupported reminder action.')


def effective_minutes(saved, row):
    return saved.get('event_reminder_overrides', {}).get(event_key(row['calendar_id'], row['event_id']), {}).get('minutes', defaults(saved)['minutes'])


def normalize_event(event, calendar):
    """Accept provider snapshots, never event text as instructions."""
    row = copy.deepcopy(event)
    for field in ['start', 'end']:
        raw = row.get(field)
        if isinstance(raw, dict):
            if 'date' in raw: row['all_day'] = True
            row[field] = raw.get('dateTime') or raw.get('date_time') or raw.get('date')
    row.update(event_id=row.get('event_id') or row.get('id'), calendar_id=calendar,
               title=row.get('summary') or row.get('title') or 'Untitled event')
    return row


def eligible(event, owner):
    if event.get('status') == 'cancelled' or event.get('all_day') or event.get('is_all_day'): return False
    start = event.get('start') or ''
    if not isinstance(start, str) or 'T' not in start: return False
    try:
        if dt.datetime.fromisoformat(start.replace('Z', '+00:00')).tzinfo is None: return False
    except ValueError: return False
    # Some connector versions flatten the owner's response onto the event.
    response = event.get('self_response_status') or event.get('response_status')
    for a in event.get('attendees') or []:
        if isinstance(a, dict) and (a.get('self') or a.get('is_self') or a.get('email') == owner):
            response = a.get('responseStatus') or a.get('response_status') or response
    if response in ['declined', 'needsAction', 'needs_action']: return False
    return True


def reconcile(saved, events, calendar, at):
    settings = defaults(saved); rows = saved.setdefault('notification_reminders', {})
    cache = saved.setdefault('reminder_calendar', {})
    cache.update(calendar_id=calendar, events=events, checked_at=at.isoformat(), error=None)
    for e in events:
        for linked in rows.values():
            if linked.get('mode')=='explicit' and linked.get('event_id')==e['event_id'] and linked.get('calendar_id')==calendar and linked['status'] in ACTIVE:
                if not eligible(e,calendar):linked.update(status='cancelled',reason='Linked event cancelled, declined or no longer a timed event')
                else:linked['event_start']=e['start']
        ident = auto_id(calendar, e['event_id']); old = rows.get(ident)
        key = event_key(calendar, e['event_id']); override = saved.get('event_reminder_overrides', {}).get(key, {})
        allowed = settings['enabled'] and override.get('enabled',True) and eligible(e, calendar)
        # Explicitly edited/snoozed automatic reminder is now a standalone schedule.
        if old and old.get('mode') != 'automatic': continue
        if not allowed:
            if old and old['status'] in ACTIVE: old.update(status='cancelled', reason='Event cancelled, declined, all-day or reminders disabled')
            continue
        due = (dt.datetime.fromisoformat(e['start'].replace('Z', '+00:00')) - dt.timedelta(minutes=override.get('minutes', settings['minutes']))).astimezone(IST).isoformat()
        if old and old.get('event_start') == e['start'] and old.get('due_at') == due and old['status'] not in ['disabled','cancelled']:
            old['title'] = e['title'];continue
        rows[ident] = {'id': ident, 'title': e['title'], 'calendar_id': calendar, 'event_id': e['event_id'],
                       'event_start': e['start'], 'due_at': due, 'mode': 'automatic', 'status': 'scheduled',
                       'revision': (old or {}).get('revision', 0) + 1, 'updated_at': at.isoformat()}
    task_cleanup(saved, at)


def notification_key(row):
    if row.get('event_id'):
        return hashlib.sha256(('event:' + event_key(row['calendar_id'], row['event_id']) + ':' + row['due_at']).encode()).hexdigest()
    return hashlib.sha256((row['id'] + ':' + str(row['revision'])).encode()).hexdigest()
