"""Reconcile sourced work and schedule it against observed calendar availability."""
from calendar import month_abbr, month_name
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import quote

from verify_results import payload, parse_time

IST = timezone(timedelta(hours=5, minutes=30))
SYNC_SECONDS = 2 * 60 * 60
TEST_WORK = re.compile(
    r"\b(?:qa|acceptance[- ]test\w*|regression[- ]test\w*|preview (?:test|comparison)|"
    r"jarvis test|test priorit\w*|simulat\w* calendar|calendar simulat\w*|"
    r"for this (?:\w+ ){0,4}test|compare.{0,35}700px|700px.{0,35}full.width|"
    r"dashboard.{0,35}milestone)\b", re.I
)
READS = {"gmail.get_profile", "gmail.search_emails", "gmail.search_email_ids",
         "gmail.read_email", "gmail.batch_read_email", "gmail.read_email_thread",
         "gmail.batch_read_email_threads", "google_calendar.list_calendars",
         "google_calendar.get_availability", "google_calendar.search_events", "google_calendar.search"}
DISCOVERY_READS = {"plugin_management.search_plugins"}


def working_notes(notes, *, include_scratchpad=False):
    provided = []
    for note in notes:
        if note.get('deleted_at') or (not include_scratchpad and (note.get('origin') == 'user' or note.get('scratchpad'))):
            continue
        if TEST_WORK.search(note["title"]) or (note["id"] == "jarvis-dashboard" and note.get("origin") != "user"):
            continue
        text = "\n".join(line for line in note["text"].splitlines() if not TEST_WORK.search(line)).strip()
        if text:
            provided.append({**note, "text": text})
    return provided


def scratchpad_note_ids(saved):
    return {n['id'] for n in saved.get('captures', [])} | {n['id'] for n in saved.get('notes', []) if n.get('origin') == 'user' or n.get('scratchpad')}


def planning_notes(saved, *, include_scratchpad=False):
    rows = list(saved.get('notes', []))
    if include_scratchpad:rows += [{**n, 'scratchpad':True} for n in saved.get('captures', [])]
    rows = [{**n, 'title':n.get('title') or 'Scratchpad note', 'updated_at':n.get('updated_at') or n.get('at')}
            for n in rows]
    return working_notes(rows, include_scratchpad=include_scratchpad)


def notes_requested(text):
    """A per-request source opt-in; never a preference learned from note contents."""
    if re.search(r"\b(?:do not|don't|without|exclude|skip)\b[^.!?]{0,45}\b(?:notes?|scratchpad)\b", text, re.I):return False
    return bool(re.search(r'\b(?:use|using|include|including|read|consider|from|based on)\s+(?:(?:my|the|saved|scratchpad|personal|these)\s+)*(?:notes?|scratchpad)\b', text, re.I))


def current_time():
    return datetime.now(IST)


def midnight(day):
    return datetime.combine(day, time(), IST)


def sync_context(state, at, force=False, for_plan=False, include_scratchpad=False):
    from mail_coverage import context as mail_context
    sync = state.get("work_sync", {})
    since = (sync.get("day_plan_gmail_cursor") if for_plan else None) or sync.get("gmail_cursor")
    tasks = state.get("tasks", {})
    after = int(parse_time(since).timestamp()) - 120 if since else None
    before = int(at.timestamp()) + 1
    return {
        **(state.get('_mail_context') or mail_context(state)),
        "initial": force or not since,
        "plan_refresh": for_plan,
        "gmail_since": since,
        "after_epoch": after,
        "gmail_incremental_query": f"after:{after} before:{before} -category:promotions -category:social -in:spam -in:trash" if since else "",
        "range_start": midnight(at.date()).isoformat(),
        "agenda_start": (midnight(at.date()) - timedelta(seconds=1)).isoformat(),
        "range_end": midnight(at.date() + timedelta(days=3)).isoformat(),
        "tracked": [
            {k: task.get(k) for k in ("id", "title", "project", "status", "reason", "due_date", "due_time", "evidence")}
            for task in tasks.values() if task["evidence"]["kind"] != "chat_capture"
        ],
        "project_notes": planning_notes(state, include_scratchpad=include_scratchpad),
    }


