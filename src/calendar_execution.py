"""Host-owned Calendar scope, per-item execution journal and exact read-back.

The model interprets intent. The host decides scope/eligibility from structured
connector data; connector prose cannot turn a missing write into success.
"""
import copy
import datetime as dt
from booking import READS, same_slot
from planning import was_read
from verify_results import payload, parse_time
from calendar_scope import (NOTICE, CODE, RecurringScopeBlocked, require_non_recurring,
                            target_verification, is_recurring, once)

OPERATIONS = {'calendar.remove', 'calendar.cancel', 'calendar.decline'}


def event_read(trace, event):
    reads = [c for c in trace if c['tool'] == 'google_calendar.read_event'
             and c.get('arguments', {}).get('calendar_id') == event['calendar_id']
             and c.get('arguments', {}).get('event_id') == event['event_id']]
    if len(reads) != 1 or any(c['tool'] not in READS for c in trace):
        raise ValueError('Exact Calendar read was not returned; no write authorized.')
    data = payload(reads[0])
    if not was_read(reads[0]) or data.get('id') != event['event_id']:
        raise ValueError('Google did not return the exact event details; no write authorized.')
    return data


def eligibility(event, operation):
    if event.get('locked'):
        return 'Google marks this event locked.'
    if event.get('recurrence') and not event.get('recurring_event_id'):
        return 'Recurring series master returned without occurrence ID; series-wide removal is outside this date scope.'
    role = event.get('calendar_access_role')
    if role and role not in {'owner', 'writer'}:
        return 'Calendar permission is '+role+'; this connection cannot change the event.'
    owned = event.get('organizer', {}).get('is_self') is True
    if operation == 'calendar.cancel' and not owned:
        return 'Another organizer owns this invitation. Cancellation was requested; removal or declining was not substituted.'
    if operation == 'calendar.decline' and owned:
        return 'You organize this event. Declining an invitation cannot cancel your own event.'
    if operation == 'calendar.remove' and owned:
        # Deleting the organizer's record cancels their event, not just their copy.
        return None
    return None


def freeze_actions(actions, at):
    """Resolve dates once at submission, merge adjacent identical Calendar scopes."""
    from conversation import date_value
    out = []
    for source in actions:
        action = copy.deepcopy(source)
        if action['tool'] in OPERATIONS and action['args'].get('all_matches'):
            args = action['args'];target = args['target']
            if not target.get('date'):
                out.append(action);continue
            target['date'] = date_value(target.get('date'), at)
            end = date_value(args.get('end_date') or target['date'], at)
            if end < target['date']:
                raise ValueError('The Calendar date window ends before it starts.')
            args['end_date'] = end
            if out and out[-1]['tool'] == action['tool'] and out[-1]['args'].get('all_matches'):
                prev = out[-1]['args'];a = prev['target'];b = target
                same = all(a.get(k) == b.get(k) for k in ['query', 'project', 'calendar_id', 'id', 'reference'])
                if same and dt.date.fromisoformat(target['date']) <= dt.date.fromisoformat(prev['end_date']) + dt.timedelta(days=1):
                    a['date'] = min(a['date'], target['date']);prev['end_date'] = max(prev['end_date'], end)
                    continue
        out.append(action)
    return out


def prepare(app, turn_id, job):
    """Discover ALL explicitly instructed date scopes before the first write."""
    from conversation import calendar_search
    turn = app.state()['conversation_turns'][turn_id]
    for action in turn['actions']:
        if action['tool'] not in OPERATIONS or not action['args'].get('all_matches'):
            continue
        key = action['id']
        if key in turn.get('calendar_batches', {}):
            continue
        args = copy.deepcopy(action['args'])
        from conversation import put_path, date_value
        index=turn['actions'].index(action)
        for field,value in turn.get('bindings',{}).get(str(index),{}).items():put_path(args,field,value)
        anchor=parse_time(turn.get('submitted_at') or turn['updated_at'])
        args['target']['date']=date_value(args['target'].get('date'),anchor)
        args['end_date']=date_value(args.get('end_date') or args['target']['date'],anchor)
        app.change_state(lambda s:s['conversation_turns'][turn_id]['actions'][index].update(args=args))
        target = {**args['target'], '_end_date': args.get('end_date')}
        app.set_job_stage(job, 'discovery', 'Discovering the full Calendar window across all calendars/pages')
        events = calendar_search(app, target, job)
        rows = []
        for e in events:
            rows.append({'event': e, 'status': 'pending', 'attempts': 0,
                         'operation': action['tool'], 'reason': None})
        batch = {'scope': {'start_date': target['date'], 'end_date': args.get('end_date') or target['date'],
                           'timezone': 'Asia/Kolkata', 'query': target.get('query'), 'calendar_id': target.get('calendar_id')},
                 'discovered_at': app.now(), 'items': rows, 'discovery_complete': True}
        app.change_state(lambda s: s['conversation_turns'][turn_id].setdefault('calendar_batches', {}).__setitem__(key, batch))
        turn = app.state()['conversation_turns'][turn_id]


