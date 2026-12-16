"""Long-running Hermes MoA regression with deterministic, network-free advisors."""

from __future__ import annotations

import argparse
import gc
import json
import logging
import math
import os
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from true_moa import offline

WARMUP = 256
INTERVAL = 250
MIB = 1024 * 1024


def strategic_soak(turns: int, max_growth: float) -> None:
    import psutil
    from agent import moa_loop

    from true_moa import checkpoints, gate, review, state, strategic

    state.resolve_state_path().write_text(json.dumps({
        "ladder": [0], "advisor_mode": "strategic", "advisor_budget": 2,
        "review_before_release": True, "review_after_release": True,
    }), encoding="utf-8")
    agent = SimpleNamespace(session_id="", _current_turn_id="", _interrupt_requested=False)
    client = moa_loop.MoAChatCompletions("offline", agent=agent)
    installed = gate.install()
    assert installed["installed"], installed
    calls = volume = completed = 0
    reserved = 0
    delayed: dict = {}
    process = psutil.Process()

    def advisors(slots, messages, **kwargs):
        nonlocal calls, volume
        calls += len(slots)
        volume += len(review.SYSTEM.encode()) + sum(len(m["content"].encode()) for m in messages)
        packet = json.loads(messages[-1]["content"])
        stage = ("consult", "decision", "before_release", "after_release", "before_release",
                 "repeated_failure", "before_release")[phase]
        assert packet["stage"] == stage
        assert packet["task"] == f"Build {index - 1 if phase == 3 else index}" + (" architecture" if phase == 1 else "")
        verdict = "BLOCK" if phase == 6 else "APPROVE"
        answer = json.dumps({"verdict": verdict, "impact": "test", "action": "inspect", "evidence": "sample"})
        if phase == 1 and calls == previous + 1:
            answer = "[failed: HTTP 503]"
        return [(moa_loop._slot_label(slots[0]), answer, None)]

    def aggregate(prepared, kwargs):
        nonlocal completed
        assert "Strategic Advisor" in prepared["guidance"]
        completed += 1
        return "worker"

    def sample():
        gc.collect()
        heap, peak = tracemalloc.get_traced_memory()
        print(f"turns={count} heap={heap / MIB:.3f} MiB peak={peak / MIB:.3f} MiB rss={process.memory_info().rss / MIB:.2f} MiB",
              file=sys.__stdout__, flush=True)
        return heap

    try:
        with (
            patch.object(moa_loop, "_run_references_parallel", advisors),
            patch.object(client, "_call_prepared_aggregator", aggregate),
            patch("hermes_cli.runtime_provider.resolve_runtime_provider", new=lambda **kwargs: {"base_url": "http://localhost/v1"}),
        ):
            tracemalloc.start()
            for index in range(WARMUP + turns):
                phase = index % 8
                previous = calls
                agent.session_id = f"session-{index // 8}"
                agent._current_turn_id = str(index)
                ids = dict(session_id=agent.session_id, turn_id=str(index))
                event = dict(**ids, tool_call_id=f"call-{index}", tool_name="create_release",
                             args={"commit": "a" * 40, "tag": "fixture"})
                rows = [{"role": "user", "content": f"Build {index}" + (" architecture" if phase == 1 else "")}]
                if phase in (2, 4, 6):
                    rows.append({"role": "tool", "name": "ci_check", "tool_call_id": f"tests-{index}", "content": json.dumps({"commit": "a" * 40, "tests": True, "ci": True})})
                if phase == 5:
                    rows.extend({"role": "tool", "content": text} for text in ("1 failed in 1s", "1 failed in 2s", "read ok"))
                assert client.create(messages=rows) == "worker"
                if phase == 0:
                    for _ in range(2):
                        assert json.loads(checkpoints.consult({"question": "Compare options"}, **ids))["remaining"] == 1
                elif phase == 2:
                    assert checkpoints.before(**event) is None
                    delayed = event
                    assert json.loads(checkpoints.consult({"question": "Another check"}, **ids))["verdict"] == "BUDGET"
                elif phase == 3:
                    receipt = {"commit": "a" * 40, "tag": "fixture", "published": True}
                    for _ in range(2):
                        checkpoints.after(**delayed, result=receipt, status="ok")
                    source = strategic.current(agent.session_id, delayed["turn_id"])
                    assert source and source.group.active_release is None and source.remaining == 0 and source.latest["verdict"] == "APPROVE"
                    strategic.close(agent.session_id, turn_id=delayed["turn_id"])
                    assert strategic.current(agent.session_id, delayed["turn_id"]) is None
                    delayed = {}
                elif phase == 4:
                    assert checkpoints.before(**event) is None
                    checkpoints.after(**event, status="cancelled")
                    source = strategic.current(**ids)
                    assert source and source.group.active_release is None and source.remaining == 1 and not source.claims and source.latest["verdict"] == "APPROVE"
                elif phase == 6:
                    assert (checkpoints.before(**event) or {}).get("action") == "block"
                assert calls - previous == (1, 2, 1, 1, 1, 1, 1, 0)[phase], (index, calls - previous)
                source = strategic.current(**ids)
                assert source
                if phase != 2:
                    strategic.close(**ids)
                    assert strategic.current(**ids) is None
                count = index + 1 - WARMUP
                if phase == 7 or count == turns:
                    strategic.close(agent.session_id)
                    reserved += sum(sum(item.claims.values()) for item in source.group.turns.values())
                    assert strategic.current(**ids) is None and source.group.active_release is None and reserved == 0
                if count == 0:
                    baseline = sample()
                    calls = volume = completed = 0
                    tracemalloc.reset_peak()
                    start = time.perf_counter()
                elif count > 0 and (count % INTERVAL == 0 or count == turns):
                    heap = sample()
            growth = (heap - baseline) / MIB
            assert completed == turns and growth <= max_growth and gate.status()["installed"], (completed, growth)
            print(f"PASS strategic turns={turns} warmup={WARMUP} workers={completed} calls={calls} bytes={volume} "
                  f"reserved={reserved} growth={growth:.3f} MiB elapsed={time.perf_counter() - start:.2f}s", file=sys.__stdout__)
    finally:
        tracemalloc.stop()
        strategic.clear()
        gate.uninstall()


