"""Audit Calendar writes against the requested action and connector read-back."""
import json
import re
from booking import CREATE, MARKER, READS, calendar_evidence, matches_booking, receipt, same_slot, has_guests
from planning import was_read
from verify_results import parse_time, payload

UPDATE = "google_calendar.update_event"
DELETE = 'google_calendar.delete_event'


def attest_cancel(trace, request):
    if any(call['tool'] not in READS | {DELETE} for call in trace):
        raise ValueError('Calendar returned an unexpected operation. Removal was not verified.')
    writes=[i for i,call in enumerate(trace) if call['tool']==DELETE]
    if len(writes)>1:raise ValueError('Multiple removal attempts were returned. Check this event in Calendar.')
    def exact(call):
        return call.get('arguments',{}).get('event_id')==request['event_id'] and call.get('arguments',{}).get('calendar_id')==request['calendar_id']
    def absent(call):
        if call['tool']!='google_calendar.read_event' or not exact(call):return False
        data=payload(call)
        if data.get('status')=='cancelled':return data.get('id') in (None,request['event_id'])
        # A phrase inside an existing event's title/description is not absence evidence.
        result=call.get('result') or {}
        failed=bool(call.get('error') or call.get('status')=='failed' or result.get('isError') or result.get('is_error'))
        if data.get('id') or not failed:return False
        error=json.dumps(call.get('error') or result)
        if re.search(r'permission|forbidden|denied|unauthori[sz]ed|authentication',error,re.I):return False
        return bool(re.search(r'\b404\b|not.found|does not exist',error,re.I))
    if not writes and any(absent(call) for call in trace):return True
    if not writes:raise ValueError('Google Calendar did not verify removal. The task is still saved.')
    index=writes[0]
    before=next((payload(call) for call in trace[:index] if read_for(call,request)),None)
    if not before or not before.get('organizer',{}).get('is_self') or has_guests(before) or before.get('recurrence') or before.get('recurring_event_id'):
        raise ValueError('Only your own non-recurring event without guests can be removed here.')
    if not same_slot(before.get('start'),before.get('end'),{'start':request['original_start'],'end':request['original_end']}):
        raise ValueError('The event changed. Review its latest time before removing it.')
    write=trace[index]
    if not exact(write) or not was_read(write) or write.get('arguments',{}).get('notify') is True:
        raise ValueError('Google Calendar did not confirm removal. The task is still saved.')
    if not any(absent(call) for call in trace[index+1:]):
        raise ValueError('Removal was requested, but Google read-back did not yet verify that this event is gone. Retry checks the same event ID.')
    return True


def read_for(call, request):
    args = call.get("arguments", {})
    return (call["tool"] == "google_calendar.read_event" and was_read(call)
            and args.get("event_id") == request["event_id"]
            and args.get("calendar_id") == request["calendar_id"]
            and payload(call).get("id") == request["event_id"]
            and payload(call).get("status") != "cancelled")


def matches_event(data, request):
    return same_slot(data.get("start"), data.get("end"), request)


def covered_destination(trace, request):
    _, calendar = calendar_evidence(trace)
    if not calendar:
        return False
    start, end = parse_time(request["start"]), parse_time(request["end"])
    original_start, original_end = parse_time(request["original_start"]), parse_time(request["original_end"])
    covered = set()
    for row in calendar["windows"]:
        if row["errors"] or parse_time(row["start"]) > start or parse_time(row["end"]) < end:
            continue
        if any(parse_time(b["start"]) < end and start < parse_time(b["end"])
               and not (row["id"] == request["calendar_id"]
                        and (parse_time(b["start"]), parse_time(b["end"])) == (original_start, original_end))
               for b in row["busy"]):
            continue
        covered.add(row["id"])
    return set(calendar["ids"]) <= covered


