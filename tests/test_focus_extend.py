"""Focus extensions use disposable sessions, clocks and SQLite, never live focus."""
import copy,json,tempfile,unittest,uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import dashboard as app
from planning import IST
from workday import change_task,focus_seconds,focus_duration_seconds,focus_identity,workday_view,pause_for_switch
AT=datetime(2026,12,4,10,tzinfo=IST)

class FocusExtend(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.clock=AT
        self.patches=[patch.object(app,'DATA',Path(self.temp.name)),patch.object(app,'current_time',side_effect=lambda:self.clock),patch.object(app,'execute',side_effect=AssertionError('No model or sources'))]
        for p in self.patches:p.start()
        app.init_store();app.manual_commit('task',{'action':'add','title':'Isolated focus work'});self.ident=app.state()['last_manual_task']
        app.manual_commit('task',{'action':'start','task_id':self.ident,'duration_minutes':25})
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()
    def extension(self,minutes=5,request=None,session=None):
        return {'action':'extend','task_id':self.ident,'session_id':session or app.work_payload(app.state())['day']['focus_session_id'],'additional_minutes':minutes,'request_id':request or uuid.uuid4().hex}
    def test_running_preserves_identity_start_accumulated_task_and_remaining_delta(self):
        self.clock+=timedelta(minutes=7);s=app.state();before=copy.deepcopy(s['focus']);task=copy.deepcopy(s['tasks'][self.ident]);elapsed=focus_seconds(before,self.clock)
        out=app.manual_commit('task',self.extension());f=app.state()['focus']
        for k,v in before.items():
            if k!='duration_minutes':self.assertEqual(f[k],v)
        self.assertEqual(focus_seconds(f,self.clock),elapsed);self.assertEqual(focus_duration_seconds(app.state(),self.ident,f)-elapsed,23*60)
        self.assertEqual(app.state()['tasks'][self.ident],task);self.assertEqual(out['work']['day']['focus_duration_seconds'],1800)
        self.clock+=timedelta(seconds=30);self.assertEqual(app.work_payload(app.state())['day']['focus_seconds'],elapsed+30)
    def test_paused_stays_paused_and_resume_keeps_extended_total_and_session(self):
        self.clock+=timedelta(minutes=4);app.manual_commit('task',{'action':'pause','task_id':self.ident});before=copy.deepcopy(app.state()['focus'])
        self.clock+=timedelta(hours=1);app.manual_commit('task',self.extension(10));f=app.state()['focus']
        self.assertIsNone(f['started_at']);self.assertEqual(f['elapsed_seconds'],240);self.assertEqual(f['session_id'],before['session_id'])
        app.init_store();self.assertEqual(app.state()['focus'],f)
        app.manual_commit('task',{'action':'start','task_id':self.ident});resumed=app.state()['focus'];self.assertEqual(resumed['session_id'],f['session_id']);self.assertEqual(focus_duration_seconds(app.state(),self.ident,resumed),2100)
    def test_expired_session_gets_full_added_minutes_and_never_loses_elapsed(self):
        self.clock+=timedelta(minutes=31,seconds=12,microseconds=200000);before=copy.deepcopy(app.state()['focus'])
        elapsed=focus_seconds(before,self.clock);app.manual_commit('task',self.extension(5));f=app.state()['focus']
        self.assertAlmostEqual(focus_duration_seconds(app.state(),self.ident,f)-elapsed,300)
        self.assertEqual(f['elapsed_seconds'],before['elapsed_seconds']);self.assertEqual(f['started_at'],before['started_at'])
    def test_retry_reload_and_concurrent_processing_extend_once(self):
        data=self.extension(8);before=copy.deepcopy(app.state()['focus'])
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(lambda _:app.manual_commit('task',data),range(4)))
        self.assertEqual(sum(r.get('cached',False) for r in results),3);self.assertEqual(app.state()['focus']['duration_seconds'],1980)
        app.init_store();self.assertTrue(app.manual_commit('task',data)['cached']);self.assertEqual(app.state()['focus']['duration_seconds'],1980)
        with self.assertRaisesRegex(ValueError,'different input'):app.manual_commit('task',{**data,'additional_minutes':9})
        app.manual_commit('task',{'action':'complete','task_id':self.ident});app.manual_commit('task',{'action':'restore','task_id':self.ident});app.manual_commit('task',{'action':'start','task_id':self.ident})
        replacement=copy.deepcopy(app.state()['focus']);self.assertNotEqual(replacement['session_id'],before['session_id']);self.assertTrue(app.manual_commit('task',data)['cached']);self.assertEqual(app.state()['focus'],replacement)
    def test_invalid_stale_missing_and_fractional_requests_are_atomic(self):
        data=self.extension();before=app.state()
        cases=[{**data,'session_id':'different-session'},{k:v for k,v in data.items() if k!='request_id'}]
        cases += [{**data,'additional_minutes':n} for n in [0,-1,1.5,True,'5',1441,None]]
        for value in cases:
            with self.assertRaises(ValueError):app.manual_commit('task',value)
            self.assertEqual(app.state(),before)
    def test_legacy_running_read_is_unchanged_and_extension_snapshots_old_estimate(self):
        legacy={'task_id':self.ident,'started_at':AT.isoformat(),'elapsed_seconds':90}
        app.change_state(lambda s:s.update(focus=copy.deepcopy(legacy)))
        s=app.state();sid=workday_view(s,AT)['focus_session_id'];app.init_store();self.assertEqual(app.state()['focus'],legacy)
        self.clock+=timedelta(seconds=10);app.manual_commit('task',self.extension(5,session=sid));f=app.state()['focus']
        self.assertEqual(f['session_id'],sid);self.assertEqual(f['started_at'],legacy['started_at']);self.assertEqual(f['elapsed_seconds'],90);self.assertEqual(f['duration_seconds'],1800)
        app.change_state(lambda s:s['tasks'][self.ident].update(minutes=60));self.assertEqual(app.work_payload(app.state())['day']['focus_duration_seconds'],1800)
    def test_legacy_paused_map_extends_without_switching_focus(self):
        legacy={'id':'saved-focus-id','task_id':self.ident,'started_at':None,'elapsed_seconds':500,'duration_minutes':20}
        app.change_state(lambda s:(s.pop('focus'),s.update(paused_focus={self.ident:copy.deepcopy(legacy)})))
        before=app.state();sid=app.work_payload(before)['day']['focus_session_id'];self.assertEqual(sid,'saved-focus-id')
        app.manual_commit('task',self.extension(10));s=app.state();self.assertNotIn('focus',s);f=s['paused_focus'][self.ident]
        self.assertEqual(f['id'],'saved-focus-id');self.assertIsNone(f['started_at']);self.assertEqual(f['elapsed_seconds'],500);self.assertEqual(f['duration_seconds'],1800)
    def test_legacy_identity_survives_pause_switch_and_resume(self):
        legacy={'task_id':self.ident,'started_at':AT.isoformat(),'elapsed_seconds':0,'duration_minutes':25};app.change_state(lambda s:s.update(focus=legacy));sid=focus_identity(legacy)
        self.clock+=timedelta(minutes=1);app.change_state(lambda s:pause_for_switch(s,self.clock));self.assertEqual(focus_identity(app.state()['paused_focus'][self.ident]),sid)
        app.manual_commit('task',self.extension());app.manual_commit('task',{'action':'start','task_id':self.ident});self.assertEqual(focus_identity(app.state()['focus']),sid)
    def test_extension_past_original_24_hour_limit_can_pause_and_resume(self):
        app.change_state(lambda s:s['focus'].update(duration_minutes=1440));app.manual_commit('task',self.extension(60));self.assertEqual(app.work_payload(app.state())['day']['focus_duration_seconds'],1500*60)
        app.manual_commit('task',{'action':'pause','task_id':self.ident});app.manual_commit('task',{'action':'start','task_id':self.ident});self.assertEqual(app.work_payload(app.state())['day']['focus_duration_seconds'],1500*60)
