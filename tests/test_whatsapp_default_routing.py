import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'deploy/whatsapp'))
from default_routing_workflow import CANDIDATE,mark_origins,build
import test_whatsapp_checkpoint as checkpoint_fixture
from test_conversation import action,plan
from test_whatsapp_workflows import original
from workflow_builder import build_shared
import dashboard as app
import conversation
from whatsapp_checkpoint import Store,oppi_command


class DefaultRouting(unittest.TestCase):
    tearDown=checkpoint_fixture.CheckpointTests.tearDown
    event=checkpoint_fixture.CheckpointTests.event
    run_fixture=checkpoint_fixture.CheckpointTests.run_fixture
    def setUp(self):
        checkpoint_fixture.CheckpointTests.setUp(self);self.settings['default_handler']='junction'

    # Inherited old-mode tests intentionally run in the original class only.
    def test_plain_creation_and_unquoted_followups_share_one_context(self):
        self.store.route(self.event('plain-add','Add a task called Natural task'))
        self.run_fixture(plan(action('task.create',title='Natural task')))
        ident=next(iter(app.state()['tasks']))
        self.store.route(self.event('plain-edit','Rename it to Natural task renamed'))
        self.run_fixture(plan(action('task.update',target=conversation.selector(reference='last'),title='Natural task renamed')))
        self.assertEqual(app.state()['tasks'][ident]['title'],'Natural task renamed')
        self.store.route(self.event('plain-move','Move it to tomorrow'))
        self.run_fixture(plan(action('task.reschedule',targets=[conversation.selector(reference='last')],when='tomorrow')))
        self.assertEqual(len(app.state()['tasks']),1)
        self.assertEqual(len(app.state().get('conversation_channels',{})),1)

    def test_only_exact_legacy_aliases_go_to_oppi(self):
        for i,text in enumerate(['status',' Status ','pending','PENDING?','any updates??']):
            self.assertEqual(self.store.route(self.event('exact-'+str(i),text))['route'],'oppi')
        for i,text in enumerate(['show pending tasks','check the status of Workshop announcement','rename status to report','Junction: status']):
            self.assertIsNone(self.store.route(self.event('long-'+str(i),text))['oppi_event'])

    def test_oppi_interactive_and_scheduled_quotes_override_prefix_and_branding(self):
        for i,source in enumerate(['oppi_interactive','oppi_scheduled']):
            e=self.event('quote-oppi-'+str(i),'Junction: cancel it')
            provider='provider-oppi-'+str(i);e['messages'][0]['context']={'id':provider}
            e['_oppi_quotes']=[{'provider_id':provider,'source':source}]
            self.assertEqual(self.store.route(e)['route'],'oppi')
            restarted=Store(self.settings);restarted.init()
            again=self.event('quote-oppi-again-'+str(i),'Tell me more')
            again['messages'][0]['context']={'id':provider}
            self.assertEqual(restarted.route(again)['route'],'oppi')
        self.assertFalse(self.store.status()['messages'])

    def test_known_junction_quote_overrides_exact_oppi_word(self):
        self.store.route(self.event('quoted-task','Add a task called Quote anchor'))
        self.run_fixture(plan(action('task.create',title='Quote anchor')))
        claim=self.store.claim_reply()['delivery'];self.store.save_send_result({**claim,'outcome':'accepted','provider_id':'junction-provider'})
        e=self.event('quote-status','status');e['messages'][0]['context']={'id':'junction-provider'}
        self.assertEqual(self.store.route(e)['accepted'],1)
        self.assertIsNone(self.store.route(e)['oppi_event'])

    def test_unknown_quote_cannot_act_on_an_unrelated_current_entity(self):
        e=self.event('unknown-quote','Cancel it');e['messages'][0]['context']={'id':'unidentified-provider'}
        self.store.route(e)
        with patch.object(app,'route_result') as route:
            self.assertFalse(self.store.process_next());route.assert_not_called()
        result=self.store.claim_reply()['delivery']['reply']
        self.assertIn('*One detail needed*',result)
        self.assertIn("can't identify",result)

    def test_routing_decision_does_not_change_on_a_transport_retry(self):
        self.settings['default_handler']='oppi';packet=self.event('old-delivery','Rename it')
        self.assertEqual(self.store.route(packet)['route'],'oppi')
        self.settings['default_handler']='junction'
        self.assertEqual(self.store.route(packet)['route'],'oppi')
        self.assertFalse(self.store.status()['messages'])

    def test_an_old_oppi_inbound_replay_cannot_execute_as_a_new_junction_action(self):
        e=self.event('oppi-handled-before-cutover','Rename it to Wrong task')
        e['_oppi_inbound_ids']=['oppi-handled-before-cutover']
        self.assertEqual(self.store.route(e)['route'],'oppi')
        e.pop('_oppi_inbound_ids')
        self.assertEqual(self.store.route(e)['route'],'oppi')
        self.assertFalse(self.store.status()['messages'])

    def test_failed_history_lookup_does_not_execute_an_unclassified_new_request(self):
        e=self.event('history-unavailable','Add a task called Do not duplicate')
        e['_oppi_quote_lookup_failed']=True;self.store.route(e)
        with patch.object(app,'route_result') as route:
            self.assertFalse(self.store.process_next());route.assert_not_called()
        self.assertIn('*Could not complete*',self.store.claim_reply()['delivery']['reply'])