def attest_move(trace, request):
    if any(call["tool"] not in READS | {UPDATE} for call in trace):
        raise ValueError("Google Calendar returned an unexpected operation. Check the event before retrying.")
    updates = [i for i, record in enumerate(trace) if record["tool"] == UPDATE]
    if len(updates) > 1:
        raise ValueError("Google Calendar returned multiple write attempts. Check the event before retrying.")
    index = updates[0] if updates else len(trace)
    before = next((payload(record) for record in trace[:index] if read_for(record, request)), None)
    if before and not updates and matches_event(before, request):
        return event_payload(before, request), False
    if not before:
        raise ValueError("Google Calendar didn't return that event. Verify the event name and try again.")
    if not (before.get("organizer", {}).get("is_self") is True and not has_guests(before)
            and not before.get("recurrence") and not before.get("recurring_event_id")):
        raise ValueError("That event has guests, repeats, or belongs to another organizer. Open it in Calendar to review the change.")
    if not same_slot(before.get("start"), before.get("end"), {"start": request["original_start"], "end": request["original_end"]}):
        raise ValueError("That event changed in Google Calendar. Check its latest time before moving it.")
    if not covered_destination(trace[:index], request):
        raise ValueError("The new time is busy or Google couldn't verify availability. I haven't confirmed a move.")
    if updates:
        record = trace[index]
        args = record["arguments"]
        allowed = {"calendar_id", "event_id", "start_time", "end_time", "timezone_str", "notify", "update_scope"}
        if (set(args) <= allowed and args.get("event_id") == request["event_id"] and args.get("calendar_id") == request["calendar_id"]
                and args.get("notify") is False and args.get("update_scope") == "this_instance"
                and same_slot(args.get("start_time"), args.get("end_time"), request) and was_read(record)):
            verified = next((payload(call) for call in trace[index + 1:] if read_for(call, request)
                             and matches_event(payload(call), request)), None)
            if verified and verified.get("summary") == before.get("summary") and verified.get("visibility") == before.get("visibility"):
                return event_payload(verified, request), True
    raise ValueError("Google Calendar hasn't confirmed the move. Retrying will check the same event before any write.")


def event_payload(event, request):
    return {"event_id": event["id"], "calendar_id": request["calendar_id"], "title": event["summary"],
            "start": request["start"], "end": request["end"], "url": event.get("url"), "visibility": event.get("visibility")}


def attest_reminder(trace, request, recovering):
    if any(call["tool"] not in READS | (set() if recovering else {CREATE}) for call in trace):
        return None
    writes = [i for i, call in enumerate(trace) if call["tool"] == CREATE]
    primary, _ = calendar_evidence(trace[:writes[0]] if writes else trace)
    if not primary or not recovering and len(writes) != 1:
        return None
    if writes:
        write = trace[writes[0]]
        args = write["arguments"]
        if not (was_read(write) and args.get("calendar_id") in (primary, "primary")
                and args.get("notify") is False and args.get("attendees") == []
                and args.get("description") == MARKER + request["id"]):
            return None
        event_id = payload(write).get("id")
        if not event_id:
            return None
        trace = trace[writes[0] + 1:]
    else:
        event_id = None
    events = {payload(call)["id"]: payload(call) for call in trace
              if call["tool"] == "google_calendar.read_event" and was_read(call)
              and call["arguments"].get("calendar_id") in (primary, "primary")
              and (event_id is None or call["arguments"].get("event_id") == event_id)
              and matches_booking(payload(call), request)}
    if len(events) != 1:
        return None
    event = next(iter(events.values()))
    reminders = event.get("reminders") or {}
    alert = any(item.get("method") == "popup" and item.get("minutes") == 0 for item in reminders.get("overrides") or [])
    return {**receipt(event, request, primary), "kind": "reminder", "alert_verified": alert}


def attest_rename(trace, request, before):
    """Title-only write, exact ID readback, all other returned fields preserved."""
    allowed = READS | {UPDATE}
    if any(c['tool'] not in allowed for c in trace):raise ValueError('Unexpected Calendar operation during rename.')
    writes=[(i,c) for i,c in enumerate(trace) if c['tool']==UPDATE]
    if len(writes)!=1:raise ValueError('Calendar rename requires exactly one title-only update.')
    index,write=writes[0];args=write.get('arguments',{})
    permitted={'calendar_id','event_id','title','notify','update_scope'}
    if set(args)-permitted or args.get('event_id')!=request['event_id'] or args.get('calendar_id')!=request['calendar_id'] or args.get('title')!=request['title'] or args.get('notify')!=request['notify'] or args.get('update_scope')!='this_instance' or not was_read(write):
        raise ValueError('Calendar did not execute the exact title-only update.')
    after=next((payload(c) for c in trace[index+1:] if read_for(c,request)),None)
    if not after or after.get('summary')!=request['title']:raise ValueError('Calendar title update is not verified by exact-ID readback.')
    ignored={'summary','url','display_url','display_title','updated','etag','sequence'}
    keys=set(before)-ignored
    if any(before.get(k)!=after.get(k) for k in keys):raise ValueError('The title changed but other Calendar fields differ. No full success is claimed; inspect the saved evidence before retrying.')
    return after
