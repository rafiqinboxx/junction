"""New-work discovery. Stable links first; cached semantic reconciliation otherwise.

No task queue ranking, automatic acceptance, project-wide suppression or model code.
"""
import copy
import hashlib
import json
from planning import normalize, stable_id, apply_candidates, evidenced_deadline, record_change, scratchpad_note_ids
from chat_commitments import chat_proposals, action_key
from recommendation_dismissals import is_dismissed

VERSION=1

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def raw_candidates(saved, audit=None, *, plan_id=None):
    plan_id = (saved.get('day_recommendation') or {}).get('id') if plan_id is None else plan_id
    rows=chat_proposals(saved,audit,include_tracked=True,include_dismissed=True,plan_id='')
    from chat_history import chat_records
    from source_eligibility import chat_source_status
    records=chat_records(saved)
    for ident,row in list(rows.items()):
        record=records.get(row.get('chat_id'),{})
        status,reason=chat_source_status(saved,record)
        if status!='live_verified':
            if audit is not None:audit.append({'proposal_id':ident,'conversation_id':row.get('chat_id'),'title':row['title'],
                'decision':'suppressed','reason':reason,'source_status':status,'source':row['source']})
            del rows[ident]
        else:
            row['context_revision']=digest([record.get('fingerprint'),record.get('project_name'),record.get('url')])
            row['source'].update(conversation_id=record['id'], availability=status,
                live_verified_at=record['availability']['verified_at'], verification_request_id=record['availability']['request_id'], live_window_hash=record.get('last_read_window_hash'),
                supporting_message_read_now=row['source'].get('message_id') in record.get('last_read_message_ids',[]))
    for ident,item in saved.get('source_action_candidates',{}).items():
        if item.get('status')!='pending':continue
        proof = item.get('proposed_task', {}).get('evidence', {})
        note_id = proof.get('id') or item.get('source', {}).get('message_id')
        if note_id in scratchpad_note_ids(saved):
            note = next(n for n in saved.get('notes', []) + saved.get('captures', []) if n['id'] == note_id)
            if not plan_id or item.get('scratchpad_plan_id') != plan_id or note.get('deleted_at') or proof.get('at') != (note.get('updated_at') or note.get('at')) or not (proof.get('quote') or item.get('source',{}).get('quote')) or (proof.get('quote') or item.get('source',{}).get('quote')) not in note.get('text',''):
                if audit is not None:audit.append({'proposal_id':ident, 'decision':'suppressed', 'reason':'Scratchpad note not requested for this plan or its evidence changed'})
                continue
        edit=saved.get('chat_proposal_state',{}).get(ident,{})
        rows[ident]={**item,'id':ident,'title':edit.get('title') or item['title'],'approved_task_id':edit.get('task_id'),
                     'task_id':edit.get('task_id'),'proposal_kind':'commitment','evidence_revision':item['evidence_revision'],
                     'minutes':item.get('minutes',25),'dismissed':False}
    return rows


def collect_sources(saved,candidates,mail,notes,at, *, note_plan_id=None):
    """Validate captured mail/notes without silently turning discoveries into tasks."""
    rejected=[]
    for candidate in candidates:
        if candidate.get('source_kind') == 'note' and candidate.get('source_id') in scratchpad_note_ids(saved) and not note_plan_id:
            rejected.append({'title':candidate['title'], 'source_id':candidate['source_id'], 'reason':'Scratchpad notes require an explicit request for this plan'})
            continue
        scratch={'tasks':{}}
        accepted,bad=apply_candidates(scratch,[candidate],mail,notes,at);rejected.extend(bad)
        for ident in accepted:
            task=scratch['tasks'][ident];proof=task['evidence']
            key='source-action:'+proof['kind']+':'+str(proof.get('thread_id') or proof['id'])+':'+action_key(task['title'])
            proposal=stable_id(key)
            saved.setdefault('source_action_candidates',{})[proposal]={
                'id':proposal,'title':task['title'],'first_action':task['first_action'],'project':task['project'],
                'status':task['status'],'minutes':task['minutes'],'proposed_task':task,'hinted_task_id':candidate.get('existing_id'),
                'source':{'name':'Gmail' if proof['kind']=='gmail' else 'Project note','title':proof['title'],'url':proof.get('url'),
                    'quote':proof['quote'],'message_id':proof['id'],'timestamp':proof['at'],'timestamp_label':'Source time',
                    'source_updated_at':proof['at'],'observed_at':at},'evidence_revision':digest(proof),'origin':'source_capture',
                **({'scratchpad_plan_id':note_plan_id} if proof['kind']=='note' and proof['id'] in scratchpad_note_ids(saved) else {})}
    return rejected


