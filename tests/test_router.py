"""Regression coverage for local routing, receipt validation and safe retries."""
import unittest
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from router import classify
from calendar_actions import attest_move, attest_reminder
from booking import MARKER
from planning import IST

AT = datetime(2026, 11, 26, 11, 30, tzinfo=IST)


def call(tool, arguments, data):
    return {"tool": "google_calendar." + tool, "status": "completed",
            "arguments": arguments, "result": {"structured_content": data}}


class RouterTests(unittest.TestCase):
    def test_required_phrasings_are_structured(self):
        event = {"event_id": "event-1", "calendar_id": "primary", "title": "Focus: research", "kind": "focus",
                 "start": "2026-11-27T14:30:00+05:30", "end": "2026-11-27T15:00:00+05:30"}
        saved = {"work_sync": {"agenda": {"events": [event]}}}
        cases = [
            ("Add watch research for tomorrow.", "add", "tasks", "Watch research", "2026-11-27"),
            ("Move my 2:30 focus block to 4.", "move", "google_calendar", "my 2:30 focus block", "2026-11-27T16:00:00+05:30"),
            ("Can you add a reminder for me to send a message to Lakshna at 10 am?", "remind", "google_calendar",
             "Send a message to Lakshna", "2026-11-27T10:00:00+05:30"),
            ("My afternoon opened up. What should I work on?", "plan", "planner", None, "2026-11-26"),
            ("Move it to 4", "clarify", "none", None, None),
            ("Could you set a reminder?", "clarify", "none", None, None),
        ]
        for text, *expected in cases:
            with self.subTest(text=text):
                route = classify(saved, text, AT)
                self.assertEqual([route[key] for key in ("operation", "system", "item", "when")], expected)

    def test_calendar_move_only_confirms_after_read_and_is_safe_to_repeat(self):
        old = "2026-11-27T14:30:00+05:30"
        start, end = "2026-11-27T16:00:00+05:30", "2026-11-27T16:30:00+05:30"
        ids = {"event_id": "event-1", "calendar_id": "primary"}
        before = {"id": "event-1", "summary": "Focus: research", "organizer": {"is_self": True},
                  "start": old, "end": "2026-11-27T15:00:00+05:30"}
        after = {**before, "start": start, "end": end}
        request = {**ids, "start": start, "end": end, "original_start": old, "original_end": before["end"]}
        trace = [call("read_event", ids, before),
                 call("list_calendars", {}, {"calendars": [{"id": "primary", "primary": True, "access_role": "owner"}]}),
                 call("get_availability", {"time_min": start, "time_max": end},
                      {"calendars": [{"calendar_id": "primary", "busy": [], "errors": []}]}),
                 call("update_event", {**ids, "start_time": start, "end_time": end,
                                       "notify": False, "update_scope": "this_instance"}, after)]
        with self.assertRaises(ValueError):
            attest_move(trace, request)
        verified, moved = attest_move(trace + [call("read_event", ids, after)], request)
        self.assertTrue(moved)
        self.assertEqual(verified["start"], start)
        self.assertFalse(attest_move([call("read_event", ids, after)], request)[1])

    def test_reminder_requires_verified_popup_before_claiming_an_alert(self):
        start, end = "2026-11-27T10:00:00+05:30", "2026-11-27T10:05:00+05:30"
        request = {"id": "marker", "title": "Reminder: Send message", "start": start, "end": end}
        event = {"id": "event-1", "summary": request["title"], "start": start, "end": end, "visibility": "private",
                 "description": MARKER + request["id"], "organizer": {"is_self": True}}
        calls = [call("list_calendars", {}, {"calendars": [{"id": "primary", "primary": True}]}),
                 call("create_event", {"calendar_id": "primary", "attendees": [], "notify": False,
                                      "description": event["description"]}, event)]
        read = {"calendar_id": "primary", "event_id": event["id"]}
        self.assertIsNone(attest_reminder(calls, request, False))
        self.assertFalse(attest_reminder(calls + [call("read_event", read, event)], request, False)["alert_verified"])
        event["reminders"] = {"use_default": False, "overrides": [{"method": "popup", "minutes": 0}]}
        self.assertTrue(attest_reminder(calls + [call("read_event", read, event)], request, False)["alert_verified"])
