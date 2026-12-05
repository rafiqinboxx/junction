"""Typed conversational plans, explicit entity resolution and checkpointed services.

The interpreter has no mutation tools. Only the registry below can reach app services.
"""
import copy
import datetime as dt
import json
import re
import time
import threading
import uuid
from pathlib import Path
from projects import create_project, update_project, bind_task
from workday import change_task, apply_queue_command, workday_view
from planning import normalize
from verify_results import parse_time, payload
from booking import READS, has_guests
from router import classify, known_events
from calendar_scope import display_receipt, RecurringScopeBlocked

DISPATCH_LOCK=threading.RLock()

STRING={'type':'string','maxLength':4000}
TEXT={'type':['string','null'],'maxLength':4000}
PRIORITY={'type':['string','null'],'enum':['high','normal',None]}
SELECTOR={'type':'object','additionalProperties':False,'properties':{
 'id':TEXT,'query':TEXT,'project':TEXT,'date':TEXT,'calendar_id':TEXT,'reference':{'type':['string','null'],'enum':['last','both','all_recent','all','other','selection',None]}},
 'required':['id','query','project','date','calendar_id','reference']}
TARGETS={'type':'array','items':SELECTOR,'minItems':1,'maxItems':30}
# All supported fields are supplied explicitly (null means unchanged/not specified).
TOOLS={
 'task.create':{'title':{'type':'string','maxLength':180},'project':{'anyOf':[SELECTOR,{'type':'null'}]},'when':TEXT,'priority':PRIORITY},
 'task.create_many':{'titles':{'type':'array','maxItems':100,'items':{'type':'string','minLength':1,'maxLength':180}},'count':{'type':['integer','null'],'minimum':1,'maximum':100},'project':{'anyOf':[SELECTOR,{'type':'null'}]},'when':TEXT,'priority':PRIORITY},
 'task.advise':{'target':SELECTOR,'reason':TEXT},
 'task.update':{'target':SELECTOR,'title':{'type':['string','null'],'maxLength':180},'first_action':TEXT,'priority':PRIORITY},
 'task.assign':{'targets':TARGETS,'project':SELECTOR},
 'task.reschedule':{'targets':TARGETS,'when':STRING},
 'task.complete':{'targets':TARGETS},'task.delete':{'targets':TARGETS},'task.restore':{'targets':TARGETS},
 'task.delete_scope':{'target':SELECTOR,'end_date':TEXT,'exclude':{'type':'array','items':SELECTOR,'maxItems':30}},
 'task.select':{'target':SELECTOR},'task.prioritize':{'target':SELECTOR},'task.start':{'target':SELECTOR},'task.pause':{'target':SELECTOR},
 'task.reorder':{'target':SELECTOR,'direction':{'type':'string','enum':['up','down','top']}},
 'task.context':{'target':SELECTOR,'text':STRING},'task.search':{'target':SELECTOR},
 'project.create':{'name':{'type':'string','maxLength':90},'description':TEXT,'stage':TEXT,'instructions':{'type':['string','null'],'maxLength':2000}},
 'project.update':{'target':SELECTOR,'name':{'type':['string','null'],'maxLength':90},'description':TEXT,'stage':TEXT,'instructions':{'type':['string','null'],'maxLength':2000}},
 'project.prioritize':{'target':SELECTOR},'project.search':{'target':SELECTOR},
 'project.delete':{'targets':TARGETS},'project.restore':{'targets':TARGETS},
 'project.delete_scope':{'target':SELECTOR,'exclude':{'type':'array','items':SELECTOR,'maxItems':30},'include_created':{'type':['boolean','null']}},
 'note.create':{'title':TEXT,'text':{'type':'string','maxLength':4000}},
 'note.update':{'target':SELECTOR,'title':TEXT,'text':TEXT},
 'note.delete':{'targets':TARGETS},'note.restore':{'targets':TARGETS},'note.search':{'target':SELECTOR},
 'calendar.create':{'title':{'type':'string','maxLength':180},'start':TEXT,'end':TEXT,'visibility':{'type':['string','null'],'enum':['private',None]}},
 'calendar.rename':{'target':SELECTOR,'title':{'type':'string','minLength':1,'maxLength':180}},
 'calendar.move':{'target':SELECTOR,'start':TEXT},
 'calendar.remove':{'target':SELECTOR,'all_matches':{'type':'boolean'},'end_date':TEXT},
 'calendar.cancel':{'target':SELECTOR,'all_matches':{'type':'boolean'},'end_date':TEXT},
 'calendar.decline':{'target':SELECTOR,'all_matches':{'type':'boolean'},'end_date':TEXT},
 'calendar.search':{'target':SELECTOR},
 'calendar.book_task':{'target':SELECTOR,'start':TEXT},
 'calendar.find_time':{'target':SELECTOR,'minutes':{'type':'integer','minimum':1},'date':TEXT},
 'calendar.remind':{'title':STRING,'start':TEXT},
 'reminder.create':{'text':TEXT,'when':TEXT,'target':{'anyOf':[SELECTOR,{'type':'null'}]},'target_kind':{'type':['string','null'],'enum':['task','calendar',None]}},
 'reminder.update':{'target':SELECTOR,'when':TEXT,'text':TEXT},
 'reminder.cancel':{'target':SELECTOR},
 'reminder.snooze':{'target':SELECTOR,'when':STRING},
 'reminder.search':{'target':SELECTOR},
 'reminder.settings':{'enabled':{'type':['boolean','null']},'minutes':{'type':['integer','null'],'minimum':1,'maximum':10080}},
 'reminder.event':{'target':SELECTOR,'minutes':{'type':['integer','null'],'minimum':1,'maximum':10080},'enabled':{'type':'boolean'}},
 'planner.request':{'text':STRING},
}

def schema():
 def compact(item):
  if item is SELECTOR:return {'$ref':'#/$defs/selector'}
  if isinstance(item,dict):return {k:compact(v) for k,v in item.items()}
  if isinstance(item,list):return [compact(v) for v in item]
  return item
 variants=[]
 for name,fields in TOOLS.items():
  variants.append({'type':'object','additionalProperties':False,'required':['id','tool','args'],
   'properties':{'id':{'type':'string','pattern':'^[a-zA-Z0-9_-]{1,30}$'},'tool':{'type':'string','enum':[name]},
    'args':{'type':'object','additionalProperties':False,'properties':compact(fields),'required':list(fields)}}})
 return {'type':'object','$defs':{'selector':SELECTOR},'additionalProperties':False,'required':['actions','unhandled_clauses','question','resolution'], 'properties':{
  'actions':{'type':'array','maxItems':30,'items':{'anyOf':variants}},'unhandled_clauses':{'type':'array','items':STRING},'question':TEXT,
  'resolution':{'anyOf':[{'type':'null'},{'type':'object','additionalProperties':False,'required':['task_titles'], 'properties':{'task_titles':{'type':'array','minItems':1,'maxItems':100,'items':{'type':'string','minLength':1,'maxLength':180}}}},{'type':'object','additionalProperties':False,'required':['choice_ids','value'],
   'properties':{'choice_ids':{'type':'array','items':STRING,'maxItems':30},'value':TEXT}}]}}}

def validate(value,spec,path='plan',root=None):
 root=spec if root is None else root
 if '$ref' in spec:
  ref=root
  for key in spec['$ref'].removeprefix('#/').split('/'):ref=ref[key]
  return validate(value,ref,path,root)
 if 'anyOf' in spec:
  for candidate in spec['anyOf']:
   try:validate(value,candidate,path,root);return
   except ValueError:pass
  raise ValueError('Invalid typed action at '+path)
 kinds=spec.get('type');kinds=kinds if isinstance(kinds,list) else [kinds]
 ok=any((k=='null' and value is None) or (k=='object' and isinstance(value,dict)) or (k=='array' and isinstance(value,list)) or (k=='string' and isinstance(value,str)) or (k=='boolean' and isinstance(value,bool)) or (k=='integer' and isinstance(value,int) and not isinstance(value,bool)) for k in kinds)
 if not ok:raise ValueError('Invalid value at '+path)
 if 'enum' in spec and value not in spec['enum']:raise ValueError('Unsupported value at '+path)
 if isinstance(value,dict):
  if set(value)!=set(spec.get('required',[])):raise ValueError('Missing or unknown fields at '+path)
  for key,item in value.items():validate(item,spec['properties'][key],path+'.'+key,root)
 elif isinstance(value,list):
  if not spec.get('minItems',0)<=len(value)<=spec.get('maxItems',1000):raise ValueError('Too many or missing actions')
  for item in value:validate(item,spec['items'],path+'[]',root)
 elif isinstance(value,str):
  if len(value)<spec.get('minLength',0) or len(value)>spec.get('maxLength',10000) or ('pattern' in spec and not re.fullmatch(spec['pattern'],value)):raise ValueError('Invalid text at '+path)
 elif isinstance(value,int) and not isinstance(value,bool):
  if not spec.get('minimum',value)<=value<=spec.get('maximum',value):raise ValueError('Invalid number at '+path)

