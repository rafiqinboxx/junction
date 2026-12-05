"""One fresh research working set per plan. SQLite history is never a model input."""
import copy
import hashlib
import json
import re
import time
from datetime import timedelta
from chat_commitments import action_key
from chat_history import apply_snapshot, valid_chat_url
from understanding import store_extractions, EXTRACTION_VERSION
from workday import change_task
from recommendation_dismissals import is_dismissed

VERSION=1


def get(app, ident):
    with app.db() as con:
        row=con.execute('SELECT content FROM research_runs WHERE id=?',(ident,)).fetchone()
    return json.loads(row[0]) if row else None


def save(app, run):
    with app.LOCK,app.db() as con:
        con.execute('CREATE TABLE IF NOT EXISTS research_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, content TEXT NOT NULL)')
        con.execute('INSERT OR REPLACE INTO research_runs VALUES (?,?,?)',(run['id'],run['status'],json.dumps(run)))


def begin(app, job):
    run={'id':job['id'],'version':VERSION,'status':'researching','started_at':app.now(),
         'conversations':{},'discovered':[],'read_failures':[],'findings':[],'extractions':{},'coverage_gaps':[],
         'timing':{},'google':{},'plan':None}
    save(app,run)
    return run


def selection(discovered, limit=8):
    """Current discovery order only; no history, task inventory, scores or quota."""
    rows=[];seen=set()
    for r in discovered[:32]:
        ident=str(r.get('id','')).lower()
        if ident in seen or not valid_chat_url(r.get('url'),ident):continue
        seen.add(ident);rows.append({k:r.get(k,'') for k in ('id','title','url','project_name','discovery_origin')})
    # Open conversations, current project lists and Home Recents each get a scan
    # lane. This chooses bounded source coverage, never ranks suggestions.
    lanes=[[r for r in rows if r.get('discovery_origin')==kind] for kind in ('open_tab','project_listing')]
    lanes.append([r for r in rows if r.get('discovery_origin') not in {'open_tab','project_listing'}])
    selected=[]
    while any(lanes) and len(selected)<limit:
        for lane in lanes:
            if lane and len(selected)<limit:selected.append(lane.pop(0))
    return {'selected':selected,'considered':rows,'limit':limit,'discovery_limit':32,
            'basis':'Current open chats, accessible project listings and Recents; bounded fresh-source coverage only'}


def capture(run, packet, at):
    """Validate in an empty container. Never merge with automatic_chats history."""
    if not isinstance(packet,dict):
        run['coverage_gaps'].append('ChatGPT did not return a fresh message packet. No historical content was substituted.')
        return
    run['reader_packet']=copy.deepcopy(packet)
    run['reader_request_id']=packet.get('request_id')
    run['reader_build']=packet.get('reader_build')
    run['discovered']=copy.deepcopy(packet.get('discovered_conversations',[]))
    run['reader_stages']=copy.deepcopy(packet.get('stages',[]))
    run['read_failures']=copy.deepcopy(packet.get('read_errors',[]))
    run['coverage_gaps'].extend(packet.get('coverage_gaps',[]))
    selected=(packet.get('selection_audit') or {}).get('selected',[])
    read_ids={r.get('id') for r in packet.get('conversations',[])}
    omitted=[r.get('id') for r in run['discovered'] if r.get('id') not in read_ids]
    run['coverage']={'discovered_count':len(run['discovered']),'read_count':len(read_ids),
        'selected_ids':[r.get('id') for r in selected],'not_read_ids':omitted,
        'project_coverage':packet.get('project_coverage',{}),'account_wide':False}
    if omitted:run['coverage_gaps'].append(f'{len(omitted)} discovered conversations were not read within the bounded source coverage.')
    if packet.get('error'):run['coverage_gaps'].append(str(packet['error'])[:500])
    if run['read_failures']:run['coverage_gaps'].append('Some selected conversations could not be read; only fresh successful reads are used.')
    records=packet.get('conversations',[])
    if not records:return
    empty={}
    apply_snapshot(empty,{**packet,'error':'','read_errors':[]},at)
    for ident,record in empty.get('automatic_chats',{}).items():
        audit=record.get('capture_audit',{})
        if not audit.get('latest_window_verified') or not audit.get('rendered_identity_verified') or audit.get('rendered_conversation_id')!=ident:
            run['read_failures'].append({'id':ident,'error':'Fresh latest-message window and rendered conversation identity were not verified.'})
            run['coverage_gaps'].append('A returned message window lacked current identity/latest-boundary evidence and was excluded.')
            continue
        run['conversations'][ident]=record
    run['coverage']['read_count']=len(run['conversations'])
    run['captured_at']=at.isoformat()