def execute_batch(app, action, turn_id, job):
    if not app.BOOKING_LOCK.acquire(blocking=False):
        raise ValueError('Another Calendar operation is running. Retry uses the same saved scope.')
    try:
        return _execute_batch(app, action, turn_id, job)
    finally:
        app.BOOKING_LOCK.release()


def _execute_batch(app, action, turn_id, job):
    from conversation import calendar_search
    key = action['id'];batch = app.state()['conversation_turns'][turn_id]['calendar_batches'][key]
    for index, item in enumerate(batch['items']):
        if item['status'] in {'complete', 'excluded', 'blocked'}:
            continue
        event = item['event']
        app.set_job_stage(job, 'tools', 'Calendar '+str(index+1)+'/'+str(len(batch['items']))+' · '+event['title'])
        def patch(**values):
            app.change_state(lambda s: s['conversation_turns'][turn_id]['calendar_batches'][key]['items'][index].update(values))
        patch(status='running', attempts=item['attempts']+1, reason=None)
        try:
            result = change_event(app, event, action['tool'], job)
            patch(status='complete', reply=result['reply'], result=result, reason=None)
        except RecurringScopeBlocked as error:
            result = error.result()
            patch(status='blocked', code=CODE, retryable=False, reason='Recurring scope unverified; left untouched.', result=result)
        except Excluded as error:
            patch(status='excluded', reason=str(error))
        except (ValueError, OSError, RuntimeError, SystemExit) as error:
            # Continue independent items. A retry re-reads this ID before another write.
            patch(status='failed', reason=str(error))
    app.set_job_stage(job, 'verification', 'All item attempts finished · reconciling the complete Calendar window')
    # Independent bounded rediscovery catches survivors and newly added matching events.
    verify_error = None;remaining = []
    try:
        remaining = calendar_search(app, {**action['args']['target'], '_end_date': action['args'].get('end_date')}, job)
        if action['tool'] == 'calendar.decline':
            remaining = [e for e in remaining if e.get('my_response_status') != 'declined' and e.get('response_status') != 'declined']
    except (ValueError, OSError, RuntimeError, SystemExit) as error:
        verify_error = str(error)
    def verification(s):
        b = s['conversation_turns'][turn_id]['calendar_batches'][key]
        b.update(remaining=remaining, verification_error=verify_error, verified_at=app.now())
        active = {(e['calendar_id'], e['event_id']) for e in remaining}
        for item in b['items']:
            event = item['event']
            if item['status'] == 'complete' and (event['calendar_id'], event['event_id']) in active:
                item.update(status='failed', reason='Google still returns the matching event after the operation. Retry checks the same ID.')
    app.change_state(verification)
    return batch_result(app.state()['conversation_turns'][turn_id]['calendar_batches'][key], action['tool'])


def batch_result(batch, operation):
    items = batch['items'];done = [x for x in items if x['status'] == 'complete']
    remaining = batch.get('remaining', []);partial = len(done) != len(items) or bool(remaining) or bool(batch.get('verification_error'))
    verb = {'calendar.cancel': 'cancelled', 'calendar.remove': 'removed', 'calendar.decline': 'declined'}[operation]
    scope = batch['scope'];lines = [scope['start_date']+' through '+scope['end_date']+' IST: '+str(len(items))+' found; '+str(len(done))+' '+verb+' with exact-ID readback.']
    for item in items:
        event = item['event'];lines.append(event['title']+' · '+event['start']+' · '+(item.get('reply') if item['status']=='complete' else item['status']+': '+(item.get('reason') or 'not completed')))
    known = {(x['event']['calendar_id'], x['event']['event_id']) for x in items}
    for event in remaining:
        if (event['calendar_id'], event['event_id']) not in known:
            lines.append(event['title']+' · '+event['start']+' · remains: discovered after the frozen execution set; not silently added to this retry.')
    if batch.get('verification_error'):
        lines.append('Final scope verification failed: '+batch['verification_error'])
    elif remaining:
        lines.append(str(len(remaining))+' matching events remain; all-cancelled is not confirmed.')
    else:
        lines.append('Final Calendar search found no matching events remaining.' if not partial else 'No matching active events returned, but unresolved item results remain above.')
    blocked = any(x.get('code') == CODE for x in items)
    if blocked:lines.append(NOTICE)
    return {'status': 'partial' if partial else 'complete', 'reply': once('\n'.join(lines)),
            'retryable':any(x['status']=='failed' for x in items),
            'target_cancellation_verified':bool(items) and len(done)==len(items) and not remaining and not batch.get('verification_error') if operation!='calendar.decline' else None,
            'series_preservation_verified':False if blocked or any(is_recurring(x['event']) for x in items) else None,
            'scope_status':'unverified' if blocked or any(is_recurring(x['event']) for x in items) else 'not_applicable',
            'entities': [], 'calendar_batch': copy.deepcopy(batch)}


class Excluded(ValueError):
    pass


def absence(call, event):
    from calendar_actions import attest_cancel
    try:
        return attest_cancel([call], {'event_id': event['event_id'], 'calendar_id': event['calendar_id']})
    except ValueError:
        return False


