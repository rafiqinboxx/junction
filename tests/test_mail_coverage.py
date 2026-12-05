import copy,datetime as dt,unittest
from mail_coverage import audit,commit,context,fingerprint
from dashboard import fresh_sync_state
from planning import sync_context,IST


def search(*rows):
    return [{'tool':'gmail.search_emails','arguments':{'query':'window'},'status':'completed','result':{'structured_content':{'emails':list(rows),'next_page_token':None}}}]
def row(ident,subject='Work opportunity',snippet='Please schedule a video interview'):
    return {'id':ident,'thread_id':ident,'subject':subject,'snippet':snippet,'email_ts':'2026-11-30T13:00:00Z'}
def coverage(ident,decision,reason='Explicit current work request',support='Please schedule a video interview'):
    return {'message_id':ident,'decision':decision,'reason':reason,'supporting_text':support}
def mail(ident):return {'id':ident,'thread_id':ident,'text':'Please schedule a video interview for the position.'}
def candidate(ident):return {'source_kind':'gmail','source_id':ident,'quote':'Please schedule a video interview','title':'Schedule video interview','project':'Recruiting','first_action':'Open the invitation','reason':'A specific interview is requested'}

class Coverage(unittest.TestCase):
    def test_one_read_does_not_cover_other_search_results(self):
        value=audit(search(row('a'),row('b')),{'a':mail('a')},{'tasks':[candidate('a')],'mail_coverage':[coverage('a','actionable')]},{})
        self.assertFalse(value['complete']);self.assertEqual(value['pending_ids'],['b']);self.assertEqual(value['evaluated_count'],1)
    def test_each_candidate_requires_current_full_read_and_grounded_extraction(self):
        for content,tasks in [({},[candidate('a')]),({'a':mail('a')},[]),({'a':mail('a')},[{**candidate('a'),'quote':'Unstated invented action'}])]:
            result=audit(search(row('a')),content,{'tasks':tasks,'mail_coverage':[coverage('a','actionable')]},{})
            self.assertFalse(result['complete']);self.assertEqual(result['records']['a']['decision'],'deferred')
    def test_read_with_no_candidate_requires_grounded_exclusion(self):
        result=audit(search(row('a')),{'a':mail('a')},{'tasks':[],'mail_coverage':[coverage('a','not_actionable','Already replied; no further action remains')]},{})
        self.assertTrue(result['complete'])
        result=audit(search(row('a')),{}, {'tasks':[],'mail_coverage':[coverage('a','not_actionable')]},{})
        self.assertFalse(result['complete'])
    def test_summary_exclusion_requires_an_exact_observed_substring(self):
        r=row('n','Weekly product newsletter','This week in product news')
        result=audit(search(r),{}, {'tasks':[],'mail_coverage':[coverage('n','excluded','Clearly a weekly product newsletter','Weekly product newsletter')]},{})
        self.assertTrue(result['complete']);self.assertEqual(result['content_read_count'],0)
        result=audit(search(r),{}, {'tasks':[],'mail_coverage':[coverage('n','excluded','An arbitrary unsupported label','Not in the summary')]},{})
        self.assertFalse(result['complete'])
    def test_known_unchanged_exclusion_reuses_fingerprint_and_changed_summary_does_not(self):
        r=row('n','Newsletter','Weekly news');prior={'n':{'fingerprint':fingerprint(r),'decision':'excluded','reason':'A weekly newsletter with no direct request','supporting_text':'Newsletter'}}
        response={'tasks':[],'mail_coverage':[coverage('n','previously_evaluated','Unchanged summary already assessed','')]}
        self.assertTrue(audit(search(r),{},response,{'gmail_assessed':prior})['complete'])
        changed={**r,'snippet':'Your interview invitation'}
        self.assertFalse(audit(search(changed),{},response,{'gmail_assessed':prior})['complete'])
    def test_deferred_queue_and_open_invitation_survive_fresh_plan_context(self):
        work={};value=audit(search(row('a'),row('b')),{'a':mail('a')},{'tasks':[candidate('a')],'mail_coverage':[coverage('a','actionable'),coverage('b','deferred','Read limit reached','')]},{})
        commit(work,value,'2026-11-30T20:00:00+05:30')
        saved={'work_sync':{**work,'gmail_cursor':'2026-11-29T00:00:00+05:30'},'source_action_candidates':{'proposal':{'status':'pending','title':'Schedule video interview','source':{'name':'Gmail','message_id':'a'}}}}
        ctx=sync_context(fresh_sync_state(saved),dt.datetime(2026,11,30,22,tzinfo=IST),for_plan=True)
        self.assertEqual(ctx['gmail_pending_ids'],['b']);self.assertEqual(ctx['gmail_recheck'][0]['message_id'],'a');self.assertEqual(ctx['gmail_since'],saved['work_sync']['gmail_cursor'])
    def test_required_open_action_cannot_be_dropped_outside_incremental_window(self):
        ctx={'gmail_recheck':[{'message_id':'old-invitation'}]}
        result=audit(search(),{}, {'tasks':[],'mail_coverage':[]},ctx)
        self.assertEqual(result['pending_ids'],['old-invitation']);self.assertFalse(result['complete'])
    def test_pending_and_unknown_ids_cannot_disappear(self):
        result=audit(search(),{}, {'tasks':[],'mail_coverage':[coverage('fabricated','excluded')]},{'gmail_pending_ids':['unread']})
        self.assertEqual(result['pending_ids'],['unread']);self.assertTrue(result['invalid'])
    def test_duplicate_dispositions_reject_a_claim_of_complete_coverage(self):
        entry=coverage('a','actionable');r=audit(search(row('a')),{'a':mail('a')},{'tasks':[candidate('a')],'mail_coverage':[entry,entry]},{})
        self.assertFalse(r['complete'])
    def test_complete_empty_search_needs_no_arbitrary_message_read(self):
        self.assertTrue(audit(search(),{}, {'tasks':[],'mail_coverage':[]},{})['complete'])
    def test_bootstrap_cannot_advance_past_an_unscreened_page(self):
        trace=search(row('a'));trace[0]['result']['structured_content']['next_page_token']='page-two'
        answer={'tasks':[candidate('a')],'mail_coverage':[coverage('a','actionable')]}
        result=audit(trace,{'a':mail('a')},answer,{'initial':True})
        self.assertFalse(result['complete']);self.assertIn('pagination',result['issue'])
        page=search()[0];page['arguments']['next_page_token']='page-two';trace.append(page)
        self.assertTrue(audit(trace,{'a':mail('a')},answer,{'initial':True})['complete'])
    def test_a_page_for_another_query_does_not_complete_coverage(self):
        trace=search();trace[0]['result']['structured_content']['next_page_token']='page-two'
        page=search()[0];page['arguments'].update(query='other-window',next_page_token='page-two');trace.append(page)
        self.assertFalse(audit(trace,{}, {'tasks':[],'mail_coverage':[]},{})['complete'])
    def test_id_only_search_hits_still_require_evaluation(self):
        trace=search();trace[0]['tool']='gmail.search_email_ids';trace[0]['result']['structured_content']={'message_ids':['unread'],'next_page_token':None}
        result=audit(trace,{}, {'tasks':[],'mail_coverage':[]},{})
        self.assertEqual(result['pending_ids'],['unread']);self.assertFalse(result['complete'])
    def test_open_action_cannot_use_stale_assessment_instead_of_read(self):
        r=row('a');ctx={'gmail_recheck':[{'message_id':'a'}],'gmail_assessed':{'a':{'fingerprint':fingerprint(r),'decision':'excluded','reason':'Old assessment','supporting_text':'Work opportunity'}}}
        self.assertFalse(audit(search(r),{}, {'tasks':[],'mail_coverage':[coverage('a','previously_evaluated')]},ctx)['complete'])
    def test_coverage_commit_keeps_a_per_message_reason_and_pending_list(self):
        w={};a=audit(search(row('a')),{}, {'tasks':[],'mail_coverage':[coverage('a','deferred','The 12-message read budget was exhausted','')]},{})
        commit(w,a,'now');self.assertEqual(w['gmail_coverage']['pending_ids'],['a']);self.assertIn('budget',w['gmail_coverage']['assessments']['a']['reason'])

