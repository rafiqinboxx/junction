#!/usr/bin/env python3
"""Local Jarvis dashboard. No third-party Python dependencies or Calendar write API."""
import argparse
import datetime as dt
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import uuid
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

from jarvis import ROOT, execute, REFRESH_DEADLINE
from verify_results import calls, payload, parse_time
from planning import (SYNC_SECONDS, TEST_WORK, apply_candidates, build_plan, current_time, body_text, message_data, normalize, was_read,
                      observe, record_change, sync_context, working_notes, planning_notes, notes_requested)
from workday import apply_queue_command, change_task, mail_signals, review_mail, task_text, workday_view, rollover_tasks
from booking import (MARKER, READS, booking_task, calendar_evidence, check_booking, matches_booking,
                     exact_slot, propose, slot_label)
from calendar_actions import attest_move, attest_reminder, attest_cancel, attest_rename
from router import classify, known_events, interpreted_route
from projects import ensure_projects, create_project, update_project, reconcile_project_context
from understanding import tool_free, extraction_input, store_extractions
from day_plan import CHAT_LIMITATION, VERIFICATION_SUBJECT, build_day_plan, recent_priority_mail, source_check
from workspace import apply_batch, capture_summaries, chat_capture, preview_batch, project_instruction
from chat_commitments import accept_chat_proposal, chat_proposals, edit_chat_proposal
from discovery import raw_candidates, suggestions as discovery_suggestions, inputs as discovery_inputs, store as store_discovery, collect_sources, accept as accept_discovery
from recommendation_dismissals import migrate as migrate_dismissals, record as record_dismissal, decorate as decorate_plan, is_dismissed
from chat_history import Bridge, COVERAGE, EXTENSION_ORIGIN, apply_snapshot, authorized, credential_path, pair
from experience import plan_outcome, actionable_updates, acknowledge_updates, upcoming_event
from studio_view import recent_activity, coming_up
from calendar_scope import require_non_recurring, observe_reads
import conversation_channels as channels

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
WEB = ROOT / "dashboard"
DATA = ROOT / "data"
LOCK = threading.RLock()
SYNC_LOCK = threading.Lock()
SYNC_NOW = threading.Event()
BOOKING_LOCK = threading.Lock()
TOKEN = secrets.token_urlsafe(32)
CHAT_BRIDGE = Bridge()
# Set by main only. Background acquisition yields to the first saved-work
# response, including the launcher's application health check.
DASHBOARD_READY = None


def now():
    return dt.datetime.now(IST).isoformat()


def db():
    con = sqlite3.connect(str(DATA / "jarvis.sqlite3"), timeout=15)
    con.row_factory = sqlite3.Row
    return con


def initial_state():
    return {"messages": [], "plans": [], "notes": [], "proposals": [], "updated_at": now()}


def init_store():
    DATA.mkdir(mode=0o700, exist_ok=True)
    os.chmod(DATA, 0o700)
    with db() as con:
        con.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, content TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, status TEXT, content TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS research_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, content TEXT NOT NULL)")
        con.execute("INSERT OR IGNORE INTO state VALUES (1, ?)", (json.dumps(initial_state()),))
        saved = json.loads(con.execute('SELECT content FROM state WHERE id=1').fetchone()[0])
        ensure_projects(saved)
        reconcile_project_context(saved)
        migrate_dismissals(saved)
        rollover_tasks(saved, current_time())
        con.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(saved),))
        for row in con.execute("SELECT id, content FROM jobs WHERE status='running'").fetchall():
            job = json.loads(row["content"])
            job.update(status="interrupted", error="Junction closed before this check finished. Your last saved plan is still here. Ask again to refresh.")
            con.execute("UPDATE jobs SET status=?,content=? WHERE id=?", (job["status"], json.dumps(job), row["id"]))


def state():
    with LOCK, db() as con:
        con.execute('BEGIN IMMEDIATE')
        saved = json.loads(con.execute("SELECT content FROM state WHERE id=1").fetchone()[0])
        if rollover_tasks(saved, current_time()):
            con.execute('UPDATE state SET content=? WHERE id=1', (json.dumps(saved),))
        return channels.view(saved)


def change_state(fn):
    with LOCK, db() as con:
        con.execute('BEGIN IMMEDIATE')
        value = json.loads(con.execute("SELECT content FROM state WHERE id=1").fetchone()[0])
        at = current_time()
        rollover_tasks(value, at)
        channels.apply(value, fn)
        from reminders import task_cleanup
        task_cleanup(value, at)
        rollover_tasks(value, current_time())
        value["updated_at"] = now()
        con.execute("UPDATE state SET content=? WHERE id=1", (json.dumps(value),))
        return channels.view(copy.deepcopy(value))


def rollover_loop(stop):
    """Local-only midnight work; independent of source refreshes and model jobs."""
    while not stop.is_set():
        try:
            state()  # Also catches up immediately after this process wakes.
        except (OSError, sqlite3.Error, ValueError):
            print('Task rollover could not save; it will retry. Saved tasks remain intact.', flush=True)
        at = current_time().astimezone(IST)
        midnight = dt.datetime.combine(at.date() + dt.timedelta(days=1), dt.time(), IST)
        stop.wait(max(0.05, min(30, (midnight - at).total_seconds())))


def save_job(job):
    if channels.CURRENT.get() is not None:
        job.setdefault('channel_id', channels.CURRENT.get())
    with LOCK, db() as con:
        con.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?)", (job["id"], job["status"], json.dumps(job)))


