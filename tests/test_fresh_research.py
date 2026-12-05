"""Fresh-run isolation and acceptance checked on disposable SQLite records only."""
import copy,json,sys,tempfile,unittest,uuid,time
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import research
from chat_history import Bridge
from workday import change_task
from test_chat_history import AT,ID


def packet(texts=None,request='read-one'):
 texts=texts or ['Compare the two current audience options.']
 return {'request_id':request,'reader_build':'fixture-fresh','conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'title':'Current Fieldnotes discussion','project_name':'Fieldnotes',
  'messages':[{'id':'m'+str(i),'role':'assistant','text':t} for i,t in enumerate(texts)],
  'capture_audit':{'latest_window_verified':True,'rendered_identity_verified':True,'rendered_conversation_id':ID}}],
  'discovered_conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'title':'Current Fieldnotes discussion'}]}


def fixture_model(execute,mode,context):
 assert mode=='research-findings','No all-task AI comparison is allowed'
 result=[]
 for c in context['conversations']:
  items=[{'title':m['text'].rstrip('.'),'first_action':m['text'],'kind':'suggested_next_action','message_id':m['id'],'quote':m['text'],'why':'Explicit fixture: useful unresolved current discussion'} for m in c['messages']]
  result.append({'id':c['id'],'items':items,'resolved':[],'omission':'','understanding':{'purpose':None,'latest_decisions':[]},'needs_older_context':False})
 return {'conversations':result},'explicit-fixture'

