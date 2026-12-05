"""Schedule a task using verified evidence from the existing Calendar connector."""
from datetime import datetime, time, timedelta
import re

from planning import IST, free_windows, normalize, was_read
from verify_results import payload, parse_time
from workday import resolve_task

MARKER = "Jarvis booking reference: "
READS = {"google_calendar." + tool for tool in (
    "list_calendars", "get_availability", "search_events", "search", "read_event")}
CREATE = "google_calendar.create_event"


def day_label(day):
    return day.strftime("%A, %d %B %Y")


def slot_label(start, end):
    return f"{day_label(start.date())}, {start:%H:%M}–{end:%H:%M} IST"


def calendar_intent(text):
    command = normalize(text).strip(" .?!")
    command = re.sub(r"^(?:hey )?jarvis[, ]+|^please ", "", command)
    find = re.fullmatch(r"(?:find(?: me)?|suggest) (\d{1,7}) (?:minutes?|mins?)(?: for (.+?))?(?: (today|tomorrow))?", command)
    if find:
        count = int(find[1])
        if count <= 0:
            raise ValueError("Choose a positive duration.")
        return {"action": "find", "minutes": count, "target": find[2] or "it", "day": find[3]}
    book = re.fullmatch(r"book (?:time for )?(.+?) (today|tomorrow) at (\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?: ist)?", command)
    if book:
        hour, minute, period = int(book[3]), int(book[4] or 0), (book[5] or "").replace(".", "")
        if (period and not 1 <= hour <= 12) or hour > 23 or minute > 59:
            raise ValueError("Give a valid time, such as 2:30 pm IST.")
        if period:
            hour = hour % 12 + (12 if period == "pm" else 0)
        return {"action": "book", "target": book[1], "day": book[2], "time": time(hour, minute).isoformat()}
    if command == "book it":
        return {"action": "book", "target": "it"}
    if re.match(r"book\b", command):
        raise ValueError("Say which task and time, for example “Book it tomorrow at 2:30 pm.”")
    return None


def booking_task(saved, target, at):
    recent = saved.get("task_reference", {}).get("task_id")
    task_id = recent if target in ("it", "this", "that") and recent else resolve_task(saved, target, at, "book")
    task = saved.get("tasks", {}).get(task_id)
    if not task or task["status"] != "pending":
        raise ValueError("Choose an open task to schedule.")
    return task


def propose(saved, task, minutes, requested_day, at, calendar):
    for shift in (1,) if requested_day == "tomorrow" else (0,) if requested_day == "today" else (0, 1):
        day = at.date() + timedelta(days=shift)
        for start, end in free_windows(calendar, day, at) or []:
            finish = start + timedelta(minutes=minutes)
            if finish <= end:
                return {"task_id": task["id"], "start": start.isoformat(), "end": finish.isoformat(), "minutes": minutes}
    raise ValueError("I couldn't verify a free block of that length. Your task is still saved.")


def exact_slot(intent, saved, task, at):
    proposal = saved.get("task_slots", {}).get(task["id"], {})
    minutes = proposal.get("minutes", task["minutes"])
    if intent.get("day"):
        day = at.date() + timedelta(days=int(intent["day"] == "tomorrow"))
        clock = time.fromisoformat(intent["time"]) if isinstance(intent["time"], str) else intent["time"]
        start = datetime.combine(day, clock, IST)
        end = start + timedelta(minutes=minutes)
    elif proposal:
        start, end = parse_time(proposal["start"]), parse_time(proposal["end"])
    else:
        raise ValueError("Give a time or ask for a suggested slot first.")
    return start, end


def same_slot(start, end, requested):
    try:
        return (parse_time(start) == parse_time(requested["start"])
                and parse_time(end) == parse_time(requested["end"]))
    except (AttributeError, TypeError, ValueError):
        return False


def calendar_evidence(trace):
    listings = [payload(call) for call in trace if call["tool"] == "google_calendar.list_calendars" and was_read(call)]
    ids = {row["id"] for page in listings for row in page.get("calendars", [])}
    primary = next((row["id"] for page in listings for row in page.get("calendars", [])
                    if row.get("primary") and row.get("access_role") in (None, "owner")), None)
    if not primary or not listings or listings[-1].get("next_page_token"):
        return None, None
    windows = []
    for call in trace:
        if call["tool"] != "google_calendar.get_availability" or not was_read(call):
            continue
        for row in payload(call).get("calendars", []):
            ident = row.get("calendar_id")
            windows.append({"id": primary if ident == "primary" else ident, "start": call["arguments"]["time_min"],
                            "end": call["arguments"]["time_max"], "busy": row.get("busy") or [], "errors": row.get("errors") or []})
    return primary, {"ids": sorted(ids), "windows": windows}


