"""Bounded local interpretation and read-only advice; no source acquisition."""
import copy
import csv
import re
from planning import normalize

NUMBERS={word:i for i,word in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split())}
def number(value):return int(value) if value.isdigit() else NUMBERS.get(value.lower())
def requested_count(text):
    m=re.search(r'\b(?:add|create|make|include|with)\s+(\d+|'+ '|'.join(NUMBERS)+r')\s+(?:new\s+)?tasks\b',text,re.I)
    return number(m[1]) if m else None

def title_list(text):
    body=text.strip().rstrip('.!')
    body=re.sub(r'^(?:(?:the|those)\s+)?(?:(?:\d+|'+ '|'.join(NUMBERS)+r')\s+)?(?:tasks?|titles?|names?)\s+(?:will be called|should be called|are called|will be|are|called|named)\s*:?\s*','',body,flags=re.I)
    body=re.sub(r'^(?:call them|use these titles|their names are)\s*:?\s*','',body,flags=re.I)
    delimiter=';' if ';' in body else '\n' if '\n' in body else ','
    rows=next(csv.reader([body.replace('\n',';') if delimiter=='\n' else body],delimiter=';' if delimiter=='\n' else delimiter,skipinitialspace=True))
    if len(rows)==1 and not body.startswith(('"',"'")):rows=re.split(r'\s+and\s+',body,flags=re.I)
    return [re.sub(r'^(?:and\s+|[-•]\s*|\d+[.)]\s*)','',r.strip(),flags=re.I).strip(' "\'') for r in rows if r.strip()]

def literal_title_reply(text):
    framed=bool(re.match(r'^(?:(?:the|those)\s+)?(?:(?:\d+|'+ '|'.join(NUMBERS)+r')\s+)?(?:tasks?|titles?|names?)\s+(?:will be called|should be called|are called|will be|are|called|named)\b|^(?:call them|use these titles|their names are)\b',text,re.I))
    return framed or not re.search(r'\b(?:as the|first|second|third|fourth|finally|should|would|want|please|begin|next)\b',text,re.I)

def advice_question(text):
    t=normalize(text)
    return bool(re.search(r'\b(?:tasks?|work|pending|first|next)\b',t) and re.search(r'\b(?:which|what|help me prioritize|help me prioritise|recommend|suggest|advise)\b',t)
                and not re.search(r'\b(?:add|create|delete|remove|archive|move|reschedule|set|make|select|start|complete|scan|refresh|search|discover|calendar)\b',t))

def fast_local(saved,text,at):
    from conversation import selector
    def action(tool,**args):return {'id':'step1','tool':tool,'args':args}
    def plan(actions):return {'actions':actions,'unhandled_clauses':[],'question':None,'resolution':None}
    if advice_question(text) and not any(p.get('instructions') for p in saved.get('projects',{}).values() if not p.get('deleted_at')):
        return plan([action('task.advise',target={**selector(),'date':'tomorrow' if re.search(r'\btomorrow\b',text,re.I) else 'today'},reason=None)])
    # Whole-request patterns only. Other phrasing retains the full typed model fallback.
    create=re.fullmatch(r'(?:please\s+)?(?:create|start|start up|start a|startup)\s+(?:a\s+)?(?:new\s+)?project\s+(?:called|named)\s+["“]?(.+?)["”]?[.!]?\s*(?:and|then|[.;])\s*(.+?)[.!]?',text.strip(),re.I)
    if create:
        name,rest=create[1].strip(' ."“”'),create[2].strip(' .')
        first=action('project.create',name=name,description=None,stage=None,instructions=None)
        count=requested_count(rest)
        if count and re.fullmatch(r'(?:add|create|make)\s+(?:\d+|'+ '|'.join(NUMBERS)+r')\s+tasks\s+(?:inside it|in it|to it|under it|within it)',rest,re.I):
            return plan([first,{'id':'step2','tool':'task.create_many','args':{'titles':[],'count':count,'project':selector(query=name),'when':None,'priority':None}}])
        if re.fullmatch(r'(?:remove|archive|delete)\s+(?:(?:all\s+)?(?:the\s+)?)?(?:other projects|others|the rest(?: of (?:the|my) projects)?)',rest,re.I):
            return plan([first,{'id':'step2','tool':'project.delete_scope','args':{'target':selector(reference='all'),'exclude':[selector(query=name)],'include_created':False}}])
        if re.fullmatch(r'(?:remove|archive|delete)\s+all\s+(?:(?:the|my)\s+)?projects',rest,re.I):
            return plan([first,{'id':'step2','tool':'project.delete_scope','args':{'target':selector(reference='all'),'exclude':[],'include_created':None}}])
    return None

def prepare_plan(saved,answer,text):
    """Preserve scope/count before any write, independent of model wording."""
    from conversation import selector
    answer=copy.deepcopy(answer);actions=answer['actions'];created=[a['args']['name'] for a in actions if a['tool']=='project.create']
    for a in actions:
        if a['tool']=='calendar.remind':
            a.update(tool='reminder.create',args={'text':a['args']['title'],'when':a['args']['start'],'target':None,'target_kind':None})
    others=bool(re.search(r'\b(?:others|other projects?|all (?:the )?other|the rest)\b',text,re.I))
    for a in actions:
        if a['tool']=='project.delete' and len(a['args']['targets'])==1 and a['args']['targets'][0].get('reference')=='all':
            a.update(tool='project.delete_scope',args={'target':a['args']['targets'][0],'exclude':[],'include_created':None})
        if a['tool']=='project.delete_scope' and created:
            args=a['args']
            if others:
                args['include_created']=False
                args['exclude']+=[selector(query=name) for name in created if name not in [x.get('query') for x in args['exclude']]]
            elif not args['exclude'] and not re.search(r'\bincluding\b|\bnew (?:one|project) (?:too|as well)\b',text,re.I):
                args['include_created']=None
    for a in actions:
        if a['tool']=='planner.request' and advice_question(text):a.update(tool='task.advise',args={'target':{**selector(),'date':'today'},'reason':None})
    count=requested_count(text);creates=[a for a in actions if a['tool'] in ['task.create','task.create_many']]
    if count and creates:
        actual=sum((a['args'].get('count') or len(a['args'].get('titles',[]))) if a['tool']=='task.create_many' else 1 for a in creates)
        if actual!=count:raise ValueError(f'The request specifies {count} tasks, but interpretation supplied {actual}. No actions were executed; the requested count was not discarded.')
    return answer

