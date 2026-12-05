"""Recognize explicit workstation actions before any assistant workflow."""
from datetime import date, datetime, timedelta
import re

from booking import calendar_intent
from planning import IST, normalize
from verify_results import parse_time
from workday import parse_queue_command, resolve_task
from workspace import project_command

CLOCK = r"\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?"
DAY = r"today|tomorrow|\d{4}-\d{2}-\d{2}"
PRONOUNS = {"it", "that", "this", "that one", "this one"}


def action(operation, system, item=None, when=None, **fields):
    return {"operation": operation, "system": system, "item": item, "when": when, **fields}


def clarify(question):
    return action("clarify", "none", question=question)


def explicit_calendar_request(text):
    return bool(re.search(r'\b(?:calendar|reminder)\b', text, re.I) and
                re.search(r'\b(?:add|create|block|book|schedule|reserve|hold|put|set)\b', text, re.I) and
                not re.search(r'\b(?:add|create) (?:a |the )?task\b', text, re.I))


def day_for(term, at):
    if term in (None, "today"):
        return at.date()
    if term == "tomorrow":
        return at.date() + timedelta(days=1)
    return date.fromisoformat(term)


def clock_options(raw):
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?m?\.?", raw.strip(), re.I)
    if not match:
        raise ValueError("What time should I use?")
    hour, minute, period = int(match[1]), int(match[2] or 0), match[3]
    if hour > 23 or minute > 59 or period and not 1 <= hour <= 12:
        raise ValueError("What time should I use?")
    if period:
        return [(hour % 12 + 12 * (period.lower() == "p"), minute)]
    if 1 <= hour < 12:
        return [(hour, minute), (hour + 12, minute)]
    return [(hour, minute)]


def requested_time(raw, day, at, base=None):
    options = clock_options(raw)
    if base and len(options) == 2:
        options = [pair for pair in options if (pair[0] >= 12) == (base.hour >= 12)]
    times = [datetime(day.year, day.month, day.day, h, m, tzinfo=IST) for h, m in options]
    return next((candidate for candidate in times if candidate > at), times[0])


def calendar_range(command, at):
    match = re.fullmatch(rf"(?:block|reserve|hold|book|schedule)(?: out)?(?: (?:my|the))?(?: calendar| time)?(?: ({DAY}))? (?:between|from) ({CLOCK})\s*(?:to|and|until|[-–])\s*({CLOCK})(?: ({DAY}))? for (.+)", command,re.I)
    if not match: return None
    raw_start, raw_end = match[2], match[3]
    meridiem = re.search(r'([ap])\.?m\.?$', raw_end.strip(),re.I)
    if not re.search(r'[ap]',raw_start,re.I) and meridiem:
        raw_start += ' ' + meridiem[1] + 'm'
    if len(clock_options(raw_start)) != 1 or len(clock_options(raw_end)) != 1:
        return clarify('Is that AM or PM, and which date should I block?')
    day = day_for(normalize(match[1] or match[4] or '') or None,at)
    start, end = requested_time(raw_start,day,at),requested_time(raw_end,day,at)
    if start <= at: return clarify('That time has passed today. Which date should I use?')
    if end <= start: return clarify('What end time and date should this block use?')
    return action('create','google_calendar',match[5].strip(),start.isoformat(),end=end.isoformat())


def calendar_add(command, at):
    explicit = r"\b(?:(?:in|on|to)\s+(?:my\s+|the\s+|google\s+)*calendar|(?:(?:an?|the)\s+)?(?:google\s+)?calendar\s+event)\b:?"
    if not re.match(r"^(?:add|create|put|schedule)\b", command, re.I) or not re.search(explicit, command, re.I):
        return None
    content = re.sub(r"^(?:add|create|put|schedule)\s+", "", command, flags=re.I)
    content = re.sub(explicit, "", content, flags=re.I)
    content = re.sub(r"^\s*(?:(?:an?|the)\s+)?(?:called|named|titled|for)\s+", "", content, flags=re.I)
    duration = re.search(r"\s+for\s+(\d{1,7})\s*(?:minutes?|mins?)\b", content, re.I)
    minutes = int(duration[1]) if duration else 30
    if minutes <= 0:
        return clarify("Give a positive Calendar duration.")
    if duration:
        content = content[:duration.start()] + content[duration.end():]
    content = content.strip()
    details = re.fullmatch(rf"(.+?)(?:\s+({DAY}))?\s+at\s+({CLOCK})(?:\s+({DAY}))?(?:\s+IST)?", content, re.I)
    if not details:
        return clarify("What title, date, and start time should the Calendar event have?")
    if len(clock_options(details[3])) != 1:
        return clarify('Is that AM or PM?')
    start = requested_time(details[3], day_for(normalize(details[2] or details[4] or "") or None, at), at)
    if start <= at:
        return clarify("That Calendar time has passed. What date and time should I use?")
    title = details[1].strip(" \"'")
    if not title or len(title) > 180:
        return clarify("What short title should the Calendar event have?")
    return action("create", "google_calendar", title[0].upper() + title[1:], start.isoformat(),
                  end=(start + timedelta(minutes=minutes)).isoformat())


