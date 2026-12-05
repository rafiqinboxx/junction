"""State-based execution contracts. All Calendar calls here are labelled fixtures."""
import copy, datetime as dt, json, tempfile, unittest, uuid
from pathlib import Path
from unittest.mock import patch
import dashboard as app
import conversation as conv
import calendar_execution as ce
from workday import change_task
from test_day_plan import AT
from test_router import call
from test_conversation import InlineThread, action, plan


class ExecutionTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',return_value=AT),patch.object(app,'now',return_value=AT.isoformat()),patch.object(app.threading,'Thread',InlineThread)]
  for p in self.patches:p.start()
  app.init_store();self.active={};self.writes=[];self.reads=[];self.fail_ids=set();self.lost_receipt=set()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def event(self,ident,day=0,**kw):
  start=AT.replace(hour=14,minute=0)+dt.timedelta(days=day)
  e={'id':ident,'event_id':ident,'calendar_id':'one','summary':ident,'title':ident,'kind':'calendar','start':start.isoformat(),'end':(start+dt.timedelta(minutes=10)).isoformat(),'organizer':{'is_self':True},'status':'confirmed','visibility':'private','calendar_access_role':'owner',**kw}
  self.active[ident]=e;return e
 def search(self,app_,target,job):
  start=dt.date.fromisoformat(target['date']);end=dt.date.fromisoformat(target.get('_end_date') or target['date'])+dt.timedelta(days=1)
  return [copy.deepcopy(e) for e in self.active.values() if e.get('status')!='cancelled' and start<=dt.date.fromisoformat(e['start'][:10])<end and (not target.get('query') or target['query'] in e['title'])]
 def run_calendar(self,mode,ctx,job=None):
  ident=ctx['event_id'];e=self.active[ident];self.reads.append((mode,ident))
  args={'calendar_id':ctx['calendar_id'],'event_id':ident}
  if mode=='calendar-read':return [call('read_event',args,copy.deepcopy(e))]
  self.assertEqual(ctx['action'],'verified_remove');self.assertEqual(ctx['verified_event']['id'],ident)
  if ident in self.fail_ids:return [call('read_event',args,copy.deepcopy(e))]
  self.writes.append(ident);e['status']='cancelled'
  result=[call('delete_event',args,{})]
  if ident not in self.lost_receipt:result.append(call('read_event',args,copy.deepcopy(e)))
  return result
 def send(self,text,answer,ident=None):
  ident=ident or uuid.uuid4().hex
  with patch.object(app,'tool_free',return_value=(answer,'fixture')),patch.object(app,'execute',side_effect=AssertionError('Unexpected live tool')),patch.object(conv,'calendar_search',side_effect=self.search),patch.object(app,'run_calendar',side_effect=self.run_calendar):
   _,data=app.route_result(text,ident)
  return app.get_job(data['job']['id'])['result'] if data.get('job') else data
 def bulk(self,day='today',end=None,tool='calendar.cancel'):
  return action(tool,target={**conv.selector(),'date':day},all_matches=True,end_date=end)
 def test_two_days_discovered_before_writes_no_confirmation_and_no_missing_second_day(self):
  for i in range(4):self.event('today'+str(i))
  self.event('tomorrow',1);self.event('recurring',1,recurring_event_id='master',original_start_time=(AT+dt.timedelta(days=1)).isoformat(),attendees=[{'is_self':True},{'email':'guest@example.test'}])
  answer=plan(self.bulk(),self.bulk('tomorrow'));ident=uuid.uuid4().hex
  r=self.send('Cancel all my calendar bookings for today and tomorrow.',answer,ident)
  self.assertEqual(r['status'],'partial');self.assertNotIn('confirmation',r);self.assertEqual(len(self.writes),5)
  turn=app.state()['conversation_turns'][ident];self.assertEqual(len(turn['actions']),1)
  self.assertEqual(turn['actions'][0]['args']['end_date'],(AT.date()+dt.timedelta(days=1)).isoformat());self.assertEqual(len(turn['calendar_batches'][turn['actions'][0]['id']]['items']),6)
  self.assertNotIn('master',self.writes);self.assertNotIn('recurring',self.writes);self.assertIn('left untouched',r['reply']);self.assertIn('1 matching events remain',r['reply'])
 def test_per_item_failure_continues_and_retry_skips_completed_and_lost_receipt(self):
  self.event('a');self.event('b');self.event('c',1);self.fail_ids={'b'};self.lost_receipt={'a'}
  answer=plan(self.bulk('today','tomorrow'));ident=uuid.uuid4().hex
  r=self.send('Cancel both days',answer,ident);self.assertEqual(r['status'],'partial');self.assertEqual(self.writes,['a','c']);self.assertIn('b',r['reply']);self.assertIn('failed',r['reply'])
  self.fail_ids.clear();self.lost_receipt.clear()
  r=self.send('Cancel both days',answer,ident);self.assertEqual(r['status'],'complete');self.assertEqual(self.writes,['a','c','b'])
  r=self.send('Cancel both days',answer,ident);self.assertTrue(r['cached']);self.assertEqual(self.writes,['a','c','b'])
  app.init_store();self.assertEqual(app.state()['conversation_turns'][ident]['status'],'complete')
 def test_recurring_master_excluded_not_deleted_and_partial_explicit(self):
  self.event('series',recurrence=['RRULE:FREQ=DAILY']);r=self.send('Cancel today',plan(self.bulk()))
  self.assertEqual(r['status'],'partial');self.assertEqual(self.writes,[]);self.assertIn('scope unverified',r['reply'])
 def test_cancel_invitation_does_not_silently_decline_or_remove(self):
  self.event('invitation',organizer={'is_self':False});r=self.send('Cancel today',plan(self.bulk()))
  self.assertEqual(r['status'],'partial');self.assertIn('not substituted',r['reply']);self.assertEqual(self.writes,[])
 def test_read_only_permission_is_explicit_exclusion(self):
  self.event('shared',calendar_access_role='reader');r=self.send('Cancel today',plan(self.bulk()))
  self.assertEqual(r['status'],'partial');self.assertIn('permission',r['reply']);self.assertEqual(self.writes,[])
 def test_new_scope_survivor_prevents_all_cancelled_claim(self):
  self.event('a');count=[0]
  def search(app_,target,job):
   count[0]+=1
   if count[0]==2:self.event('new')
   return self.search(app_,target,job)
  with patch.object(conv,'calendar_search',side_effect=search):
   # send uses its own patched search, so use direct worker orchestration here.
   with patch.object(app,'tool_free',return_value=(plan(self.bulk()),'fixture')),patch.object(app,'run_calendar',side_effect=self.run_calendar):
    _,data=app.route_result('Cancel all today',uuid.uuid4().hex);r=app.get_job(data['job']['id'])['result']
  self.assertEqual(r['status'],'partial');self.assertIn('discovered after',r['reply']);self.assertEqual(self.writes,['a'])
 def test_dates_anchor_to_submission_and_do_not_change_on_retry(self):
  self.event('tomorrow',1);answer=plan(self.bulk('tomorrow'));ident=uuid.uuid4().hex;self.fail_ids={'tomorrow'}
  r=self.send('Cancel tomorrow',answer,ident);self.assertEqual(r['status'],'partial')
  self.fail_ids.clear()
  with patch.object(app,'current_time',return_value=AT+dt.timedelta(days=3)):
   r=self.send('Cancel tomorrow',answer,ident)
  self.assertEqual(r['status'],'complete');self.assertEqual(self.writes,['tomorrow'])
 def test_local_compound_notes_project_task_operations_execute_without_approval(self):
  answer=plan(action('project.create',name='Evidence lab'),action('note.create',title='Source index',text='Original sources'),action('task.create',title='Review evidence',project=conv.selector(query='Evidence lab')),action('project.prioritize',target=conv.selector(query='Evidence lab')))
  r=self.send('Create project, save note, add task and prioritize project',answer);self.assertEqual(r['status'],'complete');self.assertEqual(len(r['outcomes']),4)
  s=app.state();p=next(iter(s['projects']));note=s['captures'][0]['id'];task=next(iter(s['tasks']))
  r=self.send('Delete note and project',plan(action('note.delete',targets=[conv.selector(ident=note)]),action('project.delete',targets=[conv.selector(ident=p)])))
  self.assertEqual(r['status'],'complete');self.assertTrue(app.state()['projects'][p]['deleted_at']);self.assertEqual(app.state()['tasks'][task]['project_id'],p)
  conv.undo(app,r['turn_id']);self.assertNotIn('deleted_at',app.state()['projects'][p]);self.assertNotIn('deleted_at',app.state()['captures'][0])
 def test_scoped_bulk_local_deletion_does_not_request_confirmation(self):
  self.send('Save two notes',plan(action('note.create',title='Research one',text='First source'),action('note.create',title='Research two',text='Second source')))
  r=self.send('Delete all Research notes',plan(action('note.delete',targets=[{**conv.selector(query='Research'),'reference':'all'}])))
  self.assertEqual(r['status'],'complete');self.assertTrue(all(n.get('deleted_at') for n in app.state()['captures']))
 def test_known_ambiguity_one_clarification_and_reply_resumes_pending_action(self):
  self.send('Save notes',plan(action('note.create',title='Research north',text='North'),action('note.create',title='Research south',text='South')))
  r=self.send('Delete the Research note',plan(action('note.delete',targets=[conv.selector(query='Research')])));self.assertEqual(r['status'],'clarification')
  r=self.send('the second one',plan());self.assertEqual(r['status'],'complete');self.assertTrue(app.state()['captures'][1].get('deleted_at'));self.assertFalse(app.state()['captures'][0].get('deleted_at'))
 def test_complete_pagination_all_calendars_all_day_and_boundaries(self):
  start=AT.replace(hour=0,minute=0,second=0,microsecond=0);end=start+dt.timedelta(days=2)
  bounds={'time_min':start.isoformat(),'time_max':end.isoformat()}
  trace=[call('list_calendars',{}, {'calendars':[{'id':'one','access_role':'owner'}],'next_page_token':'cal2'}),call('list_calendars',{'next_page_token':'cal2'},{'calendars':[{'id':'two','access_role':'reader'}],'next_page_token':None})]
  trace += [call('search_events',{'calendar_id':'one',**bounds},{'events':[{'id':'all-day','summary':'All day','start':str(start.date()),'end':str((start+dt.timedelta(days=1)).date())}],'next_page_token':'page2'}),call('search_events',{'calendar_id':'one',**bounds,'next_page_token':'page2'},{'events':[{'id':'edge','summary':'Outside','start':end.isoformat(),'end':(end+dt.timedelta(minutes=10)).isoformat()}]}),call('search_events',{'calendar_id':'two',**bounds},{'events':[{'id':'shared','summary':'Shared','start':(start+dt.timedelta(days=1)).isoformat(),'end':end.isoformat()}]})]
  with patch.object(app,'run_calendar',return_value=trace):events=conv.calendar_search(app,{**conv.selector(),'date':str(start.date()),'_end_date':str((end-dt.timedelta(days=1)).date())},None)
  self.assertEqual({e['id'] for e in events},{'all-day','shared'});self.assertEqual(next(e for e in events if e['id']=='shared')['calendar_access_role'],'reader')
  with patch.object(app,'run_calendar',return_value=trace[:-1]):
   with self.assertRaises(ValueError):conv.calendar_search(app,{**conv.selector(),'date':str(start.date()),'_end_date':str((end-dt.timedelta(days=1)).date())},None)

 def test_undo_uses_latest_deletion_and_saved_receipt_survives_reload(self):
  self.send('Save note',plan(action('note.create',title='Evidence memo',text='Keep it')))
  note=app.state()['captures'][0]['id']
  self.send('Delete memo',plan(action('note.delete',targets=[conv.selector(ident=note)])))
  s=app.change_state(lambda s:change_task(s,{'action':'add','title':'Research task'},AT));task=s['last_manual_task']
  self.send('Delete research task',plan(action('task.delete',targets=[conv.selector(ident=task)])))
  self.send('Undo',plan());self.assertEqual(app.state()['tasks'][task]['status'],'pending');self.assertTrue(app.state()['captures'][0].get('deleted_at'))
  app.init_store();self.assertIn('Restored',app.work_payload(app.state())['conversation_result']['reply'])

 def test_discovery_rejects_unrequested_search_filter(self):
  start=AT.replace(hour=0,minute=0,second=0,microsecond=0)
  trace=[call('list_calendars',{}, {'calendars':[{'id':'one'}]}),call('search_events',{'calendar_id':'one','time_min':start.isoformat(),'time_max':(start+dt.timedelta(days=1)).isoformat(),'query':'only lunch'},{'events':[]})]
  with patch.object(app,'run_calendar',return_value=trace):
   with self.assertRaisesRegex(ValueError,'unrequested search filter'):conv.calendar_search(app,{**conv.selector(),'date':str(start.date())},None)
 def test_decline_and_remove_are_distinct_from_cancel(self):
  event=self.event('invite',organizer={'is_self':False},attendees=[{'is_self':True,'response_status':'accepted'}])
  writes=[]
  def runner(mode,ctx,job=None):
   args={'calendar_id':'one','event_id':'invite'}
   if mode=='calendar-read':return [call('read_event',args,copy.deepcopy(event))]
   self.assertEqual(ctx['action'],'verified_decline');event['my_response_status']='declined';writes.append('respond')
   return [call('respond_event',{**args,'response_status':'declined'},{}),call('read_event',args,copy.deepcopy(event))]
  with patch.object(app,'run_calendar',side_effect=runner):r=ce.change_event(app,event,'calendar.decline')
  self.assertIn('Declined invitation',r['reply']);self.assertEqual(writes,['respond']);self.assertEqual(event['status'],'confirmed');self.assertEqual(app.state()['calendar_responses']['invite']['response_status'],'declined')
  self.assertNotIn('invite',app.state().get('calendar_deletions',{}))
 def test_bulk_missing_date_clarification_resumes_without_losing_scope(self):
  self.event('a')
  r=self.send('Cancel all appointments',plan(self.bulk(None)));self.assertEqual(r['status'],'clarification')
  r=self.send('today',plan(resolution={'choice_ids':[],'value':'today'}));self.assertEqual(r['status'],'complete');self.assertEqual(self.writes,['a'])