def advice(saved,args,at,selection):
    from conversation import entities, matches, brief
    from workday import workday_view
    rows=[t for t in entities(saved,'task') if t.get('status')=='pending']
    target=args.get('target') or {};date=target.get('date') or 'today'
    if not target.get('id') and not target.get('query'):
        day=workday_view(saved,at)
        allowed=day['tomorrow'] if date=='tomorrow' else day.get('pending_today',day['queue'])
        rows=[t for t in rows if t['id'] in allowed]
        if target.get('project'):rows=matches(rows,{'project':target['project']},'task',at)
    else:rows=matches(rows,target,'task',at)
    if not rows:return {'reply':'There are no actionable saved tasks in that scope. Waiting, completed and deleted tasks are excluded.','entities':[],'read_only':True}
    priority=saved.get('today_priority',{});current=workday_view(saved,at).get('current')
    def key(t):
        urgent=t.get('due_date') and t['due_date']<=at.date().isoformat()
        preferred=priority.get('date')==at.date().isoformat() and (priority.get('task_id')==t['id'] or priority.get('project_id')==t.get('project_id') or priority.get('project')==normalize(t.get('project','')))
        project=saved.get('projects',{}).get(t.get('project_id'),{})
        instruction=project.get('instructions','')
        named=bool(instruction and re.search(r'\b(?:first|prioriti[sz]e|urgent)\b',instruction,re.I) and normalize(t['title']) in normalize(instruction))
        return (not bool(urgent),not bool(preferred),not named,t.get('due_date') or '9999-12-31',t.get('urgency')!='high',t['id']!=current)
    chosen=rows[0] if target.get('id') else min(rows,key=key)
    reasons=[]
    if args.get('reason'):reasons.append(args['reason'])
    if chosen.get('due_date'):reasons.append('Its saved deadline is '+chosen['due_date']+(' at '+chosen['due_time']+' IST' if chosen.get('due_time') else '')+'.')
    if priority.get('task_id')==chosen['id'] or priority.get('project_id')==chosen.get('project_id') and priority.get('project_id'):reasons.append('It matches your saved priority.')
    project=saved.get('projects',{}).get(chosen.get('project_id'),{})
    if project.get('instructions'):reasons.append('Project instructions: '+project['instructions'])
    if not reasons:reasons.append('Among actionable saved tasks, it has '+('high saved urgency.' if chosen.get('urgency')=='high' else 'no earlier competing deadline; the current selection breaks ties.'))
    if chosen.get('first_action'):reasons.append('Start with: '+chosen['first_action'])
    return {'reply':'I recommend “'+chosen['title']+'” first. '+' '.join(reasons)+' Selection and order are unchanged; no sources were scanned.','entities':[brief(chosen,'task')],'read_only':True,'recommended_task_id':chosen['id']}

def compact_context(saved,selection,request):
    """Keep identity and unresolved actions, omit nested receipts and source payloads."""
    from conversation import entities
    from router import known_events
    recent=saved.get('conversation_context',{})
    ctx={k:recent.get(k) for k in ['last_entity','last_task_ids','last_project_ids','last_calendar_ids','last_reminder_ids','alternatives'] if recent.get(k)}
    ctx['history']=[{'request':h['request'][:500]} for h in recent.get('history',[])[-3:]]
    pending=saved.get('conversation_pending');p=None
    if pending:
        t=saved.get('conversation_turns',{}).get(pending.get('turn_id'),{})
        p={**pending,'plan':{k:t.get(k) for k in ['id','request','actions','bindings','status']},'completed_entities':[r for o in t.get('outcomes',[]) for r in o.get('entities',[])]}
    local_project=bool(re.search(r'\bprojects?\b',request,re.I)) and not re.search(r'\bcalendar|appointments?|events?|meetings?\b',request,re.I)
    calendars=[] if local_project else [{k:e.get(k) for k in ['event_id','calendar_id','title','start','end','recurring_event_id','visibility']} for e in entities(saved,'calendar')]
    return {'tasks':[{k:t.get(k) for k in ['id','title','status','project_id','project','scheduled_date','backlog','deferred_until','planned_at','due_date','due_time','first_action','urgency']} for t in saved.get('tasks',{}).values()],
            'notes':[{k:n.get(k) for k in ['id','title','kind','text']} for n in entities(saved,'note')],
            'projects':[{k:p.get(k) for k in ['id','name','aliases','instructions','description','stage','deleted_at']} for p in saved.get('projects',{}).values()],
            'calendar_events':calendars,'reminders':entities(saved,'reminder'),'meeting_reminder_settings':saved.get('meeting_reminder_settings',{'enabled':True,'minutes':30,'timezone':'Asia/Kolkata'}),
            'event_reminder_overrides':saved.get('event_reminder_overrides',{}),'recent_conversation':ctx,'pending':p,'selection':selection,'today_priority':saved.get('today_priority'),
            'current_task_id':saved.get('today_choice',{}).get('task_id')}
