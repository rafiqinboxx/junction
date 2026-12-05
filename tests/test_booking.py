"""Regression checks for live-write receipts and local task lifecycle."""
import json
import unittest
from datetime import datetime, timedelta
from test_planning import AT
from booking import MARKER, booking_task, calendar_intent, check_booking, exact_slot
from dashboard import calendar_update
from workday import change_task, queue_command, workday_view


def call(name, arguments, body):
    return {"tool": f"google_calendar.{name}", "status": "completed", "arguments": arguments,
            "result": {"structured_content": body}}


class BookingTests(unittest.TestCase):
    def test_receipt_matches_single_google_write_and_independent_read(self):
        request = {"id": "reference", "title": "Focus: Start watch search",
                   "start": "2026-11-26T14:30:00+05:30", "end": "2026-11-26T15:00:00+05:30"}
        event = {"id": "google-id", "summary": request["title"], "description": MARKER + request["id"],
                 "start": request["start"], "end": request["end"], "visibility": "private",
                 "attendees": [], "organizer": {"is_self": True}}
        trace = [call("list_calendars", {}, {"calendars": [{"primary": True, "id": "owner", "access_role": "owner"}]}),
                 call("get_availability", {"time_min": request["start"], "time_max": request["end"]},
                      {"calendars": [{"calendar_id": "owner", "errors": [], "busy": []}]}),
                 call("create_event", {"calendar_id": "owner", "title": request["title"], "description": event["description"],
                                       "start_time": event["start"], "end_time": event["end"],
                                       "visibility": "private", "attendees": []}, event),
                 call("read_event", {"calendar_id": "owner", "event_id": event["id"]}, event)]
        self.assertEqual(check_booking(trace, request)[0]["event_id"], event["id"])
        self.assertIsNone(check_booking(trace[:-1], request)[0])
        self.assertIsNone(check_booking(trace[:3] + trace[2:], request)[0])
        trace[1]["result"]["structured_content"]["calendars"][0]["busy"] = [{"start": event["start"], "end": event["end"]}]
        self.assertIn("busy", check_booking(trace[:2], request)[1])
        self.assertIsNone(check_booking(trace, request)[0])

    def test_watch_task_reference_and_expired_or_completed_block(self):
        saved = {}
        queue_command(saved, "I need to review invoices today", AT)
        current = workday_view(saved, AT)["current"]
        queue_command(saved, "This is my main deliverable today", AT)
        queue_command(saved, "I need to start a watch-related search today", AT)
        saved = json.loads(json.dumps(saved))
        self.assertEqual(workday_view(saved, AT)["current"], current)
        find = calendar_intent("Find me 30 minutes for it")
        watch = booking_task(saved, find["target"], AT)
        self.assertEqual(watch["title"], "Start watch search")
        saved["task_slots"] = {watch["id"]: {"minutes": find["minutes"]}}
        start, end = exact_slot(calendar_intent("Book it tomorrow at 2:30 pm"), saved, watch, AT)
        self.assertEqual(start, datetime(2026, 11, 26, 14, 30, tzinfo=AT.tzinfo))
        self.assertEqual(end - start, timedelta(minutes=30))
        saved.pop("task_slots")
        saved["task_bookings"] = {watch["id"]: {"start": start.isoformat(), "end": end.isoformat(), "event_id": "google-id"}}
        self.assertNotIn(watch["id"], workday_view(saved, AT)["tomorrow"])  # Calendar time is not a task planning day.
        expired = end + timedelta(minutes=1)
        self.assertTrue(workday_view(saved, expired)["links"][watch["id"]]["expired"])
        self.assertEqual(watch["status"], "pending")
        change_task(saved, {"action": "start", "task_id": watch["id"]}, AT)
        change_task(saved, {"action": "complete", "task_id": watch["id"]}, AT)
        view = workday_view(saved, AT)
        self.assertIsNone(view["focus"])
        self.assertTrue(view["links"][watch["id"]]["completed"])
        self.assertEqual(view["links"][watch["id"]]["event_id"], "google-id")

    def test_invite_movement_is_reported_and_updates_link(self):
        before = {"event_id": "meeting", "calendar_id": "primary", "title": "Planning",
                  "start": "2026-11-26T14:00:00+05:30", "end":"2026-11-26T14:30:00+05:30", "invite": True}
        after = {**before, "start": "2026-11-26T15:00:00+05:30", "end":"2026-11-26T15:30:00+05:30"}
        agenda = {"start": "2026-11-25T00:00:00+05:30", "end":"2026-11-28T00:00:00+05:30", "events":[before]}
        saved = {"work_sync": {"agenda": agenda}, "task_bookings": {"task": dict(before)}}
        calendar_update(saved, {**agenda, "events":[after]}, AT.isoformat(), AT.isoformat())
        self.assertIn("15:00", saved["calendar_changes"][0]["reason"])
        self.assertEqual(saved["task_bookings"]["task"]["start"], after["start"])