class Clarify(Exception):
 def __init__(self,question,field=None,choices=()):
  super().__init__(question);self.question=question;self.field=field;self.choices=list(choices)

def selector(query=None,ident=None,reference=None):
 return {'id':ident,'query':query,'reference':reference,'project':None,'date':None,'calendar_id':None}

def date_value(value,at,clock=False):
 if not value:raise Clarify('What date and time should I use?' if clock else 'Which date should I use?')
 text=value.strip().lower()
 if text in ['today','tomorrow']:
  day=at.date()+dt.timedelta(days=text=='tomorrow')
  if clock:raise Clarify('What time on '+day.isoformat()+'? Please include AM or PM.')
  return day.isoformat()
 if text=='backlog' and not clock:return text
 try:
  if clock:
   result=parse_time(value)
   if result.tzinfo is None:raise ValueError()
   return result.astimezone(at.tzinfo).isoformat()
  return parse_time(value).astimezone(at.tzinfo).isoformat() if 'T' in value else dt.date.fromisoformat(value[:10]).isoformat()
 except (TypeError,ValueError):raise Clarify('Which exact date and time, including AM or PM?' if clock else 'Which date should I use?')

def clean(value,kind):
 text=normalize(value or '').translate(str.maketrans({'“':'','”':'','‘':'','’':''})).strip(' .?!"\'')
 text=re.sub(r'^(?:the|my|a|an)\s+','',text)
 text=re.sub(r'^(?:task|project|calendar event|calendar block|appointment|event)\s+','',text)
 text=re.sub(r'\s+(?:task|project|calendar event|appointment)$','',text)
 return text

def entities(saved,kind,include_deleted=False):
 if kind=='reminder':
  from reminders import inventory
  return inventory(saved)
 if kind=='task':return [{**t,'kind':'task'} for t in saved.get('tasks',{}).values() if include_deleted or t.get('status')!='deleted']
 if kind=='project':return [{**p,'title':p['name'],'kind':'project'} for p in saved.get('projects',{}).values() if include_deleted or not p.get('deleted_at')]
 if kind=='note':
  from local_records import notes
  if not include_deleted:return notes(saved)
  return [{**n,'kind':'note','storage':storage,'title':n.get('title') or n.get('text','')[:180]} for storage in ['captures','notes'] for n in saved.get(storage,[]) if storage=='captures' or n.get('origin')=='user']
 combined={(e['calendar_id'],e['event_id']):e for e in known_events(saved)}
 for e in saved.get('reminder_calendar',{}).get('events',[]):combined[e['calendar_id'],e['event_id']]=e
 return [{**e,'id':e['event_id'],'kind':'calendar'} for e in combined.values()]

def matches(rows,target,kind,at):
 options=list(rows)
 if target.get('calendar_id'):options=[r for r in options if r.get('calendar_id')==target['calendar_id']]
 if target.get('id'):return [r for r in options if r['id']==target['id']]
 if target.get('project'):
  name=clean(target['project'],'project');options=[r for r in options if clean(r.get('project'),'project')==name or r.get('project_id')==target['project']]
 if target.get('date'):
  day=date_value(target['date'],at)
  options=[r for r in options if ((r.get('scheduled_date') or '') if kind=='task' and 'scheduled_date' in r
                                else (r.get('start') or r.get('deferred_until') or r.get('planned_at') or r.get('due_date') or at.date().isoformat())[:10])==day
           and not (kind=='task' and r.get('backlog'))]
 query=clean(target.get('query'),kind)
 if not query:return options
 exact=[r for r in options if clean(r.get('title'),kind)==query or (kind=='project' and query in [clean(x,kind) for x in r.get('aliases',[])])]
 if exact:return exact
 words=set(query.split())-{'the','my','a','an','for','to','of','please'}
 return [r for r in options if query in clean(r.get('title'),kind) or (len(words)>=2 and words <= set(clean(r.get('title'),'task').split())) or
         (kind in ['task','note'] and len(words)>=2 and words <= set(normalize(r.get('first_action','')+' '+r.get('context','')+' '+r.get('text','')).split()))]

def resolve(saved,target,kind,at,selection=None,many=False):
 recent=(selection or {}).get('_context') or saved.get('conversation_context',{});rows=entities(saved,kind,bool((selection or {}).get('_include_deleted')));ref=target.get('reference');query=clean(target.get('query'),kind)
 if query in ['it','that','this','that one','this one','both','the other one','other one'] and not ref:
  ref='both' if query=='both' else 'other' if 'other' in query else 'last';target={**target,'query':None}
 if ref=='all':
  options=matches(rows,{**target,'reference':None},kind,at)
 elif ref:
  ids=recent.get('last_'+kind+'_ids',[])
  if ref=='selection':ids=[(selection or {}).get(kind+'_id')]
  elif ref=='last':
   last=recent.get('last_entity',{});ids=[last.get('id')] if last.get('kind')==kind else ids[-1:]
  elif ref=='other':ids=[r['id'] for r in recent.get('alternatives',[]) if r.get('kind')==kind and r['id'] not in ids]
  if ref=='both' and len(ids)!=2:raise Clarify('Which two '+kind+' records do you mean?',field=target.get('_path'),choices=rows)
  options=[r for r in rows if r['id'] in ids]
 else:options=matches(rows,target,kind,at)
 if not options:
  raise Clarify('I could not find '+('a project' if kind=='project' else 'that '+kind)+(' named “'+(target.get('query') or target.get('id') or '')+'”.' if target.get('query') or target.get('id') else '. Which one do you mean?'),field=target.get('_path'),choices=[])
 if kind=='project' and len(options)==1:
  raw=(selection or {}).get('_request','');named=[p for p in rows if any(re.search(r'(?<!\w)'+re.escape(normalize(n))+r'(?!\w)',normalize(raw)) for n in [p['title']]+p.get('aliases',[]))]
  if len(named)==1 and named[0]['id']!=options[0]['id']:raise Clarify('These are different projects. Which one should I use?',field=target.get('_path'),choices=named+options)
 if len(options)>1 and not (many and ref in ['both','all_recent','all']):
  raise Clarify('Which '+kind+' do you mean? '+ '; '.join(str(i+1)+'. '+r['title']+(' · '+r.get('project','') if r.get('project') else '') for i,r in enumerate(options[:8])),field=target.get('_path'),choices=options)
 return options if many else options[0]

def context(saved,selection):
 return {'tasks':[{k:t.get(k) for k in ['id','title','status','project_id','project','scheduled_date','backlog','deferred_until','planned_at','due_date','first_action']} for t in saved.get('tasks',{}).values()],
  'notes':entities(saved,'note'),'projects':list(saved.get('projects',{}).values()),'calendar_events':known_events(saved),
  'recent_conversation':saved.get('conversation_context',{}),'pending':({**saved['conversation_pending'],'plan':saved.get('conversation_turns',{}).get(saved['conversation_pending'].get('turn_id'))} if saved.get('conversation_pending') else None), 'selection':selection,
  'tools':{k:list(v) for k,v in TOOLS.items()}}

def fast_plan(saved,text,at):
 # Conservative whole-request fast path. Anything complex/uncertain goes to the interpreter.
 from conversation_local import fast_local
 local=fast_local(saved,text,at)
 if local:return local
 if re.search(r'\b(?:next task|current task|private|public|visibility)\b',text,re.I):return None
 if re.search(r'\b(?:and|then|also|both|other|that|two|three|four|five)\b|[;“”‘’]',text,re.I):return None
 if saved.get('conversation_context',{}).get('last_entity',{}).get('kind') in ['calendar','project','reminder'] and re.search(r'\b(?:it|that|this)\b',text,re.I):return None
 if re.search(r'\bremind(?:er|ers)?\b',text,re.I):return None
 route=classify(saved,text,at)
 if route['system']=='projects' and route['operation']=='create_project' and not re.search(r'\b(?:with|inside|under|including|tasks|priority|instructions)\b',text,re.I):return {'actions':[{'id':'step1','tool':'project.create','args':{'name':route['details']['project'],'description':None,'stage':None,'instructions':None}}],'unhandled_clauses':[],'question':None,'resolution':None}
 if route['system']=='google_calendar' and route['operation'] in ['create','book']:
  a={'id':'step1','tool':'calendar.create' if route['operation']=='create' else 'calendar.book_task','args':{'title':route['item'],'start':route['when'],'end':route['end'],'visibility':'private'} if route['operation']=='create' else {'target':selector(query=route['booking']['target']),'start':route['when']}}
  return {'actions':[a],'unhandled_clauses':[],'question':None,'resolution':None}
 if route['operation']=='clarify' and 'AM or PM' in route.get('question','') and saved.get('task_reference',{}).get('task_id'):
  return {'actions':[{'id':'step1','tool':'task.reschedule','args':{'targets':[selector(ident=saved['task_reference']['task_id'])],'when':''}}],'unhandled_clauses':[],'question':None,'resolution':None}
 if route['system']!='tasks' or route['operation']=='clarify':return None
 task=route.get('task',{});op=task.get('action');ident=task.get('task_id');args=None
 if op=='add' and not re.search(r'\b(?:calendar|appointment|meeting|event|inside|under|into|project|within|with|to|called|named)\b',text,re.I):
  args={'title':task['title'],'project':None,'when':task.get('bucket','today'),'priority':'high' if task.get('urgent') else 'normal'};tool='task.create'
 elif op in ['delete','complete','restore'] and ident:tool='task.'+op;args={'targets':[selector(ident=ident)]}
 elif op in ['reschedule','defer'] and ident:tool='task.reschedule';args={'targets':[selector(ident=ident)],'when':task.get('when') or task.get('until')}
 elif op=='edit' and ident:tool='task.update';args={'target':selector(ident=ident),'title':task.get('title'),'first_action':None,'priority':None}
 elif op in ['start','pause'] and ident:tool='task.'+op;args={'target':selector(ident=ident)}
 if args is None:return None
 return {'actions':[{'id':'step1','tool':tool,'args':args}],'unhandled_clauses':[],'question':None,'resolution':None}


