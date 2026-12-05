#!/usr/bin/env python3
"""Generate inactive standalone imports from credential-free workflow builders."""
from pathlib import Path
import json
import sys
import uuid
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'deploy/whatsapp'))
from workflow_builder import node, link, http, build_shared
from reminder_workflow import build as reminders


def exports():
    service = {'id':'REPLACE_BACKEND_CREDENTIAL','name':'Junction backend header'}
    whatsapp = {'id':'REPLACE_WHATSAPP_CREDENTIAL','name':'Your WhatsApp account'}
    # Minimal fictional shape supplies the existing outgoing builder. No Oppi
    # workflow data, credentials or nodes are imported into the output.
    shell = {'name':'Builder fixture','nodes':[
        node('Settings','code',{'jsCode':'return $input.all();'},[0,0]),
        node('Parse Incoming Message','code',{'jsCode':'return $input.all();'},[200,0]),
        {'id':'fictional-trigger','name':'WhatsApp Message Received','type':'n8n-nodes-base.whatsAppTrigger','typeVersion':1,'position':[0,0],'parameters':{'updates':['messages']}},
        node('Send WhatsApp Reply','whatsApp',{},[400,0],credentials={'whatsAppApi':whatsapp})],
        'connections':{'Settings':{'main':[[link('Parse Incoming Message')]]}},'settings':{}}
    _, replies = build_shared(shell, service)
    replies['name'] = 'Junction — standalone replies'
    trigger = {'id':str(uuid.uuid4()),'name':'WhatsApp incoming','type':'n8n-nodes-base.whatsAppTrigger','typeVersion':1,
               'position':[0,0],'parameters':{'updates':['messages']},
               'credentials':{'whatsAppTriggerApi':{'id':'REPLACE_TRIGGER_CREDENTIAL','name':'Your WhatsApp trigger account'}}}
    normal = node('Normalize Meta event','code',{'jsCode':"""
const rows=[];
for (const item of $input.all()) {
 const body=item.json.body||item.json;
 const values=body.entry?body.entry.flatMap(e=>(e.changes||[]).map(c=>c.value)): [body];
 for(const value of values)if(value?.metadata?.phone_number_id&&(value.messages||value.statuses))rows.push({json:value});
}
return rows;
"""},[240,0])
    route = http(service,'Commit inbound and receipts','/route','={{ $json }}',[480,0],retry=True)
    inbound={'name':'Junction — standalone inbound','nodes':[trigger,normal,route],
             'connections':{trigger['name']:{'main':[[link(normal['name'])]]},normal['name']:{'main':[[link(route['name'])]]}},
             'settings':{'executionOrder':'v1','timezone':'Asia/Kolkata','saveDataSuccessExecution':'none','saveDataErrorExecution':'none'}}
    reminder = reminders(service,whatsapp,waba='REPLACE_WABA_ID',sender='',phone='')
    reminder['name'] = 'Junction — standalone reminders'
    # Native ingress already records activity in wa_sessions. No shared Oppi
    # activity table is necessary on a dedicated Junction number.
    omit={'Read shared inbound activity','Keep authorised activity'}
    reminder['nodes']=[n for n in reminder['nodes'] if n['name'] not in omit]
    reminder['connections']={k:v for k,v in reminder['connections'].items() if k not in omit}
    reminder['connections']['Check due reminders']={'main':[[link('Claim reminder')]]}
    next(n for n in reminder['nodes'] if n['name']=='Claim reminder')['parameters']['jsonBody']='{}'
    result={'inbound.json':inbound,'replies.json':replies,'reminders.json':reminder}
    for workflow in result.values():
        workflow['active']=False
        workflow['settings'].update(saveDataSuccessExecution='none',saveDataErrorExecution='none',saveManualExecutions=False)
        for n in workflow['nodes']:
            params=n['parameters']
            if 'url' in params:params['url']=params['url'].replace('http://junction-whatsapp-checkpoint:8789','http://junction:8789')
        # Stable public IDs make regeneration reviewable.
        for n in workflow['nodes']:
            n['id']=str(uuid.uuid5(uuid.NAMESPACE_URL,workflow['name']+':'+n['name']))
            for index, condition in enumerate(n.get('parameters',{}).get('conditions',{}).get('conditions',[])):
                condition['id']=str(uuid.uuid5(uuid.NAMESPACE_URL,workflow['name']+':'+n['name']+':condition:'+str(index)))
    return result


if __name__=='__main__':
    for name, data in exports().items():
        (ROOT/'n8n'/name).write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n')
    print('Wrote three inactive imports. Assign your own credentials and identifiers before activation.')
