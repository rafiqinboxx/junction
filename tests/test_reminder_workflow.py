import json,subprocess,unittest
from reminder_workflow import build

class ReminderWorkflow(unittest.TestCase):
    def test_runner_schema_matches_host_tools(self):
        from pathlib import Path
        from conversation import schema
        self.assertEqual(json.loads((Path(__file__).resolve().parents[1]/'config/interpret.schema.json').read_text()),schema())
    def evaluate(self,node,payload,delivery):
        script='const p=JSON.parse(require("fs").readFileSync(0,"utf8"));const f=new Function("$input","$",p.code);console.log(JSON.stringify(f({first:()=>({json:p.payload})},()=>({first:()=>({json:{delivery:p.delivery}})}))));'
        return json.loads(subprocess.check_output(['node','-e',script],input=json.dumps({'code':node['parameters']['jsCode'],'payload':payload,'delivery':delivery}),text=True))[0]['json']
    def test_approval_gate_uses_exact_template_body_and_rejects_pending(self):
        w=build({'id':'private-service'},{'id':'existing-whatsapp'});nodes={n['name']:n for n in w['nodes']}
        delivery={'message_id':'reminder:one','attempt_id':'a','template_name':'junction_reminder_v1','template_language':'en_US','template_parameters':['Prepare interview','3 Dec 2026 · 8:00 am IST','Requested by you.'],'recipient':'919000000001'}
        body='*Junction 🧭*\n\n*Reminder*\n{{1}}\n\nScheduled: {{2}}\n{{3}}\n\nReply to manage this reminder.'
        t={'name':'junction_reminder_v1','language':'en_US','status':'PENDING','components':[{'type':'BODY','text':body}]}
        self.assertFalse(self.evaluate(nodes['Prepare reminder template'],{'data':[t]},delivery)['send'])
        t['status']='APPROVED';self.assertTrue(self.evaluate(nodes['Prepare reminder template'],{'data':[t]},delivery)['send'])
        t['components'][0]['text']='Another template';self.assertFalse(self.evaluate(nodes['Prepare reminder template'],{'data':[t]},delivery)['send'])
    def test_provider_ambiguity_is_not_blindly_retried(self):
        n=next(n for n in build({'id':'s'},{'id':'w'})['nodes'] if n['name']=='Record reminder provider outcome');d={'message_id':'x','attempt_id':'a'}
        for payload,outcome in [({'statusCode':429,'body':{'error':{'code':130429}}},'retry'),({'statusCode':500},'uncertain'),({},'uncertain'),({'statusCode':400,'body':{'error':{'code':131047}}},'rejected'),({'body':{'messages':[{'id':'provider'}]}},'accepted')]:
            self.assertEqual(self.evaluate(n,payload,d)['outcome'],outcome)
    def test_sender_has_no_automatic_transport_retry_or_new_inbound_trigger(self):
        w=build({'id':'s'},{'id':'w'});send=next(n for n in w['nodes'] if n['name']=='Send reminder')
        self.assertFalse(send['retryOnFail']);self.assertFalse(any(n['type'].endswith('whatsAppTrigger') for n in w['nodes']))