def remember(saved,turn):
 refs=[]
 for result in turn.get('outcomes',[]):refs.extend(result.get('entities',[]))
 if not refs:return
 ctx=saved.setdefault('conversation_context',{})
 for kind in ['task','project','calendar','reminder']:
  ids=list(dict.fromkeys(r['id'] for r in refs if r['kind']==kind))
  if ids:ctx['last_'+kind+'_ids']=ids
  if kind=='task' and ids:saved['task_reference']={'task_id':ids[-1],'at':turn['updated_at']}
 ctx['last_entity']=refs[-1];ctx['at']=turn['updated_at']
 ctx['history']=(ctx.get('history',[])+[{'request':turn['request'],'outcomes':[r['reply'] for r in turn['outcomes']]}])[-8:]

def brief(row,kind):return {'id':row['id'] if kind!='calendar' else row['event_id'],'title':row.get('title') or row.get('name'),'kind':kind}

def local_action(saved,tool,args,at,selection):
 if tool.startswith('reminder.'):
  from reminders import action
  return action(saved,tool,args,at,selection)
 if tool=='task.advise':
  from conversation_local import advice
  return advice(saved,args,at,selection)
 if tool=='task.create_many':
  p=resolve(saved,args['project'],'project',at,selection) if args.get('project') else None
  titles=args.get('titles') or [];count=args.get('count') or len(titles)
  if not titles or len(titles)!=count:raise Clarify('What are the '+str(count)+' task titles? Send the names as a list.','titles')
  if len(set(normalize(t) for t in titles))!=len(titles):raise Clarify('Some task titles repeat. What are the '+str(count)+' distinct titles?','titles')
  outcomes=[local_action(saved,'task.create',{'title':title,'project':selector(ident=p['id']) if p else None,'when':args.get('when'),'priority':args.get('priority')},at,selection) for title in titles]
  return {'reply':'\n'.join(o['reply'] for o in outcomes),'entities':[r for o in outcomes for r in o['entities']],'requested_count':count,'created_count':len(outcomes)}
 if tool.startswith('note.') or tool in ['project.delete','project.restore','project.delete_scope']:
  from local_records import action
  return action(saved,tool,args,at,{**(selection or {}),'_include_deleted':tool.endswith('.restore')})
 kind,op=tool.split('.');refs=[];undo=[];replies=[]
 if op=='search' and not args['target'].get('reference'):
  found=matches(entities(saved,kind),args['target'],kind,at)
  return {'reply':('Found '+str(len(found))+' '+kind+' records:\n'+'\n'.join(r['title']+(' · '+r.get('project','') if r.get('project') else '') for r in found)) if found else 'No matching '+kind+' records found.','entities':[brief(r,kind) for r in found]}
 if op=='restore':selection={**(selection or {}),'_include_deleted':True}
 if kind=='project':
  if op=='create':
   if not args['name'].strip():raise Clarify('What should the project be called?','name')
   p,created=create_project(saved,args['name'],at)
   if created:p.update(description=args.get('description') or '',stage=args.get('stage') or '',instructions=args.get('instructions') or '')
   elif any(args.get(k) is not None for k in ['description','stage','instructions']):
    update_project(saved,p['id'],p['name'],args['instructions'] if args.get('instructions') is not None else p.get('instructions',''),p['updated_at'],at)
    for k in ['description','stage']:
     if args.get(k) is not None:p[k]=args[k]
    return {'reply':'Updated existing project “'+p['name']+'”.','entities':[brief(p,'project')]}
   return {'reply':('Created' if created else 'Already saved')+' project “'+p['name']+'”.','entities':[brief(p,'project')]}
  p=resolve(saved,args['target'],'project',at,selection)
  if op=='search':return {'reply':'Found project “'+p['name']+'”.','entities':[brief(p,'project')]}
  if op=='prioritize':
   saved['today_priority']={'date':at.date().isoformat(),'project':normalize(p['name']),'project_id':p['id'],'label':p['name']}
   saved.pop('source_hold',None)
   return {'reply':'Prioritized project “'+p['name']+'” for today.','entities':[brief(p,'project')]}
  update_project(saved,p['id'],args.get('name') or p['name'],args['instructions'] if args.get('instructions') is not None else p.get('instructions',''),p['updated_at'],at)
  for key in ['description','stage']:
   if args.get(key) is not None:saved['projects'][p['id']][key]=args[key]
  return {'reply':'Updated project “'+p['name']+'”.','entities':[brief(p,'project')]}
 if op=='delete_scope':
  return delete_task_scope(saved,args,at,selection)
 if op=='create':
  if not args['title'].strip():raise Clarify('What should the task be called?','title')
  p=resolve(saved,args['project'],'project',at,selection) if args.get('project') else None
  try:when=date_value(args.get('when') or 'today',at)
  except Clarify as q:q.field='when';raise
  bucket=when if when in ['backlog','today','tomorrow'] else 'today'
  apply_queue_command(saved,{'action':'add','title':args['title'],'project':p['name'] if p else 'Personal','bucket':bucket,'urgent':args.get('priority')=='high'},at)
  task=saved['tasks'][saved['last_manual_task']]
  if p:task.update(project_id=p['id'],project=p['name'],project_assignment='manual')
  if when not in ['backlog',at.date().isoformat()]:change_task(saved,{'action':'reschedule','task_id':task['id'],'when':when},at)
  return {'reply':'Added “'+task['title']+'”'+(' to project “'+p['name']+'”' if p else '')+' · '+when+'.','entities':[brief(task,'task')]}
 # An explicit open details selection outranks conversational recency for “this”.
 # Bind this single deictic selection contract before resolving model-supplied IDs.
 if op=='select' and (selection or {}).get('task_id') and re.match(r'^(?:please )?(?:make|set|choose|select) this(?: task)?\b', (selection or {}).get('_request',''),re.I):
  args={**args,'target':selector(ident=selection['task_id'])}
 targets=[]
 for target in args.get('targets',[args.get('target')]):targets.extend(resolve(saved,target,'task',at,selection,many=True))
 targets=list({t['id']:t for t in targets}.values())
 p=resolve(saved,args['project'],'project',at,selection) if op=='assign' else None
 for task in targets:
  task=saved['tasks'][task['id']]
  ident=task['id'];data={'action':op,'task_id':ident}
  if op=='search':reply='Found “'+task['title']+'” · '+task.get('project','Personal')+'.'
  elif op=='assign':
   task.update(project_id=p['id'],project=p['name'],project_assignment='manual',updated_at=at.isoformat(),manual_at=at.isoformat());reply='Assigned “'+task['title']+'” to “'+p['name']+'”.'
  elif op=='prioritize':
   saved['today_priority']={'date':at.date().isoformat(),'task_id':ident,'label':task['title']};saved.pop('source_hold',None);reply='Prioritized “'+task['title']+'”.'
  else:
   if op=='delete':undo.append({'task':copy.deepcopy(task)})
   if op=='update':data.update(action='edit',title=args.get('title') or task['title'],first_action=args.get('first_action') or task.get('first_action') or task['title'],project=task.get('project'))
   if args.get('priority') is not None:data['urgent']=args['priority']=='high'
   if op=='reschedule':
    try:when=date_value(args['when'],at)
    except Clarify as q:q.field='when';raise
    data.update(action='defer',until='backlog') if when=='backlog' else data.update(when=when)
   if op=='reorder':data.update(action='move',direction=args['direction'])
   if op=='context':data.update(action='context',context=args['text'])
   if op=='restore' and task['status']=='deleted':
    task.update(status='pending',updated_at=at.isoformat(),manual_at=at.isoformat());reply='Restored task “'+task['title']+'”.'
   else:reply=change_task(saved,data,at)
  refs.append(brief(task,'task'));replies.append(reply)
 return {'reply':'\n'.join(replies),'entities':refs,'undo':undo}

