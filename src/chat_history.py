"""Read-only Edge history snapshots, separate source and observation clocks."""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

CHAT_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
COVERAGE = "Background Edge reader. Recent personal and project conversations visible in Recents are indexed. Rendered messages only; account-wide history, full Project contents and Memory remain Partial."


def valid_chat_url(value, ident):
    url = urlsplit(str(value))
    match = re.fullmatch(r"(?:/g/[\w-]+)?/c/([a-f0-9-]{36})", url.path, re.I)
    return bool(url.scheme == 'https' and url.netloc == 'chatgpt.com' and not url.query and not url.fragment
                and match and match[1].lower() == ident and CHAT_ID.fullmatch(ident))


def credential_path(directory):
    return directory / "chat-history-bridge.json"


def pair(directory, origin):
    if not EXTENSION_ORIGIN.fullmatch(origin or ""):
        raise ValueError("Pair from the Jarvis Edge extension.")
    path = credential_path(directory)
    if path.exists() and json.loads(path.read_text())["origin"] != origin:
        raise ValueError("A different extension is paired. Disconnect it in Jarvis first.")
    secret = secrets.token_urlsafe(32)
    value = {"origin": origin, "digest": hashlib.sha256(secret.encode()).hexdigest()}
    # A private file, outside exported dashboard state. Never persist browser credentials.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream)
    os.chmod(path, 0o600)
    return secret


def authorized(directory, origin, secret):
    try:
        value = json.loads(credential_path(directory).read_text())
        return bool(EXTENSION_ORIGIN.fullmatch(origin or "") and value["origin"] == origin
                    and secrets.compare_digest(value["digest"], hashlib.sha256((secret or "").encode()).hexdigest()))
    except (OSError, ValueError, KeyError):
        return False


class Bridge:
    """One coalesced refresh. A replay acknowledges the same result without ingesting it."""
    def __init__(self):
        self.lock = threading.RLock()
        self.active = None
        self.last_poll = 0

    def request(self, visible=False, targets=None, fresh=False):
        with self.lock:
            if fresh and self.active:
                self.active["done"].set()
            if fresh or not self.active or self.active["done"].is_set() or time.time() >= self.active["expires"]:
                # Include the extension's 30-second polling interval as well
                # as its bounded 120-second scan and network delivery.
                self.active = {"id": secrets.token_hex(16), "began": time.monotonic(), "done": threading.Event(), "visible": False, "expires": time.time()+180, "targets":targets or []}
            return self.active

    def pending(self):
        with self.lock:
            self.last_poll = time.monotonic()
            active = self.active
            return {"id": active["id"], "visible": active["visible"], **({"targets":active["targets"]} if active.get("targets") else {})} if active and not active["done"].is_set() and time.time() < active["expires"] else None

    def finish(self, ident, ingest):
        with self.lock:
            if not self.active or self.active["id"] != ident:
                raise ValueError("This refresh was superseded. Poll for the current request.")
            if self.active["done"].is_set() or time.time() >= self.active["expires"]:
                return False
            ingest()
            self.active["done"].set()
            return True


