"""Disposable SQLite manual services; any model/source/Calendar call is a failure."""
import copy,json,sys,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import conversation as conv
from workday import change_task,save_task_order,workday_view
from projects import create_project
from test_day_plan import AT
class ManualWorkflowTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.patches=[patch.object(app,'DATA',Path(self.tmp.name)),patch.object(app,'current_time',return_value=AT),patch.object(app,'now',return_value=AT.isoformat()),patch.object(app,'execute',side_effect=AssertionError('Manual controls cannot call model')),patch.object(app,'run_calendar',side_effect=AssertionError('No Calendar')),patch.object(app,'refresh_chat_history',side_effect=AssertionError('No source scan')),patch.object(app,'sync_work',side_effect=AssertionError('No acquisition'))]
  for p in self.patches:p.start()
  app.init_store()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def save(self,kind,**value):return app.manual_commit(kind,{'request_id':uuid.uuid4().hex,**value})
 def add(self,title):
  self.save('task',action='add',title=title);return app.state()['last_manual_task']
 def test_title_only_creation_repeat_after_reload_and_conflicting_retry(self):
  rid=uuid.uuid4().hex;data={'request_id':rid,'action':'add','title':'Prepare release brief'};app.manual_commit('task',data);tid=app.state()['last_manual_task'];app.init_store();r=app.manual_commit('task',data)
  self.assertTrue(r['cached']);self.assertEqual(list(app.state()['tasks']),[tid]);self.assertEqual(app.state()['tasks'][tid]['first_action'],'')
  with self.assertRaises(ValueError):app.manual_commit('task',{**data,'title':'Different content'})
  self.assertEqual(len(app.state()['tasks']),1)
 def test_pending_order_survives_priority_advice_new_source_and_reload_without_focus_change(self):
  a,b,c=[self.add(t) for t in ['Current work','Second work','Third work']]
  app.change_state(lambda s:(change_task(s,{'action':'start','task_id':a},AT),s.update(today_choice={'date':AT.date().isoformat(),'task_id':a},today_priority={'date':AT.date().isoformat(),'task_id':a})))
  focus=copy.deepcopy(app.state()['focus']);self.save('task-order',order=[c,b,a]);app.init_store();s=app.state();self.assertEqual(workday_view(s,AT)['pending_today'],[c,b,a]);self.assertEqual(s['focus'],focus)
  conv.local_action(s,'task.advise',{'target':{**conv.selector(),'date':'today'},'reason':None},AT,{})
  s['tasks'][a].update(urgency='high',due_date=AT.date().isoformat());change_task(s,{'action':'add','title':'New source work','urgent':True},AT)
  self.assertEqual(workday_view(s,AT)['pending_today'][:3],[c,b,a]);self.assertEqual(s['focus'],focus);self.assertEqual(workday_view(s,AT)['current'],a)
 def test_move_fallback_uses_same_manual_order_and_does_not_select(self):
  a,b=[self.add(t) for t in ['Keep focused','Move this']];app.change_state(lambda s:change_task(s,{'action':'start','task_id':a},AT));focus=copy.deepcopy(app.state()['focus'])
  self.save('task',action='move',task_id=b,direction='up');s=app.state();self.assertEqual(workday_view(s,AT)['pending_today'],[b,a]);self.assertEqual(s['focus'],focus);self.assertEqual(workday_view(s,AT)['current'],a)
 def test_invalid_or_stale_drag_is_atomic(self):
  a,b=[self.add(t) for t in ['One item','Second item']];before=app.state()
  for order in [[a,a],[a],[a,b,'missing']]:
   with self.assertRaises(ValueError):self.save('task-order',order=order)
   self.assertEqual(app.state(),before)
 def test_project_name_create_inherit_rename_archive_shared_undo(self):
  r=self.save('project-create',name='Field guide',text='Keep instructions');pid=r['project_id'];self.save('task',action='add',title='Project action',project_id=pid);tid=app.state()['last_manual_task'];p=app.state()['projects'][pid]
  self.save('project',project_id=pid,name='Field guide revised',revision=p['updated_at']);s=app.state();self.assertEqual(s['projects'][pid]['instructions'],'Keep instructions');self.assertEqual(s['tasks'][tid]['project_id'],pid);self.assertEqual(s['tasks'][tid]['project'],'Field guide revised');before=copy.deepcopy(s['tasks'])
  r=self.save('project-archive',project_id=pid,revision=s['projects'][pid]['updated_at']);s=app.state();self.assertTrue(s['projects'][pid]['deleted_at']);self.assertEqual(s['tasks'],before);app.init_store();self.assertEqual(app.work_payload(app.state())['project_undo']['turn_id'],r['undo_group'])
  conv.undo(app,r['undo_group']);s=app.state();self.assertNotIn('deleted_at',s['projects'][pid]);self.assertEqual(s['projects'][pid]['instructions'],'Keep instructions');self.assertEqual(s['tasks'],before)
 def test_archive_retry_after_undo_does_not_rearchive(self):
  p=self.save('project-create',name='Retry project')['project_id'];data={'project_id':p,'revision':app.state()['projects'][p]['updated_at'],'request_id':uuid.uuid4().hex};r=app.manual_commit('project-archive',data);conv.undo(app,r['undo_group']);again=app.manual_commit('project-archive',data);self.assertTrue(again['cached']);self.assertNotIn('deleted_at',app.state()['projects'][p])
 def test_archived_project_cannot_receive_task_and_stale_rename_retains_data(self):
  p=self.save('project-create',name='Protected',text='Original instructions')['project_id'];before=app.state()
  with self.assertRaises(ValueError):self.save('project',project_id=p,name='Changed',revision='stale')
  self.assertEqual(app.state(),before);self.save('project-archive',project_id=p,revision=before['projects'][p]['updated_at']);before=app.state()
  with self.assertRaises(ValueError):self.save('task',action='add',title='Do not add',project_id=p)
  self.assertEqual(app.state(),before)
 def test_manual_controls_leave_notes_discovery_calendar_and_existing_activity_records_intact(self):
  app.change_state(lambda s:s.update(captures=[{'id':'n','text':'Keep note'}],day_recommendation={'id':'plan','date':AT.date().isoformat(),'priorities':[]},calendar_adds={'keep':{}},accepted_suggestions={'keep':{'task_id':'unchanged'}}))
  before=app.state();self.save('project-create',name='Only a project');after=app.state()
  for key in ['captures','day_recommendation','calendar_adds','accepted_suggestions','work_changes']:self.assertEqual(before.get(key),after.get(key))

 def test_priority_toggle_preserves_order_focus_and_persists(self):
  a,b=[self.add(t) for t in ['Keep timer running','Set priority here']];app.change_state(lambda s:change_task(s,{'action':'start','task_id':a},AT));before=app.state();order=workday_view(before,AT)['pending_today'];focus=copy.deepcopy(before['focus'])
  self.save('task',action='set_priority',task_id=b,urgent=True);app.init_store();s=app.state();self.assertEqual(s['tasks'][b]['urgency'],'high');self.assertEqual(workday_view(s,AT)['pending_today'],order);self.assertEqual(s['focus'],focus)
  self.save('task',action='set_priority',task_id=b,urgent=False);s=app.state();self.assertEqual(s['tasks'][b]['urgency'],'normal');self.assertEqual(s['focus'],focus);self.assertEqual(workday_view(s,AT)['pending_today'],order)
 def test_menu_destinations_and_delete_use_existing_services_without_affecting_other_focus(self):
  a,b,c,d=[self.add(t) for t in ['Running item','Tomorrow item','Backlog item','Delete item']];app.change_state(lambda s:change_task(s,{'action':'start','task_id':a},AT));focus=copy.deepcopy(app.state()['focus'])
  self.save('task',action='reschedule',task_id=b,when=(AT+__import__('datetime').timedelta(days=1)).date().isoformat());self.save('task',action='defer',task_id=c,until='backlog');self.save('task',action='delete',task_id=d);s=app.state();self.assertIn(b,workday_view(s,AT)['tomorrow']);self.assertIn(c,workday_view(s,AT)['backlog']);self.assertEqual(s['tasks'][d]['status'],'deleted');self.assertEqual(s['focus'],focus)
  undo=app.work_payload(s)['deletion_undo'];self.save('task',action='undo_delete',**undo);s=app.state();self.assertEqual(s['tasks'][d]['status'],'pending');self.assertEqual(s['focus'],focus)

 def test_stable_project_reassignment_and_personal_persist_without_context_loss(self):
  a=self.save('project-create',name='Alpha')['project_id'];b=self.save('project-create',name='Beta')['project_id']
  self.save('task',action='add',title='Keep supporting context',project_id=a);tid=app.state()['last_manual_task']
  app.change_state(lambda s:s['tasks'][tid].update(first_action='Existing source step',context='Original evidence'))
  self.save('task',action='edit',task_id=tid,title='Reassigned task',project_id=b);app.init_store();t=app.state()['tasks'][tid]
  self.assertEqual((t['project_id'],t['project']), (b,'Beta'));self.assertEqual(t['first_action'],'Existing source step');self.assertEqual(t['context'],'Original evidence')
  self.save('task',action='edit',task_id=tid,title=t['title'],project_id='');app.init_store();t=app.state()['tasks'][tid];self.assertNotIn('project_id',t);self.assertEqual(t['project'],'Personal');self.assertEqual(t['first_action'],'Existing source step')
 def test_unrelated_edit_preserves_legacy_archived_and_unavailable_links(self):
  pid=self.save('project-create',name='Archived association')['project_id'];tid=self.add('Keep associated work')
  self.save('project-archive',project_id=pid,revision=app.state()['projects'][pid]['updated_at'])
  for association in [{'project':'Legacy label'},{'project':'Archived association','project_id':pid},{'project':'Unavailable','project_id':'missing'}]:
   def setup(s):
    t=s['tasks'][tid];t.pop('project_id',None);t.update(**association,first_action='Saved step',context='Evidence to retain')
   app.change_state(setup);self.save('task',action='edit',task_id=tid,title='Title changed only');app.init_store();t=app.state()['tasks'][tid]
   for k,v in association.items():self.assertEqual(t[k],v)
   self.assertEqual(t['first_action'],'Saved step');self.assertEqual(t['context'],'Evidence to retain')
  for invalid in [pid,'unknown-project']:
   before=app.state()
   with self.assertRaises(ValueError):self.save('task',action='edit',task_id=tid,title='Must remain unchanged',project_id=invalid)
   self.assertEqual(app.state(),before)

 def test_focus_duration_is_independent_from_estimate_persists_and_resumes(self):
  tid=self.add('Read supporting material');app.change_state(lambda s:s['tasks'][tid].update(minutes=75));self.save('task',action='start',task_id=tid,duration_minutes=40)
  first=copy.deepcopy(app.state()['focus']);self.assertEqual(first['duration_minutes'],40);self.assertEqual(app.state()['tasks'][tid]['minutes'],75)
  app.change_state(lambda s:s['tasks'][tid].update(minutes=35));app.init_store();s=app.state();self.assertEqual(s['focus'],first);self.assertEqual(workday_view(s,AT)['focus_duration_minutes'],40)
  self.save('task',action='start',task_id=tid,duration_minutes=90);self.assertEqual(app.state()['focus'],first)
  self.save('task',action='pause',task_id=tid);self.save('task',action='start',task_id=tid);self.assertEqual(app.state()['focus']['duration_minutes'],40);self.assertEqual(app.state()['tasks'][tid]['minutes'],35)
 def test_invalid_focus_durations_are_atomic_and_do_not_touch_existing_records(self):
  tid=self.add('Choose a focus timer')
  for value in [0,-1,1441,True,'35',1.5,None]:
   before=app.state()
   with self.assertRaises(ValueError):self.save('task',action='start',task_id=tid,duration_minutes=value)
   self.assertEqual(app.state(),before)
 def test_legacy_focus_readback_and_unrelated_changes_preserve_the_session(self):
  tid,other=[self.add(x) for x in ['Existing running timer','Mark this item']]
  legacy={'task_id':tid,'started_at':AT.isoformat(),'elapsed_seconds':120}
  app.change_state(lambda s:(s['tasks'][tid].update(minutes=35),s.update(focus=copy.deepcopy(legacy))))
  self.assertEqual(workday_view(app.state(),AT)['focus_duration_minutes'],35);self.assertEqual(app.state()['focus'],legacy)
  self.save('task',action='set_priority',task_id=other,urgent=True);self.save('task',action='edit',task_id=tid,title='Renamed existing timer');app.init_store();self.assertEqual(app.state()['focus'],legacy)
  self.assertEqual(workday_view(app.state(),AT)['focus_duration_minutes'],35)

 def test_global_unfinished_order_spans_buckets_waiting_and_preserves_hidden_tail(self):
  ids=[self.add('Independent item '+str(i)) for i in range(14)]
  self.save('task',action='reschedule',task_id=ids[1],when=(AT+__import__('datetime').timedelta(days=1)).date().isoformat());self.save('task',action='defer',task_id=ids[2],until='backlog')
  app.change_state(lambda s:s['tasks'][ids[3]].update(status='waiting'))
  before=copy.deepcopy(app.state()['tasks']);order=[ids[9],*ids[:9],*ids[10:]]
  self.save('task-order',order=order,scope='all');app.init_store();s=app.state();self.assertEqual(workday_view(s,AT)['all_open'],order);self.assertEqual(s['tasks'],before)
  self.save('task',action='set_priority',task_id=ids[3],urgent=True);self.assertEqual(app.state()['tasks'][ids[3]]['status'],'waiting');self.assertEqual(workday_view(app.state(),AT)['all_open'],order)
 def test_working_today_requires_assignment_not_deadline_selection_or_focus(self):
  a,b,c,d=[self.add(t) for t in ['Assigned today','Assigned tomorrow','Assigned backlog','Due date only']]
  self.save('task',action='reschedule',task_id=b,when=(AT+__import__('datetime').timedelta(days=1)).date().isoformat());self.save('task',action='defer',task_id=c,until='backlog')
  def source(s):
   s['tasks'][d].update(reason='Source action',due_date=AT.date().isoformat());s['tasks'][d].pop('scheduled_date',None);s['tasks'][d]['evidence']['kind']='gmail';s['work_changes']=[r for r in s['work_changes'] if r.get('task_id')!=d]
   s.update(today_choice={'date':AT.date().isoformat(),'task_id':d},focus={'task_id':d,'started_at':AT.isoformat(),'elapsed_seconds':0,'duration_minutes':25})
  app.change_state(source);s=app.state();view=workday_view(s,AT);self.assertEqual(view['working_today'],[a]);self.assertEqual(view['current'],d);self.assertEqual(set(view['all_open']),{a,b,c,d})
  before=copy.deepcopy(s);workday_view(s,AT);self.assertEqual(s,before)
 def test_new_global_order_is_atomic_keeps_running_focus_and_rejects_stale_lists(self):
  a,b,c=[self.add(t) for t in ['Keep current session','Future work','Waiting work']];self.save('task',action='start',task_id=a,duration_minutes=35);self.save('task',action='reschedule',task_id=b,when=(AT+__import__('datetime').timedelta(days=1)).date().isoformat());app.change_state(lambda s:s['tasks'][c].update(status='waiting'))
  focus=copy.deepcopy(app.state()['focus']);before=app.state()
  with self.assertRaises(ValueError):self.save('task-order',order=[a,c],scope='all')
  self.assertEqual(app.state(),before);self.save('task-order',order=[b,c,a],scope='all');app.init_store();self.assertEqual(app.state()['focus'],focus);self.assertEqual(workday_view(app.state(),AT)['current'],a)
 def test_waiting_task_menu_moves_preserve_waiting_status(self):
  tid=self.add('Waiting for a response');app.change_state(lambda s:s['tasks'][tid].update(status='waiting'))
  self.save('task',action='reschedule',task_id=tid,when=(AT+__import__('datetime').timedelta(days=1)).date().isoformat());self.assertEqual(app.state()['tasks'][tid]['status'],'waiting');self.assertIn(tid,workday_view(app.state(),AT)['tomorrow'])
  self.save('task',action='defer',task_id=tid,until='backlog');self.assertEqual(app.state()['tasks'][tid]['status'],'waiting');self.assertTrue(app.state()['tasks'][tid]['backlog'])

 def test_priority_never_ranks_global_preview_and_explicit_today_return_is_read_only(self):
  a,b,c=[self.add(t) for t in ['Stored first','Stored second','Stored third']]
  app.change_state(lambda s:(s['tasks'][b].update(urgency='high'),s['tasks'][c].update(due_date='2020-01-01')))
  self.assertEqual(workday_view(app.state(),AT)['all_open'],[a,b,c]);self.save('task',action='set_priority',task_id=a,urgent=True);self.assertEqual(workday_view(app.state(),AT)['all_open'],[a,b,c])
  self.save('task',action='reschedule',task_id=a,when=(AT+__import__('datetime').timedelta(days=1)).date().isoformat());self.save('task',action='restore',task_id=a);before=app.state();self.assertIn(a,workday_view(before,AT)['working_today']);self.assertEqual(app.state(),before)
