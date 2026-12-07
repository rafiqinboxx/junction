"""User-owned task queue, focus session and source signals."""
import re
import hashlib
import json
import math
from datetime import date, timedelta
from uuid import uuid4

from planning import IST, TEST_WORK, normalize, pending_tasks, record_change
from verify_results import parse_time

MANUAL_ACTIONS = {"add", "edit", "set_priority", "move", "select", "start", "pause", "extend", "complete", "defer", "restore", "undo", "context", "delete", "reschedule", "undo_delete"}


DEFAULT_FOCUS_MINUTES = 25

def validated_focus_minutes(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1440:
        raise ValueError('Choose a whole focus-session duration from 1 to 1440 minutes.')
    return value


def focus_duration_minutes(saved, ident, session=None):
    # Legacy sessions used task.minutes. Keep their countdown unchanged; new
    # sessions own a snapshot that is independent of task/planner estimates.
    if session and 'duration_seconds' in session:return focus_duration_seconds(saved,ident,session)/60
    value = session.get('duration_minutes', saved.get('tasks', {}).get(ident, {}).get('minutes', DEFAULT_FOCUS_MINUTES)) if session else DEFAULT_FOCUS_MINUTES
    return validated_focus_minutes(value)


def focus_duration_seconds(saved, ident, session=None):
    if session and 'duration_seconds' in session:
        value=session['duration_seconds']
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<60:
            raise ValueError('The saved focus duration is invalid.')
        return value
    return focus_duration_minutes(saved,ident,session)*60


def focus_identity(session):
    if not session:return None
    if session.get('session_id') or session.get('id'):return session.get('session_id') or session['id']
    # Read-only compatibility token. Save it only when this legacy session is
    # explicitly changed; deploying/reloading must not mutate a running timer.
    fields={k:session.get(k) for k in ['task_id','started_at','elapsed_seconds']}
    return 'legacy-'+hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()[:32]


def today_setting(saved, key, at):
    setting = saved.get(key, {})
    return setting if setting.get("date") == at.date().isoformat() else {}


def scheduled_day(saved, task):
    """Planning day only. A deadline or Calendar booking is not an assignment."""
    if 'scheduled_date' in task:
        return task['scheduled_date'] or ''
    if task.get('backlog'):
        return ''
    if task.get('deferred_until'):
        return task['deferred_until'][:10]
    assignment = next((r for r in reversed(saved.get('work_changes', []))
                       if r.get('task_id') == task['id'] and r.get('reason') in
                       {'Added to Today.', 'Returned to Today by you.'}), None)
    if assignment and assignment['reason'] == 'Returned to Today by you.':
        return parse_time(assignment['at']).astimezone(IST).date().isoformat()
    if task.get('planned_at'):
        value = task['planned_at']
        return parse_time(value).astimezone(IST).date().isoformat() if len(value) > 10 else value
    if assignment:
        return parse_time(assignment['at']).astimezone(IST).date().isoformat()
    if task.get('evidence', {}).get('kind') == 'manual' or task.get('reason') == 'Added by you.':
        stamp = task.get('created_at') or task.get('evidence', {}).get('at')
        if stamp:
            return parse_time(stamp).astimezone(IST).date().isoformat()
    return ''


def backlog_ids(saved, at):
    """The shared Backlog display scope, in the persisted task order."""
    tasks=saved.get('tasks',{});today=set(working_today(saved,at))
    tomorrow=(at.date()+timedelta(days=1)).isoformat()
    return [i for i in unfinished_order(saved) if i not in today and
            (tasks[i].get('backlog') or scheduled_day(saved,tasks[i])!=tomorrow)]


def place_backlog_arrivals(saved, ids, at):
    """Insert once at the first Backlog slot; preserve every other relative order."""
    current=unfinished_order(saved);arrivals=list(dict.fromkeys(i for i in ids if i in current))
    if not arrivals:return
    remainder=[i for i in current if i not in arrivals]
    backlog=set(backlog_ids(saved,at))-set(arrivals)
    index=next((n for n,i in enumerate(remainder) if i in backlog),len(remainder))
    history=[i for i in saved.get('today_order',[]) if i not in current]
    saved['today_order']=remainder[:index]+arrivals+remainder[index:]+history


def enter_backlog(saved, ids, at):
    for ident in ids:saved['tasks'][ident]['backlog_entered_at']=at.astimezone(IST).isoformat()
    place_backlog_arrivals(saved,ids,at)


def migrate_backlog_order(saved, at):
    """One-time repair from transitions, never creation/edit dates or read-time sort.

    Keep the existing Backlog arrangement except for today's already-recorded
    rollover and newer arrivals. Equal-time batches retain their saved order.
    Unknown entry times stay unknown; no historical date is invented.
    """
    if saved.get('backlog_order_version')==1:return False
    at=at.astimezone(IST);tasks=saved.get('tasks',{});entries={}
    for row in saved.get('work_changes',[]):
        ident=row.get('task_id');reason=row.get('reason','')
        if not tasks.get(ident,{}).get('backlog') or not (reason in {'Added to Backlog.','Moved to Backlog.'} or reason.startswith('Moved to Backlog after scheduled day ')):continue
        try:when=parse_time(row['at']).astimezone(IST)
        except (ValueError,KeyError,TypeError):continue
        if ident not in entries or when>=entries[ident][0]:entries[ident]=(when,reason)
    for ident,(when,_) in entries.items():tasks[ident].setdefault('backlog_entered_at',when.isoformat())
    rollovers=[when for when,reason in entries.values() if reason.startswith('Moved to Backlog after scheduled day ') and when.date()==at.date()]
    repaired=[]
    if rollovers:
        boundary=min(rollovers)
        repaired=sorted((i for i in unfinished_order(saved) if i in entries and entries[i][0]>=boundary),key=lambda i:entries[i][0],reverse=True)
        place_backlog_arrivals(saved,repaired,at)
    saved['backlog_order_version']=1
    saved['backlog_order_migration']={'at':at.isoformat(),'repaired_ids':repaired,'entry_time_source':'work_changes; unknown times retained as unknown'}
    return True


def rollover_tasks(saved, at):
    """Idempotent catch-up using each task's scheduled IST day, under the store lock."""
    at = at.astimezone(IST)
    today = at.date().isoformat()
    focus = saved.get('focus', {})
    running = focus.get('task_id') if focus.get('started_at') else None
    changed = migrate_backlog_order(saved,at)
    previous_order=unfinished_order(saved);arrivals=[]
    for task in saved.get('tasks', {}).values():
        if task.get('status') in {'done', 'deleted'}:
            continue
        day = scheduled_day(saved, task)
        if 'scheduled_date' not in task:
            task['scheduled_date'] = day or None
            changed = True
        overdue = bool(day and day < today and not task.get('backlog'))
        if overdue and task['id'] == running:
            if task.get('rollover_deferred_for') != day:
                task['rollover_deferred_for'] = day
                changed = True
            continue
        if task.pop('rollover_deferred_for', None) is not None:
            changed = True
        if overdue:
            task.update(backlog=True, updated_at=at.isoformat())
            arrivals.append(task['id'])
            record_change(saved, at.isoformat(), task, detail=f'Moved to Backlog after scheduled day {day}.')
            changed = True
        elif day == today and task.get('backlog'):
            task.pop('backlog', None)
            changed = True
    if arrivals:
        enter_backlog(saved,[i for i in previous_order if i in arrivals]+[i for i in arrivals if i not in previous_order],at)
    return changed


def matches_priority(task, priority):
    if priority.get("project") == "personal" and priority.get("task_id"):
        return task["id"] == priority["task_id"]
    return normalize(task["project"]) == priority.get("project")


def deadline_holds(saved, at):
    holds = {}
    for signal in saved.get("work_mail_signals", []):
        if signal.get("day") != at.date().isoformat() or not signal.get("deadline"):
            continue
        ident = signal["task_id"]
        if signal.get("decision") == "switch":
            holds.pop(ident, None)
        else:
            holds.setdefault(ident, signal["deadline"]["rank_before"])
    return holds


def today_queue(saved, at):
    tasks = {ident: task for ident, task in saved.get("tasks", {}).items()
             if not task.get("backlog") and (not scheduled_day(saved, task) or scheduled_day(saved, task) <= at.date().isoformat())
             and not TEST_WORK.search(task["title"] + " " + task["project"])}
    holds = deadline_holds(saved, at)
    ranked = [task["id"] for task in pending_tasks(
        ({**task, **holds.get(ident, {})} for ident, task in tasks.items()), at.date()
    )]
    eligible = set(ranked)
    ordered = [ident for ident in saved.get("today_order", []) if ident in eligible]
    added = [ident for ident in ranked if ident not in ordered]
    if saved.get('today_order_manual'):
        return ordered + added
    urgent = [ident for ident in added if holds.get(ident, tasks[ident])["urgency"] == "high"]
    queue = urgent + ordered + [ident for ident in added if ident not in urgent]
    priority = today_setting(saved, "today_priority", at)
    choice = today_setting(saved, "today_choice", at).get("task_id")
    def group(ident):
        return (ident != choice, ident != priority.get("task_id"), not matches_priority(tasks[ident], priority))
    return sorted(queue, key=group)


def pending_today(saved, at):
    """Overview scope: open, non-Backlog work planned/due by today, or undated.

    An explicit planned date takes precedence over a due date. Calendar bookings
    are independent and do not select or reschedule a task.
    """
    today = at.date().isoformat()
    def included(task):
        planned = scheduled_day(saved, task)
        return (task.get('status') == 'pending' and not task.get('backlog')
                and not TEST_WORK.search(task['title'] + ' ' + task['project'])
                and (planned or task.get('due_date') or '') <= today)
    ids = [ident for ident, task in saved.get('tasks', {}).items() if included(task)]
    order = today_queue(saved, at)
    result=[ident for ident in order if ident in ids] + [ident for ident in ids if ident not in order]
    if saved.get('today_order_manual'):
        explicit=[ident for ident in saved.get('today_order',[]) if ident in ids]
        return explicit+[ident for ident in result if ident not in explicit]
    return result


def unfinished_order(saved):
    """All unfinished visible work in persisted manual order, never urgency rank."""
    tasks=saved.get('tasks',{})
    ids=[ident for ident,t in tasks.items() if t.get('status') not in {'done','deleted'}
         and not TEST_WORK.search(t['title']+' '+t.get('project',''))]
    eligible=set(ids);ordered=list(dict.fromkeys(i for i in saved.get('today_order',[]) if i in eligible))
    return ordered+[i for i in ids if i not in ordered]


def working_today(saved, at):
    """Positive Today assignment, independent of deadlines and selected/focus task."""
    today=at.date().isoformat();result=[]
    for ident in unfinished_order(saved):
        task=saved['tasks'][ident]
        if task.get('backlog'):continue
        if 'scheduled_date' in task:
            if task['scheduled_date']==today or task.get('rollover_deferred_for'):
                result.append(ident)
            continue
        # A recorded explicit return to Today overrides stale legacy planned_at
        # metadata when there is no active deferred date; do not rewrite dates.
        assignment=next((r.get('reason','') for r in reversed(saved.get('work_changes',[])) if r.get('task_id')==ident and r.get('reason','').startswith(('Added to ','Returned to Today','Rescheduled locally','Moved to Backlog','Deferred '))), '')
        if not task.get('deferred_until') and assignment=='Returned to Today by you.':
            result.append(ident);continue
        planned=task.get('deferred_until') or (task.get('planned_at') or '')[:10]
        if planned:
            if planned==today:result.append(ident)
            continue
        # Legacy manual/accepted-chat creation explicitly defaults to Today.
        # Due dates, urgency and current-task choice are not assignments.
        assigned=task.get('evidence',{}).get('kind')=='manual' or task.get('reason')=='Added by you.'
        if not assigned:
            assigned=any(row.get('task_id')==ident and row.get('reason') in {'Added to Today.','Returned to Today by you.'}
                         for row in saved.get('work_changes',[]))
        if assigned:result.append(ident)
    return result


def save_task_order(saved, order, at, scope='today'):
    if scope not in {'today','all'}:raise ValueError('Choose a valid task-order scope.')
    current=unfinished_order(saved) if scope=='all' else pending_today(saved,at)
    if not isinstance(order,list) or any(not isinstance(i,str) for i in order) or len(order)!=len(set(order)) or set(order)!=set(current):
        raise ValueError('The Pending tasks list changed. Reload it before reordering.')
    before=workday_view(saved,at)
    def first_today():
        return next((i for i in working_today(saved,at)
                     if saved['tasks'][i].get('status')=='pending'),None)
    previous_first=first_today()
    # Reordering other buckets must not replace an explicit/current selection.
    if scope=='all':
        selected=before['current']
        if selected and not today_setting(saved,'today_choice',at):
            saved['today_choice']={'date':at.date().isoformat(),'task_id':selected}
    saved['today_order']=order+[i for i in saved.get('today_order',[]) if i not in current]
    saved['today_order_manual']=True
    first=first_today()
    # A new first Today task is the user's next task. Running or paused focus
    # sessions keep ownership of the card and their existing countdown.
    if first and first!=previous_first and not before['focus']:
        saved['today_choice']={'date':at.date().isoformat(),'task_id':first}
    return 'Task order saved.'


def focus_seconds(focus, at):
    elapsed = focus.get("elapsed_seconds", 0)
    if focus.get("started_at"):
        elapsed += max(0, int((at - parse_time(focus["started_at"])).total_seconds()))
    return elapsed


def undo_completion(saved):
    undo = saved.get("today_undo")
    if undo:
        task = saved.get("tasks", {}).get(undo["task_id"], {})
        if task.get("status") == "done" and task.get("completed_at") == undo["at"]:
            return undo
    return None


def reason_line(text, *, time_sensitive=False):
    lines = re.split(r"(?<=[.!?])\s+(?=[A-Z])|\s*[;\n]\s*", text.strip())
    if time_sensitive:
        signal = re.compile(r"\b(?:deadline|due|prior to|by|before|today|tomorrow|urgent|time-sensitive)\b", re.I)
        reason = next((line for line in lines if signal.search(line)), "")
    else:
        reason = lines[0]
    return reason if not reason or reason.endswith((".", "!", "?")) else reason + "."


def why_now(saved, task, focus, at):
    if today_setting(saved, "today_choice", at).get("task_id") == task["id"]:
        return "You selected this as your current task."
    priority = today_setting(saved, "today_priority", at)
    if priority.get("task_id") == task["id"]:
        return "You chose this as today’s main deliverable."
    if matches_priority(task, priority):
        return "You chose this project as today’s main deliverable."
    if focus:
        return "You’ve already started this task." if focus.get("started_at") else "This is the task you paused."
    rank = deadline_holds(saved, at).get(task["id"], task)
    due = rank.get("due_date")
    if due == at.date().isoformat():
        return f'The deadline is today at {rank["due_time"]} IST.' if rank.get("due_time") else "The confirmed deadline is today."
    if due and due < at.date().isoformat():
        return "The deadline passed, and the status still needs checking."
    if rank["urgency"] == "high":
        quote = task.get('evidence', {}).get('quote')
        return (f'{task["evidence"]["title"]}: “{" ".join(quote.split())[:180]}”' if quote
                else reason_line(task.get('reason','')) or f'You marked “{task["title"]}” high priority; it remains open.')
    if due:
        return "This task has a confirmed deadline."
    if task["id"] in saved.get("today_order", []):
        return "It’s next in the order you set."
    return "It’s the next actionable task in Today."


def workday_view(saved, at):
    tasks = saved.get("tasks", {})
    queue = today_queue(saved, at)
    session = saved.get("focus", {})
    pinned = today_setting(saved, "source_hold", at).get("task_id")
    selected = today_setting(saved, "today_choice", at).get("task_id")
    selectable = lambda ident: ident in tasks and tasks[ident].get('status') == 'pending' and not TEST_WORK.search(tasks[ident]['title'] + ' ' + tasks[ident]['project'])
    # Explicit selection is independent of planned date and survives reload.
    choice = session.get("task_id") or selected or pinned
    current = choice if selectable(choice) and (choice in queue or choice == selected or choice == session.get('task_id')) else next(iter(queue), None)
    focus = session if session.get("task_id") == current and current else saved.get("paused_focus", {}).get(current)
    sync = saved.get("work_sync", {})
    mail = [entry for entry in saved.get("work_mail_signals", []) if entry.get("kind")]
    links = {ident: {**block, "completed": tasks[ident]["status"] == "done",
                     "expired": not block.get("cancelled") and parse_time(block["end"]) <= at}
             for ident, block in saved.get("task_bookings", {}).items() if ident in tasks}
    tomorrow = (at.date() + timedelta(days=1)).isoformat()
    tomorrow_ids = [ident for ident in unfinished_order(saved) if not tasks[ident].get('backlog')
                    and scheduled_day(saved, tasks[ident]) == tomorrow]
    assigned_today=working_today(saved,at)
    backlog = backlog_ids(saved,at)
    alerts = [signal for signal in reversed(mail) if signal.get("attention") and not signal.get("read_at")
              and (current_deadline_signal(signal, tasks.get(signal["task_id"])) if signal.get("deadline") else focus)]
    alerts.sort(key=lambda signal: not signal.get("deadline"))
    undo = undo_completion(saved)
    return {
        "date": at.date().isoformat(), "queue": queue, "pending_today": pending_today(saved, at), "all_open": unfinished_order(saved), "working_today": assigned_today, "current": current, "next_task": next((ident for ident in queue if ident != current), None),
        "tomorrow": tomorrow_ids, "backlog": backlog,
        "focus": focus, "focus_seconds": focus_seconds(focus, at) if focus else 0,
        "focus_duration_minutes": focus_duration_minutes(saved, current, focus),
        "focus_duration_seconds": focus_duration_seconds(saved,current,focus),
        "focus_session_id": focus_identity(focus),
        "paused_focus": saved.get("paused_focus", {}),
        "why_now": why_now(saved, tasks[current], focus, at) if current else "",
        "priority": today_setting(saved, "today_priority", at),
        "undo": {k: undo[k] for k in ("task_id", "at")} if undo else None,
        "urgent": [ident for ident in queue if tasks[ident]["urgency"] == "high"
                   or tasks[ident].get("due_date") == at.date().isoformat()],
        "later": [task["id"] for task in tasks.values() if task["status"] == "pending"
                  and (task.get("deferred_until") or "") > at.date().isoformat()],
        "done": sorted((task["id"] for task in tasks.values() if task["status"] == "done"),
                       key=lambda ident: tasks[ident]["updated_at"], reverse=True),
        "scratchpad": saved.get("scratchpad", {"text": "", "updated_at": None}),
        "agenda": sync.get("agenda"), "agenda_checked_at": sync.get("agenda_checked_at"),
        "standalone_events": [entry["event"] for entry in saved.get("calendar_adds", {}).values()
                              if entry.get("event") and entry["event"]["confirmed_at"] > (sync.get("agenda_checked_at") or "")],
        "agenda_issue": sync.get("agenda_issue"),
        "links": links, "suggestions": [block for ident, block in saved.get("task_slots", {}).items()
                                     if ident in tasks and tasks[ident]["status"] == "pending" and parse_time(block["end"]) > at],
        "captures": [note for note in reversed(saved.get("captures", [])) if not note.get("deleted_at")],
        "capture_undo": sorted(({"id": note["id"], "at": note["deleted_at"]}
                                for note in saved.get("captures", []) if note.get("deleted_at")),
                               key=lambda note: note["at"], reverse=True)[:1],
        "calendar_changes": saved.get("calendar_changes", [])[-25:][::-1],
        "mail": sorted(mail, key=lambda entry: parse_time(entry["at"]), reverse=True)[:8],
        "alerts": alerts[:3],
    }


def end_focus(saved, ident):
    if saved.get("focus", {}).get("task_id") == ident:
        saved.pop("focus", None)
    saved.get("paused_focus", {}).pop(ident, None)
    saved.get('tasks', {}).get(ident, {}).pop('rollover_deferred_for', None)


def pause_for_switch(saved, at):
    focus = saved.pop("focus", None)
    if focus:
        saved.setdefault("paused_focus", {})[focus["task_id"]] = {
            **focus, "session_id":focus_identity(focus), "elapsed_seconds": focus_seconds(focus, at), "started_at": None,
        }


def task_text(data, key, maximum, default=""):
    value = data.get(key, default)
    if not isinstance(value, str) or len(value.strip()) > maximum:
        raise ValueError(f"{key.replace('_', ' ').capitalize()} must be under {maximum + 1} characters.")
    return value.strip()


def change_task(saved, data, at):
    action = data.get("action")
    if action not in MANUAL_ACTIONS:
        raise ValueError("Choose a task action.")
    migrate_backlog_order(saved,at)
    tasks = saved.setdefault("tasks", {})
    stamp = at.isoformat()
    if action == "add":
        title = task_text(data, "title", 180)
        if not title:
            raise ValueError("Give the task a name.")
        if TEST_WORK.search(title):
            raise ValueError("Keep QA and preview work outside Today.")
        project=None
        if data.get('project_id'):
            project=saved.get('projects',{}).get(data['project_id'])
            if not project or project.get('deleted_at'):raise ValueError('This project is archived or unavailable. Choose an active project.')
            data={**data,'project':project['name']}
        ident = uuid4().hex
        task = {"id": ident, "title": title, "project": task_text(data, "project", 90) or "Personal",
                "first_action": task_text(data, "first_action", 300),
                "status": "pending", "urgency": "high" if data.get("urgent") is True else "normal",
                "reason": "Added by you.", "minutes": 25, "due_date": "", "source_keys": [],
                "evidence": {"kind": "manual", "id": ident, "title": "Added by you", "at": stamp, "quote": ""},
                "created_at": stamp, "updated_at": stamp}
        from projects import bind_task
        if 'project_id' not in data:bind_task(saved,task)
        if project:task.update(project_id=project['id'],project_assignment='manual')
        tasks[ident] = task
        bucket = data.get("bucket", "today")
        if bucket not in {"today", "tomorrow", "backlog"}:
            raise ValueError("Choose Today, Tomorrow, or Backlog.")
        if bucket == "tomorrow":
            task["deferred_until"] = (at.date() + timedelta(days=1)).isoformat()
            task['scheduled_date'] = task['deferred_until']
        elif bucket == "backlog":
            task["backlog"] = True
            task['scheduled_date'] = None
        else:
            task['scheduled_date'] = at.date().isoformat()
            if "today_order" in saved:saved["today_order"].append(ident)
        saved["last_manual_task"] = ident
        saved["task_reference"] = {"task_id": ident}
        label = bucket.capitalize() if bucket != "tomorrow" else (at.date() + timedelta(days=1)).strftime("%A, %d %B %Y")
        record_change(saved, stamp, task, detail=f"Added to {label}.")
        if bucket=='backlog':enter_backlog(saved,[ident],at)
        return f'Added “{title}” to {label}.'
    ident = data.get("task_id")
    if action == 'undo_delete':
        undo=saved.get('task_deletion_undo',{})
        if undo.get('task_id')!=ident or undo.get('at')!=data.get('at'): raise ValueError('This deletion is no longer available to undo.')
        tasks[ident]=undo['task']
        saved.pop('task_deletion_undo',None)
        return f'Restored task “{tasks[ident]["title"]}”.'
    task = tasks.get(ident)
    if not task or task.get("status") == "deleted":
        raise ValueError("That task no longer exists.")
    title = task["title"]
    if action=='extend':
        session=saved.get('focus',{})
        if session.get('task_id')!=ident:session=saved.get('paused_focus',{}).get(ident)
        if task['status']!='pending' or not session or data.get('session_id')!=focus_identity(session):
            raise ValueError('This focus session changed. Reload it before adding time.')
        minutes=validated_focus_minutes(data.get('additional_minutes'))
        total=focus_duration_seconds(saved,ident,session)
        # Elapsed sessions get the full requested remaining time, rather than
        # using the extension to pay off an already negative countdown.
        total=max(total,focus_seconds(session,at))+minutes*60
        session.setdefault('session_id',focus_identity(session))
        session.update(duration_seconds=total,duration_minutes=math.ceil(total/60))
        return f'Added {minutes} '+('minute' if minutes==1 else 'minutes')+' to this focus session.'
    if action == 'set_priority':
        if task['status'] in {'done','deleted'} or not isinstance(data.get('urgent'),bool):raise ValueError('Choose an open task and a valid priority.')
        # Changing a flag must not reorder the user's list or switch focus.
        if not saved.get('today_order_manual'):save_task_order(saved,unfinished_order(saved),at,scope='all')
        task.update(urgency='high' if data['urgent'] else 'normal',updated_at=stamp,manual_at=stamp)
        return ('Marked high priority: ' if data['urgent'] else 'Removed high priority: ')+title+'.'
    if action == 'select':
        if task['status'] != 'pending' or TEST_WORK.search(task['title'] + ' ' + task['project']):
            raise ValueError('Choose an open task to make current.')
        if today_setting(saved, 'today_choice', at).get('task_id') == ident and workday_view(saved, at)['current'] == ident:
            return f'“{title}” is already the current task. Its planned date is unchanged.'
        if saved.get('focus', {}).get('task_id') not in (None, ident):
            pause_for_switch(saved, at)
        saved['today_choice'] = {'date': at.date().isoformat(), 'task_id': ident}
        saved.pop('source_hold', None)
        if workday_view(saved, at)['current'] != ident:
            raise ValueError('The current task selection could not be saved.')
        return f'Current task is now “{title}”. Its planned date is unchanged.'
    if action == "delete":
        saved['task_deletion_undo']={'task_id':ident,'at':stamp,'task':dict(task)}
        prior = task["status"]
        task.update(status="deleted", updated_at=stamp, manual_at=stamp)
        end_focus(saved, ident)
        for key in ('today_choice','source_hold','today_priority'):
            if saved.get(key, {}).get('task_id') == ident:saved.pop(key, None)
        saved.get("task_slots", {}).pop(ident, None)
        record_change(saved, stamp, task, prior, "Removed from the task list.")
        return f'Deleted task “{title}”.' + (" The linked Google event is still on your calendar."
                                               if ident in saved.get("task_bookings", {}) else "")
    if action == "reschedule":
        if task["status"] in {"done","deleted"}:
            raise ValueError("Choose an open task to reschedule.")
        when = data["when"]
        day = date.fromisoformat(when[:10])
        if day < at.date() or (len(when) > 10 and parse_time(when) <= at):
            raise ValueError("Choose a future time.")
        task.update(scheduled_date=day.isoformat(), deferred_until=day.isoformat(), planned_at=when, updated_at=stamp, manual_at=stamp)
        task.pop('rollover_deferred_for', None)
        task.pop('backlog', None)
        if day > at.date():
            end_focus(saved, ident)
        label = day.strftime("%A, %d %B %Y")
        if len(when) > 10:
            label += " at " + parse_time(when).astimezone(IST).strftime("%H:%M IST")
        record_change(saved, stamp, task, detail=f"Rescheduled locally for {label}.")
        return f'Rescheduled “{title}” for {label} in Junction.'
    if action == "context":
        task["context"] = task_text(data, "context", 4000)
        return f'Saved context for “{title}”.'
    if action == "undo":
        undo = undo_completion(saved)
        if not undo or undo["task_id"] != ident or undo["at"] != data.get("at"):
            raise ValueError("That completion is no longer available to undo.")
        task.pop("completed_at", None)
        task.update(status=undo["status"], updated_at=stamp, manual_at=stamp)
        if undo.get("deferred_until"):
            task["deferred_until"] = undo["deferred_until"]
        if undo.get("focus") and ident in today_queue(saved, at):
            paused = undo["focus"]
            if not saved.get("focus") and undo.get("was_current"):
                saved["focus"] = {**paused, "started_at": stamp if undo.get("was_running") else None}
            else:
                saved.setdefault("paused_focus", {})[ident] = paused
        saved.pop("today_undo")
        record_change(saved, stamp, task, "done", "Completion undone.")
        return f'Restored “{title}”.'
    if action == "edit":
        title = task_text(data, "title", 180)
        if not title or TEST_WORK.search(title):
            raise ValueError("Enter a title for your actual work.")
        assignment = None
        if 'project_id' in data:
            project_id = data['project_id']
            if not isinstance(project_id, str):raise ValueError('Choose an active project or No project / Personal.')
            project = saved.get('projects', {}).get(project_id) if project_id else None
            if project_id and (not project or project.get('deleted_at')):
                raise ValueError('This project is archived or unavailable. Choose an active project.')
            assignment = project
        task.update(title=title,
                    first_action=task_text(data, "first_action", 300, task.get("first_action", "")),
                    urgency=("high" if data["urgent"] else "normal") if "urgent" in data else task["urgency"],
                    updated_at=stamp, manual_at=stamp)
        if 'project_id' in data:
            task.update(project=assignment['name'] if assignment else 'Personal',project_assignment='manual')
            if assignment:task['project_id']=assignment['id']
            else:task.pop('project_id',None)
        return f'Saved “{title}”.'
    if action == "move":
        queue = pending_today(saved, at)
        if ident not in queue:
            raise ValueError("Move only tasks that are in Today.")
        index = queue.index(ident)
        direction = data.get("direction")
        destinations = {"up": max(index - 1, 0), "down": min(index + 1, len(queue) - 1), "top": 0}
        if direction not in destinations:
            raise ValueError("Use up, down or top.")
        queue.pop(index)
        queue.insert(destinations[direction], ident)
        save_task_order(saved,queue,at)
        return f'“{title}” is now number {pending_today(saved, at).index(ident) + 1} in Pending tasks.'
    focus = saved.get("focus", {})
    if action == "start":
        queue = today_queue(saved, at)
        if ident not in queue and today_setting(saved, 'today_choice', at).get('task_id') != ident and focus.get('task_id') != ident:
            raise ValueError("Bring the task back to Today before starting it.")
        if focus.get('task_id') != ident and focus.get("task_id") not in queue and focus.get("task_id") != today_setting(saved, "today_choice", at).get("task_id"):
            saved.pop("focus", None)
            focus = {}
        if focus.get("task_id") == ident and focus.get("started_at"):
            return f'“{title}” is already running.'
        if focus.get("task_id") and focus.get("task_id") != ident:
            raise ValueError("Finish or defer the current task before starting a different one.")
        previous_focus = focus if focus.get("task_id") == ident else saved.get("paused_focus", {}).get(ident)
        duration = focus_duration_minutes(saved, ident, previous_focus) if previous_focus else validated_focus_minutes(data.get('duration_minutes', DEFAULT_FOCUS_MINUTES))
        if previous_focus and 'duration_minutes' in data and validated_focus_minutes(data['duration_minutes']) != duration:
            raise ValueError('Resume keeps the existing focus-session duration.')
        elapsed = focus_seconds(previous_focus, at) if previous_focus else 0
        saved["focus"] = {**(previous_focus or {}), "session_id":focus_identity(previous_focus) if previous_focus else uuid4().hex,
                          "task_id": ident, "started_at": stamp, "elapsed_seconds": elapsed, "duration_minutes": duration}
        saved.get('paused_focus', {}).pop(ident, None)
        return f'{"Resumed" if previous_focus else "Started"} “{title}”.'
    if action == "pause":
        if focus.get("task_id") == ident and focus.get("started_at"):
            focus.setdefault('session_id',focus_identity(focus))
            focus.update(elapsed_seconds=focus_seconds(focus, at), started_at=None)
        return f'Paused “{title}”.'
    previous = task["status"]
    if action == "complete":
        if previous == "done":
            return f'“{title}” is already done.'
        was_current = focus.get("task_id") == ident
        prior_focus = focus if was_current else saved.get("paused_focus", {}).get(ident)
        undo = {"task_id": ident, "status": previous, "at": stamp, "deferred_until": task.get("deferred_until"),
                "was_current": was_current, "was_running": bool(was_current and focus.get("started_at"))}
        if prior_focus:
            undo["focus"] = {**prior_focus, "elapsed_seconds": focus_seconds(prior_focus, at), "started_at": None}
        saved["today_undo"] = undo
        task.update(status="done", completed_at=stamp)
        task.pop("deferred_until", None)
        end_focus(saved, ident)
        detail = "Completed by you."
        response = f'Marked “{title}” done.'
    elif action == "defer":
        if data.get("until")=="backlog" and previous not in {"done","deleted"}:
            if task.get('backlog'):return f'“{title}” is already in Backlog.'
            task["backlog"]=True;task['scheduled_date']=None;task.pop('rollover_deferred_for',None);task.pop("deferred_until",None);end_focus(saved,ident)
            task.update(updated_at=stamp,manual_at=stamp)
            record_change(saved,stamp,task,previous,"Moved to Backlog.")
            enter_backlog(saved,[ident],at)
            return f'Moved “{title}” to Backlog.'
        if previous != "pending":
            raise ValueError("Defer a pending task from Today.")
        try:
            destination = date.fromisoformat(data.get("until", ""))
        except (TypeError, ValueError):
            raise ValueError("Choose a date to bring the task back.")
        if destination <= at.date():
            raise ValueError("Choose a date after today.")
        task["deferred_until"] = destination.isoformat()
        task['scheduled_date'] = destination.isoformat()
        task.pop('backlog', None)
        task.pop('rollover_deferred_for', None)
        end_focus(saved, ident)
        detail = f"Deferred until {destination.isoformat()}."
        response = f'Deferred “{title}” to {destination.strftime("%d %b")}.'
    else:
        task.update(status=previous if previous not in {'done','deleted'} else 'pending', scheduled_date=at.date().isoformat())
        task.pop('rollover_deferred_for', None)
        task.pop("deferred_until", None)
        task.pop("completed_at", None)
        task.pop("backlog", None)
        detail = "Returned to Today by you."
        response = f'Returned “{title}” to Today.'
    if action == "edit":
        from projects import bind_task
        bind_task(saved,task)
    task.update(updated_at=stamp, manual_at=stamp)
    record_change(saved, stamp, task, previous, detail)
    return response


def resolve_task(saved, target, at, action):
    key = normalize(target).strip(" .?!\"'")
    tasks = {ident: task for ident, task in saved.get("tasks", {}).items() if task["status"] != "deleted"}
    if key in ("", "it", "this", "this task", "current task", "the current task", "next", "the next task"):
        if action == "move" and key == "it" and saved.get("last_manual_task") in today_queue(saved, at):
            return saved["last_manual_task"]
        return workday_view(saved, at)["current"]
    exact = [ident for ident, task in tasks.items() if normalize(task["title"]) == key]
    if len(exact) == 1:
        return exact[0]
    partial = [ident for ident, task in tasks.items() if len(key) >= 4 and key in normalize(task["title"])]
    if len(partial) == 1 and not exact:
        return partial[0]
    raise ValueError("Name one task exactly as it appears in Today.")


PRIORITY_WORDING = r"(?:main deliverable|top priority)"


def set_priority(saved, target, at):
    tasks = saved.get("tasks", {})
    key = normalize(target).strip(" .?!\"'")
    projects = {normalize(task["project"]): task["project"] for task in tasks.values()}
    task = None
    if key in {"this", "it", "this task", "this project", "the current task", "the current project"}:
        task = tasks.get(workday_view(saved, at)["current"])
        if not task:
            raise ValueError("Name the project to make it today’s main deliverable.")
        key = normalize(task["project"])
    elif key not in projects:
        options = [project for project in projects if len(key) >= 3 and key in project]
        if len(options) == 1:
            key = options[0]
        else:
            task = tasks[resolve_task(saved, target, at, "priority")]
            key = normalize(task["project"])
    label = projects[key]
    saved["today_priority"] = {"date": at.date().isoformat(), "project": key, "label": label,
                               "task_id": task["id"] if task else None}
    saved.pop("today_choice", None)
    saved.pop("source_hold", None)
    return f'Saved “{task["title"] if task else label}” as today’s main deliverable.'


def parse_queue_command(saved, text, at):
    """Decode a queue command without changing the store."""
    command = text.strip().strip(" .?!")
    command = re.sub(r"^(?:hey\s+)?(?:jarvis|junction)[, ]+", "", command, flags=re.I)
    command = re.sub(r"^(?:please|could you|can you)\s+", "", command, flags=re.I)
    command = re.sub(r"\s+please$", "", command, flags=re.I)
    for pattern in (rf"(.+?) is (?:my|the) {PRIORITY_WORDING} (?:for )?today",
                    rf"(?:make|set) (.+?) (?:as )?(?:my|the) {PRIORITY_WORDING} (?:for )?today",
                    rf"my {PRIORITY_WORDING} today is (.+)",
                    r"prioriti[sz]e (.+?) today"):
        priority = re.fullmatch(pattern, command, re.I)
        if priority:
            return {"action": "priority", "target": priority[1]}
    if re.fullmatch(r"(?:what(?:'s| is) next|what should i (?:do|work on) next|tell me my current task)", command, re.I):
        return {"action": "next"}
    addition = re.fullmatch(r"(?:add|create)(?: an? (urgent) task| a task| task)?[:\s]+(.+)", command, re.I)
    need = re.fullmatch(r"(?:i need to|i have to|remind me to)\s+(.+)", command, re.I)
    if addition:
        content = addition[2].strip(" \"")
    elif need:
        content = need[1]
    if addition or need:
        parts = re.fullmatch(r"(.+?)(?:\s+(?:for\s+)?(today|tomorrow|to (?:the )?backlog))?", content, re.I)
        title, day = parts.groups()
        bucket = (day or "today").lower().split()[-1]
        first = ""
        if re.fullmatch(r"start (?:a )?watch[- ]related search", title, re.I):
            title = "Start watch search"
            first = "Write down your budget and what you want in a watch."
        parsed = {"action": "add", "title": title[0].upper() + title[1:], "first_action": first,
                  "bucket": bucket, "urgent": bool(addition and addition[1])}
    else:
        move = re.fullmatch(r"(?:move|put)\s+(.+?)\s+(?:to the |to )?(top|up|down)(?: one (?:spot|place))?(?: in today)?", command, re.I)
        late = re.fullmatch(r"defer\s+(.+?)(?:\s+(?:until|to))?\s+(tomorrow|\d{4}-\d{2}-\d{2})", command, re.I)
        done = re.fullmatch(r"(?:mark\s+(.+?)\s+(?:as )?(?:done|complete)|(?:complete|finish)\s*(.*))", command, re.I)
        timer = re.fullmatch(r"(start|resume|pause)(?:\s+(.+))?", command, re.I)
        if move:
            parsed = {"action": "move", "direction": move[2].lower(),
                      "task_id": resolve_task(saved, move[1], at, "move")}
        elif late:
            until = (at.date()+timedelta(days=1)).isoformat() if late[2].lower() == "tomorrow" else late[2]
            parsed = {"action": "defer", "until": until, "task_id": resolve_task(saved, late[1], at, "defer")}
        elif done:
            parsed = {"action": "complete", "task_id": resolve_task(saved, done[1] or done[2] or "", at, "complete")}
        elif timer:
            action = "pause" if timer[1].lower() == "pause" else "start"
            parsed = {"action": action, "task_id": resolve_task(saved, timer[2] or "", at, action)}
        else:
            return None
    return parsed


def apply_queue_command(saved, parsed, at):
    if parsed["action"] == "priority":
        return set_priority(saved, parsed["target"], at)
    if parsed["action"] == "next":
        ident = workday_view(saved, at)["current"]
        if not ident:
            return "Today is clear."
        task = saved["tasks"][ident]
        return f'Next is “{task["title"]}”. Start here. {task["first_action"]}'
    active = workday_view(saved, at)["current"] if parsed["action"] == "add" and not parsed["urgent"] else None
    result = change_task(saved, parsed, at)
    if active:
        saved["source_hold"] = {"task_id": active, "date": at.date().isoformat()}
    return result


def queue_command(saved, text, at):
    parsed = parse_queue_command(saved, text, at)
    return apply_queue_command(saved, parsed, at) if parsed else None


def deadline_of(task):
    return {"date": task.get("due_date", ""), "time": task.get("due_time", "")}


def current_deadline_signal(entry, task):
    return bool(entry.get("deadline") and task and task["status"] == "pending"
                and deadline_of(task) == entry["deadline"]["after"])


def earlier_deadline(old, task):
    before, after = deadline_of(old), deadline_of(task)
    if not (before["date"] and after["date"]):
        return None
    earlier = after["date"] < before["date"] or (
        after["date"] == before["date"] and before["time"] and after["time"] and after["time"] < before["time"]
    )
    if earlier and task["status"] == "pending":
        return {"before": before, "after": after,
                "rank_before": {key: old.get(key) for key in ("due_date", "due_time", "urgency", "evidence", "title")}}
    return None


def mail_signals(saved, before, accepted, observations, context, at):
    """Surface meaningful changes to the user's action, never receipt notices."""
    signals = saved.setdefault("work_mail_signals", [])
    seen = {entry["id"] for entry in signals}
    for ident in accepted:
        task = saved["tasks"][ident]
        proof = task["evidence"]
        mail = observations.get(proof["id"])
        if not mail or proof["id"] in seen or not mail.get("incoming"):
            continue
        old = before.get(ident)
        age = at - parse_time(proof["at"])
        fresh = not context["initial"] and -timedelta(minutes=1) <= age < timedelta(hours=24)
        deadline = earlier_deadline(old, task) if old and fresh else None
        signal = task.get("signal")
        status_changed = old and old["status"] != task["status"]
        newly_actionable = task["status"] == "pending" and (not old or status_changed)
        reopened = newly_actionable or (task["status"] == "pending" and signal == "action_changed")
        due_changed = old and bool(task["due_date"]) and deadline_of(old) != deadline_of(task)
        if signal == "routine_ack" and not deadline:
            continue
        if deadline:
            kind = "deadline"
        elif signal == "commitment_changed" or due_changed or (status_changed and task["status"] == "done"):
            kind = "commitment"
        elif reopened:
            kind = "action"
        else:
            continue
        label = {"deadline": "Deadline moved up", "commitment": "Commitment changed", "action": "Urgent action"}[kind]
        attention = label if fresh and (kind != "action" or task["urgency"] == "high") else ""
        signals.append({"id": proof["id"], "task_id": ident, "title": proof["title"], "at": proof["at"],
                        "reason": reason_line(task["reason"]), "url": proof.get("url"), "attention": attention,
                        "kind": kind, "deadline": deadline, "day": at.date().isoformat()})
        seen.add(proof["id"])
    del signals[:-40]


def review_mail(saved, ident, decision, at):
    entry = next((signal for signal in saved.get("work_mail_signals", []) if signal["id"] == ident), None)
    if not entry or entry.get("read_at") or decision not in ("keep", "switch"):
        raise ValueError("That Gmail update has already been reviewed or is unavailable.")
    if decision == "switch":
        task = saved.get("tasks", {}).get(entry["task_id"])
        if not current_deadline_signal(entry, task):
            raise ValueError("This deadline no longer matches an actionable task.")
        task.pop("deferred_until", None)
        if saved.get("focus", {}).get("task_id") != task["id"]:
            pause_for_switch(saved, at)
        saved["today_choice"] = {"date": at.date().isoformat(), "task_id": task["id"]}
        saved.pop("source_hold", None)
    entry.update(read_at=at.isoformat(), decision=decision)