def delete_task_scope(saved,args,at,selection):
 """Resolve retained records first; expand the complete requested scope in host."""
 target=args['target']
 if target.get('id') or target.get('calendar_id') or target.get('reference') not in (None,'all'):raise ValueError('Task scope needs a date, project or description, with retained targets listed separately.')
 start=date_value(target.get('date'),at) if target.get('date') else None
 end=date_value(args.get('end_date') or start,at) if start else None
 if start and end<start:raise ValueError('The task date range ends before it starts.')
 keep=set()
 for item in args.get('exclude',[]):keep.add(resolve(saved,item,'task',at,selection)['id'])
 if len(keep)>1:
  request=normalize((selection or {}).get('_request',''))
  phrases=[normalize(item.get('query') or saved['tasks'][ident]['title']) for item,ident in zip(args.get('exclude',[]),[resolve(saved,x,'task',at,selection)['id'] for x in args.get('exclude',[])])]
  if len(set(phrases))!=len(phrases) or not all(phrase and phrase in request for phrase in phrases):
   raise Clarify('Which task should stay? Several records could match the retained name.',field='exclude',choices=[{**saved['tasks'][ident],'kind':'task'} for ident in keep])
 inventory=list(entities(saved,'task'));scope=[];audit=[]
 for task in inventory:
  reason=None
  if task['status']=='done':reason='Completed record outside the open-task scope'
  elif target.get('project') and task not in matches([task],{**selector(),'project':target['project']},'task',at):reason='Outside requested project'
  elif target.get('query') and not matches([task],{**selector(),'query':target['query']},'task',at):reason='Outside requested description'
  elif start:
   planned=(task.get('scheduled_date') or '') if 'scheduled_date' in task else task.get('deferred_until') or (task.get('planned_at') or task.get('due_date') or '')[:10]
   if task.get('backlog') or planned=='backlog':reason='Backlog outside requested date window'
   elif planned and not start<=planned<=end:reason='Outside requested date window'
   elif not planned and not start<=at.date().isoformat()<=end:reason='Undated work belongs to current open list, outside requested dates'
  if reason:audit.append({'id':task['id'],'title':task['title'],'decision':'excluded','reason':reason});continue
  if task['id'] in keep:audit.append({'id':task['id'],'title':task['title'],'decision':'retained','reason':'Explicit retained target'});continue
  scope.append(task)
 undo=[];replies=[]
 for task in scope:
  undo.append({'task':copy.deepcopy(task)});replies.append(change_task(saved,{'action':'delete','task_id':task['id']},at))
  audit.append({'id':task['id'],'title':task['title'],'decision':'deleted','reason':'Within requested open-task scope'})
 remaining=[t['id'] for t in entities(saved,'task') if t['status']!='done']
 return {'reply':str(len(scope))+' tasks deleted; '+str(sum(a['decision']=='retained' for a in audit))+' explicitly retained.\n'+'\n'.join(a['title']+' · '+a['decision']+': '+a['reason'] for a in audit),
         'entities':[brief(t,'task') for t in scope],'undo':undo,'task_scope_audit':audit,'remaining_open_task_ids':remaining}


def annotated(value,path=''):
 if isinstance(value,dict):
  if 'query' in value and 'reference' in value:return {**value,'_path':path}
  return {k:annotated(v,k if not path else path+'.'+k) for k,v in value.items()}
 if isinstance(value,list):return [annotated(v,path+'.'+str(i)) for i,v in enumerate(value)]
 return value

def put_path(value,path,replacement):
 parts=path.split('.');node=value
 for part in parts[:-1]:node=node[int(part)] if isinstance(node,list) else node[part]
 if isinstance(node,list):node[int(parts[-1])]=replacement
 else:node[parts[-1]]=replacement

def calendar_search(app,target,job):
 at=app.current_time();day=date_value(target.get('date'),at)
 start=dt.datetime.combine(dt.date.fromisoformat(day),dt.time(),at.tzinfo);end=dt.datetime.combine(dt.date.fromisoformat(target.get('_end_date') or day)+dt.timedelta(days=1),dt.time(),at.tzinfo)
 trace=app.run_calendar('calendar-read',{'action':'list','range_start':start.isoformat(),'range_end':end.isoformat()},job)
 if not trace or any(c['tool'] not in READS or not app.was_read(c) for c in trace):raise ValueError('Google Calendar did not verify the event search.')
 listed={};pages={};roles={r['id']:r.get('access_role') for c in trace if c['tool']=='google_calendar.list_calendars' for r in payload(c).get('calendars',[])}
 for call in trace:
  if call['tool'] not in ['google_calendar.search_events','google_calendar.search']:continue
  args=call['arguments'];body=payload(call);cal=args.get('calendar_id','primary');pages[cal]=body.get('next_page_token')
  if args.get('query') not in (None,''):raise ValueError('Calendar discovery applied an unrequested search filter. No removal was authorized.')
  if parse_time(args.get('time_min','1900-01-01T00:00:00Z'))!=start or parse_time(args.get('time_max','2100-01-01T00:00:00Z'))!=end:raise ValueError('Calendar search did not cover the requested date.')
  for event in body.get('events',[]):
   if not event.get('id') or event.get('status')=='cancelled':continue
   row={**event,'id':event['id'],'event_id':event['id'],'calendar_id':cal,'title':event.get('summary') or event.get('title') or 'Untitled event','kind':'calendar','calendar_access_role':roles.get(cal)}
   try:
    e_start,e_end=(parse_time(row[k]) for k in ['start','end']);e_start=e_start.replace(tzinfo=at.tzinfo) if e_start.tzinfo is None else e_start;e_end=e_end.replace(tzinfo=at.tzinfo) if e_end.tzinfo is None else e_end
    if e_start<end and e_end>start:listed[cal,event['id']]=row
   except (KeyError,TypeError,ValueError):raise ValueError('Calendar returned an event without usable times; no removal is confirmed.')
 if not pages or any(pages.values()):raise ValueError('Google Calendar search pagination is incomplete. Nothing was removed.')
 # Require complete list/search pagination for every visible calendar.
 calendar_ids=set();listing_pages=[];search_pages={}
 for call in trace:
  data=payload(call);args=call['arguments']
  if call['tool']=='google_calendar.list_calendars':
   listing_pages.append((args.get('next_page_token'),data.get('next_page_token')));calendar_ids.update(r['id'] for r in data.get('calendars',[]))
  if call['tool'] in ['google_calendar.search_events','google_calendar.search']:
   search_pages.setdefault(args.get('calendar_id','primary'),[]).append((args.get('next_page_token'),data.get('next_page_token')))
 def complete(chain):
  if not chain or chain[0][0]:return False
  return all(chain[i][1] and chain[i][1]==chain[i+1][0] for i in range(len(chain)-1)) and not chain[-1][1]
 if not calendar_ids or not complete(listing_pages) or set(search_pages)!=calendar_ids or any(not complete(chain) for chain in search_pages.values()):raise ValueError('Google Calendar did not search every visible calendar and page. Nothing was removed.')
 query={k:v for k,v in target.items() if not k.startswith('_')};query['date']=None;return matches(list(listed.values()),query,'calendar',at)

def external_action(app,tool,args,turn,job):
 locked=tool in ['calendar.create','calendar.move','calendar.rename','calendar.remove','calendar.cancel','calendar.decline','calendar.remind']
 if locked and not app.BOOKING_LOCK.acquire(blocking=False):raise ValueError('Another Calendar action is pending. Your draft is retained.')
 try:return _external_action(app,tool,args,turn,job)
 finally:
  if locked:app.BOOKING_LOCK.release()

