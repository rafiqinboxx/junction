import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from whatsapp_format import format_reply,slot


class Formatting(unittest.TestCase):
    def test_single_verified_event_has_clear_details_without_audit_prose(self):
        block={'title':'Junction check','start':'2026-12-03T10:10:00+05:30','end':'2026-12-03T10:15:00+05:30','visibility':'private'}
        text=format_reply({'status':'complete','outcomes':[{'tool':'calendar.create','calendar_block':block,'status':'complete','reply':'1. Added. Google read-back verified.'}]})
        self.assertEqual(text,'*Junction 🧭*\n\n*Event created*\nJunction check\n3 Dec 2026 · 10:10–10:15 am IST\nPrivate · No guests')
        self.assertNotIn('1.',text);self.assertNotIn('verified',text)
    def test_task_names_and_projects_are_separate_and_task_status_stays_visible(self):
        saved={'tasks':{'t':{'title':'Workshop announcement','status':'pending','project':'Personal'}}}
        text=format_reply({'status':'complete','outcomes':[{'tool':'task.search','entities':[{'id':'t','title':'Workshop announcement','kind':'task'}]}]},saved)
        self.assertEqual(text,'*Junction 🧭*\n\n*Task found*\nWorkshop announcement\nPending · Personal')
    def test_partial_and_failed_actions_keep_reasons_and_scope_warnings(self):
        for status,label in [('failed','Could not complete'),('partial','Partially completed')]:
            text=format_reply({'status':status,'reply':'1. Calendar read-back failed. 2 actions remain. Recurring changes are blocked.'})
            self.assertIn('*'+label+'*',text);self.assertIn('read-back failed',text);self.assertIn('2 actions remain',text);self.assertIn('Recurring changes are blocked',text)
        self.assertIn('2026-99-99',format_reply({'status':'failed','reply':'Invalid date 2026-99-99'}))
    def test_multi_results_have_separate_headings_without_numbering(self):
        text=format_reply({'status':'complete','outcomes':[{'tool':'project.create','entities':[{'title':'Work','kind':'project'}]},{'tool':'task.create','entities':[{'title':'Write','kind':'task'}],'reply':'Added “Write” · 2026-12-03.'}]})
        self.assertIn('*Project created*\nWork\n\n*Task added*\nWrite\n3 Dec 2026',text)
    def test_slots_convert_to_ist_and_preserve_cross_day_ranges(self):
        self.assertEqual(slot('2026-12-03T04:40:00Z','2026-12-03T04:45:00Z'),'3 Dec 2026 · 10:10–10:15 am IST')
        self.assertEqual(slot('2026-12-03T23:55:00+05:30','2026-12-04T00:05:00+05:30'),'3 Dec 2026, 11:55 pm – 4 Dec 2026, 12:05 am IST')
    @unittest.skipUnless(shutil.which('node'),'Node required for the actual n8n formatter')
    def test_oppi_job_counts_links_context_and_failure_details_are_preserved(self):
        code=(Path(__file__).resolve().parents[1]/'deploy/whatsapp/oppi_format.js').read_text()
        records=[{'reply_type':'pending_summary','pending_count':67,'attempt_row_id':3,'body':'🐥 *OPPI*\\n\\n*JOB SEARCH UPDATE*\\n67 AI JOB MATCHES\\nReady for your review.\\nOver to you.\\nhttps://docs.google.com/spreadsheets/d/example/edit\\n*Last checked:*\\n30 Nov · 5:19 PM IST'},
                 {'reply_type':'tracker_unavailable','body':"🐥 *OPPI*\nTRACKER UNAVAILABLE\n\nI couldn't check your opportunities. Try *status* again."}]
        script=code+'\nconst rs=JSON.parse(require("fs").readFileSync(0,"utf8"));console.log(JSON.stringify(rs.map(formatOppiMessage)));'
        out=subprocess.run(['node','-e',script],input=json.dumps(records),text=True,capture_output=True,check=True)
        a,b=json.loads(out.stdout)
        self.assertTrue(a.startswith('*Junction 🧭*\n\n*Job update*'))
        self.assertIn('67 AI job matches',a);self.assertIn('*Review jobs*\nhttps://docs.google.com/spreadsheets/d/example/edit',a)
        self.assertIn('30 Nov · 5:19 pm IST',a);self.assertNotIn('Over to you',a);self.assertNotIn('OPPI',a)
        self.assertIn('*Job update unavailable*',b);self.assertIn("couldn't check",b)


if __name__=='__main__':unittest.main()
