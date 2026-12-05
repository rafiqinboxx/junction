import unittest
import datetime as dt
import tempfile
from pathlib import Path
from unittest.mock import patch
import dashboard as app
from planning import sync_context,observe,IST

class FreshGmail(unittest.TestCase):
    def test_fresh_plan_keeps_coverage_cursor_but_not_old_findings(self):
        old={'tasks':{'x':{'title':'Old'}},'work_sync':{'gmail_cursor':'2026-11-29T21:33:28+05:30','gmail_checked_at':'old','issues':{'gmail':'failed'},'agenda':{'old':True}},'notes':[{'id':'n'}]}
        fresh=app.fresh_sync_state(old)
        self.assertEqual(fresh['tasks'],{});self.assertEqual(fresh['notes'],[])
        self.assertEqual(set(fresh['work_sync']),{'gmail_cursor'})
        ctx=sync_context(fresh,dt.datetime(2026,11,30,22,18,tzinfo=IST),for_plan=True)
        self.assertFalse(ctx['initial']);self.assertEqual(ctx['gmail_since'],old['work_sync']['gmail_cursor'])
        self.assertIn('after:',ctx['gmail_incremental_query']);self.assertEqual(ctx['tracked'],[])
    def test_no_verified_cursor_still_bootstraps(self):
        self.assertTrue(sync_context(app.fresh_sync_state({'work_sync':{'issues':{'gmail':'failure'}}}),dt.datetime(2026,11,30,tzinfo=IST),for_plan=True)['initial'])
    def test_failed_refresh_keeps_last_successful_timestamp_and_marks_stale(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(app,'DATA',Path(folder)):
            app.init_store();old='2026-11-29T21:33:56+05:30'
            app.change_state(lambda s:s.update(work_sync={'gmail_checked_at':old,'gmail_cursor':old}))
            with patch.object(app,'timed_connector',side_effect=RuntimeError('Provider unavailable')):
                app.sync_work(for_plan=True,fresh_research=True)
            saved=app.state()['work_sync'];self.assertEqual(saved['gmail_checked_at'],old)
            self.assertEqual(saved['gmail_cursor'],old);self.assertTrue(saved['issues']['gmail']);self.assertEqual(saved['status'],'partial')
    def test_nonempty_plan_search_without_content_read_cannot_advance_freshness(self):
        at=dt.datetime(2026,11,30,22,18,tzinfo=IST)
        ctx=sync_context({},at,for_plan=True)
        trace=[{'tool':'gmail.search_emails','arguments':{'query':'in:inbox'},'status':'completed','result':{'structured_content':{'emails':[{'id':'mail-id','subject':'Latest update'}],'next_page_token':None}}}]
        from mail_coverage import audit
        assessment=audit(trace,{}, {'tasks':[],'mail_coverage':[]},ctx)
        self.assertEqual(assessment['pending_ids'],['mail-id']);self.assertFalse(assessment['complete'])
        trace[0]['result']['structured_content']['emails']=[]
        _,_,issues,_=observe(trace,ctx,{'gmail_issue':'','calendar_issue':''})
        self.assertFalse(issues['gmail'])