def _external_action(app,tool,args,turn,job):
 at=app.current_time();saved=app.state();run=lambda mode,ctx:app.run_calendar(mode,ctx,job)
 if tool=='planner.request':
  if not re.search(r'\bplan\b|what.*(?:work|do)|prioriti[sz]e my day',turn['request'],re.I):raise ValueError('A simple change cannot invoke full planning.')
  from planning import notes_requested
  request_text=args['text']
  if notes_requested(turn['request']) and not notes_requested(request_text):request_text='Plan my day: use my scratchpad notes. '+request_text
  child=turn['id']+'-plan';code,data=app.legacy_route_result(request_text,child)
  while code==202 and (data.get('job') or {}).get('status')=='running':
   time.sleep(.2);data={'job':app.job_progress(app.get_job(data['job']['id']))}
  if data.get('job',{}).get('status') in ['failed','interrupted'] or data.get('status') in ['failed','partial']:raise ValueError((data.get('job',{}).get('result') or data).get('reply','Planning did not complete.'))
  return {'reply':(data.get('job',{}).get('result') or data).get('reply','Plan checked.'),'entities':[]}
 if tool=='calendar.create':
  if not args.get('title'):raise Clarify('What should the Calendar event be called?','title')
  try:start=date_value(args.get('start'),at,True)
  except Clarify as q:q.field='start';raise
  try:end=date_value(args.get('end'),at,True)
  except Clarify as q:q.field='end';raise
  if parse_time(end)<=parse_time(start):raise ValueError('Choose an end after the start, with an explicit date for a range crossing midnight.')
  result=app.create_calendar_event({'item':args['title'],'when':start,'end':end,'visibility':args.get('visibility') or 'private'},run)
 elif tool=='calendar.remind':
  try:start=date_value(args.get('start'),at,True)
  except Clarify as q:q.field='start';raise
  result=app.save_reminder({'item':args['title'],'when':start},run)
 elif tool in ['calendar.book_task','calendar.find_time']:
  task=resolve(saved,args['target'],'task',at,turn_selection(turn))
  if tool=='calendar.find_time':
   day=date_value(args.get('date'),at)
   if day not in [at.date().isoformat(),(at.date()+dt.timedelta(days=1)).isoformat()]:raise Clarify('Slot suggestions support today or tomorrow. Which date should I use?','date')
   intent={'action':'find','target':task['title'],'minutes':args['minutes'],'day':'tomorrow' if day==(at.date()+dt.timedelta(days=1)).isoformat() else 'today'}
  else:
   try:start=parse_time(date_value(args.get('start'),at,True))
   except Clarify as q:q.field='start';raise
   intent={'action':'book','target':task['title'],'exact':(start,start+dt.timedelta(minutes=task['minutes']))}
  _,reply,block=app.calendar_action(intent,run)
  if tool=='calendar.find_time':return {'reply':reply,'suggested_slot':block,'entities':[brief(task,'task')]}
  result={'reply':reply,'calendar_block':block}
 elif tool in ['calendar.remove','calendar.cancel','calendar.decline']:
  from calendar_execution import change_event
  if args.get('all_matches'):raise ValueError('Bulk execution must use the durable per-item journal.')
  event=turn.get('pinned_events',{}).get(str(len(turn.get('outcomes',[]))))
  if not event:
   if args['target'].get('date') and not args['target'].get('id') and not args['target'].get('reference'):
    events=calendar_search(app,args['target'],job)
    if len(events)!=1:raise Clarify('Which Calendar event do you mean?',field='target',choices=events)
    event=events[0]
   else:event=resolve(saved,args['target'],'calendar',at,turn_selection(turn))
  result=app.cancel_calendar({'event':event,'operation':tool},run)
 elif tool=='calendar.rename':
  if not args.get('title','').strip():raise Clarify('What title should I use?','title')
  options=calendar_search(app,args['target'],job) if args['target'].get('date') else None
  if options is not None:
   if len(options)!=1:raise Clarify('Which Calendar event do you mean?',field='target',choices=options)
   event=options[0]
  else:event=resolve(saved,args['target'],'calendar',at,turn_selection(turn))
  result=app.rename_calendar({'event':event,'title':args['title'].strip()},run)
 elif tool=='calendar.search':
  events=calendar_search(app,args['target'],job) if args['target'].get('date') else [resolve(saved,args['target'],'calendar',at,turn_selection(turn))]
  return {'reply':('Found '+str(len(events))+' events: '+ '; '.join(e['title']+' · '+e['start'] for e in events)) if events else 'No matching Google Calendar events in that scope.','entities':[brief(e,'calendar') for e in events]}
 else:
  event=turn.get('pinned_events',{}).get(str(len(turn.get('outcomes',[])))) or resolve(saved,args['target'],'calendar',at,turn_selection(turn))
  if tool=='calendar.move':
   try:start=date_value(args.get('start'),at,True)
   except Clarify as q:q.field='start';raise
   result=app.move_calendar({'event':event,'when':start},run)
  elif tool=='calendar.search':return {'reply':'Found “'+event['title']+'” · '+event['start'],'entities':[brief(event,'calendar')]}
  else:result=app.cancel_calendar({'event':event},run)
 if result.get('status')=='failed':raise ValueError(result['reply'])
 block=result.get('calendar_block');deleted=result.get('calendar_deleted');ref=block or (dict(event) if deleted else None)
 return {**result,'entities':[brief(ref,'calendar')] if ref else []}

def saved_result(saved):
 turns=list(saved.get('conversation_turns',{}).values())
 if not turns:return None
 turn=max(turns,key=lambda t:t.get('submitted_at') or t.get('updated_at',''))
 receipt=saved.get('conversation_last_receipt')
 if receipt and receipt['at']>=turn.get('updated_at',''):return display_receipt(receipt)
 lines=[str(i+1)+'. '+o['reply'] for i,o in enumerate(turn.get('outcomes',[]))]
 if turn.get('question'):lines.append(turn['question'])
 if turn.get('error'):lines.append('Not completed: '+turn['error'])
 if turn.get('scope_discrepancy_notice'):lines.append(turn['scope_discrepancy_notice'])
 return display_receipt({'series_preservation_verified':False if turn.get('scope_discrepancy_notice') else None,'scope_status':'discrepancy' if turn.get('scope_discrepancy_notice') else None,'turn_id':turn['id'],'status':turn['status'],'reply':'\n'.join(lines),'outcomes':turn.get('outcomes',[]),'request':turn['request']})


def result_for(app,turn):
 outcomes=turn.get('outcomes',[]);status=turn.get('status','failed')
 lines=[str(i+1)+'. '+o['reply'] for i,o in enumerate(outcomes)]
 if turn.get('question'):lines.append(turn['question'])
 if turn.get('error'):lines.append('Not completed: '+turn['error'])
 if turn.get('scope_discrepancy_notice'):lines.append(turn['scope_discrepancy_notice'])
 pending=max(0,len(turn.get('actions',[]))-len(outcomes))
 if status in ['partial','failed'] and pending:lines.append(str(pending)+' requested action(s) remain uncompleted. Your draft is retained.')
 result={'status':status,'reply':'\n'.join(lines) or turn.get('question') or 'No action executed.','outcomes':outcomes,'turn_id':turn['id'],'work':app.work_payload(app.state()),'timing':turn.get('timing',{}),'route':{'operation':({'create':'add','update':'edit'}.get(turn.get('actions',[{}])[0].get('tool','').split('.')[-1],turn.get('actions',[{}])[0].get('tool','').split('.')[-1])),'system':'conversation'}}
 if turn.get('scope_discrepancy_notice'):result.update(series_preservation_verified=False,scope_status='discrepancy')
 if turn.get('confirmation'):result['confirmation']=turn['confirmation']
 if any(o.get('undo') for o in outcomes):result['undo_group']=turn['id']
 block=next((o['calendar_block'] for o in reversed(outcomes) if o.get('calendar_block')),None)
 if block:result['calendar_block']=block
 return display_receipt(result)

def turn_selection(turn):
 fake={'conversation_context':copy.deepcopy(turn.get('reference_context',{}))};remember(fake,turn)
 return {**(turn.get('selection') or {}),'_context':fake.get('conversation_context',{}),'_request':turn.get('request',''),
         '_created_project_ids':[r['id'] for o in turn.get('outcomes',[]) if o.get('tool')=='project.create' for r in o.get('entities',[])]}

