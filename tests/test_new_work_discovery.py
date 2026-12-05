"""Discovery state contracts. Semantic answers are explicit fixtures, never live models."""
import copy,json,sys,tempfile,unittest,uuid
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import discovery as d
from day_plan import build_day_plan
from discovery_fixtures import verified_snapshot as apply_snapshot
from chat_commitments import chat_proposals
from understanding import EXTRACTION_VERSION,store_extractions
from planning import current_time
from workday import change_task

CHAT='7779383b-870f-5f32-8f96-16a939623b6a'
class NewWorkDiscoveryTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.p=patch.object(app,'DATA',Path(self.tmp.name));self.p.start();app.init_store();self.at=current_time()
 def tearDown(self):self.p.stop();self.tmp.cleanup()
 def seed(self,specs):
  def seed(s):
   messages=[{'id':'m'+str(i),'role':'assistant','text':quote} for i,(title,project,quote) in enumerate(specs)]
   apply_snapshot(s,{'conversations':[{'id':CHAT,'title':'Ongoing project actions','url':'https://chatgpt.com/c/'+CHAT,'messages':messages}]},self.at)
   s['context_extractions']={CHAT:{'version':EXTRACTION_VERSION,'fingerprint':s['automatic_chats'][CHAT]['fingerprint'],'items':[{'title':title,'first_action':quote,'kind':'suggested_next_action','message_id':'m'+str(i),'quote':quote,'why':'An evidenced unfinished action','source_observed_at':self.at.isoformat()} for i,(title,project,quote) in enumerate(specs)]}}
   # Project is evidence metadata here, not a blanket task/conversation match.
   for i,(title,project,quote) in enumerate(specs):s['context_extractions'][CHAT]['items'][i]['first_action']=quote
  app.change_state(seed)
  return {r['title']:i for i,r in d.raw_candidates(app.state()).items()}
 def task(self,title,bucket='today',status='pending'):
  out=[]
  def add(s):
   change_task(s,{'action':'add','title':title,'bucket':bucket},self.at);ident=s['last_manual_task'];s['tasks'][ident]['status']=status;out.append(ident)
  app.change_state(add);return out[0]
 def reconcile(self,by_title):
  def reconcile(s):
   request=d.inputs(s)
   if not request:request={'key':d.cache_key(s),'candidates':list(d.raw_candidates(s).values())}
   answer={'decisions':[]}
   for row in request['candidates']:
    spec=by_title.get(row['title'],{'decision':'new'})
    answer['decisions'].append({'candidate_id':row['id'],'decision':spec.get('decision','new'),'task_id':spec.get('task_id'),'canonical_id':spec.get('canonical_id'),'reason':spec.get('reason','Semantic fixture: distinct new action' if spec.get('decision','new')=='new' else 'Semantic fixture: same underlying action'),'update':spec.get('update')})
   d.store(s,answer,request,self.at.isoformat())
  app.change_state(reconcile)
 def plan(self,ident='p1'):
  answer=[]
  def build(s):
   p={**build_day_plan(s,self.at,plan_id=ident),'id':ident,'generated_at':self.at.isoformat()};s['day_recommendation']=p;answer.append(p)
  app.change_state(build);return answer[0]
 def test_more_than_three_new_actions_no_rank_or_task_inventory_fill(self):
  specs=[('Distinct action '+str(i),'Fieldnotes','Do the distinct deliverable '+str(i)+'.') for i in range(7)]
  ids=self.seed(specs);self.reconcile({});p=self.plan();self.assertEqual(len(p['priorities']),7)
  for r in p['priorities']:self.assertNotIn('rank_band',r);self.assertNotIn('rank_position',r);self.assertNotIn('ranking_basis',r)
  self.assertFalse(app.state().get('tasks'))
 def test_exampleco_fieldnotes_paraphrases_tracked_but_distinct_actions_are_new(self):
  a=self.task('Send ExampleCo R-258323 application details');u=self.task('Test Fieldnotes name recognition','tomorrow')
  self.seed([('Email requested ExampleCo profile information','ExampleCo','Supply the recruiter with the requested resume and application details.'),('Check whether salaried viewers understand Fieldnotes','Fieldnotes','Test the Fieldnotes name with employed viewers.'),('Draft ExampleCo case study','ExampleCo','Prepare a case study for the next ExampleCo interview.'),('Recruit Fieldnotes pilot participants','Fieldnotes','Contact five people for pilot interviews.')])
  self.reconcile({'Email requested ExampleCo profile information':{'decision':'tracked','task_id':a},'Check whether salaried viewers understand Fieldnotes':{'decision':'tracked','task_id':u}})
  p=self.plan();self.assertEqual({r['title'] for r in p['priorities']},{'Draft ExampleCo case study','Recruit Fieldnotes pilot participants'});self.assertEqual(len(app.state()['tasks']),2)
 def test_today_tomorrow_backlog_waiting_done_deleted_all_omit_duplicates(self):
  modes=[('today','pending'),('tomorrow','pending'),('backlog','pending'),('today','waiting'),('today','done'),('today','deleted')]
  tids=[self.task('Existing action '+str(i),bucket,status) for i,(bucket,status) in enumerate(modes)]
  self.seed([('Rephrased action '+str(i),'ExampleCo','The same requested deliverable '+str(i)+'.') for i in range(6)])
  self.reconcile({('Rephrased action '+str(i)):{'decision':'completed' if status=='done' else 'deleted' if status=='deleted' else 'tracked','task_id':tids[i]} for i,(_,status) in enumerate(modes)})
  p=self.plan();self.assertEqual(p['priorities'],[]);self.assertEqual(__import__('experience').plan_outcome(None,p,self.at.isoformat())['kind'],'incomplete')
 def test_accept_removes_then_reload_and_fresh_scan_do_not_duplicate(self):
  ids=self.seed([('Recruit Fieldnotes pilot participants','Fieldnotes','Contact five pilot participants.')]);p=self.plan();ident=ids['Recruit Fieldnotes pilot participants']
  first=app.capture_proposal_action({'action':'today','proposal_id':ident,'plan_id':'p1'});tid=app.state()['accepted_suggestions'][ident]['task_id']
  self.assertFalse(first['work']['day_recommendation']['priorities']);self.assertFalse(first['work']['chat_proposals']);self.assertEqual(len(app.state()['tasks']),1)
  app.init_store();p2=self.plan('p2');self.assertFalse(p2['priorities']);self.assertIsNone(d.inputs(app.state()))
  app.capture_proposal_action({'action':'today','proposal_id':ident,'plan_id':'p2'});self.assertEqual(list(app.state()['tasks']),[tid])
 def test_accept_keeps_other_new_actions_visible_and_preserves_selection(self):
  chosen=self.task('Continue current deliverable');app.change_state(lambda s:s.update(today_choice={'date':self.at.date().isoformat(),'task_id':chosen}))
  ids=self.seed([('ExampleCo case study','ExampleCo','Draft the interview case study.'),('Fieldnotes pilot contacts','Fieldnotes','Contact the pilot participants.')]);self.reconcile({});self.plan()
  original=copy.deepcopy(app.state()['today_choice']);app.capture_proposal_action({'action':'today','proposal_id':ids['ExampleCo case study'],'plan_id':'p1'})
  self.assertEqual(app.state()['today_choice'],original);self.assertEqual([r['title'] for r in app.state()['day_recommendation']['priorities']],['Fieldnotes pilot contacts'])
 def test_plan_scoped_dismissal_survives_reload_but_new_plan_reconsiders(self):
  ids=self.seed([('Fieldnotes pilot contacts','Fieldnotes','Contact pilot participants.')]);self.plan();ident=ids['Fieldnotes pilot contacts']
  app.capture_proposal_action({'action':'dismiss','proposal_id':ident,'plan_id':'p1'});app.init_store();self.assertFalse(app.work_payload(app.state())['day_recommendation']['priorities'])
  self.assertEqual(self.plan('p2')['priorities'][0]['proposal_id'],ident);self.assertFalse(app.state().get('tasks'))
 def test_stale_new_verdict_invalidates_when_task_is_added(self):
  ids=self.seed([('Draft ExampleCo case study','ExampleCo','Prepare the case study.')]);self.plan();self.task('Prepare ExampleCo interview case study')
  rendered=app.work_payload(app.state())['day_recommendation']
  self.assertFalse(rendered['priorities']);self.assertTrue(rendered['reconciliation_pending']);self.assertIn('incomplete',rendered['outcome']['summary'])
  self.assertFalse(self.plan('p2')['priorities']);self.assertTrue(app.state()['day_recommendation']['reconciliation_pending'])
 def test_duplicate_candidates_share_canonical_acceptance_without_chat_wide_suppression(self):
  ids=self.seed([('Recruit Fieldnotes pilot participants','Fieldnotes','Contact five pilot participants.'),('Contact Fieldnotes pilot volunteers','Fieldnotes','Invite five pilot participants.'),('Analyze pilot interviews','Fieldnotes','Analyze the interview findings.')])
  self.reconcile({'Contact Fieldnotes pilot volunteers':{'decision':'duplicate','canonical_id':ids['Recruit Fieldnotes pilot participants']}});self.plan()
  self.assertEqual(len(app.state()['day_recommendation']['priorities']),2)
  app.capture_proposal_action({'action':'today','proposal_id':ids['Recruit Fieldnotes pilot participants'],'plan_id':'p1'});self.assertEqual([r['title'] for r in app.state()['day_recommendation']['priorities']],['Analyze pilot interviews'])
 def test_verified_deadline_details_update_existing_task_not_new_suggestion(self):
  tid=self.task('Send ExampleCo application details');app.change_state(lambda s:s['tasks'][tid].update(context='Keep my original instruction',planned_at='2026-12-01',deferred_until='2026-12-01'))
  self.seed([('Supply ExampleCo updated details','ExampleCo','Send the details by 2 December 2026 at 3 pm IST; include the new portfolio link.')])
  self.reconcile({'Supply ExampleCo updated details':{'decision':'update','task_id':tid,'update':{'due_date':'2026-12-02','due_time':'15:00','details':'Include new portfolio link','quote':'Send the details by 2 December 2026 at 3 pm IST; include the new portfolio link.'}}})
  s=app.state();self.assertEqual(s['tasks'][tid]['due_date'],'2026-12-02');self.assertEqual(s['tasks'][tid]['due_time'],'15:00');self.assertEqual(s['tasks'][tid]['planned_at'],'2026-12-01');self.assertIn('Keep my original instruction',s['tasks'][tid]['context']);self.assertFalse(self.plan()['priorities']);self.assertEqual(len(app.state()['tasks']),1)
  self.assertIsNone(d.inputs(app.state()));self.assertEqual(len(app.state()['discovery_task_updates']),1)
 def test_invalid_update_fails_without_partial_mutation(self):
  tid=self.task('ExampleCo application');self.seed([('New ExampleCo deadline','ExampleCo','The deadline changed.')]);before=copy.deepcopy(app.state())
  with self.assertRaises(ValueError):self.reconcile({'New ExampleCo deadline':{'decision':'update','task_id':tid,'update':{'due_date':'2027-01-01','due_time':None,'details':None,'quote':'The deadline changed.'}}})
  self.assertEqual(app.state(),before)
 def test_no_model_calls_or_tools_in_builder_and_unknown_matches_are_not_claimed_new(self):
  self.task('Existing ExampleCo task');self.seed([('New Fieldnotes action','Fieldnotes','A distinct future deliverable.')])
  with patch.object(app,'execute',side_effect=AssertionError('Builder cannot launch model')):p=self.plan()
  self.assertEqual(p['priorities'],[]);self.assertTrue(p['reconciliation_pending']);self.assertIn('incomplete',__import__('experience').plan_outcome(None,p,self.at.isoformat())['summary'])
 def test_extraction_keeps_more_than_two_actions_in_one_chat(self):
  s={};messages=[{'id':'a'+str(i),'role':'assistant','text':'Distinct action '+str(i)+'.'} for i in range(5)];apply_snapshot(s,{'conversations':[{'id':CHAT,'url':'https://chatgpt.com/c/'+CHAT,'messages':messages}]},self.at)
  items=[{'title':'Distinct action '+str(i),'first_action':'Step '+str(i),'kind':'suggested_next_action','message_id':'a'+str(i),'quote':'Distinct action '+str(i)+'.','why':'Not done'} for i in range(5)]
  store_extractions(s,{'conversations':[{'id':CHAT,'items':items,'resolved':[],'omission':''}]},self.at);self.assertEqual(len(s['context_extractions'][CHAT]['items']),5)

 def test_two_distinct_actions_can_share_one_supporting_quote(self):
  quote='Draft the ExampleCo case study and recruit Fieldnotes pilot participants.'
  self.seed([('Draft ExampleCo case study','ExampleCo',quote),('Recruit Fieldnotes pilot participants','Fieldnotes',quote)]);self.assertEqual(len(d.raw_candidates(app.state())),2)
  self.reconcile({});self.assertEqual(len(self.plan()['priorities']),2)
 def test_stale_source_cannot_override_newer_explicit_deadline_choice(self):
  tid=self.task('Send ExampleCo details');app.change_state(lambda s:s['tasks'][tid].update(due_date='2026-12-03',manual_at=(self.at+timedelta(minutes=1)).isoformat()))
  self.seed([('Send ExampleCo revised details','ExampleCo','Send the details by 2 December 2026.')])
  self.reconcile({'Send ExampleCo revised details':{'decision':'update','task_id':tid,'update':{'due_date':'2026-12-02','due_time':None,'details':None,'quote':'Send the details by 2 December 2026.'}}})
  self.assertEqual(app.state()['tasks'][tid]['due_date'],'2026-12-03');self.assertFalse(self.plan()['priorities']);self.assertIn('requires review',app.state()['day_recommendation']['proposal_audit'][0]['reason'])

 def test_label_edit_preserves_reconciliation_and_acceptance_is_idempotent(self):
  ids=self.seed([('Draft ExampleCo case study','ExampleCo','Prepare the interview case study.'),('Recruit Fieldnotes participants','Fieldnotes','Contact the pilot participants.')]);self.reconcile({});self.plan();ident=ids['Draft ExampleCo case study']
  app.capture_proposal_action({'action':'edit','proposal_id':ident,'title':'Prepare ExampleCo case evidence'})
  self.assertIsNone(d.inputs(app.state()))
  for _ in range(2):app.capture_proposal_action({'action':'today','proposal_id':ident})
  self.assertEqual(len(app.state()['tasks']),1);self.assertEqual(next(iter(app.state()['tasks'].values()))['title'],'Prepare ExampleCo case evidence')

 def test_documented_synthetic_evidence_excludes_only_that_action(self):
  row=json.loads((Path(__file__).resolve().parents[1]/'config/known-test-action-evidence.json').read_text())['actions'][0]
  def seed(s):
   apply_snapshot(s,{'conversations':[{'id':row['conversation_id'],'url':'https://chatgpt.com/c/'+row['conversation_id'],'messages':[{'id':'qa','role':'user','text':row['quote']},{'id':'real','role':'user','text':'My next Northstar commitment is to contact five pilot participants.'}]}]},self.at)
  app.change_state(seed);audit=[];candidates=d.raw_candidates(app.state(),audit)
  self.assertEqual(len(candidates),1)
  self.assertIn('contact five pilot participants',next(iter(candidates.values()))['title'].lower())
  self.assertTrue(any(row['evidence'] in x.get('reason','') for x in audit))
