"""The user's actual phrasing, stable project entities, and source evidence boundaries."""
import copy,json,tempfile,unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import dashboard as app
from planning import IST
from router import classify,interpreted_route
from projects import create_project,update_project,reconcile_project_context
from workday import change_task
from chat_history import apply_snapshot
from understanding import store_extractions
AT=datetime(2026,11,27,13,0,tzinfo=IST)
ID='d0f165d3-638d-5ce3-9146-9f187a3aa16a'

class RealPhrasingTests(unittest.TestCase):
 def test_exact_calendar_and_normal_range_paraphrases(self):
  for text in ['Block my calendar between 4 to 5 pm for fieldnotes review','Reserve time today from 4 pm until 5 pm for fieldnotes review','Book my calendar between 4 and 5 pm for fieldnotes review']:
   route=classify({},text,AT)
   self.assertEqual((route['operation'],route['system'],route['item']),('create','google_calendar','fieldnotes review'))
   self.assertEqual(route['when'],'2026-11-27T16:00:00+05:30');self.assertEqual(route['end'],'2026-11-27T17:00:00+05:30')
  self.assertEqual(classify({},'Block my calendar between 4 to 5 for fieldnotes review',AT)['operation'],'clarify')
 def test_exact_delete_uses_task_id_and_preserves_calendar(self):
  s={};change_task(s,{'action':'add','title':'fieldnotes review'},AT);ident=s['last_manual_task']
  s['task_bookings']={ident:{'event_id':'real-event'}};before=copy.deepcopy(s['task_bookings'])
  route=classify(s,'Delete the task fieldnotes review',AT)
  self.assertEqual(route['item'],ident)
  change_task(s,route['task'],AT)
  self.assertEqual(s['tasks'][ident]['status'],'deleted');self.assertEqual(before,s['task_bookings'])
  undo=s['task_deletion_undo'];change_task(s,{'action':'undo_delete','task_id':ident,'at':undo['at']},AT)
  self.assertEqual(s['tasks'][ident]['status'],'pending')
 def test_duplicate_targets_and_unclear_pronouns_never_plan(self):
  s={}
  for _ in range(2):change_task(s,{'action':'add','title':'fieldnotes review'},AT)
  for text in ['Delete the task fieldnotes review','Move it to 4']:
   self.assertEqual(classify(s,text,AT)['operation'],'clarify')

class StructuredInterpretationTests(unittest.TestCase):
 def test_explicit_calendar_target_cannot_fall_through_to_task_add(self):
  request='Add a Google Calendar schedule for fieldnotes review'
  self.assertEqual(classify({},request,AT)['operation'],'clarify')
  result=interpreted_route({}, {'operation':'add','system':'tasks','item':'fieldnotes review'},AT,request)
  self.assertEqual(result['operation'],'clarify');self.assertIn('Google Calendar',result['question'])
  self.assertEqual(classify({},'Add a task to review my calendar',AT)['system'],'tasks')
 def test_structured_fields_resolve_item_without_executing_generated_prose(self):
  s={};change_task(s,{'action':'add','title':'fieldnotes review'},AT)
  result=interpreted_route(s,{'operation':'delete','system':'tasks','item':'fieldnotes review','canonical_command':'irrelevant prose','question':''},AT)
  self.assertEqual(result['item'],s['last_manual_task']);self.assertEqual(result['operation'],'delete')
 def test_calendar_interpretation_canonical_text_cannot_change_target_system(self):
  result=interpreted_route({}, {'operation':'create','system':'google_calendar','item':'fieldnotes review','canonical_command':'Add fieldnotes review'},AT,'Add a Google Calendar schedule for fieldnotes review')
  self.assertEqual(result['operation'],'clarify');self.assertIn('Google Calendar',result['question'])

class ProjectIdentityTests(unittest.TestCase):
 def test_entities_are_manually_created_duplicate_safe_and_renamable(self):
  s={'tasks':{'mail':{'project':'Auto cluster','status':'pending','evidence':{'kind':'gmail','id':'m','title':'Random update','at':AT.isoformat()}}}}
  self.assertEqual(classify(s,'Add a project called fieldnotes',AT)['operation'],'create_project')
  project,created=create_project(s,'fieldnotes',AT);self.assertTrue(created)
  second,created=create_project(s,' Fieldnotes ',AT);self.assertFalse(created);self.assertEqual(second['id'],project['id'])
  self.assertEqual(len(s['projects']),1);self.assertNotIn('Auto cluster',[p['name'] for p in s['projects'].values()])
  change_task(s,{'action':'add','title':'Review research','project':'Fieldnotes'},AT);task=s['tasks'][s['last_manual_task']]
  ident=project['id'];update_project(s,ident,'Fieldnotes research','Use original sources.',project['updated_at'],AT+timedelta(seconds=1))
  self.assertEqual(task['project_id'],ident);self.assertEqual(task['project'],'Fieldnotes research')
  self.assertEqual(json.loads(json.dumps(s))['projects'][ident]['instructions'],'Use original sources.')
 def test_source_title_is_strong_but_body_mention_needs_review(self):
  s={};p,_=create_project(s,'fieldnotes',AT)
  def task(ident,title,quote):return {'status':'pending','project':'Other','evidence':{'kind':'gmail','id':ident,'title':title,'quote':quote,'at':AT.isoformat()}}
  s['tasks']={'strong':task('s','Fieldnotes research update','The brief is ready.'),'uncertain':task('u','Meeting notes','We also discussed Fieldnotes.')}
  reconcile_project_context(s)
  self.assertEqual(s['tasks']['strong']['project_id'],p['id'])
  self.assertNotIn('project_id',s['tasks']['uncertain']);self.assertIn('gmail:u',s['project_match_suggestions'])