def extract(app, run, job):
    """Fresh text only, processed in bounded batches; no task comparison call."""
    scratch={'automatic_chats':copy.deepcopy(run['conversations']),'context_extractions':{}}
    rows=list(run['conversations'].values())
    for start in range(0,len(rows),4):
        if time.time()>=job['refresh_deadline']:
            run['coverage_gaps'].append('Finding extraction reached the refresh time limit. Unprocessed chats remain saved without inferred findings.')
            break
        inputs=[]
        for r in rows[start:start+4]:
            messages=r['excerpts'][-16:]
            inputs.append({'id':r['id'],'title':r['title'],'fingerprint':r['fingerprint'],
                'source_facts':{'url':r['url'],'current_project_name':r.get('project_name'),'capture_time':r['observed_at'],
                                'conversation_updated_at':r.get('source_updated_at'),'capture_audit':r.get('capture_audit')},
                'messages':[{'id':m['message_id'],'role':m['author'],'text':m['text'],
                             'captured_at':m['captured_at'],'message_updated_at':m.get('source_updated_at')} for m in messages],
                'window':{'mode':'fresh_run','rendered_history_partial':True,'captured_messages':len(r['excerpts']),
                          'messages_supplied':len(messages),'older_captured_messages_omitted':len(r['excerpts'])-len(messages)}})
        app.set_job_stage(job,'extracting','Reading current discussions · finding useful next actions')
        began=time.perf_counter()
        try:
            answer,evidence=app.tool_free(app.execute,'research-findings',{'conversations':inputs})
            from conversation import validate
            validate(answer,json.loads((app.ROOT/'config/context-extract.schema.json').read_text()))
            ids=[r.get('id') for r in answer.get('conversations',[])]
            if set(ids)!={r['id'] for r in inputs} or len(ids)!=len(inputs):raise ValueError('Findings omitted or repeated a conversation.')
            store_extractions(scratch,answer,app.current_time(),inputs)
            run.setdefault('finding_runs',[]).append(evidence)
        except (Exception,SystemExit) as error:
            run['coverage_gaps'].append('Current discussion analysis could not finish: '+str(error)[:350])
        job['timing']['extraction_ms']=round(job['timing'].get('extraction_ms',0)+(time.perf_counter()-began)*1000,2)
        run['extractions']=copy.deepcopy(scratch['context_extractions'])
        save(app,run)
    found=[]
    for ident,e in scratch['context_extractions'].items():
        r=run['conversations'][ident]
        for item in e.get('items',[]):
            m=next((m for m in r['excerpts'] if m['message_id']==item['message_id'] and item['quote'] in m['text']),None)
            if not m:continue
            key=action_key(item['title'])
            if any(action_key(f['title'])==key and f['source'].get('conversation_id')==ident for f in found):continue
            proposal=hashlib.sha256((run['id']+'\n'+ident+'\n'+key).encode()).hexdigest()[:24]
            source={'name':'ChatGPT recent chats (Edge)','title':r['title'],'conversation_id':ident,'url':r['url'],
                'message_id':m['message_id'],'quote':item['quote'],'timestamp':m.get('source_updated_at') or m['captured_at'],
                'timestamp_label':'Source time' if m.get('source_updated_at') else 'Captured',
                'observed_at':m['captured_at'],'captured_at':m['captured_at'],'live_verified_at':r['observed_at'],
                'source_updated_at':m.get('source_updated_at'),'conversation_updated_at':r.get('source_updated_at')}
            found.append({'id':proposal,'task_id':proposal,'proposal_id':proposal,'research_run_id':run['id'],
                'title':item['title'],'first_action':item['first_action'],'project':r.get('project_name') or 'Personal',
                'proposal_kind':item['kind'],'source':source,'why':item['why'],'minutes':25,'preview':True,'proposal_saved':False})
    for item in run.get('google',{}).get('candidates',[]):
        if item.get('status')!='pending':continue
        row=copy.deepcopy(item);proposal=hashlib.sha256((run['id']+'\n'+row['id']).encode()).hexdigest()[:24]
        row.update(id=proposal,task_id=proposal,proposal_id=proposal,research_run_id=run['id'],proposal_saved=False,preview=True)
        found.append(row)
    run['findings']=found


