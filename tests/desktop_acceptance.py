"""Run the real Hermes Desktop shell with a disposable plugin install and private gateway."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil
from hermes_cli.config_defaults import DEFAULT_CONFIG
from hermes_yaml import safe_load
from http_acceptance import ROOT, fixture_config

from true_moa.offline import isolated_environment


def stage(home: Path, port: int) -> None:
    plugin = home / "plugins" / "true-moa"
    files = ["__init__.py", "plugin.yaml", "pyproject.toml", "selftest.py", "desktop/plugin.js",
             "dashboard/manifest.json", "dashboard/plugin_api.py"]
    files.extend(str(path.relative_to(ROOT)) for path in (ROOT / "true_moa").glob("*.py"))
    for name in files:
        target = plugin / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, target)

    config = fixture_config(port)
    config.update({"_config_version": DEFAULT_CONFIG["_config_version"], "auxiliary": {"title_generation": {"enabled": False}}})
    presets = config["moa"]["presets"]
    presets["careful"] = dict(presets["lab"], reference_models=[
        *presets["lab"]["reference_models"], {"provider": "mock", "model": "beta", "enabled": True},
    ])
    config["plugins"]["entries"]["true-moa"]["settings"].update(enabled=True, language="en")
    (home / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
    (home / ".env").write_text("MOA_FIXTURE_KEY=desktop-fixture\n", encoding="utf-8")
    guidance = {"firstTimeSplash": "seen", "renameSplash": "not_applicable"}
    values = {"hermes.desktop.guidance.v1": json.dumps(guidance), "hermes.desktop.agentShell.v1": "false"}
    preferences = {"version": 1, "generation": "e2e-seed", "revision": 1, "values": values}
    (home / "ui-preferences.json").write_text(json.dumps(preferences), encoding="utf-8")

    reports = home / "plugin-data" / "true-moa" / "reports"
    reports.mkdir(parents=True)
    now = time.time()
    base = {"ts": now, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "turn": "sample", "preset": "lab"}
    calls = [
        dict(base, event="reference_call", label="mock:alpha", latency_ms=125, latency_source="worker", outcome="failed",
             attempt=1, input_tokens=0, output_tokens=0),
        dict(base, event="reference_retry", attempt=1, delay_s=10, retry_after_s=0),
        dict(base, event="reference_wait", attempt=1, actual_ms=10250, wait_result="slept"),
        dict(base, event="reference_call", label="mock:beta", latency_ms=950, latency_source="worker", outcome="ok",
             attempt=2, cost_status="estimated", cost_usd="0.012345", backup=True, input_tokens=45, output_tokens=3),
        dict(base, event="advisor_turn", outcome="accepted", attempts=2, total=1, healthy=1),
        dict(base, event="reference_call", preset="delayed", turn="pending", label="mock:alpha", outcome="failed",
             latency_ms=0, latency_source="worker", attempt=1),
        dict(base, event="gate_interrupted", preset="delayed", turn="pending", attempt=2),
        dict(base, event="reference_call", preset="delayed", turn="pending", label="mock:late", outcome="late",
             latency_source="unknown", attempt=2, usage_reported=False),
        dict(base, event="strategic_review", stage="before_release", outcome="APPROVE", calls=2, task_calls=2, task_usage_calls=1,
             task_input_tokens=45, task_output_tokens=3, task_reasoning_tokens=4, task_priced=1, task_cost_usd="0.012345"),
        dict(base, event="strategic_review", turn="cancelled", stage="after_release", outcome="UNCONFIRMED", reason="CALL_MISMATCH",
             task_calls=2, task_usage_calls=1, task_input_tokens=45, task_output_tokens=3, task_reasoning_tokens=0,
             task_priced=1, task_cost_usd="0.012345"),
        dict(base, event="strategic_review", turn="unknown", stage="after_release", outcome="UNCONFIRMED", reason="TIMEOUT",
             calls=0, task_calls=1, task_usage_calls=0),
    ]
    daily = reports / time.strftime("gate-%Y%m%d.jsonl", time.localtime(now))
    daily.write_text("".join(json.dumps(event) + "\n" for event in calls), encoding="utf-8")


def stop_backend(home: Path, started: float) -> None:
    # The gateway can detach from Electron and survive app.close().
    owned = []
    for proc in psutil.process_iter(["name", "create_time"]):
        if (proc.info["create_time"] or 0) < started - 1:
            continue
        if not (proc.info["name"] or "").lower().startswith(("python", "hermes", "electron", "node")):
            continue
        try:
            env = proc.environ()
            if env.get("HERMES_HOME") == env.get("HERMES_TEST_ISOLATION") == str(home):
                proc.terminate()
                owned.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    _, alive = psutil.wait_procs(owned, timeout=10)
    for proc in alive:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            continue
    _, remaining = psutil.wait_procs(alive, timeout=5)
    if remaining:
        raise RuntimeError("A test gateway did not shut down")


def main() -> None:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Run with Node and a built Hermes Desktop checkout")
    with isolated_environment() as env, socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        profile = Path(env["USERPROFILE"])
        # Hermes reserves HOME/.hermes for live databases even when HOME itself is temporary.
        home = Path(env["HERMES_HOME"])
        data = profile.parent / "user-data"
        for path in (data, Path(env["APPDATA"]), Path(env["LOCALAPPDATA"])):
            path.mkdir(mode=0o700)
        stage(home, endpoint.getsockname()[1])
        window = {"x": 0, "y": 0, "width": 1050, "height": 880, "isMaximized": False}
        (data / "window-state.json").write_text(json.dumps(window), encoding="utf-8")
        (data / "zoom-state.json").write_text('{"zoomLevel":0}', encoding="utf-8")
        core = Path(env["PYTHONPATH"].split(os.pathsep)[0])
        desktop = core / "apps" / "desktop"
        if not (desktop / "dist" / "electron-main.mjs").is_file():
            raise RuntimeError("Set PYTHONPATH to a Hermes checkout with a built apps/desktop")
        for name in ("DISPLAY", "XAUTHORITY", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE", "TRUE_MOA_EXPECT_LAYOUT"):
            if name in os.environ:
                env[name] = os.environ[name]
        if sys.platform == "linux":
            runtime = profile.parent / "run"
            runtime.mkdir(mode=0o700)
            env["XDG_RUNTIME_DIR"] = str(runtime)
        executable = Path(sys.executable)
        system_paths = [str(Path(env["WINDIR"]) / "System32"), env["WINDIR"]] if os.name == "nt" else ["/usr/bin", "/bin"]
        env.update(
            HERMES_DESKTOP_USER_DATA_DIR=str(data),
            HERMES_DESKTOP_IGNORE_EXISTING="1", HERMES_DESKTOP_ISOLATED_BACKEND="1",
            HERMES_DESKTOP_HERMES_ROOT=str(core), HERMES_DESKTOP_PYTHON=str(executable),
            HERMES_DESKTOP_APP_NAME=f"TrueMoA-{profile.parent.name}", HERMES_DESKTOP_SKIP_QUIT_CONFIRM="1",
            HERMES_DESKTOP_SKIP_PROTOCOL_REGISTRATION="1", HERMES_DESKTOP_CDP_PORT="off",
            PATH=os.pathsep.join([str(executable.parent), *system_paths]), MOA_FIXTURE_KEY="desktop-fixture",
            HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="localhost,127.0.0.1,::1",
            PIP_NO_INDEX="1", GIT_NO_LAZY_FETCH="1",
        )
        started = time.time()
        try:
            subprocess.run([node, str(Path(__file__).with_suffix(".cjs"))], env=env, cwd=desktop, check=True, timeout=240)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            from agent.redact import redact_sensitive_text

            for log_name in ("gateway-stdio.log", "gateway.log"):
                log_file = home / "logs" / log_name
                if log_file.is_file():
                    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
                    detail = redact_sensitive_text("\n".join(lines), force=True, redact_url_credentials=True)
                    print(log_name, detail[-2500:], file=sys.stderr)
            raise
        finally:
            stop_backend(home, started)
        config = safe_load((home / "config.yaml").read_text(encoding="utf-8"))
        settings = config["plugins"]["entries"]["true-moa"]["settings"]
        assert settings["max_elapsed_s"] == 17 and settings["preset_overrides"] == []
        assert settings["custom_retries"] == 3 and settings["adaptive_cache_keepalive_s"] == 180
        assert settings["cooldown_s"] == 23 and settings["adaptive_fanout"] is True
        assert settings["block_aggregator_fallback"] is True and settings["language"] == "en"
        print("PASS profile settings persisted and scoped reset survived shutdown")


if __name__ == "__main__":
    main()