class RefreshSeparationTests(unittest.TestCase):
 def test_source_read_does_not_replace_saved_plan_during_running_planning_job(self):
  with tempfile.TemporaryDirectory() as directory,patch.object(app,'DATA',Path(directory)):
   app.init_store();old={'date':AT.date().isoformat(),'id':'previous','priorities':[]}
   app.change_state(lambda s:s.update(day_recommendation=old))
   app.save_job({'id':'active','kind':'routed','status':'running','route':{'operation':'refresh_plan'}})
   app.change_state(lambda s:app.refresh_saved_day_plan(s,AT,from_source=True))
   self.assertEqual(app.state()['day_recommendation'],old)

class ContextEvidenceTests(unittest.TestCase):
 def test_project_chat_read_preserves_url_and_independent_clocks(self):
  s={};url='https://chatgpt.com/g/g-p-fieldnotes/c/'+ID
  apply_snapshot(s,{'conversations':[{'id':ID,'url':url,'title':'Fieldnotes','messages':[{'id':'m','role':'user','text':"Let's test Carbon for Fieldnotes."}]}]},AT)
  r=s['automatic_chats'][ID];self.assertEqual(r['url'],url);self.assertIsNone(r['source_updated_at']);self.assertEqual(r['observed_at'],AT.isoformat())
  good={'title':'Test Carbon research','first_action':'Run the research prompt.','kind':'commitment','message_id':'m','quote':"Let's test Carbon for Fieldnotes.",'why':'No result is shown.'}
  store_extractions(s,{'conversations':[{'id':ID,'items':[good,{**good,'title':'Invented','quote':'Not in source'}],'omission':''}]},AT)
  self.assertEqual(len(s['context_extractions'][ID]['items']),1)
 def test_busy_window_date_reply_keeps_target_and_duration(self):
  with tempfile.TemporaryDirectory() as directory,patch.object(app,'DATA',Path(directory)),patch.object(app,'current_time',return_value=AT),patch.object(app.threading,'Thread'):
   app.init_store();action=classify({},'Block my calendar between 4 to 5 pm for fieldnotes review',AT)
   app.change_state(lambda s:s.update(pending_clarification={'action':action,'at':AT.isoformat()}))
   _,result=app.route_result('Tomorrow','date-followup-12345678901')
   resolved=app.get_job(result['job']['id'])['resolved_action']
   self.assertEqual(resolved['item'],'fieldnotes review');self.assertEqual(resolved['when'],'2026-11-28T16:00:00+05:30');self.assertEqual(resolved['end'],'2026-11-28T17:00:00+05:30')

class VirtualizedHistoryTests(unittest.TestCase):
 def test_shifted_fallback_positions_keep_identity_and_older_messages(self):
  s={}
  def read(messages,at):apply_snapshot(s,{'conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'title':'Research','messages':messages}]},at)
  read([{'id':'rendered-turn-0','role':'user','text':"Let's research the audience."},{'id':'rendered-turn-1','role':'assistant','text':'Here is the research prompt.'}],AT)
  old=s['automatic_chats'][ID]['excerpts'][0]
  read([{'id':'rendered-turn-0','role':'assistant','text':'Here is the research prompt.'},{'id':'rendered-turn-1','role':'user','text':'Audience Research.pdf. Check this report.'}],AT+timedelta(minutes=5))
  record=s['automatic_chats'][ID]
  self.assertEqual(len(record['excerpts']),3)
  self.assertEqual(record['excerpts'][0]['message_id'],old['message_id'])
  self.assertEqual(record['excerpts'][0]['captured_at'],AT.isoformat())
  self.assertEqual(len(record['last_read_message_ids']),2)
 def test_resolutions_need_a_real_later_user_quote(self):
  s={};apply_snapshot(s,{'conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'title':'Research','messages':[{'id':'m','role':'user','text':'Audience Research.pdf. Check this report.'}]}]},AT)
  prior={'title':'Run audience research','kind':'commitment','quote':"Let's research the audience.",'first_action':'Run the research prompt.'}
  answer={'conversations':[{'id':ID,'items':[],'omission':'Report received.','resolved':[{'title':prior['title'],'message_id':'m','quote':'Audience Research.pdf','state':'superseded','reason':'The requested output is now supplied.'}]}]}
  store_extractions(s,answer,AT,[{'id':ID,'previous_actions':[prior]}])
  self.assertEqual(s['context_extractions'][ID]['resolutions'][0]['state'],'superseded')

 def test_repeated_extraction_keeps_the_proposal_title_for_same_evidence(self):
  s={};apply_snapshot(s,{'conversations':[{'id':ID,'url':'https://chatgpt.com/c/'+ID,'title':'Research','messages':[{'id':'m','role':'user','text':'We need to choose our first audience.'}]}]},AT)
  first={'title':'Choose first audience','first_action':'Compare audience hypotheses.','kind':'commitment','message_id':'m','quote':'We need to choose our first audience.','why':'No choice is recorded.'}
  store_extractions(s,{'conversations':[{'id':ID,'items':[first],'omission':''}]},AT)
  store_extractions(s,{'conversations':[{'id':ID,'items':[{**first,'title':'Decide on audience'}],'omission':''}]},AT+timedelta(minutes=1))
  self.assertEqual(s['context_extractions'][ID]['items'][0]['title'],'Choose first audience')
