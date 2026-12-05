"""Recurring writes are paused. Scope evidence is separate from target effects.

This policy has no confirmation/override switch. Provider behavior must be
established before an implementation change can enable recurring mutations.
"""
import copy
import hashlib
import json
import re

from planning import was_read
from verify_results import payload

NOTICE = ("Recurring Calendar changes are paused: the connector's occurrence scope is "
          "unverified after an unexpected parent cancellation. Approval cannot resolve this limitation.")
CODE = 'recurring_scope_unverified'
INSTANCE_ID = re.compile(r'^(.+)_\d{8}(?:T\d{6}Z)?$')
PARENT_FIELDS = ('id', 'status', 'recurrence', 'start', 'end', 'organizer', 'visibility')


def parent_id(event):
    ident = event.get('event_id') or event.get('id') or ''
    match = INSTANCE_ID.fullmatch(ident)
    return event.get('recurring_event_id') or (ident if event.get('recurrence') else match[1] if match else None)


def is_recurring(event):
    return bool(parent_id(event) or event.get('original_start_time'))


class RecurringScopeBlocked(ValueError):
    def __init__(self, event):
        self.event = copy.deepcopy(event)
        super().__init__(NOTICE)

    def result(self):
        return {'status': 'blocked', 'code': CODE, 'retryable': False,
                'reply': 'Left untouched: “'+(self.event.get('title') or self.event.get('summary') or self.event.get('event_id') or 'Calendar event')+'” · recurring scope unverified.\n'+NOTICE,
                'target_effect_verified': False, 'target_cancellation_verified': False,
                'series_preservation_verified': False, 'scope_status': 'unverified',
                'series_id': parent_id(self.event), 'entities': []}


def require_non_recurring(event, saved=None):
    ident=event.get('event_id') or event.get('id');cal=event.get('calendar_id','primary')
    known=any(key.rsplit('|',1)[-1]==ident and (key.rsplit('|',1)[0]==cal or cal=='primary' or key.startswith('primary|'))
              for key in (saved or {}).get('calendar_series_observations',{}))
    if is_recurring(event) or known:
        raise RecurringScopeBlocked(event)


def once(text):
    """Explain the policy once per response, including compound/mixed batches."""
    if NOTICE not in text:
        return text
    return text.replace(NOTICE, '').strip()+'\n'+NOTICE


def target_verification(event, cancelled=True):
    recurring = is_recurring(event)
    return {'target_effect_verified': True, 'target_cancellation_verified': cancelled,
            'series_preservation_verified': False if recurring else None,
            'scope_status': 'unverified' if recurring else 'not_applicable',
            'series_id': parent_id(event)}


def parent_snapshot(event):
    return {field: copy.deepcopy(event.get(field)) for field in PARENT_FIELDS}


def observe_reads(saved, trace, at):
    """Persist actual master readback discrepancies; never restore/retry/write.

    Search omissions are not absence evidence. Only successful explicit records
    with a recurrence definition, or an already observed master ID, qualify.
    """
    detected=[]
    observed = saved.get('calendar_series_observations', {})
    for call in trace:
        tool = call.get('tool');args = call.get('arguments', {});data = payload(call)
        if not was_read(call):
            from calendar_actions import attest_cancel
            key=args.get('calendar_id','primary')+'|'+str(args.get('event_id'))
            try:
                absent=tool=='google_calendar.read_event' and key in observed and attest_cancel([call],args)
            except ValueError:
                absent=False
            if not absent:continue
            data={'id':args['event_id'],'status':'not_found'}
        if tool == 'google_calendar.read_event':
            rows = [data] if data.get('id') == args.get('event_id') else []
        elif tool in ('google_calendar.search_events', 'google_calendar.search'):
            rows = data.get('events', [])
        else:
            continue
        for row in rows:
            ident = row.get('id');calendar = args.get('calendar_id', 'primary')
            key = calendar+'|'+str(ident)
            if not ident or row.get('recurring_event_id') or (not row.get('recurrence') and key not in observed):
                continue
            old = observed.get(key)
            new={**(old['snapshot'] if old else {}), **{field:copy.deepcopy(row[field]) for field in PARENT_FIELDS if field in row}}
            # Missing fields in a cancelled tombstone must not erase prior proof.
            changed = [k for k in PARENT_FIELDS if old and old['snapshot'].get(k) != new.get(k)]
            if old and changed:
                evidence = {'calendar_id': calendar, 'series_id': ident,
                            'before': old, 'after': {'snapshot': new, 'observed_at': at, 'read_call':copy.deepcopy(call)},
                            'changed_fields': changed, 'detected_at': at,
                            'writes_paused': True, 'retryable': False,
                            'target_cancellation_verified': None, 'series_preservation_verified': False,
                            'reply': 'Unexpected recurring-parent change detected. Related recurring writes remain paused; no restore or automatic retry was attempted.'}
                digest = hashlib.sha256(json.dumps([key, old['snapshot'], new], sort_keys=True).encode()).hexdigest()[:24]
                if digest not in saved.get('calendar_scope_incidents',{}):detected.append(evidence)
                saved.setdefault('calendar_scope_incidents', {}).setdefault(digest, evidence)
            saved.setdefault('calendar_series_observations', {})[key] = {'snapshot': new, 'observed_at': at, 'read_call':copy.deepcopy(call)}
            observed = saved['calendar_series_observations']
    return detected


def verify_series_evidence(event, before, after):
    """Read-only verifier for explicit parent + complete unaffected-sibling proof.

    No mutation path is enabled by a positive result. Complete inventories must
    come from host-validated, fully paginated provider reads, never model prose.
    """
    expected = parent_id(event)
    result = {'series_preservation_verified': False, 'scope_status': 'unverified'}
    a, b = before.get('parent'), after.get('parent')
    if not expected or not a or not b or a.get('id') != expected or b.get('id') != expected:
        return {**result, 'scope_reason': 'Exact parent before/after evidence is missing.'}
    if parent_snapshot(a) != parent_snapshot(b):
        return {**result, 'scope_status': 'discrepancy', 'scope_reason': 'The parent changed unexpectedly.'}
    if a.get('status') != 'confirmed' or not a.get('recurrence'):
        return {**result, 'scope_reason': 'An active recurring parent was not verified.'}
    if not before.get('complete') or not after.get('complete'):
        return {**result, 'scope_reason': 'Complete unaffected-sibling inventories were not verified.'}
    target = event.get('event_id') or event.get('id')
    def siblings(evidence):
        rows = evidence.get('siblings', [])
        if any(r.get('recurring_event_id') != expected or not r.get('id') for r in rows):
            return None
        return {r['id']: r for r in rows if r['id'] != target}
    left, right = siblings(before), siblings(after)
    if left is None or right is None or left != right:
        return {**result, 'scope_status': 'discrepancy', 'scope_reason': 'Unaffected sibling state differs or has invalid identities.'}
    return {'series_preservation_verified': True, 'scope_status': 'verified',
            'scope_reason': 'Exact parent and complete unaffected-sibling state match.'}


def display_receipt(receipt):
    """Correct historical display claims without rewriting their original audit."""
    result = copy.deepcopy(receipt)
    text = result.get('reply', '')
    if 'this occurrence only' in text:
        result['reply'] = text.replace('this occurrence only', 'target cancellation verified; recurring-series preservation is unverified')
        result.update(series_preservation_verified=False, scope_status='unverified')
    if result.get('reply'):
        result['reply'] = once(result['reply'])
    return result
