"""Small, audited tool-free interpretation calls. No task or connector mutations."""
import json
from pathlib import Path
from planning import TEST_WORK
import re
import hashlib

EXTRACTION_VERSION = 6

def message_digest(message):
    return message.get("digest") or hashlib.sha256(message["text"].encode()).hexdigest()


def recent_input(record, old):
    """Changed messages plus two recent anchors; one bounded lookback on demand."""
    excerpts=[e for e in record["excerpts"] if not synthetic_excerpt(e["text"])]
    same_revision=old.get("fingerprint")==record.get("fingerprint")
    used=bool(old.get("lookback_used") and same_revision)
    lookback=bool(old.get("needs_older_context") and not used and same_revision)
    incremental=old.get("version")==EXTRACTION_VERSION and bool(old.get("understanding"))
    known=old.get("known_messages",old.get("reviewed_messages",{}))
    # Older indexed material omitted from the recent window is known, not new.
    # It is read only by an explicit bounded lookback, not replayed on every delta.
    changed=[e for e in excerpts if known.get(e["message_id"]) != message_digest(e)
             and (e["message_id"] in known or e.get("captured_at","")>old.get("processed_at","") or not incremental)]
    selected=excerpts[-16:] if lookback else changed[-8:] if incremental else excerpts[-8:]
    ids={e["message_id"] for e in selected}
    if incremental and not lookback:
        ids.update(e["message_id"] for e in excerpts[-2:])
        selected=[e for e in excerpts if e["message_id"] in ids]
    return selected, {"mode":"bounded_lookback" if lookback else "delta" if incremental else "recent",
                      "lookback_used":lookback or used,
                      "older_indexed_messages_omitted":len(excerpts)-len(selected),
                      "changed_message_ids":[e["message_id"] for e in changed],
                      "rendered_history_partial":record.get("content_limited",True)}


def synthetic_excerpt(text):
    return bool(re.search(r'\bsynthetic\b', text, re.I))


def synthetic_record(record):
    users = [e for e in record.get('excerpts', []) if e.get('author') == 'user']
    return bool(users and all(synthetic_excerpt(e['text']) for e in users))


def tool_free(execute, mode, context):
    run = execute(mode, context)
    if not run.get('process_passed'):
        raise ValueError('The interpretation call did not finish. '+run.get('error','Check the saved runner log. Your draft is retained.'))
    directory = Path(run['output_dir']) if run.get('output_dir') else None
    if not directory: raise ValueError('Interpretation evidence is missing.')
    for line in (directory/'events.jsonl').read_text().splitlines():
        item=json.loads(line).get('item',{})
        if item.get('type') and item['type'] not in {'agent_message','reasoning'}:
            raise ValueError('Interpretation attempted a tool call; its result was not accepted.')
    return json.loads((directory/'response.txt').read_text()), str(directory)


def extraction_input(saved, history=()):
    result=[]
    from chat_history import select_conversations
    candidates=list(dict.fromkeys(saved.get('chat_history_sync',{}).get('latest_ids',[])+list(saved.get('automatic_chats',{}))))
    ranked=select_conversations(saved,[{'id':i,**{k:saved['automatic_chats'][i].get(k,'') for k in ['title','url','project_name']}} for i in candidates if i in saved.get('automatic_chats',{})], __import__('planning').current_time(),limit=24)['selected']
    for selected in ranked:
        ident=selected['id']
        record=saved.get('automatic_chats',{}).get(ident)
        if not record: continue
        from source_eligibility import eligible_chat
        if not eligible_chat(saved,record): continue
        if synthetic_record(record): continue
        old=saved.get('context_extractions',{}).get(ident,{})
        if old.get('fingerprint') == record['fingerprint'] and old.get('version') == EXTRACTION_VERSION and not (old.get('needs_older_context') and not old.get('lookback_used')): continue
        previous=list(old.get('items',[]))
        for row in history:
            if row.get('source',{}).get('url') != record['url'] or not row.get('proposal_id'): continue
            if any(x['title']==row['title'] for x in old.get('resolutions',[])): continue
            item={'title':row['title'],'first_action':row['first_action'],'kind':row.get('proposal_kind','commitment'),'quote':row['source'].get('quote','')}
            if item['quote'] and not any(x['title']==item['title'] for x in previous): previous.append(item)
        selected,window=recent_input(record,old)
        result.append({'id':ident,'title':record['title'],'source_facts':{'current_project_name':record.get('project_name'),'url':record.get('url'),'read_message_ids':record.get('last_read_message_ids',[])},'fingerprint':record['fingerprint'],'window':window,
            'previous_understanding':old.get('understanding'), 'previous_actions':previous,'messages':[
            {'id':e['message_id'],'role':e['author'],'text':e['text'][:6000]+'\n[Middle omitted by bounded extraction window]\n'+e['text'][-6000:] if len(e['text'])>12000 else e['text']} for e in selected]})
        if len(result)==4: break
    return result