def get_job(ident=None):
    with db() as con:
        row = con.execute("SELECT content FROM jobs WHERE id=?", (ident,)).fetchone() if ident else con.execute("SELECT content FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None


def get_refresh_job(running_only=False):
    with db() as con:
        query = "SELECT content FROM jobs" + (" WHERE status='running'" if running_only else "") + " ORDER BY rowid DESC"
        for row in con.execute(query):
            job = json.loads(row[0])
            if job.get("kind") == "routed" and job.get("route", {}).get("operation") == "refresh_plan":
                return job
    return None


def set_job_stage(job, stage, label):
    job.update(stage=stage, stage_label=label)
    job.setdefault("stages", []).append({"stage":stage, "label":label, "at":now()})
    save_job(job)


def remember_calendar_result(result):
    """Persist only a Calendar action already verified by the existing auditor."""
    block = result.get('calendar_block')
    if block and result.get('status') not in {'failed', 'interrupted'}:
        receipt = {'id':block['event_id'] + ':' + block['start'] + ':' + block['end'],
                   'block':block, 'reply':result.get('reply', 'Google Calendar confirmed this event.'), 'at':now()}
        def keep_receipt(saved):
            saved['calendar_receipt']=receipt
            saved.pop('pending_clarification',None)
        change_state(keep_receipt)
        result['calendar_receipt'] = receipt
        if result.get('work'):
            result['work']['calendar_receipt'] = receipt
    return result


def historical_evidence():
    path = ROOT / "results/verification.json"
    if not path.exists():
        return {"passed": False, "message": "Saved Jarvis Test proof is missing."}
    proof = json.loads(path.read_text())
    return {k: proof.get(k) for k in ("passed", "event_id", "before", "after", "checks")}


def message(role, text, **extra):
    return {"id": uuid.uuid4().hex, "role": role, "text": text, "created_at": now(), **extra}


def walk_ids(value):
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "id" and isinstance(v, str):
                yield v
            yield from walk_ids(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk_ids(v)


def audit_result(out, answer, context):
    """Accept only a grounded read-and-recommend result. Audit actual tool results."""
    trace = calls(out)
    config = json.loads((ROOT / "config/connectors.json").read_text())
    allowed = {"gmail." + t for t in config["gmail"]["read_tools"]}
    allowed |= {"google_calendar." + t for t in config["google_calendar"]["read_tools"]}
    problems = []
    if not trace or any(c["tool"] not in allowed for c in trace):
        problems.append("The runtime trace contains an unexpected connector action.")
    if any(c.get("status") != "completed" or c.get("error") or (c.get("result") or {}).get("isError") for c in trace):
        problems.append("A Google read failed. Reconnect the affected service and try again.")
    reads = [c for c in trace if c["tool"] in ("gmail.read_email", "gmail.batch_read_email", "gmail.read_email_thread", "gmail.batch_read_email_threads")]
    ids = {i for c in reads for i in walk_ids(payload(c))}
    if not ids or not any(c["tool"] in ("gmail.search_emails", "gmail.search_email_ids") for c in trace):
        problems.append("Relevant Gmail search and message reads were not confirmed.")
    listings = [payload(c) for c in trace if c["tool"] == "google_calendar.list_calendars"]
    calendars = {cal["id"] for p in listings for cal in p.get("calendars", [])}
    if not calendars or not listings or listings[-1].get("next_page_token"):
        problems.append("Calendar coverage is incomplete.")
    plan = answer.get("plan", {})
    if any(not str(plan.get(k, "")).strip() for k in ("title", "why", "first_action", "outcome")):
        problems.append("The recommendation is missing a useful explanation or first action.")
    if plan.get("duration_minutes") != context["duration_minutes"]:
        problems.append("The declared duration does not match the requested block.")
    try:
        start, end = parse_time(plan["start"]), parse_time(plan["end"])
        if start.tzinfo is None or end.tzinfo is None or end - start != dt.timedelta(minutes=context["duration_minutes"]):
            problems.append("The proposed block does not match the requested duration.")
        if start < dt.datetime.now(IST) + dt.timedelta(minutes=1):
            problems.append("The proposed start is already too close or in the past. Ask again for fresh availability.")
        covered = set()
        for c in trace:
            if c["tool"] != "google_calendar.get_availability":
                continue
            p, a = payload(c), c["arguments"]
            for cal in p.get("calendars", []):
                if cal.get("errors"):
                    problems.append("Availability could not be read for " + cal.get("calendar_id", "a calendar"))
                elif parse_time(a["time_min"]) <= start and end <= parse_time(a["time_max"]):
                    if any(start < parse_time(b["end"]) and parse_time(b["start"]) < end for b in cal.get("busy", [])):
                        problems.append("The proposed block overlaps a real busy window.")
                    covered.add(cal["calendar_id"])
        if not calendars.issubset(covered):
            problems.append("The proposed block was not checked against every visible calendar.")
    except (KeyError, ValueError, TypeError):
        problems.append("The runtime did not return valid block boundaries.")
    kind, source = plan.get("source_kind"), plan.get("source_id")
    if kind == "email" and source not in ids:
        problems.append("The source email was not actually read in this run.")
    elif kind == "project_note" and source not in {n["id"] for n in context["project_notes"]}:
        problems.append("The source project note was not supplied to the runtime.")
    elif kind == "user_priority" and source != context["user_message_id"]:
        problems.append("The source priority correction could not be matched.")
    elif kind not in ("email", "project_note", "user_priority"):
        problems.append("The source type is missing.")
    if answer.get("status") != "ready" or answer.get("blockers"):
        problems.extend(answer.get("blockers") or ["The runtime could not complete this recommendation."])
    audit = {"passed": not problems, "checks": {"read_only_connector_actions": all(c["tool"] in allowed for c in trace),
             "actual_gmail_reads": bool(ids), "listed_calendar_ids": sorted(calendars)},
             "problems": list(dict.fromkeys(problems)), "tool_calls": [{"tool": c["tool"], "status": c["status"]} for c in trace]}
    (out / "dashboard-audit.json").write_text(json.dumps(audit, indent=2))
    return audit


def run_job(job, context):
    try:
        def started(out):
            job["output_dir"] = str(out)
            save_job(job)
        result = execute("dashboard", context=context, on_start=started)
        out = Path(result["output_dir"])
        if not result["process_passed"]:
            raise RuntimeError(result.get("error", "The Codex runtime did not finish. Check the saved run log and your ChatGPT sign-in."))
        answer = json.loads((out / "response.txt").read_text())
        audit = audit_result(out, answer, context)
        if not audit["passed"]:
            raise RuntimeError(" ".join(audit["problems"]))
        trace = calls(out)
        # Render availability from the connector trace, not the model's summary.
        windows = [{"calendar_id": cal["calendar_id"], "start": call["arguments"]["time_min"], "end": call["arguments"]["time_max"],
                    "busy": cal.get("busy", []), "errors": cal.get("errors") or []}
                   for call in trace if call["tool"] == "google_calendar.get_availability"
                   for cal in payload(call).get("calendars", [])]
        calendar_ids = sorted({cal["id"] for call in trace if call["tool"] == "google_calendar.list_calendars" for cal in payload(call).get("calendars", [])})
        plan = {**answer["plan"], "id": uuid.uuid4().hex, "created_at": now(),
                "gmail": answer["gmail"], "calendar": {"timezone": "Asia/Kolkata", "calendar_ids": calendar_ids, "windows": windows},
                "run_id": out.name, "audit": audit, "calendar_status": "not_proposed"}
        if plan["source_kind"] == "email":
            mid = plan["source_id"]
            account = quote(answer["gmail"]["account"], safe="")
            plan["source_url"] = "https://mail.google.com/mail/u/?authuser=" + account + "#all/" + mid if re.fullmatch(r"[a-fA-F0-9]+", mid) else ""
            # Use the actual message's subject, not a model-invented source title.
            def find_message(value):
                if isinstance(value, dict):
                    if value.get("id") == mid:
                        yield value
                    for child in value.values():
                        yield from find_message(child)
                elif isinstance(value, list):
                    for child in value:
                        yield from find_message(child)
            for call in calls(out):
                if call["tool"] in ("gmail.read_email", "gmail.batch_read_email"):
                    for mail in find_message(payload(call)):
                        subject = mail.get("subject") or next((h["value"] for h in mail.get("payload", {}).get("headers", []) if h["name"].lower() == "subject"), None)
                        if subject:
                            plan["source_title"] = subject
        else:
            plan["source_url"] = ""
            if plan["source_kind"] == "project_note":
                plan["source_title"] = next(n["title"] for n in context["project_notes"] if n["id"] == plan["source_id"])
        def commit(s):
            s["plans"].append(plan)
            s["messages"].append(message("assistant", answer["assistant_message"], plan_id=plan["id"]))
        change_state(commit)
        job.update(status="complete", plan_id=plan["id"], completed_at=now())
    except (Exception, SystemExit) as exc:
        job.update(status="failed", error=str(exc)[:1500], completed_at=now())
        change_state(lambda s: s["messages"].append(message("assistant", "I couldn’t finish that live check. " + job["error"], error=True)))
    finally:
        save_job(job)


def planner_context(user, duration, saved):
    prior = next((plan for plan in reversed(saved["plans"])
                  if not TEST_WORK.search(plan["title"] + " " + plan.get("first_action", ""))), None)
    return {"user_request": user["text"], "user_message_id": user["id"], "duration_minutes": duration,
            "conversation": [m for m in saved["messages"] if m["role"] == "user" and not TEST_WORK.search(m["text"])][-12:],
            "project_notes": planning_notes(saved, include_scratchpad=notes_requested(user["text"])),
            "prior_plan": {k: v for k, v in prior.items() if k not in ("audit", "calendar", "gmail")} if prior else None}


def start_job(text, duration):
    with LOCK:
        old = get_job()
        if old and old["status"] == "running":
            raise ValueError("A live check is already running. Wait for it to finish before sending a correction.")
        user = message("user", text)
        if re.search(r"\btomorrow\b", text, re.I):
            return answer_tomorrow(user, duration)
        saved = change_state(lambda s: s["messages"].append(user))
        context = planner_context(user, duration, saved)
        job = {"id": uuid.uuid4().hex, "status": "running", "created_at": now(), "duration_minutes": duration}
        save_job(job)
        threading.Thread(target=run_job, args=(job, context), daemon=True).start()
        return job


def answer_tomorrow(user, duration):
    """A planning query uses the inventory, never the last conversational priority."""
    created = now()
    job = {"id": uuid.uuid4().hex, "status": "complete", "created_at": created,
           "completed_at": created, "duration_minutes": duration, "kind": "tomorrow"}
    def commit(saved):
        plan = build_plan(saved, current_time())
        ids = [item["task_id"] for item in plan["considered"]] + plan["waiting"] + plan["done"]
        plan["tasks"] = {ident: saved["tasks"][ident] for ident in ids}
        sync = saved.get("work_sync", {})
        plan["inventory_checked_at"] = sync.get("gmail_checked_at")
        plan["issues"] = sync.get("issues", {})
        if plan["blocks"]:
            text = "Here’s what I’d plan for tomorrow from your saved work."
        elif plan["considered"]:
            text = "Your pending items are below. None fit in the available blocks tomorrow."
        elif sync.get("gmail_checked_at"):
            text = "I found no actionable pending items in the saved work list."
        else:
            text = "The first source check is still pending. Ask again after it finishes."
        saved["messages"].extend([user, message("assistant", text, work_plan=plan)])
        job["message_id"] = saved["messages"][-1]["id"]
    change_state(commit)
    save_job(job)
    return job


def calendar_update(saved, agenda, observed, started):
    prior = saved["work_sync"].get("agenda")
    key = lambda event: (event.get("calendar_id"), event.get("event_id"))
    for entry in saved.get("calendar_moves", {}).values():
        if entry.get("confirmed_at") and parse_time(entry["confirmed_at"]) > parse_time(started):
            block = entry["event"]
            for event in agenda["events"]:
                if key(event) == key(block):
                    event.update(start=block["start"], end=block["end"])
    events = {key(event): event for event in agenda["events"] if event.get("event_id")}
    additions = [entry["event"] for entry in saved.get("calendar_adds", {}).values() if entry.get("event")]
    for event in additions:
        if (key(event) not in events and parse_time(event["confirmed_at"]) > parse_time(started)
                and parse_time(event["start"]) < parse_time(agenda["end"])
                and parse_time(event["end"]) > parse_time(agenda["start"])):
            events[key(event)] = event
            agenda["events"].append(event)
    if prior:
        old = {key(event): event for event in prior["events"] if event.get("event_id")}
        overlap_start = max(parse_time(prior["start"]), parse_time(agenda["start"]))
        overlap_end = min(parse_time(prior["end"]), parse_time(agenda["end"]))
        changes = saved.setdefault("calendar_changes", [])
        linked = {(block["calendar_id"], block["event_id"]) for block in saved.get("task_bookings", {}).values()}
        recorded = linked | {key(event) for event in additions}
        for ident in old.keys() | events.keys():
            before, after = old.get(ident), events.get(ident)
            event = after or before
            try:
                start, finish = (parse_time(event[field]) for field in ("start", "end"))
                start = start.replace(tzinfo=IST) if start.tzinfo is None else start
                finish = finish.replace(tzinfo=IST) if finish.tzinfo is None else finish
            except ValueError:
                continue
            if start >= overlap_end or finish <= max(overlap_start, parse_time(started)):
                continue
            if before and after and any(parse_time(before[field]) != parse_time(after[field]) for field in ("start", "end")):
                description = "Moved to " + calendar_when(after["start"])
            elif before and not after:
                description = "Removed from the day plan."
            elif after and not before and ident not in recorded:
                description = ("Meeting invite for " if after.get("invite") else "Added to the day plan for ") + calendar_when(after["start"])
            else:
                continue
            changes.append({"title": event["title"], "reason": description, "url": event.get("url"), "at": observed,
                            "event_id":event["event_id"], "calendar_id":event["calendar_id"]})
        del changes[:-50]
    for block in saved.get("task_bookings", {}).values():
        if parse_time(block.get("confirmed_at", observed)) > parse_time(started):
            continue
        event = events.get((block["calendar_id"], block["event_id"]))
        if event:
            block.update(start=event["start"], end=event["end"], cancelled=False, url=event.get("url") or block.get("url"))
        elif parse_time(agenda["start"]) <= parse_time(block["start"]) < parse_time(agenda["end"]):
            block["cancelled"] = True


def calendar_when(value):
    when = parse_time(value)
    if when.tzinfo is None:
        return when.strftime("%a, %d %b %Y")
    return when.astimezone(IST).strftime("%a, %d %b %Y at %H:%M IST")


def time_label(value):
    return parse_time(value).astimezone(IST).strftime("%A, %d %B %Y at %H:%M IST")


def move_calendar(intent, run):
    event = intent["event"]
    require_non_recurring(event,state())
    start = parse_time(intent["when"]).astimezone(IST)
    original = parse_time(event["start"])
    end = start + (parse_time(event["end"]) - original)
    if start <= current_time():
        raise ValueError("Choose a new time in the future.")
    context = {"action": "move", "event_id": event["event_id"], "calendar_id": event["calendar_id"],
               "start": start.isoformat(), "end": end.isoformat(), "original_start": event["start"], "original_end": event["end"]}
    block, moved = attest_move(run("calendar-action", context), context)
    answer = []
    stamp = now()

    def commit(saved):
        block_key = (block["calendar_id"], block["event_id"])
        moves = saved.setdefault("calendar_moves", {})
        prior_move = moves.get(block["event_id"])
        from_time = prior_move["from"] if prior_move and prior_move["event"]["start"] == block["start"] else event["start"]
        moves[block["event_id"]] = {"from": from_time, "event": {**event, **block}, "confirmed_at": stamp}
        agenda = saved.get("work_sync", {}).get("agenda")
        if agenda:
            for row in agenda["events"]:
                if (row.get("calendar_id"), row.get("event_id")) == block_key:
                    row.update(start=block["start"], end=block["end"], url=block.get("url") or row.get("url"))
        for ident, linked in saved.get("task_bookings", {}).items():
            if (linked["calendar_id"], linked["event_id"]) != block_key:
                continue
            linked.update(start=block["start"], end=block["end"], confirmed_at=stamp, cancelled=False)
            task = saved["tasks"].get(ident)
            if task and task["status"] != "deleted":
                task["planned_at"] = block["start"]
                if task.get("deferred_until"):
                    task["deferred_until"] = start.date().isoformat()
                task["updated_at"] = stamp
                answer.append(task["title"])
        if moved or not prior_move:
            saved.setdefault("calendar_changes", []).append({"title": block["title"], "reason": "Moved to " + time_label(block["start"]),
                                                             "url": block["url"], "at": stamp})
            del saved["calendar_changes"][:-50]

    change_state(commit)
    label = slot_label(start, end)
    reply = f'Moved “{block["title"]}” in Google Calendar to {label}.' if moved else f'Google Calendar confirms “{block["title"]}” is at {label}.'
    if answer:
        reply += " Updated linked " + ("task " if len(answer) == 1 else "tasks ") + ", ".join(f'“{name}”' for name in answer) + "."
    return {"reply": reply, "calendar_block": block}


def rename_calendar(intent, run):
    from calendar_execution import event_read, eligibility
    from booking import has_guests
    event=intent['event'];require_non_recurring(event,state())
    before=event_read(run('calendar-read',{'action':'event','calendar_id':event['calendar_id'],'event_id':event['event_id']}),event)
    require_non_recurring({**event,**before},state())
    reason=eligibility({**event,**before},'calendar.cancel')
    if reason:raise ValueError(reason)
    title=task_text(intent,'title',180)
    if before.get('status')=='cancelled':raise ValueError('That Calendar event is cancelled; no rename was attempted.')
    if before.get('summary')==title:return {'reply':'Calendar already has title “'+title+'”.','calendar_block':{**event,'title':title},'target_effect_verified':True}
    ctx={'action':'rename','calendar_id':event['calendar_id'],'event_id':event['event_id'],'title':title,
         'original_title':before.get('summary'),'verified_event':before,'notify':has_guests(before)}
    after=attest_rename(run('calendar-action',ctx),ctx,before)
    block={**event,'title':title,'summary':title,'start':after['start'],'end':after['end'],'visibility':after.get('visibility'),'url':after.get('url')}
    def save(saved):
        saved.setdefault('calendar_renames',{})[event['event_id']]={'calendar_id':event['calendar_id'],'title':title,'before':before,'after':after,'verified_at':now()}
        for data in [saved.get('work_sync',{}).get('agenda',{}),saved.get('work_sync',{}).get('calendar',{}).get('agenda',{})]:
            for row in data.get('events',[]):
                if row.get('event_id')==event['event_id'] and row.get('calendar_id')==event['calendar_id']:row.update(title=title,summary=title)
        for group in ['calendar_adds','calendar_moves']:
            for record in saved.get(group,{}).values():
                row=record.get('event',{})
                if row.get('event_id')==event['event_id'] and row.get('calendar_id')==event['calendar_id']:row.update(title=title,summary=title)
    change_state(save)
    return {'reply':'Renamed Calendar event to “'+title+'”. Title and unchanged event fields verified by readback.','calendar_block':block,'target_effect_verified':True}


def cancel_calendar(intent, run):
    import sys
    from calendar_execution import change_event
    return change_event(sys.modules[__name__], intent['event'], intent.get('operation','calendar.remove'), runner=run)


def save_reminder(intent, run):
    start = parse_time(intent["when"])
    title = intent["item"]
    if len(title) > 172:
        raise ValueError("Use a reminder title under 173 characters.")
    bucket = "tomorrow" if start.date() == current_time().date() + dt.timedelta(days=1) else "today"
    key = normalize(title) + "|" + start.isoformat()
    pending = []

    def capture(saved):
        reminders = saved.setdefault("reminders", {})
        if key not in reminders:
            at = current_time()
            apply_queue_command(saved, {"action": "add", "title": title, "bucket": bucket, "urgent": False}, at)
            task_id = saved["last_manual_task"]
            saved["tasks"][task_id].update(planned_at=start.isoformat(), deferred_until=start.date().isoformat())
            reminders[key] = {"id": uuid.uuid4().hex, "task_id": task_id, "title": "Reminder: " + title,
                              "start": start.isoformat(), "end": (start + dt.timedelta(minutes=5)).isoformat(),
                              "attempted": False}
            pending.append(False)
        else:
            pending.append(reminders[key].get("attempted", True))

    saved = change_state(capture)
    request = saved["reminders"][key]
    prior = request.get("event")
    if prior:
        return reminder_result(title, request["start"], prior)

    context = {**request, "description": MARKER + request["id"], "action": "recover" if pending[0] else "remind"}
    try:
        if not pending[0]:
            change_state(lambda s: s["reminders"][key].update(attempted=True))
        trace = run("calendar-read" if pending[0] else "calendar-action", context)
        block = attest_reminder(trace, request, pending[0])
        create_attempted = any(call["tool"] == "google_calendar.create_event" for call in trace)
        if not block and not pending[0] and not create_attempted:
            change_state(lambda s: s["reminders"][key].update(attempted=False))
        if not block and not pending[0] and create_attempted:
            # Recover by marker if create returned ambiguously. Never send a second create on this attempt.
            block = attest_reminder(run("calendar-read", {**context, "action": "recover"}), request, True)
    except ValueError:
        block = None
    if not block:
        return {"status": "failed", "reply": f'Saved “{title}” in Junction for {time_label(request["start"])}. Google Calendar did not verify an alert. Retry to check the same reminder.'}

    def finish(s):
        s["reminders"][key]["event"] = block
        s.setdefault("task_bookings", {})[request["task_id"]] = {**block, "confirmed_at": now()}

    change_state(finish)
    return reminder_result(title, request["start"], block)


def reminder_result(title, start, block):
    alert = ("Google Calendar verified a popup set for that time. Delivery hasn't been observed."
             if block["alert_verified"] else "Google Calendar confirmed the private event, but no popup was verified.")
    return {"reply": f'Saved “{title}” for {time_label(start)}. {alert}', "calendar_block": block}


def create_calendar_event(intent, run):
    visibility = intent.get('visibility') or 'private'
    if visibility != 'private':
        raise ValueError('Calendar creation currently supports private blocks only. No event was created.')
    start, end = (parse_time(intent[field]) for field in ("when", "end"))
    if end <= start:
        raise ValueError("Choose an end after the start, with the correct end date.")
    if start <= current_time():
        raise ValueError("That Calendar time has passed. Choose a future time.")
    key = "|".join((normalize(intent["item"]), start.isoformat(), end.isoformat()))
    saved = state()
    prior = saved.get("calendar_adds", {}).get(key)
    if prior and prior.get("event"):
        block = prior["event"]
        trace = run("calendar-read", {"action": "event", "calendar_id": block["calendar_id"], "event_id": block["event_id"]})
        if len(trace) == 1 and trace[0]["tool"] == "google_calendar.read_event" and was_read(trace[0]):
            event = payload(trace[0])
            if event.get("id") == block["event_id"] and matches_booking(event, prior):
                return {"reply": f'Your primary Google Calendar already has private “{block["title"]}” for {slot_label(start, end)}. No guests. Google read-back verified.',
                        "calendar_block": block}
        raise ValueError("Junction couldn’t reverify the earlier event at that time. Check Google Calendar before adding another.")
    request = prior or {"id": uuid.uuid4().hex, "title": intent["item"], "start": start.isoformat(), "end": end.isoformat(), 'visibility': visibility}
    if not prior:
        change_state(lambda s: s.setdefault("calendar_adds", {}).__setitem__(key, request))
    context = {**request, 'visibility': visibility, "description": MARKER + request["id"], "action": "recover" if prior else "book"}
    trace = run("calendar-read" if prior else "calendar-book", context)
    block, error, uncertain = check_booking(trace, request, recovery=bool(prior))
    if not block and uncertain and not prior:
        block, _, _ = check_booking(run("calendar-read", {**context, "action": "recover"}), request, recovery=True)
    if not block:
        if not uncertain:
            change_state(lambda s: s["calendar_adds"].pop(key, None))
        raise ValueError(error.replace(" Your task is saved.", ""))

    def commit(s):
        stamp = now()
        event = {**block, "kind": "event", "confirmed_at": stamp}
        s["calendar_adds"][key]["event"] = event
        s.setdefault("calendar_changes", []).append({"title": block["title"], "reason": "Created for " + time_label(block["start"]),
                                                      "url": block["url"], "at": stamp})
        del s["calendar_changes"][:-50]

    change_state(commit)
    return {"reply": f'Added private “{block["title"]}” to your primary Google Calendar for {slot_label(start, end)}. No guests. Google read-back verified.',
            "calendar_block": block}


def saved_plan(saved, route, at):
    day = dt.date.fromisoformat(route["when"])
    hours = (12, 18) if route["afternoon"] else (9, 12) if route["morning"] else None
    plan = build_plan(saved, at, day=day, hours=hours)
    tasks = saved.get("tasks", {})
    ids = [item["task_id"] for item in plan["considered"]] + plan["waiting"] + plan["done"]
    plan["tasks"] = {ident: tasks[ident] for ident in ids}
    if not plan["blocks"]:
        return {"reply": "No open tasks fit that window." if plan["considered"] else "There are no open tasks in the saved plan.", "work_plan": plan}
    label = day.strftime("%A, %d %B %Y")
    return {"reply": f'Here are options for {label} from your saved tasks and Calendar.', "work_plan": plan}


def calendar_read(saved, route):
    day = route["when"]
    agenda = saved.get("work_sync", {}).get("agenda")
    start = parse_time(day + "T00:00:00+05:30")
    end = start + dt.timedelta(days=1)
    if not agenda or not (parse_time(agenda["start"]) <= start and end <= parse_time(agenda["end"])):
        raise ValueError("The saved Calendar doesn't cover that date. Check sources to refresh it.")
    def overlaps(event):
        if len(event["start"]) == 10:
            return event["start"] <= day < event["end"]
        begin, finish = parse_time(event["start"]), parse_time(event["end"])
        return begin < end and (begin >= start if begin == finish else finish > start)
    events = [event for event in known_events(saved) if overlaps(event)]
    label = start.strftime("%A, %d %B %Y")
    lines = [(parse_time(event["start"]).astimezone(IST).strftime("%H:%M") if len(event["start"]) > 10 else "All day")
             + "  " + event["title"] for event in sorted(events, key=lambda event: event["start"])]
    return {"reply": f'Saved Calendar · {label}\n' + ("\n".join(lines) if lines else "No events in the saved day plan.")}


def plan_mail(text, plan, job):
    options = [{"title": task["title"], "project": task["project"]} for task in plan["tasks"].values()
               if task["status"] == "pending"]
    output = timed_connector("plan-mail", {"question": text, "tasks": options[:20]}, job)
    trace = calls(output)
    allowed = {"gmail." + name for name in ("search_emails", "search_email_ids", "read_email",
                                           "batch_read_email", "read_email_thread", "batch_read_email_threads")}
    if not trace or any(call["tool"] not in allowed or not was_read(call) for call in trace):
        raise ValueError("The Gmail context did not pass validation.")
    actual = {row["id"]: row for call in trace for row, _ in message_data(payload(call))}
    selected = json.loads((output / "response.txt").read_text())["items"]
    verified = []
    for item in selected[:3]:
        row = actual.get(item["id"])
        quote_text = item["quote"].strip()
        if not row or not re.fullmatch(r"[a-f0-9]+", row["id"], re.I) or len(quote_text) < 8:
            continue
        if normalize(quote_text) not in normalize(body_text(row["payload"])):
            continue
        subject = next((header["value"] for header in row["payload"].get("headers", [])
                        if header["name"].lower() == "subject"), "Gmail")
        verified.append({"title": subject, "quote": quote_text[:300], "why": item["why"][:240],
                         "url": "https://mail.google.com/mail/u/0/#all/" + row["id"]})
    return verified


def prepare_actions(job):
    """Extract changed conversations only; existing fingerprints are durable cache keys."""
    history=[]
    with db() as connection:
        for old_row in connection.execute("SELECT content FROM jobs WHERE status='complete' ORDER BY rowid DESC LIMIT 20"):
            old_job=json.loads(old_row[0])
            history.extend(old_job.get('result',{}).get('day_plan',{}).get('priorities',[]))
    while True:
        inputs=extraction_input(state(),history)
        if not inputs: break
        if time.time() >= job.get('refresh_deadline', float('inf')):
            change_state(lambda s:s.update(context_extraction_status={'status':'failed','at':now(),'error':'Refresh time limit reached; saved understanding retained.'}))
            break
        if inputs:
            set_job_stage(job,'extracting','Chat reading finished · extracting unfinished actions')
            change_state(lambda s:s.update(context_extraction_status={'status':'running','at':now(),'chat_ids':[x['id'] for x in inputs]}))
            started_extract=time.perf_counter()
            try:
                answer,evidence_dir=tool_free(execute,'context-extract',{'conversations':inputs})
                def extract(s):
                    store_extractions(s,answer,current_time(),inputs)
                    if any(s.get('context_extractions',{}).get(row['id'],{}).get('fingerprint') != s['automatic_chats'][row['id']]['fingerprint'] for row in inputs):
                        raise ValueError('Extraction did not cover every changed conversation; keeping the last prepared context.')
                    s['context_extraction_status']={'status':'complete','at':now(),'run_dir':evidence_dir,'chat_ids':[x['id'] for x in inputs]}
                change_state(extract)
            except (ValueError,OSError,SystemExit,KeyError) as error:
                change_state(lambda s:s.update(context_extraction_status={'status':'failed','at':now(),'error':str(error)[:400]}))
                break
            job['timing']['extraction_ms']=round(job['timing'].get('extraction_ms',0)+(time.perf_counter()-started_extract)*1000,2)


def reconcile_discovery(job=None):
    """Interpret semantic identity once per changed source/task inventory."""
    request=discovery_inputs(state(),plan_id=job['id'] if job and job.get('route',{}).get('operation')=='refresh_plan' else None)
    if not request:return
    if job:set_job_stage(job,'reconciling','Checking new actions against all saved tasks and accepted suggestions')
    began=time.perf_counter()
    try:
        answer,evidence=tool_free(execute,'reconcile-actions',request)
        change_state(lambda s:store_discovery(s,answer,request,now()))
    except (ValueError,OSError,RuntimeError,SystemExit) as error:
        change_state(lambda s:s.update(discovery_reconciliation_issue=str(error)[:500]))
        raise ValueError('New-work reconciliation could not finish. No unverified suggestions were displayed. '+str(error))
    finally:
        if job:job['timing']['reconciliation_ms']=round((time.perf_counter()-began)*1000,2)


def refresh_sources(job, route, raw_text):
    """Independent source checks share a bounded refresh, never a second scan."""
    deadline = job['refresh_deadline']
    sources={}
    def google():
        token = REFRESH_DEADLINE.set(deadline)
        try:
            sources['google']=sync_work(for_plan=True, job=job, include_scratchpad=not route.get('background') and notes_requested(raw_text), fresh_research=True)
        except (Exception, SystemExit) as error:
            sources['google']={'coverage_gaps':['Google source check could not finish: '+str(error)[:250]]}
            change_state(lambda s:s.setdefault('work_sync',{}).update(status='partial',
                issues={'gmail':'Source check could not finish: '+str(error)[:250], 'calendar':'Source check could not finish: '+str(error)[:250]}))
        finally: REFRESH_DEADLINE.reset(token)
    reader = None
    if route.get('read_google', True):
        set_job_stage(job, 'google', 'Refreshing Gmail and Calendar')
        reader = threading.Thread(target=google, daemon=True)
        reader.start()
    if route.get('read_chat', True):
        set_job_stage(job, 'chat', 'Reading recent ChatGPT context')
        sources['chat']=refresh_chat_history(job, timeout=max(.01, min(180, deadline-time.time())))
    if reader:
        reader.join()  # runner and lock acquisition both observe the shared deadline
    return sources


def run_routed_job(job, route, raw_text):
    with channels.use(job.get('channel_id')):
        return _run_routed_job(job, route, raw_text)


def _run_routed_job(job, route, raw_text):
    began = time.perf_counter()
    refresh_token = None
    if route.get('operation') == 'refresh_plan':
        job['refresh_deadline'] = time.time()+210
        refresh_token = REFRESH_DEADLINE.set(job['refresh_deadline'])
    try:
        if route["operation"] == "refresh_plan":
            from research import execute as fresh_research
            result = fresh_research(__import__('sys').modules[__name__],job,route,raw_text)
        elif route["system"] == "planner":
            result = saved_plan(state(), route, current_time())
            try:
                result["mail_context"] = plan_mail(raw_text, result["work_plan"], job)
                if not result["mail_context"]:
                    result["reply"] += " Gmail had no matching update that changed those options."
            except (ValueError, OSError, RuntimeError, SystemExit):
                result["reply"] += " Gmail could not be verified."
                result["status"] = "failed"
        else:
            run = lambda mode, context: run_calendar(mode, context, job)
            operation = route["operation"]
            if operation in {"move", "remind", "create", "cancel"}:
                if not BOOKING_LOCK.acquire(blocking=False):
                    raise ValueError("Another Google Calendar action is pending. Try again when it finishes.")
                try:
                    calendar_handlers = {"move": move_calendar, "remind": save_reminder, "create": create_calendar_event, 'cancel':cancel_calendar}
                    result = calendar_handlers[operation](route, run)
                finally:
                    BOOKING_LOCK.release()
            else:
                _, reply, block = calendar_action(route["booking"], run)
                result = {"reply": reply, "calendar_block": block}
        remember_calendar_result(result)
        job.update(status=result.pop("status", "complete"), result=result)
    except (ValueError, OSError, RuntimeError, SystemExit) as exc:
        reply=str(exc)
        if route.get('system')=='google_calendar' and route.get('operation')=='create' and 'busy' in reply.lower():
            reply=f'{calendar_when(route["when"])} is busy in Google Calendar. No event was created. Which date or time would you prefer?'
            change_state(lambda s:s.update(pending_clarification={'action':route,'at':now(),'question':reply}))
        job.update(status="failed", result={"reply": reply})
    except Exception as exc:
        print("Routed action:", type(exc).__name__, flush=True)
        job.update(status="failed", result={"reply": "Junction could not verify the result. Check the item or retry the request."})
    finally:
        job["timing"]["action_ms"] = round((time.perf_counter() - began) * 1000, 2)
        job["completed_at"] = now()
        if route["operation"] == "refresh_plan":
            job.update(stage="complete" if job["status"] in {"complete","partial"} else "failed",
                       stage_label="Refresh incomplete; saved information retained" if job["status"] == "partial" else "Plan saved" if job["status"] == "complete" else "Refresh failed; saved plan retained")
            job.setdefault("stages", []).append({"stage":job["stage"], "label":job["stage_label"], "at":job["completed_at"]})
        save_job(job)
        if refresh_token is not None: REFRESH_DEADLINE.reset(refresh_token)


def open_prepared_plan(plan_id):
    """Open the exact offered result without scheduling another source refresh."""
    def show(saved):
        plan = saved.get('prepared_plan', {})
        if not plan_id or plan.get('id') != plan_id or plan.get('date') != current_time().date().isoformat():
            raise ValueError('The prepared plan changed. Refresh Junction to open the latest result.')
        saved['day_recommendation'] = decorate_plan(saved, plan)
    saved = change_state(show)
    return {'work':work_payload(saved), 'day_plan':saved['day_recommendation'],
            'reply':'Opened the updated plan.', 'status':'complete'}


def route_result(raw_text, request_id, selection=None, channel_id=None):
    import sys
    from conversation import dispatch
    with LOCK, channels.use(channel_id):
        return dispatch(sys.modules[__name__], raw_text, request_id, selection)


def legacy_route_result(raw_text, request_id):
    at = current_time()
    began = time.perf_counter()
    with LOCK:
        saved = state()
        previous = get_job(request_id)
        if previous:
            if previous.get("request_text") != raw_text:
                raise ValueError("Retry the same request or start a new one.")
            if previous["status"] not in {"failed", "interrupted"}:
                return 202, {"job": job_progress(previous)}
        prior = saved.get("request_receipts", {}).get(request_id)
        if prior and "route" in prior:
            if prior["request"] != raw_text:
                raise ValueError("Retry the same request or start a new one.")
            return 200, {"route": prior["route"], "reply": prior["reply"], "status": "complete",
                         "work": work_payload(saved), "timing": {"routing_ms": round((time.perf_counter() - began) * 1000, 3), "tools": []}}
        pending=saved.get('pending_clarification',{})
        followup=raw_text.strip(' .?!').lower()
        if pending and (at-parse_time(pending['at'])).total_seconds()<1800 and re.fullmatch(r'today|tomorrow|\d{4}-\d{2}-\d{2}',followup):
            from router import day_for
            old=pending['action'];start=parse_time(old['when']);end=parse_time(old['end'])
            day=day_for(followup,at);new_start=start.replace(year=day.year,month=day.month,day=day.day)
            route={**old,'when':new_start.isoformat(),'end':(new_start+(end-start)).isoformat(),'recognition':'clarification-followup'}
        else:
            route = classify(saved, raw_text, at)
        interpretation_ms = None
        if route.get('unrecognized'):
            interpreted_at=time.perf_counter()
            try:
                answer, evidence_dir=tool_free(execute,'classify',{'request':raw_text,'tasks':[t['title'] for t in saved.get('tasks',{}).values() if t['status']!='deleted'][:80]})
                candidate=interpreted_route(saved,answer,at,raw_text)
                if candidate and candidate['operation']!='clarify' and (candidate['system']!='planner' or re.search(r'plan|priorit|work|what',raw_text,re.I)):
                    route=candidate
                    route['recognition']='model-classification'
                else:
                    route={'operation':'clarify','system':'none','item':None,'when':None,'question':candidate.get('question') or answer.get('question') or 'Which item and action do you mean?'}
            except (ValueError,OSError,SystemExit,KeyError):
                route={'operation':'clarify','system':'none','item':None,'when':None,'question':'What item should I change, and how?'}
            interpretation_ms=round((time.perf_counter()-interpreted_at)*1000,2)
        info = {key: route[key] for key in ("operation", "system", "item", "when")}
        info['target_label']=saved.get('tasks',{}).get(route.get('item'),{}).get('title') or route.get('item')
        timing = {"routing_ms": round(max(0,(time.perf_counter() - began) * 1000 - (interpretation_ms or 0)), 3), "tools": []}
        timing['recognition']=route.get('recognition','local')
        if interpretation_ms is not None: timing['classification_ms']=interpretation_ms
        if route["operation"] == "clarify":
            return 200, {"route": info, "timing": timing, "reply": route["question"], "status": "clarification"}
        operation, system = route["operation"], route["system"]
        if operation == "refresh_plan":
            active = get_refresh_job(running_only=True)
            if active:
                active['show_when_ready'] = True
                save_job(active)
                return 202, {"job":job_progress(active), "coalesced":True, 'work':work_payload(saved)}
            # An explicit request always acquires current sources. A saved plan
            # remains visible with its original timestamp until this job saves.
            route.update(read_chat=True, read_google=True, background=False)
        if operation == "adjust_plan":
            def adjust(s):
                s["day_recommendation"] = {**build_day_plan(s, at, route["direction"], plan_id=request_id), "id": request_id}
            saved = change_state(adjust)
            plan = saved["day_recommendation"]
            reply = "Updated this plan." if plan["direction_applied"] else "No task matched that direction."
            return 200, {"reply": reply, "day_plan": plan, "route": info,
                         "timing": timing, "status": "complete", "work": work_payload(saved)}
        if system == "projects":
            details = route["details"]
            if operation == 'create_project':
                outcome = []
                saved = change_state(lambda s:outcome.append(create_project(s,details['project'],at)))
                entity, created = outcome[0]
                reply = ('Created' if created else 'Already saved') + f' project “{entity["name"]}”.'
                return 200, {'reply':reply,'project_id':entity['id'],'route':info,'timing':timing,'status':'complete','work':work_payload(saved)}
            if operation == "batch":
                batch = preview_batch(saved, details["project"], details["titles"])
                change_state(lambda s: s.update(project_batch={**batch, "id": request_id}))
                return 200, {"reply": "Review these tasks before saving.", "batch": {**batch, "id": request_id},
                             "route": info, "timing": timing, "status": "complete"}
            change_state(lambda s: project_instruction(s, details["project"], details["text"], at))
            return 200, {"reply": f'Saved ongoing instructions for “{details["project"]}”.',
                         "route": info, "timing": timing, "status": "complete", "work": work_payload(state())}
        if (system == "google_calendar" and operation != "read") or route.get("gmail") or operation == "refresh_plan":
            job = {"id": request_id, "status": "running", "kind": "routed", "route": info, "timing": timing,
                   "created_at": now(), "request_text": raw_text, "resolved_action":route}
            if operation == "refresh_plan":
                job.update(stage="starting", stage_label="Starting your day refresh")
            save_job(job)
            threading.Thread(target=run_routed_job, args=(job, route, raw_text), daemon=True).start()
            return 202, {"job": job_progress(job)}
        action_started = time.perf_counter()
        if system == "tasks":
            prior = saved.get("request_receipts", {}).get(request_id)
            if prior:
                if prior["request"] != raw_text:
                    raise ValueError("Retry the same request or start a new one.")
                result = {"reply": prior["reply"]}
            else:
                def apply(s):
                    reply = apply_queue_command(s, route["task"], at)
                    target = s.get('last_manual_task') if route['task']['action']=='add' else route['task'].get('task_id')
                    if target:
                        s['task_reference'] = {'task_id':target, 'at':at.isoformat()}
                    receipts = s.setdefault("request_receipts", {})
                    receipts[request_id] = {"reply": reply, "request": raw_text, "route": info}
                    if len(receipts) > 150:
                        receipts.pop(next(iter(receipts)))
                saved = change_state(apply)
                result = {"reply": saved["request_receipts"][request_id]["reply"]}
        elif system == "planner":
            result = saved_plan(saved, route, at)
        else:
            result = calendar_read(saved, route)
        timing["action_ms"] = round((time.perf_counter() - action_started) * 1000, 3)
        return 200, {**result, "route": info, "timing": timing, "status": "complete", "work": work_payload(saved)}


def calendar_action(intent, run=None):
    run = run or run_calendar
    if not BOOKING_LOCK.acquire(blocking=False):
        raise ValueError("Junction is already checking a calendar block. Try again when it finishes.")
    try:
        at = current_time()
        saved = state()
        task = booking_task(saved, intent["target"], at) if "task_id" not in intent else saved.get("tasks", {}).get(intent["task_id"])
        if not task or task["status"] != "pending":
            raise ValueError("Choose an open task to schedule.")
        ident = task["id"]
        existing = saved.get("task_bookings", {}).get(ident)
        if existing and not existing.get("cancelled") and parse_time(existing["end"]) > at:
            label = slot_label(parse_time(existing["start"]).astimezone(IST), parse_time(existing["end"]).astimezone(IST))
            return saved, f'“{task["title"]}” already has a linked Google Calendar block on {label}.', existing
        if intent["action"] == "find":
            sync = saved.get("work_sync", {})
            checked = sync.get("calendar_checked_at")
            calendar = sync.get("calendar") if checked and at - parse_time(checked) <= dt.timedelta(minutes=10) and not sync.get("issues", {}).get("calendar") else None
            if not calendar:
                context = {"action": "availability", "range_start": at.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
                           "range_end": (at + dt.timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()}
                trace = run("calendar-read", context)
                if all(call["tool"] in {"google_calendar.list_calendars", "google_calendar.get_availability"} for call in trace):
                    _, calendar = calendar_evidence(trace)
            if calendar:
                # A freshly written local block may predate the background free/busy snapshot.
                local = [{"start": block["start"], "end": block["end"]} for block in saved.get("task_bookings", {}).values() if not block.get("cancelled")]
                calendar = {**calendar, "windows": [{**row, "busy": row["busy"] + local} for row in calendar["windows"]]}
            slot = propose(saved, task, intent["minutes"], intent.get("day"), at, calendar)
            def store_slot(s):
                if s["tasks"][ident]["status"] != "pending":
                    raise ValueError("That task changed while I checked Calendar.")
                s.setdefault("task_slots", {})[ident] = slot
                s["task_reference"] = {"task_id": ident}
            updated = change_state(store_slot)
            label = slot_label(parse_time(slot["start"]), parse_time(slot["end"]))
            return updated, f'Suggested {label} for “{task["title"]}”.', slot
        pending = saved.get("booking_attempts", {}).get(ident)
        if pending:
            booking = pending
        else:
            start, end = intent["exact"] if "exact" in intent else exact_slot(intent, saved, task, at)
            if start <= at:
                raise ValueError("Choose a time in the future. Your task is saved.")
            booking = {"id": uuid.uuid4().hex, "start": start.isoformat(), "end": end.isoformat(),
                       "title": "Focus: " + task["title"]}
            change_state(lambda s: s.setdefault("booking_attempts", {}).__setitem__(ident, booking))
        context = {**booking, "description": MARKER + booking["id"], "action": "recover" if pending else "book"}
        trace = run("calendar-read" if pending else "calendar-book", context)
        block, error, uncertain = check_booking(trace, booking, recovery=bool(pending))
        if not block and uncertain and not pending:
            try:
                block, _, _ = check_booking(run("calendar-read", {**context, "action": "recover"}), booking, recovery=True)
            except ValueError:
                pass
        if not block:
            if not uncertain:
                change_state(lambda s: s["booking_attempts"].pop(ident, None))
            raise ValueError(error)
        def store_block(s):
            stamp = now()
            s.setdefault("task_bookings", {})[ident] = {**block, "confirmed_at": stamp}
            s.get("task_slots", {}).pop(ident, None)
            s["booking_attempts"].pop(ident, None)
            s["task_reference"] = {"task_id": ident}
            s.setdefault("calendar_changes", []).append({"title": task["title"], "at": stamp, "url": block["url"],
                                                        "reason": "Booked a focus block for " + calendar_when(block["start"])})
            del s["calendar_changes"][:-50]
        updated = change_state(store_block)
        label = slot_label(parse_time(block["start"]), parse_time(block["end"]))
        return updated, f'Booked and linked “{task["title"]}” in Google Calendar for {label}.', block
    finally:
        BOOKING_LOCK.release()


def recommendation_slot(saved, row, value, at, ident):
    selected = value.get("start")
    if selected:
        if not isinstance(selected, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", selected):
            raise ValueError("Choose a date and time in IST.")
        start = parse_time(selected + ":00+05:30")
        if start.date() not in {at.date(), at.date() + dt.timedelta(days=1)}:
            raise ValueError("Choose a time today or tomorrow in IST.")
        return start, start + dt.timedelta(minutes=row["minutes"])
    if row.get("start"):
        return parse_time(row["start"]), parse_time(row["end"])
    linked = saved.get("task_bookings", {}).get(ident, {})
    if not linked or linked.get("cancelled") or parse_time(linked["end"]) <= at:
        raise ValueError("Choose a start time in IST.")
    return parse_time(linked["start"]), parse_time(linked["end"])


def refresh_saved_day_plan(saved, at, *, from_source=False):
    if from_source and get_refresh_job(running_only=True): return
    plan = saved.get("day_recommendation")
    if plan and plan.get('research_version'):
        saved['day_recommendation']=__import__('research').decorate(saved,plan,at)
        return
    if plan and plan["date"] == at.date().isoformat():
        saved["day_recommendation"] = {**plan, **build_day_plan(saved, at, plan.get("direction", ""), plan_id=plan["id"]), "id": plan["id"], **({"source_reconciled_at":at.isoformat()} if from_source else {})}


def capture_proposal_action(value):
    at = current_time()
    ident, operation = value.get("proposal_id"), value.get("action")
    changes = {}

    def update(saved):
        plan=saved.get('day_recommendation') or {}
        draft=next((r for r in plan.get('priorities',[]) if r.get('proposal_id')==ident),None) if plan.get('research_version') else raw_candidates(saved).get(ident) or chat_proposals(saved,include_dismissed=True,include_tracked=True).get(ident)
        if not draft:
            raise ValueError("This commitment is no longer open for review.")
        draft['approved_task_id']=draft.get('existing_task_id')
        draft['dismissed']=is_dismissed(saved,proposal_id=ident)
        row = draft
        plan_id = value.get("plan_id")
        if plan_id and operation != "review":
            plan = saved.get("day_recommendation") or {}
            row = next((item for item in plan.get("priorities", ()) if item.get("proposal_id") == ident), None)
            already=(saved.get("accepted_suggestions",{}).get(ident) or {}).get("task_id")
            if (not row and not (already and operation=="today")) or plan.get("id") != plan_id or plan.get("date") != at.date().isoformat():
                raise ValueError("Refresh today's recommendations before changing this one.")
        if operation == "review":
            if not draft.get("dismissed"):raise ValueError("This suggestion is not dismissed.")
            if draft.get("review_only_reason"):raise ValueError(draft["review_only_reason"]+". This record remains available for evidence review without reopening its task.")
            plan=saved.get('day_recommendation') or {}
            record_dismissal(saved,plan.get('id'),proposal_id=ident,task_id=draft.get('task_id'),title=draft['title'],at=at.isoformat(),action='review')
            changes["reply"] = "Returned this suggestion for review. No task was created."
        elif operation == "edit":
            if draft["approved_task_id"]:
                raise ValueError("Edit this title in Tasks now that it has been added.")
            edit_chat_proposal(saved, draft, value)
            changes["reply"] = "Updated the proposal title."
        elif operation == "dismiss":
            plan=saved.get('day_recommendation') or {}
            record_dismissal(saved,plan.get('id'),proposal_id=ident,task_id=draft.get('task_id'),title=draft['title'],at=at.isoformat(),evidence=draft['source'])
            changes["reply"] = "Hidden in this plan. A new plan will reconsider unfinished work."
        elif operation in {"today", "book"}:
            if operation == "book":
                exact = recommendation_slot(saved, row, value, at, draft["task_id"])
                linked = saved.get("task_bookings", {}).get(draft["task_id"], {})
                if exact[0] <= at and (not linked or linked.get("cancelled") or parse_time(linked["end"]) <= at):
                    raise ValueError("Choose a time in the future.")
                changes["exact"] = exact
            task = (__import__('research').accept(saved,draft,at) if draft.get('research_run_id') else accept_chat_proposal(saved,draft,at) if draft.get('chat_id') in saved.get('captured_chats',{})
                    and draft.get('chat_id') not in saved.get('automatic_chats',{}) else accept_discovery(saved, draft, at))
            changes["task_id"] = task["id"]
            if operation == "today":
                if draft.get('research_run_id'):
                    label=__import__('research').task_label(task,at)
                    changes['reply']=(('Previously accepted · '+task['status']) if task['status'] in {'done','deleted'} else label)+' · '+task['title']
                elif task["id"] in workday_view(saved, at)["queue"]:
                    label = "Added to Today" if not draft["task_id"] else "Already in Today"
                    changes["reply"] = f'{label} · {task["title"]}'
                else:
                    changes["reply"] = "Already tracked · "+task["title"]+". Its status and planned date are unchanged."
        else:
            raise ValueError("Choose an action for the commitment proposal.")
        refresh_saved_day_plan(saved, at)

    saved = change_state(update)
    if operation == "book":
        try:
            saved, reply, block = calendar_action({"action": "book", "task_id": changes["task_id"], "exact": changes["exact"]})
        except (ValueError, OSError, RuntimeError, SystemExit) as error:
            reply = str(error)
            if "task is saved" not in reply.lower():
                reply += " Your task is saved."
            return {"work": work_payload(state()), "reply": reply, "status": "failed"}
        return {"work": work_payload(saved), "reply": reply, "calendar_block": block}
    return {"work": work_payload(saved), "reply": changes["reply"]}


def recommendation_action(value):
    at = current_time()
    ident, operation = value.get("task_id"), value.get("action")
    result = []
    exact = None

    def update(saved):
        nonlocal exact
        plan = saved.get("day_recommendation")
        row = next((row for row in plan["priorities"] if row["task_id"] == ident), None) if plan else None
        if not row or plan["id"] != value.get("plan_id") or plan["date"] != at.date().isoformat():
            raise ValueError("Refresh today's recommendations before changing this one.")
        task = saved.get("tasks", {}).get(ident)
        if not task or task["status"] != "pending":
            raise ValueError("This recommendation no longer points to an open task.")
        if operation == "dismiss":
            record_dismissal(saved,plan['id'],task_id=ident,title=row['title'],at=at.isoformat(),evidence=row.get('source'))
            row["dismissed"] = True
            result.append("Hidden in this plan. A new plan will reconsider unfinished work.")
        elif row.get("dismissed"):
            raise ValueError("This recommendation was dismissed.")
        elif operation == "today":
            reply = (f'“{task["title"]}” is already in Today.' if ident in workday_view(saved, at)["queue"]
                     else change_task(saved, {"action": "restore", "task_id": ident}, at))
            result.append(reply)
        elif operation == "book":
            exact = recommendation_slot(saved, row, value, at, ident)
        else:
            raise ValueError("Choose a recommendation action.")

    saved = change_state(update)
    if operation == "book":
        saved, reply, block = calendar_action({"action": "book", "task_id": ident, "exact": exact})
        return {"work": work_payload(saved), "reply": reply, "calendar_block": block}
    return {"work": work_payload(saved), "reply": result[0]}


def timed_connector(mode, context, job):
    def started(out):
        if job is not None:
            job["output_dir"] = str(out);save_job(job)
    progress_event={}
    def observed(item):
        if job is None:return
        from calendar_execution import absence
        if mode=='calendar-book' and item['tool']=='google_calendar.create_event' and was_read(item):
            progress_event.update(event_id=payload(item).get('id'),calendar_id=item.get('arguments',{}).get('calendar_id'))
        event=progress_event or {'event_id':context.get('event_id'),'calendar_id':context.get('calendar_id')}
        if not event.get('event_id') or (item['tool']!='google_calendar.create_event' and item.get('arguments',{}).get('event_id')!=event['event_id']):return
        label=None
        if item['tool'] in {'google_calendar.create_event','google_calendar.delete_event','google_calendar.update_event','google_calendar.respond_event'}:
            label='Write succeeded · provider verification pending' if was_read(item) else 'Write failed · checking outcome'
        elif item['tool']=='google_calendar.read_event':
            label='Target cancellation verified · final scope check pending' if absence(item,event) else 'Readback received · validating saved fields'
        if label:
            rows=job.setdefault('item_progress',[]);key=(event['calendar_id'],event['event_id'])
            row=next((r for r in rows if (r['calendar_id'],r['event_id'])==key),None)
            if row:row.update(label=label,at=now())
            else:rows.append({**event,'title':(context.get('verified_event') or {}).get('summary') or context.get('title') or event['event_id'],'label':label,'at':now()})
            save_job(job)
    def complete(out):
        trace=calls(out)
        if mode=='calendar-book':
            block,_,_=check_booking(trace,context)
            return bool(block)
        if mode!='calendar-action':return False
        if context.get('action')=='rename':
            return bool(attest_rename(trace,context,context['verified_event']))
        if context.get('action')=='move':
            block,moved=attest_move(trace,context)
            return bool(block and moved)
        if context.get('action')!='verified_remove':return False
        from calendar_execution import absence
        writes=[(i,c) for i,c in enumerate(trace) if c['tool']=='google_calendar.delete_event']
        if len(writes)!=1 or any(c['tool'] not in READS|{'google_calendar.delete_event'} for c in trace):return False
        index,write=writes[0];args=write.get('arguments',{})
        if args.get('calendar_id')!=context['calendar_id'] or args.get('event_id')!=context['event_id'] or not was_read(write):return False
        return any(absence(c,context) for c in trace[index+1:])
    result = execute(mode, context=context, on_start=started, on_tool=observed, completion_check=complete)
    output = Path(result["output_dir"])
    if job is not None:
        started_calls = {}
        timing = job["timing"]
        timing['runner_startup_ms']=round(timing.get('runner_startup_ms',0)+result.get('startup_ms',0),2)
        if (output/'host-completion.json').exists():
            timing.setdefault('host_verified_runner_stops',[]).append(json.loads((output/'host-completion.json').read_text()))
        timing["connector_runner_ms"] = round(timing.get("connector_runner_ms", 0) + result.get("total_ms", 0), 2)
        timing_path = output / "timing.jsonl"
        if timing_path.is_file():
            for line in timing_path.read_text().splitlines():
                row = json.loads(line)
                if row["tool"] and row["type"] == "item.started":
                    started_calls[row["id"]] = row["ms"]
                if row["tool"] and row["type"] == "item.completed":
                    timing.setdefault("tools", []).append(
                        {"name": row["tool"], "ms": round(row["ms"] - started_calls.get(row["id"], row["ms"]), 2)})
    return output


def record_calendar_scope_reads(trace, job=None):
    found=[]
    def record(s):
        found.extend(observe_reads(s,trace,now()))
    change_state(record)
    if found and job is not None:
        job['scope_discrepancy_notice']=found[0]['reply']
    return trace


def run_calendar(mode, context, job=None):
    # The write runner retains automatic approval review. This additional host
    # policy cannot be lifted by a user confirmation or model output.
    if mode=='calendar-action' and context.get('action')!='remind':
        require_non_recurring({**(context.get('verified_event') or context),'calendar_id':context.get('calendar_id','primary')},state())
        if not context.get('verified_event'):
            from calendar_execution import event_read
            event={'event_id':context['event_id'],'calendar_id':context['calendar_id']}
            require_non_recurring({**event_read(run_calendar('calendar-read',{'action':'event',**event},job),event),'calendar_id':event['calendar_id']},state())
    from calendar_transport import supported, execute as direct_calendar
    if supported(mode, context):
        return record_calendar_scope_reads(direct_calendar(mode, context, ROOT, job),job)
    try:
        output = timed_connector(mode, context, job)
        trace = calls(output)
        run = json.loads((output/'run.json').read_text())
        if not run.get('process_passed') and not trace:
            raise ValueError('The signed-in Calendar runner did not execute the operation. '+run.get('error','Check the saved runner log.'))
        if mode in ("calendar-book", "calendar-action") and not any(call["tool"] == "google_calendar.create_event" for call in trace):
            for line in (output / "events.jsonl").read_text().splitlines():
                entry = json.loads(line)
                call = entry.get("item", {})
                if entry.get("type") == "item.started" and call.get("tool") == "google_calendar.create_event":
                    trace.append(call)
                    break
        if mode == 'calendar-action' and context.get('action') in ['verified_remove','verified_decline'] and not any(c['tool'] in ['google_calendar.delete_event','google_calendar.respond_event'] for c in trace):
            response = (output/'response.txt').read_text() if (output/'response.txt').exists() else ''
            raise ValueError('Calendar runner did not execute the authorized operation. '+response[:1200])
        return record_calendar_scope_reads(trace,job)
    except ValueError:
        raise
    except (OSError, RuntimeError, SystemExit):
        raise ValueError("The signed-in Google Calendar connection didn't complete. Your task is saved.")


def fresh_sync_state(saved, include_scratchpad=False):
    # Cursors describe coverage, not cached findings. Dropping them forces every
    # Plan my day run back into the capped 45-day bootstrap and starves refresh.
    sync=saved.get('work_sync',{})
    from mail_coverage import context as mail_context
    return {'tasks':{}, 'notes':saved.get('notes',[]) if include_scratchpad else [],
            'captures':saved.get('captures',[]) if include_scratchpad else [],
            '_mail_context':mail_context(saved),
            'work_sync':{k:sync[k] for k in ['gmail_cursor','day_plan_gmail_cursor'] if sync.get(k)}}


def sync_work(*, run_dir=None, for_plan=False, job=None, include_scratchpad=False, fresh_research=False):
    remaining = max(.01, (REFRESH_DEADLINE.get() or (time.time()+90))-time.time())
    if not SYNC_LOCK.acquire(timeout=remaining if for_plan else 0):
        change_state(lambda s:s.setdefault('work_sync',{}).update(status='partial', issues={'gmail':'Another source read did not finish in time.','calendar':'Another source read did not finish in time.'}))
        return
    try:
        at = current_time()
        source_state=state()
        if fresh_research:
            # Fresh evidence with the last verified coverage boundary.
            source_state=fresh_sync_state(source_state, include_scratchpad)
        context = sync_context(source_state, at, for_plan=for_plan, include_scratchpad=include_scratchpad)
        if run_dir:
            request = Path(run_dir, "request.txt").read_text()
            context = json.loads(request.split("HOST CONTEXT (user request and local evidence):\n", 1)[1])
            at = parse_time(json.loads(Path(run_dir, "run.json").read_text())["started_at"]).astimezone(IST)

        def mark_running(saved):
            saved.setdefault("work_sync", {}).update(status="checking", started_at=at.isoformat())
        change_state(mark_running)
        interrupted_issue=None
        if not run_dir:
            run_dir = timed_connector("task-sync", context, job)
            run = json.loads((run_dir / "run.json").read_text())
            if not run["process_passed"]:
                if fresh_research:interrupted_issue=run.get('error','Current Google analysis did not finish.')
                else:raise RuntimeError(run.get("error", "The signed-in Codex run did not finish."))
        run_dir = Path(run_dir)
        answer = ({'tasks':[],'gmail_issue':'Current Gmail analysis did not finish; no saved findings were substituted. '+interrupted_issue,'calendar_issue':''}
                  if interrupted_issue else json.loads((run_dir / "response.txt").read_text()))
        source_trace=calls(run_dir)
        mail, notes, issues, calendar = observe(source_trace, context, answer)
        assessment=None
        if context.get('gmail_coverage_version'):
            from mail_coverage import audit as mail_audit
            assessment=mail_audit(source_trace,mail,answer,context)
            if assessment['issue']:issues['gmail']='; '.join(x for x in [issues['gmail'],assessment['issue']] if x)
            (run_dir/'mail-coverage-audit.json').write_text(json.dumps(assessment,indent=2))
        mail = {ident: evidence for ident, evidence in mail.items()
                if not evidence["title"].startswith(VERIFICATION_SUBJECT)}
        seen = now()

        def commit(saved):
            found=observe_reads(saved,source_trace,seen)
            if found and job is not None:job['scope_discrepancy_notice']=found[0]['reply']
            work = saved["work_sync"]
            if assessment:
                from mail_coverage import commit as commit_mail_audit
                commit_mail_audit(work,assessment,seen)
                for candidate in saved.get('source_action_candidates',{}).values():
                    proof=candidate.get('source',{});decision=assessment['records'].get(proof.get('message_id'),{})
                    if proof.get('name')=='Gmail' and decision.get('decision')=='not_actionable' and decision.get('full_content_read'):
                        candidate.update(status='resolved',resolution=decision['reason'],resolved_at=seen)
            current_notes = {n["id"]: n["updated_at"] for n in planning_notes(saved, include_scratchpad=include_scratchpad)}
            valid_notes = {ident: n for ident, n in notes.items() if n["at"] == current_notes.get(ident)}
            check_time = parse_time(seen)
            active = workday_view(saved, check_time)["current"]
            before = dict(saved.get("tasks", {}))
            rejected = collect_sources(saved, answer["tasks"], mail, valid_notes, seen, note_plan_id=job["id"] if include_scratchpad and job else None)
            accepted = []
            mail_signals(saved, before, accepted, mail, context, parse_time(seen))
            if active and active in workday_view(saved, check_time)["queue"]:
                saved["source_hold"] = {"task_id": active, "date": check_time.date().isoformat()}
            if not issues["gmail"]:
                work.update(gmail_cursor=at.isoformat(), gmail_checked_at=seen)
                if for_plan:
                    work["day_plan_gmail_cursor"] = at.isoformat()
                    work["day_plan_mail_ids"] = recent_priority_mail(saved, mail, context.get("gmail_since"), at)
                if context["initial"]:
                    work["initial_checked_at"] = seen
            if not issues["calendar"]:
                work.update(calendar=calendar, calendar_checked_at=seen)
            if calendar["agenda"] is not None:
                calendar_update(saved, calendar["agenda"], seen, at.isoformat())
                work.update(agenda=calendar["agenda"], agenda_checked_at=seen, agenda_issue=None)
            else:
                work["agenda_issue"] = "Calendar did not return a complete event list. Any saved agenda is shown with its last check."
            reconcile_project_context(saved)
            if found:issues['calendar']=found[0]['reply']
            work.update(status="partial" if any(issues.values()) else "ready", issues=issues,
                        checked_at=seen, run_id=run_dir.name)
            (run_dir / "inventory-audit.json").write_text(json.dumps(
                {"accepted": accepted, "rejected": rejected, "issues": issues,
                 "mail_messages_read": len(mail), "calendars_checked": len(calendar["ids"])},
                ensure_ascii=False, indent=2))
        change_state(commit)
        if fresh_research:
            scratch={}
            fresh_rejected=collect_sources(scratch,answer['tasks'],mail,notes,seen,note_plan_id=job['id'] if include_scratchpad and job else None)
            return {'candidates':list(scratch.get('source_action_candidates',{}).values()),'rejected':fresh_rejected,
                    'messages_read':mail,'notes_read':notes,'calendar':calendar,'capture_time':seen,'run_id':run_dir.name,
                    'mail_coverage':assessment,
                    'coverage_gaps':[name+': '+issue for name,issue in issues.items() if issue],
                    'source_checks':[{'name':name,'status':'cached' if issues.get(key) else 'refreshed',
                        'last_successful_check':None if issues.get(key) else seen,'issue':issues.get(key,'')} for name,key in [('Gmail','gmail'),('Google Calendar','calendar')]]}
    except (Exception, SystemExit) as exc:
        print("Work sync:", str(exc)[:220], flush=True)
        def fail(saved):
            saved.setdefault("work_sync", {}).update(
                status="partial", checked_at=now(),
                agenda_issue="The latest Calendar agenda check failed.",
                issues={"gmail": "The signed-in source check failed. Showing saved tasks.",
                        "calendar": "The latest calendar check failed."})
        change_state(fail)
        if fresh_research:return {'coverage_gaps':['Google source check failed; no previous source content was used. '+str(exc)[:250]]}
    finally:
        SYNC_LOCK.release()


def refresh_chat_history(job=None, timeout=180):
    began = time.perf_counter()
    request={}
    if not credential_path(DATA).exists():
        issue = "Automatic Edge chat discovery is not paired. Captured chats are a separate, limited source."
    else:
        # Reuse a fresh in-progress source acquisition. Superseding it while
        # the extension is busy makes the new request wait for two scans.
        request = CHAT_BRIDGE.request()
        change_state(lambda s:s.setdefault('chat_history_sync',{}).update(active_request_id=request['id']))
        if job:
            request['research_run_id']=job['id']
            job['chat_history_request_id']=request['id']
            job["chat_history_pending"] = True
            save_job(job)
        until = time.time()+timeout
        while not request['done'].wait(min(.5, max(.01, until-time.time()))):
            if time.time() >= until: break
        issue = "The Edge connector did not complete its read in time. Showing the last successful snapshot." if not request['done'].is_set() else None
        if issue:
            with CHAT_BRIDGE.lock:
                request['done'].set()  # expire this request; late delivery cannot overwrite a retry
    if issue:
        change_state(lambda saved: saved.setdefault("chat_history_sync", {}).update(issue=issue, last_attempt_at=now(),
            last_read_request_id=request['id'] if credential_path(DATA).exists() else 'unpaired:'+now(), active_request_id=None))
    if job:
        job["chat_history_pending"] = False
        job["timing"]["chat_history_ms"] = round((time.perf_counter() - began) * 1000, 2)
        save_job(job)
    return request.get('snapshot') if not issue else {'error':issue, 'request_id':request['id'] if credential_path(DATA).exists() else None}


def prepared_available(saved):
    return bool(saved.get('context_extractions') or saved.get('work_sync',{}).get('gmail_checked_at')
                or saved.get('work_sync',{}).get('calendar_checked_at') or any(
                    t.get('status') == 'pending' and not TEST_WORK.search(t['title']) for t in saved.get('tasks',{}).values()))


def stale_sources(saved, at):
    sync, chat = saved.get('work_sync',{}), saved.get('chat_history_sync',{})
    def stale(name, stamp, issue):
        row=source_check(name,stamp,issue,at)
        return row['status'] != 'refreshed'
    if saved.get('day_recommendation',{}).get('research_version'):
        return {'chat':stale('ChatGPT recent chats (Edge)',chat.get('last_successful_check'),chat.get('issue')),
                'google':any(stale(n,sync.get(k),(sync.get('issues') or {}).get(i)) for n,k,i in [('Gmail','gmail_checked_at','gmail'),('Google Calendar','calendar_checked_at','calendar')])}
    return {'chat':stale('ChatGPT recent chats (Edge)',chat.get('last_successful_check'),chat.get('issue')),
            'google':any(stale(name,sync.get(key),(sync.get('issues') or {}).get(issue)) for name,key,issue in
                [('Gmail','gmail_checked_at','gmail'),('Google Calendar','calendar_checked_at','calendar')]),
            'extraction':bool(extraction_input(saved)),
            'reconciliation':bool(discovery_inputs(saved,plan_id='')),
            'source_coverage':bool(chat.get('last_read_request_id') and saved.get('prepared_plan',{}).get('source_snapshot',{}).get('chat_read_request_id') != chat.get('last_read_request_id')),
            'preparation':prepared_available(saved) and not saved.get('prepared_context')}


def start_preparation(*, force=False, read_chat=None):
    """One durable background preparation for scheduler, reader results and clicks."""
    with LOCK:
        active=get_refresh_job(running_only=True)
        if active: return active
        saved=state();at=current_time();stale=stale_sources(saved,at)
        if not force and not any(stale.values()): return None
        route={'operation':'refresh_plan','system':'planner','item':None,'when':at.date().isoformat(),
               'direction':'', 'background':True,
               'read_chat':True, 'read_google':True}
        job={'id':uuid.uuid4().hex,'kind':'routed','status':'running','route':route,'resolved_action':route,
             'request_text':'Background context preparation','created_at':now(),'stage':'starting',
             'stage_label':'Preparing source context in the background','timing':{'tools':[],'routing_ms':0}}
        save_job(job)
        threading.Thread(target=run_routed_job,args=(job,route,job['request_text']),daemon=True).start()
        return job


def sync_loop(interval=SYNC_SECONDS):
    if DASHBOARD_READY is not None:
        DASHBOARD_READY.wait()
        print(now()+" source-refresh: dashboard response ready; starting background checks", flush=True)
    # Refresh on service startup. Short waits also let a wall-clock gap after
    # sleep trigger a fresh read even if the normal two-hour interval isn't due.
    due, last_tick = time.time() + interval, time.time()
    start_preparation()
    while True:
        requested = SYNC_NOW.wait(min(60, max(0, due - time.time())))
        SYNC_NOW.clear()
        at = time.time()
        if requested or at >= due or at - last_tick > 90:
            start_preparation(force=requested or at >= due or at - last_tick > 90)
            due = time.time() + interval
        last_tick = time.time()


def work_payload(saved):
    at = current_time()
    day = workday_view(saved, at)
    chat_sync = saved.get("chat_history_sync", {})
    unconnected = [
        {"name": "Account-wide ChatGPT history", "reason": COVERAGE if chat_sync.get("last_successful_check") else CHAT_LIMITATION},
        {"name": "ChatGPT Projects", "reason": "Project contents are not connected. Add the work you want tracked in Project Notes."},
        {"name": "Notion", "reason": "Notion task and project capture is not connected."},
    ]
    return {
        "profile": globals().get("PROFILE", {"display_name":"Your workspace", "storage_label":"Saved locally"}),
        "tasks": saved.get("tasks", {}),
        "visible_task_ids":[t["id"] for t in saved.get("tasks",{}).values() if not TEST_WORK.search(t["title"]+" "+t["project"])], "changes": saved.get("work_changes", [])[-25:][::-1],
        'local_notes':[{**n,'kind':'capture'} for n in saved.get('captures',[]) if not n.get('deleted_at')]
            + [{**n,'kind':'project_note'} for n in saved.get('notes',[]) if n.get('origin')=='user' and not n.get('deleted_at')],
        'conversation_result':__import__('conversation').saved_result(saved),
        'calendar_scope':{'status':'unverified','recurring_writes_paused':True,'incidents':list(saved.get('calendar_scope_incidents',{}).values())},
        'calendar_events':known_events(saved),
        'coming_up':coming_up(known_events(saved), at),
        'recent_activity':recent_activity(actionable_updates(saved)['items'], saved.get('work_changes', [])[-25:][::-1]),
        'activity_items':recent_activity(actionable_updates(saved)['items'], saved.get('work_changes', [])[-25:][::-1], limit=50),
        "next": build_plan(saved, at, day=at.date(), limit=1),
        "tomorrow": build_plan(saved, at),
        "day": day,
        "upcoming_event": upcoming_event(saved, at, day),
        "calendar_receipt": saved.get('calendar_receipt'),
        "sync": {k: v for k, v in saved.get("work_sync", {}).items() if k not in {"calendar", "agenda"}},
        "interval_minutes": SYNC_SECONDS // 60,
        "notes_available": len(working_notes(saved["notes"])),
        "captured_chats": capture_summaries(saved),
        "chat_proposals": ([r for r in __import__('research').decorate(saved,saved['day_recommendation'],at)['priorities'] if not r.get('accepted_task_id')] if saved.get('day_recommendation',{}).get('research_version') else list(discovery_suggestions(saved).values())) + [r for r in chat_proposals(saved).values()
            if r['chat_id'] in saved.get('captured_chats',{}) and r['chat_id'] not in saved.get('automatic_chats',{})],
        "dismissed_chat_proposals": [r for r in (saved.get('day_recommendation',{}).get('priorities',[]) if saved.get('day_recommendation',{}).get('research_version') else raw_candidates(saved).values()) if is_dismissed(saved,proposal_id=r['id'])],
        "context_extraction_status":saved.get('context_extraction_status'),
        "chat_read_audit":[{**row,'availability':__import__('source_eligibility').chat_source_status(saved,saved.get('automatic_chats',{}).get(row['id'],{})),'source_updated_at':saved.get('automatic_chats',{}).get(row['id'],{}).get('source_updated_at'),
            'observed_at':saved.get('automatic_chats',{}).get(row['id'],{}).get('observed_at'),
            'message_count':len(saved.get('automatic_chats',{}).get(row['id'],{}).get('last_read_message_ids') or saved.get('automatic_chats',{}).get(row['id'],{}).get('excerpts',[])),
            'indexed_message_count':len(saved.get('automatic_chats',{}).get(row['id'],{}).get('excerpts',[])),
            'latest_messages':[{key:e.get(key) for key in ('message_id','author','captured_at','source_updated_at')} | {'text':e['text'][-1400:]}
                               for e in saved.get('automatic_chats',{}).get(row['id'],{}).get('excerpts',[])[-2:]],
            'extraction':saved.get('context_extractions',{}).get(row['id'])}
            for row in chat_sync.get('last_discovery',[])],
        "chat_history": {**chat_sync, "issue":__import__("source_eligibility").current_chat_issue(saved) or "", "coverage": COVERAGE, "paired": credential_path(DATA).exists(),
                         "indexed_count":len(saved.get("automatic_chats", {})),
                         "conversations": [{key: record.get(key) for key in ("id", "title", "url", "source_updated_at", "observed_at", "changed_observed_at")}
                                           for ident in chat_sync.get("latest_ids", [])
                                           if (record := saved.get("automatic_chats", {}).get(ident))]},
        "projects": saved.get('projects',{}),
        "project_undo": __import__('local_records').project_undo(saved),
        "project_context_links":saved.get('project_context_links',{}),
        "project_match_suggestions":list(saved.get('project_match_suggestions',{}).values()),
        "project_instructions": saved.get("project_instructions", {}),
        "day_recommendation": (decorate_plan(saved, saved["day_recommendation"]) if saved.get("day_recommendation", {}).get("date") == at.date().isoformat() else None),
        'prepared_context':saved.get('prepared_context'),
        'prepared_plan':saved.get('prepared_plan'),
        "updates": actionable_updates(saved),
        "deletion_undo":{k:v for k,v in saved.get("task_deletion_undo",{}).items() if k!="task"},
        "unavailable_sources": unconnected,
    }


def job_progress(job):
    if not job:
        return None
    value = {k: v for k, v in job.items() if k not in ("output_dir", "request_text")}
    if job.get("kind") == "routed":
        operation = job["route"]["operation"]
        label = {"move": "Moving the event in Google Calendar…", "remind": "Scheduling the Google Calendar reminder…",
                 "create": "Checking availability and adding the Google Calendar event…",
                 "refresh_plan": "Refreshing Gmail and Google Calendar for today’s plan…",
                 "book": "Booking the Google Calendar block…", "find": "Checking Calendar availability…",
                 "plan": "Checking the Gmail context you requested…"}
        value["progress"] = label.get(operation, "Working on your request…")
        if job.get("stage_label"):
            value["progress"] = job["stage_label"]
        if job.get("chat_history_pending") and not job.get("stage_label"):
            value["progress"] = "Reading recent ChatGPT conversations through Edge…"
        if job["status"] == "interrupted":
            value["result"] = {"reply": "This request was interrupted. Retry to verify its outcome."}
        return value
    value["progress"] = job.get("stage_label") or "Connecting to your saved ChatGPT sign-in"
    if job.get("output_dir"):
        path = Path(job["output_dir"]) / "events.jsonl"
        if path.exists():
            text = path.read_text()
            if "gmail." in text:
                value["progress"] = "Reading relevant work mail"
            if "get_availability" in text:
                value["progress"] = "Checking when the block fits"
            if "read_email" in text and "get_availability" in text:
                value["progress"] = "Weighing the evidence and your priorities"
    return value


def manual_commit(kind, value):
    """Direct local services, committed receipt and request-ID replay protection."""
    import hashlib
    from workday import save_task_order
    from local_records import action as record_action
    from conversation import selector
    ident=value.get('request_id')
    if ident is not None and (not isinstance(ident,str) or not re.fullmatch(r'[a-z0-9-]{20,64}',ident)):raise ValueError('Invalid save reference.')
    if kind=='task' and value.get('action')=='extend' and not ident:
        raise ValueError('A save reference is required to extend focus safely.')
    payload={k:v for k,v in value.items() if k!='request_id'}
    fingerprint=hashlib.sha256(json.dumps([kind,payload],sort_keys=True).encode()).hexdigest()
    result=[]
    def commit(s):
        prior=s.get('manual_receipts',{}).get(ident) if ident else None
        if prior:
            if prior['fingerprint']!=fingerprint:raise ValueError('This save reference belongs to different input.')
            result.append({**prior['result'],'cached':True});return
        at=current_time();out={}
        if kind=='task':out['reply']=change_task(s,payload,at)
        elif kind=='note':
            from local_records import change_note
            out.update(change_note(s,{**payload,'request_id':ident},at))
        elif kind=='task-order':out['reply']=save_task_order(s,payload.get('order'),at,scope=payload.get('scope','today'))
        elif kind=='project-create':
            p,created=create_project(s,task_text(payload,'name',90),at)
            if created:p['instructions']=task_text(payload,'text',2000)
            out.update(project_id=p['id'],reply=('Created' if created else 'Already saved')+' project “'+p['name']+'”.')
        elif kind=='project':
            p=s.get('projects',{}).get(payload.get('project_id'))
            if not p or p.get('deleted_at'):raise ValueError('Choose an active project.')
            update_project(s,p['id'],task_text(payload,'name',90),task_text(payload,'text',2000,p.get('instructions','')),payload.get('revision'),at)
            reconcile_project_context(s);out.update(reply='Project saved.',project_id=p['id'])
        elif kind=='project-archive':
            p=s.get('projects',{}).get(payload.get('project_id'))
            if not p or p.get('deleted_at'):raise ValueError('Choose an active project.')
            if payload.get('revision')!=p.get('updated_at'):raise ValueError('This project changed. Reopen it before archiving.')
            outcome=record_action(s,'project.delete',{'targets':[selector(ident=p['id'])]},at,{})
            turn_id=ident or uuid.uuid4().hex
            s.setdefault('conversation_turns',{})[turn_id]={'id':turn_id,'request':'Archive project '+p['name'],'actions':[],
                'outcomes':[outcome],'status':'complete','submitted_at':at.isoformat(),'updated_at':at.isoformat(),'origin':'manual'}
            out.update(reply=outcome['reply'],undo_group=turn_id)
        else:raise ValueError('Unknown manual operation.')
        if ident:s.setdefault('manual_receipts',{})[ident]={'fingerprint':fingerprint,'result':out,'at':at.isoformat()}
        result.append(out)
    saved=change_state(commit)
    return {**result[0],'work':work_payload(saved)}


class Handler(BaseHTTPRequestHandler):
    server_version = "Jarvis/0.1"

    def log_message(self, fmt, *args):
        # Do not log user text, email content, or request bodies.
        if args and str(args[0]).startswith(("GET /api/work ", "GET /api/state ")):
            return
        print(fmt % args, flush=True)

    def send(self, status, content, mime="application/json"):
        body = json.dumps(content, ensure_ascii=False).encode() if mime == "application/json" else content
        self.send_response(status)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") or mime == "application/json" else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def trusted_host(self):
        return self.headers.get("Host") in ("127.0.0.1:" + str(self.server.server_port), "localhost:" + str(self.server.server_port))

    def chat_bridge_request(self, path):
        if globals().get("EXTERNAL_DISABLED", False):
            return self.send(403, {"error":"External integrations are disabled in this local/demo session."})
        ident = self.headers.get("X-Jarvis-Extension", "")
        origin = "chrome-extension://" + ident
        # Extensions with granted loopback host access can fetch cross-origin. We do
        # not enable CORS for websites or loosen any of the dashboard's CSRF rules.
        if (not self.trusted_host() or not EXTENSION_ORIGIN.fullmatch(origin)
                or self.headers.get("Origin", origin) != origin):
            return self.send(403, {"error": "Use the paired Edge context reader."})
        if path == "/api/chat-history/bootstrap" and self.command == "GET":
            return self.send(200, {"csrf": TOKEN})
        pairing = path == "/api/chat-history/pair" and self.command == "POST"
        if pairing:
            if self.headers.get("X-Jarvis-Token") != TOKEN:
                return self.send(403, {"error": "Reconnect from the extension popup."})
        elif not authorized(DATA, origin, self.headers.get("X-Jarvis-Bridge-Key")):
            return self.send(403, {"error": "This extension is not paired. Reconnect from its popup."})
        try:
            if self.command == "GET":
                if path == "/api/chat-history/pending":
                    request=CHAT_BRIDGE.pending() if DASHBOARD_READY is None or DASHBOARD_READY.is_set() else None
                    return self.send(200, {"request": request, "sync": state().get("chat_history_sync", {})})
                return self.send(404, {"error": "Unknown bridge route."})
            if self.command != "POST" or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                raise ValueError("Use a JSON request.")
            size = int(self.headers.get("Content-Length", 0))
            if not 1 <= size <= 1500000:
                raise ValueError("Chat snapshot exceeds the 1.5 MB limit.")
            value = json.loads(self.rfile.read(size))
            if not isinstance(value, dict):
                raise ValueError("Expected a JSON object.")
            if pairing:
                with CHAT_BRIDGE.lock:
                    key = pair(DATA, origin)
                    CHAT_BRIDGE.last_poll = time.monotonic()
                return self.send(200, {"key": key, "coverage": COVERAGE})
            if path == "/api/chat-history/request":
                if DASHBOARD_READY is not None and not DASHBOARD_READY.is_set():
                    return self.send(202, {"request":None, "deferred":"dashboard_starting"})
                request = CHAT_BRIDGE.request(visible=value.get("visible") is True)
                return self.send(202, {"request": {"id": request["id"], "visible":request["visible"]}})
            if path == "/api/chat-history/progress":
                with CHAT_BRIDGE.lock:
                    active = CHAT_BRIDGE.active
                    if not active or active['id'] != value.get('request_id') or active['done'].is_set() or time.time() >= active['expires']:
                        raise ValueError('This reader request is no longer active.')
                    def progress(saved):
                        audit = saved.setdefault('chat_reader_progress', {})
                        if audit.get('request_id') != active['id']:
                            audit.clear();audit.update(request_id=active['id'], stages=[])
                        audit['stages'].append({k:value[k] for k in ('stage','elapsed_ms','chat_id','messages','count') if k in value})
                        audit['stages'] = audit['stages'][-32:]
                        audit['observed_at'] = now()
                    change_state(progress)
                return self.send(200, {'accepted':True})
            if path == "/api/chat-history/select":
                from chat_history import select_conversations
                result=__import__('research').selection(value.get('conversations',[]))
                change_state(lambda s:s.setdefault('chat_history_sync',{}).update(selection_audit=result))
                return self.send(200,result)
            if path == "/api/chat-history/result":
                def ingest():
                    def commit(saved):
                        at = current_time()
                        apply_snapshot(saved, value, at)
                        reconcile_project_context(saved)
                    change_state(commit)
                    CHAT_BRIDGE.active['snapshot']=__import__('copy').deepcopy(value)
                    # Preserve the exact reader packet even before extraction or a crash.
                    run_id=CHAT_BRIDGE.active.get('research_run_id')
                    if run_id:
                        from research import get as research_get, save as research_save
                        run=research_get(__import__('sys').modules[__name__],run_id)
                        if run and run['status']=='researching':
                            run['reader_packet']=__import__('copy').deepcopy(value)
                            research_save(__import__('sys').modules[__name__],run)
                accepted = CHAT_BRIDGE.finish(value.get("request_id"), ingest)
                return self.send(200, {"accepted": accepted, "sync": state().get("chat_history_sync", {})})
            if path == "/api/chat-history/disconnect":
                with CHAT_BRIDGE.lock:
                    credential_path(DATA).unlink(missing_ok=True)
                    CHAT_BRIDGE.last_poll = 0
                    if CHAT_BRIDGE.active:
                        CHAT_BRIDGE.active["done"].set()
                change_state(lambda saved: saved.setdefault("chat_history_sync", {}).update(issue="Edge chat discovery was disconnected."))
                return self.send(200, {"disconnected": True})
            return self.send(404, {"error": "Unknown bridge route."})
        except (ValueError, KeyError, TypeError, OSError) as exc:
            return self.send(400, {"error": str(exc)[:400]})

    def do_GET(self):
        if not self.trusted_host():
            return self.send(403, {"error": "Open Junction from its local address."})
        path = urlsplit(self.path).path
        if path.startswith("/api/chat-history/"):
            return self.chat_bridge_request(path)
        if path == "/api/state":
            return self.send(200, {"state": state(), "job": job_progress(get_job()), "csrf": TOKEN, "calendar_evidence": historical_evidence()})
        if path == "/api/work":
            began=time.perf_counter()
            first=DASHBOARD_READY is not None and not DASHBOARD_READY.is_set()
            try:
                result=self.send(200, {"work": work_payload(state()), "csrf": TOKEN, "plan_job":job_progress(get_refresh_job())})
            except Exception as error:
                print(now()+" /api/work failed after "+str(round((time.perf_counter()-began)*1000))+" ms: "+type(error).__name__, flush=True)
                raise
            if first:
                print(now()+" first /api/work delivered saved data in "+str(round((time.perf_counter()-began)*1000))+" ms", flush=True)
                DASHBOARD_READY.set()
            return result
        if path.startswith("/api/jobs/"):
            job = get_job(path.rsplit("/", 1)[-1])
            return self.send(200 if job else 404, {"job": job_progress(job)})
        if path in {"/fonts/source-sans-3-400.ttf", "/fonts/source-sans-3-500.ttf", "/fonts/source-sans-3-600.ttf"}:
            return self.send(200, (WEB / path.lstrip("/")).read_bytes(), "font/ttf")
        files = {"/": "index.html", "/completed": "index.html", "/app.js": "app.js", "/workday.js": "workday.js", "/polish.js":"polish.js",
                 "/talk.js": "talk.js", "/style.css": "style.css",
                 "/workday.css": "workday.css", "/favicon.svg": "favicon.svg",
                 "/favicon.ico": "favicon.ico", "/favicon-16.png": "favicon-16.png", "/favicon-32.png": "favicon-32.png",
                 "/junction-icon.svg": "junction-icon.svg",
                 '/studio.js':'studio.js','/studio.css':'studio.css','/studio-live.css':'studio-live.css'}
        if path not in files:
            return self.send(404, {"error": "Not found"})
        p = WEB / files[path]
        return self.send(200, p.read_bytes(), mimetypes.guess_type(str(p))[0] or "application/octet-stream")

    def do_POST(self):
        path = urlsplit(self.path).path
        if path.startswith("/api/chat-history/"):
            return self.chat_bridge_request(path)
        origin = self.headers.get("Origin")
        valid_origins = {"http://127.0.0.1:" + str(self.server.server_port), "http://localhost:" + str(self.server.server_port)}
        if not self.trusted_host() or (origin and origin not in valid_origins) or self.headers.get("X-Jarvis-Token") != TOKEN:
            return self.send(403, {"error": "Refresh Junction before saving."})
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.send(415, {"error": "Use JSON requests."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if size < 1 or size > 50000:
                raise ValueError("Request is too large or empty.")
            value = json.loads(self.rfile.read(size))
            if path == '/api/workday/interaction-timing':
                ident=value.get('request_id')
                if not isinstance(ident,str) or not re.fullmatch(r'[a-zA-Z0-9-]{20,64}',ident):raise ValueError('Invalid request ID.')
                job=get_job(ident)
                if not job or not job.get('conversation'):raise ValueError('No matching conversational request.')
                timing={}
                for key in ['ack_ms','submit_to_visible_ms']:
                    amount=value.get(key)
                    if not isinstance(amount,(int,float)) or isinstance(amount,bool) or not 0<=amount<=3600000:raise ValueError('Invalid interaction timing.')
                    timing[key]=round(amount,2)
                job['ui_timing']={**timing,'observed_at':now()};save_job(job)
                return self.send(200,{'status':'saved'})
            if path == "/api/chat":
                text = str(value.get("text", "")).strip()
                duration = int(value.get("duration_minutes", 45))
                if not text or len(text) > 4000 or duration < 15 or duration > 180:
                    raise ValueError("Write a request under 4,000 characters and choose 15–180 minutes.")
                route = classify(state(), text, current_time())
                if route["operation"] == "plan" and not route["gmail"] and "tomorrow" in text.lower():
                    return self.send(202, {"job": start_job(text, duration)})
                status, result = route_result(text, uuid.uuid4().hex)
                return self.send(status, result)
            if path == "/api/notes":
                title, text = str(value.get("title", "")).strip(), str(value.get("text", "")).strip()
                if not title or len(title) > 150 or len(text) > 10000:
                    raise ValueError("Give the note a title and keep it under 10,000 characters.")
                ident = value.get("id") or uuid.uuid4().hex
                note = {"id": ident, "title": title, "text": text, "updated_at": now(), "origin": "user"}
                def put(s):
                    s["notes"] = [n for n in s["notes"] if n["id"] != ident] + [note]
                change_state(put)
                return self.send(200, {"note": note})
            if path == "/api/work/refresh":
                if not SYNC_LOCK.locked():
                    SYNC_NOW.set()
                return self.send(202, {"status": "queued"})
            if path == "/api/workday/updates/read":
                saved = change_state(lambda s:acknowledge_updates(s, value.get("ids", [])))
                return self.send(200, {"work":work_payload(saved)})
            if path == "/api/workday/task":
                return self.send(200, manual_commit('task',value))
            if path == '/api/workday/task-order':
                return self.send(200,manual_commit('task-order',value))
            if path == '/api/workday/project-archive':
                return self.send(200,manual_commit('project-archive',value))
            if path == "/api/workday/chat-history-refresh":
                if not credential_path(DATA).exists():
                    raise ValueError("Connect the Edge context reader first.")
                targets=value.get('conversations', [])
                if not isinstance(targets,list) or len(targets)>8:raise ValueError('At most eight explicit conversation URLs per bounded audit.')
                from chat_history import valid_chat_url
                if any(not isinstance(r,dict) or not valid_chat_url(r.get('url'),str(r.get('id','')).lower()) for r in targets):raise ValueError('Use exact ChatGPT conversation URLs.')
                request=CHAT_BRIDGE.request(visible=value.get('visible') is True, targets=targets)
                return self.send(202, {'request_id':request['id'],'status':'queued'})
            if path == "/api/workday/command":
                command = value.get("text")
                if not isinstance(command, str) or not command.strip() or len(command) > 4000:
                    raise ValueError("Write a command or question.")
                request_id = value.get("request_id", uuid.uuid4().hex)
                if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-z-]{20,64}", request_id):
                    raise ValueError("Invalid request reference.")
                selection = value.get('selection')
                if selection is not None and (not isinstance(selection,dict) or set(selection)-{'task_id','project_id'} or any(v is not None and not isinstance(v,str) for v in selection.values())):
                    raise ValueError('Invalid current selection.')
                status, result = route_result(command, request_id, selection)
                return self.send(status, result)
            if path == '/api/workday/conversation-confirm':
                import sys
                from conversation import confirm
                with LOCK:
                    result=confirm(sys.modules[__name__],value.get('confirmation_id'),value.get('request_id'))
                return self.send(202,result)
            if path == '/api/workday/conversation-undo':
                import sys
                from conversation import undo
                return self.send(200,undo(sys.modules[__name__],value.get('turn_id')))
            if path == '/api/workday/conversation-cancel':
                def cancel(s):
                    pending=s.get('conversation_pending',{})
                    if pending.get('turn_id')!=value.get('turn_id'):raise ValueError('This preview is no longer pending.')
                    s['conversation_turns'][pending['turn_id']].update(status='cancelled',question='Removal cancelled. No further changes were made.')
                    s.pop('conversation_pending',None)
                saved=change_state(cancel)
                return self.send(200,{'reply':'Removal cancelled. No changes were made.','work':work_payload(saved)})
            if path == "/api/workday/book":
                updated, reply, block = calendar_action({"action": "book", "task_id": value.get("task_id")})
                return self.send(200, remember_calendar_result({"work": work_payload(updated), "reply": reply, "calendar_block": block}))
            if path == "/api/workday/recommendation":
                return self.send(200, remember_calendar_result(recommendation_action(value)))
            if path == "/api/workday/prepared-plan":
                return self.send(200, open_prepared_plan(value.get('plan_id')))
            if path == "/api/workday/chat-proposal":
                return self.send(200, remember_calendar_result(capture_proposal_action(value)))
            if path == "/api/workday/chat-capture":
                replies = []
                def review_capture(saved):
                    at = current_time()
                    replies.append(chat_capture(saved, value, at))
                    refresh_saved_day_plan(saved, at)
                saved = change_state(review_capture)
                chat_id, captured_at, reply = replies[0]
                work = work_payload(saved)
                count = sum(row["chat_id"] == chat_id and row["source"]["timestamp"] == captured_at
                            for row in work["chat_proposals"])
                summary = ("Proposal ready to review." if count == 1 else f"{count} proposals ready to review."
                           if count else "No clear unfinished commitment found in this selection.")
                return self.send(200, {"work": work, "reply": reply + " " + summary, "chat_id": chat_id})
            if path == '/api/workday/project-create':
                return self.send(200,manual_commit('project-create',value))
            if path == '/api/workday/project-match':
                def review(s):
                    ident=value.get('id');suggestion=s.get('project_match_suggestions',{}).get(ident)
                    project=value.get('project_id')
                    if not suggestion or project and project not in suggestion['project_ids']: raise ValueError('Review an existing source/project match.')
                    s.setdefault('project_context_links',{})[ident]={'project_id':project,'reviewed':True,'source_title':suggestion['title'],'url':suggestion['url'],'at':now()}
                    reconcile_project_context(s)
                saved=change_state(review)
                return self.send(200,{'work':work_payload(saved),'reply':'Source match reviewed.'})
            if path == "/api/workday/project":
                if value.get('project_id'):
                    return self.send(200,manual_commit('project',value))
                project = task_text(value, "project", 90)
                instruction = task_text(value, "text", 2000)
                def save_instructions(saved):
                    prior = saved.get("project_instructions", {}).get(normalize(project), {})
                    if prior.get("updated_at") != value.get("revision"):
                        raise ValueError("Project instructions changed in another tab. Reopen this project to edit them.")
                    project_instruction(saved, project, instruction, current_time())
                saved = change_state(save_instructions)
                return self.send(200, {"work": work_payload(saved), "reply": "Project instructions saved."})
            if path == "/api/workday/project-batch":
                result = []
                def save_batch(saved):
                    batch = saved.get("project_batch", {})
                    if batch.get("id") != value.get("id"):
                        raise ValueError("Preview the current task list before saving.")
                    count = apply_batch(saved, batch, current_time())
                    result.append(f'Added {count} {"task" if count == 1 else "tasks"} to “{batch["project"]}”.')
                saved = change_state(save_batch)
                return self.send(200, {"work": work_payload(saved), "reply": result[0]})
            if path in {"/api/workday/capture", "/api/workday/note"}:
                data = dict(value)
                if path == '/api/workday/capture':
                    data.setdefault('action', 'edit' if data.get('id') else 'create')
                    if data.get('id'):data.setdefault('kind','capture')
                return self.send(200, manual_commit('note',data))
            if path == "/api/workday/scratchpad":
                content = value.get("text")
                if not isinstance(content, str) or len(content) > 15000:
                    raise ValueError("The scratchpad can hold up to 15,000 characters.")
                def save_pad(saved):
                    prior = saved.get("scratchpad", {})
                    if prior.get("updated_at") != value.get("revision"):
                        raise ValueError("The scratchpad changed in another tab. Copy this draft and reload before saving.")
                    saved["scratchpad"] = {"text": content, "updated_at": now()}
                return self.send(200, change_state(save_pad)["scratchpad"])
            if path == "/api/workday/review-mail":
                updated = change_state(lambda saved: review_mail(saved, value.get("id"), value.get("decision"), current_time()))
                return self.send(200, {"work": work_payload(updated)})
            if path == "/api/work/status":
                ident, status = value.get("task_id"), value.get("status")
                if status not in ("pending", "waiting", "done"):
                    raise ValueError("Choose Pending, Waiting, or Done.")
                def update(saved):
                    task = saved.get("tasks", {}).get(ident)
                    if not task:
                        raise ValueError("This item could not be found.")
                    if status == "done" and task["status"] != "done":
                        change_task(saved, {"action": "complete", "task_id": ident}, current_time())
                        return
                    if status == "pending" and task["status"] == "done":
                        change_task(saved, {"action": "restore", "task_id": ident}, current_time())
                        return
                    if task["status"] != status:
                        old = task["status"]
                        task.update(status=status, manual_at=now(), updated_at=now())
                        if status != "pending" and saved.get("focus", {}).get("task_id") == ident:
                            saved.pop("focus", None)
                        record_change(saved, now(), task, old, f"You marked this task {status}.")
                work = work_payload(change_state(update))
                return self.send(200, {"work": work})
            if path == "/api/proposals":
                with LOCK:
                    s = state()
                    if not s["plans"] or s["plans"][-1]["id"] != value.get("plan_id"):
                        raise ValueError("Review the latest saved plan before proposing a block.")
                    p = s["plans"][-1]
                    if parse_time(p["start"]) <= dt.datetime.now(IST):
                        raise ValueError("This block is in the past. Ask Junction to check fresh availability first.")
                    proposal = {"id": uuid.uuid4().hex, "plan_id": p["id"], "title": p["title"], "start": p["start"], "end": p["end"], "status": "proposed", "created_at": now(), "mode": "simulation", "guests": []}
                    change_state(lambda s: s["proposals"].append(proposal))
                return self.send(201, {"proposal": proposal})
            if path == "/api/proposals/confirm-simulation":
                with LOCK:
                    s = state()
                    proposal = next((p for p in s["proposals"] if p["id"] == value.get("proposal_id")), None)
                    if not proposal or proposal["status"] != "proposed":
                        raise ValueError("This proposal has already been handled or was not found.")
                    if not s["plans"] or proposal["plan_id"] != s["plans"][-1]["id"]:
                        raise ValueError("Your plan changed. Review a new proposal first.")
                    def confirm(s):
                        for p in s["proposals"]:
                            if p["id"] == proposal["id"]:
                                p.update(status="simulated", confirmed_at=now())
                        s["messages"].append(message("assistant", "Calendar confirmation simulated for “" + proposal["title"] + "”. Your Google Calendar was not changed.", simulation=True))
                    change_state(confirm)
                return self.send(200, {"status": "simulated", "external_writes": 0})
            if path == "/api/proposals/cancel":
                def cancel(s):
                    for p in s["proposals"]:
                        if p["id"] == value.get("proposal_id") and p["status"] == "proposed":
                            p["status"] = "cancelled"
                change_state(cancel)
                return self.send(200, {"status": "cancelled"})
            return self.send(404, {"error": "Not found"})
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return self.send(400, {"error": str(exc)})
        except Exception:
            return self.send(500, {"error": "Junction could not save that change. Your previous saved state is intact."})


def main():
    global DATA, DASHBOARD_READY
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--initial-run", type=Path, help="Import an already completed read-only sync trace.")
    parser.add_argument("--no-sync", action="store_true", help="Open a local snapshot without background source reads.")
    args = parser.parse_args()
    DATA = args.data_dir
    DASHBOARD_READY = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(now()+" startup: local socket bound; loading saved database", flush=True)
    init_store()
    print(now()+" startup: saved database ready; serving dashboard independently of sources", flush=True)
    rollover_stop = threading.Event()
    threading.Thread(target=rollover_loop, args=(rollover_stop,), name='task-rollover', daemon=True).start()
    if args.initial_run:
        sync_work(run_dir=args.initial_run)
    if not args.no_sync:
        threading.Thread(target=sync_loop, name="source-refresh", daemon=True).start()
    print("Jarvis is ready at http://127.0.0.1:" + str(server.server_port), flush=True)
    print("Tasks, notes, source context and verified Calendar receipts are saved in " + str(DATA), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        rollover_stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