def known_events(saved):
    agenda = saved.get("work_sync", {}).get("agenda") or {}
    events = {(e["calendar_id"], e["event_id"]): e for e in agenda.get("events", [])
              if e.get("calendar_id") and e.get("event_id")}
    for task_id, block in saved.get("task_bookings", {}).items():
        if not block.get("cancelled"):
            events[block["calendar_id"], block["event_id"]] = {**block, "task_id": task_id,
                                                               "kind": block.get("kind", "focus")}
    for entry in saved.get("calendar_adds", {}).values():
        block = entry.get("event")
        if block and block.get("confirmed_at", "") > (saved.get("work_sync", {}).get("agenda_checked_at") or ""):
            events[block["calendar_id"], block["event_id"]] = block
    for entry in saved.get("calendar_moves", {}).values():
        block = entry["event"]
        key = (block["calendar_id"], block["event_id"])
        existing = events.get(key)
        if not existing or parse_time(existing["start"]) in (parse_time(entry["from"]), parse_time(block["start"])):
            events[key] = {**block, "previous_start": entry["from"]}
    removed=saved.get('calendar_deletions',{})
    return [row for row in events.values() if not row.get('cancelled') and
            removed.get(row['event_id'],{}).get('calendar_id')!=row['calendar_id']]


def calendar_target(saved, name, at, day):
    selector = normalize(name)
    selector = re.sub(r"^(?:my|the|event|calendar event)\s+", "", selector)
    clock_match = re.search(rf"^({CLOCK})(?=\s|$)", selector)
    times = clock_options(clock_match[1]) if clock_match else []
    label = selector[clock_match.end():].strip() if clock_match else selector
    options = []
    for event in known_events(saved):
        if len(event["start"]) <= 10:
            continue
        start = parse_time(event["start"]).astimezone(IST)
        if parse_time(event["end"]) <= at or day and start.date() != day:
            continue
        if label and label not in {"focus block", "block", "event"} and label not in normalize(event["title"]):
            continue
        if label in {"focus block", "block"} and event.get("kind") != "focus":
            continue
        if times and (start.hour, start.minute) not in times:
            old = event.get("previous_start")
            if not old:
                continue
            old = parse_time(old).astimezone(IST)
            if (old.hour, old.minute) not in times:
                continue
        options.append(event)
    if len(options) != 1:
        raise ValueError("Which calendar event should I move? Give me its name and date.")
    return options[0]


