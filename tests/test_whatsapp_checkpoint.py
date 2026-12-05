"""Transport/recovery contracts; model outputs are fixtures, SQLite/actions are real."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import dashboard as app
import conversation as conversation
import conversation_channels as channels
from whatsapp_checkpoint import Store, Conflict, BUSY
from test_conversation import action, plan, InlineThread


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.data=patch.object(app,'DATA',Path(self.temp.name));self.data.start()
        self.settings={'service_token':'s'*40,'allowed_sender':'919000000001','phone_number_id':'111222333'}
        self.store=Store(self.settings)
        self.store.init()

    def tearDown(self):
        self.data.stop();self.temp.cleanup()

    def event(self, ident='wamid.actual-test-delivery', text='Add a task Verify evidence'):
        return {'metadata':{'phone_number_id':self.settings['phone_number_id']},
                'messages':[{'id':ident,'from':self.settings['allowed_sender'],'timestamp':str(int(time.time())),
                             'type':'text','text':{'body':text}}]}

    def run_fixture(self, answer):
        with patch.object(app,'tool_free',return_value=(answer,'fixture')),patch.object(app.threading,'Thread',InlineThread):
            self.assertTrue(self.store.process_next())

    def test_recipient_and_sender_and_message_type_are_enforced(self):
        wrong=self.event();wrong['metadata']['phone_number_id']='999'
        self.assertEqual(self.store.ingest(wrong)['accepted'],0)
        wrong=self.event();wrong['messages'][0]['from']='919000000002'
        self.assertEqual(self.store.ingest(wrong)['accepted'],0)
        wrong=self.event();wrong['messages'][0]['type']='audio'
        self.assertEqual(self.store.ingest(wrong)['accepted'],0)
        self.assertFalse(self.store.status()['messages'])

    def test_duplicate_deliveries_execute_once_even_after_restart(self):
        event=self.event(text='Add a task called Verify evidence in project Lab')
        self.assertEqual(self.store.ingest(event)['accepted'],1)
        self.assertEqual(self.store.ingest(event)['duplicates'],1)
        self.run_fixture(plan(action('project.create',name='Lab'),action('task.create',title='Verify evidence',project=conversation.selector(query='Lab'))))
        self.assertEqual(len(app.state()['tasks']),1)
        restarted=Store(self.settings);restarted.init()
        self.assertEqual(restarted.ingest(event)['duplicates'],1)
        self.assertFalse(restarted.process_next())
        state=restarted.status()
        self.assertEqual(len(state['tasks']),1)
        self.assertEqual(state['messages'][0]['duplicate_count'],2)
        self.assertEqual(state['channel_count'],1)

    def test_same_message_id_with_changed_text_fails_closed(self):
        self.store.ingest(self.event())
        with self.assertRaises(Conflict):self.store.ingest(self.event(text='Delete all tasks'))
        self.assertEqual(len(self.store.status()['messages']),1)

    def test_desktop_busy_leaves_whatsapp_queued_without_reply_or_action(self):
        self.store.ingest(self.event())
        with patch.object(app,'route_result',side_effect=ValueError(BUSY)):
            self.assertFalse(self.store.process_next())
        row=self.store.status()['messages'][0]
        self.assertEqual(row['phase'],'queued')
        self.assertIsNone(self.store.claim_reply()['delivery'])
        self.run_fixture(plan(action('task.create',title='After desktop finished')))
        self.assertEqual(len(app.state()['tasks']),1)

    def test_only_unregistered_busy_failure_can_be_recovered(self):
        e=self.event();ident=e['messages'][0]['id'];self.store.ingest(e)
        with self.assertRaises(Conflict):self.store.retry_busy(ident)
        with app.db() as db:
            db.execute("UPDATE wa_messages SET phase='complete',action_status='failed',result=?,send_state='accepted',provider_id='old-error' WHERE message_id=?",(json.dumps({'reply':BUSY}),ident))
        self.store.init()
        self.assertTrue(self.store.retry_busy(ident)['same_request_id'])
        self.run_fixture(plan(action('task.create',title='Recovered once')))
        with self.assertRaises(Conflict):self.store.retry_busy(ident)
        claim=self.store.claim_reply()['delivery']
        self.store.save_send_result({**claim,'outcome':'accepted','provider_id':'new-success'})
        follow=self.event('quote-old-error','Complete it');follow['messages'][0]['context']={'id':'old-error'}
        self.assertEqual(self.store.route(follow)['accepted'],1)

    def test_retired_pilot_replay_and_quotes_cannot_mutate_live_records(self):
        event=self.event('wamid.pilot','Junction: Add a task')
        with app.db() as db:
            db.execute('INSERT INTO wa_retired VALUES (?,?)',('wamid.pilot','wamid.pilot-reply'))
        self.assertEqual(self.store.route(event)['duplicates'],1)
        follow=self.event('wamid.live-quote','Complete it')
        follow['messages'][0]['context']={'id':'wamid.pilot-reply'}
        self.assertEqual(self.store.route(follow)['accepted'],1)
        self.assertFalse(self.store.process_next())
        claim=self.store.claim_reply()['delivery']
        self.assertIn('disposable pilot',claim['reply'])
        self.store.save_send_result({**claim,'outcome':'accepted','provider_id':'wamid.notice'})
        again=self.event('wamid.quote-notice','Complete it')
        again['messages'][0]['context']={'id':'wamid.notice'}
        self.store.route(again)
        self.assertFalse(self.store.process_next())
        self.assertEqual(app.state().get('tasks',{}),{})

    def test_same_text_with_a_new_provider_id_is_a_new_instruction(self):
        text='Add a task called Verify evidence'
        self.store.ingest(self.event('wamid.one',text))
        self.store.ingest(self.event('wamid.two',text))
        self.run_fixture(plan(action('task.create',title='Verify evidence')))
        self.run_fixture(plan(action('task.create',title='Verify evidence')))
        self.assertEqual(len(app.state()['tasks']),2)

    def test_reply_claim_is_exclusive_and_uncertain_sends_are_not_retried(self):
        self.store.ingest(self.event(text='Add a task called Verify evidence'))
        self.run_fixture(plan(action('task.create',title='Verify evidence')))
        claim=self.store.claim_reply()['delivery']
        self.assertIsNotNone(claim)
        self.assertIsNone(self.store.claim_reply()['delivery'])
        restarted=Store(self.settings);restarted.init()
        self.assertIsNone(restarted.claim_reply()['delivery'])
        self.assertEqual(restarted.status()['messages'][0]['send_state'],'uncertain')
        outcome={**claim,'outcome':'accepted','provider_id':'wamid.reply'}
        self.assertTrue(restarted.save_send_result(outcome)['saved'])
        self.assertTrue(restarted.save_send_result(outcome)['duplicate'])
        self.assertIsNone(restarted.claim_reply()['delivery'])

    def test_outbound_receipts_never_dispatch_a_task_action(self):
        self.store.ingest(self.event(text='Add a task called Verify evidence'))
        self.run_fixture(plan(action('task.create',title='Verify evidence')))
        claim=self.store.claim_reply()['delivery']
        self.store.save_send_result({**claim,'outcome':'accepted','provider_id':'wamid.reply'})
        receipt={'metadata':{'phone_number_id':self.settings['phone_number_id']},'statuses':[{
            'id':'wamid.reply','recipient_id':self.settings['allowed_sender'],'status':'delivered','timestamp':str(int(time.time()))}]}
        self.assertEqual(self.store.ingest(receipt)['accepted'],0)
        self.store.ingest(receipt)
        self.assertFalse(self.store.process_next())
        self.assertEqual(len(self.store.status()['delivery_events']),1)

    def test_no_reply_after_customer_service_window(self):
        self.store.ingest(self.event(text='Add a task called Verify evidence'))
        self.run_fixture(plan(action('task.create',title='Verify evidence')))
        future=Store(self.settings,clock=lambda:time.time()+86500)
        self.assertIsNone(future.claim_reply()['delivery'])
        self.assertEqual(future.status()['messages'][0]['send_state'],'expired')

    def test_inflight_completed_action_is_recovered_without_duplicate(self):
        self.store.ingest(self.event(text='Add a task called Verify evidence'))
        self.run_fixture(plan(action('task.create',title='Verify evidence')))
        with app.db() as db:
            db.execute("UPDATE wa_messages SET phase='processing',send_state='not_ready',result=NULL,reply=NULL")
        restarted=Store(self.settings);restarted.init()
        with patch.object(app,'execute',side_effect=AssertionError('No model needed for a saved receipt')):
            self.assertTrue(restarted.process_next())
        self.assertEqual(len(app.state()['tasks']),1)

    def test_channel_followup_and_undo_references_are_isolated_and_persisted(self):
        app.change_state(lambda s:s.update(task_reference={'task_id':'desktop'},conversation_pending={'turn_id':'desktop-turn'},today_undo={'task_id':'desktop'}))
        for name in ['whatsapp:a','whatsapp:b']:
            with channels.use(name):
                self.assertNotIn('task_reference',app.state())
                app.change_state(lambda s:s.update(task_reference={'task_id':name},conversation_pending={'turn_id':name},today_undo={'task_id':name}))
        self.assertEqual(app.state()['task_reference']['task_id'],'desktop')
        self.assertEqual(app.state()['conversation_pending']['turn_id'],'desktop-turn')
        app.init_store()
        for name in ['whatsapp:a','whatsapp:b']:
            with channels.use(name):
                self.assertEqual(app.state()['task_reference']['task_id'],name)
                self.assertEqual(app.state()['conversation_pending']['turn_id'],name)
                self.assertEqual(app.state()['today_undo']['task_id'],name)

    def test_async_interpretation_keeps_channel_in_worker_thread(self):
        text='Create a project named Lab and add a task called Evidence to that project'
        with patch.object(app,'tool_free',return_value=(plan(action('project.create',name='Lab'),action('task.create',title='Evidence',project=conversation.selector(query='Lab'))),'fixture')):
            _,result=app.route_result(text,'a'*32,channel_id='whatsapp:a')
            for _ in range(100):
                job=app.get_job('a'*32)
                if job and job['status']!='running':break
                time.sleep(.01)
        self.assertEqual(job['status'],'complete')
        self.assertEqual(job['channel_id'],'whatsapp:a')
        self.assertNotIn('conversation_context',app.state())
        with channels.use('whatsapp:a'):
            self.assertEqual(app.state()['conversation_context']['last_entity']['kind'],'task')
            self.assertIn('a'*32,app.state()['conversation_turns'])

    def test_checkpoint_rejects_unsupported_compound_before_any_local_action(self):
        self.store.ingest(self.event(text='Create a project and a calendar event'))
        answer=plan(action('project.create',name='Lab'),action('calendar.create',title='Event',start='2030-01-01T10:00:00+05:30',end='2030-01-01T11:00:00+05:30'))
        with patch.object(app,'CONVERSATION_TOOL_PREFIXES',('task.','project.'),create=True):
            self.run_fixture(answer)
        self.assertFalse(app.state()['projects'])
        self.assertEqual(self.store.status()['messages'][0]['action_status'],'failed')

    def test_prefix_routes_once_and_preserves_oppi_default(self):
        plain=self.event('wamid.oppi','status')
        r=self.store.route(plain)
        self.assertEqual(r['route'],'oppi');self.assertEqual(r['oppi_event']['messages'],plain['messages'])
        self.assertFalse(self.store.process_next())
        packet=self.event('wamid.junction','Junction: Add a task called Check bridge')
        self.assertIsNone(self.store.route(packet)['oppi_event'])
        self.assertEqual(self.store.route(packet)['duplicates'],1)
        self.run_fixture(plan(action('task.create',title='Check bridge')))
        self.assertEqual(len(app.state()['tasks']),1)
        self.assertFalse(self.store.process_next())

    def test_quote_of_our_reply_routes_to_its_original_task_after_another_task(self):
        first=self.event('wamid.first','Junction: Add a task called First task')
        self.store.route(first);self.run_fixture(plan(action('task.create',title='First task')))
        claim=self.store.claim_reply()['delivery']
        self.assertTrue(claim['reply'].startswith('*Junction 🧭*\n\n*Task added*'))
        self.store.save_send_result({**claim,'outcome':'accepted','provider_id':'wamid.our-first-reply'})
        second=self.event('wamid.second','Junction: Add a task called Second task')
        self.store.route(second);self.run_fixture(plan(action('task.create',title='Second task')))
        reply=self.event('wamid.quote','Rename it to Anchored first task')
        reply['messages'][0]['context']={'id':'wamid.our-first-reply'}
        self.assertIsNone(self.store.route(reply)['oppi_event'])
        self.run_fixture(plan(action('task.update',target=conversation.selector(reference='last'),title='Anchored first task')))
        self.assertEqual(sorted(t['title'] for t in app.state()['tasks'].values()),['Anchored first task','Second task'])
        unknown=self.event('wamid.other-quote','status');unknown['messages'][0]['context']={'id':'wamid.oppi-reply'}
        self.assertEqual(self.store.route(unknown)['route'],'oppi')

    def test_mixed_batch_goes_to_exactly_one_handler_per_message(self):
        packet=self.event('wamid.junction','Junction: Add a task called Check bridge')
        packet['messages'].extend(self.event('wamid.oppi','pending')['messages'])
        result=self.store.route(packet)
        self.assertEqual(result['accepted'],1)
        self.assertEqual([m['id'] for m in result['oppi_event']['messages']],['wamid.oppi'])
        self.assertEqual(len(self.store.status()['messages']),1)


if __name__=='__main__':unittest.main()
