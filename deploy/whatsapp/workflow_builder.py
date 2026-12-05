"""Focused shared-router patch plus one Junction-only reply workflow."""
import copy
import uuid

BASE = 'http://junction-whatsapp-checkpoint:8789'
MARKER = 'Junction routing candidate'


def node(name, kind, parameters, position, **extra):
    versions = {'httpRequest': 4.2, 'whatsApp': 1.1, 'scheduleTrigger': 1.2, 'if': 2.2, 'code': 2}
    return {'id': str(uuid.uuid4()), 'name': name, 'type': 'n8n-nodes-base.' + kind,
            'typeVersion': versions[kind], 'position': position, 'parameters': parameters, **extra}


def link(target):
    return {'node': target, 'type': 'main', 'index': 0}


def http(service, name, path, body, position, retry=False):
    return node(name, 'httpRequest', {'method': 'POST', 'url': BASE + path,
        'authentication': 'genericCredentialType', 'genericAuthType': 'httpHeaderAuth',
        'sendBody': True, 'specifyBody': 'json', 'jsonBody': body,
        'options': {'timeout': 10000}}, position,
        credentials={'httpHeaderAuth': service}, retryOnFail=retry, maxTries=3, waitBetweenTries=1000)


def condition(name, expression, operation, position):
    return node(name, 'if', {'conditions': {
        'options': {'caseSensitive': True, 'leftValue': '', 'typeValidation': 'strict', 'version': 2},
        'conditions': [{'id': str(uuid.uuid4()), 'leftValue': expression, 'rightValue': True,
                        'operator': {'type': 'boolean', 'operation': operation, 'singleValue': True}}],
        'combinator': 'and'}, 'options': {}}, position)


def writable(workflow):
    return {key: copy.deepcopy(workflow[key]) for key in ['name', 'nodes', 'connections', 'settings', 'staticData'] if key in workflow}


def build_shared(existing, service):
    """Keep original nodes/branches; replace one edge with an Oppi-first router."""
    original = copy.deepcopy(existing)
    if any(n['name'] == MARKER for n in original['nodes']):
        raise ValueError('The Junction router is already present.')
    names = {n['name']: n for n in original['nodes']}
    for required in ['Settings', 'Parse Incoming Message', 'WhatsApp Message Received', 'Send WhatsApp Reply']:
        if required not in names:raise ValueError('Unexpected inbound workflow shape: ' + required)
    if len([n for n in original['nodes'] if n['type'] == 'n8n-nodes-base.whatsAppTrigger']) != 1:
        raise ValueError('Expected one existing WhatsApp trigger.')
    main = original['connections']['Settings']['main'][0]
    if len([e for e in main if e['node'] == 'Parse Incoming Message']) != 1:
        raise ValueError('Expected one Settings-to-parser edge.')
    x,y = names['Settings']['position']
    label = node(MARKER,'code',{'jsCode': '''
return $input.all().map((item,index)=>{
 const e=item.json;
 const candidate=Boolean((e.statuses||[]).length || (e.messages||[]).some(m=>
   /^\\s*junction\\s*:/i.test(String(m.text?.body||'')) || Boolean(m.context?.id)));
 return {json:{...e,_junction_candidate:candidate},pairedItem:{item:index}};
});
'''},[x+220,y+500])
    bypass=condition('Ordinary Oppi command','={{ $json._junction_candidate }}','false',[x+460,y+500])
    route=http(service,'Route Junction or Oppi','/route','={{ $json }}',[x+700,y+650],retry=True)
    restore=node('Continue original Oppi handling','code',{'jsCode': '''
return $input.all().flatMap((item,index)=>item.json.oppi_event
 ? [{json:item.json.oppi_event,pairedItem:{item:index}}] : []);
'''},[x+940,y+650])
    incoming=writable(original);incoming['nodes'].extend([label,bypass,route,restore])
    incoming['connections']['Settings']['main'][0]=[link(MARKER) if e['node']=='Parse Incoming Message' else e for e in main]
    incoming['connections'][MARKER]={'main':[[link(bypass['name'])]]}
    incoming['connections'][bypass['name']]={'main':[[link('Parse Incoming Message')],[link(route['name'])]]}
    incoming['connections'][route['name']]={'main':[[link(restore['name'])]]}
    incoming['connections'][restore['name']]={'main':[[link('Parse Incoming Message')]]}
    send_credential=names['Send WhatsApp Reply']['credentials']['whatsAppApi']
    timer=node('Check Junction replies','scheduleTrigger',{'rule':{'interval':[{'field':'seconds','secondsInterval':15}]}},[0,0])
    claim=http(service,'Claim reply','/outbox/claim','{}',[240,0])
    ready=condition('Reply is ready','={{ Boolean($json.delivery) }}','true',[480,0])
    send=node('Send Junction reply','whatsApp',{'operation':'send',
        'phoneNumberId':'={{ $json.delivery.phone_number_id }}','recipientPhoneNumber':'={{ $json.delivery.recipient }}',
        'textBody':'={{ $json.delivery.reply }}','additionalFields':{'previewUrl':False}},[720,0],
        credentials={'whatsAppApi':send_credential},retryOnFail=False,onError='continueRegularOutput')
    classify=node('Record provider outcome','code',{'jsCode': '''
const a=$('Claim reply').first().json.delivery,r=$input.first().json,b=r.body||r.data||r;
const id=b.messages?.[0]?.id||null,s=Number(r.error?.statusCode||r.error?.httpCode||r.statusCode||0);
const outcome=id?'accepted':(s>=400&&s<500&&s!==408?'rejected':'uncertain');
return [{json:{message_id:a.message_id,attempt_id:a.attempt_id,outcome,provider_id:id,
 error:id?'':(s?'Provider HTTP '+s:'No acceptance ID; reconcile before retry')}}];
'''},[960,0])
    save=http(service,'Save reply outcome','/outbox/result','={{ $json }}',[1200,0],retry=True)
    outgoing={'name':'Junction — WhatsApp replies (checkpoint)','nodes':[timer,claim,ready,send,classify,save],
        'connections':{},'settings':{'executionOrder':'v1','timezone':'Asia/Kolkata','saveDataErrorExecution':'all',
        'saveDataSuccessExecution':'none','saveManualExecutions':True,'executionTimeout':30}}
    for a,b in [(timer,claim),(claim,ready),(ready,send),(send,classify),(classify,save)]:
        outgoing['connections'][a['name']]={'main':[[link(b['name'])]]}
    outgoing['connections'][ready['name']]['main'].append([])
    for old in original['nodes']:assert next(n for n in incoming['nodes'] if n['id']==old['id'])==old
    return incoming,outgoing
