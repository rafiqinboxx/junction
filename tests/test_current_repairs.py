"""Disposable state / connector fixtures. Never contacts live Calendar."""
import copy,json,os,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from test_conversation import ConversationTests,action,plan
from test_router import call
from test_relevance import RelevanceTests
from test_day_plan import AT
import conversation as conv,dashboard as app
from workday import workday_view,change_task
from calendar_actions import attest_rename
from calendar_scope import RecurringScopeBlocked
from jarvis import run_traced
from recommendation_dismissals import migrate as migrate_dismissals

class TaskScopeRepairs(ConversationTests):
 def setUp(self):
  super().setUp();clock=patch.object(app,'now',return_value=AT.isoformat());clock.start();self.patches.append(clock)
 def test_intentional_dismissed_review_persists_without_creating_task(self):
  from chat_commitments import chat_proposals,anchor_dismissals
  s=RelevanceTests().seed();ident=next(iter(chat_proposals(s)));s['chat_proposal_state']={ident:{'dismissed':True}};anchor_dismissals(s);s['day_recommendation']={'id':'p1','date':AT.date().isoformat()};migrate_dismissals(s)
  app.change_state(lambda saved:saved.update(s))
  self.assertEqual(app.work_payload(app.state())['chat_proposals'],[])
  result=app.capture_proposal_action({'proposal_id':ident,'action':'review'})
  self.assertEqual(len(result['work']['chat_proposals']),1);self.assertFalse(app.state().get('tasks'));self.assertTrue(app.state()['chat_proposal_state'][ident]['dismissed'])
 def test_complete_scope_keeps_only_named_task_including_waiting_and_tomorrow(self):
  keep=self.task('Send ExampleCo details');omit=self.task('Clarify Anthropic assessment');tom=self.task('Read evidence','tomorrow');waiting=self.task('Await response');back=self.task('Archive ideas','backlog')
  app.change_state(lambda s:s['tasks'][waiting].update(status='waiting'))
  app.change_state(lambda s:s.update(today_choice={'task_id':omit,'date':AT.date().isoformat()}))
  r=self.send('Clear all tasks today and tomorrow except ExampleCo',plan(action('task.delete_scope',target={**conv.selector(),'date':'today'},end_date='tomorrow',exclude=[conv.selector(query='ExampleCo')])))
  self.assertEqual(r['status'],'complete');s=app.state();self.assertEqual([s['tasks'][x]['status'] for x in [keep,omit,tom,waiting,back]],['pending','deleted','deleted','deleted','pending']);self.assertEqual(workday_view(s,AT)['current'],keep);self.assertNotIn('today_choice',s)
  self.assertEqual(len(r['outcomes'][0]['task_scope_audit']),5)
  # Read state again (SQLite reload) and retry; no duplicates or extra mutations.
  self.assertEqual(workday_view(app.state(),AT)['queue'],[keep]);conv.undo(app,r['turn_id']);self.assertEqual(app.state()['tasks'][omit]['status'],'pending')
 def test_model_cannot_silently_expand_one_retained_name_into_two_ids(self):
  a=self.task('Send ExampleCo details');b=self.task('Await ExampleCo review');other=self.task('Clarify Anthropic assessment')
  r=self.send('Clear everything except ExampleCo',plan(action('task.delete_scope',target=conv.selector(),exclude=[conv.selector(ident=a),conv.selector(ident=b)])))
  self.assertEqual(r['status'],'clarification');self.assertTrue(all(t['status']=='pending' for t in app.state()['tasks'].values()))
  r=self.send('the first one');self.assertEqual(r['status'],'complete');self.assertEqual(sum(t['status']=='pending' for t in app.state()['tasks'].values()),1);self.assertEqual(app.state()['tasks'][other]['status'],'deleted')
 def test_zero_tasks_and_no_current_are_valid(self):
  self.task('Read evidence');self.task('Review outline','tomorrow')
  r=self.send('Remove everything',plan(action('task.delete_scope',target=conv.selector(),exclude=[])))
  self.assertEqual(r['status'],'complete');self.assertEqual(workday_view(app.state(),AT)['queue'],[]);self.assertIsNone(workday_view(app.state(),AT)['current'])
 def test_ambiguous_retained_task_resolves_before_any_deletion(self):
  a=self.task('ExampleCo one');b=self.task('ExampleCo two');self.task('Anthropic')
  r=self.send('Delete all except ExampleCo',plan(action('task.delete_scope',target=conv.selector(),exclude=[conv.selector(query='ExampleCo')])))
  self.assertEqual(r['status'],'clarification');self.assertTrue(all(t['status']=='pending' for t in app.state()['tasks'].values()))
  r=self.send('the second one');self.assertEqual(r['status'],'complete');self.assertEqual(app.state()['tasks'][a]['status'],'deleted');self.assertEqual(app.state()['tasks'][b]['status'],'pending')
 def test_five_hour_and_multiday_preserve_requested_times(self):
  for start,end in [('2026-11-29T13:00:00+05:30','2026-11-29T18:00:00+05:30'),('2026-11-29T23:00:00+05:30','2026-12-01T02:00:00+05:30')]:
   with patch.object(app,'create_calendar_event',return_value={'reply':'fixture','calendar_block':{'event_id':'x','calendar_id':'one','start':start,'end':end}}) as create:
    r=self.send('Block the explicit interval',plan(action('calendar.create',title='Fieldnotes',start=start,end=end)))
    self.assertEqual(r['status'],'complete');self.assertEqual(create.call_args[0][0]['end'],end)
  with patch.object(app,'create_calendar_event',side_effect=AssertionError('No invalid writes')):
   r=self.send('Block inverted interval',plan(action('calendar.create',title='Fieldnotes',start=end,end=start)));self.assertEqual(r['status'],'failed')

