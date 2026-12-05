"""Prepared context is immediate, background work is coalesced, and evidence drives ranking."""
import copy
import http.client
import json
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
from day_plan import build_day_plan
from chat_commitments import chat_proposals, accept_chat_proposal
from discovery_fixtures import verified_snapshot as apply_snapshot
from projects import create_project, update_project
from understanding import extraction_input, store_extractions
from workday import change_task
from test_day_plan import AT, task
from discovery_fixtures import reconcile as fixture_reconcile,service as fixture_service

CHAT='d0f165d3-638d-5ce3-9146-9f187a3aa16a'

def chat(saved, text='We need to choose our first audience.'):
    apply_snapshot(saved,{'conversations':[{'id':CHAT,'url':'https://chatgpt.com/c/'+CHAT,'title':'Fieldnotes',
        'messages':[{'id':'user','role':'user','text':text},{'id':'assistant','role':'assistant','text':'Compare three audience hypotheses.'}]}]},AT)
    item={'title':'Compare audience hypotheses','first_action':'List three audiences.','kind':'suggested_next_action',
          'message_id':'assistant','quote':'Compare three audience hypotheses.','why':'The proposed comparison has no result yet.'}
    store_extractions(saved,{'conversations':[{'id':CHAT,'items':[item],'omission':''}]},AT)

class PreparedPlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.data=patch.object(app,'DATA',Path(self.temp.name));self.data.start();app.init_store()
        self.clock=patch.object(app,'current_time',return_value=AT);self.clock.start()
        self.reconcile=patch.object(app,'reconcile_discovery',side_effect=fixture_service(app));self.reconcile.start()
    def tearDown(self):
        self.reconcile.stop();self.clock.stop();self.data.stop();self.temp.cleanup()
    def seed(self):
        def populate(s):
            chat(s);change_task(s,{'action':'add','title':'Current important work'},AT)
            change_task(s,{'action':'start','task_id':s['last_manual_task']},AT)
        app.change_state(populate)
    def test_explicit_plan_always_refreshes_even_when_prepared_sources_are_fresh(self):
        self.seed();before=copy.deepcopy(app.state().get('focus'))
        with patch.object(app.threading,'Thread') as thread:
            code,result=app.route_result('Plan my day','explicit-fresh-source-request')
        self.assertEqual(code,202);thread.assert_called_once()
        route=app.get_job(result['job']['id'])['resolved_action']
        self.assertTrue(route['read_chat']);self.assertTrue(route['read_google']);self.assertFalse(route['background'])
        self.assertEqual(app.state().get('focus'),before)
    def test_active_preparation_is_promoted_and_never_spawns_a_duplicate(self):
        self.seed();job={'id':'active','kind':'routed','status':'running','route':{'operation':'refresh_plan'},'created_at':AT.isoformat()}
        app.save_job(job)
        with patch.object(app.threading,'Thread',side_effect=AssertionError('Duplicate job')):
            code,result=app.route_result('Plan my day','another-plan-request')
        self.assertEqual(code,202);self.assertEqual(result['job']['id'],'active');self.assertTrue(app.get_job('active')['show_when_ready'])
    def test_no_context_returns_an_immediate_durable_progress_job(self):
        with patch.object(app.threading,'Thread') as thread:
            code,result=app.route_result('Plan my day','no-prepared-context')
        self.assertEqual(code,202);self.assertEqual(result['job']['status'],'running');thread.assert_called_once()
    def test_unchanged_fingerprints_skip_extraction_calls(self):
        self.seed();self.assertFalse(extraction_input(app.state()))
        with patch.object(app,'tool_free',side_effect=AssertionError('Unchanged chat re-extracted')):
            app.prepare_actions({'id':'cached','timing':{}})
    def test_changed_chat_extracts_once_and_missing_model_coverage_stops_safely(self):
        self.seed();app.change_state(lambda s:s['context_extractions'].clear())
        with patch.object(app,'tool_free',return_value=({'conversations':[]},'test')) as model:
            app.prepare_actions({'id':'missing-coverage','status':'running','timing':{}})
        model.assert_called_once();self.assertEqual(app.state()['context_extraction_status']['status'],'failed')
    def test_newly_published_background_research_replaces_suggestions_but_preserves_focus(self):
        self.seed();before=app.state();app.change_state(lambda s:s.update(day_recommendation={'id':'visible','date':AT.date().isoformat(),'priorities':[]}))
        job={'id':'background','kind':'routed','status':'running','route':{'operation':'refresh_plan'},'created_at':AT.isoformat(),'timing':{'tools':[]}}
        with patch.object(app,'refresh_chat_history'),patch.object(app,'sync_work'):
            app.run_routed_job(job,{'operation':'refresh_plan','direction':'','background':True},'Background preparation')
        saved=app.state();self.assertEqual(saved['day_recommendation']['id'],'background');self.assertEqual(saved['prepared_plan']['id'],'background')
        self.assertEqual(saved.get('focus'),before.get('focus'));self.assertEqual(job['status'],'partial')
    def test_scheduler_and_reader_preparations_share_one_job(self):
        self.seed()
        with patch.object(app.threading,'Thread') as thread:
            first=app.start_preparation(force=True);second=app.start_preparation(read_chat=False)
        self.assertEqual(first['id'],second['id']);thread.assert_called_once()
    def test_opening_offered_plan_preserves_exact_result_and_focus_without_retrying_failed_sources(self):
        self.seed()
        plan={**build_day_plan(app.state(),AT),'id':'offered','generated_at':AT.isoformat()}
        app.change_state(lambda s:s.update(prepared_plan=plan,day_recommendation={'id':'old'},
            work_sync={'issues':{'gmail':'Read failed'}}))
        before=app.state()
        with patch.object(app,'start_preparation',side_effect=AssertionError('Opening must not retry sources')),patch.object(app,'execute',side_effect=AssertionError('No connector/model')):
            result=app.open_prepared_plan('offered')
        after=app.state()
        self.assertEqual(result['day_plan'],plan)
        self.assertEqual(after['day_recommendation'],after['prepared_plan'])
        for key in ['focus','tasks','notes','prepared_context','work_sync']:
            self.assertEqual(after.get(key),before.get(key),key)
        self.assertIsNone(app.get_refresh_job())
    def test_opening_stale_or_previous_day_offer_cannot_replace_the_displayed_plan(self):
        self.seed()
        app.change_state(lambda s:s.update(prepared_plan={'id':'latest','date':AT.date().isoformat()},day_recommendation={'id':'displayed'}))
        with self.assertRaises(ValueError):app.open_prepared_plan('stale')
        self.assertEqual(app.state()['day_recommendation']['id'],'displayed')
        app.change_state(lambda s:s['prepared_plan'].update(date=(AT-timedelta(days=1)).date().isoformat()))
        with self.assertRaises(ValueError):app.open_prepared_plan('latest')
        self.assertEqual(app.state()['day_recommendation']['id'],'displayed')
    def test_old_calendar_is_labeled_and_never_used_as_verified_free_time(self):
        s={'tasks':{'one':task('one','manual',AT.isoformat())},'work_sync':{'calendar_checked_at':(AT-timedelta(hours=1)).isoformat()}}
        plan=build_day_plan(s,AT);source=next(x for x in plan['sources'] if x['name']=='Google Calendar')
        self.assertTrue(source['stale']);self.assertEqual(source['status'],'cached');self.assertFalse(plan['calendar_verified'])

