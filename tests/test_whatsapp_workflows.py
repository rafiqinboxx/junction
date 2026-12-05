import copy,json,shutil,subprocess,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'deploy/whatsapp'))
from workflow_builder import build_shared,MARKER


def original():
    def n(name,kind,**kw):return {'id':name,'name':name,'type':'n8n-nodes-base.'+kind,'typeVersion':1,'position':[0,0],**kw}
    return {'name':'Oppi — WhatsApp Updates v1','nodes':[
        n('WhatsApp Message Received','whatsAppTrigger',credentials={'whatsAppTriggerApi':{'id':'old-trigger'}}),
        n('Settings','set',parameters={'unchanged':True}),n('Parse Incoming Message','code',parameters={'jsCode':'original aliases'}),
        n('Send WhatsApp Reply','whatsApp',credentials={'whatsAppApi':{'id':'old-send','name':'Existing'}}),
        n('Extract Delivery Receipts','code')],
        'connections':{'Settings':{'main':[[{'node':'Parse Incoming Message','type':'main','index':0},
            {'node':'Extract Delivery Receipts','type':'main','index':0}]]}},'settings':{'executionOrder':'v1'}}


class WorkflowTests(unittest.TestCase):
    def test_single_trigger_and_every_existing_node_are_preserved(self):
        before=original();snapshot=copy.deepcopy(before)
        incoming,outgoing=build_shared(before,{'id':'new-service','name':'Junction backend'})
        self.assertEqual(before,snapshot)
        self.assertEqual(incoming['nodes'][:len(before['nodes'])],before['nodes'])
        self.assertEqual(len(incoming['nodes']),len(before['nodes'])+4)
        self.assertEqual(sum(n['type'].endswith('.whatsAppTrigger') for n in incoming['nodes']),1)
        self.assertEqual(sum(n['type'].endswith('.whatsAppTrigger') for n in outgoing['nodes']),0)
        self.assertIn({'node':'Extract Delivery Receipts','type':'main','index':0},incoming['connections']['Settings']['main'][0])
        self.assertEqual(incoming['connections']['Ordinary Oppi command']['main'][0][0]['node'],'Parse Incoming Message')
        send=next(n for n in outgoing['nodes'] if n['type'].endswith('.whatsApp'))
        self.assertEqual(send['credentials']['whatsAppApi']['id'],'old-send');self.assertFalse(send['retryOnFail'])
        self.assertNotIn('accessToken',json.dumps([incoming,outgoing]))
        with self.assertRaises(ValueError):build_shared(incoming,{'id':'new-service'})

    def test_automatic_retries_are_limited_to_idempotent_backend_requests(self):
        incoming,outgoing=build_shared(original(),{'id':'service'})
        for w in [incoming,outgoing]:
            for n in w['nodes']:
                if n['type'].endswith('.httpRequest'):
                    self.assertEqual(n['retryOnFail'],n['name']!='Claim reply')
                    self.assertEqual(n['credentials']['httpHeaderAuth']['id'],'service')

    @unittest.skipUnless(shutil.which('node'),'Node is needed to execute actual n8n routing code')
    def test_plain_oppi_commands_bypass_backend_but_prefix_and_quotes_are_checked(self):
        incoming,_=build_shared(original(),{'id':'service'})
        code=next(n for n in incoming['nodes'] if n['name']==MARKER)['parameters']['jsCode']
        events=[{'messages':[{'text':{'body':'status'}}]},
                {'messages':[{'text':{'body':'Junction: Create a task'}}]},
                {'messages':[{'text':{'body':'Rename it'},'context':{'id':'prior'}}]},
                {'statuses':[{'status':'delivered'}]}]
        script='const p=JSON.parse(require("fs").readFileSync(0,"utf8")); const result=new Function("$input",p.code)({all:()=>p.events.map(json=>({json}))}); console.log(JSON.stringify(result.map(x=>x.json._junction_candidate)));'
        result=subprocess.run(['node','-e',script],input=json.dumps({'code':code,'events':events}),text=True,capture_output=True,check=True)
        self.assertEqual(json.loads(result.stdout),[False,True,True,True])
