"""Regression coverage for Today, background notifications and checked agenda events."""
import json
import unittest
from datetime import timedelta
from test_planning import AT, candidate, evidence
from planning import apply_candidates, build_plan, evidenced_deadline, read_agenda
from workday import change_task, mail_signals, queue_command, review_mail, workday_view


def add(saved, title, **fields):
    change_task(saved, {"action": "add", "title": title, **fields}, AT)
    return saved["last_manual_task"]


class WorkdayTests(unittest.TestCase):
    def test_manual_and_typed_queue_flow(self):
        saved = {}
        first = add(saved, "Draft the first invoice", urgent=True)
        second = add(saved, "Collect meeting notes", first_action="Open the shared folder.")
        self.assertEqual(workday_view(saved, AT)["queue"], [first, second])
        self.assertIn("number 1", queue_command(saved, "Move collect meeting notes to the top.", AT))
        self.assertEqual(workday_view(saved, AT)["current"], second)
        queue_command(saved, "Start it.", AT)
        later = AT + timedelta(seconds=12)
        queue_command(saved, "Pause.", later)
        self.assertEqual(workday_view(saved, later)["focus_seconds"], 12)
        queue_command(saved, "Resume.", later)
        self.assertEqual(workday_view(saved, later)["focus"]["task_id"], second)
        queue_command(saved, "Mark it done.", later)
        view = workday_view(saved, later)
        self.assertEqual(view["current"], first)
        self.assertIn(second, view["done"])
        self.assertIsNone(view["focus"])

    def test_deferred_task_is_kept_out_until_its_date(self):
        saved = {}
        ident = add(saved, "Check the contract")
        queue_command(saved, "Defer it until tomorrow", AT)
        self.assertIn(ident, workday_view(saved, AT)["later"])
        self.assertFalse(build_plan(saved, AT, day=AT.date())["considered"])
        self.assertIn(ident, workday_view(saved, AT + timedelta(days=1))["queue"])

    def test_fresh_incoming_commitment_changes_one_task_and_alerts_once(self):
        saved = {}
        old = evidence("old", AT - timedelta(hours=2), "Please review the brief.")
        new = {**evidence("new", AT - timedelta(minutes=1), "Hold until I send the final copy."), "incoming": True}
        apply_candidates(saved, [candidate(old)], {"old": old}, {}, AT.isoformat())
        before = dict(saved["tasks"])
        update = {**candidate(new, status="waiting"), "signal": "commitment_changed"}
        for _ in range(2):
            accepted, _ = apply_candidates(saved, [update], {"new": new}, {}, AT.isoformat())
            mail_signals(saved, before, accepted, {"new": new}, {"initial": False}, AT)
        day = workday_view(saved, AT)
        self.assertEqual(list(saved["tasks"]), list(before))
        self.assertEqual(len(day["mail"]), 1)
        self.assertEqual(day["mail"][0]["attention"], "Commitment changed")
        self.assertFalse(day["queue"])

    def test_priority_survives_quiet_receipt_and_deadline_waits_for_switch(self):
        saved = {}
        next_release_task = add(saved, "Review copy", project="Release planning")
        add(saved, "Check invoices", urgent=True)
        now = AT + timedelta(minutes=20)

        def sync(mail, fields):
            before = dict(saved["tasks"])
            row = {**candidate(mail), **fields}
            accepted, _ = apply_candidates(saved, [row], {mail["id"]: mail}, {}, now.isoformat())
            mail_signals(saved, before, accepted, {mail["id"]: mail}, {"initial": False}, now)
            return accepted

        release = {"title": "Send release draft", "project": "Release planning"}
        partner = {"title": "Submit partner brief", "project": "Partner handoff"}
        old_release = evidence("release", AT + timedelta(minutes=1), "Please send the release draft.", "release")
        old_partner = evidence("partner", AT, "The partner brief is due on 29 November 2026.", "partner")
        release_id, = sync(old_release, release)
        partner_id, = sync(old_partner, {**partner, "due_date": "2026-11-29"})
        queue_command(saved, "Release planning is my main deliverable today.", now)
        saved = json.loads(json.dumps(saved))
        self.assertEqual(workday_view(saved, now)["current"], release_id)
        receipt = {**evidence("receipt", now - timedelta(minutes=2),
                              "We've received your draft and will get back to you.", "release"), "incoming": True}
        sync(receipt, {**release, "status": "waiting"})
        day = workday_view(saved, now)
        self.assertEqual(saved["tasks"][release_id]["status"], "waiting")
        self.assertEqual(day["current"], next_release_task)
        self.assertEqual(day["priority"]["label"], "Release planning")
        self.assertEqual(day["mail"], [])
        self.assertIn("main deliverable", day["why_now"])

        update = {**evidence("earlier", now - timedelta(minutes=1),
                             "The partner brief is now due on 25 November 2026.", "partner"), "incoming": True}
        fields = {**partner, "due_date": "2026-11-25", "urgency": "high", "signal": "commitment_changed"}
        sync(update, fields)
        sync(update, fields)
        day = workday_view(saved, now)
        self.assertEqual(day["current"], next_release_task)
        self.assertEqual(len(day["mail"]), 1)
        self.assertEqual(day["alerts"][0]["deadline"]["before"]["date"], "2026-11-29")
        self.assertEqual(day["alerts"][0]["deadline"]["after"]["date"], "2026-11-25")
        kept = json.loads(json.dumps(saved))
        kept.pop("today_priority")
        review_mail(kept, "earlier", "keep", now)
        self.assertNotEqual(workday_view(kept, now)["current"], partner_id)

        queue_command(saved, "Start it", now)
        review_mail(saved, "earlier", "switch", now + timedelta(seconds=45))
        self.assertEqual(workday_view(saved, now)["current"], partner_id)
        self.assertEqual(workday_view(saved, now)["priority"]["label"], "Release planning")
        self.assertEqual(saved["paused_focus"][next_release_task]["elapsed_seconds"], 45)

    def test_undo_retains_queue_position_and_respects_new_focus(self):
        saved = {}
        first = add(saved, "Check release decision", urgent=True, project="Release")
        second = add(saved, "Review partner notes", project="Partner")
        queue_command(saved, "This is my main deliverable today.", AT)
        self.assertEqual(workday_view(saved, AT)["priority"]["task_id"], first)
        queue_command(saved, "Start it", AT)
        later = AT + timedelta(minutes=5)
        change_task(saved, {"action": "complete", "task_id": first}, later)
        saved = json.loads(json.dumps(saved))
        day = workday_view(saved, later)
        self.assertEqual(day["current"], second)
        change_task(saved, {"action": "undo", **day["undo"]}, later)
        self.assertEqual(workday_view(saved, later)["current"], first)
        self.assertEqual(workday_view(saved, later)["focus_seconds"], 300)
        self.assertIsNone(workday_view(saved, later)["undo"])
        with self.assertRaisesRegex(ValueError, "no longer"):
            change_task(saved, {"action": "undo", **day["undo"]}, later)
        self.assertEqual(workday_view(saved, later + timedelta(days=1))["priority"], {})

    def test_same_day_deadline_needs_explicit_india_time(self):
        self.assertEqual(evidenced_deadline("2026-11-25", "15:00", "Now due Nov 25 at 3 pm IST."),
                         ("2026-11-25", "15:00"))
        self.assertEqual(evidenced_deadline("2026-11-25", "15:00", "Now due October 25, 2026."), ("", ""))
        self.assertEqual(evidenced_deadline("2026-11-25", "15:00", "Now due Nov 25 at 3 pm UTC."),
                         ("2026-11-25", ""))

    def test_agenda_requires_all_calendar_pages_and_uses_attested_focus_type(self):
        context = {"range_start": "2026-11-25T00:00:00+05:30", "range_end": "2026-11-28T00:00:00+05:30"}
        listing = [{"calendars": [{"id": "me", "summary": "Personal", "primary": True}, {"id": "team"}]}]
        args = {"time_min": context["range_start"], "time_max": context["range_end"]}

        def event_page(cal, events, entered=None, following=None):
            return {"tool": "google_calendar.search_events", "status": "completed",
                    "arguments": {**args, "calendar_id": cal, "next_page_token": entered},
                    "result": {"structuredContent": {"events": events, "next_page_token": following}}}

        event = {"id": "focus", "summary": "Draft contract", "event_type": "focusTime",
                 "start": "2026-11-26T10:00:00+05:30", "end": "2026-11-26T10:30:00+05:30"}
        first = event_page("primary", [event], following="next")
        team = event_page("team", [])
        self.assertIsNone(read_agenda([first, team], listing, context))
        cancelled = {**event, "id": "cancelled", "status": "cancelled"}
        agenda = read_agenda([first, event_page("primary", [cancelled], entered="next"), team], listing, context)
        self.assertEqual([row["kind"] for row in agenda["events"]], ["focus"])

        context["agenda_start"] = "2026-11-24T23:59:59+05:30"
        args["time_min"] = context["agenda_start"]
        marker = {**event, "id": "marker", "start": context["range_start"], "end": context["range_start"]}
        evening = {**event, "id": "late", "start": "2026-11-26T19:30:00+05:30", "end": "2026-11-26T19:50:00+05:30"}
        agenda = read_agenda([event_page("primary", [marker, evening]), event_page("team", [])], listing, context)
        self.assertEqual(agenda["start"], context["range_start"])
        self.assertEqual([row["event_id"] for row in agenda["events"]], ["marker", "late"])

    def test_source_estimate_update_snapshots_legacy_timer_without_changing_elapsed_or_start(self):
        saved={};old=evidence('focus-source',AT,'Please review the research brief.');row={**candidate(old),'minutes':35}
        ids,_=apply_candidates(saved,[row],{'focus-source':old},{},AT.isoformat());ident=ids[0]
        saved['focus']={'task_id':ident,'started_at':AT.isoformat(),'elapsed_seconds':90}
        newer=evidence('new-focus-source',AT+timedelta(minutes=1),'Please review the updated research brief.')
        row={**candidate(newer),'minutes':75,'existing_id':ident}
        apply_candidates(saved,[row],{'new-focus-source':newer},{},(AT+timedelta(minutes=1)).isoformat())
        self.assertEqual(saved['tasks'][ident]['minutes'],75)
        self.assertEqual(saved['focus'],{'task_id':ident,'started_at':AT.isoformat(),'elapsed_seconds':90,'duration_minutes':35})
        self.assertEqual(workday_view(saved,AT+timedelta(minutes=1))['focus_duration_minutes'],35)


if __name__ == "__main__":
    unittest.main()
