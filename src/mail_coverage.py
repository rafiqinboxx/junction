"""Per-message Gmail coverage, verified against actual searches and content reads.

A mailbox cursor is a coverage frontier, never proof that one arbitrary message
was read. Deferred or unaccounted IDs retain that frontier for the next run.
"""
import hashlib
import json
from planning import normalize,was_read,TEST_WORK
from verify_results import payload

VERSION=1
DECISIONS={'actionable','not_actionable','excluded','deferred','previously_evaluated'}


def fingerprint(row):
    return hashlib.sha256(json.dumps({k:row.get(k) for k in ['id','thread_id','subject','snippet','email_ts']},sort_keys=True).encode()).hexdigest()


def searches(trace):
    found={}
    for call in trace:
        if call['tool'].startswith('gmail.search_') and was_read(call):
            for row in payload(call).get('emails',[]):
                if row.get('id'):found[row['id']]=row
            for ident in payload(call).get('message_ids',[]):
                if isinstance(ident,str):found.setdefault(ident,{'id':ident})
    return found


def search_gaps(trace):
    pages=[c for c in trace if c['tool'].startswith('gmail.search_') and was_read(c)]
    missing=[]
    for call in pages:
        token=payload(call).get('next_page_token')
        if not token:continue
        query=' '.join(sorted(call.get('arguments',{}).get('query','').split()))
        if not any(c.get('arguments',{}).get('next_page_token')==token and
                   ' '.join(sorted(c.get('arguments',{}).get('query','').split()))==query for c in pages):
            missing.append('A Gmail search page was not screened')
    return missing


def context(saved):
    ledger=saved.get('work_sync',{}).get('gmail_coverage',{})
    assessments=ledger.get('assessments',{})
    recheck={}
    for candidate in saved.get('source_action_candidates',{}).values():
        source=candidate.get('source',{})
        if candidate.get('status')=='pending' and source.get('name')=='Gmail' and source.get('message_id'):
            recheck[source['message_id']]={'message_id':source['message_id'],'title':candidate['title']}
    return {'gmail_coverage_version':VERSION,
            'gmail_assessed':{i:{k:r.get(k) for k in ['fingerprint','decision','reason','supporting_text']} for i,r in assessments.items() if r.get('decision') in ['excluded','not_actionable']},
            'gmail_pending_ids':list(ledger.get('pending_ids',[])),
            'gmail_recheck':list(recheck.values())}


def audit(trace, mail, answer, request):
    found=searches(trace);prior=request.get('gmail_assessed',{})
    recheck={r['message_id'] for r in request.get('gmail_recheck',[])}
    expected=set(found)|recheck|set(request.get('gmail_pending_ids',[]))
    records={};invalid=[];seen=set()
    tasks={t['source_id'] for t in answer.get('tasks',[]) if t['source_kind']=='gmail' and t['source_id'] in mail
           and len(normalize(t.get('quote','')))>=8 and normalize(t.get('quote','')) in normalize(mail[t['source_id']]['text'])
           and not TEST_WORK.search(' '.join(t.get(k,'') for k in ['title','project','first_action','reason','quote']))}
    for item in answer.get('mail_coverage',[]):
        ident=item.get('message_id');decision=item.get('decision');reason=str(item.get('reason') or '').strip();quote=str(item.get('supporting_text') or '').strip()
        if ident in seen or ident not in expected|set(mail):invalid.append(str(ident)+': repeated or unobserved ID');continue
        seen.add(ident)
        summary=found.get(ident,{});brief=summary.get('subject','')+' '+summary.get('snippet','')
        fp=fingerprint(summary) if summary else None
        entry={'message_id':ident,'thread_id':summary.get('thread_id') or mail.get(ident,{}).get('thread_id') or ident,
               'fingerprint':fp,'decision':decision,'reason':reason,'supporting_text':quote,'full_content_read':ident in mail}
        failure=None
        if decision not in DECISIONS or len(reason)<8:failure='Missing explicit assessment/reason'
        elif decision=='actionable' and (ident not in mail or ident not in tasks):failure='Actionable result needs a current full read and extracted candidate'
        elif decision=='not_actionable' and (ident not in mail or not quote or normalize(quote) not in normalize(mail[ident]['text'])):failure='Non-actionable content decision lacks a matching full read/quote'
        elif decision=='excluded' and (ident in recheck or not quote or normalize(quote) not in normalize(brief)):failure='Summary exclusion lacks matching search evidence or would skip an open action'
        elif decision=='previously_evaluated':
            old=prior.get(ident,{})
            if ident in recheck or not fp or old.get('fingerprint')!=fp or old.get('decision') not in ['excluded','not_actionable']:failure='Prior assessment is absent or source summary changed'
            else:entry.update(decision=old['decision'],reason=old['reason'],supporting_text=old['supporting_text'],reused=True)
        if failure:entry.update(decision='deferred',reason=failure);invalid.append(ident+': '+failure)
        records[ident]=entry
    for ident in expected-set(records):
        summary=found.get(ident,{})
        records[ident]={'message_id':ident,'thread_id':summary.get('thread_id') or ident,'fingerprint':fingerprint(summary) if summary else None,
                        'decision':'deferred','reason':'No verified per-message evaluation returned','supporting_text':'','full_content_read':ident in mail}
    pending=sorted(ident for ident,row in records.items() if ident in expected and row['decision']=='deferred')
    gaps=search_gaps(trace)
    issues=[]
    if pending:issues.append(f'Gmail coverage incomplete: {len(pending)} message(s) still need evaluation; the coverage cursor was not advanced.')
    if invalid:issues.append('Gmail assessment contained invalid IDs; coverage cursor retained.')
    if gaps:issues.append('Gmail search pagination incomplete; coverage cursor retained.')
    return {'version':VERSION,'found_count':len(found),'required_count':len(expected),'content_read_count':len(mail),
            'evaluated_count':len(expected)-len(pending),'pending_ids':pending,'invalid':invalid,'records':records,
            'search_gaps':gaps,'complete':not pending and not invalid and not gaps,
            'issue':' '.join(issues)}


def commit(work, assessment, at):
    ledger=work.setdefault('gmail_coverage',{'version':VERSION,'assessments':{}})
    ledger['version']=VERSION
    for ident,row in assessment['records'].items():ledger.setdefault('assessments',{})[ident]={**row,'checked_at':at}
    ledger.update(pending_ids=assessment['pending_ids'],last_audit_at=at,last_audit_complete=assessment['complete'],
                  found_count=assessment['found_count'],evaluated_count=assessment['evaluated_count'],content_read_count=assessment['content_read_count'])