class MailText(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.text = []
        self.feed(raw)

    def handle_data(self, data):
        self.text.append(data)


def body_text(part):
    if not isinstance(part, dict):
        return ""
    content = (part.get("body") or {}).get("content") or ""
    if part.get("mime_type") == "text/html":
        content = " ".join(MailText(content).text)
    return " ".join([content] + [body_text(child) for child in part.get("parts") or []])


def normalize(text):
    punctuation = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})
    return " ".join(unescape(str(text)).translate(punctuation).casefold().split())


def was_read(call):
    result = call.get("result") or {}
    return call.get("status") == "completed" and not call.get("error") and not result.get("isError")


def message_data(value, thread_id=None):
    if isinstance(value, list):
        for item in value:
            yield from message_data(item, thread_id)
    elif isinstance(value, dict):
        if value.get("id") and value.get("messages") is not None:
            thread_id = value["id"]
        if value.get("id") and value.get("payload"):
            yield value, value.get("thread_id") or thread_id or value["id"]
            return
        for child in value.values():
            if isinstance(child, (list, dict)):
                yield from message_data(child, thread_id)


def read_agenda(trace, listings, context):
    """Validate event coverage independently of Calendar free/busy."""
    names = {cal["id"]: cal.get("summary") or "Google Calendar"
             for page in listings for cal in page.get("calendars") or []}
    primary = next((cal["id"] for page in listings for cal in page.get("calendars") or [] if cal.get("primary")), None)
    pages = {ident: [] for ident in names}
    events = {}
    start, end = context["range_start"], context["range_end"]
    query_start = context.get("agenda_start", start)
    for call in trace:
        if call["tool"] not in {"google_calendar.search_events", "google_calendar.search"} or not was_read(call):
            continue
        args = call["arguments"]
        ident = args.get("calendar_id") or "primary"
        if ident == "primary" and primary:
            ident = primary
        if ident not in pages or args.get("query") or not args.get("time_min") or not args.get("time_max"):
            continue
        if parse_time(args["time_min"]) != parse_time(query_start) or parse_time(args["time_max"]) != parse_time(end):
            continue
        data = payload(call)
        if not isinstance(data.get("events"), list):
            continue
        pages[ident].append((args.get("next_page_token"), data.get("next_page_token")))
        for item in data["events"]:
            if not item.get("id") or not item.get("start") or not item.get("end") or item.get("status") == "cancelled":
                continue
            summary = item.get("summary") or "Calendar event"
            focus = item.get("event_type") in {"focusTime", "focus_time"} or bool(
                re.match(r"^\[?focus(?: (?:time|block)(?:\]|[\s:–—-]|$)|\]|[:–—-]|$)", summary, re.I)
            )
            events[(ident, item["id"], item["start"])] = {
                "event_id": item["id"], "calendar_id": ident,
                "title": summary, "start": item["start"], "end": item["end"],
                "kind": "focus" if focus else "event", "url": item.get("html_link") or item.get("url"),
                "calendar": names[ident],
                "invite": bool(item.get("attendees") or (item.get("organizer") or {}).get("is_self") is False),
            }
    complete = bool(pages) and not listings[-1].get("next_page_token") and all(
        any(not previous for previous, _ in sequence) and
        all(not following or any(previous == following for previous, _ in sequence) for _, following in sequence)
        for sequence in pages.values()
    )
    if not complete:
        return None
    return {"start": start, "end": end, "events": sorted(events.values(), key=lambda item: item["start"])}


