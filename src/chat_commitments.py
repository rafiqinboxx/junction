"""Propose first-person commitments from user-selected excerpts."""
import re
import hashlib

from planning import TEST_WORK, normalize, stable_id
from workday import change_task, task_text
from chat_history import chat_records
from recommendation_dismissals import is_dismissed

OWNED = re.compile(
    r"^(?:for (?P<scope>[\w &/-]{1,60}),\s*)?"
    r"(?:i(?: will|'ll| am going to|'m going to| need to| have to| plan to| commit to| agreed to| promised to| must)\s+"
    r"|my (?:next )?(?:(?P<project>[\w &/-]{1,60}?) )?commitment is to\s+|my next (?:action|step) is to\s+)"
    r"(?P<action>.+)$", re.I)
COMPLETE = re.compile(r"^i (?:have already |have just |have |already |just )?(?P<action>.+)$", re.I)
TENTATIVE = re.compile(r"\b(?:if|unless|maybe|might|perhaps|probably|possibly|could|depending on)\b|\b(?:or not|whether to)\b", re.I)
VERBS = set("""add align analyze analyse answer appoint apply arrange ask assemble audit book build buy calculate
call cancel check choose clean close collect compare complete confirm contact coordinate copy create decide define
delete deliver design discuss document download draft edit email export file finalize finalise find finish fix follow
gather give hand hire identify implement import include install interview investigate join learn list look make map
measure meet merge message move name note open order organize organise outline pack pay pick plan prepare print
process publish pull purchase read record research re-read reply report reproduce reserve resolve restart restore
review revise rewrite run save scan schedule search select send set share ship sign sort start stop submit
summarize summarise sync take test track transfer translate update upload use validate verify visit wait write""".split())
IRREGULAR = {"built":"build", "bought":"buy", "chose":"choose", "found":"find", "gave":"give", "made":"make",
             "met":"meet", "paid":"pay", "ran":"run", "read":"read", "sent":"send", "took":"take", "wrote":"write"}
COMPOUND_ACTION = re.compile(rf"\s*,?\s+and\s+(?=(?:{'|'.join(sorted(VERBS))})\s+)", re.I)
NEW_OWNER = re.compile(r"(?:,\s+(?:and\s+)?|\s+and\s+)(?=i(?:'ll| will| need| have| must)\b)", re.I)


def action_key(title):
    return " ".join(word for word in re.findall(r"[\w'-]+", normalize(title)) if word not in {"the", "a", "an"})


def evidence_revision(message_id, quote, kind='commitment'):
    return hashlib.sha256((str(message_id or '')+'\n'+kind+'\n'+' '.join(quote.split())).encode()).hexdigest()


def anchor_dismissals(saved):
    """Attach legacy dismissals to their existing evidence BEFORE a source refresh."""
    adjustments=saved.get('chat_proposal_state',{})
    for record in chat_records(saved).values():
        items=[]
        for e in record.get('excerpts',[]):
            if e.get('author')!='assistant':
                items.extend({'title':title,'message_id':e.get('message_id'),'quote':quote,'kind':'commitment'} for title,project,quote in explicit_commitments(e['text']))
        items.extend(saved.get('context_extractions',{}).get(record['id'],{}).get('items',[]))
        for item in items:
            ident=stable_id(f"chat-proposal:{record['id']}:{action_key(item['title'])}")
            edit=adjustments.get(ident,{})
            if edit.get('dismissed') and not edit.get('dismissed_revision'):
                edit['dismissed_revision']=evidence_revision(item.get('message_id'),item['quote'],item.get('kind','commitment'))
            if edit.get('dismissed') and edit.get('dismissed_revision')==evidence_revision(item.get('message_id'),item['quote'],item.get('kind','commitment')):
                edit.setdefault('dismissed_fingerprint',record.get('fingerprint'))
                edit.setdefault('dismissed_observed_at',record.get('observed_at'))