def exercise(turns: int, max_growth: float, strategic: bool = False) -> None:
    if os.environ.get("HERMES_TEST_ISOLATION") != os.environ["HERMES_HOME"]:
        raise RuntimeError("An isolated Hermes profile is required")
    sys.addaudithook(offline.deny_network)
    logging.disable(logging.CRITICAL)
    if strategic:
        strategic_soak(turns, max_growth)
        return
    import psutil
    from agent import moa_loop

    from true_moa import gate, report, state

    process = psutil.Process()
    state_path = state.resolve_state_path()
    state_path.write_text(json.dumps({"ladder": [0], "adaptive_fanout": True}), encoding="utf-8")
    status = gate.install()
    if not status["installed"]:
        raise RuntimeError(status["missing"])
    client = moa_loop.MoAChatCompletions("offline")
    calls = 0
    delivered = 0

    def advisors(slots, messages, **kwargs):
        nonlocal calls
        calls += 1
        answer = marker
        if phase == 2 or (phase == 1 and calls == 1):
            answer = "[failed: HTTP 503]"
        return [(moa_loop._slot_label(slots[0]), answer, None)]

    def aggregate(prepared, kwargs):
        nonlocal delivered
        if phase == 2 or marker not in prepared["guidance"] or marker not in str(prepared["messages"]):
            raise AssertionError(f"Unauthorized or stale delivery on turn {index}")
        delivered += 1
        return marker

    def provider(**kwargs):
        return {"base_url": "http://localhost/v1"}

    def sample(completed):
        metrics = report.summary()["reference_telemetry"]
        cycles, remainder = divmod(completed, 4)
        expected = (cycles * 6 + (0, 1, 3, 5)[remainder], cycles * 2 + int(remainder >= 2) + int(remainder >= 3),
                    cycles + int(remainder >= 2), completed - cycles - int(remainder == 3))
        measured = (metrics["calls"], metrics["retried_runs"], metrics["recovered_runs"], delivered)
        if measured != expected:
            raise AssertionError(f"Turn {completed}: expected {expected}, got {measured}")
        gc.collect()
        heap, peak = tracemalloc.get_traced_memory()
        rss = process.memory_info().rss
        print(f"turns={completed - WARMUP} heap={heap / MIB:.3f} MiB peak={peak / MIB:.3f} MiB rss={rss / MIB:.2f} MiB",
              file=sys.__stdout__, flush=True)
        return heap

    try:
        with (
            patch.object(moa_loop, "_run_references_parallel", advisors),
            patch.object(client, "_call_prepared_aggregator", aggregate),
            patch("hermes_cli.runtime_provider.resolve_runtime_provider", provider),
        ):
            tracemalloc.start()
            for index in range(WARMUP + turns):
                phase = index % 4
                calls = 0
                marker = f"advice-{index:08d}"
                rows = [{"role": "user", "content": f"question-{index}"}]
                prepared = client.prepare(rows)
                try:
                    result = client.create(_moa_prepared_request=prepared, messages=rows)
                except gate.MoaReferenceOutage:
                    if phase != 2:
                        raise
                else:
                    if phase == 2 or result != marker:
                        raise AssertionError(f"Wrong response on turn {index}")
                if calls != (1, 2, 2, 1)[phase]:
                    raise AssertionError(f"Unexpected advisor count {calls} on turn {index}")
                count = index + 1 - WARMUP
                if count == 0:
                    baseline = sample(WARMUP)
                    tracemalloc.reset_peak()
                    start = time.perf_counter()
                elif count > 0 and (count % INTERVAL == 0 or count == turns):
                    heap = sample(index + 1)
            growth = (heap - baseline) / MIB
            elapsed = time.perf_counter() - start
            if growth > max_growth:
                raise AssertionError(f"Retained Python heap grew {growth:.3f} MiB (limit {max_growth:g} MiB)")
            if not gate.status()["installed"]:
                raise AssertionError("Lost Hermes integration during soak")
            print(f"PASS turns={turns} warmup={WARMUP} delivered={delivered - 3 * WARMUP // 4} "
                  f"blocked={(turns + 1) // 4} recovered={(turns + 2) // 4} growth={growth:.3f} MiB elapsed={elapsed:.2f}s",
                  file=sys.__stdout__)
    finally:
        tracemalloc.stop()
        gate.uninstall()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turns", type=int, default=3000)
    parser.add_argument("--max-growth-mib", type=float, default=4)
    parser.add_argument("--strategic", action="store_true")
    args = parser.parse_args()
    if args.turns < 4 or not math.isfinite(args.max_growth_mib) or args.max_growth_mib < 0:
        parser.error("Use at least four turns and a finite, non-negative heap growth limit.")
    child = "import runpy, sys; runpy.run_path('tests/soak.py')['exercise'](int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == 'True')"
    with offline.isolated_environment() as env:
        command = [sys.executable, "-S", "-B", "-u", "-c", child, str(args.turns), str(args.max_growth_mib), str(args.strategic)]
        return subprocess.call(command, env=env, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