class DismissedReview(RelevanceTests):
 def test_dismissed_is_readable_and_only_explicit_review_restores_proposal(self):
  s=self.seed();ident=next(iter(__import__('chat_commitments').chat_proposals(s)));s['chat_proposal_state']={ident:{'dismissed':True}}
  from chat_commitments import chat_proposals,anchor_dismissals
  anchor_dismissals(s);s['day_recommendation']={'id':'p1'};migrate_dismissals(s);self.assertFalse(chat_proposals(s));review=chat_proposals(s,include_dismissed=True)[ident];self.assertTrue(review['dismissed']);self.assertEqual(review['proposal_kind'],'suggested_next_action');self.assertFalse(s.get('tasks'))

class RenameAndRunner(unittest.TestCase):
 def event(self):return {'id':'opaque','summary':'Fieldnotes','status':'confirmed','start':'2026-11-29T13:00:00+05:30','end':'2026-11-29T18:00:00+05:30','visibility':'private','organizer':{'is_self':True},'attendees':[],'description':'Preserve this','location':'Desk'}
 def test_title_only_readback_preserves_private_five_hour_event(self):
  before=self.event();ctx={'event_id':'opaque','calendar_id':'one','title':'Y2D','notify':False};args={**ctx,'update_scope':'this_instance'};after={**before,'summary':'Y2D'}
  trace=[call('update_event',args,after),call('read_event',{'calendar_id':'one','event_id':'opaque'},after)]
  self.assertEqual(attest_rename(trace,ctx,before),after)
  bad=copy.deepcopy(trace);bad[1]['result']['structured_content']['visibility']='default'
  with self.assertRaises(ValueError):attest_rename(bad,ctx,before)
  bad=copy.deepcopy(trace);bad[0]['arguments']['start_time']=before['start']
  with self.assertRaises(ValueError):attest_rename(bad,ctx,before)
 def test_recurring_rename_never_starts_runner(self):
  with patch.object(app,'state',return_value={}):
   with self.assertRaises(RecurringScopeBlocked):app.rename_calendar({'event':{'event_id':'opaque','calendar_id':'one','recurring_event_id':'master'},'title':'Y2D'},lambda *args:self.fail('No recurring writes'))
 def test_host_finishes_runner_after_validated_readback_not_write(self):
  with tempfile.TemporaryDirectory() as folder:
   out=Path(folder);events=[{'type':'item.completed','item':{'type':'mcp_tool_call','tool':'google_calendar.delete_event','arguments':{'event_id':'x'}}},{'type':'item.completed','item':{'type':'mcp_tool_call','tool':'google_calendar.read_event','arguments':{'event_id':'x'}}}]
   script='import json,time\nrows='+repr(events)+'\nfor row in rows:\n print(json.dumps(row),flush=True)\n time.sleep(.05)\ntime.sleep(5)\n'
   observed=[]
   def verified(path):return len((path/'events.jsonl').read_text().splitlines())==2
   began=time.perf_counter();status=run_traced([sys.executable,'-u','-c',script],'',os.environ.copy(),out,on_tool=observed.append,completion_check=verified)
   self.assertEqual(status,0);self.assertLess(time.perf_counter()-began,2);self.assertEqual(len(observed),2);self.assertTrue((out/'host-completion.json').is_file())

