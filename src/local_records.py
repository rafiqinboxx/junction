"""Recoverable user-instructed project/note operations through local services."""
import copy
import uuid
from planning import normalize


def change_note(saved, value, at):
    """Plain scratchpad writes. Never creates, edits or removes a linked task."""
    operation = value.get('action', 'create')
    if operation == 'create':
        text = value.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 15000:
            raise ValueError('Write a note of up to 15,000 characters.')
        request_id = value.get('request_id')
        prior = next((n for n in saved.get('captures', []) if request_id and n.get('request_id') == request_id), None)
        if prior:
            if prior['text'] != text.strip():raise ValueError('This save reference belongs to different note text.')
            return {'reply':'Note already saved.', 'note_id':prior['id']}
        note = {'id':uuid.uuid4().hex, 'text':text.strip(), 'at':at.isoformat(), 'origin':'user', 'scratchpad':True}
        if request_id:note['request_id'] = request_id
        saved.setdefault('captures', []).append(note)
        return {'reply':'Note saved.', 'note_id':note['id']}
    if value.get('kind') not in {'capture','project_note'}:
        raise ValueError('Choose a saved note.')
    storage = 'captures' if value['kind'] == 'capture' else 'notes'
    note = next((n for n in saved.get(storage, []) if n['id'] == value.get('id')), None)
    if not note or storage == 'notes' and note.get('origin') != 'user':
        raise ValueError('This note is unavailable.')
    if operation == 'edit':
        if note.get('deleted_at'):raise ValueError('This note was deleted. Undo its deletion before editing.')
        if value.get('revision') != (note.get('updated_at') or note.get('at')):
            raise ValueError('This note changed in another tab. Your text is retained; reopen the saved note before replacing it.')
        text = value.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 15000:
            raise ValueError('Write a note of up to 15,000 characters.')
        note.update(text=text.strip(), updated_at=at.isoformat())
        return {'reply':'Note saved.', 'note_id':note['id']}
    if operation == 'delete':
        note.setdefault('deleted_at', at.isoformat())
        return {'reply':'Note deleted.', 'note_undo':{'id':note['id'], 'kind':value['kind'], 'at':note['deleted_at']}}
    if operation == 'undo':
        if not note.get('deleted_at') or note['deleted_at'] != value.get('at'):
            raise ValueError('This note deletion changed.')
        note.pop('deleted_at')
        return {'reply':'Note restored.', 'note_id':note['id']}
    raise ValueError('Choose Save, Delete note or Undo. Notes do not automatically become tasks.')


def notes(saved):
    return [{**n,'kind':'note','storage':storage,'title':n.get('title') or n.get('text','')[:180]}
            for storage in ['captures','notes'] for n in saved.get(storage,[])
            if not n.get('deleted_at') and (storage=='captures' or n.get('origin')=='user')]


def project_undo(saved):
    for turn in reversed(list(saved.get('conversation_turns',{}).values())):
        snapshots=[item['project'] for out in turn.get('outcomes',[]) for item in out.get('undo',[]) if 'project' in item]
        if snapshots and all(saved.get('projects',{}).get(p['id'],{}).get('deleted_at') for p in snapshots):
            return {'turn_id':turn['id'],'title':', '.join(p['name'] for p in snapshots)}
    return None


def action(saved, tool, args, at, selection):
    from conversation import resolve, brief, Clarify
    kind, operation = tool.split('.')
    if kind=='note' and operation=='create':
        text=(args.get('text') or '').strip()
        if not text:raise Clarify('What should I save in the note?','text')
        record={'id':uuid.uuid4().hex,'title':args.get('title') or '', 'text':text,'at':at.isoformat(),'origin':'user'}
        saved.setdefault('captures',[]).append(record)
        return {'reply':'Saved note “'+(record['title'] or text[:70])+'”.','entities':[brief({**record,'title':record['title'] or text[:180]},'note')]}
    targets=[]
    excluded=[]
    if kind=='project' and operation=='delete_scope':
        for target in args.get('exclude',[]):excluded.extend(r['id'] for r in resolve(saved,target,kind,at,selection,many=True))
        if args.get('include_created') is False:excluded.extend(selection.get('_created_project_ids',[]))
    for target in args.get('targets',[args.get('target')]):
        targets.extend(resolve(saved,target,kind,at,selection,many=True))
    targets=list({r['id']:r for r in targets if r['id'] not in excluded}.values());undo=[];refs=[];replies=[]
    for record in targets:
        if kind=='project':
            real=saved['projects'][record['id']]
            if operation in ['delete','delete_scope']:
                undo.append({'project':copy.deepcopy(real)})
                real.update(deleted_at=at.isoformat(),updated_at=at.isoformat())
                replies.append('Archived project “'+real['name']+'”. Its instructions and linked tasks are preserved.')
            elif operation=='restore':
                real.pop('deleted_at',None);real['updated_at']=at.isoformat();replies.append('Restored project “'+real['name']+'”.')
        else:
            storage=record['storage'];real=next(n for n in saved[storage] if n['id']==record['id'])
            if operation=='delete':
                undo.append({'note':copy.deepcopy(real),'storage':storage});real['deleted_at']=at.isoformat();replies.append('Deleted note “'+record['title']+'”.')
            elif operation=='restore':
                real.pop('deleted_at',None);replies.append('Restored note “'+record['title']+'”.')
            elif operation=='update':
                for key in ['text','title']:
                    if args.get(key) is not None:real[key]=args[key]
                real['updated_at']=at.isoformat();replies.append('Updated note “'+(real.get('title') or real.get('text','')[:70])+'”.')
            else:replies.append('Found note “'+record['title']+'”.')
        refs.append(brief({**real,'title':real.get('name') or real.get('title') or real.get('text','')[:180]},kind))
    return {'reply':'\n'.join(replies) or 'No matching independent records to change.','entities':refs,'undo':undo,**({'scope':{'archived_ids':[r['id'] for r in targets],'retained_ids':list(dict.fromkeys(excluded))}} if operation=='delete_scope' else {})}