def inventory_signature(saved):
    return digest({'version':VERSION,'tasks':saved.get('tasks',{}),'accepted':saved.get('accepted_suggestions',{}),
                   'edits':{k:{'task_id':v['task_id']} for k,v in saved.get('chat_proposal_state',{}).items() if v.get('task_id')},
                   'resolutions':[{'id':k,'title':v['title'],'status':v.get('status'),'source':v.get('source')} for k,v in saved.get('source_action_candidates',{}).items() if v.get('status')!='pending']})


def cache_key(saved,rows=None):
    rows=rows if rows is not None else raw_candidates(saved)
    return digest({'inventory':inventory_signature(saved),'candidates':{k:{f:r.get(f) for f in ('id','first_action','project','evidence_revision','approved_task_id','task_id','context_revision')} for k,r in rows.items()}})


def decisions(saved,rows):
    """A stale 'new' verdict is never enough to display a suggestion."""
    cache=saved.get('discovery_reconciliation',{})
    if cache.get('key')==cache_key(saved,rows):return copy.deepcopy(cache.get('decisions',{}))
    result={}
    for ident,row in rows.items():
        linked=(saved.get('accepted_suggestions',{}).get(ident) or {}).get('task_id') or (saved.get('suggestion_task_links',{}).get(ident) or {}).get('task_id') or row.get('approved_task_id') or row.get('task_id')
        if linked:
            result[ident]={'decision':'tracked','task_id':linked,'reason':'Saved action/task link','canonical_id':None}
    # No inventory and one candidate: there is nothing to reconcile it against.
    if not saved.get('tasks') and len(rows)==1:
        ident=next(iter(rows));result.setdefault(ident,{'decision':'new','task_id':None,'reason':'No tracked work or competing candidate','canonical_id':None})
    # Exact action names are evidence of duplication, never evidence of novelty.
    for ident,row in rows.items():
        if ident in result:continue
        matches=[t for t in saved.get('tasks',{}).values() if action_key(t['title'])==action_key(row['title'])]
        if len(matches)==1:
            result[ident]={'decision':'tracked','task_id':matches[0]['id'],'reason':'Same underlying named action; semantic detail check pending','canonical_id':None}
    return result


def inputs(saved, *, plan_id=None):
    rows=raw_candidates(saved, plan_id=plan_id)
    if not rows:return None
    if saved.get('discovery_reconciliation',{}).get('key')==cache_key(saved,rows):return None
    if not saved.get('tasks') and len(rows)==1:return None
    known=decisions(saved,rows)
    if len(known)==len(rows):
        unchanged=True
        for ident,row in rows.items():
            link=saved.get('suggestion_task_links',{}).get(ident) or saved.get('accepted_suggestions',{}).get(ident) or {}
            task=saved.get('tasks',{}).get(known[ident].get('task_id'),{})
            if link.get('evidence_revision')!=row.get('evidence_revision') and normalize((task.get('evidence') or {}).get('quote',''))!=normalize(row['source']['quote']):unchanged=False
        if unchanged:return None
    return {'key':cache_key(saved,rows),'plan_id':plan_id,'candidates':list(rows.values()),
        'tasks':[{k:t.get(k) for k in ['id','title','project','project_id','status','first_action','context','due_date','due_time','scheduled_date','planned_at','deferred_until','backlog','evidence','source_keys','updated_at','manual_at']} for t in saved.get('tasks',{}).values()],
        'conversation_context':[{ 'id':ident, 'project_name':record.get('project_name'), 'url':record.get('url'), 'understanding':saved.get('context_extractions',{}).get(ident,{}).get('understanding'),
            'latest_messages':[{'id':m['message_id'],'role':m['author'],'text':m['text'][-2500:]} for m in record.get('excerpts',[]) if m['message_id'] in record.get('last_read_message_ids',[])][-4:]}
            for ident,record in saved.get('automatic_chats',{}).items() if ident in {r.get('chat_id') for r in rows.values()}],
        'accepted_suggestions':saved.get('accepted_suggestions',{}),
        'source_resolutions':[r for r in saved.get('source_action_candidates',{}).values() if r.get('status')!='pending']}