def observe(trace, context, answer):
    """Read evidence from connector outputs, including empty successful searches."""
    if any(call["tool"] not in READS | DISCOVERY_READS for call in trace):
        raise ValueError("The source check used a tool outside the read-only workflow.")
    mail, titles, threads, searches, listings, windows = {}, {}, {}, [], [], []
    account = ""
    for call in trace:
        if not was_read(call):
            continue
        tool, data = call["tool"], payload(call)
        if tool == "gmail.get_profile":
            account = data.get("email") or data.get("email_address") or ""
        if tool.startswith("gmail.search_"):
            searches.append(call)
            for item in data.get("emails") or []:
                titles[item["id"]] = item.get("subject", "")
                threads[item["id"]] = item.get("thread_id") or item["id"]
        if tool in {"gmail.read_email", "gmail.batch_read_email", "gmail.read_email_thread", "gmail.batch_read_email_threads"}:
            for item, thread in message_data(data):
                ident = item["id"]
                try:
                    at = datetime.fromtimestamp(int(item["internal_date"]) / 1000, timezone.utc).isoformat()
                except (KeyError, ValueError, TypeError, OverflowError):
                    continue
                headers = {h["name"].lower(): h["value"] for h in item["payload"].get("headers") or []}
                labels = item.get("label_ids") or []
                mail[ident] = {"kind": "gmail", "id": ident, "thread_id": item.get("thread_id") or threads.get(ident) or thread,
                               "title": headers.get("subject") or titles.get(ident) or "Gmail message",
                               "incoming": "DRAFT" not in labels and ("INBOX" in labels or "SENT" not in labels),
                               "important": "IMPORTANT" in labels or "STARRED" in labels,
                               "at": at, "text": body_text(item["payload"]) + " " + (item.get("snippet") or "")}
        if tool == "google_calendar.list_calendars":
            listings.append(data)
        if tool == "google_calendar.get_availability":
            bounds = call["arguments"]
            for calendar in data.get("calendars") or []:
                windows.append({"id": calendar["calendar_id"], "start": bounds["time_min"], "end": bounds["time_max"],
                                "busy": calendar.get("busy") or [], "errors": calendar.get("errors") or []})
    for ident, evidence in mail.items():
        user = "?authuser=" + quote(account, safe="") if account else "0/"
        evidence["url"] = "https://mail.google.com/mail/u/" + user + "#all/" + quote(ident, safe="")
    ids = {cal["id"] for page in listings for cal in page.get("calendars") or []}
    if "primary" not in ids:
        primary = next((cal["id"] for page in listings for cal in page.get("calendars") or [] if cal.get("primary")), None)
        for window in windows:
            if window["id"] == "primary" and primary:
                window["id"] = primary
    start, end = parse_time(context["range_start"]), parse_time(context["range_end"])
    covered = {w["id"] for w in windows if not w["errors"] and parse_time(w["start"]) <= start and parse_time(w["end"]) >= end}
    gmail_issue = answer.get("gmail_issue", "")
    expected = context.get("gmail_incremental_query")
    if expected and not context["initial"]:
        exact = [c for c in searches if set(c["arguments"].get("query", "").split()) == set(expected.split())]
        subsequent = {c["arguments"].get("next_page_token") for c in exact}
        if not exact or any(payload(c).get("next_page_token") not in subsequent | {None} for c in exact):
            gmail_issue = gmail_issue or "The incremental mailbox window was not checked completely."
    if not searches:
        gmail_issue = gmail_issue or "The signed-in Gmail search did not complete."
    elif not context.get('gmail_coverage_version') and context.get('plan_refresh') and any(payload(c).get('emails') or payload(c).get('message_ids') for c in searches) and not mail:
        gmail_issue = gmail_issue or 'Gmail search returned messages, but no current message content was read. The last verified refresh is retained.'
    elif any(c["tool"].startswith("gmail.") and not was_read(c) for c in trace):
        gmail_issue = gmail_issue or "Some Gmail reads failed. Existing work is retained."
    calendar_issue = answer.get("calendar_issue", "")
    if not ids or not ids.issubset(covered) or listings[-1].get("next_page_token"):
        calendar_issue = calendar_issue or "Free/busy did not cover all listed calendars."
    notes = {note["id"]: {"kind": "note", "id": note["id"], "title": note["title"],
                          "at": note["updated_at"], "text": note["text"]}
             for note in context["project_notes"]}
    return mail, notes, {"gmail": gmail_issue, "calendar": calendar_issue}, {
        "ids": sorted(ids), "windows": windows, "start": context["range_start"], "end": context["range_end"],
        "agenda": read_agenda(trace, listings, context),
    }


