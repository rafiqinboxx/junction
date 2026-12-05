"""Source outcomes and bounded recovery, without live services or user data."""
import copy,json,os,sys,tempfile,threading,time,unittest,subprocess
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
from chat_history import Bridge,apply_snapshot,pair
from jarvis import run_traced
from test_chat_history import snapshot,AT,ID,ORIGIN

class RefreshRecovery(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.p=patch.object(app,'DATA',Path(self.tmp.name));self.p.start();app.init_store()
 def tearDown(self):self.p.stop();self.tmp.cleanup()
 def test_google_commits_while_chat_read_is_still_waiting(self):
  committed=threading.Event()
  def google(**kwargs):
   app.change_state(lambda s:s.update(independent_google_result='saved'));committed.set()
  def chat(*args,**kwargs):
   self.assertTrue(committed.wait(1));self.assertEqual(app.state()['independent_google_result'],'saved')
   app.change_state(lambda s:s.update(chat_history_sync={'issue':'Fixture unreadable Recents'}))
  job={'id':'parallel','status':'running','kind':'routed','timing':{'tools':[]},'refresh_deadline':time.time()+2}
  with patch.object(app,'refresh_chat_history',side_effect=chat),patch.object(app,'sync_work',side_effect=google):app.refresh_sources(job,{},'Plan my day')
  self.assertEqual(app.state()['chat_history_sync']['issue'],'Fixture unreadable Recents')
 def test_expired_bridge_never_ingests_late_result_and_retry_is_new(self):
  bridge=Bridge();old=bridge.request();old['expires']=time.time()-1
  self.assertIsNone(bridge.pending());self.assertFalse(bridge.finish(old['id'],lambda:self.fail('Late ingestion')))
  fresh=bridge.request();self.assertNotEqual(old['id'],fresh['id']);self.assertEqual(bridge.request()['id'],fresh['id'])
 def test_partial_messages_persist_without_claiming_complete_source_freshness(self):
  saved={};apply_snapshot(saved,snapshot(),AT);before=copy.deepcopy(saved);packet=snapshot(True)
  packet['read_errors']=[{'id':'unread','error':'Fixture message read timed out'}]
  apply_snapshot(saved,packet,AT.replace(minute=(AT.minute+1)%60))
  self.assertEqual(saved['chat_history_sync']['last_successful_check'],before['chat_history_sync']['last_successful_check'])
  self.assertEqual(saved['chat_history_sync']['read_result'],'partial');self.assertEqual(len(saved['automatic_chats'][ID]['excerpts']),3)
  self.assertEqual(saved['chat_read_attempts'][-1]['read_errors'],packet['read_errors'])
 def test_unchanged_success_advances_check_but_retains_failure_audit(self):
  saved={};apply_snapshot(saved,snapshot(),AT);fingerprint=saved['automatic_chats'][ID]['fingerprint']
  apply_snapshot(saved,{'error':'Fixture Recents unavailable','stages':[{'stage':'discovery'}]},AT)
  apply_snapshot(saved,snapshot(),AT)
  self.assertEqual(saved['automatic_chats'][ID]['fingerprint'],fingerprint);self.assertEqual(saved['chat_history_sync']['read_result'],'unchanged')
  self.assertFalse(saved['chat_history_sync']['issue']);self.assertEqual(saved['chat_read_attempts'][-2]['error'],'Fixture Recents unavailable')
 def test_chat_timeout_expires_request_without_destroying_snapshot(self):
  bridge=Bridge();pair(app.DATA,ORIGIN);app.change_state(lambda s:apply_snapshot(s,snapshot(),AT));old=app.state()['automatic_chats']
  with patch.object(app,'CHAT_BRIDGE',bridge):app.refresh_chat_history(timeout=.02)
  self.assertTrue(bridge.active['done'].is_set());self.assertEqual(app.state()['automatic_chats'],old)
  self.assertIn('in time',app.state()['chat_history_sync']['issue']);self.assertFalse(bridge.finish(bridge.active['id'],lambda:self.fail('Late ingest')))
 def test_runner_stops_bounded_wait_without_live_model_or_connector(self):
  with tempfile.TemporaryDirectory() as directory:
   began=time.monotonic()
   with self.assertRaises(subprocess.TimeoutExpired):run_traced([sys.executable,'-u','-c','import time;time.sleep(10)'],'',os.environ.copy(),Path(directory),timeout=.05)
   self.assertLess(time.monotonic()-began,1)