def execute_turn(app,turn_id,job):
 from calendar_execution import prepare, execute_batch, OPERATIONS
 turn=app.state()['conversation_turns'][turn_id]
 prefixes=getattr(app,'CONVERSATION_TOOL_PREFIXES',None)
 if prefixes and any(not a['tool'].startswith(prefixes) for a in turn['actions']):
  raise ValueError('This WhatsApp checkpoint supports task and project actions only. No actions from this request were executed.')
 # A new project followed by unqualified "all projects" has contradictory scope.
 # Resolve intent before either creating or archiving; approval is not the missing fact.
 for i,a in enumerate(turn['actions']):
  if a['tool']=='project.delete_scope' and any(x['tool']=='project.create' for x in turn['actions']):
   policy=turn.get('bindings',{}).get(str(i),{}).get('include_created',a['args'].get('include_created'))
   if policy is None and not a['args'].get('exclude'):
    names=', '.join(x['args']['name'] for x in turn['actions'] if x['tool']=='project.create')
    def scope_question(s):
     s['conversation_turns'][turn_id].update(status='clarification',question='Keep the new project '+names+' and archive the existing projects, or archive the new project too?')
     s['conversation_pending']={'turn_id':turn_id,'step':i,'field':'include_created','kind':'clarification','choices':[{'id':'keep_created','title':'Keep the new project','kind':'project_scope'},{'id':'include_created','title':'Archive the new project too','kind':'project_scope'}],'at':app.now()}
    app.change_state(scope_question);return result_for(app,app.state()['conversation_turns'][turn_id])
 try:prepare(app,turn_id,job)
 except Clarify as q:
  index=next(i for i,a in enumerate(turn['actions']) if a['tool'] in OPERATIONS and a['args'].get('all_matches') and not a['args']['target'].get('date'))
  def ask_date(s):
   t=s['conversation_turns'][turn_id];t.update(status='clarification',question=q.question)
   s['conversation_pending']={'turn_id':turn_id,'step':index,'field':'target.date','choices':[],'kind':'clarification','at':app.now()}
  app.change_state(ask_date);return result_for(app,app.state()['conversation_turns'][turn_id])
 turn=app.state()['conversation_turns'][turn_id]
 for index,action in enumerate(turn['actions']):
  if index<len(turn.get('outcomes',[])) and turn['outcomes'][index].get('status') in ['complete','blocked']:continue
  if action['tool'] in OPERATIONS and action['args'].get('all_matches'):
   outcome=execute_batch(app,action,turn_id,job)
   outcome.update(tool=action['tool'],action_id=action['id'])
   def checkpoint(s):
    t=s['conversation_turns'][turn_id]
    if index<len(t['outcomes']):t['outcomes'][index]=outcome
    else:t['outcomes'].append(outcome)
    t['updated_at']=app.now()
   app.change_state(checkpoint);turn=app.state()['conversation_turns'][turn_id];continue
  tool=action['tool'];args=copy.deepcopy(action['args'])
  for field,value in turn.get('bindings',{}).get(str(index),{}).items():put_path(args,field,value)
  args=annotated(args)
  try:
   if tool.startswith(('task.','project.','note.','reminder.')):
    if tool=='reminder.event' or tool=='reminder.create' and args.get('target_kind')=='calendar':
     scheduler=getattr(app,'REMINDER_SCHEDULER',None)
     if scheduler:scheduler.discover(args.get('target') or {})
    def apply(s):
     t=s['conversation_turns'][turn_id]
     if len(t['outcomes'])>index:return
     start=time.perf_counter();outcome=local_action(s,tool,args,app.current_time(),turn_selection(t));outcome.update(tool=tool,action_id=action['id']);outcome.setdefault('status','complete');t['outcomes'].append(outcome);t['updated_at']=app.now();t.setdefault('commits',[]).append({'action_id':action['id'],'at':t['updated_at'],'service_ms':round((time.perf_counter()-start)*1000,2)});remember(s,t)
    app.change_state(apply)
    job['timing']['committed_at']=app.now()
    job['timing']['submit_to_commit_ms']=round((time.perf_counter()-job.get('_began_perf',time.perf_counter()))*1000,2)
   else:
    if tool=='calendar.move' and not args.get('all_matches') and not (args['target'].get('date') and not args['target'].get('id') and not args['target'].get('reference')):
     if str(index) not in turn.get('pinned_events',{}):
      event=resolve(app.state(),args['target'],'calendar',app.current_time(),turn_selection(turn))
      app.change_state(lambda s:s['conversation_turns'][turn_id].setdefault('pinned_events',{}).__setitem__(str(index),event));turn=app.state()['conversation_turns'][turn_id]
    app.set_job_stage(job,'tools','Executing '+tool)
    outcome=external_action(app,tool,args,turn,job)
    if outcome.get('preview'):
     confirmation={'id':uuid.uuid4().hex,'events':outcome['preview'],'expires_at':(app.current_time()+dt.timedelta(minutes=10)).isoformat()}
     def preview(s):
      t=s['conversation_turns'][turn_id];t.update(status='confirmation',confirmation=confirmation,question=outcome['reply']);s['conversation_pending']={'turn_id':turn_id,'kind':'confirmation'}
     app.change_state(preview);return result_for(app,app.state()['conversation_turns'][turn_id])
    def commit(s):
     t=s['conversation_turns'][turn_id];outcome.update(tool=tool,action_id=action['id']);outcome.setdefault('status','complete');t['outcomes'].append(outcome);t['updated_at']=app.now();remember(s,t)
    app.change_state(commit)
  except RecurringScopeBlocked as error:
   outcome=error.result();outcome.update(tool=tool,action_id=action['id'])
   def blocked(s):
    t=s['conversation_turns'][turn_id]
    if index<len(t['outcomes']):t['outcomes'][index]=outcome
    else:t['outcomes'].append(outcome)
    t['updated_at']=app.now()
   app.change_state(blocked)
  except Clarify as q:
   field=q.field
   if not field:
    # Resolver selectors carry their exact argument path. This keeps every other clause intact.
    field='project' if tool=='task.create' and args.get('project') else 'target' if 'target' in args else 'targets.0' if 'targets' in args else 'when'
   def ask(s):
    t=s['conversation_turns'][turn_id];t.update(status='clarification',question=q.question)
    choices=[{k:r.get(k) for k in ['id','title','kind','project','calendar_id']} for r in q.choices]
    s['conversation_pending']={'turn_id':turn_id,'step':index,'field':field,'choices':choices,'kind':'clarification','at':app.now()}
    if tool in ['task.create','task.create_many'] and field in ['title','titles'] and args.get('project'):
     p=resolve(s,args['project'],'project',app.current_time(),turn_selection(t))
     for j,a in enumerate(t['actions']):
      if j>=index and a['tool'] in ['task.create','task.create_many'] and a['args'].get('project')==action['args'].get('project'):
       t.setdefault('bindings',{}).setdefault(str(j),{})['project']=selector(ident=p['id'])
    if choices:s.setdefault('conversation_context',{})['alternatives']=choices
   app.change_state(ask);return result_for(app,app.state()['conversation_turns'][turn_id])
  except (ValueError,OSError,RuntimeError,SystemExit) as error:
   def fail(s):s['conversation_turns'][turn_id].update(status='partial' if s['conversation_turns'][turn_id]['outcomes'] else 'failed',error=str(error))
   app.change_state(fail);return result_for(app,app.state()['conversation_turns'][turn_id])
  turn=app.state()['conversation_turns'][turn_id]
 def done(s):
  t=s['conversation_turns'][turn_id];t.update(status='partial' if t.get('excluded_events') or any(o.get('status') in ['partial','blocked'] for o in t['outcomes']) else 'complete',updated_at=app.now());t.pop('question',None);t.pop('error',None);t.pop('confirmation',None)
  if t.get('excluded_events'):t['error']=str(len(t['excluded_events']))+' events with guests, recurrence or another organizer were kept unchanged.'
  if s.get('conversation_pending',{}).get('turn_id')==turn_id:s.pop('conversation_pending',None)
 app.change_state(done);return result_for(app,app.state()['conversation_turns'][turn_id])


def resume(app,pending,text,resolution=None):
 saved=app.state();turn=saved['conversation_turns'][pending['turn_id']];choices=pending.get('choices',[]);chosen=[];value=None
 key=normalize(text).strip(' .?!');ordinal={'first':0,'the first one':0,'first one':0,'second':1,'the second one':1,'second one':1,'third':2,'the third one':2}
 if pending['field']=='include_created':
  keep=bool(re.fullmatch(r'(?:keep|retain)(?: the)?(?: new)?(?: project| one)?(?: .+)?|(?:only )?(?:the )?(?:existing|other) projects(?: only)?|1',key))
  include=bool(re.fullmatch(r'(?:archive|remove|delete)(?: the)?(?: new)?(?: project| one)?(?: too| as well)|2',key))
  ids=(resolution or {}).get('choice_ids',[])
  if 'keep_created' in ids:keep=True
  if 'include_created' in ids:include=True
  if keep==include:return None
  def bind_scope(s):
   t=s['conversation_turns'][turn['id']];t.setdefault('bindings',{}).setdefault(str(pending['step']),{})['include_created']=include;t['status']='running';t.pop('question',None);s.pop('conversation_pending',None)
  app.change_state(bind_scope);return turn['id']
 if pending['field'] in ['title','titles']:
  from conversation_local import title_list,literal_title_reply
  index=pending['step'];a=turn['actions'][index]
  slots=[i for i,x in enumerate(turn['actions']) if i>=index and x['tool']=='task.create' and not x['args'].get('title') and x['args'].get('project')==a['args'].get('project')]
  count=(a['args'].get('count') or 0) if a['tool']=='task.create_many' else len(slots)
  supplied=(resolution or {}).get('task_titles')
  if supplied is None and (pending['field']=='titles' or count>1) and (resolution or {}).get('value'):supplied=title_list(resolution['value'])
  if supplied is None and (pending['field']=='titles' or count>1) and re.search(r'[,;\n]|\b(?:tasks|titles|names)\b|\sand\s',text,re.I) and literal_title_reply(text) and not text.lower().startswith(('create ','start ','add ','delete ','archive ','remove ','help ','which ','what ')):supplied=title_list(text)
  if supplied is not None:
   if len(supplied)!=count or len(set(normalize(t) for t in supplied))!=count or any(not t.strip() or len(t)>180 for t in supplied):
    def mismatch(s):s['conversation_turns'][turn['id']].update(question=f'I still need {count} distinct task titles; received {len(supplied)}. No additional tasks were created.',status='clarification')
    app.change_state(mismatch);return turn['id']
   def bind_titles(s):
    t=s['conversation_turns'][turn['id']];bindings=t.setdefault('bindings',{})
    if a['tool']=='task.create_many':bindings.setdefault(str(index),{})['titles']=supplied
    else:
     for i,title in zip(slots,supplied):bindings.setdefault(str(i),{})['title']=title
    t.update(status='running');t.pop('question',None);s.pop('conversation_pending',None)
   app.change_state(bind_titles);return turn['id']
 if key.isdigit() and 1<=int(key)<=len(choices):chosen=[choices[int(key)-1]]
 elif key in ordinal and ordinal[key]<len(choices):chosen=[choices[ordinal[key]]]
 elif choices:
  chosen=[r for r in choices if clean(text,r.get('kind')) in [clean(r.get('title'),r.get('kind')),clean(r.get('project'),'project')]]
 if resolution:
  ids=resolution.get('choice_ids') or []
  if ids:chosen=[r for r in choices if r['id'] in ids]
  value=resolution.get('value')
 if pending['field']=='minutes' and (value or key.isdigit()):
  try:minutes=int(value or key)
  except (ValueError,TypeError):return None
  if not 1<=minutes<=10080:return None
  value=minutes
 if len(chosen)==1:
  item=chosen[0];replacement=selector(ident=item['id']);replacement['calendar_id']=item.get('calendar_id')
  replacement={k:v for k,v in replacement.items() if k in SELECTOR['properties']}
  if pending['field']=='exclude':replacement=[replacement]
 elif not choices and value:
  field=pending['field'];replacement=selector(query=value) if field in ['project','target'] or field.startswith('targets.') else value
 elif not choices and (re.fullmatch(r'today|tomorrow|\d{4}-\d\d-\d\d(?:T.*)?',text.strip(),re.I)):
  replacement=text.strip()
 else:return None
 def bind(s):
  t=s['conversation_turns'][turn['id']];t.setdefault('bindings',{}).setdefault(str(pending['step']),{})[pending['field']]=replacement;t.update(status='running');t.pop('question',None);s.pop('conversation_pending',None)
 app.change_state(bind);return turn['id']