def stable_id(key):
    return sha256(key.encode()).hexdigest()[:16]


def task_key(candidate, evidence):
    if evidence["kind"] == "gmail":
        return "gmail:" + evidence["thread_id"]
    return "note:" + evidence["id"] + ":" + normalize(candidate["title"])


def equivalent_task(tasks, key, candidate, evidence):
    same_source = next((task for task in tasks.values() if key in task["source_keys"]), None)
    if same_source:
        return same_source
    hinted = tasks.get(candidate.get("existing_id"))
    if not hinted or evidence["kind"] != hinted["evidence"]["kind"]:
        return None
    if evidence["kind"] == "note":
        return hinted if hinted["evidence"]["id"] == evidence["id"] else None
    same_project = normalize(hinted["project"]) == normalize(candidate["project"])
    titles = [set(re.findall(r"\w{3,}", normalize(t))) for t in (hinted["title"], candidate["title"])]
    return hinted if same_project and len(titles[0] & titles[1]) >= 2 else None


def record_change(state, at, task, old_status=None, detail=None):
    changes = state.setdefault("work_changes", [])
    changes.append({"at": at, "task_id": task["id"], "title": task["title"],
                    "project": task["project"], "old_status": old_status, "status": task["status"],
                    "reason": detail or task["reason"], "evidence": task["evidence"]})
    del changes[:-100]


ACK_WORDING = re.compile(r"\b(?:thanks? for (?:your |the )?(?:submi\w+|send\w+|applying)|"
                         r"(?:we|i)(?:['’]ve| have)? received your|(?:confirm|acknowledge) receipt)\b", re.I)


def evidenced_deadline(day, local_time, excerpt):
    """Require the quoted date and check a supplied clock time against explicit IST."""
    try:
        due = date.fromisoformat(day)
    except (TypeError, ValueError):
        return "", ""
    month = rf"(?:{month_name[due.month]}|{month_abbr[due.month]})\.?"
    ordinal = rf"0?{due.day}(?:st|nd|rd|th)?"
    written = rf"\b(?:{ordinal}[-\s]+{month}|{month}[-\s]+{ordinal})(?!\w)(?:[,\s-]+(\d{{4}}))?"
    exact = rf"\b(?:{due.isoformat()}|0?{due.day}/0?{due.month}/{due.year})\b"
    if not (re.search(exact, excerpt) or any(year in ("", str(due.year)) for year in re.findall(written, excerpt, re.I))):
        return "", ""
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", local_time or ""):
        hour, minute = map(int, local_time.split(":"))
        twelve = hour % 12 or 12
        period = "pm" if hour >= 12 else "am"
        clock = rf"\b(?:0?{hour}:{minute:02}|0?{twelve}{f':{minute:02}' if minute else '(?::00)?'}\s*{period})\s*(?:IST|India time)\b"
        if re.search(clock, excerpt, re.I):
            return day, local_time
    return day, ""