class Workflow(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_exact_alias_rules_match_in_python_and_n8n(self):
        texts=['status','status?','pending','PENDING?','any updates??','status report','pending tasks','Junction: status','rename it','move it to tomorrow','Cancel it.']
        script='const p=JSON.parse(require("fs").readFileSync(0,"utf8"));const a=new Function("$input",p.code)({all:()=>p.texts.map(t=>({json:{messages:[{text:{body:t}}]}}))});console.log(JSON.stringify(a.map(x=>x.json._junction_candidate)));'
        value=subprocess.run(['node','-e',script],input=json.dumps({'code':CANDIDATE,'texts':texts}),capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(value.stdout),[not oppi_command(t) for t in texts])

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_empty_ledger_lookup_retains_every_quoted_input(self):
        events=[{'messages':[{'id':'a','context':{'id':'unknown'}}]}, {'messages':[{'id':'b','context':{'id':'oppi'}}]}]
        code=mark_origins('Quoted message?','oppi_interactive','0')
        script='const p=JSON.parse(require("fs").readFileSync(0,"utf8"));const f=new Function("$input","$",p.code);console.log(JSON.stringify([[],[{json:{provider_message_id:"oppi"}}]].map(rows=>f({all:()=>rows},()=>({all:()=>p.events.map(json=>({json}))})))));'
        value=subprocess.run(['node','-e',script],input=json.dumps({'code':code,'events':events}),capture_output=True,text=True,check=True)
        empty,matched=json.loads(value.stdout)
        self.assertEqual(len(empty),2);self.assertTrue(all(not x['json']['_oppi_quotes'] for x in empty))
        self.assertEqual(matched[1]['json']['_oppi_quotes'],[{'provider_id':'oppi','source':'oppi_interactive'}])

    def test_templates_senders_commands_and_delivery_logic_are_unchanged(self):
        old,_=build_shared(original(),{'id':'service'});new=build(old)
        for n in old['nodes']:
            if n['name']!='Junction routing candidate':self.assertEqual(n,next(x for x in new['nodes'] if x['id']==n['id']))
        self.assertEqual(len(new['nodes']),len(old['nodes'])+5)
        self.assertEqual(build(new),new)
        self.assertEqual(new['connections']['Ordinary Oppi command']['main'][0],old['connections']['Ordinary Oppi command']['main'][0])
        for name in ['Find Oppi reply IDs','Find Oppi alert IDs']:
            node=next(n for n in new['nodes'] if n['name']==name)
            self.assertTrue(node['executeOnce']);self.assertTrue(node['alwaysOutputData'])


if __name__=='__main__':unittest.main()