def worker(app,job,text,selection,existing=None,answer=None):
 from conversation_channels import use,CURRENT
 with use(job.get('channel_id',CURRENT.get())):
  return _worker(app,job,text,selection,existing,answer)


def _worker(app,job,text,selection,existing=None,answer=None):
 began=time.perf_counter();job['_began_perf']=began;turn_id=existing
 try:
  if not turn_id:
   app.set_job_stage(job,'interpreting','Interpreting every requested action')
   before=time.perf_counter()
   from conversation_local import compact_context,prepare_plan
   ctx={'request':text,'submitted_at':job['created_at'],'time_zone':'Asia/Kolkata',**compact_context(app.state(),selection,text)} if answer is None else None
   if ctx:job['timing']['context_bytes']=len(json.dumps(ctx,ensure_ascii=False).encode())
   try:answer,evidence=app.tool_free(app.execute,'interpret',ctx) if answer is None else (answer,None)
   finally:job['timing']['interpretation_ms']=round((time.perf_counter()-before)*1000,2)
   validate(answer,schema())
   answer=prepare_plan(app.state(),answer,text)
   validate(answer,schema())
   from calendar_execution import freeze_actions
   answer['actions']=freeze_actions(answer['actions'],parse_time(job['created_at']))
   if re.search(r'\b(?:calendar|appointments?|meetings?)\b',text,re.I) and not re.search(r'\btasks?\b',text,re.I) and any(a['tool']=='task.delete' for a in answer['actions']):raise ValueError('Calendar removal cannot execute a task deletion. No changes were made.')
   job['timing']['interpretation_ms']=round((time.perf_counter()-before)*1000,2);job['interpretation_dir']=evidence
   if evidence and (Path(evidence)/'run.json').exists():
    meta=json.loads((Path(evidence)/'run.json').read_text());job['timing']['runner_startup_ms']=meta.get('startup_ms');job['timing']['runner_total_ms']=meta.get('total_ms')
   pending=app.state().get('conversation_pending')
   if pending and pending.get('kind')=='clarification' and answer.get('resolution'):
    if answer['unhandled_clauses']:raise ValueError('Unsupported clauses remain; the pending action was not executed.')
    if answer['actions']:
     def prerequisites(s):
      t=s['conversation_turns'][pending['turn_id']];markers=t.setdefault('clarification_prefixes',[])
      if job['id'] in markers:return
      index=pending['step'];prefix=[{**a,'id':'clarify_'+str(i)+'_'+job['id'][:8]} for i,a in enumerate(answer['actions'])];t['actions'][index:index]=prefix;markers.append(job['id']);s['conversation_pending']['step']+=len(prefix)
      t['bindings']={str(int(k)+len(prefix) if int(k)>=index else int(k)):v for k,v in t.get('bindings',{}).items()}
     app.change_state(prerequisites);pending=app.state()['conversation_pending']
    turn_id=resume(app,pending,text,answer['resolution'])
    if not turn_id:raise ValueError('That reply did not identify one of the pending choices. No action was executed.')
   else:
    if answer['unhandled_clauses']:raise ValueError('Unsupported request clauses: '+'; '.join(answer['unhandled_clauses'])+'. No new action was executed.')
    if not answer['actions']:
     result={'status':'clarification','reply':answer.get('question') or 'What would you like me to change?'};job.update(status='complete',result=result);return
    if re.search(r'\b(?:except|but keep|other than|apart from)\b',text,re.I) and re.search(r'\b(?:clear|remove|delete)\b',text,re.I) and any(a['tool']=='task.delete' for a in answer['actions']):
     raise ValueError('The task scope was not preserved by interpretation. No task was deleted; retry with the retained task and requested dates.')
    anchor=parse_time(job['created_at'])
    for scoped in answer['actions']:
     if scoped['tool']=='task.delete_scope' and scoped['args']['target'].get('date'):
      scoped['args']['target']['date']=date_value(scoped['args']['target']['date'],anchor)
      scoped['args']['end_date']=date_value(scoped['args'].get('end_date') or scoped['args']['target']['date'],anchor)
    ids=[a['id'] for a in answer['actions']]
    if len(set(ids))!=len(ids):raise ValueError('The interpreter returned duplicate action IDs.')
    turn_id=job['id'];turn={'id':turn_id,'request':text,'actions':answer['actions'],'outcomes':[],'status':'running','submitted_at':job['created_at'],'updated_at':app.now(),'selection':selection,'reference_context':copy.deepcopy(app.state().get('conversation_context',{})),'timing':job['timing']}
    app.change_state(lambda s:s.setdefault('conversation_turns',{}).__setitem__(turn_id,turn))
  tool_began=time.perf_counter()
  result=result_for(app,app.state()['conversation_turns'][turn_id]) if app.state()['conversation_turns'][turn_id]['status']=='clarification' else execute_turn(app,turn_id,job)
  job['timing']['execution_ms']=round((time.perf_counter()-tool_began)*1000,2)
  if job.get('scope_discrepancy_notice'):
   app.change_state(lambda s:s['conversation_turns'][turn_id].update(scope_discrepancy_notice=job['scope_discrepancy_notice']))
   if job['scope_discrepancy_notice'] not in result['reply']:result['reply']+='\n'+job['scope_discrepancy_notice']
   result['series_preservation_verified']=False;result['scope_status']='discrepancy'
  result['timing']=job['timing'];job.update(status='failed' if result['status'] in ['failed','partial'] else 'complete',result=result)
 except (ValueError,OSError,RuntimeError,SystemExit) as error:job.update(status='failed',result={'status':'failed','reply':str(error),'timing':job['timing']})
 except Exception as error:
  print('Conversation:',type(error).__name__,str(error),flush=True);job.update(status='failed',result={'status':'failed','reply':'The action could not be verified. Your draft is retained.'})
 finally:
  job.pop('_began_perf',None)
  if turn_id:job['turn_id']=turn_id
  # Persist final per-item states; never leave 'verification pending' on a completed receipt.
  for outcome in (job.get('result') or {}).get('outcomes',[]):
   rows=(outcome.get('calendar_batch') or {}).get('items',[])
   receipt=outcome.get('calendar_deleted') or outcome.get('calendar_block')
   if receipt:rows=[{'event':receipt,'status':outcome.get('status'),'reason':None}]
   for row in rows:
    event=row['event']
    progress=next((r for r in job.get('item_progress',[]) if r['event_id']==event.get('event_id') and r['calendar_id']==event.get('calendar_id')),None)
    if progress:progress.update(label='Readback verified · complete' if row['status']=='complete' else row['status']+': '+(row.get('reason') or 'Not completed'),at=app.now())
  job['timing']['total_ms']=round((time.perf_counter()-began)*1000,2);job['completed_at']=app.now();app.save_job(job)


def dispatch(app,text,request_id,selection=None):
 # Serialize request registration through the fast commit. Concurrent retries
 # cannot both observe a missing receipt and create the same batch twice.
 with DISPATCH_LOCK:return _dispatch(app,text,request_id,selection)

