"""Regression coverage for explicit day refresh and source freshness."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from day_plan import build_day_plan, recent_priority_mail
from planning import IST
from router import classify
from workspace import apply_batch, chat_capture, preview_batch, project_instruction
from chat_commitments import accept_chat_proposal, chat_proposals, edit_chat_proposal
from workday import change_task
from discovery_fixtures import reconcile as fixture_reconcile

AT = datetime(2026, 11, 26, 12, 0, tzinfo=IST)


def task(ident, kind, timestamp, urgency="normal"):
    return {"id": ident, "title": "Action " + ident, "status": "pending", "project": "Workstream",
            "urgency": urgency, "reason": "The brief needs review.", "minutes": 30, "first_action": "Open the brief.",
            "evidence": {"id": ident, "kind": kind, "at": timestamp, "title": "Source " + ident}}


class DayPlanTests(unittest.TestCase):
    def test_opt_in_chat_updates_same_record_and_keeps_account_coverage_partial(self):
        saved = {}
        form = {"url": "https://chatgpt.com/c/d0f165d3-638d-5ce3-9146-9f187a3aa16a",
                "title": "Weekly priorities", "text": "I will outline the proposal.",
                "commitment": "Outline the proposal", "project": "Northstar"}
        chat_capture(saved, form, AT)
        newer = AT + timedelta(minutes=5)
        update = {**form, "text": "The proposal outline should start with the brief."}
        chat_capture(saved, update, newer)
        chat_capture(saved, update, newer + timedelta(minutes=5))
        chat_capture(saved, form, newer + timedelta(minutes=10))
        record, = saved["captured_chats"].values()
        self.assertEqual(len(record["excerpts"]), 2)
        self.assertEqual(record["last_captured_at"], newer.isoformat())
        self.assertFalse(saved.get("tasks"))
        draft, = chat_proposals(saved).values()
        self.assertEqual(draft["title"], "Outline the proposal")
        self.assertEqual(draft["source"]["quote"], update["text"])
        plan = build_day_plan(saved, newer)
        self.assertTrue(plan["partial"])
        self.assertEqual(plan["priorities"],[])
        proof = draft["source"]
        self.assertEqual((proof["name"], proof["timestamp_label"], proof["timestamp"]),
                         ("Captured chats", "Captured", newer.isoformat()))

    def test_blank_captures_propose_distinct_actions_and_ignore_brainstorm(self):
        saved = {}
        form = {"url": "https://chatgpt.com/c/d0f165d3-638d-5ce3-9146-9f187a3aa16a", "title": "Northstar"}
        first = "My commitment is to outline the client brief."
        second = "My next Northstar commitment is to gather three client questions for the brief."
        brainstorm = "I could sketch a deck, or maybe map a landing page. If the client asks, I will make a timeline."
        for minute, text in enumerate([first, second, first, second, brainstorm]):
            chat_capture(saved, {**form, "text": text}, AT + timedelta(minutes=minute))
        self.assertFalse(saved.get("tasks"))
        record, = saved["captured_chats"].values()
        self.assertEqual(len(record["excerpts"]), 3)
        drafts = {draft["title"]: draft for draft in chat_proposals(saved).values()}
        title = "Outline the client brief"
        self.assertEqual(set(drafts), {title, "Gather three client questions for the brief"})
        self.assertEqual(drafts[title]["source"]["quote"], first)
        self.assertEqual(drafts[title]["source"]["timestamp"], AT.isoformat())
        self.assertEqual(drafts[title]["project"], "Northstar")
        fixture_reconcile(saved)
        plan = build_day_plan(saved, AT + timedelta(minutes=5))
        self.assertEqual(plan["priorities"],[])
        self.assertTrue(all(row["preview"] for row in plan["priorities"]))

    def test_backfill_reuses_existing_task_skips_completed_and_ignores_historical_dismissal(self):
        form = {"url": "https://chatgpt.com/c/d0f165d3-638d-5ce3-9146-9f187a3aa16a", "title": "Northstar"}
        saved = {}
        change_task(saved, {"action":"add", "project":"Northstar", "title":"Outline client brief"}, AT)
        original = saved["last_manual_task"]
        chat_id, _, _ = chat_capture(saved, {**form, "text":"I will outline the client brief."}, AT)
        saved["captured_chats"][chat_id]["task_ids"].append(original)
        draft, = chat_proposals(saved).values()
        self.assertEqual(draft["task_id"], original)
        edit_chat_proposal(saved, draft, {"title":"Outline the client brief"})
        self.assertEqual(accept_chat_proposal(saved, draft, AT)["id"], original)
        self.assertEqual(accept_chat_proposal(saved, draft, AT)["id"], original)
        self.assertEqual(len(saved["tasks"]), 1)
        chat_capture(saved, {**form, "text":"I have already outlined the client brief."}, AT + timedelta(minutes=1))
        self.assertFalse(chat_proposals(saved))

        chat_capture(saved, {**form, "text":"My next step is to collect references."}, AT + timedelta(minutes=2))
        other, = chat_proposals(saved).values()
        saved["chat_proposal_state"][other["id"]] = {"dismissed": True}
        chat_capture(saved, {**form, "text":"My next step is to collect references."}, AT + timedelta(minutes=3))
        self.assertIn(other["id"],chat_proposals(saved))

    def test_preview_batch_reuses_existing_and_one_off_does_not_replace_instructions(self):
        saved = {}
        route = classify(saved, "Add tasks to Project Northstar: Outline proposal; Gather files", AT)
        details = route["details"]
        preview = preview_batch(saved, details["project"], details["titles"])
        self.assertEqual(len(preview["rows"]), 2)
        self.assertEqual(apply_batch(saved, preview, AT), 2)
        self.assertEqual(apply_batch(saved, preview, AT), 0)
        project_instruction(saved, "Northstar", "Start with the client brief.", AT)
        plan = build_day_plan(saved, AT, "Prioritize Gather files")
        self.assertEqual(plan["priorities"], [])
        self.assertEqual(len(saved["tasks"]),2)
        self.assertEqual(saved["project_instructions"]["northstar"]["text"], "Start with the client brief.")

    def test_calendar_add_is_dispatched_before_task_add(self):
        route = classify({}, "Add lunch at 2 pm in my calendar", AT)
        self.assertEqual((route["system"], route["operation"], route["item"]), ("google_calendar", "create", "Lunch"))
        self.assertEqual(route["when"], "2026-11-26T14:00:00+05:30")
        self.assertEqual(route["end"], "2026-11-26T14:30:00+05:30")
        self.assertEqual(classify({}, "Add lunch", AT)["system"], "tasks")
        self.assertEqual(classify({}, "Add lunch to my Calendar", AT)["operation"], "clarify")
        self.assertEqual(classify({}, "Plan my day", AT)["operation"], "refresh_plan")

    def test_partial_plan_preserves_older_priority_and_uses_real_receipt(self):
        cutoff = (AT - timedelta(hours=1)).isoformat()
        old = (AT - timedelta(days=8)).isoformat()
        received = (AT - timedelta(minutes=4)).isoformat()
        end = (AT + timedelta(days=1)).isoformat()
        initial = (AT - timedelta(hours=6)).isoformat()
        saved = {"tasks": {
            "fresh": task("fresh", "gmail", received),
            "priority": task("priority", "manual", old, "high"),
            "project": task("project", "note", old),
        }, "work_sync": {"gmail_checked_at": AT.isoformat(), "calendar_checked_at": AT.isoformat(),
                           "calendar": {"ids": ["primary"], "windows": [{"id": "primary", "start": initial, "end": end, "errors": [],
                             "busy": [{"start": (AT + timedelta(minutes=10)).isoformat(),
                                       "end": (AT + timedelta(hours=2)).isoformat()}]}]}}}
        saved["work_sync"]["day_plan_mail_ids"] = recent_priority_mail(saved, {
            "fresh": {"at": received, "incoming": True, "important": True}}, cutoff, AT)
        plan = build_day_plan(saved, AT)
        self.assertTrue(plan["partial"])
        self.assertEqual(plan["sources"][0]["status"], "unavailable")
        self.assertEqual(plan['priorities'],[])
        self.assertEqual(next(source for source in plan['sources'] if source['name']=='Gmail')['last_successful_check'],AT.isoformat())
        self.assertTrue(all('rank_band' not in r for r in plan['considered']))

    def test_failed_refresh_shows_age_without_claiming_old_free_time(self):
        checked = (AT - timedelta(hours=5)).isoformat()
        saved = {"tasks": {"priority": task("priority", "manual", checked, "high")},
                 "work_sync": {"gmail_checked_at": checked, "calendar_checked_at": checked,
                               "issues": {"gmail": "Search failed", "calendar": "Availability failed"}}}
        plan = build_day_plan(saved, AT)
        gmail = next(source for source in plan["sources"] if source["name"] == "Gmail")
        self.assertEqual(gmail["status"], "cached")
        self.assertEqual(gmail["age_seconds"], 5 * 3600)
        self.assertFalse(plan["calendar_verified"])
        self.assertEqual(plan["priorities"],[])
