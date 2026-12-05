"""Current-source gates and context invalidation; no live services or user data."""
import copy,sys,unittest
from pathlib import Path
from datetime import timedelta
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from chat_history import apply_snapshot
from source_eligibility import chat_source_status,eligible_chat
from test_chat_history import snapshot,ID,AT
from discovery import raw_candidates,cache_key,inputs
from understanding import extraction_input

class SourceEligibility(unittest.TestCase):
 def seed(self):
  s={};p=snapshot();p['request_id']='first';apply_snapshot(s,p,AT);return s
 def test_history_not_read_in_current_scan_is_cached_not_deleted(self):
  s=self.seed();p=snapshot();other='56ead2b5-a240-5362-a56c-6c96a515e49e';p['request_id']='second';p['conversations'][0].update(id=other,url='https://chatgpt.com/c/'+other);apply_snapshot(s,p,AT+timedelta(minutes=1))
  self.assertEqual(chat_source_status(s,s['automatic_chats'][ID])[0],'cached_unverified');self.assertEqual(len(s['automatic_chats']),2)
  self.assertFalse(any(r.get('chat_id')==ID for r in raw_candidates(s).values()));self.assertNotEqual(s['automatic_chats'][ID]['availability']['status'],'confirmed_deleted')
 def test_content_hash_match_does_not_bypass_failed_availability_check(self):
  s=self.seed();old=copy.deepcopy(s['automatic_chats'][ID]);s['context_extractions']={ID:{'fingerprint':old['fingerprint'],'version':6}}
  apply_snapshot(s,{'request_id':'failed','error':'Fixture read failure'},AT+timedelta(minutes=1))
  self.assertFalse(eligible_chat(s,s['automatic_chats'][ID]));self.assertFalse(raw_candidates(s));self.assertFalse(extraction_input(s));self.assertEqual(s['automatic_chats'][ID]['excerpts'],old['excerpts'])
 def test_live_unchanged_read_is_eligible_and_cached_extraction_reused(self):
  s=self.seed();s['context_extractions']={ID:{'fingerprint':s['automatic_chats'][ID]['fingerprint'],'version':6}}
  p=snapshot();p['request_id']='second';apply_snapshot(s,p,AT+timedelta(minutes=1))
  self.assertTrue(eligible_chat(s,s['automatic_chats'][ID]));self.assertEqual(s['chat_history_sync']['read_result'],'unchanged');self.assertFalse(extraction_input(s));self.assertTrue(raw_candidates(s))
 def test_latest_boundary_missing_is_not_a_current_success(self):
  s=self.seed();previous=s['chat_history_sync']['last_successful_check'];p=snapshot();p['request_id']='old-window';p['conversations'][0].pop('capture_audit');apply_snapshot(s,p,AT+timedelta(minutes=1))
  self.assertFalse(eligible_chat(s,s['automatic_chats'][ID]));self.assertEqual(s['chat_history_sync']['last_successful_check'],previous);self.assertEqual(s['chat_history_sync']['read_result'],'partial')
 def test_explicit_unavailability_does_not_delete_independent_tasks(self):
  for status,evidence,expected in [('confirmed_deleted','Conversation not found','explicitly_unavailable'),('confirmed_deleted','This conversation has been deleted.','confirmed_deleted')]:
   s=self.seed();s['tasks']={'independent':{'id':'independent','status':'pending','title':'User task'}};before=copy.deepcopy(s['tasks'])
   apply_snapshot(s,{'request_id':'gone','error':'Source unavailable','read_errors':[{'id':ID,'availability':status,'evidence':evidence}]},AT+timedelta(minutes=1))
   self.assertEqual(chat_source_status(s,s['automatic_chats'][ID])[0],expected);self.assertFalse(raw_candidates(s));self.assertEqual(s['tasks'],before);self.assertTrue(s['automatic_chats'][ID]['excerpts'])
 def test_changed_context_invalidates_identity_cache_even_with_same_action_quote(self):
  s=self.seed();before=cache_key(s);p=snapshot();p['request_id']='new-context';p['conversations'][0]['messages'].append({'id':'new','role':'user','text':'We are now troubleshooting Junction; those examples are QA feedback.'});apply_snapshot(s,p,AT+timedelta(minutes=1))
  self.assertNotEqual(cache_key(s),before)
 def test_later_rendered_copy_does_not_silently_revive_confirmed_deleted_source(self):
  s=self.seed();apply_snapshot(s,{'request_id':'gone','error':'deleted','read_errors':[{'id':ID,'availability':'confirmed_deleted','evidence':'This conversation has been deleted.'}]},AT+timedelta(minutes=1))
  p=snapshot();p['request_id']='later-copy';apply_snapshot(s,p,AT+timedelta(minutes=2))
  self.assertEqual(chat_source_status(s,s['automatic_chats'][ID])[0],'confirmed_deleted');self.assertFalse(raw_candidates(s));self.assertEqual(len(s['chat_read_attempts']),3)
 def test_current_source_coverage_invalidates_preparation_without_reextracting_unchanged_messages(self):
  import dashboard as app
  s=self.seed();s['context_extractions']={ID:{'fingerprint':s['automatic_chats'][ID]['fingerprint'],'version':6}};s['prepared_context']={'completed_at':AT.isoformat()};s['prepared_plan']={'source_snapshot':{'chat_read_request_id':'older'}}
  stale=app.stale_sources(s,AT)
  self.assertTrue(stale['source_coverage']);self.assertFalse(stale['extraction'])