def selected_sentences(text):
    fenced = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(('```', '~~~')):
            fenced = not fenced
        elif not fenced and not line.startswith(('>', '"', '“', "'")):
            line = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", line)
            for sentence in re.split(r"(?<=[.!?])\s+|;\s*", line):
                if sentence and not sentence.rstrip().endswith("?"):
                    yield sentence.strip()


def explicit_commitments(text):
    """Accept direct commitments with concrete verbs; skip possibilities and quotations."""
    for sentence in selected_sentences(text):
        if TENTATIVE.search(sentence):
            continue
        # A contraction can be curly quotes in ChatGPT text. Keep the original excerpt for evidence.
        clauses = NEW_OWNER.split(sentence.replace("’", "'")) if OWNED.match(sentence.replace("’", "'")) else []
        for clause in clauses:
            match = OWNED.fullmatch(clause)
            if not match:
                continue
            project = match["project"] or match["scope"] or ""
            action = match["action"].strip().rstrip(".!")
            for piece in COMPOUND_ACTION.split(action):
                if not re.match(r"^[\w-]+\s+\S", piece) or normalize(piece.split()[0]) not in VERBS:
                    continue
                if not TEST_WORK.search(piece) and len(piece) <= 180:
                    yield piece[0].upper() + piece[1:], project.strip(), sentence


def finished_keys(text):
    for sentence in selected_sentences(text):
        match = COMPLETE.fullmatch(normalize(sentence))
        if not match or TENTATIVE.search(sentence):
            continue
        past, sep, rest = match["action"].rstrip(".!").partition(" ")
        if not sep:
            continue
        verb = IRREGULAR.get(past)
        if not verb and past.endswith("ed"):
            if past in {"finished", "completed"}:
                prefix, _, body = rest.partition(" ")
                if prefix.endswith("ing"):
                    root = prefix[:-3]
                    verb = next((v for v in (root, root + "e", root[:-1]) if v in VERBS), None)
                    rest = body
                else:
                    continue
            else:
                verb = next((v for v in (past[:-2], past[:-1], past[:-3], past[:-3] + "y") if v in VERBS), None)
        if verb and rest:
            yield action_key(verb + " " + rest)


def proposal_task(saved, draft):
    record = chat_records(saved)[draft["chat_id"]]
    tasks = saved.get("tasks", {})
    link=(saved.get('accepted_suggestions',{}).get(draft['id']) or {}).get('task_id') or (saved.get('suggestion_task_links',{}).get(draft['id']) or {}).get('task_id')
    if draft.get("approved_task_id") or link:
        return tasks.get(draft.get("approved_task_id") or link), False
    title_key = action_key(draft["title"])
    matching = [task for task in tasks.values() if action_key(task["title"]) in {title_key, draft["key"]}]
    linked = [task for task in matching if task["id"] in record.get("task_ids", ())]
    preferred = [task for task in matching if normalize(task["project"]) == normalize(draft["project"])]
    options = linked or preferred or (matching if draft["project"] == "Personal" else [])
    options = [task for task in options if action_key(task["title"]) == title_key] or options
    return (options[0], False) if len(options) == 1 else (None, len(options) > 1)


def test_dismissal_instruction(message, quote):
    """Explicit app-test policy feedback is not a personal work commitment."""
    testing=re.search(r"we (?:are|['’]re) (?:just )?testing (?:features|the app)|not even in production",message,re.I)
    policy=re.search(r"dismiss|recommendation|chosen in the future",quote,re.I)
    return bool(testing and policy and not list(explicit_commitments(quote)))


def documented_test_action(record, source):
    # Exact source evidence from the recorded acceptance audit, never a project/chat blanket.
    from pathlib import Path
    import json
    path=Path(__file__).resolve().parents[1]/'config/known-test-action-evidence.json'
    for row in json.loads(path.read_text()).get('actions',[]):
        if row['conversation_id']==record['id'] and normalize(row['quote'])==normalize(source['quote']):return row['reason']+' Evidence: '+row['evidence']
    return None


