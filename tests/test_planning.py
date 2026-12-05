"""Regression coverage for the saved inventory and tomorrow ranking."""
from datetime import datetime, timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from planning import IST, apply_candidates, build_plan, working_notes, observe

AT = datetime(2026, 11, 25, 19, tzinfo=IST)


def evidence(message_id, at, body, thread="one-thread"):
    return {"kind": "gmail", "id": message_id, "thread_id": thread, "title": "Work update",
            "at": at.isoformat(), "text": body}


def candidate(mail, project="Project", status="pending", title="Review current work", urgency="normal"):
    return {"title": title, "project": project, "status": status, "reason": "Read the source update.",
            "first_action": "Open the work notes.", "due_date": "", "urgency": urgency, "minutes": 30,
            "source_kind": mail["kind"], "source_id": mail["id"], "quote": mail["text"], "existing_id": ""}


class PlanningTests(unittest.TestCase):
    def test_plugin_discovery_preserves_missing_connector_reason_without_counting_as_source_read(self):
        context = {"range_start": AT.isoformat(), "range_end": (AT + timedelta(days=1)).isoformat(),
                   "project_notes": [], "initial": True}
        trace = [{"tool":"plugin_management.search_plugins", "arguments":{"query":"Gmail Google Calendar"},
                  "status":"completed", "result":{"structured_content":{"plugins":[]}}}]
        answer = {"gmail_issue":"Gmail connector is not installed.",
                  "calendar_issue":"Google Calendar connector is not installed."}
        mail, notes, issues, calendar = observe(trace, context, answer)
        self.assertFalse(mail)
        self.assertEqual(issues, {"gmail":answer["gmail_issue"], "calendar":answer["calendar_issue"]})
        self.assertEqual(calendar["ids"], [])
        self.assertIsNone(calendar["agenda"])
        with self.assertRaisesRegex(ValueError, "outside the read-only workflow"):
            observe([{**trace[0], "tool":"plugin_management.install_plugin"}], context, answer)

    def test_newer_thread_reply_updates_one_item_and_replay_is_idempotent(self):
        state = {}
        old = evidence("old", AT-timedelta(hours=2), "Please review the brief.")
        new = evidence("new", AT-timedelta(hours=1), "The project is paused until the team confirms.")
        apply_candidates(state, [candidate(old)], {"old": old}, {}, AT.isoformat())
        ident = next(iter(state["tasks"]))
        update = candidate(new, status="waiting")
        apply_candidates(state, [update], {"new": new}, {}, AT.isoformat())
        apply_candidates(state, [update], {"new": new}, {}, AT.isoformat())
        apply_candidates(state, [candidate(old)], {"old": old}, {}, AT.isoformat())
        self.assertEqual(list(state["tasks"]), [ident])
        self.assertEqual(state["tasks"][ident]["status"], "waiting")
        self.assertEqual(state["tasks"][ident]["evidence"]["id"], "new")
        self.assertEqual(len(state["work_changes"]), 2)

    def test_note_exclusion_and_grounding(self):
        notes = working_notes([{"id": "jarvis-dashboard", "title": "Jarvis", "text": "Acceptance-test priority."},
            {"id": "user-note", "origin": "user", "title": "Client launch", "updated_at": AT.isoformat(),
             "text": "Verify launch dates with the client.\nRun the QA checklist first."}], include_scratchpad=True)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["text"], "Verify launch dates with the client.")
        source = {**notes[0], "kind": "note", "at": AT.isoformat()}
        task, bad = candidate(source, title="Verify launch dates"), candidate(source, title="Run QA checklist")
        bogus = {**task, "quote": "An absent instruction"}
        state = {}
        accepted, rejected = apply_candidates(state, [task, bad, bogus], {}, {"user-note": source}, AT.isoformat())
        self.assertEqual((len(accepted), len(rejected)), (1, 2))

    def test_tomorrow_ranks_pending_and_respects_busy_time(self):
        state = {}
        for index, status in enumerate(("waiting", "pending", "done", "pending")):
            mail = evidence(str(index), AT, f"Real update for workstream {index}.", thread=f"thread-{index}")
            row = candidate(mail, status=status, title=f"Review workstream {index}",
                            urgency="high" if index == 3 else "normal")
            apply_candidates(state, [row], {mail["id"]: mail}, {}, AT.isoformat())
        state["work_sync"] = {"calendar_checked_at": AT.isoformat(), "calendar": {"ids": ["primary"],
            "windows": [{"id": "primary", "start": "2026-11-25T00:00:00+05:30",
                         "end": "2026-11-27T00:00:00+05:30", "errors": [],
                         "busy": [{"start": "2026-11-26T09:00:00+05:30", "end": "2026-11-26T09:30:00+05:30"}]}]}}
        plan = build_plan(state, AT)
        self.assertEqual(plan["date"], "2026-11-26")
        self.assertEqual(len(plan["waiting"]), 1)
        self.assertEqual(len(plan["done"]), 1)
        first, second = plan["blocks"]
        self.assertEqual(state["tasks"][first["task_id"]]["title"], "Review workstream 3")
        self.assertEqual(first["start"], "2026-11-26T09:30:00+05:30")
        self.assertEqual(second["start"], first["end"])
        state["work_sync"]["issues"] = {"calendar": "Source offline"}
        self.assertIsNone(build_plan(state, AT)["blocks"][0]["start"])


if __name__ == "__main__":
    unittest.main()