class HostCompletionProof(unittest.TestCase):
 def test_write_without_exact_readback_and_denied_reads_cannot_finish_runner(self):
  with tempfile.TemporaryDirectory() as folder:
   out=Path(folder);(out/'timing.jsonl').write_text('');ctx={'action':'verified_remove','calendar_id':'one','event_id':'x','verified_event':{'id':'x','summary':'Disposable'}};checks=[]
   def fake_execute(mode,context,on_start,on_tool,completion_check):
    rows=[];on_start(out)
    for item in [call('delete_event',{'calendar_id':'one','event_id':'x'},{}),call('read_event',{'calendar_id':'one','event_id':'different'},{'id':'different','status':'cancelled'}),{'tool':'google_calendar.read_event','arguments':{'calendar_id':'one','event_id':'x'},'error':'403 forbidden','status':'failed','result':{}},call('read_event',{'calendar_id':'one','event_id':'x'},{'id':'x','status':'cancelled'})]:
     rows.append({'type':'item.completed','item':{**item,'type':'mcp_tool_call'}});(out/'events.jsonl').write_text('\n'.join(json.dumps(x) for x in rows)+'\n');checks.append(bool(completion_check(out)))
    return {'output_dir':str(out),'process_passed':True,'total_ms':1}
   with patch.object(app,'execute',side_effect=fake_execute):app.timed_connector('calendar-action',ctx,None)
   self.assertEqual(checks,[False,False,False,True])

class RenameConversation(ConversationTests):
 def test_ambiguous_date_clarifies_then_resumes_same_event_and_persists(self):
  from datetime import timedelta
  from router import known_events
  events={}
  for ident in ['north','south']:
   events[ident]={'id':ident,'event_id':ident,'calendar_id':'one','summary':'Fieldnotes '+ident,'title':'Fieldnotes '+ident,'status':'confirmed','organizer':{'is_self':True},'visibility':'private','start':(AT+timedelta(days=1)).isoformat(),'end':(AT+timedelta(days=1,hours=5)).isoformat(),'attendees':[],'confirmed_at':AT.isoformat()}
  app.change_state(lambda s:s.update(calendar_adds={k:{'event':copy.deepcopy(v)} for k,v in events.items()}))
  writes=[]
  def runner(mode,ctx,job=None):
   event=events[ctx['event_id']];args={'calendar_id':'one','event_id':ctx['event_id']}
   def provider():return {k:copy.deepcopy(v) for k,v in event.items() if k not in {'title','event_id','calendar_id','confirmed_at'}}
   if mode=='calendar-read':return [call('read_event',args,provider())]
   writes.append(ctx['event_id']);event.update(summary=ctx['title'],title=ctx['title'])
   return [call('update_event',{**args,'title':ctx['title'],'notify':False,'update_scope':'this_instance'},provider()),call('read_event',args,provider())]
  with patch.object(conv,'calendar_search',return_value=[{**e,'kind':'calendar'} for e in events.values()]),patch.object(app,'run_calendar',side_effect=runner):
   r=self.send("Rename tomorrow's fieldnotes's calendar invite to Y2D",plan(action('calendar.rename',target={**conv.selector(query='Fieldnotes'),'date':'tomorrow'},title='Y2D')))
   self.assertEqual(r['status'],'clarification');self.assertEqual(writes,[])
   r=self.send('the second one');self.assertEqual(r['status'],'complete');self.assertEqual(writes,['south'])
  saved=next(e for e in known_events(app.state()) if e['event_id']=='south');self.assertEqual(saved['title'],'Y2D');self.assertEqual(saved['visibility'],'private');self.assertEqual(saved['end'],events['south']['end']);self.assertEqual(events['north']['summary'],'Fieldnotes north')