def active_matches(saved, finding):
    """Conservative local identity, only unfinished records. No model or history."""
    matches=[];key=action_key(finding['title']);proof=finding.get('source',{})
    for task in saved.get('tasks',{}).values():
        if task.get('status') not in {'pending','waiting'}:continue
        scope=action_key(finding.get('project') or 'Personal');task_scope=action_key(task.get('project') or 'Personal')
        compatible=scope=='personal' or task_scope=='personal' or scope==task_scope
        exact=action_key(task['title'])==key and compatible
        refs=task.get('research_action_refs',[])
        linked=any(ref.get('action_key')==key and ref.get('conversation_id')==proof.get('conversation_id') for ref in refs)
        if exact or linked:matches.append(task)
    return matches


def task_label(task,at):
    date=task.get('scheduled_date',task.get('deferred_until') or (task.get('planned_at') or '')[:10])
    if task.get('backlog') or not date or date<at.date().isoformat():return 'Already in Backlog'
    if date==(at.date()+timedelta(days=1)).isoformat():return 'Already in Tomorrow'
    if date==at.date().isoformat():return 'Already in Today'
    return 'Already scheduled for '+date


def decorate(saved,plan,at):
    result=copy.deepcopy(plan)
    for row in result.get('priorities',[]):
        matches=active_matches(saved,row)
        row.pop('existing_task_id',None);row.pop('existing_task_label',None)
        if len(matches)==1:
            row.update(existing_task_id=matches[0]['id'],existing_task_label=task_label(matches[0],at))
        if is_dismissed(saved,proposal_id=row['proposal_id'],plan_id=plan['id']):row['dismissed']=True
        else:row.pop('dismissed',None)
    return result


def accept(saved,draft,at):
    # A receipt for this very plan prevents retries from creating another task,
    # even if the accepted task is completed/deleted before a late retry arrives.
    receipt=saved.get('research_acceptances',{}).get(draft['proposal_id'])
    if receipt:
        task=saved.get('tasks',{}).get(receipt['task_id'])
        if not task:raise ValueError('The accepted task is missing; nothing was recreated.')
        return task
    matches=active_matches(saved,draft)
    if len(matches)>1:raise ValueError('Several unfinished tasks have this action name. Open the intended task to resolve the match; nothing was created.')
    if matches:task=matches[0]
    else:
        project=next((p for p in saved.get('projects',{}).values() if not p.get('deleted_at') and p.get('name','').casefold()==draft.get('project','').casefold()),None)
        data={'action':'add','title':draft['title'],'first_action':draft.get('first_action',''),'bucket':'today'}
        if project:data['project_id']=project['id']
        change_task(saved,data,at);task=saved['tasks'][saved['last_manual_task']]
        proof=draft['source'];task['evidence']={'kind':'chat_capture' if proof.get('conversation_id') else 'manual',
            'id':proof.get('conversation_id') or proof.get('message_id') or draft['id'],'title':proof['title'],
            'at':proof['timestamp'],'quote':proof['quote'],'url':proof.get('url'),'message_id':proof.get('message_id')}
    saved.setdefault('research_acceptances',{})[draft['proposal_id']]={'task_id':task['id'],'run_id':draft['research_run_id'],'at':at.isoformat()}
    ref={'conversation_id':draft['source'].get('conversation_id'),'action_key':action_key(draft['title'])}
    if ref not in task.setdefault('research_action_refs',[]):task['research_action_refs'].append(ref)
    for plan in [saved.get('day_recommendation'),saved.get('prepared_plan')]:
        if plan and plan.get('id')==draft['research_run_id']:
            for row in plan.get('priorities',[]):
                if row.get('proposal_id')==draft['proposal_id']:row['accepted_task_id']=task['id'];row['proposal_saved']=True
    return task