def classify(saved, text, at):
    command = text.strip().strip(" .?!")
    command = re.sub(r"^(?:hey\s+)?jarvis[, ]+", "", command, flags=re.I)
    command = re.sub(r"^(?:please|could you|can you|would you)\s+", "", command, flags=re.I)
    command = re.sub(r"\s+please$", "", command, flags=re.I)
    lower = normalize(command)
    try:
        plan = re.fullmatch(r"(?:help me )?plan (?:my|the) day(?: today)?(?:[.,:;]\s*|\s+and\s+|\s+for\s+today\s+)(.+)|(?:help me )?plan (?:my|the) day(?: today)?|plan today", command, re.I | re.S)
        if plan:
            return action("refresh_plan", "planner", when=at.date().isoformat(), direction=plan[1] or "")
        adjustment = re.fullmatch(r"(?:for this plan|for today's plan|just for this plan)[,:]\s*(.+)", command, re.I | re.S)
        if adjustment:
            return action("adjust_plan", "planner", when=at.date().isoformat(), direction=adjustment[1])
        reminder = re.fullmatch(r"(?:remind me to|(?:add|set|create) (?:a )?reminder (?:for me )?to) (.+)", command, re.I)
        if reminder:
            details = re.fullmatch(rf"(.+?)(?:\s+({DAY}))?\s+at\s+({CLOCK})(?:\s+({DAY}))?(?:\s+IST)?", reminder[1], re.I)
            if not details:
                return clarify("What date and time should the reminder use?")
            item = details[1].strip()
            day = normalize(details[2] or details[4] or "") or None
            when = requested_time(details[3], day_for(day, at), at)
            if not day and when <= at:
                when += timedelta(days=1)
            if when <= at:
                return clarify("That time has passed. What date and time should the reminder use?")
            return action("remind", "google_calendar", item[0].upper() + item[1:], when.isoformat())
        if re.match(r"(?:add|set|create|schedule) (?:a )?reminder\b|remind me\b", lower):
            return clarify("What should I remind you to do, and when?")
        creation = calendar_range(command, at) or calendar_add(command, at)
        if creation:
            return creation
        if lower in {"undo", "undo completion", "undo last completion"} and saved.get("today_undo"):
            undo=saved["today_undo"]
            return action("undo","tasks",undo["task_id"],task={"action":"undo","task_id":undo["task_id"],"at":undo["at"]})
        project = project_command(command)
        if project:
            return action(project[0], "projects", project[1]["project"], details=project[1])

        cancellation = re.fullmatch(r'(?:cancel|remove|delete) (?:the |my )?(?:calendar (?:event|block)|event) (.+)',command,re.I)
        if cancellation:
            event = calendar_target(saved,cancellation[1],at,None)
            return action('cancel','google_calendar',event['title'],event['start'],event=event)

        timed_move = re.fullmatch(rf"(?:move|reschedule|push) (.+?) (?:to|until) (?:(?:({DAY})\s+)?(?:at\s+)?)({CLOCK})(?:\s+({DAY}))?(?:\s+IST)?", lower)
        date_move = re.fullmatch(rf"(?:move|reschedule|push) (.+?) (?:to|until) ({DAY})", lower)
        if timed_move or date_move:
            target = (timed_move or date_move)[1].strip()
            if target in PRONOUNS:
                reference=saved.get('task_reference',{})
                referenced=saved.get('tasks',{}).get(reference.get('task_id'))
                if not referenced or not reference.get('at') or (at-parse_time(reference['at'])).total_seconds()>1800:
                    return clarify("Which task or calendar event should I move?")
                target=referenced['title']
            looks_like_event = re.search(r"\b(?:focus block|calendar event|meeting|event)\b|^my \d", target)
            ident = None
            if not looks_like_event:
                try:
                    ident = resolve_task(saved, target.removeprefix("task "), at, "reschedule")
                except ValueError:
                    if target.startswith("task "):
                        raise
            if timed_move and not ident:
                day = normalize(timed_move[2] or timed_move[4] or "") or None
                event = calendar_target(saved, target, at, None)
                old = parse_time(event["start"]).astimezone(IST)
                new = requested_time(timed_move[3], day_for(day, at) if day else old.date(), at, old)
                return action("move", "google_calendar", target, new.isoformat(), event=event)
            if not ident:
                event = calendar_target(saved, target, at, None)
                start = parse_time(event["start"]).astimezone(IST)
                day = day_for(date_move[2], at)
                return action("move", "google_calendar", target, datetime.combine(day, start.timetz()).isoformat(), event=event)
            if timed_move and len(clock_options(timed_move[3]))>1 and not saved.get('task_bookings',{}).get(ident):
                return clarify('Is that AM or PM, and which date should I use?')
            if date_move:
                when = day_for(date_move[2], at).isoformat()
            else:
                day = timed_move[2] or timed_move[4]
                linked = saved.get("task_bookings", {}).get(ident)
                old = parse_time(linked["start"]).astimezone(IST) if linked and not linked.get("cancelled") else None
                when = requested_time(timed_move[3], day_for(day, at) if day or not old else old.date(), at, old).isoformat()
            if ident in saved.get("task_bookings", {}) and not saved["task_bookings"][ident].get("cancelled"):
                event = {**saved["task_bookings"][ident], "task_id": ident, "kind": "focus"}
                if len(when) == 10:
                    when += "T" + parse_time(event["start"]).astimezone(IST).strftime("%H:%M:%S%z")
                return action("move", "google_calendar", target, when, event=event)
            return action("reschedule", "tasks", ident, when, task={"action": "reschedule", "task_id": ident, "when": when})

        edit = re.fullmatch(r"(?:rename|edit) (?:(?:the|my) )?(?:task )?(.+?) (?:to|as) (.+)", command, re.I)
        delete = re.fullmatch(r"(?:delete|remove|drop) (?:(?:the|my) )?(?:task )?(.+)", command, re.I)
        if edit or delete:
            target = (edit or delete)[1]
            if normalize(target) in PRONOUNS:
                reference=saved.get('task_reference',{})
                referenced=saved.get('tasks',{}).get(reference.get('task_id'))
                if not referenced or not reference.get('at') or (at-parse_time(reference['at'])).total_seconds()>1800:
                    return clarify("Which task should I change?")
                target=referenced['title']
            ident = resolve_task(saved, target, at, "edit")
            op = "edit" if edit else "delete"
            return action(op, "tasks", ident, task={"action": op, "task_id": ident, **({"title": edit[2]} if edit else {})})

        booking = calendar_intent(command)
        if booking:
            when = (day_for(booking["day"], at).isoformat() if booking.get("day") else None)
            if when and booking.get("time"):
                when = when + 'T' + booking["time"] + '+05:30'
            return action(booking["action"], "google_calendar", booking["target"], when, booking=booking)

        if re.search(r"\b(?:what (?:should|can) i (?:work on|do|tackle|plan)|plan my (?:day|afternoon|morning|tomorrow)|"
                     r"help me plan|recommend (?:a |my )?(?:task|plan|work|focus block)|how should i (?:use|spend))\b", lower):
            when = day_for("tomorrow" if "tomorrow" in lower else "today", at).isoformat()
            return action("plan", "planner", when=when, afternoon="afternoon" in lower,
                          morning="morning" in lower, gmail=bool(re.search(r"\b(gmail|e-?mails?|inbox)\b", lower)))
        if re.search(r"\b(?:what(?:'s| is) on my calendar|(?:show|check) (?:my |the )?(?:calendar|agenda)|"
                     r"what meetings|am i free|when am i free)\b", lower):
            return action("read", "google_calendar", when=day_for("tomorrow" if "tomorrow" in lower else "today", at).isoformat())

        # Preserve an explicit target system when the local grammar did not fit.
        # The generic Add parser must never save a Calendar instruction as a task.
        if explicit_calendar_request(command):
            return {**clarify('What title, date, and time should I use in Google Calendar?'), 'unrecognized': True}
        if re.match(r'(?:add|create|rename|edit)\b', lower) and re.search(r'\bproject\b', lower):
            return {**clarify('Which project and change do you mean?'), 'unrecognized': True}
        task = parse_queue_command(saved, command, at)
        if task:
            op = task["action"]
            when = task.get("until") or (day_for(task["bucket"], at).isoformat() if task.get("bucket") in ("today", "tomorrow") else None)
            return action(op, "tasks", task.get("task_id") or task.get("target") or task.get("title"), when, task=task)
    except (ValueError, TypeError) as exc:
        return clarify(str(exc))
    return {**clarify("What should I change or plan? Include a task name or calendar event if you have one."), "unrecognized":True}