def change_event(app, event, operation, job=None, runner=None):
    """Preflight in the HOST, then allowlisted write, then HOST-audited readback."""
    def run(mode, ctx):
        return runner(mode,ctx) if runner else app.run_calendar(mode, ctx, job)
    require_non_recurring(event,app.state())
    read = run('calendar-read', {'action':'event', 'calendar_id': event['calendar_id'], 'event_id': event['event_id']})
    if operation != 'calendar.decline' and len(read) == 1 and absence(read[0], event):
        data = payload(read[0])
        return commit(app, event, operation, already=True)
    data = event_read(read, event)
    if data.get('status') == 'cancelled':
        if operation == 'calendar.decline':raise Excluded('This event is already cancelled; no invitation response was changed.')
        return commit(app, event, operation, already=True)
    original_times={'start':event['start'],'end':event['end']}
    event={**event,**data,'title':data.get('summary') or event['title']}
    require_non_recurring(event,app.state())
    reason = eligibility(event, operation)
    if reason:
        raise Excluded(reason)
    if not same_slot(data.get('start'), data.get('end'), original_times):
        raise ValueError('Event time changed since discovery. Nothing written; ask for the updated scope.')
    if operation == 'calendar.decline' and (data.get('my_response_status') == 'declined' or any(a.get('is_self') and a.get('response_status') == 'declined' for a in data.get('attendees') or [])):
        return commit(app, event, operation, already=True)
    request = {'action':'verified_decline' if operation=='calendar.decline' else 'verified_remove',
               'calendar_id':event['calendar_id'], 'event_id':event['event_id'],
               'operation':operation, 'verified_event':data, 'verified_at':app.now(),
               'occurrence_only':bool(data.get('recurring_event_id')), 'authorization':'Explicit user action, target and scope; host preflight passed.'}
    trace = run('calendar-action', request)
    write_tool = 'google_calendar.respond_event' if operation=='calendar.decline' else 'google_calendar.delete_event'
    writes = [(i,c) for i,c in enumerate(trace) if c['tool']==write_tool]
    if any(c['tool'] not in READS | {write_tool} for c in trace) or len(writes)>1:
        raise ValueError('Unexpected Calendar write trace. No full success claimed; retry checks this ID.')
    if not writes:
        # Required platform approvals are reported with the actual connector error.
        details = next((str(c.get('error') or c.get('result')) for c in trace if not was_read(c)), '')
        raise ValueError('Calendar did not execute '+operation.split('.')[-1]+' for '+event['title']+'. '+details[:500])
    index,write = writes[0];args=write.get('arguments',{})
    if args.get('calendar_id')!=event['calendar_id'] or args.get('event_id')!=event['event_id'] or not was_read(write):
        raise ValueError('The requested exact-ID Calendar write failed: '+str(write.get('error') or write.get('result'))[:500])
    if operation=='calendar.decline' and args.get('response_status')!='declined':
        raise ValueError('The connector did not submit the requested decline response.')
    after = trace[index+1:]
    if operation != 'calendar.decline':
        if not any(absence(c,event) for c in after):
            raise ValueError('Write requested but exact-ID readback did not verify absence. Retry checks this ID before writing.')
    else:
        verified=event_read(after,event)
        if verified.get('my_response_status') != 'declined' and not any(a.get('is_self') and a.get('response_status')=='declined' for a in verified.get('attendees') or []):
            raise ValueError('Google did not read back the requested declined response.')
    return commit(app,event,operation)


def commit(app,event,operation,already=False):
    def update(s):
        if operation=='calendar.decline':
            s.setdefault('calendar_responses',{})[event['event_id']]={'calendar_id':event['calendar_id'],'response_status':'declined','at':app.now()}
        else:
            s.setdefault('calendar_deletions',{})[event['event_id']]={'calendar_id':event['calendar_id'],'at':app.now(),'title':event['title'],'operation':operation,
                **target_verification(event)}
            for block in s.get('task_bookings',{}).values():
                if (block['calendar_id'],block['event_id'])==(event['calendar_id'],event['event_id']):block['cancelled']=True
            for row in s.get('calendar_adds',{}).values():
                block=row.get('event') or {}
                if (block.get('calendar_id'),block.get('event_id'))==(event['calendar_id'],event['event_id']):block['cancelled']=True
        if not already:
            s.setdefault('calendar_changes',[]).append({'title':event['title'],'reason':operation+' · exact-ID readback verified','at':app.now()})
    app.change_state(update)
    verb='Declined invitation' if operation=='calendar.decline' else 'Cancelled event' if operation=='calendar.cancel' or event.get('organizer',{}).get('is_self') else 'Removed from your calendar'
    return {'reply':('Already verified: ' if already else '')+verb+' “'+event['title']+'”'+('. Target cancellation is verified; recurring-series preservation is unverified' if is_recurring(event) else '')+'. No task was deleted.',
            'calendar_deleted':{'event_id':event['event_id'],'calendar_id':event['calendar_id']} if operation!='calendar.decline' else None,
            **target_verification(event,cancelled=operation!='calendar.decline'),'entities':[]}
