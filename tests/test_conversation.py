"""State-based orchestration contracts; external adapters/model replies are labelled fixtures."""
import copy,sys,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import conversation as conv
from projects import create_project
from workday import change_task, workday_view
from test_day_plan import AT
from test_router import call
class InlineThread:
 def __init__(self,target,args=(),**kw):self.target=target;self.args=args
 def start(self):self.target(*self.args)
def action(tool,**kw):
 fields={k:None for k in conv.TOOLS[tool]};fields.update(kw);return {'id':uuid.uuid4().hex[:10],'tool':tool,'args':fields}
def plan(*actions,resolution=None,unsupported=()):return {'actions':list(actions),'question':None,'resolution':resolution,'unhandled_clauses':list(unsupported)}
class ConversationTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',return_value=AT),patch.object(app.threading,'Thread',InlineThread)]
  for p in self.patches:p.start()
  app.init_store()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def task(self,title,bucket='today'):
  s=app.change_state(lambda s:change_task(s,{'action':'add','title':title,'bucket':bucket},AT));return s['last_manual_task']
 def project(self,name):
  out=[];app.change_state(lambda s:out.append(create_project(s,name,AT)[0]));return out[0]['id']
 def send(self,text,answer=None,ident=None):
  ident=ident or uuid.uuid4().hex
  with patch.object(app,'tool_free',return_value=(answer,'fixture')) as model,patch.object(app,'execute',side_effect=AssertionError('Unexpected external call')):
   code,data=app.route_result(text,ident)
  return app.get_job(data['job']['id'])['result'] if 'job' in data else data
 def test_exact_assignment_and_partial_task_title_search_all_lists(self):
  p=self.project('Fieldnotes');b=self.task('Tomorrow for bungee jumping','backlog')
  r=self.send('Add ‘Review the audience research’ to fieldnotes project',plan(action('task.create',title='Review the audience research',project=conv.selector(query='fieldnotes'),when='tomorrow')))
  t=next(t for t in app.state()['tasks'].values() if t['title']=='Review the audience research');self.assertEqual(t['project_id'],p);self.assertEqual(t['deferred_until'],'2026-11-27')
  r=self.send('Delete the bungee jumping task',plan(action('task.delete',targets=[conv.selector(query='the bungee jumping task')])));self.assertEqual(app.state()['tasks'][b]['status'],'deleted');conv.undo(app,r['turn_id']);self.assertEqual(app.state()['tasks'][b]['status'],'pending')
 def test_compound_creates_two_linked_tasks_and_prioritizes_same_project_once(self):
  ident=uuid.uuid4().hex;a=plan(action('project.create',name='Coastal Lab',instructions='Use the evidence.'),action('task.create',title='Compare audiences',project=conv.selector(query='Coastal Lab')),action('task.create',title='Draft summary',project=conv.selector(query='Coastal Lab')),action('project.prioritize',target=conv.selector(query='Coastal Lab')))
  r=self.send('Create Coastal Lab, add two tasks and prioritize it',a,ident);s=app.state();p=next(iter(s['projects'].values()));self.assertEqual(len(s['tasks']),2);self.assertTrue(all(t['project_id']==p['id'] for t in s['tasks'].values()));self.assertEqual(s['today_priority']['project_id'],p['id']);self.assertEqual(len(r['outcomes']),4)
  self.send('Create Coastal Lab, add two tasks and prioritize it',a,ident);self.assertEqual(len(app.state()['tasks']),2)
 def test_plural_references_assignment_and_no_silent_project_alias(self):
  self.project('YouTube');u=self.project('Fieldnotes')
  self.send('Capture Map evidence and Summarize evidence',plan(action('task.create',title='Map evidence'),action('task.create',title='Summarize evidence')))
  self.send('Put both under Fieldnotes',plan(action('task.assign',targets=[conv.selector(reference='both')],project=conv.selector(query='Fieldnotes'))))
  self.assertTrue(all(t.get('project_id')==u for t in app.state()['tasks'].values()))
  self.assertEqual(len(app.state()['projects']),2)
 def test_ambiguity_resume_and_the_other_one_use_original_action(self):
  a=self.task('Campaign brief north','backlog');b=self.task('Campaign brief south','tomorrow')
  r=self.send('Remove the campaign brief',plan(action('task.delete',targets=[conv.selector(query='campaign brief')])));self.assertEqual(r['status'],'clarification');self.assertTrue(all(t['status']=='pending' for t in app.state()['tasks'].values()))
  r=self.send('the second one');self.assertEqual(app.state()['tasks'][b]['status'],'deleted');self.assertEqual(app.state()['tasks'][a]['status'],'pending')
  self.send('Remove the other one',plan(action('task.delete',targets=[conv.selector(reference='other')])));self.assertEqual(app.state()['tasks'][a]['status'],'deleted')
 def test_missing_project_prerequisite_resumes_assignment_without_losing_it(self):
  t=self.task('Gather adoption evidence')
  r=self.send('Put adoption evidence in Atlas',plan(action('task.assign',targets=[conv.selector(ident=t)],project=conv.selector(query='Atlas'))));self.assertEqual(r['status'],'clarification')
  self.send('Yes, create Atlas',plan(action('project.create',name='Atlas'),resolution={'choice_ids':[],'value':'Atlas'}))
  p=next(iter(app.state()['projects'].values()));self.assertEqual(app.state()['tasks'][t]['project_id'],p['id']);self.assertEqual(len(app.state()['tasks']),1)
 def test_missing_date_resumes_the_same_task_and_unsupported_clause_cannot_claim_success(self):
  t=self.task('Review brief')
  r=self.send('Move the brief',plan(action('task.reschedule',targets=[conv.selector(ident=t)],when='')));self.assertEqual(r['status'],'clarification')
  self.send('tomorrow');self.assertEqual(app.state()['tasks'][t]['deferred_until'],'2026-11-27')
  before=copy.deepcopy(app.state()['projects']);r=self.send('Create Atlas and buy shares',plan(action('project.create',name='Atlas'),unsupported=['buy shares']));self.assertEqual(r['status'],'failed');self.assertEqual(app.state()['projects'],before)
 def test_selection_references_do_not_fall_back_to_today_focus(self):
  focused=self.task('Focused research');selected=self.task('Selected handoff','backlog')
  self.project('Fieldnotes')
  request=plan(action('task.assign',targets=[conv.selector(reference='selection')],project=conv.selector(query='Fieldnotes')))
  with patch.object(app,'tool_free',return_value=(request,'fixture')):
   app.route_result('Put this under Fieldnotes',uuid.uuid4().hex,{'task_id':selected})
  self.assertIsNotNone(app.state()['tasks'][selected].get('project_id'));self.assertIsNone(app.state()['tasks'][focused].get('project_id'))
 def test_unknown_record_remains_pending_until_a_real_target_is_supplied(self):
  t=self.task('Review real source evidence','backlog')
  r=self.send('Erase the missing unicorn task',plan(action('task.delete',targets=[conv.selector(query='missing unicorn')])));self.assertEqual(r['status'],'clarification');self.assertEqual(app.state()['tasks'][t]['status'],'pending')
  r=self.send('I meant the source evidence',plan(resolution={'choice_ids':[],'value':'source evidence'}));self.assertEqual(r['status'],'complete');self.assertEqual(app.state()['tasks'][t]['status'],'deleted')
 def test_retry_after_partial_execution_preserves_completed_action_ids(self):
  request=plan(action('task.create',title='Persist once'),action('calendar.create',title='Private disposable block',start='2026-11-27T20:00:00+05:30',end='2026-11-27T20:05:00+05:30'))
  ident=uuid.uuid4().hex;calls=[]
  def execute(*a):
   calls.append(a)
   if len(calls)==1:raise ValueError('Calendar temporarily unavailable')
   return {'reply':'Verified external result','calendar_block':{'event_id':'unique','calendar_id':'primary','title':'Private disposable block','start':'2026-11-27T20:00:00+05:30','end':'2026-11-27T20:05:00+05:30'},'entities':[{'id':'unique','title':'Private disposable block','kind':'calendar'}]}
  with patch.object(conv,'external_action',side_effect=execute):
   first=self.send('Save a task and create a Calendar block',request,ident);self.assertEqual(first['status'],'partial');self.assertEqual(len(app.state()['tasks']),1)
   second=self.send('Save a task and create a Calendar block',request,ident);self.assertEqual(second['status'],'complete');self.assertEqual(len(app.state()['tasks']),1);self.assertEqual(len(second['outcomes']),2)
 def test_calendar_pronouns_remain_event_ids_and_never_remove_linked_task(self):
  t=self.task('Keep linked task');e={'event_id':'private-event','calendar_id':'primary','title':'Private meeting','start':(AT+__import__('datetime').timedelta(days=1)).isoformat(),'end':(AT+__import__('datetime').timedelta(days=1,minutes=5)).isoformat()}
  app.change_state(lambda s:(s.update(task_bookings={t:e}),s.update(conversation_context={'last_entity':{'id':'private-event','kind':'calendar'},'last_calendar_ids':['private-event']})))
  def move(intent,run):
   self.assertEqual(intent['event']['event_id'],'private-event');return {'reply':'Moved exact event','calendar_block':{**e,'start':intent['when']}}
  def cancel(intent,run):
   self.assertEqual(intent['event']['event_id'],'private-event');return {'reply':'Removed exact event','calendar_deleted':{'event_id':'private-event'}}
  with patch.object(app,'move_calendar',side_effect=move),patch.object(app,'cancel_calendar',side_effect=cancel):
   self.send('Move it to tomorrow at 4 pm',plan(action('calendar.move',target=conv.selector(reference='last'),start='2026-11-27T16:00:00+05:30')))
   self.send('Delete that',plan(action('calendar.remove',target=conv.selector(reference='last'),all_matches=False)))
  self.assertEqual(app.state()['tasks'][t]['status'],'pending')
 def test_calendar_search_requires_every_calendar_and_page(self):
  start=AT.replace(hour=0,minute=0,second=0,microsecond=0).isoformat();end=(AT+__import__('datetime').timedelta(days=1)).replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
  listed=call('list_calendars',{}, {'calendars':[{'id':'one'},{'id':'two'}]})
  page=call('search_events',{'calendar_id':'one','time_min':start,'time_max':end},{'events':[]})
  with patch.object(app,'run_calendar',return_value=[listed,page]):
   with self.assertRaises(ValueError):conv.calendar_search(app,{**conv.selector(),'date':'today'},None)
  last=call('search_events',{'calendar_id':'two','time_min':start,'time_max':end},{'events':[]})
  with patch.object(app,'run_calendar',return_value=[listed,page,last]):self.assertEqual(conv.calendar_search(app,{**conv.selector(),'date':'today'},None),[])
  first={**page,'result':{'structured_content':{'events':[],'next_page_token':'next'}}}
  with patch.object(app,'run_calendar',return_value=[listed,first,last]):
   with self.assertRaises(ValueError):conv.calendar_search(app,{**conv.selector(),'date':'today'},None)
 def test_validation_cannot_execute_arbitrary_tools_or_drop_unsupported_clauses(self):
  before=copy.deepcopy(app.state());bad={'actions':[{'id':'one','tool':'shell.exec','args':{'cmd':'anything'}}],'resolution':None,'question':None,'unhandled_clauses':[]}
  r=self.send('Run an arbitrary command',bad);self.assertEqual(r['status'],'failed');self.assertEqual(app.state().get('tasks'),before.get('tasks'))
 def test_expired_preview_never_starts_a_write(self):
  turn={'id':'turn','outcomes':[],'confirmation':{'id':'old','events':[],'expires_at':(AT-__import__('datetime').timedelta(minutes=1)).isoformat()}}
  app.change_state(lambda s:s.update(conversation_turns={'turn':turn},conversation_pending={'turn_id':'turn'}))
  with self.assertRaises(ValueError):conv.confirm(app,'old','valid-request-id-123456789')
 def test_restore_deleted_record_resolves_stable_id_and_preserves_project(self):
  p=self.project('Fieldnotes');t=self.task('Recover this record','backlog');app.change_state(lambda s:s['tasks'][t].update(project_id=p,project='Fieldnotes'))
  self.send('Delete the recover record',plan(action('task.delete',targets=[conv.selector(ident=t)])))
  self.send('Restore the removed record',plan(action('task.restore',targets=[conv.selector(ident=t)])))
  self.assertEqual(app.state()['tasks'][t]['status'],'pending');self.assertEqual(app.state()['tasks'][t]['project_id'],p)
 def test_project_literal_cannot_be_silently_mapped_to_another_project_id(self):
  u=self.project('Fieldnotes');y=self.project('YouTube');t=self.task('Research work')
  r=self.send('Assign research work to Fieldnotes',plan(action('task.assign',targets=[conv.selector(ident=t)],project=conv.selector(ident=y))))
  self.assertEqual(r['status'],'clarification');self.assertIsNone(app.state()['tasks'][t].get('project_id'))
 def test_atomic_group_assignment_rolls_back_when_any_target_is_missing(self):
  p=self.project('Fieldnotes');t=self.task('Existing work')
  r=self.send('Put both existing and missing under Fieldnotes',plan(action('task.assign',targets=[conv.selector(ident=t),conv.selector(query='no such task')],project=conv.selector(ident=p))))
  self.assertEqual(r['status'],'clarification');self.assertIsNone(app.state()['tasks'][t].get('project_id'))
 def test_legacy_batch_followed_by_priority_uses_all_typed_actions(self):
  p=self.project('Fieldnotes')
  r=self.send('Add tasks to Fieldnotes: Compare evidence; Draft summary; then prioritize Fieldnotes',plan(action('task.create',title='Compare evidence',project=conv.selector(ident=p)),action('task.create',title='Draft summary',project=conv.selector(ident=p)),action('project.prioritize',target=conv.selector(ident=p))))
  self.assertEqual(len(r['outcomes']),3);self.assertEqual(len(app.state()['tasks']),2);self.assertEqual(app.state()['today_priority']['project_id'],p)
 def test_search_scoped_project_returns_both_records_for_followup_assignment(self):
  p=self.project('Fieldnotes');self.project('YouTube');a=self.task('First audience review','backlog');b=self.task('Second audience review','tomorrow')
  r=self.send('Show me audience review work',plan(action('task.search',target=conv.selector(query='audience review'))));self.assertEqual(len(r['outcomes'][0]['entities']),2)
  self.send('Put both under Fieldnotes',plan(action('task.assign',targets=[conv.selector(reference='both')],project=conv.selector(ident=p))))
  self.assertEqual(app.state()['tasks'][a]['project_id'],p);self.assertEqual(app.state()['tasks'][b]['project_id'],p)
 def test_slot_suggestion_is_not_a_google_booking_receipt(self):
  t=self.task('Plan research')
  with patch.object(app,'calendar_action',return_value=({},'Suggested a free slot',{'task_id':t,'start':'2026-11-27T14:00:00+05:30','end':'2026-11-27T14:30:00+05:30'})):
   r=self.send('Find half an hour for research tomorrow',plan(action('calendar.find_time',target=conv.selector(ident=t),minutes=30,date='tomorrow')))
  self.assertEqual(r['status'],'complete');self.assertNotIn('calendar_block',r);self.assertNotIn('task_bookings',app.state());self.assertEqual(r['outcomes'][0]['entities'][0]['kind'],'task')
 def test_existing_project_keeps_id_and_applies_explicit_instructions(self):
  p=self.project('Fieldnotes')
  r=self.send('Create Fieldnotes with instructions to compare evidence',plan(action('project.create',name='Fieldnotes',instructions='Compare evidence first.')))
  self.assertEqual(len(app.state()['projects']),1);self.assertEqual(app.state()['projects'][p]['instructions'],'Compare evidence first.');self.assertEqual(r['outcomes'][0]['entities'][0]['id'],p)
 def test_named_task_fast_path_defers_to_interpreter_instead_of_adding_called_to_title(self):
  self.assertIsNone(conv.fast_plan(app.state(),'Add a task called Check the publication evidence for tomorrow',AT))
  r=self.send('Add a task called Check the publication evidence for tomorrow',plan(action('task.create',title='Check the publication evidence',when='tomorrow')))
  self.assertEqual(next(iter(app.state()['tasks'].values()))['title'],'Check the publication evidence');self.assertEqual(r['status'],'complete')
 def test_rescheduling_backlog_task_really_moves_it_into_tomorrow(self):
  t=self.task('Deferred adoption review','backlog')
  r=self.send('Move adoption review to tomorrow',plan(action('task.reschedule',targets=[conv.selector(ident=t)],when='tomorrow')))
  self.assertEqual(r['status'],'complete');self.assertFalse(app.state()['tasks'][t].get('backlog'));self.assertIn(t,workday_view(app.state(),AT)['tomorrow'])
 def test_existing_event_text_cannot_spoof_calendar_removal_readback(self):
  from calendar_actions import attest_cancel
  args={'event_id':'one','calendar_id':'primary'};request={**args,'original_start':AT.isoformat(),'original_end':(AT+__import__('datetime').timedelta(minutes=5)).isoformat()}
  event={'id':'one','status':'confirmed','summary':'Not found','description':'does not exist','start':request['original_start'],'end':request['original_end'],'organizer':{'is_self':True},'attendees':[]}
  with self.assertRaises(ValueError):attest_cancel([call('read_event',args,event)],request)
  with self.assertRaises(ValueError):attest_cancel([call('read_event',args,event),call('delete_event',args,{'deleted':True}),call('read_event',args,event)],request)
 def test_calendar_absence_accepts_real_not_found_error_but_rejects_access_failure(self):
  from calendar_actions import attest_cancel
  args={'event_id':'one','calendar_id':'primary'};request={**args,'original_start':AT.isoformat(),'original_end':AT.isoformat()}
  missing={'tool':'google_calendar.read_event','arguments':args,'status':'failed','error':'404 Not Found'}
  self.assertTrue(attest_cancel([missing],request))
  with self.assertRaises(ValueError):attest_cancel([{**missing,'error':'Not found or permission denied'}],request)

 def test_select_tomorrow_changes_actual_card_without_changing_dates_and_survives_reload(self):
  old=self.task('Work already running');task=self.task('Review practice notes','tomorrow')
  app.change_state(lambda s:change_task(s,{'action':'start','task_id':old},AT))
  before=copy.deepcopy(app.state()['tasks'][task]);bookings=copy.deepcopy(app.state().get('task_bookings',{}))
  r=self.send('Make Review practice notes my next task',plan(action('task.select',target=conv.selector(query='Review practice notes'))))
  self.assertEqual(r['status'],'complete');self.assertEqual(r['work']['day']['current'],task)
  self.assertEqual(app.state()['tasks'][task],before);self.assertEqual(app.state().get('task_bookings',{}),bookings)
  self.assertEqual(app.state()['paused_focus'][old]['task_id'],old);self.assertNotIn('focus',app.state())
  app.init_store();self.assertEqual(app.work_payload(app.state())['day']['current'],task)
  self.assertNotIn(task,workday_view(app.state(),AT)['queue']);self.assertIn(task,workday_view(app.state(),AT)['tomorrow'])
  self.assertNotIn(task,workday_view(app.state(),AT)['pending_today'])
  app.change_state(lambda s:change_task(s,{'action':'start','task_id':task},AT))
  running=copy.deepcopy(app.state()['focus'])
  app.change_state(lambda s:change_task(s,{'action':'start','task_id':task},AT))
  self.assertEqual(app.state()['focus'],running)
 def test_pending_scope_excludes_future_due_and_deferred_backlog_completed_without_mutating(self):
  from workday import pending_today
  today=self.task('Undated work');due=self.task('Due tomorrow');deferred=self.task('Planned tomorrow','tomorrow');backlog=self.task('Saved later','backlog');done=self.task('Finished work')
  def prepare(s):
   s['tasks'][due]['due_date']=(AT.date()+__import__('datetime').timedelta(days=1)).isoformat()
   change_task(s,{'action':'complete','task_id':done},AT)
  app.change_state(prepare);saved=app.state();before=copy.deepcopy(saved)
  self.assertEqual(set(pending_today(saved,AT)),{today,due});self.assertEqual(saved,before)
  self.assertNotIn(due,workday_view(saved,AT)['tomorrow']);self.assertIn(deferred,workday_view(saved,AT)['tomorrow'])
 def test_private_clause_is_typed_and_carried_into_calendar_service(self):
  answer=plan(action('calendar.create',title='Jarvis Practice Calendar',start=(AT+__import__('datetime').timedelta(days=1)).isoformat(),end=(AT+__import__('datetime').timedelta(days=1,minutes=10)).isoformat(),visibility='private'))
  conv.validate(answer,conv.schema());seen=[]
  def create(intent,run):seen.append(intent);return {'reply':'Verified private','calendar_block':{'event_id':'private-one','calendar_id':'primary','title':intent['item'],'start':intent['when'],'end':intent['end'],'visibility':'private'}}
  with patch.object(app,'create_calendar_event',side_effect=create):r=self.send('Book a private calendar block tomorrow from 3:10 to 3:20 pm called Jarvis Practice Calendar',answer)
  self.assertEqual(r['status'],'complete');self.assertEqual(seen[0]['visibility'],'private');self.assertEqual(r['calendar_block']['visibility'],'private')
  answer['actions'][0]['args']['visibility']='public'
  with self.assertRaises(ValueError):conv.validate(answer,conv.schema())

 def test_this_selection_overrides_stale_model_recency_id(self):
  old=self.task('Old mentioned task');selected=self.task('Open details task','tomorrow')
  answer=plan(action('task.select',target=conv.selector(ident=old)))
  with patch.object(app,'tool_free',return_value=(answer,'fixture')):
   _,data=app.route_result('make this my next task',uuid.uuid4().hex,{'task_id':selected})
  self.assertEqual(app.work_payload(app.state())['day']['current'],selected)

 def test_private_self_attendee_is_not_a_guest_but_unknown_people_are(self):
  from booking import matches_booking,has_guests,MARKER
  request={'id':'one','title':'Private block','start':AT.isoformat(),'end':(AT+__import__('datetime').timedelta(minutes=10)).isoformat()}
  event={'id':'google-one','summary':request['title'],'start':request['start'],'end':request['end'],'description':MARKER+'one','organizer':{'is_self':True},'visibility':'private','attendees':[{'is_self':True}]}
  self.assertTrue(matches_booking(event,request));self.assertFalse(has_guests(event))
  event['attendees'].append({'email':'someone@example.test'})
  self.assertFalse(matches_booking(event,request));self.assertTrue(has_guests(event))