def interpreted_route(saved, answer, at, request=''):
    """Validate model fields against local targets, never execute generated prose."""
    if answer.get('question') or answer.get('operation') == 'clarify':
        return clarify(answer.get('question') or 'Which item and action do you mean?')
    operation, system, item = answer.get('operation'), answer.get('system'), str(answer.get('item') or '').strip()
    if explicit_calendar_request(request) and system != 'google_calendar':
        return clarify('What title, date, and time should I use in Google Calendar?')
    if system == 'tasks' and operation in {'delete','complete','edit','reschedule'}:
        ident=resolve_task(saved,item,at,'edit')
        task={'action':operation,'task_id':ident}
        if operation=='edit':
            if not answer.get('new_title'): return clarify('What should the new task title be?')
            task['title']=answer['new_title']
        if operation=='reschedule':
            if not answer.get('when'): return clarify('What date or time should the task move to?')
            task['when']=answer['when']
        return action(operation,'tasks',ident,answer.get('when') or None,task=task)
    if system == 'projects' and operation in {'create','create_project','add'} and item:
        return action('create_project','projects',item,details={'project':item})
    if system == 'tasks' and operation == 'add' and item:
        return classify(saved,'Add '+item,at)
    canonical=str(answer.get('canonical_command') or '')
    if not canonical: return clarify('What exact item and date/time should I use?')
    result=classify(saved,canonical,at)
    if explicit_calendar_request(request) and result['system'] != 'google_calendar':
        return clarify('What title, date, and time should I use in Google Calendar?')
    if result.get('unrecognized'): return clarify('What exact item and action should I use?')
    return result