class CoverageCommit(unittest.TestCase):
    def test_normal_source_commit_holds_cursor_until_every_result_is_accounted_for(self):
        import tempfile,json
        from pathlib import Path
        from unittest.mock import patch
        import dashboard as app
        old='2026-11-29T10:00:00+05:30';at=dt.datetime(2026,11,30,20,tzinfo=IST)
        with tempfile.TemporaryDirectory() as temp,patch.object(app,'DATA',Path(temp)/'data'):
            app.init_store();app.change_state(lambda s:s.update(work_sync={'gmail_cursor':old,'gmail_checked_at':old}))
            base=Path(temp)/'run';base.mkdir()
            ctx=sync_context(app.state(),at,for_plan=True)
            (base/'request.txt').write_text('HOST CONTEXT (user request and local evidence):\n'+json.dumps(ctx))
            (base/'run.json').write_text(json.dumps({'started_at':at.isoformat()}))
            def read(ident):
                return {'tool':'gmail.read_email','status':'completed','arguments':{'message_id':ident},'result':{'structured_content':{'id':ident,'thread_id':ident,'internal_date':str(int(at.timestamp()*1000)), 'label_ids':['INBOX'],'payload':{'headers':[{'name':'Subject','value':'Work opportunity'}],'body':{'content':mail(ident)['text']}}}}}
            trace=search(row('a'),row('b'))+[read('a')]
            trace[0]['arguments']['query']=ctx['gmail_incremental_query']
            def run(answer,trace):
                (base/'response.txt').write_text(json.dumps(answer));(base/'events.jsonl').write_text(''.join(json.dumps({'type':'item.completed','item':{**x,'type':'mcp_tool_call'}})+'\n' for x in trace))
                return app.sync_work(run_dir=base,for_plan=True,fresh_research=True)
            task={**candidate('a'),'status':'pending','urgency':'normal','minutes':30,'due_date':'','due_time':'','existing_id':'','signal':'none'}
            result=run({'tasks':[task],'gmail_issue':'','calendar_issue':'','mail_coverage':[coverage('a','actionable')]},trace)
            saved=app.state();self.assertEqual(saved['work_sync']['gmail_cursor'],old);self.assertEqual(saved['work_sync']['gmail_checked_at'],old)
            self.assertEqual(saved['work_sync']['gmail_coverage']['pending_ids'],['b']);self.assertTrue(result['candidates']);self.assertFalse(saved.get('tasks'))
            trace.append(read('b'))
            result=run({'tasks':[task],'gmail_issue':'','calendar_issue':'','mail_coverage':[coverage('a','actionable'),coverage('b','not_actionable','No remaining work requested')]},trace)
            self.assertEqual(app.state()['work_sync']['gmail_cursor'],at.isoformat());self.assertEqual(app.state()['work_sync']['gmail_coverage']['pending_ids'],[])