def has_guests(event):
    """Google may include the owner as a self attendee on a private event.

    Only Google's explicit is_self flag exempts a participant; unknown attendees
    remain guests. Never infer identity from display names or email text.
    """
    return any(attendee.get('is_self') is not True for attendee in event.get('attendees') or [])


def matches_booking(event, request):
    return bool(event.get("id") and event.get("status") != "cancelled" and event.get("summary") == request["title"]
                and event.get("visibility") == "private" and not has_guests(event) and not event.get("recurrence")
                and not event.get("recurring_event_id") and not event.get("hangout_link")
                and event.get("organizer", {}).get("is_self") is True
                and MARKER + request["id"] == event.get("description")
                and same_slot(event.get("start"), event.get("end"), request))


def check_booking(trace, request, *, recovery=False):
    """A booking receipt is based on the connector output and a matching read-back."""
    if any(call["tool"] not in READS | (set() if recovery else {CREATE}) for call in trace):
        return None, "Calendar returned an unexpected operation. Check Google Calendar before trying again.", True
    creates = [(i, call) for i, call in enumerate(trace) if call["tool"] == CREATE]
    primary, calendar = calendar_evidence(trace[:creates[0][0]] if creates else trace)
    if recovery:
        matches = [payload(call) for call in trace if call["tool"] == "google_calendar.read_event" and was_read(call)
                   and matches_booking(payload(call), request)]
        if len({event["id"] for event in matches}) == 1 and primary:
            return receipt(matches[-1], request, primary), "", False
        return None, "Google Calendar hasn't confirmed this booking. Check the requested time before trying again.", True
    if len(creates) > 1:
        return None, "Google Calendar returned multiple write attempts. Check the requested time.", True
    if creates:
        index, create = creates[0]
        args = create["arguments"]
        event = payload(create)
        start, end = parse_time(request["start"]), parse_time(request["end"])
        covered = {row["id"] for row in (calendar or {}).get("windows", []) if not row["errors"]
                   and parse_time(row["start"]) <= start and parse_time(row["end"]) >= end
                   and not any(parse_time(b["start"]) < end and start < parse_time(b["end"]) for b in row["busy"])}
        permitted = (primary and set(calendar["ids"]) <= covered and args.get("calendar_id") in (primary, "primary")
                     and args.get("title") == request["title"] and args.get("visibility") == "private"
                     and args.get("attendees") == [] and not args.get("notify") and not args.get("add_google_meet")
                     and not args.get("recurrence") and args.get("description") == MARKER + request["id"]
                     and same_slot(args.get("start_time"), args.get("end_time"), request))
        if permitted and was_read(create) and matches_booking(event, request):
            read = next((payload(call) for call in trace[index + 1:]
                         if call["tool"] == "google_calendar.read_event" and was_read(call)
                         and call["arguments"].get("calendar_id") in (primary, "primary")
                         and call["arguments"].get("event_id") == event["id"]
                         and payload(call).get("id") == event["id"]
                         and matches_booking(payload(call), request)), None)
            if read:
                return receipt(read, request, primary), "", False
        detail = str(create.get("error") or (create.get("result") or {}).get("content", ""))[:1200]
        if "approval" in detail.lower() and any(word in detail.lower() for word in ("deny", "denied", "never", "rejected", "requires")):
            return None, "Calendar booking was blocked by automatic approval review. Your task is saved.", False
        return None, "Google Calendar did not confirm the event and read-back. Your task is saved.", True
    if calendar and any(parse_time(b["start"]) < parse_time(request["end"]) and parse_time(request["start"]) < parse_time(b["end"])
                        for window in calendar["windows"] if not window["errors"] for b in window["busy"]):
        return None, "That time is busy in Google Calendar. Your task is saved.", False
    return None, "Google Calendar could not verify availability or authorize the write. Your task is saved.", False


def receipt(event, request, primary):
    return {"event_id": event["id"], "calendar_id": primary, "title": event["summary"],
            "start": request["start"], "end": request["end"], "url": event.get("url"),
            "booking_id": request["id"], "visibility": event.get("visibility")}
