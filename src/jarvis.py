#!/usr/bin/env python3
"""Small local Codex runtime test. Uses existing ChatGPT auth, no API keys.

Private outputs go to results/. This launches Codex, not a local/offline model.
Google reads require native connector availability in that CLI process.
"""
import argparse
import contextvars
import signal
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
# Scoped to a refresh; ordinary conversational/Calendar execution is unchanged.
REFRESH_DEADLINE = contextvars.ContextVar("refresh_deadline", default=None)


def legacy_n8n_overrides(env=None):
    """Disable the old optional MCP server only when its table exists.

    A dotted override creates an invalid transport on a clean Codex profile.
    Read configuration only; never copy authentication or modify the profile.
    """
    env = os.environ if env is None else env
    home = Path(env.get('CODEX_HOME') or Path.home() / '.codex')
    try:
        configured = re.search(r'^\s*\[mcp_servers\.(?:n8n|"n8n"|\'n8n\')\]\s*(?:#.*)?$',
                               (home / 'config.toml').read_text(), re.M)
    except OSError:
        configured = False
    return ['-c', 'mcp_servers.n8n.enabled=false'] if configured else []


def execute(mode, context=None, on_start=None, on_tool=None, completion_check=None):
    began = time.perf_counter()
    if REFRESH_DEADLINE.get() is not None and time.time() >= REFRESH_DEADLINE.get():
        raise ValueError('Refresh time limit reached; saved information retained. Retry is safe.')
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("Missing Codex CLI: install it, then run codex login.")
    env = os.environ.copy()
    # Force the saved subscription login; never copy or export credentials.
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
        env.pop(key, None)
    try:
        auth = subprocess.run([codex, "login", "status"], capture_output=True,
                              text=True, env=env, timeout=min(20, max(.01,(REFRESH_DEADLINE.get() or (time.time()+20))-time.time())))
    except subprocess.TimeoutExpired:
        raise SystemExit('The saved CLI login check timed out. Existing credentials were not changed.')
    if auth.returncode or "Logged in using ChatGPT" not in auth.stdout + auth.stderr:
        raise SystemExit("ChatGPT login not confirmed. Run codex login first.")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = ROOT / "results" / (stamp + "-" + mode)
    out.mkdir(parents=True, exist_ok=False)
    os.chmod(out, 0o700)
    if mode == "smoke":
        prompt = ("Runtime smoke test only. Do not use tools, files, browser, "
                  "plugins, shell, or subagents. Compute 17 * 23 and reply "
                  "with exactly JARVIS_RUNTIME_OK:391.")
    else:
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
        prompt = "Current Asia/Kolkata time: " + now.isoformat() + "\n"
        template = {"calendar-test": "calendar-test.txt", "tool-audit": "tool-audit.txt", "history-audit": "history-audit.txt", "dashboard": "dashboard.txt", "task-sync": "task-sync.txt", "calendar-book": "calendar-book.txt", "calendar-read": "calendar-read.txt", "calendar-action": "calendar-action.txt", "plan-mail": "plan-mail.txt", "classify":"classify.txt", "context-extract":"context-extract.txt"}.get(mode, "read-workflow.txt")
        if mode == 'interpret': template = 'interpret.txt'
        if mode == 'reconcile-actions': template = 'reconcile-actions.txt'
        if mode == 'research-findings': template = 'research-findings.txt'
        prompt += (ROOT / "prompts" / template).read_text()
        if context is not None:
            prompt += "\n\nHOST CONTEXT (user request and local evidence):\n" + json.dumps(context, ensure_ascii=False)
    args = [codex, "exec", "--ephemeral", "--skip-git-repo-check",
            "--sandbox", "read-only", "-c", 'forced_login_method="chatgpt"',
            "--json",
            "-o", str(out / "response.txt"), "-"]
    if mode in ("smoke", "classify", "context-extract", "interpret", "reconcile-actions", "research-findings"):
        args.insert(2, "--ignore-user-config")
    else:
        args[2:2] = legacy_n8n_overrides(env)
    if mode == "workflow":
        args[2:2] = ["--output-schema", str(ROOT / "config/workflow.schema.json")]
    if mode == "dashboard":
        args[2:2] = ["--output-schema", str(ROOT / "config/dashboard.schema.json")]
    if mode in ("task-sync", "plan-mail", "classify", "context-extract", "interpret", "reconcile-actions", "research-findings"):
        args[2:2] = ["--output-schema", str(ROOT / "config" / (("context-extract" if mode=="research-findings" else mode) + ".schema.json"))]
    if mode in ('interpret', 'task-sync'):
        # One typed interpretation; host execution and validation do not need model reasoning.
        # Mail screening also returns a per-message audit; reserve time for that
        # output rather than exhausting the source budget in deliberation.
        args[2:2] = ['-c', 'model_reasoning_effort="low"']
    if mode in ("calendar-test", "calendar-book", "calendar-action"):
        # Noninteractive exec otherwise cannot request approval for writes.
        # This routes the dedicated, user-authorized test to automatic review.
        pos = args.index("--sandbox")
        del args[pos:pos + 2]
        args.insert(2, "--approve-for-me")
    (out / "request.txt").write_text(prompt)
    (out / "command.json").write_text(json.dumps(args, indent=2) + "\n")
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    startup_ms = (time.perf_counter() - began) * 1000
    if on_start:
        on_start(out)
    try:
        limit = {"task-sync":150, "context-extract":60, "research-findings":60, "reconcile-actions":60}.get(mode, 300)
        if REFRESH_DEADLINE.get() is not None:
            limit = max(.01, min(limit, REFRESH_DEADLINE.get() - time.time()))
        result = run_traced(args, prompt, env, out, on_tool=on_tool, completion_check=completion_check, timeout=limit)
        response = (out / "response.txt").read_text() if (out / "response.txt").exists() else ""
        passed = result == 0
        if mode == "smoke":
            passed = passed and response.strip() == "JARVIS_RUNTIME_OK:391"
        meta = {"mode": mode, "started_at": started, "returncode": result,
                "process_passed": passed,
                "note": "For workflow, process success is not integration success. Inspect response and tool evidence."}
        if not passed:
            for line in (out / 'events.jsonl').read_text().splitlines():
                event = json.loads(line)
                if event.get('type') in {'error','turn.failed'}:
                    reason = event.get('message') or event.get('error',{}).get('message')
                    if reason:meta['error']=str(reason)[:500]
    except subprocess.TimeoutExpired:
        meta = {"mode": mode, "started_at": started, "process_passed": False,
                "error": "The source/planning runner reached its bounded time limit. Saved information was retained; retry is safe."}
    meta.update(startup_ms=round(startup_ms, 2), total_ms=round((time.perf_counter() - began) * 1000, 2))
    (out / "run.json").write_text(json.dumps(meta, indent=2) + "\n")
    return {"output_dir": str(out), **meta}


