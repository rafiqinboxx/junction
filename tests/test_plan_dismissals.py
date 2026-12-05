"""Real services and SQLite, disposable evidence/tasks; zero external calls."""
import copy,json,sys,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
from planning import current_time
from discovery_fixtures import verified_snapshot as apply_snapshot
from chat_commitments import chat_proposals,accept_chat_proposal
from day_plan import build_day_plan
from recommendation_dismissals import migrate,record,is_dismissed
from workday import change_task
from understanding import extraction_input,EXTRACTION_VERSION
from discovery_fixtures import reconcile as fixture_reconcile,service as fixture_service

CHAT='148ce682-a5d5-5bfe-8270-eeccf061d824'
class PlanDismissalTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'execute',side_effect=AssertionError('External calls forbidden')),patch.object(app,'reconcile_discovery',side_effect=fixture_service(app))]
  for p in self.patches:p.start()
  app.init_store();self.at=current_time()
  def seed(s):
   apply_snapshot(s,{'conversations':[{'id':CHAT,'title':'Audience comparison','url':'https://chatgpt.com/c/'+CHAT,'messages':[{'id':'a1','role':'assistant','text':'Compare the coastal audience options.'}]}]},self.at)
   s['context_extractions']={CHAT:{'version':EXTRACTION_VERSION,'fingerprint':s['automatic_chats'][CHAT]['fingerprint'],'items':[{'title':'Compare coastal audience options','first_action':'List the contrasting audiences','kind':'suggested_next_action','message_id':'a1','quote':'Compare the coastal audience options.','why':'An unfinished possible next step','source_observed_at':self.at.isoformat()}]}}
   s['day_recommendation']={**build_day_plan(s,self.at,plan_id='p1'),'id':'p1','generated_at':self.at.isoformat()}
   s['prepared_plan']=copy.deepcopy(s['day_recommendation'])
  app.change_state(seed);self.ident=next(iter(chat_proposals(app.state())))
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def legacy_rebuild(self):
  ident=uuid.uuid4().hex;job={'id':ident,'kind':'routed','status':'running','created_at':self.at.isoformat(),'route':{'operation':'refresh_plan'},'timing':{'tools':[]}}
  app.save_job(job)
  # Migration/regression coverage for legacy plans only. The new production
  # research flow deliberately never uses this builder or historical inventory.
  def rebuild(saved):
   p={**build_day_plan(saved,self.at,plan_id=ident),'id':ident,'generated_at':self.at.isoformat()}
   saved['day_recommendation']=p;saved['prepared_plan']=copy.deepcopy(p)
  app.change_state(rebuild)
  return app.state()['day_recommendation']
 def dismiss(self):return app.capture_proposal_action({'action':'dismiss','proposal_id':self.ident,'plan_id':app.state()['day_recommendation']['id']})
 def test_same_plan_sqlite_reload_source_rebuild_and_prepared_reopen_stay_hidden(self):
  self.dismiss();s=app.state();self.assertFalse(chat_proposals(s));self.assertFalse(s.get('tasks'));self.assertTrue(is_dismissed(s,proposal_id=self.ident))
  app.change_state(lambda s:app.refresh_saved_day_plan(s,self.at));self.assertFalse(app.work_payload(app.state())['day_recommendation']['priorities'])
  result=app.open_prepared_plan('p1');self.assertTrue(result['day_plan']['priorities'][0]['dismissed'])
  self.assertEqual(app.work_payload(app.state())['dismissed_chat_proposals'][0]['id'],self.ident)
 def test_new_generated_plan_reconsiders_identical_evidence_without_restore_or_rank_penalty(self):
  original=copy.deepcopy(app.state()['automatic_chats']);self.dismiss();plan=self.legacy_rebuild();s=app.state()
  self.assertNotEqual(plan['id'],'p1');self.assertEqual(s['automatic_chats'],original);self.assertEqual(plan['priorities'][0]['proposal_id'],self.ident)
  self.assertNotIn('rank_band',plan['priorities'][0]);self.assertNotIn('dismiss',plan['priorities'][0]['why'].lower());self.assertEqual(len(s['recommendation_dismissal_history']),1)
  self.assertIn('proposal:'+self.ident,s['recommendation_dismissals']['p1']);self.assertFalse(s.get('tasks'))
 def test_accepted_task_is_reused_across_dismissal_and_new_plans(self):
  app.capture_proposal_action({'action':'today','proposal_id':self.ident,'plan_id':'p1'});task_id=app.state()['chat_proposal_state'][self.ident]['task_id'];plan=self.legacy_rebuild()
  self.assertEqual(plan['priorities'],[])
  app.capture_proposal_action({'action':'today','proposal_id':self.ident,'plan_id':plan['id']});self.assertEqual(len(app.state()['tasks']),1)
 def test_completed_and_deleted_work_is_not_revived_even_after_changed_evidence(self):
  for status in ['done','deleted']:
   with self.subTest(status=status):
    def mutate(s):
     s['tasks']={};s['chat_proposal_state']={};s['recommendation_dismissals']={};s['day_recommendation']['id']='p1'
     draft=next(iter(chat_proposals(s)));task=accept_chat_proposal(s,chat_proposals(s)[draft],self.at);task['status']=status
     s['automatic_chats'][CHAT]['excerpts'][0]['text']='Compare the coastal audience options. Compare the newly changed audience needs.'
     s['context_extractions'][CHAT]['items'][0]['quote']='Compare the newly changed audience needs.'
    app.change_state(mutate);plan=self.legacy_rebuild();self.assertFalse(plan['priorities']);self.assertEqual(len(app.state()['tasks']),1);self.assertEqual(next(iter(app.state()['tasks'].values()))['status'],status)
 def test_unaccepted_deleted_matching_task_is_not_recreated(self):
  def mutate(s):
   change_task(s,{'action':'add','title':'Compare coastal audience options'},self.at);change_task(s,{'action':'delete','task_id':s['last_manual_task']},self.at)
  app.change_state(mutate);plan=self.legacy_rebuild();self.assertFalse(plan['priorities']);self.assertEqual(len(app.state()['tasks']),1)
 def test_task_only_work_is_not_a_discovery_suggestion(self):
  app.change_state(lambda s:change_task(s,{'action':'add','title':'Review the source index','urgent':True},self.at));p=self.legacy_rebuild();task_id=app.state()['last_manual_task']
  self.assertNotIn(task_id,[r['task_id'] for r in p['priorities']]);self.assertEqual(app.state()['tasks'][task_id]['status'],'pending')
 def test_legacy_audit_is_preserved_but_cannot_suppress_future_plan(self):
  s=app.state();s.pop('recommendation_dismissal_policy');s['chat_proposal_state']={self.ident:{'dismissed':True,'dismissed_revision':'unchanged'}};s['plan_dismissals']={self.at.date().isoformat():['old-task']};old=copy.deepcopy(s['chat_proposal_state']);migrate(s)
  self.assertTrue(is_dismissed(s,proposal_id=self.ident,plan_id='p1'));self.assertFalse(is_dismissed(s,proposal_id=self.ident,plan_id='p2'));self.assertEqual(s['chat_proposal_state'],old)
  app.change_state(lambda saved:saved.update(s));self.legacy_rebuild();app.init_store();self.assertIn(self.ident,chat_proposals(app.state()));self.assertEqual(app.state()['chat_proposal_state'],old)
 def test_historical_dismissal_does_not_remove_previous_actions_from_extraction(self):
  s=app.state();s['context_extractions'][CHAT]['version']=3;s['context_extractions'][CHAT]['items']=[];s['chat_proposal_state']={self.ident:{'dismissed':True}}
  history=[{'proposal_id':self.ident,'title':'Compare coastal audience options','first_action':'Compare','source':{'url':s['automatic_chats'][CHAT]['url'],'quote':'Compare the coastal audience options.'}}]
  self.assertEqual(extraction_input(s,history)[0]['previous_actions'][0]['title'],'Compare coastal audience options')

 def test_new_research_replaces_legacy_plan_without_inheriting_dismissal(self):
  from test_fresh_research import packet,fixture_model
  self.dismiss();ident=uuid.uuid4().hex;route={'operation':'refresh_plan','direction':'','background':True};job={'id':ident,'status':'running','route':route,'kind':'routed','created_at':self.at.isoformat(),'timing':{'tools':[]}};app.save_job(job)
  with patch.object(app,'refresh_sources',return_value={'chat':packet(),'google':{'candidates':[]}}),patch.object(app,'tool_free',side_effect=fixture_model):
   app.run_routed_job(job,route,'Background preparation')
  saved=app.state();self.assertEqual(saved['day_recommendation']['id'],ident);self.assertTrue(saved['day_recommendation']['research_version']);self.assertFalse(saved['day_recommendation']['priorities'][0].get('dismissed'))
 def test_new_action_and_task_are_eligible_while_old_action_is_hidden_in_same_plan(self):
  self.dismiss()
  def change(s):
   s['automatic_chats'][CHAT]['excerpts'][0]['text']+=' Check regional audience demand.'
   s['context_extractions'][CHAT]['items'].append({'title':'Check regional audience demand','first_action':'Compare the regional signals','kind':'suggested_next_action','message_id':'a1','quote':'Check regional audience demand.','why':'A distinct useful next action','source_observed_at':self.at.isoformat()})
   change_task(s,{'action':'add','title':'Read the audience interview notes'},self.at)
   fixture_reconcile(s);app.refresh_saved_day_plan(s,self.at)
  app.change_state(change);titles=[r['title'] for r in app.state()['day_recommendation']['priorities']]
  self.assertIn('Check regional audience demand',titles);self.assertNotIn('Read the audience interview notes',titles);self.assertNotIn('Compare coastal audience options',titles)

 def test_explicit_app_test_policy_feedback_does_not_become_a_recommendation(self):
  def change(s):
   s['automatic_chats'][CHAT]['excerpts'][0]['text']='We are just testing features, so whether I dismiss it before or not it has to show every time.'
   s['context_extractions'][CHAT]['items']=[{'title':'Change dismissal handling','first_action':'Implement the requested behavior','kind':'commitment','message_id':'a1','quote':'whether I dismiss it before or not it has to show every time.','why':'A product request','source_observed_at':self.at.isoformat()}]
  app.change_state(change);plan=self.legacy_rebuild();self.assertFalse(plan['priorities']);self.assertIn('app-test',plan['proposal_audit'][0]['reason']);self.assertFalse(app.state().get('tasks'))
