"""Studio integration contracts; fixtures never call external tools."""
import sys,json,copy,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from datetime import timedelta
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
from router import classify,known_events
from workday import change_task
from calendar_actions import attest_cancel
from test_day_plan import AT
from test_router import call
from test_daily_use import chat
from discovery_fixtures import service as fixture_service

class StudioTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',return_value=AT)]
  for p in self.patches:p.start()
  app.init_store()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def test_local_context_reference_routes_edits_moves_and_undo_without_a_model(self):
  with patch.object(app,'execute',side_effect=AssertionError('Local operation invoked model')):
   app.route_result('Add review brief for tomorrow','add-review-local-request')
   ident=app.state()['last_manual_task']
   self.assertEqual(classify(app.state(),'Rename it to Review the evidence',AT)['item'],ident)
   app.route_result('Rename it to Review the evidence','rename-review-local-request')
   app.route_result('Move it to today','move-review-local-request')
   app.route_result('Complete Review the evidence','complete-review-local-request')
   app.route_result('Undo','undo-review-local-request')
  task=app.state()['tasks'][ident];self.assertEqual(task['title'],'Review the evidence');self.assertEqual(task['status'],'pending')
 def test_retry_receipt_does_not_duplicate_a_task(self):
  app.route_result('Add review brief for tomorrow','same-add-review-request')
  app.route_result('Add review brief for tomorrow','same-add-review-request')
  self.assertEqual(len(app.state()['tasks']),1)
 def test_recent_reference_expires_instead_of_guessing_a_destructive_target(self):
  app.route_result('Add review brief','add-reference-local-request')
  s=app.state();s['task_reference']['at']=(AT-timedelta(hours=1)).isoformat()
  self.assertEqual(classify(s,'Delete it',AT)['operation'],'clarify')
 def test_explicit_refresh_preserves_current_plan_until_new_sources_save(self):
  app.change_state(lambda s:(chat(s),change_task(s,{'action':'add','title':'Current work'},AT)))
  ident=app.state()['last_manual_task'];app.change_state(lambda s:change_task(s,{'action':'start','task_id':ident},AT))
  old={'id':'old','date':AT.date().isoformat(),'generated_at':AT.isoformat(),'priorities':[]}
  app.change_state(lambda s:s.update(day_recommendation=old));before=app.state()['focus']
  with patch.object(app.threading,'Thread'):
   _,result=app.route_result('Plan my day','fresh-context-refresh-request')
  self.assertEqual(app.state()['day_recommendation'],old)
  job=app.get_job(result['job']['id'])
  from test_fresh_research import packet,fixture_model
  with patch.object(app,'refresh_sources',return_value={'chat':packet(),'google':{'candidates':[]}}),patch.object(app,'tool_free',side_effect=fixture_model):
   app.run_routed_job(job,job['resolved_action'],'Plan my day')
  saved=app.state();self.assertEqual(saved['focus'],before);self.assertEqual(saved['day_recommendation']['id'],job['id'])
  self.assertEqual(saved['day_recommendation']['source_snapshot']['chat_read_request_id'],'read-one')
  self.assertTrue(saved['day_recommendation']['source_snapshot']['chats'][0]['fingerprint'])
 def test_cancel_requires_read_before_and_verified_absence_by_exact_id(self):
  ids={'calendar_id':'primary','event_id':'studio-one'}
  before={'id':'studio-one','summary':'Studio private verification','organizer':{'is_self':True},'start':AT.isoformat(),'end':(AT+timedelta(minutes=5)).isoformat()}
  request={**ids,'original_start':before['start'],'original_end':before['end']}
  trace=[call('read_event',ids,before),call('delete_event',{**ids,'notify':False},{'deleted':True})]
  with self.assertRaises(ValueError):attest_cancel(trace,request)
  self.assertTrue(attest_cancel(trace+[call('read_event',ids,{'id':'studio-one','status':'cancelled'})],request))
  with self.assertRaises(ValueError):attest_cancel(trace+[call('read_event',{**ids,'event_id':'other'},{'status':'cancelled'})],request)
  trace[0]['result']['structured_content']['attendees']=[{'email':'someone@example.test'}]
  with self.assertRaises(ValueError):attest_cancel(trace+[call('read_event',ids,{'status':'cancelled'})],request)
 def test_cancelled_events_stay_out_of_schedule_without_deleting_tasks(self):
  event={'event_id':'gone','calendar_id':'primary','title':'Studio block','start':AT.isoformat(),'end':(AT+timedelta(minutes=5)).isoformat()}
  saved={'work_sync':{'agenda':{'events':[event]}},'calendar_deletions':{'gone':{'calendar_id':'primary'}}}
  self.assertEqual(known_events(saved),[])
 def test_explicit_task_booking_survives_durable_job_serialization(self):
  app.route_result('Add Studio review evidence','create-booking-review-request')
  with patch.object(app.threading,'Thread'):
   code,result=app.route_result('Book time for Studio review evidence tomorrow at 10:05 pm','persist-booking-review-request')
  self.assertEqual(code,202)
  job=app.get_job(result['job']['id'])
  self.assertEqual(job['resolved_action']['booking']['target'],'studio review evidence')
  self.assertEqual(job['resolved_action']['booking']['time'],'22:05:00')
  from booking import exact_slot
  route=job['resolved_action'];task=app.state()['tasks'][app.state()['last_manual_task']]
  start,end=exact_slot(route['booking'],app.state(),task,AT)
  self.assertEqual(start.isoformat(),route['when']);self.assertEqual((end-start).total_seconds(),1500)
