"""Run isolated Hermes checks. Only the developer HTTP suite permits loopback."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent


def deny_network(event: str, args: tuple[Any, ...]) -> None:
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        raise PermissionError("True MoA offline check")


_CHILD = """
import runpy, sys
from true_moa.offline import deny_network

sys.addaudithook(deny_network)
namespace = runpy.run_path('selftest.py')
raise SystemExit(namespace['_exercise']())
"""
_HTTP_CHILD = """
import runpy

runpy.run_path('tests/http_acceptance.py')['_exercise']()
"""


@contextmanager
def isolated_environment(retries: int = 13) -> Iterator[dict[str, str]]:
    spec = importlib.util.find_spec("hermes_cli")
    if spec is None or not spec.origin:
        raise RuntimeError("Hermes Python environment required")
    core = Path(spec.origin).resolve().parent.parent
    inherited = ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "SYSTEMDRIVE", "PROGRAMFILES", "LANG")
    env = {name: os.environ[name] for name in inherited if name in os.environ}
    with tempfile.TemporaryDirectory(prefix="true-moa-offline-") as scratch:
        root = Path(scratch).resolve()
        profile = root / "profile"
        profile.mkdir()
        app = root / "hermes"
        data = app / "plugin-data" / "true-moa"
        data.mkdir(parents=True)
        paths = [str(core), *(p for p in sys.path if Path(p).name in {"site-packages", "dist-packages"})]
        env.update({
            "USERPROFILE": str(profile), "HOME": str(profile),
            "APPDATA": str(profile / "roaming"), "LOCALAPPDATA": str(profile / "local"),
            "XDG_CONFIG_HOME": str(profile / "config"), "XDG_CACHE_HOME": str(profile / "cache"),
            "XDG_DATA_HOME": str(profile / "data"), "XDG_STATE_HOME": str(profile / "state"),
            "TEMP": scratch, "TMP": scratch, "TMPDIR": scratch,
            "HERMES_HOME": str(app), "HERMES_INSTALL_STATE_DIR": str(root / "install-state"),
            "HERMES_TEST_ISOLATION": str(app), "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "PYTHONNOUSERSITE": "1", "PYTHONPATH": os.pathsep.join(paths), "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1", "UV_OFFLINE": "1", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        })
        preset = {
            "enabled": True, "fanout": "per_iteration",
            "reference_models": [{"provider": "openai", "model": "gpt-4o-mini", "enabled": True}],
            "aggregator": {"provider": "openai", "model": "gpt-4o"},
        }
        config = {"agent": {"api_max_retries": retries}, "moa": {"default_preset": "offline", "presets": {"offline": preset}}}
        (app / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
        (data / "state.json").write_text("{}", encoding="utf-8")
        yield env


def run(*, retries: int = 13, http: bool = False) -> dict[str, Any]:
    with isolated_environment(retries) as env:
        child = _HTTP_CHILD if http else _CHILD
        try:
            process = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c", child], cwd=_ROOT, env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Could not complete the isolated True MoA check") from exc
        lines = process.stdout.splitlines()
        passed = [line for line in lines if line.startswith("PASS  ")]
        failures = [line.split(" — ")[0] for line in lines if line.startswith("FAIL  ")]
        skipped = [line for line in lines if line.startswith("SKIP  ")]
        completed = f"{len(passed)} passed, {len(skipped)} skipped" in lines
        return {
            "ok": process.returncode == 0 and completed and bool(passed) and not failures,
            "passed": len(passed), "failed": failures, "skipped": skipped,
            "log": process.stdout + (process.stderr if process.returncode else ""),
        }
