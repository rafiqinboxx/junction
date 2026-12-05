"""Automatic context receiver tests. No personal chat, Google, or inference calls."""
import copy
from datetime import timedelta
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chat_history import Bridge, apply_snapshot, authorized, pair
from chat_commitments import accept_chat_proposal, chat_proposals
from day_plan import build_day_plan
from test_day_plan import AT, task
import dashboard as app

ID = "d0f165d3-638d-5ce3-9146-9f187a3aa16a"
ORIGIN = "chrome-extension://" + "a" * 32


def snapshot(second=False):
    messages = [{"id":"m1", "role":"user", "text":"My Northstar commitment is to outline the client brief."},
                {"id":"a1", "role":"assistant", "text":"I will write a fake assistant task."}]
    if second:
        messages.append({"id":"m2", "role":"user", "text":"My next Northstar commitment is to gather three client questions for the brief."})
    return {"preexisting_conversation_tabs":0, "conversations":[{"id":ID, "url":"https://chatgpt.com/c/" + ID,
            "title":"Northstar", "messages":messages,"capture_audit":{"latest_window_verified":True,"read_basis":"explicit_test_fixture"}}]}


class HistoryTests(unittest.TestCase):
    def test_indexed_commitment_survives_leaving_the_recent_refresh_batch(self):
        saved = {}
        apply_snapshot(saved, snapshot(), AT)
        other = "56ead2b5-a240-5362-a56c-6c96a515e49e"
        packet = snapshot()
        packet["conversations"][0].update(id=other, url="https://chatgpt.com/c/" + other,
                                         messages=[{"id":"m1", "role":"user", "text":"I will send the project outline."}])
        apply_snapshot(saved, packet, AT + timedelta(minutes=5))
        self.assertEqual(len(saved["automatic_chats"]), 2)
        drafts = {row["title"]:row for row in chat_proposals(saved).values()}
        self.assertIn("Outline the client brief", drafts)
        accepted = accept_chat_proposal(saved, drafts["Outline the client brief"], AT + timedelta(minutes=6))
        self.assertIn(accepted["id"], saved["automatic_chats"][ID]["task_ids"])

    def test_index_discovery_is_distinct_from_a_successful_message_refresh(self):
        saved = {}
        data = snapshot()
        found = [{key:row[key] for key in ("id", "url", "title")} for row in data["conversations"]]
        apply_snapshot(saved, {"error":"Message reader timed out", "discovered_conversations":found,
                               "preexisting_conversation_tabs":0}, AT)
        sync = saved["chat_history_sync"]
        self.assertEqual(sync["last_discovery"], found)
        self.assertEqual(sync["discovery_preexisting_conversation_tabs"], 0)
        self.assertNotIn("last_successful_check", sync)
        self.assertFalse(saved.get("automatic_chats"))
        self.assertEqual(build_day_plan(saved, AT)["sources"][0]["status"], "unavailable")

    def test_automatic_update_is_idempotent_observation_is_not_source_time(self):
        saved = {}
        apply_snapshot(saved, snapshot(), AT)
        self.assertFalse(saved.get("tasks"))
        draft, = chat_proposals(saved).values()
        self.assertEqual(draft["title"], "Outline the client brief")
        self.assertEqual(draft["source"]["name"], "ChatGPT recent chats (Edge)")
        self.assertIsNone(draft["source"]["source_updated_at"])
        self.assertEqual(draft["source"]["timestamp_label"], "Observed")
        original = accept_chat_proposal(saved, draft, AT)["id"]
        newer = AT + timedelta(minutes=5)
        apply_snapshot(saved, snapshot(True), newer)
        apply_snapshot(saved, snapshot(True), newer + timedelta(minutes=1))
        self.assertEqual(len(saved["automatic_chats"]), 1)
        self.assertEqual(len(saved["tasks"]), 1)
        drafts = {row["title"]:row for row in chat_proposals(saved).values()}
        self.assertEqual(len(drafts), 2)
        self.assertEqual(drafts["Outline the client brief"]["task_id"], original)
        self.assertEqual(drafts["Outline the client brief"]["source"]["observed_at"], AT.isoformat())
        self.assertEqual(drafts["Gather three client questions for the brief"]["source"]["observed_at"], newer.isoformat())
        self.assertEqual(saved["chat_history_sync"]["changed_ids"], [])
        self.assertEqual(saved["chat_history_sync"]["discovery_preexisting_conversation_tabs"], 0)
        self.assertEqual(saved["automatic_chats"][ID]["changed_observed_at"], newer.isoformat())
        self.assertEqual(saved["chat_history_sync"]["last_successful_check"], (newer + timedelta(minutes=1)).isoformat())
        self.assertIsNone(saved["automatic_chats"][ID]["source_updated_at"])

    def test_source_update_is_separate_failure_keeps_snapshot_and_age(self):
        saved = {}
        data = snapshot()
        updated = (AT - timedelta(hours=2)).isoformat()
        data["conversations"][0]["source_updated_at"] = updated
        data["conversations"][0]["messages"][0]["source_updated_at"] = updated
        apply_snapshot(saved, data, AT)
        later = AT + timedelta(minutes=10)
        apply_snapshot(saved, {"error":"Edge signed out"}, later)
        plan = build_day_plan(saved, later)
        self.assertTrue(plan["partial"])
        self.assertEqual(plan["sources"][0]["status"], "cached")
        self.assertEqual(plan["sources"][0]["age_seconds"], 600)
        self.assertEqual(plan["priorities"],[])
        proof = next(iter(chat_proposals(saved).values()))["source"]
        self.assertEqual(proof["timestamp"], updated)
        self.assertEqual(proof["observed_at"], AT.isoformat())
        self.assertEqual(proof["conversation_updated_at"], updated)
        self.assertEqual(saved["chat_history_sync"]["last_successful_check"], AT.isoformat())

    def test_invalid_snapshot_never_partially_applies(self):
        saved = {}
        apply_snapshot(saved, snapshot(), AT)
        before = copy.deepcopy(saved)
        bad = snapshot(True)
        bad["conversations"].append({**bad["conversations"][0], "url":"https://example.com/c/" + ID})
        with self.assertRaises(ValueError):
            apply_snapshot(saved, bad, AT + timedelta(minutes=1))
        self.assertEqual(saved, before)

    def test_fresh_chat_completion_removes_proposal_and_keeps_open_priority(self):
        saved = {"tasks":{"old":task("old", "manual", (AT - timedelta(days=8)).isoformat(), "high")}}
        data = snapshot()
        data["conversations"][0]["messages"].append({"id":"done", "role":"user", "text":"I have already outlined the client brief."})
        apply_snapshot(saved, data, AT)
        self.assertFalse(chat_proposals(saved))
        self.assertEqual(build_day_plan(saved, AT)["priorities"], [])

    def test_current_snapshot_not_alphabetical_observation_order(self):
        saved = {}
        data = snapshot(True)
        data["conversations"][0]["messages"].append({"id":"done", "role":"user", "text":"I have already outlined the client brief."})
        apply_snapshot(saved, data, AT)
        # Editing an earlier turn does not make it newer than a later completion.
        data["conversations"][0]["messages"][0]["text"] += " This is the client deliverable."
        apply_snapshot(saved, data, AT + timedelta(minutes=1))
        self.assertEqual([x["title"] for x in chat_proposals(saved).values()], ["Gather three client questions for the brief"])

    def test_bridge_coalesces_retries_and_pairing_is_bound_to_one_extension(self):
        bridge = Bridge()
        first = bridge.request()
        self.assertIs(first, bridge.request())
        self.assertIs(first, bridge.request(visible=True))
        self.assertFalse(bridge.pending()["visible"])
        ingested = []
        self.assertTrue(bridge.finish(first["id"], lambda: ingested.append(1)))
        self.assertFalse(bridge.finish(first["id"], lambda: ingested.append(2)))
        self.assertEqual(ingested, [1])
        with tempfile.TemporaryDirectory() as directory:
            key = pair(Path(directory), ORIGIN)
            self.assertTrue(authorized(Path(directory), ORIGIN, key))
            self.assertFalse(authorized(Path(directory), "https://chatgpt.com", key))
            self.assertFalse(authorized(Path(directory), ORIGIN, "wrong"))
            with self.assertRaises(ValueError):
                pair(Path(directory), "chrome-extension://" + "b" * 32)


class BridgeAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(app, "DATA", Path(self.temp.name)), patch.object(app, "CHAT_BRIDGE", Bridge())]
        for value in self.patches:
            value.start()
        app.init_store()
        self.server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        for value in self.patches:
            value.stop()
        self.temp.cleanup()

    def request(self, path, body=None, key="", origin=ORIGIN, token=None):
        headers = {"X-Jarvis-Extension":"a" * 32, "X-Jarvis-Bridge-Key":key, "Origin":origin}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-Jarvis-Token"] = token
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        conn.request("GET" if body is None else "POST", "/api/chat-history/" + path,
                     None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_pair_refresh_readback_retry_and_foreign_origin_rejection(self):
        self.assertEqual(self.request("bootstrap", origin="https://evil.example")[0], 403)
        self.assertEqual(self.request("pending")[0], 403)
        code, bootstrap = self.request("bootstrap")
        self.assertEqual(code, 200)
        self.assertEqual(self.request("pair", {})[0], 403)
        _, paired = self.request("pair", {}, token=bootstrap["csrf"])
        key = paired["key"]
        # The source-only route retains the dashboard's CSRF boundary.
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        with patch.object(app, "execute", side_effect=AssertionError("A source check must not launch the assistant")):
            conn.request("POST", "/api/workday/chat-history-refresh", json.dumps({"visible":True}),
                         {"Content-Type":"application/json", "X-Jarvis-Token":bootstrap["csrf"]})
            response = conn.getresponse()
            self.assertEqual(response.status, 202)
            response.read()
            conn.close()
        self.assertFalse(app.CHAT_BRIDGE.pending()["visible"])
        _, queued = self.request("request", {}, key)
        packet = {**snapshot(True), "request_id":queued["request"]["id"]}
        with patch.object(app, "execute", side_effect=AssertionError("A snapshot must not start an assistant")):
            self.assertEqual(self.request("result", packet, key)[0], 200)
            _, replay = self.request("result", packet, key)
        self.assertFalse(replay["accepted"])
        saved = app.state()
        self.assertEqual(len(chat_proposals(saved)), 2)
        self.assertFalse(saved.get("tasks"))
        self.assertEqual(saved["chat_history_sync"]["preexisting_conversation_tabs"], 0)
        self.assertNotIn(key, json.dumps(saved))
        self.assertEqual(self.request("disconnect", {}, key)[0], 200)
        self.assertEqual(self.request("pending", key=key)[0], 403)


if __name__ == "__main__":
    unittest.main()