def store(saved,answer,request,at):
    from conversation import validate
    from pathlib import Path
    validate(answer,json.loads((Path(__file__).resolve().parents[1]/'config/reconcile-actions.schema.json').read_text()))
    rows=raw_candidates(saved, plan_id=request.get('plan_id'))
    if request['key']!=cache_key(saved,rows):raise ValueError('Work changed during reconciliation; recompute before display.')
    seen={};tasks=saved.get('tasks',{})
    for item in answer.get('decisions',[]):
        ident=item['candidate_id'];kind=item['decision'];task_id=item.get('task_id');canonical=item.get('canonical_id')
        if ident not in rows or ident in seen:raise ValueError('Unknown or repeated reconciliation candidate.')
        if kind not in {'new','tracked','completed','deleted','update','duplicate','not_actionable'}:raise ValueError('Unsupported reconciliation decision.')
        if kind in {'tracked','completed','deleted','update'} and task_id not in tasks:raise ValueError('Reconciliation must use an existing stable task ID.')
        if kind=='new' and (task_id or canonical):raise ValueError('A new action cannot already target tracked work.')
        bound=rows[ident].get('approved_task_id') or (saved.get('accepted_suggestions',{}).get(ident) or {}).get('task_id')
        if bound and (kind=='new' or (task_id and task_id!=bound)):raise ValueError('Saved acceptance link cannot be replaced by a different action.')
        if kind=='completed' and tasks[task_id].get('status')!='done':raise ValueError('Completion must reflect actual saved work state.')
        if kind=='deleted' and tasks[task_id].get('status')!='deleted':raise ValueError('Deletion must reflect actual saved work state.')
        if kind=='duplicate' and (canonical not in rows or canonical==ident):raise ValueError('Duplicate requires a different candidate ID.')
        if tasks.get(task_id,{}).get('status') in {'done','deleted'} and kind=='update':raise ValueError('Completed/deleted work cannot be reopened by a source update.')
        patch=item.get('update')
        if kind=='update':
            if not isinstance(patch,dict) or not isinstance(patch.get('quote'),str) or patch.get('quote') not in rows[ident]['source']['quote']:raise ValueError('Update needs exact captured source evidence.')
            if not patch.get('quote'):raise ValueError('Empty update evidence.')
            if patch.get('due_date'):
                due,_=evidenced_deadline(patch['due_date'],patch.get('due_time'),patch['quote'])
                if not due:raise ValueError('A changed deadline must be explicitly written in the source quote.')
        elif patch:raise ValueError('Only an update decision may carry a patch.')
        item=copy.deepcopy(item)
        if kind=='update' and tasks[task_id].get('manual_at'):
            from verify_results import parse_time
            stamp=rows[ident]['source'].get('source_updated_at')
            try:newer=bool(stamp and parse_time(stamp)>parse_time(tasks[task_id]['manual_at']))
            except (ValueError,TypeError):newer=False
            if not newer:
                item.update(decision='tracked',update=None,pending_update=patch,reason='Existing task has newer explicit user choices; source update requires review, not a duplicate.')
        seen[ident]={**item,'reason':str(item['reason'])[:1000]}
    if set(seen)!=set(rows):raise ValueError('Reconciliation omitted source candidates; no unverified new actions displayed.')
    for ident,item in seen.items():
        if item['decision']=='duplicate' and seen[item['canonical_id']]['decision']=='duplicate':raise ValueError('Duplicate chains are not a valid action identity.')
    for ident,item in seen.items():
        if item['decision'] in {'tracked','completed','deleted','update'}:
            saved.setdefault('suggestion_task_links',{})[ident]={'task_id':item['task_id'],'evidence_revision':rows[ident].get('evidence_revision'),'at':at,'reason':item['reason']}
        if item['decision']=='duplicate':saved.setdefault('suggestion_aliases',{})[ident]=item['canonical_id']
        else:saved.get('suggestion_aliases',{}).pop(ident,None)
        if item['decision']=='new':saved.get('suggestion_task_links',{}).pop(ident,None)
        if item.get('pending_update'):
            task=tasks[item['task_id']];event_id=digest([task['id'],rows[ident].get('evidence_revision'),item['pending_update']])
            if event_id not in saved.setdefault('discovery_pending_updates',{}):
                saved['discovery_pending_updates'][event_id]={'task_id':task['id'],'candidate_id':ident,'patch':item['pending_update'],'source':rows[ident]['source'],'at':at,'reason':item['reason']}
                saved.setdefault('work_mail_signals',[]).append({'id':event_id,'task_id':task['id'],'kind':'deadline' if item['pending_update'].get('due_date') else 'commitment','title':'Review source update: '+task['title'],'reason':item['reason'],'at':at,'url':rows[ident]['source'].get('url'),'deadline':True,'source':rows[ident]['source']['name']})
        if item['decision']=='update':
            task=tasks[item['task_id']];patch=item['update'];event_id=digest([item['task_id'],rows[ident].get('evidence_revision'),patch])
            if event_id not in saved.setdefault('discovery_task_updates',{}):
                before={k:copy.deepcopy(task.get(k)) for k in ['due_date','due_time','context']}
                if patch.get('due_date'):
                    task['due_date'],task['due_time']=evidenced_deadline(patch['due_date'],patch.get('due_time'),patch['quote'])
                if patch.get('details'):
                    addition='Source update: '+patch['quote']
                    if addition not in task.get('context',''):task['context']=(task.get('context','')+'\n'+addition).strip()
                task['updated_at']=at
                saved['discovery_task_updates'][event_id]={'task_id':task['id'],'candidate_id':ident,'before':before,'source':rows[ident]['source'],'at':at,'patch':patch}
                record_change(saved,at,task,detail='Updated existing task from new source evidence; no duplicate created.')
    saved.pop('discovery_reconciliation_issue',None)
    saved['discovery_reconciliation']={'key':cache_key(saved,raw_candidates(saved,plan_id=request.get('plan_id'))),'decisions':seen,'at':at,'status':'complete'}


