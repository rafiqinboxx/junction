"""Default Junction routing, with exact Oppi aliases and persisted quote origins."""
from workflow_builder import node,condition,link,writable

CANDIDATE=r'''
// Only complete standalone commands bypass Junction. Quotes always need an ID lookup.
return $input.all().map((item,index)=>{
 const e=item.json;
 const standalone=text=>/^(?:status\??|(?:pending|any updates)\s*\?*)$/i.test(String(text||'').trim().replace(/\s+/g,' '));
 const candidate=Boolean((e.statuses||[]).length || (e.messages||[]).some(m=>
   Boolean(m.context?.id) || !standalone(m.text?.body)));
 return {json:{...e,_junction_candidate:candidate},pairedItem:{item:index}};
});
'''


def mark_origins(previous,source,branch=''):
    return '''
const items=$input.all();
const ids=new Set(items.map(x=>x.json.provider_message_id).filter(x=>typeof x==='string'&&x));
const inbound=new Set(items.map(x=>x.json.message_id).filter(x=>typeof x==='string'&&x));
const failed=items.some(x=>x.error||x.json.error);
return $('''+repr(previous)+''').all('''+branch+''').map((item,index)=>{
 const e=item.json, evidence=[...(e._oppi_quotes||[])];
 for(const m of e.messages||[])if(m.context?.id&&ids.has(m.context.id))evidence.push({provider_id:m.context.id,source:'''+repr(source)+'''});
 const handled=[...(e._oppi_inbound_ids||[]),...(e.messages||[]).filter(m=>inbound.has(m.id)).map(m=>m.id)];
 return {json:{...e,_oppi_quotes:evidence,_oppi_inbound_ids:handled,_oppi_quote_lookup_failed:Boolean(e._oppi_quote_lookup_failed||failed)},pairedItem:{item:0}};
});
'''


def lookup(name,table,previous,position,branch=''):
    # One batch query per table. Always-output plus explicit source batching
    # retains every quoted message even when none of the IDs exists in a table.
    return {'id':__import__('uuid').uuid4().hex,'name':name,'type':'n8n-nodes-base.dataTable','typeVersion':1,
            'position':position,'executeOnce':True,'alwaysOutputData':True,'retryOnFail':True,'maxTries':3,'waitBetweenTries':1000,
            'onError':'continueRegularOutput','parameters':{'operation':'get','resource':'row',
                'dataTableId':{'__rl':True,'mode':'id','value':table},'matchType':'anyCondition',
                'filters':{'conditions':[{'keyName':'provider_message_id','condition':'isNotEmpty','keyValue':''}]},'returnAll':True}}


def build(existing):
    result=writable(existing);names={n['name']:n for n in result['nodes']}
    for name in ['Junction routing candidate','Ordinary Oppi command','Route Junction or Oppi']:
        assert name in names
    names['Junction routing candidate']['parameters']['jsCode']=CANDIDATE
    x,y=names['Route Junction or Oppi']['position']
    quoted=condition('Quoted message?','={{ ($json.messages || []).some(m => Boolean(m.context?.id)) }}','true',[x-240,y+240])
    interactive=lookup('Find Oppi reply IDs','REPLACE_INBOUND_TABLE_ID',quoted['name'],[x,y+240],'0')
    interactive['parameters']['filters']={'conditions':[]}
    first=node('Keep interactive quote origins','code',{'jsCode':mark_origins('Ordinary Oppi command','oppi_interactive','1')},[x+240,y+240])
    scheduled=lookup('Find Oppi alert IDs','REPLACE_ALERT_TABLE_ID',first['name'],[x+480,y+240])
    second=node('Keep scheduled quote origins','code',{'jsCode':mark_origins(quoted['name'],'oppi_scheduled','0')},[x+720,y+240])
    for item in [quoted,interactive,first,scheduled,second]:
        if item['name'] in names:
            target=names[item['name']]
            if item['name']==quoted['name']:
                assert target['parameters']['conditions']['conditions'][0]['leftValue']==item['parameters']['conditions']['conditions'][0]['leftValue']
            else:target['parameters']=item['parameters']
        else:result['nodes'].append(item)
    result['connections']['Ordinary Oppi command']['main'][1]=[link(interactive['name'])]
    result['connections'][quoted['name']]={'main':[[link(scheduled['name'])],[link('Route Junction or Oppi')]]}
    for a,b in [(interactive,first),(first,quoted),(scheduled,second)]:result['connections'][a['name']]={'main':[[link(b['name'])]]}
    result['connections'][second['name']]={'main':[[link('Route Junction or Oppi')]]}
    for before in existing['nodes']:
        if before['name'] not in ['Junction routing candidate',quoted['name'],interactive['name'],first['name'],scheduled['name'],second['name']]:
            assert before==next(n for n in result['nodes'] if n['id']==before['id'])
    return result