def apply_candidates(state, candidates, mail, notes, at):
    tasks = state.setdefault("tasks", {})
    rejected, accepted = [], []
    seen_keys = set()
    for candidate in sorted(candidates, key=lambda row: (mail | notes).get(row["source_id"], {}).get("at", "")):
        source = {"gmail": mail, "note": notes}.get(candidate["source_kind"], {})
        evidence = source.get(candidate["source_id"])
        excerpt = candidate["quote"].strip()
        combined = " ".join(candidate[key] for key in ("title", "project", "first_action", "reason", "quote"))
        if not evidence or len(normalize(excerpt)) < 8 or normalize(excerpt) not in normalize(evidence["text"]) or TEST_WORK.search(combined):
            rejected.append({"title": candidate["title"], "source_id": candidate["source_id"],
                             "reason": "Missing matching source wording or excluded test work"})
            continue
        key = task_key(candidate, evidence)
        old = equivalent_task(tasks, key, candidate, evidence)
        ident = old["id"] if old else stable_id(key)
        if old and old["status"] == "deleted":
            continue
        if old and parse_time(evidence["at"]) <= parse_time(old["evidence"]["at"]):
            # Remember corroborating threads without relabeling newer evidence.
            if key not in old["source_keys"]:
                old["source_keys"].append(key)
            continue
        if old and old.get("manual_at") and parse_time(evidence["at"]) <= parse_time(old["manual_at"]):
            continue
        if (key, evidence["id"]) in seen_keys:
            continue
        seen_keys.add((key, evidence["id"]))
        due, due_time = evidenced_deadline(candidate["due_date"], candidate.get("due_time"), excerpt)
        signal = candidate.get("signal", "none")
        if (signal == "none" and old and evidence.get("incoming") and candidate["status"] == "waiting"
                and not due and ACK_WORDING.search(excerpt)):
            signal = "routine_ack"
        if old and signal == "routine_ack" and old["status"] == "done":
            continue
        if old and (not due or (due == old.get("due_date") and not due_time)):
            due = due or old.get("due_date", "")
            due_time = old.get("due_time", "")
        task = {k: candidate[k].strip() for k in ("title", "project", "reason", "first_action", "status", "urgency")}
        if old and signal == "routine_ack":
            task.update({key: old[key] for key in ("title", "project", "first_action", "urgency")})
        task.update(id=ident, due_date=due, due_time=due_time, minutes=max(15, min(180, candidate["minutes"])),
                    evidence={k: v for k, v in evidence.items() if k != "text"},
                    source_keys=list(dict.fromkeys((old or {}).get("source_keys", []) + [key])),
                    created_at=(old or {}).get("created_at", at), updated_at=at)
        task["evidence"]["quote"] = excerpt
        if old and old.get("manual_at"):
            task["manual_at"] = old["manual_at"]
        if old and old.get('project_assignment') == 'manual' and old.get('project_id') in state.get('projects', {}):
            task.update(project_id=old['project_id'], project=state['projects'][old['project_id']]['name'], project_assignment='manual')
        if old and "context" in old:
            task["context"] = old["context"]
        if old and "planned_at" in old:
            task["planned_at"] = old["planned_at"]
        # Source updates may change deadlines/details, never manual scheduling.
        for field in ('scheduled_date', 'backlog', 'rollover_deferred_for'):
            if old and field in old:
                task[field] = old[field]
        if old and old.get("deferred_until") and task["status"] == "pending":
            task["deferred_until"] = old["deferred_until"]
        task["signal"] = signal
        if old and old.get('minutes') != task['minutes']:
            for session in [state.get('focus'), state.get('paused_focus', {}).get(ident)]:
                if session and session.get('task_id') == ident:
                    session.setdefault('duration_minutes', old['minutes'])
        tasks[ident] = task
        record_change(state, at, task, old and old["status"])
        accepted.append(ident)
    return accepted, rejected


def rank_reason(task, target):
    due = task.get("due_date")
    if due and due < target.isoformat():
        return 0, f"Deadline already passed ({due}). Check the current status first."
    if due == target.isoformat():
        return 1, "Due tomorrow. Make time before the deadline."
    if task["urgency"] == "high":
        return 2, task["reason"] + " Time-sensitive work comes before routine follow-ups."
    if due:
        return 3, f"Has a confirmed deadline on {due}."
    if task["urgency"] == "low":
        return 5, "A useful follow-up with no confirmed deadline."
    reference = parse_time(task["evidence"]["at"]).astimezone(IST).strftime("%d %b")
    return 4, f"Actionable with no verified deadline. Recent evidence ({reference}) breaks the tie."


