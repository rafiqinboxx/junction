"""Plan outcomes, refresh idempotency, and the actionable update inbox."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
from experience import plan_outcome, actionable_updates, acknowledge_updates
from test_day_plan import AT, task

class ExperienceTests(unittest.TestCase):
    def test_unchanged_and_empty_are_meaningful_results_with_source_failures(self):
        plan={'priorities':[{'task_id':'one','title':'Prepare brief','first_action':'Open notes'}],
              'sources':[{'name':'Calendar','status':'cached'}]}
        result=plan_outcome(copy.deepcopy(plan),plan,AT.isoformat())
        self.assertEqual(result['kind'],'unchanged')
        self.assertIn('untracked suggestion',result['summary'])
        self.assertEqual(result['failed_sources'],['Calendar'])
        empty=plan_outcome(plan,{**plan,'priorities':[]},AT.isoformat())
        self.assertEqual(empty['kind'],'incomplete')
        self.assertNotIn('No new tasks found.',empty['summary'])

    def test_updates_count_actionable_only_and_read_does_not_switch_priority(self):
        saved={'tasks':{'one':task('one','manual',AT.isoformat())},
               'today_priority':{'task_id':'one','date':AT.date().isoformat()},
               'work_mail_signals':[{'id':'a','task_id':'one','kind':'deadline','title':'Deadline changed',
                    'reason':'Due earlier','at':AT.isoformat(),'deadline':{'date':'2026-11-26'}},
                    {'id':'b','task_id':'one','kind':'routine_ack','title':'Thanks','at':AT.isoformat()}],
               'calendar_changes':[{'title':'My booked block','reason':'Booked a focus block for today','at':AT.isoformat()}]}
        before=copy.deepcopy(saved['today_priority'])
        inbox=actionable_updates(saved)
        self.assertEqual((len(inbox['items']),inbox['unread_count']),(1,1))
        acknowledge_updates(saved,['mail:a','not-real'])
        restored=copy.deepcopy(saved)
        self.assertEqual(actionable_updates(restored)['unread_count'],0)
        self.assertEqual(restored['today_priority'],before)
        self.assertNotIn('read_at',restored['work_mail_signals'][0])

    def test_new_calendar_revision_is_unread_after_old_revision_reviewed(self):
        old={'title':'Project sync','reason':'Moved to 14:00','at':AT.isoformat()}
        saved={'calendar_changes':[old]}
        acknowledge_updates(saved,[actionable_updates(saved)['items'][0]['id']])
        saved['calendar_changes'].append({**old,'reason':'Moved to 16:00'})
        self.assertEqual(actionable_updates(saved)['unread_count'],1)

class RefreshFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.data=patch.object(app,'DATA',Path(self.temp.name));self.data.start();app.init_store()
    def tearDown(self):
        self.data.stop();self.temp.cleanup()
    def job(self,ident='refresh-job'):
        return {'id':ident,'kind':'routed','status':'running','route':{'operation':'refresh_plan','system':'planner','item':'','when':None},
                'created_at':app.now(),'request_text':'Plan my day','timing':{'tools':[]}}
    def test_repeated_request_ids_coalesce_before_starting_a_second_workflow(self):
        first=self.job();app.save_job(first)
        with patch.object(app.threading,'Thread',side_effect=AssertionError('Duplicate workflow started')):
            code,result=app.route_result('Plan my day','second-request')
        self.assertEqual(code,202);self.assertEqual(result['job']['id'],first['id'])
        self.assertTrue(result['coalesced'])
    def test_refresh_has_real_stages_and_persists_result_before_confirmation(self):
        job=self.job()
        with patch.object(app,'refresh_chat_history'),patch.object(app,'sync_work'):
            app.run_routed_job(job,{'operation':'refresh_plan','direction':''},'Plan my day')
        self.assertEqual(job['status'],'partial')
        self.assertEqual([row['stage'] for row in job['stages']],['google','chat','saving','complete'])
        saved=app.state()['day_recommendation']
        self.assertEqual(saved['id'],job['id'])
        self.assertIn('generated_at',saved)
        self.assertEqual(job['result']['reply'],saved['outcome']['summary'])
        self.assertEqual(saved['outcome']['kind'],'incomplete')
        self.assertEqual(app.get_refresh_job()['status'],'partial')
    def test_background_snapshot_rebuild_preserves_plan_generation_metadata(self):
        job=self.job()
        with patch.object(app,'refresh_chat_history'),patch.object(app,'sync_work'):
            app.run_routed_job(job,{'operation':'refresh_plan','direction':''},'Plan my day')
        before=app.state()['day_recommendation']
        after=app.change_state(lambda s:app.refresh_saved_day_plan(s,app.current_time()))['day_recommendation']
        self.assertEqual(after['generated_at'],before['generated_at'])
        self.assertEqual(after['outcome'],before['outcome'])

    def test_fresh_sources_replace_old_plan_without_reusing_its_candidates(self):
        from test_fresh_research import packet,fixture_model
        app.change_state(lambda s:s.update(day_recommendation={'priorities':[]}))
        job=self.job()
        with patch.object(app,'refresh_sources',return_value={'chat':packet(),'google':{'candidates':[]}}),patch.object(app,'tool_free',side_effect=fixture_model):
            app.run_routed_job(job,{'operation':'refresh_plan','direction':''},'Plan my day')
        self.assertEqual(app.state()['day_recommendation']['outcome']['kind'],'updated')

    def test_failed_planning_keeps_the_previous_saved_plan(self):
        prior={'id':'saved','priorities':[],'generated_at':AT.isoformat()}
        app.change_state(lambda s:s.update(day_recommendation=prior))
        job=self.job()
        with patch.object(app,'refresh_chat_history'),patch.object(app,'sync_work'),patch('research.execute',side_effect=ValueError('Could not publish research')):
            app.run_routed_job(job,{'operation':'refresh_plan','direction':''},'Plan my day')
        self.assertEqual(job['status'],'failed')
        self.assertEqual(job['stages'][-1]['stage'],'failed')
        self.assertEqual(app.state()['day_recommendation'],prior)