def execute(app,job,route,text):
    began=time.perf_counter()
    run=begin(app,job)
    try:
        sources=app.refresh_sources(job,{**route,'read_chat':True,'read_google':True},text) or {}
        capture(run,sources.get('chat'),app.current_time())
        run['google']=sources.get('google') if isinstance(sources.get('google'),dict) else {'coverage_gaps':['Google returned no fresh research evidence; previous information was not used.']}
        run['coverage_gaps'].extend(run['google'].get('coverage_gaps',[]))
        save(app,run)
        extract(app,run,job)
        app.set_job_stage(job,'saving','Saving this research run and its suggestions')
        generated=app.now()
        issues=run['coverage_gaps']
        checks=[{'name':'ChatGPT recent chats (Edge)','status':'cached' if not run['conversations'] else 'refreshed',
            'last_successful_check':run.get('captured_at') if run['conversations'] else None,
            'issue':'; '.join(issues),'count':len(run['conversations']),'account_wide':False}]
        checks+=run['google'].get('source_checks',[])
        count=len(run['findings']);summary=f'{count} '+('suggestion is' if count==1 else 'suggestions are')+' ready to review.' if count else 'No actionable suggestions found in the freshly checked discussions.'
        if issues:summary+= ' Coverage is incomplete; unread sources were not used.'
        plan={'id':run['id'],'research_version':VERSION,'research_run_id':run['id'],'date':app.current_time().date().isoformat(),
              'generated_at':generated,'prepared_at':generated,'direction':route.get('direction',''),
              'priorities':run['findings'],'sources':checks,'coverage_gaps':issues,'partial':bool(issues),
              'source_snapshot':{'chat_read_request_id':run.get('reader_request_id'),'chats':[
                  {k:r.get(k) for k in ['id','title','fingerprint','observed_at','source_updated_at','last_read_message_ids','capture_audit']} for r in run['conversations'].values()]},
              'outcome':{'kind':'incomplete' if issues and not count else 'updated' if count else 'empty','count':count,'summary':summary,
                         'failed_sources':['Incomplete source coverage'] if issues else [],'generated_at':generated}}
        run.update(status='partial' if issues else 'complete',completed_at=generated,timing={**copy.deepcopy(job['timing']),'total_research_ms':round((time.perf_counter()-began)*1000,2)},plan=plan)
        def publish(saved):
            # Verify the durable run is still the active job before publication.
            active=app.get_refresh_job(running_only=True)
            if active and active['id']!=job['id']:raise ValueError('Research was superseded; its evidence remains in history.')
            current=decorate(saved,plan,app.current_time())
            saved['prepared_context']={'completed_at':generated,'status':'partial' if issues else 'ready'}
            saved['prepared_plan']=current
            saved['day_recommendation']=copy.deepcopy(current)
        save(app,run)
        app.change_state(publish)
        return {'reply':summary,'day_plan':plan,'status':run['status']}
    except (Exception,SystemExit) as error:
        run.update(status='failed',completed_at=app.now(),error=str(error)[:500],timing=copy.deepcopy(job['timing']))
        save(app,run)
        raise