def free_windows(calendar, day, at):
    if not calendar or not calendar.get("ids"):
        return None
    start, end = datetime.combine(day, time(9), IST), datetime.combine(day, time(18), IST)
    if at.date() == day:
        start = max(start, at + timedelta(minutes=10))
        start = start.replace(second=0, microsecond=0)
        start += timedelta(minutes=(-start.minute) % 5)
    if start >= end:
        return []
    busy = []
    for ident in calendar["ids"]:
        candidates = [w for w in calendar["windows"] if w["id"] == ident and not w["errors"]
                      and parse_time(w["start"]) <= start and end <= parse_time(w["end"])]
        if not candidates:
            return None
        busy.extend((parse_time(event["start"]), parse_time(event["end"])) for w in candidates for event in w["busy"])
    free = []
    cursor = start
    for begin, finish in sorted(busy):
        if finish <= cursor or begin >= end:
            continue
        if cursor < begin:
            free.append((cursor, begin))
        cursor = max(cursor, finish)
    if cursor < end:
        free.append((cursor, end))
    return free


def pending_tasks(eligible, target):
    return sorted((task for task in eligible if task["status"] == "pending" and
                      (task.get("deferred_until") or "") <= target.isoformat()),
                     key=lambda task: (rank_reason(task, target)[0], task.get("due_date") or "9999",
                                       task.get("due_time") or "99:99",
                                       -parse_time(task["evidence"]["at"]).timestamp(), task["title"]))


def build_plan(state, at, day=None, limit=3, hours=None):
    target = day or at.date() + timedelta(days=1)
    eligible = [task for task in state.get("tasks", {}).values()
                if not TEST_WORK.search(task["title"] + " " + task["project"])]
    pending = pending_tasks((task for task in eligible if not task.get("backlog")), target)
    sync = state.get("work_sync", {})
    checked = sync.get("calendar_checked_at")
    calendar = None
    if checked and at - parse_time(checked) <= timedelta(minutes=25) and not sync.get("issues", {}).get("calendar"):
        calendar = sync.get("calendar")
    free = free_windows(calendar, target, at)
    if free is not None and hours:
        earliest, latest = (datetime.combine(target, time(hour), IST) for hour in hours)
        free = [(max(start, earliest), min(end, latest)) for start, end in free if max(start, earliest) < min(end, latest)]
    capacity = int(sum((end - start).total_seconds() for start, end in free) / 60) if free is not None else None
    blocks, considered = [], []
    for task in pending:
        _, reason = rank_reason(task, target)
        duration = timedelta(minutes=task["minutes"])
        window = next(((i, start, end) for i, (start, end) in enumerate(free or []) if end - start >= duration), None)
        selected = len(blocks) < limit and (free is None or window is not None)
        if selected:
            block = {"task_id": task["id"], "rank": len(blocks) + 1, "why": reason,
                     "start": None, "end": None, "minutes": task["minutes"]}
            if window:
                i, start, end = window
                finish = start + duration
                block.update(start=start.isoformat(), end=finish.isoformat())
                free[i] = (finish, end)
            blocks.append(block)
        considered.append({"task_id": task["id"], "selected": selected,
                           "reason": reason if selected else
                           ("No remaining free block fits." if len(blocks) < limit else "The higher-ranked items filled this plan.")})
    return {"date": target.isoformat(), "blocks": blocks, "considered": considered,
            "waiting": [task["id"] for task in eligible if task["status"] == "waiting"],
            "done": [task["id"] for task in eligible if task["status"] == "done"],
            "calendar_checked": free is not None, "free_minutes": capacity, "checked_at": checked}