def chat_proposals(saved, audit=None, *, include_dismissed=False, plan_id=None, include_tracked=False):
    from understanding import synthetic_record, synthetic_excerpt
    proposals = {}
    adjustments = saved.get("chat_proposal_state", {})
    for record in chat_records(saved).values():
        if synthetic_record(record): continue
        drafts = {}
        projects = set()
        finished = set()
        automatic = record.get("origin") == "edge_history"
        excerpts = record["excerpts"] if automatic else sorted(record["excerpts"], key=lambda excerpt: excerpt["captured_at"])
        for item in excerpts:
            text = item["text"]
            if synthetic_excerpt(text): continue
            user_excerpt = item.get("author") not in {"assistant", "mixed"}
            rows = list(explicit_commitments(text)) if user_excerpt else []
            if item.get("override") and not rows:
                rows = [(item["override"], "", text)]
            for index, (title, project, evidence) in enumerate(rows):
                key = action_key(title)
                if not key:
                    continue
                finished.discard(key)
                ident = stable_id(f"chat-proposal:{record['id']}:{key}")
                explicit_project = item.get("project") or project
                if explicit_project:
                    projects.add(explicit_project)
                previous = drafts.get(ident, {})
                drafts[ident] = {"id": ident, "key": key, "chat_id": record["id"],
                    "title": (item.get("override") if index == 0 else None) or previous.get("override") or title,
                    "override": (item.get("override") if index == 0 else None) or previous.get("override"),
                    "project": explicit_project or previous.get("project"),
                    "source": {"name":"ChatGPT recent chats (Edge)" if automatic else "Captured chats",
                               "title":record["title"], "timestamp":item.get("source_updated_at") or item["captured_at"],
                               "timestamp_label":("Source time" if item.get("source_updated_at") else "Observed") if automatic else "Captured",
                               "source_updated_at": item.get("source_updated_at"),
                               "observed_at": item["captured_at"] if automatic else None,
                               "conversation_updated_at": record.get("source_updated_at"),
                               "url":record["url"], "quote":evidence,"message_id":item.get("message_id")}}
            if user_excerpt:
                finished.update(finished_keys(text))
        context=saved.get('context_extractions',{}).get(record['id'],{})
        for item in context.get('items',[]):
            if synthetic_excerpt(item['quote']): continue
            if not any(e['message_id']==item['message_id'] and item['quote'] in e['text'] for e in record['excerpts']): continue
            key=action_key(item['title'])
            ident=stable_id(f"chat-proposal:{record['id']}:{key}")
            source_message=next(e for e in record['excerpts'] if e['message_id']==item['message_id'])
            if test_dismissal_instruction(source_message['text'],item['quote']):
                if audit is not None:audit.append({'conversation_id':record['id'],'proposal_id':ident,'title':item['title'],'decision':'suppressed','reason':'Explicit app-test dismissal-policy instruction; not unfinished personal work','source':{'message_id':item['message_id'],'quote':item['quote']}})
                continue
            if any(d['key']==key for d in drafts.values()): continue
            project=saved.get('projects',{}).get(record.get('project_id'),{}).get('name') or record.get('project_name')
            drafts[ident]={'id':ident,'key':key,'chat_id':record['id'],'title':item['title'],'project':project,
                'first_action':item['first_action'],'proposal_kind':item['kind'],'extraction_reason':item['why'],
                'source':{'name':'ChatGPT recent chats (Edge)','title':record['title'],'timestamp':item.get('source_updated_at') or item['source_observed_at'],
                    'timestamp_label':'Source time' if item.get('source_updated_at') else 'Observed','observed_at':item['source_observed_at'],
                    'source_updated_at':item.get('source_updated_at'),'conversation_updated_at':record.get('source_updated_at'),'url':record['url'],'quote':item['quote'],'message_id':item['message_id']}}
        resolved={action_key(x['title']) for x in context.get('resolutions',[])}
        for ident, draft in drafts.items():
            fixture=documented_test_action(record,draft['source'])
            if fixture:
                if audit is not None:audit.append({'conversation_id':record['id'],'proposal_id':ident,'title':draft['title'],'decision':'suppressed','reason':fixture,'source':draft['source']})
                continue
            edit = adjustments.get(ident, {})
            draft['evidence_revision']=evidence_revision(draft['source'].get('message_id'),draft['source']['quote'],draft.get('proposal_kind','commitment'))
            dismissed=is_dismissed(saved,proposal_id=ident,task_id=edit.get('task_id'),plan_id=plan_id)
            if (dismissed and not include_dismissed) or draft["key"] in finished or draft['key'] in resolved:
                if audit is not None:audit.append({'conversation_id':record['id'],'proposal_id':ident,'title':draft['title'],'decision':'suppressed','reason':'Dismissed in this plan only' if dismissed else 'Completed or superseded by quoted user evidence','source':draft['source'],'evidence_revision':draft['evidence_revision']})
                continue
            draft['dismissed']=dismissed
            draft['renewed_evidence']=False
            draft["title"] = edit.get("title", draft["title"])
            draft["project"] = draft["project"] or saved.get("projects",{}).get(record.get("project_id"),{}).get("name") or (next(iter(projects)) if len(projects) == 1 else "Personal")
            draft["approved_task_id"] = edit.get("task_id")
            task, ambiguous = proposal_task(saved, draft)
            if (draft["approved_task_id"] and not task) or (task and task["status"] != "pending" and not draft["renewed_evidence"]):
                if audit is not None:audit.append({'conversation_id':record['id'],'proposal_id':ident,'title':draft['title'],'decision':'suppressed','reason':'Existing linked task is '+str((task or {}).get('status','missing')),'task_id':(task or {}).get('id'),'source':draft['source']})
                if not include_tracked and not (include_dismissed and draft['dismissed']):continue
                draft['review_only_reason']='Existing linked task is '+str((task or {}).get('status','missing'))

            draft.update(task_id=task["id"] if task else None, ambiguous=ambiguous, minutes=task["minutes"] if task else 25)
            if audit is not None:audit.append({'conversation_id':record['id'],'proposal_id':ident,'title':draft['title'],'decision':'candidate','reason':'Reuse existing task' if task else 'Propose for review; not an accepted task','task_id':(task or {}).get('id'),'source':draft['source'],'evidence_revision':draft['evidence_revision'],'renewed_evidence':draft['renewed_evidence']})
            proposals[ident] = draft
    return proposals


