"""Offline regression checks. Google and Codex are never called here."""
import copy
import datetime as dt
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import dashboard as app
from discovery_fixtures import reconcile as fixture_reconcile


def fixture():
    start = dt.datetime.now(app.IST) + dt.timedelta(hours=1)
    end = start + dt.timedelta(minutes=45)
    context = {"duration_minutes": 45, "project_notes": [{"id": "project-1"}], "user_message_id": "message-1"}
    answer = {"status": "ready", "blockers": [], "plan": {"title": "Work block", "why": "A useful outcome", "first_action": "Read the source", "outcome": "A decision", "duration_minutes": 45, "start": start.isoformat(), "end": end.isoformat(), "source_kind": "email", "source_id": "a1"}}
    def call(tool, data, args=None):
        return {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": tool, "arguments": args or {}, "status": "completed", "result": {"structured_content": data}, "error": None}}
    events = [call("gmail.search_email_ids", {"ids": ["a1"]}),
              call("gmail.read_email", {"id": "a1", "payload": {"parts": []}}),
              call("google_calendar.list_calendars", {"calendars": [{"id": "test@example.test"}], "next_page_token": None}),
              call("google_calendar.get_availability", {"calendars": [{"calendar_id": "test@example.test", "busy": [], "errors": None}]},
                   {"time_min": (start-dt.timedelta(minutes=30)).isoformat(), "time_max": (end+dt.timedelta(minutes=30)).isoformat()})]
    return context, answer, events


class EvidenceAuditTests(unittest.TestCase):
    def audit(self, context, answer, events):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            (out / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events))
            return app.audit_result(out, answer, context)

    def test_id_search_and_real_read_are_accepted(self):
        context, answer, events = fixture()
        self.assertTrue(self.audit(context, answer, events)["passed"])

    def test_unread_source_rejected(self):
        context, answer, events = fixture()
        answer["plan"]["source_id"] = "invented"
        self.assertFalse(self.audit(context, answer, events)["passed"])

    def test_actual_calendar_conflict_rejected(self):
        context, answer, events = fixture()
        events[-1]["item"]["result"]["structured_content"]["calendars"][0]["busy"] = [{"start": answer["plan"]["start"], "end": answer["plan"]["end"]}]
        self.assertFalse(self.audit(context, answer, events)["passed"])

    def test_missing_secondary_calendar_coverage_rejected(self):
        context, answer, events = fixture()
        events[-2]["item"]["result"]["structured_content"]["calendars"].append({"id": "secondary@example.test"})
        self.assertFalse(self.audit(context, answer, events)["passed"])

    def test_unexpected_write_rejected(self):
        context, answer, events = fixture()
        extra = copy.deepcopy(events[0]);extra["item"]["tool"] = "google_calendar.create_event"
        events.append(extra)
        self.assertFalse(self.audit(context, answer, events)["passed"])

    def test_priority_note_source_accepted(self):
        context, answer, events = fixture()
        answer["plan"].update(source_kind="project_note", source_id="project-1")
        self.assertTrue(self.audit(context, answer, events)["passed"])

    def test_declared_duration_mismatch_rejected(self):
        context, answer, events = fixture()
        answer["plan"]["duration_minutes"] = 60
        self.assertFalse(self.audit(context, answer, events)["passed"])


class LocalAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_patch = patch.object(app, "DATA", Path(self.temp.name))
        self.data_patch.start()
        app.init_store()
        self.server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.data_patch.stop();self.temp.cleanup()

    def post(self, path, data, token=None, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json", "X-Jarvis-Token": app.TOKEN if token is None else token}
        if origin: headers["Origin"] = origin
        conn.request("POST", path, json.dumps(data), headers)
        response = conn.getresponse();status = response.status;body = json.loads(response.read());conn.close()
        return status, body

    def seed_plan(self):
        start = dt.datetime.now(app.IST) + dt.timedelta(hours=1)
        app.change_state(lambda s: s["plans"].append({"id": "plan-1", "title": "A real local test plan", "start": start.isoformat(), "end": (start+dt.timedelta(minutes=45)).isoformat()}))

    def test_interaction_metrics_match_a_saved_request_and_do_not_change_work(self):
        ident='interaction-metrics-1234567890';app.save_job({'id':ident,'conversation':True,'status':'complete'})
        before=app.state()
        self.assertEqual(self.post('/api/workday/interaction-timing',{'request_id':ident,'ack_ms':12.5,'submit_to_visible_ms':83.1})[0],200)
        self.assertEqual(app.get_job(ident)['ui_timing']['submit_to_visible_ms'],83.1);self.assertEqual(app.state(),before)
        self.assertEqual(self.post('/api/workday/interaction-timing',{'ack_ms':12,'submit_to_visible_ms':83})[0],400)
        self.assertEqual(self.post('/api/workday/interaction-timing',{'request_id':ident,'ack_ms':-1,'submit_to_visible_ms':83})[0],400)

    def test_simulation_is_local_and_replay_is_rejected(self):
        self.seed_plan()
        with patch.object(app, "execute", side_effect=AssertionError("Simulation must never invoke Codex")):
            status, body = self.post("/api/proposals", {"plan_id": "plan-1"});self.assertEqual(status, 201)
            proposal_id = body["proposal"]["id"]
            status, body = self.post("/api/proposals/confirm-simulation", {"proposal_id": proposal_id})
            self.assertEqual(status, 200);self.assertEqual(body["external_writes"], 0)
            self.assertEqual(app.state()["proposals"][0]["status"], "simulated")
            self.assertEqual(self.post("/api/proposals/confirm-simulation", {"proposal_id": proposal_id})[0], 400)

    def test_old_plan_proposal_cannot_be_confirmed(self):
        self.seed_plan()
        _, body = self.post("/api/proposals", {"plan_id": "plan-1"})
        app.change_state(lambda s: s["plans"].append({"id": "plan-2"}))
        self.assertEqual(self.post("/api/proposals/confirm-simulation", {"proposal_id": body["proposal"]["id"]})[0], 400)

    def test_cross_origin_and_missing_token_rejected(self):
        self.assertEqual(self.post("/api/notes", {"title": "x"}, token="wrong")[0], 403)
        self.assertEqual(self.post("/api/notes", {"title": "x"}, origin="https://unrelated.example")[0], 403)

    def test_notes_and_plans_survive_store_reopen(self):
        self.seed_plan()
        status, _ = self.post("/api/notes", {"id": "note-1", "title": "Priority", "text": "Jarvis first"})
        self.assertEqual(status, 200)
        app.init_store()
        self.assertEqual(app.state()["plans"][-1]["id"], "plan-1")
        self.assertEqual(app.state()["notes"][-1]["text"], "Jarvis first")

    def test_capture_proposals_create_tasks_only_on_acceptance(self):
        capture = "/api/workday/chat-capture"
        proposals = "/api/workday/chat-proposal"
        tomorrow = app.current_time().date() + dt.timedelta(days=1)
        form = {"url":"https://chatgpt.com/c/d0f165d3-638d-5ce3-9146-9f187a3aa16a", "title":"Northstar"}
        with patch.object(app, "calendar_action", side_effect=ValueError("That time is busy in Google Calendar.")) as booking:
            _, first = self.post(capture, {**form, "text":"My commitment is to outline the client brief."})
            outline, = first["work"]["chat_proposals"]
            self.assertEqual(outline["title"], "Outline the client brief")
            self.assertFalse(app.state().get("tasks"))
            _, second = self.post(capture, {**form, "text":"I will collect reference files."})
            app.change_state(fixture_reconcile);second["work"]=app.work_payload(app.state())
            reference = next(p for p in second["work"]["chat_proposals"] if p["id"] != outline["id"])
            self.assertEqual(self.post(proposals, {"proposal_id":outline["id"], "action":"edit",
                                                  "title":"Draft the client brief"})[0], 200)
            self.assertFalse(app.state().get("tasks"))
            booking.assert_not_called()
            for _ in range(2):
                self.assertEqual(self.post(proposals, {"proposal_id":outline["id"], "action":"today"})[0], 200)
            self.assertEqual([t["title"] for t in app.state()["tasks"].values()], ["Draft the client brief"])
            code, result = self.post(proposals, {"proposal_id":reference["id"], "action":"book",
                                                  "start":f"{tomorrow}T10:00"})
            self.assertEqual((code, result["status"]), (200, "failed"))
            self.assertIn("Your task is saved", result["reply"])
            self.assertEqual(len(app.state()["tasks"]), 2)
            booking.assert_called_once()

    def test_interrupted_job_is_recoverable_on_restart(self):
        app.save_job({"id": "job-1", "status": "running"})
        app.init_store()
        self.assertEqual(app.get_job("job-1")["status"], "interrupted")

    def test_exact_tomorrow_question_does_not_reuse_preview_test_history(self):
        self.seed_plan()
        app.change_state(lambda s: s["messages"].append(app.message("user", "For this preview test, prioritize Jarvis.")))
        question = "Out of the pending things that I have right now, what should I plan for tomorrow?"
        with patch.object(app, "execute", side_effect=AssertionError("The saved planner needs no new model call")):
            status, response = self.post("/api/chat", {"text": question, "duration_minutes": 45})
        self.assertEqual(status, 202)
        self.assertEqual(response["job"]["kind"], "tomorrow")
        answer = app.state()["messages"][-1]
        self.assertEqual(answer["work_plan"]["blocks"], [])
        self.assertNotIn("preview", answer["text"])

    def test_worker_uses_connector_calendar_and_actual_email_subject(self):
        context, answer, events = fixture()
        answer.update(assistant_message="A grounded next step", gmail={"account": "test@example.test"}, calendar={"windows": "invented"})
        answer["plan"].update(source_title="Model-invented title", source_summary="A relevant request")
        events[1]["item"]["result"]["structured_content"]["payload"]["headers"] = [{"name": "Subject", "value": "Actual source subject"}]
        out = Path(self.temp.name) / "run";out.mkdir()
        (out / "response.txt").write_text(json.dumps(answer))
        (out / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events))
        with patch.object(app, "execute", return_value={"output_dir": str(out), "process_passed": True}):
            job = {"id": "worker-1", "status": "running"}
            app.run_job(job, context)
        self.assertEqual(job["status"], "complete")
        plan = app.state()["plans"][-1]
        self.assertEqual(plan["source_title"], "Actual source subject")
        self.assertEqual(plan["calendar"]["windows"][0]["busy"], [])
        self.assertIn("authuser=test%40example.test", plan["source_url"])


    def test_local_change_and_clarification_do_not_start_assistant(self):
        def post(text, ident):
            return self.post("/api/workday/command", {"text": text, "request_id": ident * 24})
        with patch.object(app, "execute", side_effect=AssertionError("Local routes must never invoke the assistant")):
            code, first = post("Add watch research for tomorrow.", "a")
            self.assertEqual((code, first["route"]["operation"]), (200, "add"))
            _, repeated = post("Add watch research for tomorrow.", "a")
            self.assertEqual(first["reply"], repeated["reply"])
            self.assertEqual(len(repeated["work"]["tasks"]), 1)
            _, plan = post("My afternoon opened up. What should I work on?", "b")
            self.assertEqual(plan["route"]["operation"], "advise")
            self.assertTrue(plan["outcomes"][0]["read_only"])
            _, ambiguous = post("Move it to 4", "c")
            self.assertEqual(ambiguous["status"], "clarification")
            _, edited = post("Rename watch research to research watches", "d")
            self.assertIn("research watches", edited["reply"].lower())
            _, deleted = post("Delete task research watches", "e")
            _, retried_delete = post("Delete task research watches", "e")
            self.assertEqual(deleted["reply"], retried_delete["reply"])
            # Local actions now keep durable execution receipts for safe retries.
            self.assertNotEqual((app.get_job() or {}).get('status'), 'running')

if __name__ == "__main__":
    unittest.main()
