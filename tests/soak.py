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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from true_moa import offline

WARMUP = 256
INTERVAL = 250
MIB = 1024 * 1024


def exercise(turns: int, max_growth: float) -> None:
    if os.environ.get("HERMES_TEST_ISOLATION") != os.environ["HERMES_HOME"]:
        raise RuntimeError("An isolated Hermes profile is required")
    sys.addaudithook(offline.deny_network)
    logging.disable(logging.CRITICAL)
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
    args = parser.parse_args()
    if args.turns < 4 or not math.isfinite(args.max_growth_mib) or args.max_growth_mib < 0:
        parser.error("Use at least four turns and a finite, non-negative heap growth limit.")
    child = "import runpy, sys; runpy.run_path('tests/soak.py')['exercise'](int(sys.argv[1]), float(sys.argv[2]))"
    with offline.isolated_environment() as env:
        command = [sys.executable, "-B", "-u", "-c", child, str(args.turns), str(args.max_growth_mib)]
        return subprocess.call(command, env=env, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