class EvidenceRankingTests(unittest.TestCase):
    def test_priority_instructions_deadline_and_older_high_work_outrank_assistant_suggestions(self):
        s={};chat(s)
        for ident in ['explicit','instructed','due','older']:
            s.setdefault('tasks',{})[ident]=task(ident,'manual',(AT-timedelta(days=14)).isoformat(),'high' if ident=='older' else 'normal')
        s['today_priority']={'date':AT.date().isoformat(),'task_id':'explicit'}
        project,_=create_project(s,'Research',AT)
        update_project(s,project['id'],'Research','Focus on Action instructed',project['updated_at'],AT)
        s['tasks']['instructed'].update(project_id=project['id'],project='Research')
        s['tasks']['due'].update(due_date=AT.date().isoformat(),due_time='17:00')
        fixture_reconcile(s);rows=build_day_plan(s,AT)['priorities']
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['proposal_kind'],'suggested_next_action')
        self.assertTrue(all('rank_band' not in row for row in rows))
    def test_synthetic_user_commitment_cannot_enter_the_real_plan(self):
        s={};chat(s,'I will outline the client brief. This is synthetic workflow test data.')
        self.assertFalse(chat_proposals(s));self.assertFalse(build_day_plan(s,AT)['priorities'])
        s['tasks']={'already-saved':task('already-saved','chat_capture',AT.isoformat())}
        s['tasks']['already-saved']['evidence'].update(id=CHAT,quote='I will outline the client brief.')
        self.assertFalse(build_day_plan(s,AT)['priorities'])
    def test_accepting_an_assistant_step_makes_it_accepted_work_without_rewriting_its_source(self):
        s={};chat(s);draft=next(iter(chat_proposals(s).values()));accept_chat_proposal(s,draft,AT)
        self.assertEqual(build_day_plan(s,AT)['priorities'],[])
        self.assertEqual(len(s['tasks']),1);self.assertEqual(next(iter(s['tasks'].values()))['evidence']['kind'],'chat_capture')
    def test_a_fresh_explicit_priority_overrides_an_earlier_recommendation_dismissal(self):
        s={'tasks':{'one':task('one','manual',AT.isoformat())},'plan_dismissals':{AT.date().isoformat():['one']},
           'today_priority':{'date':AT.date().isoformat(),'task_id':'one'}}
        self.assertEqual(build_day_plan(s,AT)['priorities'],[])
    def test_historical_dismissal_does_not_exclude_older_high_priority_in_new_plan(self):
        s={'tasks':{'old':task('old','manual',(AT-timedelta(days=14)).isoformat(),'high')},
           'plan_dismissals':{AT.date().isoformat():['old']}}
        plan=build_day_plan(s,AT)
        self.assertEqual(plan['priorities'],[])
        self.assertIn('old',s['tasks'])

class IsolatedDeleteAndNoteHTTPTests(unittest.TestCase):
    def test_delete_undo_reload_and_explicit_note_save_are_separate_persistent_actions(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(app,'DATA',Path(temp)):
            app.init_store();server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            def post(path,value):
                con=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                con.request('POST',path,json.dumps(value),{'Content-Type':'application/json','X-Jarvis-Token':app.TOKEN})
                response=con.getresponse();data=json.loads(response.read());con.close();self.assertEqual(response.status,200);return data
            try:
                result=post('/api/workday/command',{'text':'Add fieldnotes review','request_id':'isolated-task-create'})
                ident=next(iter(result['work']['tasks']))
                deleted=post('/api/workday/command',{'text':'Delete the task fieldnotes review','request_id':'isolated-task-delete'})
                self.assertEqual(deleted['work']['tasks'][ident]['status'],'deleted')
                undo=deleted['work']['deletion_undo'];post('/api/workday/task',{'action':'undo_delete','task_id':ident,'at':undo['at']})
                app.init_store();self.assertEqual(app.state()['tasks'][ident]['status'],'pending')
                count=len(app.state()['tasks'])
                note=post('/api/workday/capture',{'text':'A thought about the audience, not a task instruction.'})
                app.init_store();self.assertEqual(len(app.state()['tasks']),count)
                self.assertEqual(app.state()['captures'][-1]['text'],'A thought about the audience, not a task instruction.')
                self.assertIn('note',note['reply'].lower())
            finally:server.shutdown();server.server_close();thread.join()