def store_extractions(saved, answer, at, inputs=()):
    for row in answer['conversations']:
        record=saved.get('automatic_chats',{}).get(row['id'])
        if not record: continue
        messages={e['message_id']:e for e in record['excerpts']}
        prior=saved.get('context_extractions',{}).get(row['id'],{})
        previous=list(prior.get('items',[]))
        supplied=next((x for x in inputs if x['id']==row['id']),{})
        for old in supplied.get('previous_actions',[]):
            if not any(x['title']==old['title'] for x in previous): previous.append(old)
        resolutions=[]
        for resolved in row.get('resolved',[]):
            source=messages.get(resolved['message_id'])
            if source and source['author']=='user' and resolved['quote'] and resolved['quote'] in source['text'] and any(x['title']==resolved['title'] for x in previous):
                resolutions.append({**resolved,'at':at.isoformat()})
        resolved_titles={x['title'] for x in prior.get('resolutions',[])+resolutions}
        accepted=[]
        for item in row['items']:
            if item['title'] in resolved_titles:continue
            source=messages.get(item['message_id'])
            quote=item['quote'].strip()
            if not source or not quote or quote not in source['text'] or len(item['title'])>180 or TEST_WORK.search(item['title']): continue
            if item['kind']=='commitment' and source['author']!='user': continue
            stable=next((old for old in previous if old['kind']==item['kind'] and old['quote']==quote),None)
            accepted.append({**item,'title':stable['title'] if stable else item['title'],'quote':quote,'source_observed_at':source['captured_at'],
                             'source_updated_at':source.get('source_updated_at')})
        prior=saved.get('context_extractions',{}).get(row['id'],{})
        signatures={(x['message_id'],x['quote']) for x in accepted}
        for old in previous:
            if old['title'] in resolved_titles: continue
            options=[e for e in messages.values() if old['quote'] in e['text'] and (old['kind']!='commitment' or e['author']=='user')]
            if len(options)==1:
                source=options[0]
                if (source['message_id'],old['quote']) not in signatures:
                    accepted.append({**old,'message_id':source['message_id'],'source_observed_at':source['captured_at'],'source_updated_at':source.get('source_updated_at'),'why':old.get('why','An earlier unfinished action retained from a saved plan.')})
        def supported_fact(fact):
            if not isinstance(fact,dict):return None
            source=messages.get(fact.get('message_id'));quote=str(fact.get('quote','')).strip()
            if not source or not quote or quote not in source['text']:return None
            text=str(fact.get('text','')).strip()
            if not text or len(text)>500:return None
            return {'text':text,'message_id':source['message_id'],'quote':quote[:1500],
                    'source_observed_at':source['captured_at'],'source_updated_at':source.get('source_updated_at')}
        proposed=row.get('understanding',{})
        old_understanding=prior.get('understanding',{})
        purpose=supported_fact(proposed.get('purpose')) or supported_fact(old_understanding.get('purpose'))
        decisions=[fact for raw in proposed.get('latest_decisions',[])[:3] if (fact:=supported_fact(raw))]
        # Actions retain their distinct ownership and message evidence; never create tasks here.
        summary={'purpose':purpose,'latest_decisions':decisions,
                 'unfinished_work':accepted,'possible_next_action':accepted[0] if accepted else None}
        reviewed=dict(prior.get('reviewed_messages',{}))
        for message in supplied.get('messages',[]):
            source=messages.get(message['id'])
            if source:reviewed[message['id']]=message_digest(source)
        # Retain a bounded ledger keyed by stable message IDs, not the conversation title.
        reviewed={key:value for key,value in reviewed.items() if key in messages}
        window=supplied.get('window',{})
        saved.setdefault('context_extractions',{})[row['id']]={
            'fingerprint':supplied.get('fingerprint',record['fingerprint']),
            'items':accepted,'version':EXTRACTION_VERSION,'resolutions':prior.get('resolutions',[])+resolutions,
            'omission':row['omission'],'processed_at':at.isoformat(),'understanding':summary,
            'reviewed_messages':reviewed,'known_messages':{e['message_id']:message_digest(e) for e in record['excerpts']},'input_window':window,
            'needs_older_context':bool(row.get('needs_older_context')),
            'lookback_used':bool(window.get('lookback_used')),
            'context_gap':'Older content requested but the bounded saved-message lookback was exhausted.' if row.get('needs_older_context') and window.get('lookback_used') else None}
