"""Real Hermes HTTP transport against a private scripted loopback server."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Provider(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.posts: dict[str, list[dict[str, Any]]] = {}
        self.paths: dict[str, list[str]] = {}
        self.lock = threading.Lock()
        self.release_timeout = threading.Event()
        self.gates: dict[str, tuple[threading.Event, threading.Event]] = {}
        self.verdict_queues: dict[str, list[str]] = {}

    def record(self, name: str, request: dict[str, Any], path: str) -> int:
        with self.lock:
            rows = self.posts.setdefault(name, [])
            rows.append(request)
            self.paths.setdefault(name, []).append(path)
            return sum(row["model"] == request["model"] for row in rows)


class Handler(BaseHTTPRequestHandler):
    server: Provider

    def log_message(self, *_args: Any) -> None:
        pass

    def reply(self, status: int, value: Any) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("x-should-retry", "false")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.reply(200, {"data": [{"id": name, "object": "model"} for name in ("alpha", "beta", "main")]})

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        marker = re.search(r"TASK_([A-Z0-9]+)", json.dumps(request.get("messages")))
        if not marker or self.path not in {"/v1/chat/completions", "/rerouted/v1/chat/completions"}:
            self.reply(400, {"error": {"message": "unexpected fixture request"}})
            return
        name = marker[1]
        model = request["model"]
        count = self.server.record(name, request, self.path)
        if model == "alpha":
            with self.server.lock:
                gate_pair = self.server.gates.get(name)
            if gate_pair is not None:
                started_ev, release_ev = gate_pair
                started_ev.set()
                release_ev.wait(timeout=15)
            if name in {"TRACE429", "TRACE502", "TRACE503", "TRACE504"}:
                denial = name in {"TRACE429", "TRACE504"}
                status = 401 if name == "TRACE504" else 403
                reason = "permission_denied" if denial else "Forbidden"
                self.reply(status, {"error": {"message": f"{reason} request_id=abc{name[5:]}def"}})
                return
            if name == "DENIED":
                self.reply(403, {"error": {"message": "permission_denied"}})
                return
            if name == "FORBIDDEN" or (name == "REOPEN" and count == 1):
                self.reply(403, {"error": {"message": "Forbidden"}})
                return
            if name == "CHALLENGE" and count <= 2:
                self.reply(403, {"error": {"message": "Cloudflare challenge. Try again later."}})
                return
            if name.isdecimal():
                self.reply(int(name), {"error": {"message": "HTTP " + name, "code": name, "type": "fixture"}})
                return
            if name == "TIMEOUT":
                self.server.release_timeout.wait(30)
                return
            if name == "DROP":
                self.connection.shutdown(socket.SHUT_RDWR)
                return
        text = "answer-" + name if model == "main" else f"advice-{name}-{model}"
        if name.startswith("STRATEGIC") and model != "main":
            with self.server.lock:
                queued = self.server.verdict_queues.get(name)
                verdict = queued.pop(0) if queued else ("BLOCK" if name == "STRATEGICBLOCK" else "APPROVE")
            evidence = "fixture checksum"
            if name in {"STRATEGICFOLLOWUP", "STRATEGICPAIR"}:
                packet = json.loads(request["messages"][-1]["content"])
                if json.loads(packet["observed"]).get("smoke") == "failed":
                    verdict, evidence = "BLOCK", "smoke still failing"
                elif name == "STRATEGICPAIR" and json.loads(packet["observed"])["release_id"] == 22:
                    verdict, evidence = "ESCALATE", "confirm destination"
            text = json.dumps({"verdict": verdict, "evidence": evidence, "impact": "delivery", "action": "check artifact"})
        if model == "main" and name == "EMPTYSSE":
            text = ""
        if model == "alpha" and (
            name in {"EMPTY", "PAUSE", "STRATEGICRETRY2"}
            or (name in {"RECOVER", "SWITCH", "STRATEGICRETRY1"} and count == 1)
        ):
            text = ""
        result = {"id": "fixture", "model": model, "created": 1, "object": "chat.completion"}
        usage: dict[str, Any] = {"prompt_tokens": 45, "completion_tokens": 3, "total_tokens": 48}
        if name.endswith("MEASUREFULL"):
            usage.update(completion_tokens=12, total_tokens=57, completion_tokens_details={"reasoning_tokens": 4})
        if name.endswith("MEASUREZERO"):
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "completion_tokens_details": {"reasoning_tokens": 0}}
        if name.endswith("MEASUREPART"):
            usage = {"prompt_tokens": 120}
        metrics = {} if name.endswith("MEASURENONE") else {"usage": usage}
        if request.get("stream"):
            result["object"] = "chat.completion.chunk"
            result["choices"] = [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]
            body = f"data: {json.dumps(result)}\n\n".encode()
            result["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
            result.update(metrics)
            body += f"data: {json.dumps(result)}\n\ndata: [DONE]\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.split(b"\n\n")[0] + b"\n\n" if name == "CUT" else body)
            return
        result["choices"] = [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]
        result.update(metrics)
        self.reply(200, result)


def fixture_config(port: int) -> dict[str, Any]:
    return {
        "model": {"provider": "mock", "default": "main"},
        "providers": {"mock": {
            "api": f"http://127.0.0.1:{port}/v1", "name": "Mock", "api_mode": "chat_completions",
            "key_env": "MOA_FIXTURE_KEY", "models": {name: {} for name in ("alpha", "beta", "main")},
            "context_length": 64000,
        }},
        "moa": {"default_preset": "lab", "presets": {"lab": {
            "enabled": True, "reference_models": [{"provider": "mock", "model": "alpha", "enabled": True}],
            "aggregator": {"provider": "mock", "model": "main"}, "reference_timeout": 2,
        }}},
        "plugins": {"enabled": ["true-moa"], "entries": {"true-moa": {"settings": {"custom_retries": 1}}}},
    }


def _configure(folder: Path, port: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text(json.dumps(fixture_config(port)), encoding="utf-8")


def _exercise() -> None:
    started = time.perf_counter()
    folder = Path(os.environ["HERMES_HOME"])
    if os.environ.get("HERMES_TEST_ISOLATION") != str(folder):
        raise RuntimeError("Use the isolated HTTP runner")
    logging.disable(logging.WARNING)
    os.environ["MOA_FIXTURE_KEY"] = "local-test-credential"
    # Windows creates a private loopback socket pair for the asyncio event loop.
    loop = asyncio.new_event_loop()
    server = Provider()
    port = server.server_port

    def loopback_only(event: str, args: tuple[Any, ...]) -> None:
        if event in {"socket.gethostbyname", "socket.gethostbyaddr", "socket.sendto"}:
            raise PermissionError(event)
        if event in {"socket.connect", "socket.getaddrinfo"}:
            host, target = args[1][:2] if event == "socket.connect" else args[:2]
            if host not in ("127.0.0.1", b"127.0.0.1") or int(target) != port:
                raise PermissionError("Only the fixture server can be contacted")

    sys.addaudithook(loopback_only)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        passed, failures = _run_cases(server, folder, loop, started)
    finally:
        loop.close()
        server.release_timeout.set()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
    if failures:
        print(f"{len(failures)} FAILED: " + ", ".join(failures), file=sys.__stdout__)
        raise AssertionError(f"{len(failures)} HTTP acceptance group(s) failed: {', '.join(failures)}")
    print(f"{passed} passed, 0 skipped", file=sys.__stdout__)


def _concurrent_writer() -> None:
    from true_moa import offline, state

    assert os.environ["HERMES_TEST_ISOLATION"] == os.environ["HERMES_HOME"]
    sys.addaudithook(offline.deny_network)
    from hermes_cli import plugins_state

    lock = plugins_state._locked_plugin_state

    def before_lock(path):
        print("ready", file=sys.__stdout__, flush=True)
        assert sys.stdin.readline().strip() == "commit"
        return lock(path)

    with patch.object(plugins_state, "_locked_plugin_state", before_lock):
        state.save_preset("lab", {"max_elapsed_s": 62})
        state.save_preset("second", {"custom_retries": 4})
        state.inherit_preset_fields("lab", ["cooldown_s"])
        state.save_preset("lab", {}, reset=True)


def _check_interleaved_updates(package: Any) -> None:
    script = "import runpy; runpy.run_path('tests/http_acceptance.py')['_concurrent_writer']()"
    with subprocess.Popen(
        [sys.executable, "-S", "-B", "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=ROOT,
    ) as child, ThreadPoolExecutor(max_workers=1) as reader:
        assert child.stdout and child.stdin
        try:
            simultaneous = (
                ("lab", {"cooldown_s": 23}), ("lab", {"max_wait_budget_s": 17}),
                ("lab", {"adaptive_max_interval": 6}), ("second", {"cooldown_s": 19}),
            )
            for index, (preset, changes) in enumerate(simultaneous):
                assert reader.submit(child.stdout.readline).result(timeout=15).strip() == "ready"
                snapshot = json.loads(package.state.resolve_state_path().read_text(encoding="utf-8"))
                if index:
                    lab = package.state.overrides_for("lab", snapshot)
                    assert lab["max_elapsed_s"] == 62
                    if index < 3:
                        assert lab["cooldown_s"] == 23
                    else:
                        assert "cooldown_s" not in lab and lab["adaptive_max_interval"] == 6
                    if index >= 2:
                        assert lab["max_wait_budget_s"] == 17
                        assert package.state.overrides_for("second", snapshot) == {"custom_retries": 4}
                package.state.save_preset(preset, changes)
                child.stdin.write("commit\n")
                child.stdin.flush()
                if preset == "second":
                    assert child.wait(timeout=15) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert package.state.load()["preset_overrides"] == [{"name": "second", "settings": {"custom_retries": 4, "cooldown_s": 19}}]
    package.state.save_preset("second", {}, reset=True)


def _strategic_cases(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop
    from tools.registry import registry

    hooks = sys.modules[package.__name__ + ".checkpoints"]

    def before(**event: Any) -> Any:
        replies = manager.invoke_hook("pre_tool_call", **event)
        return next((row for row in replies if isinstance(row, dict) and row.get("action") == "block"), None)

    def proof(target: str = "a") -> dict[str, str]:
        return {"role": "tool", "name": "ci_check", "tool_call_id": f"proof-{agent._current_turn_id}-{target}",
                "content": json.dumps({"commit": target * 40, "tests": "passed", "ci": True})}

    agent = SimpleNamespace(session_id="strategic", _current_turn_id="one", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 4, "custom_retries": 1,
        "review_before_release": True, "review_after_release": True,
    })
    rows = [{"role": "user", "content": "TASK_STRATEGIC Check this build."}]
    client.create(messages=rows)
    assert [row["model"] for row in server.posts["STRATEGIC"]] == ["main"]
    args = {"question": "Are these options equivalent?", "options": "A or B"}
    for _ in range(2):
        value = registry.dispatch("true_moa_consult", args, session_id=agent.session_id, scope=manager.scope_key)
        answer = json.loads(value)
        assert answer["verdict"] == "APPROVE" and answer["remaining"] == 3, answer
    success("Strategic routine worker and deduplicated consultation via Hermes registry")
    release = {"tool_name": "create_release", "args": {"tag_name": "fixture", "target_commitish": "a" * 40},
               "session_id": agent.session_id, "turn_id": "one", "tool_call_id": "event"}
    client.prepare([*rows, proof()])
    assert before(**release) is None
    receipt = {"published": True, "release_id": "real-fixture", "ci": "success", "commit": "a" * 40, "tag_name": "fixture"}
    manager.invoke_hook("post_tool_call", **release, status="ok", result=receipt)
    manager.invoke_hook("post_tool_call", **release, status="ok", result=receipt)
    requests = [row["messages"] for row in server.posts["STRATEGIC"] if row["model"] == "alpha"]
    assert len(requests) == 3
    assert all("independent technical reviewer" in str(messages) for messages in requests)
    assert "real-fixture" in str(requests[-1]) and "fixture checksum" not in str(requests[-1])
    assert "after_release" in str(requests[-1]) and "options equivalent" not in str(requests[-1])
    success("Strategic independent review after a confirmed mock release")
    agent._current_turn_id = "two"
    client.create(messages=[{"role": "user", "content": "TASK_STRATEGICBLOCK Check a build."}, proof()])
    release.update(turn_id="two")
    blocked = before(**release)
    assert blocked["action"] == "block" and "BLOCK" in blocked["message"]
    hooks.after(**release, status="blocked", result=receipt)
    assert len(server.posts["STRATEGICBLOCK"]) == 2
    success("Strategic blocking verdict stops release without any post-review")
    package.state.save_preset("lab", {"simulate_advisor": True})
    agent._current_turn_id = "three"
    result = client.prepare([{"role": "user", "content": "TASK_STRATEGICSIM Review architecture"}])
    assert "SIMULATED" in result["guidance"] and "estimated_input_tokens" in result["guidance"]
    assert before(**dict(release, turn_id="three"))["action"] == "block"
    assert "STRATEGICSIM" not in server.posts
    success("Strategic simulation estimates input and cannot authorize a release")
    package.state.save_preset("lab", {"simulate_advisor": False, "advisor_budget": 1, "custom_retries": 2})
    agent._current_turn_id = "four"
    failed = client.prepare([{"role": "user", "content": "TASK_EMPTY Review architecture"}])
    assert "BUDGET" in str(failed["guidance"]), failed.get("guidance")
    assert before(**dict(release, turn_id="four"))["action"] == "block"
    success("Strategic budget stops before an extra retry or release")
    agent._current_turn_id = "five"
    rows = [{"role": "user", "content": "TASK_STRATEGICERROR Find the error."}]
    raw = "x" * 2500 + "\nAssertionError: broken hash\n" + "y" * 2500
    for index in range(2):
        rows.append({"role": "assistant", "content": "PRIVATE_WORKER_CONCLUSION"})
        rows.append({"role": "tool", "content": json.dumps({"exit_code": 1, "output": raw})})
        client.prepare(rows)
        assert len(server.posts.get("STRATEGICERROR", [])) == index
    messages = str(server.posts["STRATEGICERROR"][0]["messages"])
    assert "broken hash" in messages and "PRIVATE_WORKER_CONCLUSION" not in messages and "repeated_failure" in messages
    assert "APPROVE" in client.prepare(rows)["guidance"] and len(server.posts["STRATEGICERROR"]) == 1
    success("Strategic repeated error keeps the middle of long logs and ignores the worker conclusion")
    totals = package.report.summary()["strategic"]
    assert totals["calls"] == 6 and totals["findings"] == 1, totals
    assert "PRIVATE_WORKER_CONCLUSION" not in str(totals)
    recent = totals["recent"][0]
    assert recent["task_input_tokens"] == 45 and recent["task_output_tokens"] == 3, (recent, server.posts["STRATEGICERROR"][0].get("stream"))
    package.state.save_preset("lab", {"advisor_budget": 5, "custom_retries": 1})
    agent._current_turn_id = "six"
    goal = {"role": "user", "content": "TASK_STRATEGICTARGET Check a release."}
    client.prepare([goal, proof()])
    release.update(turn_id="six")
    assert "NEED_IMMUTABLE_TARGET" in before(**dict(release, args={"tag": "latest"}))["message"]
    assert "STRATEGICTARGET" not in server.posts
    assert before(**release) is None
    manager.invoke_hook("post_tool_call", **release, status="error", result={"error": "not published"})
    assert len(server.posts["STRATEGICTARGET"]) == 1
    release["args"]["target_commitish"] = "b" * 40
    assert "NEED_EVIDENCE" in before(**release)["message"]
    client.prepare([goal, proof("b")])
    assert before(**release) is None
    assert len(server.posts["STRATEGICTARGET"]) == 2
    manager.invoke_hook("post_tool_call", **release, status="ok", result={"draft": True, "html_url": "fixture"})
    assert len(server.posts["STRATEGICTARGET"]) == 2
    success("Strategic target changes invalidate approvals and failed or draft releases skip review")
    final = dict(receipt, commit="b" * 40)
    for index, mismatch in enumerate(({"status": "queued"}, {"state": "pending"}, {"status": "failed"},
                                      {"tag_name": "other"}, {"commit": "a" * 40}, {"published": False})):
        attempt = dict(release, tool_call_id=f"mismatch-{index}")
        assert before(**attempt) is None
        manager.invoke_hook("post_tool_call", **attempt, status="ok", result={**final, **mismatch})
        assert package.report.summary()["strategic"]["recent"][0]["outcome"] == "UNCONFIRMED"
    assert len(server.posts["STRATEGICTARGET"]) == 2
    success("Queued, conflicting and incomplete receipts release the reservation and remain unconfirmed")
    agent._current_turn_id = "seven"
    client.prepare([{"role": "user", "content": "TASK_PLAINTEXT Review this build."}, proof("b")])
    assert "INVALID" in before(**dict(release, turn_id="seven"))["message"]
    success("Strategic malformed review cannot approve a release")
    client.consume_reference_usage()
    agent._current_turn_id = release["turn_id"] = "accounting"
    release["args"]["target_commitish"] = "a" * 40
    goal = {"role": "user", "content": "TASK_STRATEGICCOST Review architecture"}
    measured = []

    def meter() -> None:
        usage, _ = client.consume_reference_usage()
        measured.append((usage.input_tokens, usage.output_tokens))

    client.prepare([goal])
    meter()
    client.prepare([goal, proof()])
    for _ in range(2):
        value = registry.dispatch("true_moa_consult", args, session_id=agent.session_id, turn_id="accounting", scope=manager.scope_key)
        assert json.loads(value)["verdict"] == "APPROVE"
    meter()
    assert before(**release) is None
    meter()
    agent._current_turn_id = "next"
    client.prepare([{"role": "user", "content": "TASK_STRATEGICNEXT List files."}])
    for _ in range(2):
        manager.invoke_hook("post_tool_call", **release, status="ok", result=receipt)
    meter()
    recent = package.report.summary()["strategic"]["recent"][0]
    assert measured == [(45, 3)] * 4 and len(server.posts["STRATEGICCOST"]) == 4
    assert (recent["task_input_tokens"], recent["task_output_tokens"]) == (180, 12)
    assert "error" in json.loads(hooks.consult(args, session_id=agent.session_id))
    success("Hermes usage includes consultation, both release checks and a late receipt exactly once")
    goal = {"role": "user", "content": "TASK_STRATEGICNEXT List files."}
    replay = dict(release, turn_id="next", tool_call_id="replay")
    client.prepare([goal, proof()])
    assert before(**replay) is None
    manager.invoke_hook("post_tool_call", **replay, status="ok", result=receipt)
    assert len(server.posts["STRATEGICNEXT"]) == 1
    failure = {"role": "tool", "content": "AssertionError: smoke test"}
    read = {"role": "tool", "content": "read OK"}
    for pair in ((failure, read), (read, failure)):
        client.prepare([goal, proof(), *pair])
    assert len(server.posts["STRATEGICNEXT"]) == 2 and "smoke test" in str(server.posts["STRATEGICNEXT"][-1])
    success("Receipt reuse across turns and one independent review of fresh smoke evidence")

    baseline = package.report.summary()["strategic"]
    for step, checks in enumerate((
        {"smoke": "failed", "install": "passed"}, {"smoke": "failed"}, {"install": "passed"}, {"upgrade": "passed"},
        {"smoke": "passed"}, {"smoke": "failed"}, {"smoke": "failed"}, {"smoke": "passed"},
    )):
        agent._current_turn_id = f"followup-{step}"
        goal = {"role": "user", "content": "TASK_STRATEGICFOLLOWUP Check this release"}
        result = {"role": "tool", "tool_call_id": f"follow-{step}",
                  "content": json.dumps({"tag": "fixture", "commit": "a" * 40, **checks})}
        guidance = client.prepare([goal, result])["guidance"]
        assert len(server.posts["STRATEGICFOLLOWUP"]) == (1, 1, 2, 3, 4, 5, 5, 6)[step]
        assert ("smoke still failing" in guidance) == (step not in (4, 7)), (step, guidance)
        totals = package.report.summary()["strategic"]
        assert totals["findings"] - baseline["findings"] == (1 if step < 5 else 2)
        assert totals.get("resolved", 0) - baseline.get("resolved", 0) == (0, 0, 0, 0, 1, 1, 1, 2)[step]
        if step == 5:
            agent._current_turn_id = "unrelated"
            idle = client.prepare([{"role": "user", "content": "List files"}])
            assert "smoke still failing" in idle["guidance"]
    success("Installation and upgrade approvals preserve open smoke objections")
    success("A recurring smoke failure opens a new review while consecutive duplicates reuse it")

    agent._current_turn_id = "mixed"
    goal = {"role": "user", "content": "TASK_STRATEGICMIXED Check this release"}
    passed = {"role": "tool", "content": json.dumps({"tag": "fixture", "commit": "a" * 40, "install": "passed"})}
    log = {"role": "tool", "content": "AssertionError: upgrade data format"}
    client.prepare([goal, passed])
    previous = len(server.posts.get("STRATEGICMIXED", []))
    for pair in ((passed, log), (log, passed)):
        client.prepare([goal, *pair])
    mixed = server.posts.get("STRATEGICMIXED", [])
    assert len(mixed) == previous + 1 and "upgrade data format" in str(mixed[-1]["messages"])
    success("A structured check and a later tool failure retain the failure in both orders")
    errors = [{"role": "tool", "content": f"AssertionError: component {idx}"} for idx in range(4)]
    client.prepare([goal, passed, *errors])
    client.prepare([goal, passed, *errors, log])
    assert len(mixed) == previous + 3 and "upgrade data format" in str(mixed[-1]["messages"])
    success("The latest error reaches the reviewer after four earlier errors")
    agent._current_turn_id = "packed"
    long_log = "ừ" * 5000 + "\nAssertionError: checksum mismatch\n" + "ỗ" * 5000
    raw = json.dumps({"exit_code": "x" * 15000, "output": {"log": long_log}})
    packet_task = {"role": "user", "content": "TASK_STRATEGICBYTES " + "ự" * 1600}
    client.prepare([packet_task, {"role": "tool", "content": raw}])
    messages = server.posts["STRATEGICBYTES"][0]["messages"]
    assert sum(len(m["content"].encode()) for m in messages) <= 8192
    assert "checksum mismatch" in str(messages) and "omitted" in str(messages) and "xxxx" not in str(messages)
    success("Nested UTF-8 evidence retains the failure and stays within the advisor byte limit")
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    assert "error" in json.loads(hooks.consult(args, session_id=agent.session_id))
    hooks.strategic.close(agent.session_id)

    agent.session_id = "ordinary-ci"
    agent._current_turn_id = "retry"
    ci_task = {"role": "user", "content": "TASK_STRATEGICCI Check the build."}
    ci_job = {"role": "tool", "content": json.dumps({"check_id": "test-job", "success": True, "commit": "a" * 40})}
    repeated = [{"role": "tool", "content": f"1 failed in {duration}s"} for duration in (1, 2)]
    for _ in range(2):
        client.prepare([ci_task, ci_job, *repeated])
    assert len(server.posts["STRATEGICCI"]) == 1 and "repeated_failure" in str(server.posts["STRATEGICCI"][0])
    success("An ordinary CI check ID keeps the repeated-failure consultation")
    manager.invoke_hook("on_session_end", session_id=agent.session_id)

    agent.session_id = "release-validation"
    agent._current_turn_id = "preflight"
    event = dict(release, session_id=agent.session_id, turn_id="preflight", tool_call_id="first",
                 args={"tag_name": "fixture", "target_commitish": "a" * 40})
    goal = {"role": "user", "content": "TASK_STRATEGICCHECK Check the package."}

    def tool(**fields: Any) -> dict[str, str]:
        return {"role": "tool", "name": "ci_check", "content": json.dumps(fields)}

    checks = {"commit": "a" * 40, "tests": True, "ci": True}
    for signal in ({"status": "running"}, {"conclusion": "failure"}, {"state": "queued"}, {"success": False},
                   {"status": "cancelled"}, {"exit_code": 1}, {"draft": True}, {"published": False}):
        for wrapped in (tool(output=json.dumps({**checks, **signal}), exit_code=0), tool(stdout=checks, **signal)):
            client.prepare([goal, wrapped])
            assert "NEED_EVIDENCE" in before(**event)["message"]
    assert "STRATEGICCHECK" not in server.posts
    success("Incomplete and conflicting signals in either evidence layer stop approval before dispatch")

    original = dict(tool(**checks), tool_call_id="old")
    client.prepare([goal, original])
    unseen = dict(original, tool_call_id="unseen")
    terminal = dict(event, tool_name="ci_check", args={}, tool_call_id="unseen")
    for status in ("cancelled", "error"):
        manager.invoke_hook("post_tool_call", **dict(terminal, tool_call_id=status), status=status, result=checks)
        client.prepare([goal, dict(original, tool_call_id=status)])
        assert "NEED_EVIDENCE" in before(**event)["message"]
    agent._current_turn_id = "sibling"
    client.prepare([goal])
    agent._current_turn_id = "preflight"
    manager.invoke_hook("post_tool_call", **dict(terminal, turn_id="", tool_call_id="unassigned"), result=checks)
    manager.invoke_hook("post_tool_call", **terminal, status="ok", result=checks)
    manager.invoke_hook("post_tool_call", **dict(event, tool_name="write_file", args={}, tool_call_id="write"), status="ok")
    ci = tool(commit="a" * 40, ci=True)
    tests = tool(commit="a" * 40, tests=True)
    for rows in ([original, proof("b")], [original, ci], [original, tests], [original], [unseen],
                 [dict(original, tool_call_id="unassigned")]):
        client.prepare([goal, *rows])
        assert "NEED_EVIDENCE" in before(**event)["message"]
    assert "STRATEGICCHECK" not in server.posts
    agent._current_turn_id = "sibling"
    client.prepare([goal, unseen])
    assert "NEED_EVIDENCE" in before(**dict(event, turn_id="sibling"))["message"]
    assert "STRATEGICCHECK" not in server.posts
    success("Cancelled, failed, unassigned and copied tool results cannot supply stale evidence")
    agent._current_turn_id = "preflight"
    manager.invoke_hook("post_tool_call", **dict(terminal, tool_call_id="fresh"), result=checks)
    client.prepare([goal, original, dict(unseen, tool_call_id="fresh")])
    manager._hooks["post_tool_call"].remove(hooks.after)
    try:
        assert "INCOMPLETE_HOOKS" in before(**event)["message"] and "STRATEGICCHECK" not in server.posts
    finally:
        for _ in range(2):
            assert package.install(force=True)["ok"]
    assert manager.iter_hook_callbacks("post_tool_call").count(hooks.after) == 1
    assert before(**event) is None
    success("A write invalidates both checks and a lost hook blocks before reserving calls")

    package.state.save_preset("lab", {"review_after_release": False})
    client.prepare([goal])
    active = hooks.strategic.current(agent.session_id, agent._current_turn_id)
    assert active.group.active_release and not active.claims
    assert "RELEASE_IN_PROGRESS" in before(**dict(event, tool_call_id="second"))["message"]
    manager.invoke_hook("post_tool_call", **event, status="ok", result=receipt)
    history = package.report.summary()["strategic"]["recent"]
    assert len(server.posts["STRATEGICCHECK"]) == 1
    assert history[0]["outcome"] == "UNCONFIRMED" and history[0]["reason"] == "POLICY_CHANGED"
    assert history[0]["turn"] != history[1]["turn"] and history[0]["task"] == history[1]["task"]
    assert (history[0]["task_calls"], history[0]["task_input_tokens"], history[0]["task_output_tokens"]) == (1, 45, 3)
    package.state.save_preset("lab", {"review_after_release": True})
    success("Disabling review before the receipt cancels the reservation and retains measured usage")

    for target, number in (("a", 21), ("b", 22)):
        agent._current_turn_id = target
        publish = dict(event, turn_id=target, tool_call_id=target, args=dict(event["args"], target_commitish=target * 40))
        client.prepare([goal, proof(target)])
        assert before(**publish) is None
        other = dict(publish, tool_call_id="blocked-" + target)
        assert "RELEASE_IN_PROGRESS" in before(**other)["message"]
        manager.invoke_hook("post_tool_call", **other, status="blocked")
        result = dict(receipt, release_id=number, commit=target * 40, smoke="passed", ci={"details": "kiểm tra " * 300},
                      html_url="https://example.invalid/" + "x" * 1600)
        manager.invoke_hook("post_tool_call", **publish, status="ok", result=result)
        packet = server.posts["STRATEGICCHECK"][-1]["messages"]
        assert "after_release" in str(packet) and sum(len(m["content"].encode()) for m in packet) <= 8192
    success("Confirmation keeps the full target for nested multilingual receipts with long fields")
    success("A blocked second operation preserves the first call's post-release reservation")

    agent._current_turn_id = "delivery"
    ready = client.prepare([goal])
    baseline = package.report.summary()["strategic"]
    follow = {"role": "user", "content": "TASK_STRATEGICPAIR Check installation."}
    source = {"commit": "a" * 40, "tag": "fixture", "release_id": 21}
    first = tool(**source, smoke="failed")
    second = tool(commit="b" * 40, tag="fixture", release_id=22, install="passed")
    for index, pair in enumerate(((first, second), (second, first))):
        agent._current_turn_id = f"pair-{index}"
        tagged = [dict(item, tool_call_id=f"pair-{index}-{pos}") for pos, item in enumerate(pair)]
        paired = client.prepare([follow, *tagged])
        guidance = paired["guidance"]
        assert "smoke still failing" in guidance and len(server.posts["STRATEGICPAIR"]) == 2
        assessment = json.loads(guidance.split("\n")[-1])
        by_id = {item["release_id"]: item for item in assessment["assessments"]}
        assert assessment["verdict"] == "BLOCK" and by_id[22]["verdict"] == "ESCALATE"
        assert by_id[22]["reviews"][0] == {"verdict": "ESCALATE", "evidence": "confirm destination",
                                           "impact": "delivery", "action": "check artifact"}
    packets = [json.loads(row["messages"][-1]["content"]) for row in server.posts["STRATEGICPAIR"]]
    assert {json.loads(p["observed"])["release_id"] for p in packets} == {21, 22}
    agent._current_turn_id = "delivery"
    client.create(messages=[goal], _moa_prepared_request=ready)
    assert [row["model"] for row in server.posts["STRATEGICCHECK"]] == ["alpha"] * 5 + ["main"]
    assert "smoke still failing" in str(server.posts["STRATEGICCHECK"][-1]["messages"])
    success("Both targets are reviewed once and late objections reach an already prepared worker")
    old = dict(event, turn_id="a", tool_call_id="a")
    replayed = dict(receipt, release_id=21, smoke="passed", html_url="https://example.invalid/replay")
    manager.invoke_hook("post_tool_call", **old, status="ok", result=replayed)
    manager.invoke_hook("post_tool_call", **old, status="ok", result=dict(replayed, release_id=99))
    assert "ALREADY_CONFIRMED" in before(**old)["message"]
    historical = dict(tool(**replayed), tool_call_id="a")
    agent._current_turn_id = "a"
    assert "smoke still failing" in client.prepare([goal, historical])["guidance"]
    assert len(server.posts["STRATEGICCHECK"]) == 6
    success("Receipt replays in callbacks and tool history cannot clear later objections")

    for index, fields in enumerate(({"install": "passed"}, {"status": "failed", "smoke": "passed"})):
        agent._current_turn_id = f"partial-{index}"
        assert "smoke still failing" in client.prepare([follow, tool(**source, **fields)])["guidance"]
        assert package.report.summary()["strategic"].get("resolved", 0) == baseline.get("resolved", 0)
    assert len(server.posts["STRATEGICPAIR"]) == 3
    conflict = {"role": "user", "content": "TASK_STRATEGICLOGS Verify delivery."}
    error = "AssertionError: smoke still broken"
    passed_smoke = tool(**source, smoke="passed")
    for index, rows in enumerate((
        [tool(**source, smoke="passed", output=error, exit_code=0)],
        [tool(**source, smoke="passed", stdout="done", stderr=error)],
        [tool(output={**source, "smoke": "passed", "log": error})],
        [passed_smoke, {"role": "tool", "content": error}, passed_smoke],
    )):
        agent._current_turn_id = f"conflict-{index}"
        guidance = client.prepare([conflict, *rows])["guidance"]
        assert "NEED_EVIDENCE" in guidance and "smoke still failing" in guidance
        assert error in str(server.posts["STRATEGICLOGS"][-1]["messages"])
    success("Passing status with an error stays unresolved even when the advisor approves")
    running = tool(**source, smoke="passed", status="running")
    for index, rows in enumerate(([running, dict(passed_smoke, tool_call_id="repair")],
                                  [dict(first, tool_call_id="regression"), failure],
                                  [dict(passed_smoke, tool_call_id="retry")])):
        agent._current_turn_id = f"repair-{index}"
        guidance = client.prepare([follow, *rows])["guidance"]
        assert "UNCONFIRMED" not in guidance and ("smoke still failing" in guidance) == (index == 1)
        if index == 0:
            agent._current_turn_id = "pair-1"
            client.create(messages=[follow, second, first], _moa_prepared_request=paired)
            delivered = server.posts["STRATEGICPAIR"][-1]
            assert delivered["model"] == "main" and "smoke still failing" not in str(delivered["messages"])
            assert "confirm destination" in str(delivered["messages"])
        if index == 1:
            package.state.save_preset("lab", {"advisor_budget": 6, "max_elapsed_s": 18})
    success("Prepared guidance drops resolved primary objections and new budgets preserve the receipt")
    totals = package.report.summary()["strategic"]
    assert totals["findings"] - baseline["findings"] == totals["resolved"] - baseline.get("resolved", 0) == 2
    success("Stale or conflicting smoke results cannot resolve an objection and a matching log counts once")

    database = tool(**source, check_id="database", error="AssertionError: migrate data before smoke test")
    for index, pair in enumerate(((database, first), (first, database))):
        agent._current_turn_id = f"both-checks-{index}"
        task = {"role": "user", "content": "TASK_STRATEGICBLOCK Check delivery."}
        client.prepare([task, *(dict(item, tool_call_id=f"measure-{index}-{i}") for i, item in enumerate(pair))])
        assert package.report.summary()["strategic"]["findings"] == totals["findings"] + 2
    for index, fields in enumerate(({"smoke": "passed"}, {"check_id": "other", "success": True},
                                    {"check_id": "database", "success": True})):
        agent._current_turn_id = f"named-check-{index}"
        task = {"role": "user", "content": "TASK_STRATEGICLOG Check delivery."}
        client.prepare([task, dict(tool(**source, **fields), tool_call_id=f"success-{index}")])
        current = package.report.summary()["strategic"]
        assert current["findings"] == totals["findings"] + 2
        assert current["resolved"] == totals["resolved"] + 1 + int(index == 2)
    assert "database" in str(server.posts["STRATEGICLOG"][-1]["messages"])
    success("Only a successful repeat of the named check resolves its independent log error")
    for index in range(16):
        agent._current_turn_id = f"age-{index}"
        client.prepare([goal])
    assert "NO_UNIQUE_RECEIPT" in client.prepare([follow, first])["guidance"]
    assert Counter(row["model"] for row in server.posts["STRATEGICPAIR"]) == {"alpha": 6, "main": 1}
    success("An evicted receipt leaves an explicit incomplete assessment")
    agent._current_turn_id = "proof-before-classic"
    client.prepare([goal, proof()])
    package.state.save_preset("lab", {"advisor_mode": "classic", "adaptive_fanout": True})
    classic_goal = {"role": "user", "content": "TASK_CLASSICJSON Verify this build."}
    for turn_id in ("c1", "c2"):
        agent._current_turn_id = turn_id
        client.prepare([classic_goal])
    for turn_id in ("c1", "c2"):
        assert before(**dict(event, turn_id=turn_id)) is None
    write = dict(event, tool_name="write_file", args={}, tool_call_id="edit", turn_id="c1")
    manager.invoke_hook("post_tool_call", **write, status="ok")
    package.state.save_preset("lab", {"advisor_mode": "strategic"})
    assert "NEED_EVIDENCE" in before(**dict(event, turn_id="proof-before-classic"))["message"]
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    package.state.save_preset("lab", {"advisor_mode": "classic", "adaptive_max_interval": 10})
    agent._current_turn_id = "reopened"
    client.prepare([classic_goal])
    client.prepare([classic_goal, tool(exit_code=0, success=True)])
    assert [r["model"] for r in server.posts["CLASSICJSON"]] == ["alpha"] * 3
    overhead = len(tool(exit_code=0, output="")["content"])
    for size in (3999, 4000, 4001, 10000):
        client.prepare([classic_goal, tool(exit_code=0, output="a" * (size - overhead))])
    assert len(server.posts["CLASSICJSON"]) == 3
    failures = (tool(exit_code=1), tool(returncode=-1), tool(success=False), tool(error="disk full"),
                tool(ci=False), tool(tests="failed"), tool(output={"artifact_verified": False}),
                *(tool(exit_code=2, output="a" * (size - overhead)) for size in (3999, 4000, 4001, 10000)),
                tool(output="a" * 10000, exit_code=2), tool(output={"returncode": 1, "log": "a" * 10000}), tool(ok=False))
    for count, failed_job in enumerate(failures, start=4):
        for _ in range(2):
            client.prepare([classic_goal, failed_job])
            assert [r["model"] for r in server.posts["CLASSICJSON"]] == ["alpha"] * count
    assert before(**dict(event, turn_id="reopened")) is None
    package.state.save_preset("lab", {"advisor_mode": "strategic"})
    assert "NO_TURN" in before(**dict(event, turn_id="age-15"))["message"]
    success("Interleaved and reopened Classic turns keep their identity")
    success("Adaptive refreshes each new JSON failure once and reuses successful or replayed results")
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    package.state.save_preset("lab", {}, reset=True)


def _finish_turn(manager: Any, agent: Any) -> None:
    import inspect
    from contextlib import ExitStack
    from types import SimpleNamespace
    from unittest.mock import Mock

    from agent import turn_finalizer
    from hermes_cli import plugins

    agent.max_iterations = 12
    agent.iteration_budget = SimpleNamespace(remaining=11, used=1, max_total=12)
    agent._drain_pending_steer = lambda: None
    agent.clear_interrupt = Mock()
    agent._memory_manager = agent._tool_guardrail_halt_decision = None
    agent._iters_since_skill = agent._iters_since_memory = 0
    agent._skill_nudge_interval = agent._memory_nudge_interval = 0
    agent._memory_enabled = agent._memory_review_enabled = agent._skill_creation_enabled = False
    agent._persist_disabled = agent.verbose_logging = False
    agent.quiet_mode = True
    agent.context_compressor = SimpleNamespace(last_prompt_tokens=0)
    agent._turn_completion_explainer_enabled = lambda: False
    agent._save_trajectory = agent._cleanup_task_resources = agent._persist_session = Mock()
    for field in (*turn_finalizer._SESSION_TOKEN_KEYS, *turn_finalizer._SESSION_COST_KEYS):
        setattr(agent, "session_" + field, 0)
    messages = [{"role": "user", "content": "Check"}, {"role": "assistant", "content": "Done"}]
    kwargs = dict(final_response="Done", api_call_count=1, interrupted=False, failed=False, messages=messages,
                  conversation_history=[], effective_task_id="fixture", turn_id=agent._current_turn_id, user_message="Check",
                  original_user_message="Check", _should_review_memory=False, _turn_exit_reason="text_response(finish)")
    with ExitStack() as stack:
        stack.enter_context(patch.object(plugins, "get_plugin_manager", return_value=manager))
        stack.enter_context(patch.object(manager, "discover_and_load", return_value=None))
        for name in ("_mirror_turn_to_memory", "skill_review_due", "_micro_compact_after_turn"):
            stack.enter_context(patch.object(turn_finalizer, name, return_value=False, create=True))
        if "maybe_prepare" in turn_finalizer.finalize_turn.__code__.co_names:
            stack.enter_context(patch("agent.prepared_compaction.maybe_prepare", return_value=None))
        params = inspect.signature(turn_finalizer.finalize_turn).parameters
        result = turn_finalizer.finalize_turn(agent, **{k: v for k, v in kwargs.items() if k in params})
        assert result["completed"]


def _release_history(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 8, "custom_retries": 1,
        "review_before_release": True, "review_after_release": True,
    })
    session = "retained-reviews"
    agent = SimpleNamespace(session_id=session, _current_turn_id="publish", _interrupt_requested=False,
                            provider="moa", model="lab", base_url=f"http://127.0.0.1:{server.server_port}/v1")
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    task = {"role": "user", "content": "TASK_STRATEGICHISTORY Check the delivery."}
    target = {"commit": "c" * 40, "tag": "fixture"}
    receipt = dict(target, release_id=41, repo="team/demo")
    operation = dict(session_id=session, turn_id="publish", tool_call_id="release", tool_name="create_release", args=target)

    def row(call: str, **fields: Any) -> dict[str, str]:
        return {"role": "tool", "name": "ci_check", "tool_call_id": call, "content": json.dumps({**receipt, **fields})}

    def count() -> int:
        return sum(r["model"] == "alpha" for r in server.posts.get("STRATEGICHISTORY", []))

    old = row("old", tests=True, ci=True)
    failed = row("bad", tests=False, ci=True)
    terminal = dict(operation, tool_name="ci_check", tool_call_id="bad", args={})
    client.prepare([task, old])
    manager.invoke_hook("post_tool_call", **terminal, result=failed["content"], status="ok")
    for records in ([old, failed], [old], [old, row("part", tests=True)], [row("bad", tests=True, ci=True)]):
        client.prepare([task, *records])
        assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == 0
    changed = dict(terminal, tool_call_id="changed")
    manager.invoke_hook("post_tool_call", **changed, result=row("changed", commit="d" * 40, tests=True, ci=True)["content"], status="ok")
    client.prepare([task, row("changed", tests=True, ci=True)])
    assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == 0
    success("A missing failure, partial rerun or conflicting first tool message cannot restore approval")

    early = row("early", install="passed")
    checks = [row("tests", tests=True), row("ci", ci=True)]
    client.prepare([task, early, *checks])
    assert hooks.before(**operation) is None
    manager.invoke_hook("post_tool_call", **operation, status="ok", result=dict(receipt, published=True))
    client.prepare([task, early, *checks])
    assert count() == 2
    success("A smoke measurement preceding the receipt cannot confirm delivery")
    _finish_turn(manager, agent)
    assert hooks.strategic.current(session, "publish") is None and "NO_TURN" in hooks.before(**operation)["message"]
    agent._current_turn_id = "earlier"
    passed = row("passed", smoke="passed")
    pending = client.prepare([task, passed])
    assert count() == 3 and "APPROVE" in pending["guidance"]
    agent._current_turn_id = "later"
    fail_task = {"role": "user", "content": "TASK_STRATEGICFOLLOWUP Check the delivery."}
    before = len(server.posts.get("STRATEGICFOLLOWUP", []))
    for attempt, (log, expected) in enumerate((("A", 1), ("A", 1), ("B", 2)), 1):
        failure = row(f"failed-{attempt}", smoke="failed", stderr=f"AssertionError: smoke issue {log} in {attempt}s")
        assert "smoke still failing" in client.prepare([fail_task, failure])["guidance"]
        assert len(server.posts["STRATEGICFOLLOWUP"]) == before + expected
    assert "smoke issue B" in str(server.posts["STRATEGICFOLLOWUP"][-1]["messages"])
    _finish_turn(manager, agent)
    assert hooks.strategic.current(session, "later") is None
    assert hooks.strategic.current(session, "earlier") is not None
    success("Hermes finalization retires one turn and preserves receipts and distinct failure logs")
    agent._current_turn_id = "earlier"
    client.create(messages=[task, passed], _moa_prepared_request=pending)
    delivered = server.posts["STRATEGICHISTORY"][-1]
    assert delivered["model"] == "main" and "smoke still failing" in str(delivered["messages"])
    assert '"verdict": "APPROVE"' not in str(delivered["messages"])
    for history in ([passed], [], [dict(role="tool", content="ok"), row("", smoke="passed")]):
        assert "smoke still failing" in client.prepare([task, *history])["guidance"] and count() == 3
    success("A later veto supersedes a prepared approval and replayed proof cannot reopen review")
    agent._current_turn_id = "repair"
    for blocked in (row("other", repo="else/demo", smoke="passed"), row("wait", smoke="queued"), row("busy", smoke="running")):
        guidance = client.prepare([task, blocked])["guidance"]
        assert "UNCONFIRMED" in guidance and "smoke still failing" in guidance
    unknown = row("absent", commit="b" * 40, release_id=99, install="passed")
    error = {"role": "tool", "content": "AssertionError: smoke still broken"}
    held = client.prepare([task, row("attempt", smoke="passed"), error, unknown])
    assert "AMBIGUOUS_LOG" in held["guidance"] and count() == 3
    repeated = client.prepare([task, row("attempt", smoke="passed")])
    assert "UNCONFIRMED" in repeated["guidance"] and "smoke still failing" in repeated["guidance"] and count() == 3
    assert "smoke still failing" in client.prepare([task])["guidance"]
    fixed = client.prepare([task, row("new", smoke="passed")])
    assert count() == 4 and "APPROVE" in fixed["guidance"] and "smoke still failing" not in fixed["guidance"]
    replay = client.prepare([task, failure])
    assert count() == 4 and "smoke still failing" not in replay["guidance"]
    success("Receipt scope, pending states and ambiguous logs preserve objections until a fresh recheck")
    agent._current_turn_id = "ci"
    ci = {"role": "tool", "content": json.dumps({"commit": "b" * 40, "check_id": "job", "success": True})}
    failures = [{"role": "tool", "content": f"1 failed in {n}s"} for n in (1, 2)]
    client.prepare([task, ci, *failures])
    assert count() == 5 and "repeated_failure" in str(server.posts["STRATEGICHISTORY"][-1]["messages"])
    success("Ordinary CI failures still consult after a different release")
    agent._current_turn_id = "cancel"
    client.prepare([task, row("proof-after", tests=True, ci=True)])
    incomplete = dict(operation, turn_id="cancel", tool_call_id="delayed")
    assert hooks.before(**incomplete) is None
    owner = hooks.strategic.current(session, "cancel")
    assert owner.remaining == 6
    manager.invoke_hook("on_session_end", session_id=session, turn_id="cancel", interrupted=True)
    manager.invoke_hook("post_tool_call", **incomplete, status="ok", result=dict(receipt, published=True))
    assert owner.remaining == 7 and owner.group.active_release is None and not owner.claims and count() == 6
    assert "NO_TURN" in hooks.before(**incomplete)["message"]
    success("Finalization refunds an interrupted reservation and ignores the delayed receipt")
    agent._current_turn_id = "separate-ci"
    pending_install = row("install", install="queued")
    other_ci = [row(f"ci-{i}", commit="b" * 40, tests=False, exit_code=1, output=f"1 failed in {i}s") for i in (1, 2)]
    for _ in range(2):
        client.prepare([task, pending_install, *other_ci])
    request = json.loads(server.posts["STRATEGICHISTORY"][-1]["messages"][-1]["content"])
    assert count() == 7 and request["stage"] == "repeated_failure" and "b" * 40 in str(request["observations"])
    success("An unrelated CI failure stays separate from a pending installation")

    agent._current_turn_id = "named"
    names = ["lint", "database", "unit", 1, "1"]
    broken = [row(f"job-{i}", check_id=key, error="AssertionError: job") for i, key in enumerate(names)]
    block = {"role": "user", "content": "TASK_STRATEGICBLOCK Check delivery."}
    client.prepare([block, *broken])
    agent._current_turn_id = "idle"
    pending = json.loads(client.prepare([task])["guidance"].split("\n")[-1])
    assert {name for item in pending["open_objections"] for name in item["checks"]} == set(names)
    fixed_jobs = [row(f"fixed-{i}", check_id=key, success=True) for i, key in enumerate(names)]
    package.state.save_preset("lab", {"advisor_budget": 1})
    agent._current_turn_id = "first-batch"
    first = client.prepare([task, *fixed_jobs])
    verdict = json.loads(first["guidance"].split("\n")[-1])
    assert verdict["verdict"] == "BUDGET" and verdict["remaining"] == 0
    assert [item["checks"] for item in verdict["open_objections"]] == [["1"]]
    assert package.report.summary()["strategic"]["recent"][1]["resolved_count"] == 4
    agent._current_turn_id = "second-batch"
    ready = client.prepare([task, *fixed_jobs])
    assert "open_objections" not in ready["guidance"] and count() == 9
    batches = [json.loads(item["messages"][-1]["content"]) for item in server.posts["STRATEGICHISTORY"][-2:]]
    assert [[check["check_id"] for check in batch["named_checks"]] for batch in batches] == [names[:4], names[4:]]
    success("Only submitted check IDs resolve, and the omitted check receives the next available review")
    package.state.save_preset("lab", {"advisor_budget": 8})
    manager.invoke_hook("on_session_end", session_id=session)
    assert hooks.strategic.current(session, "repair") is None
    agent._current_turn_id = "reopened"
    assert "after_release" not in client.prepare([task, row("reopened", smoke="passed")])["guidance"] and count() == 9
    manager.invoke_hook("on_session_end", session_id=session)
    package.state.save_preset("lab", {}, reset=True)


def _build_for_delivery(agent: Any, client: Any, prepared: dict[str, Any]) -> dict[str, Any]:
    from types import SimpleNamespace

    from agent import turn_api_request

    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=client))
    agent.provider = "moa"
    agent.model = "lab"
    agent.api_mode = "chat_completions"
    agent.platform = "cli"
    agent.tools = []
    agent._image_rejecting_models = set()
    agent._force_ascii_payload = False
    agent._empty_content_retries = 0
    agent._use_prompt_caching = False
    agent._reset_stream_delivery_tracking = lambda: None
    agent._reapply_reasoning_echo_for_provider = lambda messages: None
    agent._build_api_kwargs = lambda messages, **kwargs: {"messages": messages}
    agent._dump_api_request_debug = lambda *args, **kwargs: None
    rows = prepared["messages"]
    built = turn_api_request.build_api_request(
        agent, api_messages=rows, _moa_prepared_request=prepared, tools_for_api=[], system_message="",
        messages=rows, original_user_message="Check the build.", approx_tokens=10, total_chars=40,
        retry_count=0, api_call_count=0, api_request_id="test", api_start_time=time.time(),
        effective_task_id="test", turn_id=agent._current_turn_id,
    )
    return built.api_kwargs


def _review_integrity(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 8, "custom_retries": 1,
        "review_before_release": True, "review_after_release": True,
    })
    session = "review-integrity"
    agent = SimpleNamespace(session_id=session, _current_turn_id="first", _interrupt_requested=False,
                            provider="moa", model="lab", base_url=f"http://127.0.0.1:{server.server_port}/v1")
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    task = {"role": "user", "content": "TASK_STRATEGICINTEGRITY Check the build."}
    block = {"role": "user", "content": "TASK_STRATEGICBLOCK Check delivery."}
    target = {"commit": "a" * 40, "tag": "fixture"}
    receipt = dict(target, repo="team/demo", release_id=21)
    operation = dict(session_id=session, turn_id="publish", tool_call_id="release", tool_name="create_release", args=target)

    def row(call: str, **fields: Any) -> dict[str, str]:
        return {"role": "tool", "name": "ci_check", "tool_call_id": call, "content": json.dumps({**receipt, **fields})}

    def count() -> int:
        return sum(r["model"] == "alpha" for records in server.posts.values() for r in records)

    def callback(turn: str, call: str, data: Any, status: str = "ok") -> None:
        manager.invoke_hook("post_tool_call", session_id=session, turn_id=turn, tool_call_id=call,
                            tool_name="ci_check", args={}, result=data, status=status)

    def summary() -> dict[str, Any]:
        return package.report.summary()["strategic"]

    baseline = count()
    first = row("first-proof", tests=True, ci=True)
    client.prepare([task])
    callback("first", "first-proof", first["content"])
    client.prepare([task, first])
    _finish_turn(manager, agent)
    agent._current_turn_id = "publish"
    for proof in (first, {"role": "tool", "content": first["content"]}):
        client.prepare([task, proof])
        assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    success("Keeping or losing a call ID after Hermes finalization cannot renew old evidence")

    for key, status in (("late-ci", "passed"), ("", "success")):
        unmarked = row("", tests=status, ci=status)
        failed_ci = row(key, ci=False, tests=status)
        callback("publish", key, failed_ci["content"])
        for history in ([unmarked, failed_ci], [unmarked]):
            client.prepare([task, *history])
            assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    for prior, newest in (("shown", "inserted"), ("early", "swapped")):
        old = row(prior, tests=True, ci=True)
        error_ci = row(newest, ci=False)
        if prior == "shown":
            client.prepare([task, old])
            client.prepare([task, error_ci, old])
        else:
            callback("publish", newest, error_ci["content"])
            callback("publish", prior, old["content"])
            client.prepare([task, old, error_ci])
        client.prepare([task, old])
        assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    delayed = row("out-of-order", ci=False)
    callback("publish", "out-of-order", delayed["content"])
    prior_pass = row("prior-pass", ci=True, tests=True)
    client.prepare([task, prior_pass])
    for history in ([prior_pass, delayed], [prior_pass]):
        client.prepare([task, *history])
        assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    success("A joint history corrects a pass seen separately before the failure appeared")

    passed = row("rebase-pass", ci=True, tests=True)
    prepared = client.prepare([task, passed])
    rebuilt = client.rebase_prepared_request(prepared, [task, passed, row("rebase-fail", ci=False)])
    client.create(**_build_for_delivery(agent, client, rebuilt))
    assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    success("Rebasing new failure evidence stops publication before an advisor call")

    agent._current_turn_id = "sibling"
    client.prepare([task])
    agent._current_turn_id = "publish"
    client.prepare([task, row("pre-ambiguous", ci=True, tests=True)])
    callback("", "ambiguous", row("ambiguous", ci=False)["content"])
    assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    success("An unassigned failure holds earlier proof while two turns are active")

    for key, payload, status in (("command", row("command", exit_code=1)["content"], "ok"),
                                 ("inner-status", row("inner-status", status="failed")["content"], "ok"),
                                 ("plain", "1 failed in 1s", "ok"), ("", None, "cancelled")):
        latest = dict(first, tool_call_id="valid-" + key)
        client.prepare([task, latest])
        callback("publish", key, payload, status)
        assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
        client.prepare([task, latest])
        assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    success("Callback-only failures and anonymous cancellations require new proof")

    for reason in ("aliases", "cancelled", "retargeted"):
        earlier = row("old-" + reason, tests=True, ci=True)
        later = row(reason, tests=True, ci=True)
        if reason == "aliases":
            later = row(reason, tests=True, ci=True, sha="b" * 40)
        elif reason == "retargeted":
            later = row(reason, tests=True, ci=True, commit="b" * 40)
        client.prepare([task, earlier, later])
        if reason == "cancelled":
            callback("publish", reason, None, "cancelled")
        elif reason == "retargeted":
            callback("publish", reason, row(reason, tests=False)["content"])
        for history in ([earlier], [earlier, row("tests-" + reason, tests=True)]):
            client.prepare([task, *history])
            assert "NEED_EVIDENCE" in hooks.before(**operation)["message"] and count() == baseline
    client.prepare([task, dict(first, tool_call_id="fresh-build")])
    assert hooks.before(**operation) is None and count() == baseline + 1
    published = row("release", published=True)
    manager.invoke_hook("post_tool_call", **operation, status="ok", result=published["content"])
    assert count() == baseline + 2
    success("Conflicting aliases and empty cancellation callbacks require a complete new measurement")

    first_log = row("first-log", error="AssertionError: smoke failed")
    for _ in range(2):
        assert "NEED_EVIDENCE" in client.prepare([task, first_log])["guidance"] and count() == baseline + 3
    success("A scoped error before the first smoke result receives one review")

    agent._current_turn_id = "delivery"
    anonymous = row("", smoke="passed")
    rejected = row("failed", smoke="failed", install="failed")
    callback("delivery", "failed", rejected["content"])
    client.prepare([block, anonymous, rejected])
    assert summary()["recent"][0]["opened_count"] == 2
    baseline = count()
    agent._current_turn_id = "retry-old"
    assert "BLOCK" in client.prepare([task, anonymous])["guidance"] and count() == baseline
    stale = row("before", smoke="passed")
    baseline = count()
    for history in ([stale, published], [stale], [published, stale]):
        assert "BLOCK" in client.prepare([task, *history])["guidance"] and count() == baseline
    success("Removing or repositioning the receipt cannot turn earlier checks into recovery")

    error = "AssertionError: smoke and install broken"
    for call in ("collision", "reversed"):
        duplicate = [row(call, smoke="passed"), row(call, install="passed")]
        if call == "reversed":
            duplicate.reverse()
        held = json.loads(client.prepare([task, *duplicate])["guidance"].split("\n")[-1])
        assert held["verdict"] == "UNCONFIRMED" and count() == baseline
        assert {item["checks"][0] for item in held["open_objections"]} == {"smoke", "install"}
    success("Conflicting rows under one call ID lose authority before either is reviewed")

    incomplete = {"role": "tool", "tool_call_id": "partial-smoke", "content": json.dumps(dict(target, release_id=21, smoke="failed"))}
    attempt = row("first-attempt", smoke="passed")
    for snapshot in ([attempt, incomplete], [attempt]):
        held = json.loads(client.prepare([task, *snapshot])["guidance"].split("\n")[-1])
        assert held["verdict"] == "UNCONFIRMED" and count() == baseline
        assert len(held["open_objections"]) == 2
    success("A failed check with incomplete scope prevents a matching recovery")
    external = row("inline", upgrade="passed", stderr="AssertionError: smoke failed")
    combined = client.prepare([task, row("candidate", smoke="passed"), external])
    result = json.loads(combined["guidance"].split("\n")[-1])
    assert {item["checks"][0]: item["verdict"] for item in result["assessments"]} == {"smoke": "NEED_EVIDENCE", "upgrade": "APPROVE"}
    assert len(result["open_objections"]) == 2 and count() == baseline + 1
    baseline = count()
    success("An inline error follows the check it names across tool rows")

    passed = row("pass", smoke="passed", install="passed")
    partial = {"role": "tool", "tool_call_id": "partial", "content": json.dumps(dict(target, release_id=21, error=error))}
    held = client.prepare([task, passed, partial])
    assert "AMBIGUOUS_LOG" in held["guidance"] and count() == baseline
    ready = client.prepare([task, dict(passed, tool_call_id="again"), row("logs", error=error)])
    verdict = json.loads(ready["guidance"].split("\n")[-1])
    assert verdict["verdict"] == "NEED_EVIDENCE" and count() == baseline + 1
    assert {item["checks"][0] for item in verdict["open_objections"]} == {"smoke", "install"}
    request = json.loads(server.posts["STRATEGICINTEGRITY"][-1]["messages"][-1]["content"])
    assert set(request["conflicts"]) == {"smoke", "install"}
    success("An incomplete log holds recovery and a log naming two checks contradicts both")

    agent._current_turn_id = "repair"
    total = summary().get("resolved", 0)
    repaired = row("repair-smoke", smoke="passed")
    messages = [task, repaired]
    pending = client.prepare(messages)
    decision = json.loads(pending["guidance"].split("\n")[-1])
    assert decision["verdict"] == "APPROVE" and decision["open_objections"][0]["checks"] == ["install"]
    assert summary()["resolved"] == total + 1
    resolved_id, = summary()["recent"][0]["resolved_ids"]
    delayed = row("delayed", upgrade="failed")
    callback("delayed", "delayed", delayed["content"])
    for start in range(0, 65, 24):
        agent._current_turn_id = f"page-{start}"
        jobs = [row(f"test-{i}", check_id=f"job-{i}", success=True) for i in range(start, min(start + 24, 65))]
        assert "APPROVE" in client.prepare([task, *jobs])["guidance"]
    agent._current_turn_id = "delayed"
    baseline = count()
    delayed_review = json.loads(client.prepare([block, delayed])["guidance"].split("\n")[-1])
    assert delayed_review["assessments"][0]["checks"] == ["upgrade"] and count() == baseline + 1
    assert delayed_review["verdict"] == "BLOCK"
    success("A first review of delayed upgrade evidence survives 65 unrelated checks")

    agent._current_turn_id = "pressure"
    old = row("pre-pass", tests=True, ci=True)
    client.prepare([task, old, row("pre-fail", ci=False)])
    for i in range(4120):
        hooks.after("ci_check", {}, result='{"tests": true}', status="ok",
                    session_id=session, turn_id="pressure", tool_call_id=f"roll-{i}")
    baseline = count()
    client.prepare([task, old])
    assert "NEED_EVIDENCE" in hooks.before(**dict(operation, turn_id="pressure", tool_call_id="retry"))["message"]
    agent._current_turn_id = "repair"
    for _ in range(2):
        callback("repair", "repair-smoke", None, "cancelled")
    client.create(messages=messages, _moa_prepared_request=pending)
    delivered = server.posts["STRATEGICINTEGRITY"][-1]
    body = str(delivered["messages"])
    assert delivered["model"] == "main" and "REVOKED_EVIDENCE" in body and "APPROVE" not in body
    assert count() == baseline and summary().get("resolved", 0) == total
    assert summary()["recent"][0]["revoked_id"] == resolved_id
    assert "BLOCK" in client.prepare([task, stale])["guidance"] and count() == baseline
    next_review = client.prepare([task, dict(repaired, tool_call_id="fresh-smoke")])
    assert "APPROVE" in next_review["guidance"] and summary()["resolved"] == total + 1 and count() == baseline + 1
    success("Two late cancellations undo one resolution before delivery even after evidence rolls off")

    agent._current_turn_id = "later-log"
    late_messages = [task, row("confirmed", smoke="passed")]
    original = client.prepare(late_messages)
    assert "APPROVE" in original["guidance"]
    separate = [task, row("new-log", error="AssertionError: smoke broken again")]
    baseline = count()
    for _ in range(2):
        callback("later-log", "new-log", separate[-1]["content"])
    client.create(**_build_for_delivery(agent, client, original))
    sent = server.posts["STRATEGICINTEGRITY"][-1]
    assert sent["model"] == "main" and "REVOKED_EVIDENCE" in str(sent["messages"])
    verdicts = [json.loads(line)["verdict"] for msg in sent["messages"] for line in msg["content"].splitlines()
                if line.startswith('{"true_moa_review":')]
    assert verdicts == ["UNCONFIRMED"]
    assert count() == baseline and summary()["resolved"] == total
    success("Duplicate callbacks withdraw a prepared approval once before history catches up")
    for _ in range(2):
        result = json.loads(client.prepare(separate)["guidance"].split("\n")[-1])
        assert result["verdict"] == "NEED_EVIDENCE" and count() == baseline + 1
        assert {item["checks"][0] for item in result["open_objections"]} == {"smoke", "install", "upgrade"}
    client.create(messages=late_messages, _moa_prepared_request=original)
    sent = server.posts["STRATEGICINTEGRITY"][-1]
    assert sent["model"] == "main" and "NEED_EVIDENCE" in str(sent["messages"]) and summary()["resolved"] == total
    new_proof = row("after-log", smoke="passed")
    for history in ([*separate, new_proof], [task, new_proof]):
        assert "APPROVE" in client.prepare(history)["guidance"] and count() == baseline + 2
        assert summary()["resolved"] == total + 1
    success("A later standalone log corrects prepared guidance until a fresh measurement")

    agent._current_turn_id = "conflicting-approval"
    negative = [task, row("negative", smoke="failed", install="passed")]
    baseline = count()
    for _ in range(2):
        result = json.loads(client.prepare(negative)["guidance"].split("\n")[-1])
        assert result["verdict"] == "NEED_EVIDENCE" and count() == baseline + 1
        assert {item["checks"][0]: item["verdict"] for item in result["assessments"]} == {"smoke": "NEED_EVIDENCE", "install": "APPROVE"}
    last = summary()["recent"][0]
    assert (last["advisor_verdict"], last["outcome"], last["resolved_count"]) == ("APPROVE", "NEED_EVIDENCE", 1)
    success("An approving vote on a failed check only clears the independent passing check")

    agent._current_turn_id = "mixed"
    jobs = [row("lint", check_id="lint", success=True), row("check", check_id="check", error="AssertionError: check")]
    baseline = count()
    opened = summary()["findings"]
    for batch in (jobs, jobs[::-1], jobs):
        decision = json.loads(client.prepare([block, *batch])["guidance"].split("\n")[-1])
        assert {entry["verdict"]: entry["checks"] for entry in decision["assessments"]} == {"BLOCK": ["check"], "UNCONFIRMED": ["lint"]}
        assert count() == baseline + 1 and summary()["findings"] == opened + 1
    success("Replaying a mixed review preserves the exact veto and uses zero additional calls")

    agent._current_turn_id = "repeat"
    failure = {"role": "tool", "tool_call_id": "ci1", "content": "1 failed in 1s"}
    baseline = count()
    client.prepare([task, failure, failure])
    assert count() == baseline
    for _ in range(2):
        client.prepare([task, failure, dict(failure, tool_call_id="ci2", content="1 failed in 2s")])
        assert count() == baseline + 1
    assert "repeated_failure" in str(server.posts["STRATEGICINTEGRITY"][-1]["messages"])
    success("Two independent failing calls trigger a single consultation even when the duration changes")
    manager.invoke_hook("on_session_end", session_id=session)
    package.state.save_preset("lab", {"advisor_budget": 1})
    agent.session_id = "implicit-turn"
    agent._current_turn_id = ""
    current_task = {"role": "user", "content": "TASK_STRATEGICIMPLICIT Compare architecture."}
    prefix = [{"role": "user", "content": "Older request"}, {"role": "assistant", "content": "Done"}]
    baseline = count()
    for history in ([current_task], [*prefix, current_task], [current_task]):
        assert "APPROVE" in client.prepare(history)["guidance"]
        assert count() == baseline + 1 and hooks.strategic.current(agent.session_id).remaining == 0
    for history in ([current_task, prefix[1], current_task], [current_task]):
        assert "APPROVE" in client.prepare(history)["guidance"]
        assert count() == baseline + 2 and hooks.strategic.current(agent.session_id).remaining == 0
    replacement = moa_loop.MoAChatCompletions("lab", agent=agent)
    assert "APPROVE" in replacement.prepare([current_task])["guidance"] and count() == baseline + 2
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    for index in (1, 2):
        identified = dict(current_task, message_id=f"question-{index}")
        client.prepare([identified])
        client.prepare([current_task])
        client.prepare([*prefix, identified])
        assert count() == baseline + 2 + index and hooks.strategic.current(agent.session_id).remaining == 0
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    success("Compaction and missing message IDs preserve the implicit budget across retries")
    baseline = count()
    for turn in ("", "a", "", "a", "b", "a", "b", "a"):
        agent._current_turn_id = turn
        assert "APPROVE" in client.prepare([current_task])["guidance"]
    assert count() == baseline + 2
    agent._current_turn_id = ""
    assert client.prepare([current_task]).get("_true_moa_outage") and count() == baseline + 2
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    success("Restoring a turn ID retains the budget and interleaved turns retain their own reviews")

    agent.session_id = None
    prepared = client.prepare([current_task])
    other = moa_loop.MoAChatCompletions("lab", agent=agent)
    try:
        other.create(messages=[task], _moa_prepared_request=prepared)
    except package.MoaReferenceOutage as exc:
        assert "policy_changed" in exc.labels
    else:
        raise AssertionError("Another client accepted a sessionless Strategic request")
    agent.session_id = ""
    client.create(**_build_for_delivery(agent, client, prepared))
    assert sum(r["model"] == "main" for r in server.posts["STRATEGICIMPLICIT"]) == 1
    package.state.save_preset("lab", {}, reset=True)
    success("A sessionless Strategic request accepts only its original client")


def _review_transitions(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    task = {"role": "user", "content": "TASK_STRATEGICRECHECK Review delivery."}
    veto = {"role": "user", "content": "TASK_STRATEGICBLOCK Review delivery."}
    target = {"commit": "d" * 40, "tag": "fixture"}
    receipt = dict(target, release_id=21, published=True, ci=True, smoke=True)
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 8,
        "review_before_release": True, "review_after_release": True,
    })

    def row(call: str, **fields: Any) -> dict[str, str]:
        return {"role": "tool", "name": "ci_check", "tool_call_id": call, "content": json.dumps(dict(target, release_id=21, **fields))}

    def resolved() -> int:
        return package.report.summary()["strategic"].get("resolved", 0)

    for notify in (False, True):
        session = f"restore-{notify}"
        agent = SimpleNamespace(session_id=session, _current_turn_id="publish", _interrupt_requested=False)
        client = moa_loop.MoAChatCompletions("lab", agent=agent)
        operation = dict(session_id=session, turn_id="publish", tool_name="create_release", args=target, tool_call_id="publish")
        client.prepare([task, row("proof", tests=True, ci=True)])
        assert hooks.before(**operation) is None
        manager.invoke_hook("post_tool_call", **operation, result=receipt, status="ok")
        initial = client.prepare([task])
        error = row("negative", ci=False)
        read = dict(operation, tool_name="ci_check", args={}, tool_call_id="negative")
        manager.invoke_hook("post_tool_call", **read, result=error["content"], status="ok")
        client.create(messages=[task], _moa_prepared_request=initial)
        sent = server.posts["STRATEGICRECHECK"][-1]
        assert sent["model"] == "main"
        review = json.loads(sent["messages"][-1]["content"].splitlines()[-1])
        assert {item["checks"][0]: item["verdict"] for item in review["assessments"]} == {"ci": "UNCONFIRMED", "smoke": "APPROVE"}
        assert "NEED_EVIDENCE" in client.prepare([task, error])["guidance"]
        assert "APPROVE" in client.prepare([task, row("new-ci", ci=True)])["guidance"]
        agent._current_turn_id = "later-tests"
        later = [task, row("again", smoke=True), row("first-tests", tests=False)]
        for _ in range(2):
            outcome = json.loads(client.prepare(later)["guidance"].splitlines()[-1])
            assert {item["checks"][0]: item["verdict"] for item in outcome["assessments"]} == {"smoke": "APPROVE", "tests": "NEED_EVIDENCE"}
        assert "APPROVE" in client.prepare([task, row("new-tests", tests=True)])["guidance"]
        agent._current_turn_id = "veto"
        assert "BLOCK" in client.prepare([veto, row("block", smoke=False)])["guidance"]
        agent._current_turn_id = "replay"
        alias = dict(operation, turn_id="replay", tool_call_id="alias", args=dict(target_commitish=target["commit"], tag_name="fixture"))
        client.prepare([task, row("another-build", ci=True, tests=True)])
        assert hooks.before(**alias) is None
        manager.invoke_hook("post_tool_call", **alias, result=receipt, status="ok")
        assert "BLOCK" in client.prepare([task])["guidance"]
        agent._current_turn_id = "repair"
        baseline = resolved()
        fixed = row("green", smoke=True)
        assert "APPROVE" in client.prepare([task, fixed])["guidance"] and resolved() == baseline + 1
        failed = row("red", smoke=False)
        if notify:
            manager.invoke_hook("post_tool_call", **dict(read, turn_id="repair", tool_call_id="red"), result=failed["content"], status="ok")
        start = len(server.posts["STRATEGICRECHECK"])
        for _ in range(2):
            review = json.loads(client.prepare([task, fixed, failed])["guidance"].splitlines()[-1])
            assert review["verdict"] == "NEED_EVIDENCE" and review["open_objections"][0]["checks"] == ["smoke"]
            assert resolved() == baseline and len(server.posts["STRATEGICRECHECK"]) == start + 1
        log = row("log", stderr="AssertionError: smoke failed")
        if notify:
            client.prepare([task, log])
        assert "APPROVE" in client.prepare([task, log, dict(fixed, tool_call_id="fresh")])["guidance"]
        assert resolved() == baseline + 1
        manager.invoke_hook("on_session_end", session_id=session)
        success(f"CI and smoke retain their own decisions across withdrawal and recovery, callback={notify}")
    package.state.save_preset("lab", {}, reset=True)

def _denied_with_progress(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    routes = sys.modules[package.__name__ + ".routes"]
    messages = [{"role": "user", "content": "TASK_DENIED Review architecture."}]
    for mode in ("classic", "strategic"):
        package.state.save_preset("lab", {"advisor_mode": mode, "advisor_budget": 3, "custom_retries": 3})
        for attached in (False, True):
            session = f"denied-{mode}-{attached}"
            agent = None
            if attached:
                agent = SimpleNamespace(session_id=session, _current_turn_id="denied", _interrupt_requested=False,
                                        provider="moa", model=routes.ExplicitPreset.capture("lab"))
            client = moa_loop.MoAChatCompletions("lab", agent=agent)
            before = package.report.summary()["reference_telemetry"]["calls"]
            start = len(server.posts["DENIED"])
            prepared = client.prepare(messages)
            if mode == "strategic" and not attached:
                assert json.loads(prepared["guidance"].splitlines()[-1])["verdict"] == "UNAVAILABLE"
            else:
                try:
                    client.create(messages=messages, _moa_prepared_request=prepared)
                except package.MoaReferenceOutage as exc:
                    assert exc.attempts == 1
                else:
                    raise AssertionError("Explicit denial reached the worker")
            posts = server.posts["DENIED"][start:]
            assert package.report.summary()["reference_telemetry"]["calls"] == before + 1
            streams = [bool(post.get("stream")) for post in posts]
            expected_streams = ([True], [True, False]) if attached else ([False],)
            assert streams in expected_streams, streams
            assert [post["model"] for post in posts] == ["alpha"] * len(streams)
            manager.invoke_hook("on_session_end", session_id=session)
            success(f"Denied {mode} agent={attached} dispatches=1 HTTP posts={len(posts)} workers=0")
    package.state.save_preset("lab", {}, reset=True)


def _classic_sessions(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    package.state.save_preset("lab", {"advisor_mode": "classic", "adaptive_fanout": True, "adaptive_max_interval": 10})
    agent = SimpleNamespace(session_id="red", _current_turn_id="same-turn", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    task = {"role": "user", "content": "TASK_CLASSICSESSION Verify this build."}
    first = [task, {"role": "tool", "content": "team-red"}]
    second = [task, {"role": "tool", "content": "team-blue"}]
    ready = client.prepare(first)
    client.prepare(first)
    agent.session_id = "blue"
    try:
        client.create(messages=second, _moa_prepared_request=ready)
    except package.MoaReferenceOutage as exc:
        assert "policy_changed" in exc.labels
    else:
        raise AssertionError("Prepared Classic advice crossed sessions")
    assert [r["model"] for r in server.posts["CLASSICSESSION"]] == ["alpha"]
    current = client.prepare(second)
    client.create(messages=second, _moa_prepared_request=current)
    requests = server.posts["CLASSICSESSION"]
    assert [r["model"] for r in requests] == ["alpha", "alpha", "main"]
    assert "team-blue" in str(requests[1]["messages"]) and "team-red" not in str(requests[2]["messages"])
    for session in ("red", "blue"):
        manager.invoke_hook("on_session_end", session_id=session)
    agent.session_id = "mixed-ownership"
    agent._current_turn_id = ""
    client.prepare([task])
    package.state.save_preset("lab", {"advisor_mode": "strategic", "review_before_release": True, "review_after_release": True})
    agent._current_turn_id = "named"
    client.prepare([task])
    hooks = sys.modules[package.__name__ + ".checkpoints"]
    blocked = hooks.before("create_release", {"commit": "b" * 40}, session_id=agent.session_id)
    assert blocked["action"] == "block" and "AMBIGUOUS_TURN" in blocked["message"]
    manager.invoke_hook("on_session_end", session_id=agent.session_id)
    success("An unnamed Classic client cannot claim an ambiguous Strategic release")
    package.state.save_preset("lab", {}, reset=True)
    success("Classic Adaptive refreshes on session change and refuses prepared advice from the old session")


def _usage_coverage(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    for mode in ("classic", "strategic"):
        package.state.save_preset("lab", {"advisor_mode": mode, "custom_retries": 1})
        baseline = package.report.summary()["reference_telemetry"]
        session = "measure-" + mode
        for kind in ("FULL", "NONE", "ZERO", "PART"):
            agent = SimpleNamespace(session_id=session, _current_turn_id=kind, _interrupt_requested=False)
            client = moa_loop.MoAChatCompletions("lab", agent=agent)
            marker = mode.upper() + "MEASURE" + kind
            client.prepare([{"role": "user", "content": f"TASK_{marker} Review architecture."}])
            assert [item["model"] for item in server.posts[marker]] == ["alpha"]
        result = package.report.summary()
        metrics = result["reference_telemetry"]
        fields = ("calls", "usage_calls", "output_calls", "total_input_tokens", "total_output_tokens")
        assert [metrics[key] - baseline[key] for key in fields] == [4, 2, 2, 165, 12]
        assert metrics["reasoning_calls"] - baseline["reasoning_calls"] == 2
        assert metrics["total_reasoning_tokens"] - baseline["total_reasoning_tokens"] == 4
        if mode == "strategic":
            rows = result["strategic"]["recent"][:4]
            assert [item["task_usage_calls"] for item in rows] == [0, 1, 0, 1]
            assert rows[0]["task_input_tokens"] == 120 and "task_output_tokens" not in rows[0]
            assert rows[1]["task_output_tokens"] == 0 and "task_input_tokens" not in rows[2]
            assert [item.get("task_reasoning_tokens") for item in rows] == [None, 0, None, 4]
        manager.invoke_hook("on_session_end", session_id=session)
        success(f"{mode} distinguishes missing, partial and measured zero usage over HTTP")
    package.state.save_preset("lab", {}, reset=True)



def _explicit_cases(server: Provider, package: Any, success: Any, loop: asyncio.AbstractEventLoop) -> None:
    from types import SimpleNamespace

    from agent import moa_loop, turn_request_assembly
    from gateway.config import Platform
    from gateway.run_inbound import GatewayInboundMixin
    from hermes_cli import config, moa_config
    from hermes_cli.model_normalize import normalize_model_for_provider

    profile = config.read_user_config_raw()
    layout = package.gate.status()["layout"]
    expected = os.environ.get("TRUE_MOA_EXPECT_LAYOUT", "")
    assert layout in {"legacy_9", "modern_8"} and (not expected or layout == expected), layout
    profile["moa"]["presets"]["sim"] = dict(profile["moa"]["presets"]["lab"])
    profile["moa"]["default_preset"] = "sim"
    config.save_config(profile, strip_defaults=False)
    package.state.save_preset("lab", {"advisor_mode": "strategic", "custom_retries": 1})
    package.state.save_preset("sim", {"advisor_mode": "strategic", "simulate_advisor": True})
    profile = config.read_user_config_raw()
    saved = moa_config.resolve_moa_preset(profile["moa"])
    profile["moa"]["default_preset"] = "lab"
    config.save_config(profile, strip_defaults=False)
    prompt = "TASK_STRATEGICQUEUE List files"
    for name, selection in (("saved", saved), ("legacy", moa_config._normalize_preset(saved))) if layout == "legacy_9" else ():
        body = json.dumps({"prompt": prompt, "config": selection}).encode()
        _, decoded = moa_config.decode_moa_turn(moa_config.MOA_MARKER_PREFIX + base64.urlsafe_b64encode(body).decode())
        agent = SimpleNamespace(session_id=name, _current_turn_id="queue")
        messages = [{"role": "user", "content": prompt}]
        turn_request_assembly._append_moa_context(agent, messages, decoded, prompt)
        if name == "saved":
            assert "SIMULATED" in str(messages)
        else:
            assert "policy_changed" in str(agent._true_moa_oneshot.outage)
    assert "STRATEGICQUEUE" not in server.posts
    success("A default change cannot dispatch a queued simulation or ambiguous legacy selection")

    class Runner(GatewayInboundMixin):
        def _command_turn_admitted(self, event, key):
            return True

        def _claim_one_turn_restore(self, key):
            pass

        def _session_state(self, key):
            return session

        def _evict_cached_agent(self, key):
            pass

    session = SimpleNamespace(conversation=SimpleNamespace(model_override={}))
    runner = Runner()
    source = SimpleNamespace(platform=Platform.TELEGRAM)
    task = "TASK_STRATEGICGATEWAY List files"
    event = SimpleNamespace(get_command_args=lambda: task, text="/moa " + task, message_id="cmd")
    if "_hm_cmd_moa" in vars(GatewayInboundMixin):
        loop.run_until_complete(runner._hm_cmd_moa(event, source, "key"))
    else:
        from gateway.session_moa_turn import arm_admitted_moa, restore_moa_turn, stamp_moa_turn

        with patch("gateway.session_policy.policy_for_source", return_value=None):
            loop.run_until_complete(runner._hm_cmd_moa(event, source, "key"))
        envelope: dict[str, Any] = {}
        stamp_moa_turn(event, envelope)
        restored = SimpleNamespace()
        restore_moa_turn(json.loads(json.dumps(envelope)), restored)
        arm_admitted_moa(runner, "key", restored)
    model = session.conversation.model_override["model"]
    assert model == "lab" and event.text == task
    for sid, name in (("ordinary", "lab"), ("explicit", model)):
        agent = SimpleNamespace(session_id=sid, _current_turn_id="one", _interrupt_requested=False)
        moa_loop.bind_moa_runtime(agent, normalize_model_for_provider(name, "moa"))
        client = agent.client.chat.completions
        rows = [{"role": "user", "content": task}]
        client.create(messages=rows, _moa_prepared_request=client.prepare(rows))
    assert [row["model"] for row in server.posts["STRATEGICGATEWAY"]] == ["main", "alpha", "main"]
    success("The Gateway command consults once while a routine turn on the same preset works directly")

    if "_hm_cmd_moa" not in vars(GatewayInboundMixin):
        from gateway.session_moa_turn import arm_admitted_moa, restore_moa_turn, stamp_moa_turn

        routes_mod = sys.modules[package.__name__ + ".routes"]

        for case in ("policy_changed", "stripped"):
            marker = "STRATEGIC" + case.upper().replace("_", "")
            drift = f"TASK_{marker} List files"
            event = SimpleNamespace(get_command_args=lambda text=drift: text, text="/moa " + drift, message_id=case)
            with patch("gateway.session_policy.policy_for_source", return_value=None):
                loop.run_until_complete(runner._hm_cmd_moa(event, source, "key"))
            envelope = {}
            stamp_moa_turn(event, envelope)
            wire = json.loads(json.dumps(envelope))
            if case == "stripped":
                assert wire["moa_turn_v1"].pop(routes_mod._SELECTION)
            else:
                package.state.save_preset("lab", {"advisor_mode": "strategic", "custom_retries": 3})
            restored = SimpleNamespace()
            restore_moa_turn(wire, restored)
            arm_admitted_moa(runner, "key", restored)
            agent = SimpleNamespace(session_id=case, _current_turn_id=case, _interrupt_requested=False)
            rows = [{"role": "user", "content": drift}]
            try:
                moa_loop.bind_moa_runtime(
                    agent, normalize_model_for_provider(session.conversation.model_override["model"], "moa"))
                client = agent.client.chat.completions
                client.create(messages=rows, _moa_prepared_request=client.prepare(rows))
            except package.gate.MoaReferenceOutage as exc:
                assert "policy_changed" in exc.labels, exc.labels
            else:
                raise AssertionError(f"queued turn ran after {case}")
            package.state.save_preset("lab", {"advisor_mode": "strategic", "custom_retries": 1})
            assert marker not in server.posts
        success("A queued Gateway turn stops when its saved policy changed or lost its policy stamp")


def _unlocked_interleavings(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    strat = sys.modules[package.__name__ + ".strategic"]
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 6, "custom_retries": 1,
        "review_before_release": True, "review_after_release": True,
    })
    commit = "a" * 40
    target = {"commit": commit, "tag": "v1"}

    def run_paused(marker: str, worker_fn: Any, while_paused_fn: Any) -> Any:
        started_ev, release_ev = threading.Event(), threading.Event()
        with server.lock:
            server.gates[marker] = (started_ev, release_ev)
        box: dict[str, Any] = {}

        def _run() -> None:
            try:
                box["result"] = worker_fn()
            except Exception as exc:
                box["error"] = exc

        thread = threading.Thread(target=_run)
        thread.start()
        try:
            assert started_ev.wait(timeout=10), f"{marker} never reached advisor HTTP"
            while_paused_fn()
        finally:
            release_ev.set()
            thread.join(timeout=15)
            with server.lock:
                server.gates.pop(marker, None)
        assert not thread.is_alive(), f"{marker} worker thread hung"
        return box

    agent = SimpleNamespace(session_id="interleave-stale", _current_turn_id="t1", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    task = {"role": "user", "content": "TASK_STRATEGICSTALE1 Ship release."}
    proof = {"role": "tool", "name": "ci_check", "tool_call_id": "ok-1", "content": json.dumps({**target, "tests": True, "ci": True})}
    client.prepare([task, proof])
    op = dict(tool_name="create_release", args=target, session_id="interleave-stale", turn_id="t1", tool_call_id="rel-1")
    box = run_paused(
        "STRATEGICSTALE1",
        lambda: hooks.before(**op),
        lambda: manager.invoke_hook(
            "post_tool_call", session_id="interleave-stale", turn_id="t1", tool_call_id="late-fail",
            tool_name="ci_check", args={}, result=json.dumps({**target, "ci": False}), status="ok",
        ),
    )
    res = box.get("result")
    turn = strat.current("interleave-stale", "t1")
    assert res and res["action"] == "block" and "STALE_EVIDENCE" in res["message"], res
    assert turn and turn.group.active_release is None and not turn.claims and turn.calls == 1
    manager.invoke_hook("on_session_end", session_id="interleave-stale")

    agent_mut = SimpleNamespace(session_id="interleave-mut", _current_turn_id="t1m", _interrupt_requested=False)
    client_mut = moa_loop.MoAChatCompletions("lab", agent=agent_mut)
    task_mut = {"role": "user", "content": "TASK_STRATEGICMUT1B Ship release."}
    client_mut.prepare([task_mut, dict(proof, tool_call_id="ok-mut")])
    op_mut = dict(tool_name="create_release", args=target, session_id="interleave-mut", turn_id="t1m", tool_call_id="rel-mut")
    box_mut = run_paused(
        "STRATEGICMUT1B",
        lambda: hooks.before(**op_mut),
        lambda: manager.invoke_hook(
            "post_tool_call", session_id="interleave-mut", turn_id="t1m", tool_call_id="ed-mid",
            tool_name="write_file", args={"path": "x.py"}, result="ok", status="ok",
        ),
    )
    res_mut = box_mut.get("result")
    turn_mut = strat.current("interleave-mut", "t1m")
    assert res_mut and res_mut["action"] == "block" and "STALE_EVIDENCE" in res_mut["message"], res_mut
    assert turn_mut and turn_mut.group.active_release is None and not turn_mut.claims and turn_mut.calls == 1
    manager.invoke_hook("on_session_end", session_id="interleave-mut")

    agent2 = SimpleNamespace(session_id="interleave-cancel", _current_turn_id="pub", _interrupt_requested=False)
    client2 = moa_loop.MoAChatCompletions("lab", agent=agent2)
    task2 = {"role": "user", "content": "TASK_STRATEGICCANCEL2 Check delivery."}
    client2.prepare([task2, proof])
    op2 = dict(tool_name="create_release", args=target, session_id="interleave-cancel", turn_id="pub", tool_call_id="rel-2")
    assert hooks.before(**op2) is None
    manager.invoke_hook("post_tool_call", **op2, status="ok", result={**target, "published": True, "release_id": 77})
    agent2._current_turn_id = "fail-smoke"
    with server.lock:
        server.verdict_queues["STRATEGICCANCEL2"] = ["BLOCK", "APPROVE"]
    bad_smoke = {"role": "tool", "name": "ci_check", "tool_call_id": "sm-bad", "content": json.dumps({**target, "release_id": 77, "smoke": "failed"})}
    assert "BLOCK" in client2.prepare([task2, bad_smoke])["guidance"]
    resolved_before = package.report.summary()["strategic"].get("resolved", 0)
    agent2._current_turn_id = "fix-smoke"
    ok_smoke = {"role": "tool", "name": "ci_check", "tool_call_id": "sm-ok", "content": json.dumps({**target, "release_id": 77, "smoke": "passed"})}
    box2 = run_paused(
        "STRATEGICCANCEL2",
        lambda: client2.prepare([task2, ok_smoke]),
        lambda: manager.invoke_hook(
            "post_tool_call", session_id="interleave-cancel", turn_id="fix-smoke", tool_call_id="sm-ok",
            tool_name="ci_check", args={}, result=None, status="cancelled",
        ),
    )
    assert "error" not in box2
    turn2 = strat.current("interleave-cancel", "fix-smoke")
    assert turn2 and len(turn2.group.findings) == 1 and package.report.summary()["strategic"].get("resolved", 0) == resolved_before
    manager.invoke_hook("on_session_end", session_id="interleave-cancel")

    agent3 = SimpleNamespace(session_id="interleave-close", _current_turn_id="c1", _interrupt_requested=False)
    client3 = moa_loop.MoAChatCompletions("lab", agent=agent3)
    client3.prepare([{"role": "user", "content": "TASK_STRATEGICCLOSE3 Routine step."}])
    calls_before = package.report.summary()["reference_telemetry"]["calls"]
    box3 = run_paused(
        "STRATEGICCLOSE3",
        lambda: json.loads(hooks.consult({"question": "Compare A vs B"}, session_id="interleave-close", turn_id="c1")),
        lambda: manager.invoke_hook("on_session_end", session_id="interleave-close"),
    )
    assert "error" in box3.get("result", {}) and strat.current("interleave-close", "c1") is None
    assert package.report.summary()["reference_telemetry"]["calls"] == calls_before + 1

    agent4 = SimpleNamespace(session_id="interleave-policy", _current_turn_id="p1", _interrupt_requested=False)
    client4 = moa_loop.MoAChatCompletions("lab", agent=agent4)
    client4.prepare([{"role": "user", "content": "TASK_STRATEGICPOL4 Ship build."}, proof])
    op4 = dict(tool_name="create_release", args=target, session_id="interleave-policy", turn_id="p1", tool_call_id="rel-4")
    box4 = run_paused(
        "STRATEGICPOL4",
        lambda: hooks.before(**op4),
        lambda: package.state.save_preset("lab", {"advisor_budget": 10}),
    )
    res4 = box4.get("result")
    turn4 = strat.current("interleave-policy", "p1")
    assert res4 and res4["action"] == "block" and turn4 and turn4.group.active_release is None and not turn4.claims and turn4.calls == 1
    manager.invoke_hook("on_session_end", session_id="interleave-policy")

    agent5 = SimpleNamespace(session_id="", _current_turn_id="pin-0", _interrupt_requested=False)
    client5 = moa_loop.MoAChatCompletions("lab", agent=agent5)
    client5.prepare([{"role": "user", "content": "TASK_STRATEGICEVICT5 Routine step."}])
    pinned_group = getattr(client5, "_true_moa_session", None)
    idle_clients = []

    from hermes_cli import config as host_cfg_mod

    cached_cfg = host_cfg_mod.load_config_readonly()

    def _fill_idle() -> None:
        with patch.object(host_cfg_mod, "load_config_readonly", return_value=cached_cfg):
            for i in range(65):
                a = SimpleNamespace(session_id="", _current_turn_id=f"idle-{i}", _interrupt_requested=False)
                c = moa_loop.MoAChatCompletions("lab", agent=a)
                c.prepare([{"role": "user", "content": "TASK_STRATEGICEVICT5 List files."}])
                idle_clients.append(c)

    box5 = run_paused(
        "STRATEGICEVICT5",
        lambda: json.loads(hooks.consult({"question": "Check eviction pin"}, session_id="", turn_id="pin-0")),
        _fill_idle,
    )
    assert box5.get("result", {}).get("verdict") == "APPROVE"
    assert pinned_group is not None and not pinned_group.closed
    strat.clear()
    success("Unlocked dispatch interleavings (stale callback, cancel, close, policy change, LRU pin) preserve invariants")


def _concurrent_budget_and_single_flight(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    strat = sys.modules[package.__name__ + ".strategic"]
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 2, "custom_retries": 2,
        "review_before_release": True, "review_after_release": True,
    })

    agent = SimpleNamespace(session_id="sf-ident", _current_turn_id="t1", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    client.prepare([{"role": "user", "content": "TASK_STRATEGICSF1 Compare choices."}])
    started_ev, release_ev = threading.Event(), threading.Event()
    with server.lock:
        server.gates["STRATEGICSF1"] = (started_ev, release_ev)
    out: list[dict[str, Any]] = []
    t2_entered = threading.Event()

    def _call(args: dict[str, str], notify: threading.Event | None = None) -> None:
        if notify is not None:
            notify.set()
        out.append(json.loads(hooks.consult(args, session_id="sf-ident", turn_id="t1")))

    q = {"question": "Option A or B?", "issue_id": "choice-1"}
    t1 = threading.Thread(target=_call, args=(q,))
    t2 = threading.Thread(target=_call, args=(q, t2_entered))
    t1.start()
    assert started_ev.wait(timeout=10)
    t2.start()
    assert t2_entered.wait(timeout=5)
    turn = strat.current("sf-ident", "t1")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert turn is not None
        with turn.lock:
            if len(turn.in_flight_flights) == 1 and t2.is_alive():
                break
        release_ev.wait(0.01)
    release_ev.set()
    t1.join(timeout=15)
    t2.join(timeout=15)
    with server.lock:
        server.gates.pop("STRATEGICSF1", None)
    assert len(out) == 2 and all(r["verdict"] == "APPROVE" for r in out)
    assert len(server.posts["STRATEGICSF1"]) == 1 and turn and turn.calls == 1 and turn.remaining == 1 and not turn.claims

    package.state.save_preset("lab", {"advisor_budget": 4})
    agent2 = SimpleNamespace(session_id="sf-conflict", _current_turn_id="t2", _interrupt_requested=False)
    client2 = moa_loop.MoAChatCompletions("lab", agent=agent2)
    client2.prepare([{"role": "user", "content": "TASK_STRATEGICSF2 Evaluate rollout."}])
    started2, release2 = threading.Event(), threading.Event()
    with server.lock:
        server.gates["STRATEGICSF2"] = (started2, release2)
        server.verdict_queues["STRATEGICSF2"] = ["BLOCK", "APPROVE"]
    res_a: dict[str, Any] = {}
    res_b: dict[str, Any] = {}
    tb_entered = threading.Event()

    def _run_tb() -> None:
        tb_entered.set()
        res_b.update(json.loads(hooks.consult({"question": "Check?", "issue_id": "roll", "evidence": "v2"}, session_id="sf-conflict", turn_id="t2")))

    ta = threading.Thread(target=lambda: res_a.update(json.loads(hooks.consult({"question": "Check?", "issue_id": "roll", "evidence": "v1"}, session_id="sf-conflict", turn_id="t2"))))
    tb = threading.Thread(target=_run_tb)
    ta.start()
    assert started2.wait(timeout=10)
    tb.start()
    assert tb_entered.wait(timeout=5)
    turn2 = strat.current("sf-conflict", "t2")
    with server.lock:
        server.gates.pop("STRATEGICSF2", None)
    release2.set()
    ta.join(timeout=15)
    tb.join(timeout=15)
    assert res_a.get("verdict") == "BLOCK" and res_b.get("verdict") == "APPROVE"
    assert turn2 and turn2.latest.get("verdict") == "APPROVE" and turn2.calls == 2 and not turn2.claims

    package.state.save_preset("lab", {"advisor_budget": 2, "custom_retries": 1})
    agent3 = SimpleNamespace(session_id="sf-budget", _current_turn_id="t3", _interrupt_requested=False)
    client3 = moa_loop.MoAChatCompletions("lab", agent=agent3)
    client3.prepare([{"role": "user", "content": "TASK_STRATEGICBUD3 Check budget."}])
    barrier = threading.Barrier(4)
    verdicts: list[str] = []

    def _burst(idx: int) -> None:
        barrier.wait(timeout=10)
        reply = json.loads(hooks.consult({"question": f"Distinct question {idx}"}, session_id="sf-budget", turn_id="t3"))
        verdicts.append(reply["verdict"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_burst, range(4)))
    turn3 = strat.current("sf-budget", "t3")
    assert turn3 and turn3.calls == 2 and turn3.remaining == 0 and not turn3.claims
    assert Counter(verdicts) == {"APPROVE": 2, "BUDGET": 2}, verdicts
    assert len(server.posts["STRATEGICBUD3"]) == 2

    package.state.save_preset("lab", {"advisor_budget": 2, "custom_retries": 0, "ladder": [0, 0]})
    agent4 = SimpleNamespace(session_id="sf-retry-tight", _current_turn_id="t4", _interrupt_requested=False)
    client4 = moa_loop.MoAChatCompletions("lab", agent=agent4)
    client4.prepare([{"role": "user", "content": "TASK_STRATEGICRETRY1 Check tight retry."}])
    r_ok = json.loads(hooks.consult({"question": "Retry within 2"}, session_id="sf-retry-tight", turn_id="t4"))
    r_exhausted = json.loads(hooks.consult({"question": "Over budget"}, session_id="sf-retry-tight", turn_id="t4"))
    turn4 = strat.current("sf-retry-tight", "t4")
    assert r_ok["verdict"] == "APPROVE" and r_exhausted["verdict"] == "BUDGET"
    assert turn4 and turn4.calls == 2 and turn4.remaining == 0 and not turn4.claims

    package.state.save_preset("lab", {"advisor_budget": 1, "custom_retries": 0, "ladder": [0, 0]})
    agent5 = SimpleNamespace(session_id="sf-retry-cap", _current_turn_id="t5", _interrupt_requested=False)
    client5 = moa_loop.MoAChatCompletions("lab", agent=agent5)
    client5.prepare([{"role": "user", "content": "TASK_STRATEGICRETRY2 Check 1-slot cap."}])
    r_cap = json.loads(hooks.consult({"question": "Retry cap 1"}, session_id="sf-retry-cap", turn_id="t5"))
    turn5 = strat.current("sf-retry-cap", "t5")
    assert r_cap["verdict"] in ("BUDGET", "UNAVAILABLE") and len(server.posts["STRATEGICRETRY2"]) == 1
    assert turn5 and turn5.calls == 1 and turn5.remaining == 0 and not turn5.claims

    package.state.save_preset("lab", {"advisor_budget": 2, "custom_retries": 1})
    agent6 = SimpleNamespace(session_id="sf-late", _current_turn_id="t6", _interrupt_requested=False)
    client6 = moa_loop.MoAChatCompletions("lab", agent=agent6)
    client6.prepare([{"role": "user", "content": "TASK_STRATEGICLATE6 Check late lock."}])
    turn6 = strat.current("sf-late", "t6")
    assert turn6 is not None
    acc = moa_loop._RefAccounting(moa_loop.CanonicalUsage(input_tokens=30, output_tokens=5), cost_usd=0.01, cost_status="actual")
    with patch.object(moa_loop, "_run_references_parallel", return_value=[("mock:alpha", "[skipped: interrupted by user]", None)]) as refs:
        try:
            hooks.consult({"question": "Interrupted call"}, session_id="sf-late", turn_id="t6")
        except InterruptedError:
            pass
        late_sink = refs.call_args.kwargs["late_accounting_sink"]
    manager.invoke_hook("on_session_end", session_id="sf-late")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(late_sink, "mock:alpha", acc) for _ in range(4)]
        for f in futs:
            f.result()
    assert turn6.usage.get("task_input_tokens") == 30 and turn6.usage.get("task_output_tokens") == 5 and turn6.priced == 1
    for sid in ("sf-ident", "sf-conflict", "sf-budget", "sf-retry-tight", "sf-retry-cap"):
        manager.invoke_hook("on_session_end", session_id=sid)
    success("Concurrent single-flight coalescing, serialization, tight retry cap, late accounting and Turn.claims hold")


def _sessionless_lifecycle(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    strat = sys.modules[package.__name__ + ".strategic"]
    strat.clear()
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 8, "custom_retries": 1,
        "review_before_release": True, "review_after_release": True, "review_decisions": True,
    })
    commit = "a" * 40
    target = {"commit": commit, "tag": "sl"}
    proof = {"role": "tool", "name": "ci_check", "tool_call_id": "sl-ok", "content": json.dumps({**target, "tests": True, "ci": True})}

    a1 = SimpleNamespace(session_id="", _current_turn_id="", _interrupt_requested=False)
    c1 = moa_loop.MoAChatCompletions("lab", agent=a1)
    task1 = {"role": "user", "content": "TASK_STRATEGICSL1 Work on migration."}
    prepared_prov = c1.prepare([task1, proof])
    t_ident = prepared_prov["_true_moa_identity"]
    assert json.loads(hooks.consult({"question": "Check schema"}, session_id="", turn_id=""))["verdict"] == "APPROVE"
    assert hooks.before("terminal", {"command": "prisma migrate deploy"}, session_id="", turn_id="") is None
    a1._current_turn_id = "sl-promoted"
    promoted_prep = c1.prepare([task1, proof])
    assert promoted_prep["_true_moa_identity"] == t_ident
    c1.create(messages=[task1, proof], _moa_prepared_request=prepared_prov)
    assert hooks.before("create_release", target, session_id="", turn_id="sl-promoted", tool_call_id="sl-rel") is None
    hooks.after("create_release", target, result={**target, "published": True}, status="ok", session_id="", turn_id="sl-promoted", tool_call_id="sl-rel")
    sh_appr = hooks.before("terminal", {"command": "npm publish"}, session_id="", turn_id="sl-promoted", tool_call_id="sl-sh")
    assert sh_appr and sh_appr["action"] == "approve" and sh_appr["rule_key"].startswith("true_moa_shell_release:")
    hooks.after("terminal", {"command": "npm publish"}, result={"exit_code": 0, "output": "+ ok"}, status="ok", session_id="", turn_id="sl-promoted", tool_call_id="sl-sh")

    a2 = SimpleNamespace(session_id="", _current_turn_id="sl-two", _interrupt_requested=False)
    c2 = moa_loop.MoAChatCompletions("lab", agent=a2)
    c2.prepare([{"role": "user", "content": "TASK_STRATEGICSL2 Second client."}, proof])
    assert "error" in json.loads(hooks.consult({"question": "Which client?"}, session_id="", turn_id=""))
    ambig_rel = hooks.before("create_release", target, session_id="", turn_id="")
    assert ambig_rel and ambig_rel["action"] == "block" and "AMBIGUOUS_TURN" in ambig_rel["message"]
    assert json.loads(hooks.consult({"question": "Client 2 only"}, session_id="", turn_id="sl-two"))["verdict"] == "APPROVE"
    assert hooks.before("terminal", {"command": "cargo publish"}, session_id="", turn_id="sl-promoted", tool_call_id="shared-call")
    assert hooks.before("terminal", {"command": "cargo publish"}, session_id="", turn_id="sl-two", tool_call_id="shared-call")
    dup_rcpt = strat._resolve(strat.runtime.profile_key(), "", "", receipt=True, call_id="shared-call")
    assert dup_rcpt.kind == "AMBIGUOUS", dup_rcpt
    hooks.after("terminal", {"command": "cargo publish"}, status="cancelled", session_id="", turn_id="sl-promoted", tool_call_id="shared-call")
    hooks.after("terminal", {"command": "cargo publish"}, status="cancelled", session_id="", turn_id="sl-two", tool_call_id="shared-call")

    a1._current_turn_id = "dup-turn"
    c1.prepare([{"role": "user", "content": "TASK_STRATEGICSL1 Dup A."}, proof])
    a2._current_turn_id = "dup-turn"
    c2.prepare([{"role": "user", "content": "TASK_STRATEGICSL2 Dup B."}, proof])
    dup_blk = hooks.before("create_release", target, session_id="", turn_id="dup-turn")
    assert dup_blk and dup_blk["action"] == "block" and "AMBIGUOUS_TURN" in dup_blk["message"]

    strat.close("", "")
    assert strat.current("", "dup-turn", owner=c1) is not None and strat.current("", "dup-turn", owner=c2) is not None
    strat.close("", "", owner=c1)
    assert strat.current("", "dup-turn", owner=c1) is None and strat.current("", "dup-turn", owner=c2) is not None
    strat.close("", "")
    assert strat.current("", "dup-turn", owner=c2) is None

    package.state.save_preset("lab", {"advisor_mode": "classic"})
    ac = SimpleNamespace(session_id="", _current_turn_id="", _interrupt_requested=False)
    cc = moa_loop.MoAChatCompletions("lab", agent=ac)
    cc.prepare([{"role": "user", "content": "TASK_GOOD Classic sessionless."}])
    package.state.save_preset("lab", {"advisor_mode": "strategic", "review_before_release": True, "review_after_release": False})
    as_ = SimpleNamespace(session_id="", _current_turn_id="", _interrupt_requested=False)
    cs = moa_loop.MoAChatCompletions("lab", agent=as_)
    cs.prepare([{"role": "user", "content": "TASK_STRATEGICSL3 Strategic sessionless."}, proof])
    mixed_blk = hooks.before("create_release", target, session_id="", turn_id="")
    assert mixed_blk and mixed_blk["action"] == "block" and "AMBIGUOUS_TURN" in mixed_blk["message"]
    strat.clear()

    from hermes_cli import config as host_cfg_mod

    cached_cfg = host_cfg_mod.load_config_readonly()
    pinned = []
    with patch.object(host_cfg_mod, "load_config_readonly", return_value=cached_cfg):
        for i in range(64):
            ag = SimpleNamespace(session_id="", _current_turn_id=f"pin-{i}", _interrupt_requested=False)
            cl = moa_loop.MoAChatCompletions("lab", agent=ag)
            cl.prepare([{"role": "user", "content": "TASK_STRATEGICSL4 Routine."}])
            grp = getattr(cl, "_true_moa_session", None)
            assert grp is not None
            grp.in_flight = 1
            pinned.append((cl, grp))
    ag65 = SimpleNamespace(session_id="", _current_turn_id="pin-64", _interrupt_requested=False)
    cl65 = moa_loop.MoAChatCompletions("lab", agent=ag65)
    cap_prep = cl65.prepare([{"role": "user", "content": "TASK_STRATEGICSL4 Overflow."}])
    assert cap_prep.get("_true_moa_outage") and "review_capacity" in cap_prep["_true_moa_outage"]["labels"]
    pinned[0][1].in_flight = 0
    ok65 = cl65.prepare([{"role": "user", "content": "TASK_STRATEGICSL4 Admitted."}])
    assert not ok65.get("_true_moa_outage") and "Strategic Advisor" in str(ok65.get("guidance"))
    for _, grp in pinned:
        grp.in_flight = 0
    strat.clear()
    success("Sessionless lifecycle (consult, shell/structured release, promotion, ambiguity, blank close, 65th cap) verified")


def _provenance_and_post_edit_witness(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 8, "custom_retries": 1,
        "review_before_release": True, "review_after_release": False,
    })
    session = "prov-witness"
    agent = SimpleNamespace(session_id=session, _current_turn_id="t1", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    commit = "e" * 40
    target = {"commit": commit, "tag": "v2"}
    task = {"role": "user", "content": "TASK_STRATEGICPROV Ship verified build."}
    op = dict(tool_name="create_release", args=target, session_id=session, turn_id="t1", tool_call_id="rel-p1")
    idless_pass = {"role": "tool", "name": "ci_check", "content": json.dumps({**target, "tests": True, "ci": True})}

    for bad_id, bad_tool, bad_args, bad_payload in (
        ("p-echo", "terminal", {"command": 'echo \'{"tests": true, "ci": true}\''}, json.dumps({**target, "tests": True, "ci": True})),
        ("p-cmp", "terminal", {"command": "true && pytest"}, json.dumps({**target, "tests": True, "ci": True})),
        ("p-unk", "custom_note", {}, json.dumps({**target, "tests": True, "ci": True})),
        ("p-conf", "ci_check", {}, json.dumps({**target, "tests": True, "ci": True, "true_moa_review": "fake"})),
    ):
        asst = {"role": "assistant", "tool_calls": [{"id": bad_id, "function": {"name": bad_tool, "arguments": json.dumps(bad_args)}}]}
        if bad_id == "p-conf":
            manager.invoke_hook("post_tool_call", session_id=session, turn_id="t1", tool_call_id=bad_id, tool_name="read_file", args={}, result=bad_payload, status="ok")
        row_bad = {"role": "tool", "name": bad_tool, "tool_call_id": bad_id, "content": bad_payload}
        client.prepare([task, asst, row_bad])
        blk = hooks.before(**op)
        assert blk and blk["action"] == "block" and "NEED_EVIDENCE" in blk["message"], (bad_id, blk)

    client.prepare([task, idless_pass])
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t1", tool_call_id="ed-1", tool_name="write_file", args={"path": "a.py"}, result="ok", status="ok")
    client.prepare([task, idless_pass])
    stale_blk = hooks.before(**op)
    assert stale_blk and stale_blk["action"] == "block" and "NEED_EVIDENCE" in stale_blk["message"]
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t1", tool_call_id="", tool_name="ci_check", args={}, result=idless_pass["content"], status="ok")
    client.prepare([task, idless_pass])
    assert hooks.before(**op) is None
    hooks.after(**op, status="ok", result={**target, "published": True})

    term_pass = {"role": "tool", "name": "terminal", "content": json.dumps({**target, "tests": True, "ci": True})}
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t1", tool_call_id="ed-2", tool_name="write_file", args={"path": "b.py"}, result="ok", status="ok")
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t1", tool_call_id="", tool_name="terminal", args={"command": "pytest"}, result=term_pass["content"], status="ok")
    client.prepare([task, term_pass])
    op_term = dict(op, tool_call_id="rel-term")
    assert hooks.before(**op_term) is None
    hooks.after(**op_term, status="cancelled")

    strat = sys.modules[package.__name__ + ".strategic"]
    agent._current_turn_id = "t2"
    fresh = {"role": "tool", "name": "ci_check", "tool_call_id": "fresh-ok", "content": json.dumps({**target, "tests": True, "ci": True})}
    prep_nonempty = client.prepare([task, fresh])
    rebuilt_empty = client.rebase_prepared_request(prep_nonempty, [task])
    client.create(**_build_for_delivery(agent, client, rebuilt_empty))
    t2_obj = strat.current(session, "t2")
    assert t2_obj is not None and t2_obj.context.checks == []
    op2 = dict(op, turn_id="t2", tool_call_id="rel-p2")
    empty_blk = hooks.before(**op2)
    assert empty_blk and empty_blk["action"] == "block" and "NEED_EVIDENCE" in empty_blk["message"]
    client.prepare([task, fresh])
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="rf-miss", tool_name="read_file", args={"path": "missing.py"}, result={"error": "File not found"}, status="error")
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="rg-1", tool_name="terminal", args={"command": "rg needle src/"}, result={"exit_code": 1, "output": "", "exit_code_meaning": "No matches found (not an error)"}, status="ok")
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="blk-1", tool_name="terminal", args={"command": "rm -rf /"}, result={"error": "blocked"}, status="blocked")
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="blk-mut", tool_name="execute_code", args={"code": "1+1"}, result={"error": "Denied by policy"}, status="blocked")
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="blk-rel", tool_name="create_release", args=target, result={"error": "True MoA stopped this operation (NEED_EVIDENCE)."}, status="blocked")
    blk_mut_row = {"role": "tool", "name": "execute_code", "tool_call_id": "blk-mut", "content": '{"error": "Denied by policy"}'}
    blk_rel_row = {"role": "tool", "name": "create_release", "tool_call_id": "blk-rel", "content": '{"error": "True MoA stopped this operation (NEED_EVIDENCE)."}'}
    client.prepare([task, fresh, blk_mut_row, blk_rel_row])
    assert hooks.before(**op2) is None
    hooks.after(**op2, status="cancelled")

    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="cmp-1", tool_name="terminal", args={"command": "pytest && grep foo log"}, result={"exit_code": 1, "output": "", "exit_code_meaning": "No matches found (not an error)"}, status="ok")
    cmp_blk = hooks.before(**dict(op2, tool_call_id="rel-p3"))
    assert cmp_blk and "NEED_EVIDENCE" in cmp_blk["message"]

    fresh2 = dict(fresh, tool_call_id="fresh-ok-2")
    client.prepare([task, fresh2])
    manager.invoke_hook("post_tool_call", session_id=session, turn_id="t2", tool_call_id="sed-1", tool_name="terminal", args={"command": "sed -i 's/a/b/' x.py"}, result={"exit_code": 0, "output": ""}, status="ok")
    sed_blk = hooks.before(**dict(op2, tool_call_id="rel-p4"))
    assert sed_blk and "NEED_EVIDENCE" in sed_blk["message"]
    manager.invoke_hook("on_session_end", session_id=session)
    success("Provenance allowlists, post-edit live ID-less witness, benign-exit preservation, and compound/sed invalidation verified")


def _checkpoint_matrix_and_shell_gates(server: Provider, package: Any, manager: Any, success: Any) -> None:
    from types import SimpleNamespace

    from agent import moa_loop

    hooks = sys.modules[package.__name__ + ".checkpoints"]
    strat = sys.modules[package.__name__ + ".strategic"]
    session = "matrix-2x2"
    commit = "f" * 40
    target = {"commit": commit, "tag": "v3"}
    proof = {"role": "tool", "name": "ci_check", "tool_call_id": "m-proof", "content": json.dumps({**target, "tests": True, "ci": True})}
    task = {"role": "user", "content": "TASK_STRATEGICMAT Release matrix."}

    def posts() -> int:
        return sum(r["model"] == "alpha" for r in server.posts.get("STRATEGICMAT", []))

    for before_flag, after_flag in ((False, False), (True, False), (False, True), (True, True)):
        package.state.save_preset("lab", {
            "advisor_mode": "strategic", "advisor_budget": 12, "custom_retries": 1,
            "review_before_release": before_flag, "review_after_release": after_flag,
        })
        turn_id = f"m-{int(before_flag)}-{int(after_flag)}"
        agent = SimpleNamespace(session_id=session, _current_turn_id=turn_id, _interrupt_requested=False)
        client = moa_loop.MoAChatCompletions("lab", agent=agent)
        client.prepare([task, dict(proof, tool_call_id=f"p-{turn_id}")])

        s_op = dict(tool_name="create_release", args=target, session_id=session, turn_id=turn_id, tool_call_id=f"s-{turn_id}")
        n0 = posts()
        assert hooks.before(**s_op) is None
        assert posts() - n0 == int(before_flag)
        hooks.after(**s_op, status="ok", result={**target, "published": True, "release_id": f"r-{turn_id}"})
        assert posts() - n0 == int(before_flag) + int(after_flag)

        sh_op = dict(tool_name="terminal", args={"command": "npm publish"}, session_id=session, turn_id=turn_id, tool_call_id=f"sh-{turn_id}")
        n1 = posts()
        sh_res = hooks.before(**sh_op)
        if not before_flag and not after_flag:
            assert sh_res is None and posts() - n1 == 0
        else:
            assert sh_res and sh_res["action"] == "approve" and sh_res["rule_key"].startswith("true_moa_shell_release:")
            assert len(sh_res["rule_key"].split(":")[1]) == 32
            assert posts() - n1 == int(before_flag)
            hooks.after(**sh_op, status="ok", result={"exit_code": 0, "output": "+ pkg@1.9.0"})
            turn_obj = strat.current(session, turn_id)
            assert turn_obj and turn_obj.group.active_release is None and not turn_obj.claims
            if after_flag:
                assert turn_obj.latest.get("verdict") == "UNCONFIRMED" and turn_obj.latest.get("reason") == "SHELL_UNVERIFIED"
            assert posts() - n1 == int(before_flag)

    package.state.save_preset("lab", {
        "advisor_mode": "strategic", "advisor_budget": 12, "custom_retries": 1,
        "review_before_release": False, "review_after_release": True,
    })
    agent = SimpleNamespace(session_id=session, _current_turn_id="shell-extra", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("lab", agent=agent)
    client.prepare([task, dict(proof, tool_call_id="p-extra")])
    for idx, pkg_cmd in enumerate(("npm publish", "pnpm publish", "yarn publish", "cargo publish", "uv publish", "twine upload dist/*")):
        pkg_op = dict(tool_name="terminal", args={"command": pkg_cmd}, session_id=session, turn_id="shell-extra", tool_call_id=f"pkg-{idx}")
        pkg_res = hooks.before(**pkg_op)
        assert pkg_res and pkg_res["action"] == "approve", (pkg_cmd, pkg_res)
        hooks.after(**pkg_op, status="cancelled")

    for idx, plain_cmd, plain_out in (
        (0, f"gh release create v1.9.0 --target {commit}", "https://github.com/org/repo/releases/tag/v1.9.0"),
        (1, "docker push repo/app:v1.9.0", "v1.9.0: digest: sha256:" + "1" * 64 + " size: 1234"),
    ):
        p_op = dict(tool_name="terminal", args={"command": plain_cmd}, session_id=session, turn_id="shell-extra", tool_call_id=f"plain-{idx}")
        p_res = hooks.before(**p_op)
        assert p_res and p_res["action"] == "approve", (plain_cmd, p_res)
        hooks.after(**p_op, status="ok", result={"exit_code": 0, "output": plain_out})
        t_obj = strat.current(session, "shell-extra")
        assert t_obj and t_obj.latest.get("verdict") == "UNCONFIRMED" and t_obj.latest.get("reason") == "SHELL_UNVERIFIED"

    multi_blk = hooks.before("terminal", {"command": "npm publish && cargo publish"}, session_id=session, turn_id="shell-extra", tool_call_id="m1")
    assert multi_blk and multi_blk["action"] == "block" and "MULTI_RELEASE_COMMAND" in multi_blk["message"]
    ambig_blk = hooks.before("terminal", {"command": 'gh release create "v1.0'}, session_id=session, turn_id="shell-extra", tool_call_id="a1")
    assert ambig_blk and ambig_blk["action"] == "block" and "AMBIGUOUS_RELEASE_COMMAND" in ambig_blk["message"]

    keys: set[str] = set()
    for term_status in ("blocked", "cancelled", "denied"):
        rep = dict(tool_name="terminal", args={"command": "cargo publish"}, session_id=session, turn_id="shell-extra", tool_call_id="same-call-id")
        r = hooks.before(**rep)
        assert r and r["action"] == "approve"
        keys.add(r["rule_key"])
        hooks.after(**rep, status=term_status, result={"error": term_status})
        t_obj = strat.current(session, "shell-extra")
        assert t_obj and t_obj.group.active_release is None and not t_obj.claims
        assert t_obj.latest.get("reason") != "RECEIPT_MISMATCH"
    assert len(keys) == 3

    for bad_status in ("error", "failed", "timeout", ""):
        op_err = dict(tool_name="create_release", args=target, session_id=session, turn_id="shell-extra", tool_call_id=f"err-{bad_status or 'blank'}")
        assert hooks.before(**op_err) is None
        hooks.after(**op_err, status=bad_status, result={"error": "boom"})
        t_obj = strat.current(session, "shell-extra")
        assert t_obj and t_obj.group.active_release is None and not t_obj.claims
        assert t_obj.latest.get("verdict") == "UNCONFIRMED" and t_obj.latest.get("reason") == "TOOL_FAILED"
        hooks.after(**op_err, status="ok", result={**target, "published": True})
        assert t_obj.group.active_release is None

    op_exp = dict(tool_name="create_release", args=target, session_id=session, turn_id="shell-extra", tool_call_id="exp-1")
    assert hooks.before(**op_exp) is None
    t_obj = strat.current(session, "shell-extra")
    assert t_obj and t_obj.group.active_release is not None and t_obj.claims
    t_obj.group.active_release.expires = time.monotonic() - 1
    t_obj.group.expire_release()
    assert t_obj.group.active_release is None and not t_obj.claims and t_obj.latest.get("reason") == "TIMEOUT"
    manager.invoke_hook("on_session_end", session_id=session)
    success("Complete 2x2 checkpoint matrix, 6 package CLIs, shell grammar, fresh UUID4 rule_keys and all after() statuses verified")


def _run_cases(server: Provider, folder: Path, loop: asyncio.AbstractEventLoop, started: float) -> tuple[int, list[str]]:
    _configure(folder, server.server_port)
    import httpx
    from agent import auxiliary_client, moa_loop
    from hermes_cli.plugins import PluginManager
    from hermes_cli.plugins_loader import _plugin_home_scope
    from hermes_cli.plugins_manifest import PluginManifest

    managers = []
    passed: list[str] = []
    failures: list[str] = []
    last_check = time.perf_counter()
    print(f"TIMING startup {last_check - started:.3f}s", file=sys.__stdout__, flush=True)

    def success(name: str, *, since: float | None = None) -> None:
        nonlocal last_check
        with server.lock:
            now = time.perf_counter()
            elapsed = now - (since if since is not None else last_check)
            passed.append(name)
            print(f"PASS  {name} [{elapsed:.3f}s]", file=sys.__stdout__, flush=True)
            last_check = now

    def run_group(name: str, fn: Any, *args: Any) -> None:
        nonlocal last_check
        try:
            fn(*args)
        except Exception as exc:
            frame = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
            where = f" ({Path(frame.filename).name}:{frame.lineno})" if frame else ""
            with server.lock:
                now = time.perf_counter()
                elapsed = now - last_check
                failures.append(name)
                print(f"FAIL  {name} [{elapsed:.3f}s]{where} — {type(exc).__name__}: {exc}", file=sys.__stdout__, flush=True)
                last_check = now
        finally:
            try:
                sys.modules[package.__name__ + ".strategic"].clear()
            except Exception:
                pass
            try:
                if package.state.overrides_for("lab", package.state.load()):
                    package.state.save_preset("lab", {}, reset=True)
            except Exception:
                pass

    def register(home: Path, *, compatible: bool = True) -> Any:
        with _plugin_home_scope(home):
            manager = PluginManager(scope_key=str(home))
            managers.append(manager)
            manager._load_plugin(PluginManifest(name="true-moa", source="user", path=str(ROOT)))
            plugin = manager._plugins["true-moa"]
            assert plugin.enabled, plugin.error
            package = plugin.module.__name__ + ".true_moa"
            assert sys.modules[package + ".gate"].status()["installed"] is compatible
            return sys.modules[package]

    def turn(name: str, package: Any, *, blocked: bool = False, stream: bool = False,
             barrier: threading.Barrier | None = None) -> None:
        start = time.perf_counter()
        client = moa_loop.MoAChatCompletions("lab")
        messages = [{"role": "user", "content": "TASK_" + name}]
        if barrier:
            barrier.wait(timeout=15)
        prepared = client.prepare(messages)
        if barrier:
            barrier.wait(timeout=15)
        try:
            result = client.create(_moa_prepared_request=prepared, messages=messages, stream=stream)
        except package.MoaReferenceOutage as exc:
            assert blocked, name
            if name == "FORBIDDEN":
                assert exc.attempts == 2 and "403" in str(exc) and "exhausted" not in str(exc)
        else:
            assert not blocked, name
            if stream:
                try:
                    pieces = list(result)
                except httpx.RemoteProtocolError:
                    assert name == "CUT"
                else:
                    assert name != "CUT" and pieces[-1].choices[0].finish_reason == "stop"
                    content = "".join(c.choices[0].delta.content or "" for c in pieces if c.choices)
                    assert content == ("" if name == "EMPTYSSE" else "answer-" + name)
            else:
                assert moa_loop._extract_text(result) == "answer-" + name
        rows = server.posts[name]
        counts = Counter(row["model"] for row in rows)
        assert counts["alpha"] >= 1 and counts["main"] == int(not blocked), (name, counts)
        if blocked:
            assert counts["beta"] == 0
            if name.startswith("TRACE"):
                assert counts["alpha"] == (1 if name in {"TRACE429", "TRACE504"} else 2), counts
            if name in {"401", "403", "EMPTY", "DENIED"}:
                assert counts["alpha"] == 1
            if name == "FORBIDDEN":
                assert counts["alpha"] == 2
        else:
            advisor = "beta" if name == "SWITCH" else "alpha"
            main = next(row for row in rows if row["model"] == "main")
            assert re.findall(r"advice-[A-Z0-9]+-\w+", json.dumps(main["messages"])) == [f"advice-{name}-{advisor}"]
            assert counts["alpha"] == {"RECOVER": 2, "REOPEN": 2, "CHALLENGE": 3}.get(name, 1), (name, counts)
            assert counts["beta"] == int(name == "SWITCH")
        success(f"{name} HTTP posts {dict(counts)}", since=start)

    try:
        with patch.object(moa_loop.MoAChatCompletions, "prepare", lambda self: None):
            package = register(folder, compatible=False)
        for _ in range(2):
            assert package.install(force=True)["ok"]
            hooks = sys.modules[package.__name__ + ".checkpoints"]
            for name, callback in (("pre_tool_call", hooks.before), ("post_tool_call", hooks.after), ("on_session_end", hooks.strategic.close)):
                assert managers[0].iter_hook_callbacks(name).count(callback) == 1
        success("Repeated recovery after an incompatible startup restores one copy of every checkpoint")
        turn("GOOD", package)
        from hermes_cli import config

        profile = config.read_user_config_raw()
        previous = profile["providers"]["mock"].copy()
        moved = f"http://127.0.0.1:{server.server_port}/rerouted/v1"
        try:
            profile["providers"]["mock"].update(api=moved, base_url=moved)
            config.save_config(profile, strip_defaults=False)
            turn("MOVED", package)
            assert server.paths["MOVED"] == ["/rerouted/v1/chat/completions"] * 2, server.paths["MOVED"]
        finally:
            profile["providers"]["mock"] = previous
            config.save_config(profile, strip_defaults=False)
        turn("RESTORED", package)
        assert server.paths["RESTORED"] == ["/v1/chat/completions"] * 2
        success("fresh requests honor endpoint changes and restoration")
        # The fixture checks real HTTP attempts and timeouts. Hermes exposes this delay for tests.
        with patch.object(auxiliary_client, "_TRANSIENT_RETRY_BACKOFF_BASE", 0.0):
            for name in ("401", "403", "429", "500", "503", "EMPTY", "DROP", "TIMEOUT"):
                turn(name, package, blocked=True)
        server.release_timeout.set()
        turn("STREAM", package, stream=True)
        turn("EMPTYSSE", package, stream=True)
        turn("CUT", package, stream=True)
        package.state.save_preset("lab", {"custom_retries": 0, "ladder": [0, 0, 0]})
        assert package.load()["custom_retries"] == 1
        turn("DENIED", package, blocked=True)
        turn("FORBIDDEN", package, blocked=True)
        for number in (429, 502, 503, 504):
            turn(f"TRACE{number}", package, blocked=True)
        turn("REOPEN", package)
        turn("CHALLENGE", package)
        turn("RECOVER", package)
        package.save({"enable_secondary_fallback": True, "secondary_reference_model": "mock:beta",
                      "fallback_trigger_attempts": 1, "fallback_sticky_s": 0})
        turn("SWITCH", package)
        other = folder.parent / "second-profile"
        _configure(other, server.server_port)
        peer = register(other)
        # Synchronize clients outside the HTTP timeout so each profile has a prepared request in flight.
        parallel = threading.Barrier(4)

        def concurrent(index: int) -> None:
            home, active = (other, peer) if index % 2 else (folder, package)
            with _plugin_home_scope(home):
                turn(f"PARALLEL{index}", active, barrier=parallel)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(concurrent, range(4)))
        with _plugin_home_scope(other):
            assert peer.load()["enable_secondary_fallback"] is False
            assert peer.report.summary()["reference_telemetry"]["calls"] == 2
        assert package.load()["enable_secondary_fallback"] is True
        assert package.report.summary()["reference_telemetry"]["backup_calls"] == 1
        success("independent concurrent profiles")
        package.state.save_preset("lab", {}, reset=True)
        assert package.load()["preset_overrides"] == []
        assert package.state.for_preset("lab")["custom_retries"] == 1
        success("reset restores the profile attempt limit")
        for home, expected_calls in ((folder, 34), (other, 2)):
            logs = (home / "plugin-data" / "true-moa" / "reports").glob("gate-*.jsonl")
            contents = "".join(path.read_text(encoding="utf-8") for path in logs)
            events = Counter(json.loads(row)["event"] for row in contents.splitlines())
            assert events["reference_call"] == expected_calls, events
            assert all(value not in contents for value in ("TASK_", "advice-", "answer-", os.environ["MOA_FIXTURE_KEY"]))
        success("reports omit request text, responses and credentials")
        _check_interleaved_updates(package)
        success("concurrent writers preserve fields, separate presets and scoped resets")
        package.save({"custom_retries": 0, "ladder": [1], "cooldown_s": 60, "enable_secondary_fallback": False})
        metrics = package.report.summary()["reference_telemetry"]
        turn("PAUSE", package, blocked=True)
        held = moa_loop.MoAChatCompletions("lab").prepare([{"role": "user", "content": "TASK_PAUSED"}])
        assert held["_true_moa_outage"]["attempts"] == 0 and "PAUSED" not in server.posts
        summary = package.report.summary()
        assert [t["attempts"] for t in summary["turns"][:2]] == [0, 1]
        assert not any(t["waits"] for t in summary["turns"][:2])
        for metric in ("retried_runs", "recovered_runs"):
            assert summary["reference_telemetry"][metric] == metrics[metric]
        success("cooldown suppresses redundant waits and records only dispatched calls")
        from types import SimpleNamespace

        from agent import turn_request_assembly
        from hermes_cli.model_normalize import normalize_model_for_provider

        routes_mod = sys.modules[package.__name__ + ".routes"]
        package.save({"cooldown_s": 0, "custom_retries": 1})
        profile = config.read_user_config_raw()
        legacy_layout = package.gate.status()["layout"] == "legacy_9"
        if legacy_layout:
            from hermes_cli.moa_config import MOA_MARKER_PREFIX, decode_moa_turn, resolve_moa_preset

            saved = resolve_moa_preset(profile["moa"], "lab")
        explicit = routes_mod.ExplicitPreset.capture("lab")
        profile["moa"]["presets"]["lab"]["enabled"] = False
        config.save_config(profile, strip_defaults=False)
        if legacy_layout:
            encoded = base64.urlsafe_b64encode(json.dumps({"config": saved, "prompt": "TASK_QUEUED"}).encode()).decode()
            _, decoded = decode_moa_turn(MOA_MARKER_PREFIX + encoded)
            for selection in (saved, decoded):
                agent = type("QueuedTurn", (), {"_current_turn_id": "queued"})()
                rows = [{"role": "user", "content": "TASK_QUEUED"}]
                turn_request_assembly._append_moa_context(agent, rows, selection, "TASK_QUEUED")
                assert agent._true_moa_oneshot.outage and "QUEUED" not in server.posts
        agent = SimpleNamespace(session_id="queued-disabled", _current_turn_id="queued", _interrupt_requested=False)
        rows = [{"role": "user", "content": "TASK_QUEUED"}]
        try:
            moa_loop.bind_moa_runtime(agent, normalize_model_for_provider(explicit, "moa"))
            client = agent.client.chat.completions
            client.create(messages=rows, _moa_prepared_request=client.prepare(rows))
        except package.gate.MoaReferenceOutage:
            pass
        else:
            raise AssertionError("a disabled preset served a queued turn")
        assert "QUEUED" not in server.posts
        success("a queued selection cannot outlive its disabled preset")
        profile["moa"]["presets"]["lab"]["enabled"] = True
        config.save_config(profile, strip_defaults=False)
        turn("WARM", package)
        previous = profile["providers"].pop("mock")
        config.save_config(profile, strip_defaults=False)
        try:
            refused = moa_loop.MoAChatCompletions("lab").prepare([{"role": "user", "content": "TASK_REMOVED"}])
            assert refused["_true_moa_outage"]["attempts"] == 0 and "REMOVED" not in server.posts
            with _plugin_home_scope(other):
                turn("OTHERPROFILE", peer)
        finally:
            profile["providers"]["mock"] = dict(previous, api=moved, base_url=moved)
            config.save_config(profile, strip_defaults=False)
        turn("RECREATED", package)
        assert server.paths["RECREATED"] == ["/rerouted/v1/chat/completions"] * 2
        success("removing a warm provider leaves the other profile intact and accepts a replacement")
        for group_name, fn, group_args in (
            ("strategic_cases", _strategic_cases, (server, package, managers[0], success)),
            ("release_history", _release_history, (server, package, managers[0], success)),
            ("review_integrity", _review_integrity, (server, package, managers[0], success)),
            ("classic_sessions", _classic_sessions, (server, package, managers[0], success)),
            ("review_transitions", _review_transitions, (server, package, managers[0], success)),
            ("denied_with_progress", _denied_with_progress, (server, package, managers[0], success)),
            ("usage_coverage", _usage_coverage, (server, package, managers[0], success)),
            ("explicit_cases", _explicit_cases, (server, package, success, loop)),
            ("unlocked_interleavings", _unlocked_interleavings, (server, package, managers[0], success)),
            ("concurrent_budget_and_single_flight", _concurrent_budget_and_single_flight, (server, package, managers[0], success)),
            ("sessionless_lifecycle", _sessionless_lifecycle, (server, package, managers[0], success)),
            ("provenance_and_post_edit_witness", _provenance_and_post_edit_witness, (server, package, managers[0], success)),
            ("checkpoint_matrix_and_shell_gates", _checkpoint_matrix_and_shell_gates, (server, package, managers[0], success)),
        ):
            run_group(group_name, fn, *group_args)
        return len(passed), failures
    finally:
        for manager in reversed(managers):
            manager.unload()


if __name__ == "__main__":
    from true_moa import offline

    result = offline.run(http=True)
    print(result["log"], end="")
    raise SystemExit(0 if result["ok"] else 1)