def source_time(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("A source timestamp must include its timezone.")
    return parsed.isoformat()


def window_id(ident, role, text, occurrences):
    if not ident or ident.startswith(('rendered-turn-', 'position-')):
        digest=hashlib.sha256((role+'\n'+text).encode()).hexdigest()[:24]
        number=occurrences.get(digest,0);occurrences[digest]=number+1
        return 'rendered-content-'+digest+'-'+str(number)
    return ident


def apply_snapshot(saved, snapshot, at):
    """Validate the whole response before changing saved records. No tasks are created."""
    attempt = {"request_id":snapshot.get("request_id"), "at":at.isoformat(),
                  "reader_build":snapshot.get("reader_build", "unknown"), "reader_ms":snapshot.get("reader_ms"),
                  "error":str(snapshot.get("error") or "")[:400],
                  "stages":snapshot.get("stages", [])[-32:], "read_errors":snapshot.get("read_errors", [])[:8],
                  "reads":[{"id":r.get("id"),"messages":len(r.get("messages",[]))} for r in snapshot.get("conversations",[])]}
    def remember():
        audit = saved.setdefault("chat_read_attempts", [])
        audit.append(attempt)
        del audit[:-30]
    request_id = snapshot.get('request_id') or 'capture:'+at.isoformat()
    def unavailable():
        for error in snapshot.get('read_errors', [])[:8]:
            ident = str(error.get('id', '')).lower()
            record = saved.get('automatic_chats', {}).get(ident)
            if record:
                status=error.get('availability', 'cached_unverified')
                if status not in {'cached_unverified','explicitly_unavailable','confirmed_deleted'}:status='cached_unverified'
                proof=str(error.get('evidence') or '')[:1000]
                # A generic not-found/access error is never proof of deletion.
                if status=='confirmed_deleted' and not re.fullmatch(r'(?:This )?conversation (?:has been |was )?deleted[.!]?', proof, re.I):status='explicitly_unavailable'
                if record.get('availability',{}).get('status')=='confirmed_deleted':status='confirmed_deleted'
                record['availability']={'status':status,'request_id':request_id,'checked_at':at.isoformat(),
                    'reason':str(error.get('error','Source read failed'))[:400],'evidence':proof,'latest_window_verified':False}
    if snapshot.get("error"):
        unavailable()
        sync = saved.setdefault("chat_history_sync", {})
        discovered = snapshot.get("discovered_conversations", [])
        if isinstance(discovered, list) and 0 < len(discovered) <= 24:
            items = []
            for row in discovered:
                ident = str(row.get("id", "")).lower()
                if not valid_chat_url(row.get("url"), ident):
                    raise ValueError("Invalid discovered personal conversation.")
                items.append({"id":ident, "url":row["url"], "title":str(row.get("title", "ChatGPT conversation"))[:200]})
            if len({row["id"] for row in items}) != len(items):
                raise ValueError("Repeated discovered conversation.")
            sync.update(last_discovery=items, discovery_observed_at=at.isoformat(),
                        discovery_preexisting_conversation_tabs=snapshot.get("preexisting_conversation_tabs"))
        remember()
        sync.update(last_read_request_id=request_id, active_request_id=None)
        sync.update(issue=str(snapshot["error"])[:400], last_attempt_at=at.isoformat(), last_read_mode=snapshot.get("read_mode", "background"))
        return
    rows = snapshot.get("conversations")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
        raise ValueError("Expected one to eight discovered personal conversations per refresh batch.")
    validated, seen_ids = [], set()
    for row in rows:
        ident = str(row.get("id", "")).lower()
        url = urlsplit(str(row.get("url", "")))
        if not valid_chat_url(row.get('url'), ident) or ident in seen_ids:
            raise ValueError("Only distinct personal ChatGPT conversation URLs are accepted.")
        seen_ids.add(ident)
        messages = row.get("messages")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 200:
            raise ValueError("The conversation did not return readable messages.")
        excerpts, message_ids = [], set()
        old = saved.get("automatic_chats", {}).get(ident, {})
        old_occurrences={}
        retained=[]
        for prior in old.get('excerpts',[]):
            normalized={**prior,'message_id':window_id(prior['message_id'],prior['author'],prior['text'],old_occurrences)}
            normalized.setdefault('digest',hashlib.sha256(normalized['text'].encode()).hexdigest())
            retained.append(normalized)
        previous = {item['message_id']:item for item in retained}
        occurrences={}
        for index, item in enumerate(messages):
            text, role = item.get("text"), item.get("role")
            if not isinstance(text, str) or not text.strip() or len(text) > 50000 or role not in {"user", "assistant"}:
                raise ValueError("Invalid conversation message.")
            message_id = window_id(str(item.get("id") or ""),role,text,occurrences)[:150]
            if message_id in message_ids:
                raise ValueError("Repeated message identifier.")
            message_ids.add(message_id)
            digest = hashlib.sha256(text.encode()).hexdigest()
            prior = previous.get(message_id, {})
            observed = prior.get("captured_at") if prior.get("digest") == digest else at.isoformat()
            excerpts.append({"message_id": message_id, "text": text, "author": role, "digest": digest,
                             "captured_at": observed, "source_updated_at": source_time(item.get("source_updated_at")),
                             "position": index})
        latest_window_ids=[e['message_id'] for e in excerpts]
        merged={e['message_id']:e for e in retained}
        merged.update({e['message_id']:e for e in excerpts})
        order=[e['message_id'] for e in retained if e['message_id'] not in message_ids]+latest_window_ids
        excerpts=[merged[ident] for ident in order][-600:]
        fingerprint = hashlib.sha256(json.dumps([(x["message_id"], x["author"], x["digest"]) for x in excerpts]).encode()).hexdigest()
        validated.append({**old, "id": ident, "title": str(row.get("title") or "ChatGPT conversation")[:200],
                          "url":row["url"], "project_name":str(row.get("project_name") or "")[:90], "origin": "edge_history", "excerpts": excerpts, "last_read_message_ids":latest_window_ids,
                          "task_ids": old.get("task_ids", []), "fingerprint": fingerprint,
                          "observed_at": at.isoformat(), "last_captured_at": at.isoformat(),
                          "changed_observed_at": old.get("changed_observed_at") if old.get("fingerprint") == fingerprint else at.isoformat(),
                          "source_updated_at": source_time(row.get("source_updated_at")),
                          "content_limited": bool(row.get("content_limited", True)), "capture_audit":row.get("capture_audit",{}),
                          "availability":{"status":"live_verified" if row.get("capture_audit",{}).get("latest_window_verified") else "cached_unverified", "request_id":request_id, "verified_at":at.isoformat(),
                              "latest_window_verified":bool(row.get('capture_audit',{}).get('latest_window_verified')),
                              "read_basis":row.get('capture_audit',{}).get('read_basis','rendered_window')},
                          "last_read_window_hash":hashlib.sha256(json.dumps([(e['message_id'],e['digest']) for e in excerpts if e['message_id'] in latest_window_ids]).encode()).hexdigest()})
    remember()
    records = saved.setdefault("automatic_chats", {})
    changed = [row["id"] for row in validated if records.get(row["id"], {}).get("fingerprint") != row["fingerprint"]]
    for row in validated:
        old_availability=records.get(row['id'],{}).get('availability',{})
        if old_availability.get('status')=='confirmed_deleted':
            row['availability']={**old_availability,'unexpected_read_observed_at':at.isoformat(),
                'reason':'Confirmed deleted source remains excluded; a later rendered read does not establish restoration.'}
    records.update({row["id"]: row for row in validated})
    unavailable()
    for ident, record in records.items():
        if ident not in seen_ids and record.get('availability',{}).get('status')=='live_verified':
            record['availability']={**record['availability'],'status':'cached_unverified',
                'reason':'Not read in this limited source-check coverage; absence is not deletion.'}
    prior_success = saved.get("chat_history_sync", {}).get("last_successful_check")
    saved.setdefault("chat_history_sync", {}).update(last_read_request_id=request_id, active_request_id=None, last_successful_check=at.isoformat(), last_attempt_at=at.isoformat(),
        issue="", latest_ids=[row["id"] for row in validated], changed_ids=changed,
        last_discovery=[{key:row.get(key) for key in ("id", "title", "url")} for row in (snapshot.get("discovered_conversations") or validated)][:24],
        discovery_observed_at=at.isoformat(), discovery_preexisting_conversation_tabs=snapshot.get("preexisting_conversation_tabs"),
        discovery_basis="ChatGPT Recents order, including project conversations", coverage=COVERAGE,
        preexisting_conversation_tabs=snapshot.get("preexisting_conversation_tabs"),
        last_read_mode=snapshot.get("read_mode", "background"),
        discovered_count=len(snapshot.get('discovered_conversations') or validated),
        selected_limit=snapshot.get('selected_limit',len(validated)), reader_build=snapshot.get('reader_build','unknown'), selection_audit=snapshot.get('selection_audit') or sync_selection(saved),
        read_result='changed' if changed else 'unchanged',
        source_updated_at_available=all(row["source_updated_at"] for row in validated))
    unverified=[row['id'] for row in validated if not row['availability']['latest_window_verified']]
    if snapshot.get("read_errors") or unverified:
        sync = saved["chat_history_sync"]
        sync["last_successful_check"] = prior_success
        sync["issue"] = "Some selected chats could not be read. Saved content retained. " + str((snapshot.get("read_errors") or [{"error":"Latest rendered message boundary was not verified."}])[0].get("error", ""))[:260]
        sync["read_result"] = "partial"
        sync["read_errors"] = snapshot.get("read_errors",[])
    else:
        saved["chat_history_sync"].pop("read_errors", None)


def chat_records(saved):
    """Prefer the current automatic snapshot. Keep approvals linked across both sources."""
    records = dict(saved.get("captured_chats", {}))
    # An older indexed conversation still provides open commitments after it
    # leaves the recent refresh window. Coverage is a source property, not a
    # reason to drop unfinished work from the planner.
    active = saved.get("automatic_chats", {})
    for ident in active:
        record = saved.get("automatic_chats", {}).get(ident)
        if record:
            manual = records.get(ident, {})
            records[ident] = {**record, "task_ids": list(dict.fromkeys(record["task_ids"] + manual.get("task_ids", [])))}
    return records


def select_conversations(saved, discovered, at, limit=8):
    """Bounded relevance scan with an exploration lane; IDs, never title aliases."""
    from planning import normalize
    records=saved.get('automatic_chats',{});projects=[p for p in saved.get('projects',{}).values() if not p.get('deleted_at')]
    priority=saved.get('today_priority',{});rows=[];seen=set()
    for row in discovered[:24]:
        ident=str(row.get('id','')).lower()
        if not valid_chat_url(row.get('url'),ident) or ident in seen:continue
        if records.get(ident,{}).get('availability',{}).get('status')=='confirmed_deleted':continue
        seen.add(ident);rows.append({k:row.get(k,'') for k in ['id','title','url','project_name','discovery_origin']})
    # Saved active project conversations can remain relevant beyond Recents.
    for record in records.values():
        if record['id'] not in seen and record.get('project_id') in {p['id'] for p in projects}:
            rows.append({k:record.get(k,'') for k in ['id','title','url','project_name']});seen.add(record['id'])
        if len(rows)>=32:break
    def score(row):
        record=records.get(row['id'],{});value=0;why=[]
        if row.get('discovery_origin')=='open_tab':value+=20;why.append('Currently open conversation; verify its actual rendered content')
        linked=next((p for p in projects if p['id']==record.get('project_id')),None)
        if not linked:
            words=normalize(row.get('project_name') or row['title'])
            linked=next((p for p in projects if any(re.search(r'(?<!\w)'+re.escape(normalize(name))+r'(?!\w)',words) for name in [p['name']]+p.get('aliases',[]))),None)
        if linked:value+=8;why.append('Saved active project '+linked['name'])
        if linked and (priority.get('project_id')==linked['id'] or priority.get('project')==normalize(linked['name'])):value+=12;why.append('Explicit project priority')
        extraction=saved.get('context_extractions',{}).get(row['id'],{})
        if extraction.get('items'):value+=5;why.append('Indexed unfinished actions; refresh their evidence')
        if any(saved.get('tasks',{}).get(t,{}).get('status')=='pending' for t in record.get('task_ids',[])):value+=6;why.append('Linked open task')
        if extraction.get('omission') and not extraction.get('items'):value-=3;why.append('Previously fulfilled or no actionable work')
        stamp=record.get('observed_at')
        age=(at-datetime.fromisoformat(stamp)).total_seconds() if stamp else 10**9
        value+=min(age/7200,2);why.append('Incremental refresh age' if stamp else 'Not yet read: exploration')
        return value,why
    scored=[{**r,'score':score(r)[0],'selection_reasons':score(r)[1],'recents_position':i} for i,r in enumerate(rows)]
    ranked=sorted(scored,key=lambda r:(-r['score'],r['recents_position']))
    selected=ranked[:max(0,limit-2)]
    # Never starve new/recent sources, but also never let four trivial chats own the batch.
    explore=sorted((r for r in scored if r['id'] not in {x['id'] for x in selected}),key=lambda r:(r['id'] in records,records.get(r['id'],{}).get('observed_at',''),r['recents_position']))
    selected=(selected+explore[:limit-len(selected)])[:limit]
    return {'selected':selected,'considered':scored,'limit':limit,'discovery_limit':24,'basis':'Active projects, explicit priorities, content-derived unfinished actions and a bounded incremental exploration lane'}


def sync_selection(saved):
    return saved.get("chat_history_sync",{}).get("selection_audit")
