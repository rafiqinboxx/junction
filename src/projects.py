"""Explicit, stable project identities; evidence-backed context associations."""
import re
from uuid import uuid4, uuid5, NAMESPACE_URL
from planning import normalize


def ensure_projects(saved):
    projects = saved.setdefault('projects', {})
    if not saved.get('projects_migrated'):
        for old in saved.get('project_instructions', {}).values():
            name = old['project']
            ident = uuid5(NAMESPACE_URL, 'jarvis-project:' + normalize(name)).hex
            projects.setdefault(ident, {'id':ident,'name':name,'instructions':old['text'],
                'created_at':old['updated_at'],'updated_at':old['updated_at'],'origin':'explicit-instructions','aliases':[]})
        saved['projects_migrated'] = True
    return projects


def find_project(saved, name):
    key = normalize(name)
    options = [p for p in ensure_projects(saved).values() if not p.get('deleted_at') and key in [normalize(p['name'])] + [normalize(x) for x in p.get('aliases', [])]]
    return options[0] if len(options) == 1 else None


def create_project(saved, name, at):
    name = ' '.join(name.strip(' \"\'').split())
    if not name or len(name) > 90:
        raise ValueError('Give the project a name under 91 characters.')
    existing = find_project(saved, name)
    if existing:
        return existing, False
    ident = uuid4().hex
    project = {'id':ident,'name':name,'instructions':'','created_at':at.isoformat(),
               'updated_at':at.isoformat(),'origin':'user','aliases':[]}
    saved['projects'][ident] = project
    for task in saved.get('tasks', {}).values():
        if task.get('evidence', {}).get('kind') == 'manual' and normalize(task.get('project', '')) == normalize(name):
            task['project_id'] = ident
    reconcile_project_context(saved)
    return project, True


def update_project(saved, ident, name, instructions, revision, at):
    project = ensure_projects(saved).get(ident)
    if not project: raise ValueError('Choose an existing project.')
    if revision != project['updated_at']: raise ValueError('This project changed. Reopen it before saving.')
    name = ' '.join(name.strip().split())
    if not name or len(name) > 90 or len(instructions) > 2000: raise ValueError('Use a short name and instructions under 2,001 characters.')
    match = find_project(saved,name)
    if match and match['id'] != ident: raise ValueError('Another project already has that name.')
    old = project['name']
    if normalize(name) != normalize(old): project.setdefault('aliases', []).append(old)
    project.update(name=name,instructions=instructions,updated_at=at.isoformat())
    for task in saved.get('tasks', {}).values():
        if task.get('project_id') == ident: task['project'] = name
    legacy = saved.setdefault('project_instructions', {})
    legacy.pop(normalize(old),None)
    legacy[normalize(name)] = {'project':name,'text':instructions,'updated_at':project['updated_at']}
    return project


def bind_task(saved, task):
    project = find_project(saved, task.get('project',''))
    if project:
        task.update(project_id=project['id'], project=project['name'], project_assignment='manual')
    else:
        task.pop('project_id',None)


def mentions(text, name):
    return bool(re.search(r'(?<!\w)' + re.escape(normalize(name)) + r'(?!\w)', normalize(text)))


def reconcile_project_context(saved):
    projects = [p for p in ensure_projects(saved).values() if not p.get('deleted_at')]
    links = saved.setdefault('project_context_links', {})
    suggestions = {}
    sources = []
    for record in saved.get('automatic_chats', {}).values():
        sources.append(('chat:' + record['id'], record, record.get('project_name') or record['title'],
            '\n'.join(x['text'] for x in record['excerpts'] if x['author'] == 'user'), record['url'], record.get('observed_at')))
    for task in saved.get('tasks', {}).values():
        proof = task.get('evidence', {})
        if proof.get('kind') == 'gmail':
            sources.append(('gmail:' + proof['id'], task, proof['title'], proof.get('quote',''), proof.get('url'), proof['at']))
    for key, record, title, body, url, stamp in sources:
        explicit = links.get(key)
        if explicit and explicit.get('reviewed'):
            chosen = saved['projects'].get(explicit.get('project_id'))
            if chosen:
                record.update(project_id=chosen['id'])
                if key.startswith('gmail:'): record['project']=chosen['name']
            continue
        strong = [p for p in projects if any(mentions(title,n) for n in [p['name']] + p.get('aliases',[]))]
        possible = strong or [p for p in projects if any(mentions(body,n) for n in [p['name']] + p.get('aliases',[]))]
        if len(strong) == 1:
            project = strong[0]
            links[key] = {'project_id':project['id'],'reason':'Project name appears in the source title/project label.','source_title':title,'url':url,'at':stamp}
            if record.get('project_assignment') != 'manual':
                record['project_id'] = project['id']
                if key.startswith('gmail:'): record['project'] = project['name']
        elif possible:
            suggestions[key] = {'id':key,'title':title,'quote':body[:400], 'url':url,'at':stamp,
                'project_ids':[p['id'] for p in possible], 'reason':'Multiple title matches.' if strong else 'Mentioned in source text; project ownership is uncertain.'}
    saved['project_match_suggestions'] = suggestions
