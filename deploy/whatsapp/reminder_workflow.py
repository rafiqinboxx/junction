"""One scheduled Junction-only sender; existing Oppi workflows are untouched."""
from workflow_builder import node,link,http,condition


def build(service, whatsapp, waba='0000000000000000', sender='', phone='0000000000000001'):
    timer=node('Check due reminders','scheduleTrigger',{'rule':{'interval':[{'field':'seconds','secondsInterval':15}]}},[0,0])
    history={'id':__import__('uuid').uuid4().hex,'name':'Read shared inbound activity','type':'n8n-nodes-base.dataTable','typeVersion':1,'position':[60,-200],
        'alwaysOutputData':True,'onError':'continueRegularOutput','parameters':{'operation':'get','resource':'row',
        'dataTableId':{'__rl':True,'mode':'id','value':'REPLACE_INBOUND_TABLE_ID'},'matchType':'anyCondition',
        'filters':{'conditions':[{'keyName':'from_number','condition':'eq','keyValue':sender}]},'returnAll':True}}
    activity=node('Keep authorised activity','code',{'jsCode':r'''
const sender=SENDER,phone=PHONE;
const times=$input.all().filter(x=>x.json.from_number===sender).map(x=>Date.parse(x.json.received_at)/1000).filter(x=>Number.isFinite(x)&&x<=Date.now()/1000+300);
return [{json:times.length?{sender,phone_id:phone,last_user_at:Math.max(...times)}:{}}];
'''.replace('SENDER',__import__('json').dumps(sender)).replace('PHONE',__import__('json').dumps(phone))},[140,-200])
    claim=http(service,'Claim reminder','/reminders/claim','={{ $json }}',[220,0]);claim['parameters']['options']['timeout']=90000
    ready=condition('Reminder is ready','={{ Boolean($json.delivery) }}','true',[440,0])
    closed=condition('Template required','={{ $json.delivery.needs_template }}','true',[660,0])
    audit=node('Read reminder approval','httpRequest',{'url':'https://graph.facebook.com/v26.0/'+waba+'/message_templates?name=junction_reminder_v1&fields=name,status,language,components&limit=100',
        'authentication':'predefinedCredentialType','nodeCredentialType':'whatsAppApi','options':{'timeout':30000,'response':{'response':{'neverError':True}}}},[880,-160],credentials={'whatsAppApi':whatsapp},retryOnFail=True,maxTries=3,waitBetweenTries=1000,onError='continueRegularOutput')
    prepare=node('Prepare reminder template','code',{'jsCode':r'''
const d=$('Claim reminder').first().json.delivery;const raw=$input.first().json;const data=raw.body||raw;
const t=(data.data||[]).find(t=>t.name===d.template_name&&t.language===d.template_language);
const body=t?.components?.find(x=>x.type==='BODY');
const expected='*Junction 🧭*\n\n*Reminder*\n{{1}}\n\nScheduled: {{2}}\n{{3}}\n\nReply to manage this reminder.';
if(t?.status!=='APPROVED'||body?.text!==expected)return [{json:{send:false,message_id:d.message_id,attempt_id:d.attempt_id,outcome:'blocked',provider_id:null,error:'Reminder template is '+(t?.status||'unavailable')+'; no unapproved send attempted.'}}];
const payload={messaging_product:'whatsapp',to:d.recipient,type:'template',template:{name:d.template_name,language:{code:d.template_language},components:[{type:'body',parameters:d.template_parameters.map(text=>({type:'text',text}))}]}};
return [{json:{send:true,payload}}];
'''},[1100,-160])
    free=node('Prepare reminder text','code',{'jsCode':"const d=$('Claim reminder').first().json.delivery;return [{json:{send:true,payload:{messaging_product:'whatsapp',to:d.recipient,type:'text',text:{body:d.reply,preview_url:false}}}}];"},[1100,160])
    approved=condition('Approved for send','={{ $json.send }}','true',[1320,-160])
    recheck=http(service,'Recheck before send','/reminders/recheck',"={{ { message_id: $('Claim reminder').first().json.delivery.message_id, attempt_id: $('Claim reminder').first().json.delivery.attempt_id, payload: $json.payload } }}",[1400,80])
    recheck['parameters']['options']['timeout']=90000
    current=condition('Schedule is still current','={{ $json.send }}','true',[1500,80])
    send=node('Send reminder','httpRequest',{'method':'POST','url':"={{ 'https://graph.facebook.com/v26.0/' + $('Claim reminder').first().json.delivery.phone_number_id + '/messages' }}",
        'authentication':'predefinedCredentialType','nodeCredentialType':'whatsAppApi','sendBody':True,'specifyBody':'json','jsonBody':'={{ $json.payload }}',
        'options':{'timeout':30000,'response':{'response':{'fullResponse':True,'neverError':True}}}},[1540,0],credentials={'whatsAppApi':whatsapp},retryOnFail=False,onError='continueRegularOutput')
    classify=node('Record reminder provider outcome','code',{'jsCode':r'''
const d=$('Claim reminder').first().json.delivery,r=$input.first().json,b=r.body||r.data||r;
const id=b.messages?.[0]?.id||null,s=Number(r.statusCode||r.error?.statusCode||r.error?.httpCode||0),code=Number(b.error?.code||0);
// Retry only a definitive rejected request, never a timeout, missing ID or 5xx.
const transient=[4,80007,130429,131048,131056].includes(code);
const outcome=id?'accepted':s===429||(s>=400&&s<500&&s!==408&&transient)?'retry':s>=400&&s<500&&s!==408?'rejected':'uncertain';
return [{json:{message_id:d.message_id,attempt_id:d.attempt_id,outcome,provider_id:id,error:id?'':(s?'Meta HTTP '+s+' code '+code:'No provider acceptance ID; review before retry')}}];
'''},[1760,0])
    save=http(service,'Save reminder outcome','/reminders/result','={{ $json }}',[1980,0],retry=True)
    nodes=[timer,history,activity,claim,ready,closed,audit,prepare,free,approved,recheck,current,send,classify,save];connections={}
    def edge(a,b,branch=0):
        main=connections.setdefault(a['name'],{'main':[]})['main']
        while len(main)<=branch:main.append([])
        main[branch].append(link(b['name']))
    for a,b in [(timer,history),(history,activity),(activity,claim),(claim,ready),(ready,closed),(closed,audit),(audit,prepare),(prepare,approved),(approved,recheck),(recheck,current),(current,send),(send,classify),(classify,save),(free,recheck)]:edge(a,b)
    edge(closed,free,1);edge(approved,save,1)
    return {'name':'Junction — persistent reminders','nodes':nodes,'connections':connections,
        'settings':{'executionOrder':'v1','timezone':'Asia/Kolkata','saveDataSuccessExecution':'all','saveDataErrorExecution':'all','saveManualExecutions':True,'executionTimeout':150}}