def run_traced(args, prompt, env, out, on_tool=None, completion_check=None, timeout=300):
    """Time the stream without adding dates or request text to telemetry."""
    baseline = time.perf_counter()
    verified_stop = threading.Event()
    with (out / "events.jsonl").open("w") as events, (out / "timing.jsonl").open("w") as timing, (out / "stderr.log").open("w") as stderr:
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                              cwd=ROOT, env=env, text=True, start_new_session=True) as process:
            def collect():
                for line in process.stdout:
                    events.write(line)
                    events.flush()
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    item = entry.get("item", {})
                    if item.get("tool") or not item:
                        timing.write(json.dumps({"ms": round((time.perf_counter() - baseline) * 1000, 2),
                                                 "type": entry.get("type"), "id": item.get("id"),
                                                 "tool": item.get("tool")}) + "\n")
                        timing.flush()
                    if entry.get('type') == 'item.completed' and item.get('tool'):
                        if on_tool:on_tool(item)
                        if completion_check:
                            try:verified=completion_check(out)
                            except (ValueError, KeyError, TypeError):verified=False
                            if verified:
                                (out/'host-completion.json').write_text(json.dumps({'reason':'Host validated exact write and provider readback; skipped model summary','elapsed_ms':round((time.perf_counter()-baseline)*1000,2)}))
                                verified_stop.set()
                                process.terminate()
            receiver = threading.Thread(target=collect, daemon=True)
            receiver.start()
            try:
                try:
                    process.stdin.write(prompt)
                except BrokenPipeError:
                    pass
                finally:
                    process.stdin.close()
                until = time.time() + timeout
                while process.poll() is None:
                    if time.time() >= until:
                        raise subprocess.TimeoutExpired(args, timeout)
                    try: process.wait(timeout=min(.25, max(.01, until-time.time())))
                    except subprocess.TimeoutExpired: pass
                result = process.returncode
                receiver.join(timeout=2)
                if receiver.is_alive():
                    # A connector descendant must not keep an exited runner's pipe open.
                    try: os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    receiver.join(timeout=2)
                return 0 if verified_stop.is_set() else result
            finally:
                if process.poll() is None or receiver.is_alive():
                    try: os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    process.wait(timeout=3)
                receiver.join(timeout=2)


def run(mode):
    result = execute(mode)
    print(json.dumps(result, indent=2))
    return 0 if result["process_passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("smoke", "workflow", "calendar-test", "tool-audit"))
    sys.exit(run(parser.parse_args().mode))