def suggestions(saved,plan_id=None,audit=None):
    raw_audit=[];rows=raw_candidates(saved,raw_audit,plan_id=plan_id);resolved=decisions(saved,rows);found={}
    if audit is not None:audit.extend(r for r in raw_audit if r.get('proposal_id') not in rows)
    for ident,row in rows.items():
        result=resolved.get(ident);reason=None
        link=(saved.get('accepted_suggestions',{}).get(ident) or {}).get('task_id') or row.get('approved_task_id')
        alias=saved.get('suggestion_aliases',{}).get(ident)
        if alias:link=link or (saved.get('accepted_suggestions',{}).get(alias) or {}).get('task_id')
        if link:reason='Already accepted; saved task link retained'
        elif not result:reason='Semantic reconciliation pending; not displayed as new'
        elif result['decision']!='new':reason=result['reason']
        elif is_dismissed(saved,proposal_id=ident,plan_id=plan_id):reason='Dismissed in this plan only'
        if audit is not None:audit.append({'proposal_id':ident,'conversation_id':row.get('chat_id'),'title':row['title'],'decision':'suppressed' if reason else 'new','reason':reason or 'Untracked actionable work','task_id':link or (result or {}).get('task_id'),'source':row['source']})
        if not reason:found[ident]=row
    return found


def accept(saved,draft,at):
    """Idempotent task adoption; the accepted action vanishes from discovery."""
    old_rows=raw_candidates(saved);old_decisions=decisions(saved,old_rows)
    ident=draft['id'];canonical=saved.get('suggestion_aliases',{}).get(ident,ident)
    links=saved.get('accepted_suggestions',{});matched=decisions(saved,raw_candidates(saved)).get(ident,{})
    task_id=(links.get(canonical) or {}).get('task_id') or draft.get('approved_task_id') or draft.get('task_id') or matched.get('task_id')
    task=saved.get('tasks',{}).get(task_id)
    if task_id and not task:raise ValueError('The saved task link is missing; nothing was recreated.')
    if task and task.get('status') in {'done','deleted'}:raise ValueError('This work is completed or explicitly deleted; it was not reopened.')
    if not task:
        if ident not in suggestions(saved,plan_id=''):raise ValueError('This action has not been verified as new; refresh the source check.')
        change={'action':'add','title':draft['title'],'project':draft['project'],'first_action':draft.get('first_action') or draft['title']}
        from workday import change_task
        change_task(saved,change,at);task=saved['tasks'][saved['last_manual_task']]
        if draft.get('chat_id'):
            proof=draft['source'];task['evidence']={'kind':'chat_capture','id':draft['chat_id'],'title':proof['title'],'at':proof['timestamp'],'url':proof.get('url'),'quote':proof['quote'],'message_id':proof.get('message_id')}
        if draft.get('proposed_task'):
            original=draft['proposed_task'];task.update(evidence=copy.deepcopy(original['evidence']),source_keys=list(original.get('source_keys',[])),due_date=original.get('due_date',''),due_time=original.get('due_time',''))
    saved.setdefault('accepted_suggestions',{})[canonical]={'task_id':task['id'],'at':at.isoformat(),'evidence_revision':draft.get('evidence_revision')}
    saved.setdefault('chat_proposal_state',{}).setdefault(ident,{})['task_id']=task['id']
    if draft.get('chat_id'):
        record=saved.get('automatic_chats',{}).get(draft['chat_id']) or saved.get('captured_chats',{}).get(draft['chat_id'])
        if record and task['id'] not in record.setdefault('task_ids',[]):record['task_ids'].append(task['id'])
    old_decisions[ident]={'decision':'tracked','task_id':task['id'],'canonical_id':None,'reason':'Accepted into task list'}
    saved['discovery_reconciliation']={'key':cache_key(saved),'decisions':old_decisions,'at':at.isoformat(),'status':'complete'}
    return task
