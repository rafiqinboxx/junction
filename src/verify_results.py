#!/usr/bin/env python3
"""Verify actual Codex connector traces; do not trust model success claims."""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys


def calls(directory):
    completed = []
    for line in (directory / "events.jsonl").read_text().splitlines():
        event = json.loads(line)
        item = event.get("item", {})
        if event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call":
            completed.append(item)
    return completed


def payload(call):
    result = call.get("result") or {}
    return result.get("structured_content", result.get("structuredContent", {})) or {}


def parse_time(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def verify(workflow, mutation):
    checks = {}
    errors = []
    read_calls, write_calls = calls(workflow), calls(mutation)
    all_calls = read_calls + write_calls
    config = json.loads((Path(__file__).resolve().parents[1] / "config/connectors.json").read_text())
    gmail_allowed = set(config["gmail"]["read_tools"])
    checks["gmail_only_read_tools"] = all(
        c["tool"].split(".", 1)[1] in gmail_allowed
        for c in all_calls if c["tool"].startswith("gmail."))
    read_allowed = {"gmail." + t for t in config["gmail"]["read_tools"]}
    read_allowed |= {"google_calendar." + t for t in config["google_calendar"]["read_tools"]}
    checks["workflow_only_allowed_read_tools"] = all(c["tool"] in read_allowed for c in read_calls)
    checks["all_connector_calls_succeeded"] = all(
        c.get("status") == "completed" and not c.get("error")
        and not (c.get("result") or {}).get("isError", False) for c in all_calls)
    checks["gmail_search_returned_real_messages"] = any(
        c["tool"] == "gmail.search_emails" and payload(c).get("emails") for c in read_calls)
    checks["gmail_message_read_completed"] = any(
        c["tool"] in ("gmail.read_email", "gmail.batch_read_email", "gmail.read_email_thread", "gmail.batch_read_email_threads")
        and payload(c) for c in read_calls)
    availability = [c for c in read_calls if c["tool"] == "google_calendar.get_availability"]
    checks["calendar_freebusy_returned_without_errors"] = bool(availability) and all(
        payload(c).get("calendars") and all(not cal.get("errors") for cal in payload(c)["calendars"])
        for c in availability)
    updates = [c for c in write_calls if c["tool"] == "google_calendar.update_event"]
    creates = [c for c in write_calls if c["tool"] == "google_calendar.create_event"]
    checks["one_calendar_update"] = len(updates) == 1
    checks["at_most_one_test_event_created"] = len(creates) <= 1
    checks["no_other_mutation_tools"] = all(
        c["tool"].startswith("google_calendar.") and c["tool"].split(".")[1]
        in set(config["google_calendar"]["read_tools"] + config["google_calendar"]["test_write_tools"])
        for c in write_calls)
    event_id, before, after = None, None, None
    if len(updates) == 1:
        update = updates[0]
        event_id = update["arguments"]["event_id"]
        index = write_calls.index(update)
        reads_before = [c for c in write_calls[:index] if c["tool"] == "google_calendar.read_event"
                        and c["arguments"].get("event_id") == event_id]
        reads_after = [c for c in write_calls[index + 1:] if c["tool"] == "google_calendar.read_event"
                       and c["arguments"].get("event_id") == event_id]
        before = payload(reads_before[-1]) if reads_before else None
        after = payload(reads_after[-1]) if reads_after else None
        args = update["arguments"]
        checks["independent_read_before_and_after"] = bool(before and after)
        checks["same_id_and_exact_test_title"] = bool(before and after and
            before.get("id") == after.get("id") == event_id and
            before.get("summary") == after.get("summary") == "Jarvis Test")
        checks["destination_matches_requested_boundaries"] = bool(after and all(
            parse_time(after[k]) == parse_time(args[k + "_time"]) for k in ("start", "end")))
        checks["moved_and_duration_preserved_15_minutes"] = bool(before and after and
            before["start"] != after["start"] and
            parse_time(before["end"]) - parse_time(before["start"]) == dt.timedelta(minutes=15) and
            parse_time(after["end"]) - parse_time(after["start"]) == dt.timedelta(minutes=15))
        checks["private_self_only_nonrecurring"] = bool(before and after and all(
            e.get("visibility") == "private" and not e.get("attendees") and
            not e.get("recurrence") and not e.get("recurring_event_id") and
            e.get("organizer", {}).get("is_self") is True for e in (before, after)))
        checks["calendar_notifications_disabled"] = args.get("notify") is False and all(
            c["arguments"].get("notify") is False for c in creates)
    try:
        response = json.loads((workflow / "response.txt").read_text())
        rec = response["recommendation"]
        start, end = parse_time(rec["start"]), parse_time(rec["end"])
        checks["recommendation_has_message_evidence"] = bool(rec.get("supporting_message_id"))
        def ids_in(value):
            if isinstance(value, dict):
                return ([value["id"]] if isinstance(value.get("id"), str) else []) + [
                    ident for child in value.values() for ident in ids_in(child)]
            if isinstance(value, list):
                return [ident for child in value for ident in ids_in(child)]
            return []
        read_ids = [ident for c in read_calls if c["tool"] in ("gmail.read_email", "gmail.batch_read_email")
                    for ident in ids_in(payload(c))]
        checks["recommendation_message_was_actually_read"] = rec.get("supporting_message_id") in read_ids
        checks["recommendation_45_minutes"] = end - start == dt.timedelta(minutes=45)
        covered = []
        for c in availability:
            a = c["arguments"]
            if parse_time(a["time_min"]) <= start and end <= parse_time(a["time_max"]):
                covered.extend(payload(c).get("calendars", []))
        checks["recommendation_inside_checked_free_window"] = bool(covered) and all(
            not cal.get("errors") and all(not (start < parse_time(b["end"]) and parse_time(b["start"]) < end)
                                          for b in cal.get("busy", [])) for cal in covered)
        checks["recommendation_does_not_overlap_final_test_event"] = bool(after and not
            (start < parse_time(after["end"]) and parse_time(after["start"]) < end))
    except (ValueError, KeyError, TypeError) as exc:
        errors.append("Invalid workflow recommendation: " + str(exc))
    return {"passed": all(checks.values()) and not errors, "checks": checks,
            "errors": errors, "workflow_dir": str(workflow.resolve()),
            "calendar_test_dir": str(mutation.resolve()), "event_id": event_id,
            "before": {k: before[k] for k in ("start", "end")} if before else None,
            "after": {k: after[k] for k in ("start", "end")} if after else None,
            "gmail_oauth_scope_restriction": "not exposed by native connector; not verified"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", type=Path)
    parser.add_argument("calendar_test", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = verify(args.workflow, args.calendar_test)
    serialized = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(serialized)
    print(serialized, end="")
    sys.exit(0 if report["passed"] else 1)