def accept_chat_proposal(saved, draft, at):
    task, ambiguous = proposal_task(saved, draft)
    if ambiguous:
        raise ValueError("Several tasks match this commitment. Edit the proposal title to identify one.")
    if not task:
        change_task(saved, {"action":"add", "title":draft["title"], "project":draft["project"], "first_action":draft.get("first_action") or draft["title"]}, at)
        task = saved["tasks"][saved["last_manual_task"]]
    if task["status"] != "pending":
        raise ValueError("This commitment no longer has an open task.")
    ident = task["id"]
    ident_chat = draft["chat_id"]
    record = (saved.get("automatic_chats", {}).get(ident_chat)
              if ident_chat in saved.get("automatic_chats", {})
              else saved.get("captured_chats", {}).get(ident_chat))
    linked = record.setdefault("task_ids", [])
    if ident not in linked:
        linked.append(ident)
    proof = draft["source"]
    if task["evidence"]["kind"] in {"manual", "chat_capture"}:
        task["evidence"] = {"kind":"chat_capture", "id":draft["chat_id"], "title":proof["title"],
                            "at":proof["timestamp"], "url":proof["url"], "quote":proof["quote"][:300],
                            "source_name":proof["name"], "timestamp_label":proof["timestamp_label"],
                            "source_updated_at":proof.get("source_updated_at"), "observed_at":proof.get("observed_at")}
    saved.setdefault("chat_proposal_state", {}).setdefault(draft["id"], {})["task_id"] = ident
    return task


def edit_chat_proposal(saved, draft, value):
    title = task_text(value, "title", 180)
    if not action_key(title) or TEST_WORK.search(title):
        raise ValueError("Give this commitment a short work title.")
    saved.setdefault("chat_proposal_state", {}).setdefault(draft["id"], {})["title"] = title
