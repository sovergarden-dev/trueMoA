"""Real Hermes HTTP transport against a private scripted loopback server."""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Provider(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.posts: dict[str, list[dict[str, Any]]] = {}
        self.paths: dict[str, list[str]] = {}
        self.lock = threading.Lock()
        self.release_timeout = threading.Event()
        self.concurrent = threading.Barrier(4)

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
            if name.startswith("PARALLEL") and count == 1:
                self.server.concurrent.wait(timeout=15)
        text = "answer-" + name if model == "main" else f"advice-{name}-{model}"
        if model == "main" and name == "EMPTYSSE":
            text = ""
        if model == "alpha" and (name in {"EMPTY", "PAUSE"} or (name in {"RECOVER", "SWITCH"} and count == 1)):
            text = ""
        result = {"id": "fixture", "model": model, "created": 1, "object": "chat.completion"}
        if request.get("stream"):
            result["object"] = "chat.completion.chunk"
            result["choices"] = [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]
            body = f"data: {json.dumps(result)}\n\n".encode()
            result["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
            body += f"data: {json.dumps(result)}\n\ndata: [DONE]\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.split(b"\n\n")[0] + b"\n\n" if name == "CUT" else body)
            return
        result["choices"] = [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]
        result["usage"] = {"prompt_tokens": 45, "completion_tokens": 3, "total_tokens": 48}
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
    folder = Path(os.environ["HERMES_HOME"])
    if os.environ.get("HERMES_TEST_ISOLATION") != str(folder):
        raise RuntimeError("Use the isolated HTTP runner")
    logging.disable(logging.WARNING)
    os.environ["MOA_FIXTURE_KEY"] = "local-test-credential"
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
        passed = _run_cases(server, folder)
    finally:
        server.release_timeout.set()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
    print(f"{passed} passed, 0 skipped", file=sys.__stdout__)


def _concurrent_writer() -> None:
    from unittest.mock import patch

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
        [sys.executable, "-B", "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=ROOT,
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


def _run_cases(server: Provider, folder: Path) -> int:
    _configure(folder, server.server_port)
    import httpx
    from agent import moa_loop
    from hermes_cli.plugins import PluginManager
    from hermes_cli.plugins_loader import _plugin_home_scope
    from hermes_cli.plugins_manifest import PluginManifest

    managers = []
    passed: list[str] = []

    def success(name: str) -> None:
        with server.lock:
            passed.append(name)
            print(f"PASS  {name}", file=sys.__stdout__, flush=True)

    def register(home: Path) -> Any:
        with _plugin_home_scope(home):
            manager = PluginManager(scope_key=str(home))
            managers.append(manager)
            manager._load_plugin(PluginManifest(name="true-moa", source="user", path=str(ROOT)))
            plugin = manager._plugins["true-moa"]
            assert plugin.enabled, plugin.error
            package = plugin.module.__name__ + ".true_moa"
            assert sys.modules[package + ".gate"].status()["installed"]
            return sys.modules[package]

    def turn(name: str, package: Any, *, blocked: bool = False, stream: bool = False) -> None:
        client = moa_loop.MoAChatCompletions("lab")
        messages = [{"role": "user", "content": "TASK_" + name}]
        prepared = client.prepare(messages)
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
            assert counts["alpha"] == {"RECOVER": 2, "REOPEN": 2, "CHALLENGE": 3}.get(name, 1)
            assert counts["beta"] == int(name == "SWITCH")
        success(f"{name} HTTP posts {dict(counts)}")

    try:
        package = register(folder)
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

        def concurrent(index: int) -> None:
            home, active = (other, peer) if index % 2 else (folder, package)
            with _plugin_home_scope(home):
                turn(f"PARALLEL{index}", active)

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
        return len(passed)
    finally:
        for manager in reversed(managers):
            manager.unload()


if __name__ == "__main__":
    from true_moa import offline

    result = offline.run(http=True)
    print(result["log"], end="")
    raise SystemExit(0 if result["ok"] else 1)