def _dispatch(app,text,request_id,selection=None):
 # Preserve broad planning; explicit mutations execute without a review gate.
 saved=app.state()
 active=[]
 with app.db() as db:
  active=[json.loads(r[0]) for r in db.execute("SELECT content FROM jobs WHERE status='running'")]
 if any(j.get('conversation') and j['id']!=request_id for j in active):raise ValueError('Another conversational action is pending. Your draft is retained; wait for its result.')
 if text.strip().lower() in ['undo','undo that','undo deletion']:
  for t in reversed(list(saved.get('conversation_turns',{}).values())):
   if any(o.get('undo') for o in t.get('outcomes',[])):
    return 200,{**undo(app,t['id']),'status':'complete'}
 pending=saved.get('conversation_pending',{})
 if pending.get('kind')=='confirmation':
  if re.fullmatch(r'yes|confirm|yes[, ]+(?:delete|remove) (?:them|those)|go ahead|(?:delete|remove) (?:them|those)|confirm removal',text.strip(' .!'),re.I):
   offer=saved['conversation_turns'][pending['turn_id']]['confirmation'];return 202,confirm(app,offer['id'],request_id)
  if text.strip().lower() in ['no','cancel','cancel removal']:
   def cancel(s):s['conversation_turns'][pending['turn_id']].update(status='cancelled');s.pop('conversation_pending',None)
   app.change_state(cancel);return 200,{'status':'complete','reply':'Removal cancelled. No Calendar events were removed.','work':app.work_payload(app.state())}
 if re.fullmatch(r'(?:help me )?plan (?:my|the) day(?: today)?[.!?]*',text.strip(),re.I) or text.strip().lower() in ['undo','undo completion']:
  return app.legacy_route_result(text,request_id)
 saved=app.state()
 legacy_pending=saved.get('pending_clarification',{})
 if legacy_pending and not saved.get('conversation_pending') and re.fullmatch(r'today|tomorrow|\d{4}-\d{2}-\d{2}',text.strip(),re.I):return app.legacy_route_result(text,request_id)
 from conversation_local import advice_question
 old=classify(saved,text,app.current_time())
 if old['system']=='planner' and not advice_question(text) and not re.search(r'\b(?:add|create|delete|remove|assign|rename|then|also|move|complete)\b|;',text,re.I):return app.legacy_route_result(text,request_id)
 previous=app.get_job(request_id)
 if saved.get('request_receipts',{}).get(request_id) or previous and not previous.get('conversation'):return app.legacy_route_result(text,request_id)
 if previous and previous.get('conversation'):
  if previous['request_text']!=text:raise ValueError('Retry the same request with this ID.')
  if previous['status']=='running':return 202,{'job':app.job_progress(previous)}
  if previous['status']=='complete' and saved.get('conversation_turns',{}).get(request_id,{}).get('status') not in ['failed','partial']:
   current=saved.get('conversation_turns',{}).get(request_id)
   receipt=result_for(app,current) if current else {**previous['result'],'work':app.work_payload(saved)}
   receipt.update(cached=True,timing=previous.get('timing',{}))
   return 200,receipt
 turn=saved.get('conversation_turns',{}).get(request_id)
 if turn and turn['request']!=text:raise ValueError('Retry the same request with this ID.')
 if turn and turn['status'] in ['complete','clarification','confirmation']:return 200,result_for(app,turn)
 pending=saved.get('conversation_pending');existing=turn['id'] if turn else None
 if pending and pending.get('kind')=='clarification' and not existing and not advice_question(text):existing=resume(app,pending,text)
 fast=None if existing or selection else fast_plan(saved,text,app.current_time())
 job={'id':request_id,'request_text':text,'status':'running','kind':'conversation','conversation':True,'route':{'operation':'orchestrate','system':'conversation'},'timing':{'interpretation_ms':0,'tools':[]},'created_at':app.now()}
 if existing or fast and all(a['tool'].startswith(('task.','project.','note.','reminder.')) for a in fast['actions']):
  # Local checkpoints and receipts are committed together; retries cannot duplicate writes.
  worker(app,job,text,selection,existing=existing,answer=fast)
  return 200,job['result']
 if fast:job['resolved_action']=classify(saved,text,app.current_time())
 app.save_job(job)
 app.threading.Thread(target=worker,args=(app,job,text,selection,existing,fast),daemon=True).start()
 return 202,{'job':app.job_progress(job)}


def confirm(app,confirmation_id,request_id):
 if not isinstance(request_id,str) or not re.fullmatch(r'[a-z0-9-]{20,64}',request_id) or not isinstance(confirmation_id,str):raise ValueError('Invalid removal confirmation.')
 prior=app.get_job(request_id)
 if prior:
  if prior.get('request_text')!='Confirm removal '+confirmation_id:raise ValueError('This retry ID belongs to a different action.')
  if prior['status']=='failed' and prior.get('turn_id'):
   prior.update(status='running');prior.pop('result',None);app.save_job(prior);app.threading.Thread(target=worker,args=(app,prior,prior['request_text'],None,prior['turn_id']),daemon=True).start()
  return {'job':app.job_progress(prior)}
 saved=app.state();pending=saved.get('conversation_pending',{});turn=saved.get('conversation_turns',{}).get(pending.get('turn_id'),{})
 offer=turn.get('confirmation') or {}
 if offer.get('id')!=confirmation_id or parse_time(offer['expires_at'])<app.current_time():raise ValueError('This removal preview expired or changed. Ask for a new preview.')
 if app.get_job(request_id):return {'job':app.job_progress(app.get_job(request_id))}
 # Replace only the previewed action with the frozen, exact eligible event IDs.
 index=len(turn['outcomes']);events=offer['events'];eligible=[e for e in events if e['eligible']]
 if not eligible:raise ValueError('None of these events can be removed here. They and their linked tasks remain saved.')
 actions=[{'id':'remove'+str(i),'tool':'calendar.remove','args':{'target':{**selector(ident=e['event_id']),'calendar_id':e['calendar_id']},'all_matches':False}} for i,e in enumerate(eligible)]
 def frozen(s):
  t=s['conversation_turns'][turn['id']];t['actions'][index:index+1]=actions
  for i,e in enumerate(eligible):t.setdefault('pinned_events',{})[str(index+i)]=e
  t['excluded_events']=[e for e in events if not e['eligible']];t.update(status='running');t.pop('confirmation',None);t.pop('question',None);s.pop('conversation_pending',None)
  # Read-back snapshots seed resolution only; adapters still read exact current IDs before every write.
  cache=s.setdefault('work_sync',{}).setdefault('agenda',{}).setdefault('events',[])
  for e in eligible:
   if not any(x.get('event_id')==e['event_id'] and x.get('calendar_id')==e['calendar_id'] for x in cache):cache.append(e)
 app.change_state(frozen)
 job={'id':request_id,'request_text':'Confirm removal '+confirmation_id,'status':'running','kind':'conversation','conversation':True,'route':{'operation':'orchestrate','system':'conversation'},'timing':{'interpretation_ms':0,'tools':[]},'created_at':app.now()};app.save_job(job)
 app.threading.Thread(target=worker,args=(app,job,job['request_text'],None,turn['id']),daemon=True).start()
 return {'job':app.job_progress(job)}

def undo(app,turn_id):
 def restore(s):
  turn=s.get('conversation_turns',{}).get(turn_id)
  if not turn:raise ValueError('That deletion cannot be found.')
  snapshots=[item for outcome in turn['outcomes'] for item in outcome.get('undo',[])]
  if not snapshots:raise ValueError('There is no local deletion to undo.')
  for item in snapshots:
   if 'task' in item:
    old=item['task'];current=s.get('tasks',{}).get(old['id'])
    if not current or current['status']!='deleted':raise ValueError('This task changed since deletion; reopen it before restoring.')
   elif 'project' in item:
    current=s.get('projects',{}).get(item['project']['id'])
    if not current or not current.get('deleted_at'):raise ValueError('This project changed since archival.')
   else:
    current=next((n for n in s.get(item['storage'],[]) if n['id']==item['note']['id']),None)
    if not current or not current.get('deleted_at'):raise ValueError('This note changed since deletion.')
  for item in snapshots:
   if 'task' in item:s['tasks'][item['task']['id']]=item['task']
   elif 'project' in item:s['projects'][item['project']['id']]=item['project']
   else:
    rows=s[item['storage']];index=next(i for i,n in enumerate(rows) if n['id']==item['note']['id']);rows[index]=item['note']
  for outcome in turn['outcomes']:outcome.pop('undo',None)
  s.pop('task_deletion_undo',None)
  s['conversation_last_receipt']={'at':app.now(),'turn_id':turn_id,'status':'complete','reply':'Restored the deleted local records.','request':'Undo','outcomes':[]}
 saved=app.change_state(restore)
 return {'reply':'Restored the deleted local records.','work':app.work_payload(saved)}
