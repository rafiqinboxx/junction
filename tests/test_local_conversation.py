"""Saved-state outcomes, isolated SQLite, zero live connectors or model calls."""
import copy,json,tempfile,unittest,uuid,sys
import threading
REAL_THREAD=threading.Thread
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import conversation as c
from conversation_local import compact_context
from projects import create_project
from workday import change_task
from test_day_plan import AT
from test_conversation import InlineThread,action,plan

class LocalConversationTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',return_value=AT),patch.object(app,'now',return_value=AT.isoformat()),patch.object(app.threading,'Thread',InlineThread),patch.object(app,'execute',side_effect=AssertionError('No live model or sources'))]
  for p in self.patches:p.start()
  app.init_store()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def project(self,name):
  ids=[];app.change_state(lambda s:ids.append(create_project(s,name,AT)[0]['id']));return ids[0]
 def task(self,title,**kw):
  app.change_state(lambda s:change_task(s,{'action':'add','title':title,**kw},AT));return app.state()['last_manual_task']
 def send(self,text,answer=None,ident=None):
  ident=ident or uuid.uuid4().hex
  with patch.object(app,'tool_free',side_effect=(lambda *a:(answer,'fixture')) if answer else AssertionError('Expected fast host interpretation')):
   _,r=app.route_result(text,ident)
  return (app.get_job(r['job']['id'])['result'] if r.get('job') else r),ident
 def test_create_remove_others_retains_new_id_and_retry_does_not_repeat(self):
  old=self.project('Existing');self.task('Linked work',project='Existing');before=copy.deepcopy(app.state()['tasks']);r,ident=self.send('Create a project called ExampleLab 92 and remove the others.')
  self.assertEqual(r['status'],'complete');s=app.state();new=next(p for p in s['projects'].values() if p['name']=='ExampleLab 92');self.assertNotIn('deleted_at',new);self.assertIn('deleted_at',s['projects'][old]);self.assertEqual(s['tasks'],before)
  r,_=self.send('Create a project called ExampleLab 92 and remove the others.',ident=ident);self.assertTrue(r['cached']);self.assertEqual(len(app.state()['projects']),2)
  app.init_store();self.assertNotIn('deleted_at',app.state()['projects'][new['id']])
 def test_exact_ambiguous_production_scope_asks_before_any_write_then_resumes(self):
  old=self.project('Existing');r,_=self.send('Startup project called ExampleLab 92. Remove all the projects.')
  self.assertEqual(r['status'],'clarification');self.assertEqual(len(app.state()['projects']),1);self.assertNotIn('deleted_at',app.state()['projects'][old])
  r,_=self.send('Keep the new project');self.assertEqual(r['status'],'complete');s=app.state();self.assertEqual([p['name'] for p in s['projects'].values() if not p.get('deleted_at')],['ExampleLab 92'])
 def test_explicit_including_new_project_is_a_distinct_scope(self):
  self.project('Existing');self.send('Startup project called ExampleLab 92. Remove all the projects.');r,_=self.send('Archive the new project too');self.assertEqual(r['status'],'complete');self.assertTrue(all(p.get('deleted_at') for p in app.state()['projects'].values()))
 def test_model_broad_all_is_corrected_for_explicit_others(self):
  self.project('Existing');a=plan(action('project.create',name='Fresh'),action('project.delete',targets=[c.selector(reference='all')]))
  r,_=self.send('Establish Fresh as a project; retire every other project.',a)
  self.assertEqual(r['status'],'complete');self.assertEqual([p['name'] for p in app.state()['projects'].values() if not p.get('deleted_at')],['Fresh'])
 def test_five_names_resume_batch_project_id_and_retry_reload(self):
  r,_=self.send('Start a project called Your workspace 92. Add five tasks inside it.');self.assertEqual(r['status'],'clarification');s=app.state();pending=s['conversation_pending'];pid=next(iter(s['projects']));turn=s['conversation_turns'][pending['turn_id']];self.assertEqual(turn['bindings']['1']['project']['id'],pid)
  text='The five tasks will be called DP, cover picture, SEO, marketing, and AEO.';r,rid=self.send(text);self.assertEqual(r['status'],'complete');s=app.state();self.assertEqual({t['title'] for t in s['tasks'].values()},{'DP','cover picture','SEO','marketing','AEO'});self.assertTrue(all(t['project_id']==pid for t in s['tasks'].values()));self.assertNotIn('conversation_pending',s)
  self.send(text,ident=rid);app.init_store();self.assertEqual(len(app.state()['tasks']),5);self.assertEqual(next(iter(app.state()['projects'])),pid)
 def test_wrong_list_count_stays_pending_no_task_created(self):
  self.send('Start a project called Count check. Add five tasks inside it.');r,_=self.send('The tasks are DP, SEO, marketing, and AEO.');self.assertEqual(r['status'],'clarification');self.assertIn('received 4',r['reply']);self.assertFalse(app.state().get('tasks'));self.assertIn('conversation_pending',app.state())
 def test_legacy_five_empty_title_slots_are_filled_together(self):
  a=plan(action('project.create',name='Legacy'),*[action('task.create',title='',project=c.selector(query='Legacy')) for _ in range(5)])
  self.send('Establish Legacy and include five tasks for it.',a);r,_=self.send('The five tasks will be called DP, cover picture, SEO, marketing, and AEO.');self.assertEqual(r['status'],'complete');self.assertEqual(len(app.state()['tasks']),5)
 def test_natural_language_model_resolution_supplies_list_once(self):
  self.send('Start a project called Natural. Add five tasks inside it.')
  r,_=self.send('Begin with DP. Next cover picture. Then SEO. Fourth marketing. Finally AEO.',plan(resolution={'task_titles':['DP','cover picture','SEO','marketing','AEO']}));self.assertEqual(r['status'],'complete');self.assertEqual(len(app.state()['tasks']),5)
 def test_legacy_scalar_model_list_is_expanded_instead_of_bound_to_one_title(self):
  a=plan(action('project.create',name='Scalar'),*[action('task.create',title='',project=c.selector(query='Scalar')) for _ in range(5)])
  self.send('Establish Scalar and include five tasks for it.',a)
  r,_=self.send('Use DP as the first title, cover picture as the second, SEO as the third, marketing as the fourth, and AEO as the last.',plan(resolution={'choice_ids':[],'value':'DP, cover picture, SEO, marketing, and AEO'}));self.assertEqual(r['status'],'complete');self.assertEqual({t['title'] for t in app.state()['tasks'].values()},{'DP','cover picture','SEO','marketing','AEO'})
 def test_unseen_saved_advice_phrase_does_not_reach_legacy_planner(self):
  t=self.task('Saved deliverable');r,_=self.send('What should I work on first?');self.assertEqual(r['status'],'complete');self.assertEqual(r['outcomes'][0]['recommended_task_id'],t)
 def test_model_count_mismatch_prevents_all_writes(self):
  a=plan(action('project.create',name='Wrong'),action('task.create',title='All five in one',project=c.selector(query='Wrong')))
  r,_=self.send('Establish Wrong and include five tasks for it.',a);self.assertEqual(r['status'],'failed');self.assertFalse(app.state().get('projects'));self.assertFalse(app.state().get('tasks'));self.assertIn('specifies 5',r['reply'])
 def test_saved_advice_is_read_only_and_preserves_discovery_and_selection(self):
  current=self.task('Current work');due=self.task('Deadline work');app.change_state(lambda s:(s['tasks'][due].update(due_date=AT.date().isoformat()),s.update(today_choice={'date':AT.date().isoformat(),'task_id':current})))
  before=app.state();r,_=self.send("Help me prioritize today's tasks. Which one should I do first?");self.assertEqual(r['status'],'complete');self.assertEqual(r['outcomes'][0]['recommended_task_id'],due)
  after=app.state()
  for key in ['tasks','today_choice','today_priority','day_recommendation','recommendation_dismissals','focus']:self.assertEqual(before.get(key),after.get(key))
  self.assertEqual(r['timing']['tools'],[])
 def test_advice_does_not_consume_unrelated_pending_titles(self):
  self.task('Local work');self.send('Start a project called Pending. Add five tasks inside it.');before=copy.deepcopy(app.state()['conversation_pending']);r,_=self.send('Which of my tasks should I do first?');self.assertEqual(r['status'],'complete');self.assertEqual(app.state()['conversation_pending'],before)
 def test_model_advice_can_use_saved_project_instructions(self):
  p=self.project('Delivery');self.task('SEO',project='Delivery');b=self.task('DP',project='Delivery');app.change_state(lambda s:s['projects'][p].update(instructions='Finish DP before SEO.'))
  r,_=self.send('Weigh these deliverables against my saved delivery instructions.',plan(action('task.advise',target=c.selector(ident=b),reason='Your Delivery instructions explicitly put DP before SEO.')))
  self.assertEqual(r['outcomes'][0]['recommended_task_id'],b);self.assertIn('Finish DP before SEO',r['reply'])
 def test_compact_context_keeps_pending_ids_without_nested_receipts(self):
  self.send('Start a project called Context. Add five tasks inside it.');s=app.state();s['conversation_context']['history']=[{'request':'Earlier request','outcomes':['x'*20000]}];ctx=compact_context(s,None,'Explain my project');self.assertLess(len(json.dumps(ctx)),6000);self.assertEqual(ctx['pending']['plan']['bindings']['1']['project']['id'],next(iter(s['projects'])))
 def test_concurrent_retries_commit_five_titles_only_once(self):
  from concurrent.futures import ThreadPoolExecutor
  self.send('Start a project called Concurrent. Add five tasks inside it.');ident=uuid.uuid4().hex;text='The five tasks will be called DP, cover picture, SEO, marketing, and AEO.'
  with patch.object(app.threading,'Thread',REAL_THREAD),ThreadPoolExecutor(max_workers=2) as pool:
   results=list(pool.map(lambda _:app.route_result(text,ident)[1],range(2)))
  self.assertEqual(len(app.state()['tasks']),5);self.assertTrue(all(r['status']=='complete' for r in results));self.assertTrue(any(r.get('cached') for r in results))