class FreshResearch(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.p=patch.object(app,'DATA',Path(self.tmp.name));self.p.start();app.init_store();self.clock=patch.object(app,'current_time',return_value=AT);self.clock.start()
 def tearDown(self):self.clock.stop();self.p.stop();self.tmp.cleanup()
 def run_plan(self,p=None):
  ident=uuid.uuid4().hex;route={'operation':'refresh_plan','system':'planner','direction':''};job={'id':ident,'kind':'routed','status':'running','route':route,'created_at':AT.isoformat(),'timing':{'tools':[]}};app.save_job(job)
  sources={'chat':p if p is not None else packet(),'google':{'candidates':[],'source_checks':[],'coverage_gaps':[]}}
  with patch.object(app,'refresh_sources',return_value=sources),patch.object(app,'tool_free',side_effect=fixture_model):app.run_routed_job(job,route,'Plan my day')
  self.assertIn(job['status'],{'complete','partial'});return job,app.state()['day_recommendation']
 def add(self,title,bucket='today',status='pending'):
  result=[]
  def change(s):
   change_task(s,{'action':'add','title':title,'bucket':bucket},AT);ident=s['last_manual_task'];s['tasks'][ident]['status']=status;result.append(ident)
  app.change_state(change);return result[0]
 def test_old_history_cannot_feed_a_new_run_or_failed_source(self):
  def poison(s):
   s.update(automatic_chats={'historical':{'text':'OLD DELETED MOVIE'}},captured_chats={'manual':{'text':'OLD MANUAL'}},
    context_extractions={'old':{'items':[{'title':'OLD FINDING'}]}},discovery_reconciliation={'decisions':{'old':'new'}},source_action_candidates={'old':{'title':'OLD MAIL'}})
  app.change_state(poison)
  # All history is deliberately malformed; fresh processing must never inspect it.
  job,plan=self.run_plan({'request_id':'failed-read','error':'Fixture fresh read failed'})
  self.assertEqual(plan['priorities'],[]);self.assertEqual(job['status'],'partial');run=research.get(app,job['id']);self.assertEqual(run['conversations'],{});self.assertIn('Fixture fresh read failed',run['coverage_gaps'])
  self.assertIn('historical',app.state()['automatic_chats'])
 def test_fresh_messages_are_only_model_inputs_and_runs_are_separate(self):
  captured=[]
  def model(execute,mode,ctx):captured.append(copy.deepcopy(ctx));return fixture_model(execute,mode,ctx)
  def source(*args):return {'chat':packet(['A current distinct step.']),'google':{'candidates':[]}}
  with patch.object(app,'refresh_sources',side_effect=source),patch.object(app,'tool_free',side_effect=model):
   job={'id':uuid.uuid4().hex,'kind':'routed','status':'running','route':{'operation':'refresh_plan'},'timing':{'tools':[]}};app.save_job(job);app.run_routed_job(job,{'operation':'refresh_plan'},'Plan my day')
  self.assertEqual(captured[0]['conversations'][0]['messages'][0]['text'],'A current distinct step.');self.assertNotIn('tasks',captured[0]);self.assertNotIn('previous_actions',captured[0]['conversations'][0]);self.assertNotIn('previous_understanding',captured[0]['conversations'][0])
  self.assertFalse(app.state().get('tasks'));first=research.get(app,job['id']);j2,p2=self.run_plan(packet(['A second fresh step.'],'second'))
  self.assertEqual(research.get(app,job['id']),first);self.assertNotEqual(j2['id'],job['id']);self.assertEqual([r['title'] for r in p2['priorities']],['A second fresh step'])
 def test_completed_deleted_and_prior_dismissals_do_not_suppress_repeated_subject(self):
  title='Compare the two current audience options';self.add(title,status='done');self.add(title,status='deleted')
  j1,p1=self.run_plan();pid=p1['priorities'][0]['proposal_id'];app.capture_proposal_action({'action':'dismiss','proposal_id':pid,'plan_id':p1['id']})
  self.assertTrue(app.work_payload(app.state())['day_recommendation']['priorities'][0]['dismissed']);j2,p2=self.run_plan(packet(request='fresh-again'))
  self.assertEqual(len(p2['priorities']),1);self.assertFalse(p2['priorities'][0].get('dismissed'));self.assertNotEqual(p2['priorities'][0]['proposal_id'],pid)
 def test_active_tasks_are_visible_linked_and_acceptance_reuses_without_rescheduling(self):
  title='Compare the two current audience options'
  for bucket,label in [('today','Already in Today'),('tomorrow','Already in Tomorrow'),('backlog','Already in Backlog')]:
   with self.subTest(bucket=bucket):
    app.change_state(lambda s:s.update(tasks={}))
    tid=self.add(title,bucket);j,p=self.run_plan();r=p['priorities'][0];self.assertEqual(r['existing_task_id'],tid);self.assertEqual(r['existing_task_label'],label)
    before={k:copy.deepcopy(v) for k,v in app.state()['tasks'][tid].items() if k!='research_action_refs'}
    for retry in range(2):app.capture_proposal_action({'action':'today','proposal_id':r['proposal_id'],'plan_id':p['id']})
    s=app.state();self.assertEqual(len(s['tasks']),1);self.assertTrue(s['day_recommendation']['priorities'][0]['accepted_task_id']);self.assertEqual({k:v for k,v in s['tasks'][tid].items() if k!='research_action_refs'},before)
    self.assertFalse([r for r in app.work_payload(s)['day_recommendation']['priorities'] if not r.get('accepted_task_id')]);_,again=self.run_plan(packet(request='next'))
    self.assertEqual(again['priorities'][0]['existing_task_id'],tid)
 def test_acceptance_rechecks_task_created_after_research_and_does_not_reopen_completed(self):
  j,p=self.run_plan();r=p['priorities'][0];tid=self.add(r['title'],'tomorrow');app.capture_proposal_action({'action':'today','proposal_id':r['proposal_id'],'plan_id':p['id']});self.assertEqual(len(app.state()['tasks']),1)
  app.change_state(lambda s:s['tasks'][tid].update(status='done'));app.capture_proposal_action({'action':'today','proposal_id':r['proposal_id'],'plan_id':p['id']});self.assertEqual(app.state()['tasks'][tid]['status'],'done');self.assertEqual(len(app.state()['tasks']),1)
  _,fresh=self.run_plan(packet(request='repeat-after-completion'));self.assertEqual(len(fresh['priorities']),1);self.assertNotIn('existing_task_id',fresh['priorities'][0])
 def test_source_selection_never_uses_saved_priorities_or_a_suggestion_quota(self):
  rows=[{'id':f'{i:08x}-1234-1234-1234-123456789abc','url':f'https://chatgpt.com/c/{i:08x}-1234-1234-1234-123456789abc','title':'Current '+str(i),'discovery_origin':'project_listing' if i%2 else 'open_tab'} for i in range(12)]
  selected=research.selection(rows);self.assertEqual(len(selected['selected']),8);self.assertFalse(any('score' in r for r in selected['selected']))
  _,plan=self.run_plan(packet(['Distinct useful action '+str(i)+'.' for i in range(9)]));self.assertEqual(len(plan['priorities']),9)
 def test_fresh_bridge_supersedes_old_and_late_result_cannot_ingest(self):
  bridge=Bridge();old=bridge.request();new=bridge.request(fresh=True);self.assertNotEqual(old['id'],new['id']);self.assertTrue(old['done'].is_set())
  with self.assertRaises(ValueError):bridge.finish(old['id'],lambda:self.fail('Late read must not ingest'))
 def test_resolved_current_discussion_can_yield_no_findings_without_old_fallback(self):
  def resolved(execute,mode,ctx):return {'conversations':[{'id':c['id'],'items':[],'resolved':[],'understanding':{'purpose':None,'latest_decisions':[]},'needs_older_context':False,'omission':'The current question was answered; no useful next step is evidenced.'} for c in ctx['conversations']]},'fixture-resolved'
  with patch.object(app,'tool_free',side_effect=resolved):
   run={'id':'resolved','status':'researching','conversations':{},'google':{},'coverage_gaps':[]};research.capture(run,packet(),AT);job={'id':'resolved','status':'running','timing':{},'refresh_deadline':time.time()+1};research.extract(app,run,job)
  self.assertEqual(run['findings'],[]);self.assertIn('answered',run['extractions'][ID]['omission'])
 def test_google_research_receives_no_task_history_cursors_or_scratchpad_by_default(self):
  self.add('Old completed work',status='done')
  app.change_state(lambda s:s.update(work_sync={'gmail_cursor':'2020-01-01T00:00:00+05:30'},notes=[{'id':'private-note','origin':'user','title':'Scratchpad','text':'Do not send this to research','updated_at':AT.isoformat()}]))
  inspected=[]
  def stop(mode,context,job):
   inspected.append(context);self.assertEqual(context['tracked'],[]);self.assertEqual(context['project_notes'],[]);self.assertIsNone(context['gmail_since']);raise ValueError('Explicit fixture stops before any connector')
  with patch.object(app,'timed_connector',side_effect=stop):result=app.sync_work(for_plan=True,fresh_research=True)
  self.assertEqual(len(inspected),1);self.assertTrue(result['coverage_gaps']);self.assertEqual(len(app.state()['tasks']),1)
 def test_ambiguous_unfinished_match_is_visible_but_cannot_create_a_duplicate(self):
  title='Compare the two current audience options';self.add(title,'today');self.add(title,'tomorrow');j,p=self.run_plan();r=p['priorities'][0];self.assertNotIn('existing_task_id',r)
  with self.assertRaisesRegex(ValueError,'Several unfinished tasks'):app.capture_proposal_action({'action':'today','proposal_id':r['proposal_id'],'plan_id':p['id']})
  self.assertEqual(len(app.state()['tasks']),2)
