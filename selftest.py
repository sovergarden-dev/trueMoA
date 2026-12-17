"""Offline acceptance probe for the True MoA gate.

Runs against the *live* Hermes core with the reference model replaced by a
controlled outage — no network, no provider calls, no real turn. Every assertion
below is a recovery guarantee the gate is supposed to provide:

  A. the gate verifies and wraps the exact seams it depends on;
  B. a failing reference is retried on the ladder before anything else happens;
  C. when the ladder is exhausted the fan-out raises instead of returning
     `[failed: ...]`, so the aggregator never acts on a dead turn;
  D. the failure is never written into `_ref_cache_outputs`;
  E. a later turn receives a fresh ladder and cannot inherit an outage flag;
  F. `moa_reference` can no longer be answered by the main/aggregator model;
  G. a healthy fan-out passes through untouched and *is* cached;
  H. a disarmed gate restores stock behaviour exactly;
  I. uninstall restores every original Hermes attribute cleanly;
  J. plugin manifest, dynamic retry ladders, and telemetry sandbox isolation;
  K. secondary reference fallback activates on failure threshold and preserves fail-closed;
  Z. live config and state files are strictly unmodified (hard trap + SHA-256 verification).

Run:
    <hermes-env>/venv/Scripts/python.exe true-moa/selftest.py
Exit code 0 = every guarantee held.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib
import inspect
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    import hermes_yaml as yaml  # type: ignore[import-untyped,no-redef]

PLUGIN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PLUGIN_DIR))

from true_moa import cli, decisions, doctor, gate, offline, optimize, report, slash, state

FAILURES: list[str] = []
CHECKS: list[str] = []


class _DummyCtx:
    def __init__(self, initial=None):
        self.store = dict(initial or {})

    def get_config(self, key, default=None):
        return self.store.get(key, default)

    def set_config(self, key, value):
        self.store[key] = value


def check(name: str, condition: bool, detail: str = "") -> None:
    CHECKS.append(f"{'PASS' if condition else 'FAIL'}  {name}{(' — ' + detail) if detail else ''}")
    if not condition:
        FAILURES.append(name)


def _legacy() -> bool:
    return gate.status()["layout"] == "legacy_9"


def main() -> int:
    result = offline.run()
    print(result["log"], end="")
    return 0 if result["ok"] else 1


def _check_policy_changes(moa: Any, assembly: Any, api: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "offline policy probe"}]
    ref = preset["reference_models"][0]
    label = moa._slot_label(ref)
    state.save({**state.DEFAULTS, "custom_retries": 1, "min_healthy_references": 2})
    client = moa.MoAChatCompletions(preset_name)
    with patch.object(moa, "_run_references_parallel", return_value=[(label, "OK", None)]) as run:
        prepared = client.prepare(messages)
        check("P1 impossible quorum stops before dispatch and fails doctor",
              bool(prepared.get("_true_moa_outage")) and not run.called and not doctor.run_structured()["ok"])
        state.save({"min_healthy_references": 0})
        for slots in ([dict(ref, enabled=False)], [ref, ref], [preset["aggregator"]]):
            with patch.object(moa, "_resolve_preset_cached", return_value=({**preset, "reference_models": slots}, {})):
                guarded = client.prepare(messages)
                check(f"P2 invalid advisor set {len(slots)} enabled={slots[0].get('enabled', True)}",
                      bool(guarded.get("_true_moa_outage")) and not run.called)
    for adaptive in (True, False):
        client = moa.MoAChatCompletions(preset_name)
        state.save({"adaptive_fanout": adaptive, "guard_empty_responses": False})
        with patch.object(moa, "_run_references_parallel", return_value=[(label, "(empty response)", None)]) as run:
            older = client.prepare(messages)
            state.save({"guard_empty_responses": True})
            prepared = client.prepare(messages)
            blocked = False
            with patch.object(client, "_call_prepared_aggregator") as actor:
                try:
                    client.create(_moa_prepared_request=older)
                except gate.MoaReferenceOutage:
                    blocked = True
            check(f"P3 policy change invalidates cache and prepared advice adaptive={adaptive}",
                  run.call_count == 2 and blocked and not actor.called and bool(prepared.get("_true_moa_outage")))
    agent = SimpleNamespace(_interrupt_requested=False)
    with patch.object(moa, "_run_references_parallel", side_effect=RuntimeError("executor unavailable")):
        if _legacy():
            assembly._append_moa_context(agent, messages, preset, "probe")
            stopped = False
            with patch.object(api, "build_request_payload") as payload:
                try:
                    api.build_api_request(agent, api_messages=messages, _moa_prepared_request=None)
                except gate.MoaReferenceOutage:
                    stopped = True
            check("P4 one-shot executor exception blocks the main request", stopped and not payload.called)
        else:
            failed = client.prepare(messages)
            stopped = False
            with patch.object(client, "_call_prepared_aggregator") as actor:
                try:
                    client.create(_moa_prepared_request=failed)
                except gate.MoaReferenceOutage:
                    stopped = True
            check("P4 executor exception blocks the main request",
                  stopped and bool(failed.get("_true_moa_outage")) and not actor.called)
    before = report.summary()["reference_telemetry"]
    usage = moa.CanonicalUsage(input_tokens=100, output_tokens=12)
    accounting = moa._RefAccounting(usage)
    state.save({"custom_retries": 0, "ladder": [0]})
    with patch.object(moa, "_run_references_parallel", side_effect=[
        [(label, "(empty response)", accounting)], [(label, "Good", accounting)],
    ]), patch.object(moa, "call_llm", return_value=SimpleNamespace(choices=[SimpleNamespace(message={"content": "synthesized"})])):
        if _legacy():
            assembly._append_moa_context(agent, messages, preset, "probe")
            delivered = "synthesized" in messages[0]["content"]
        else:
            delivered = not client.prepare(messages).get("_true_moa_outage")
    after = report.summary()["reference_telemetry"]
    check("P5 one-shot telemetry includes rejected answers and retries",
          delivered and after["calls"] - before["calls"] == 2
          and after["total_input_tokens"] - before["total_input_tokens"] == 200 and after["failed"] - before["failed"] == 1)
    state.save({"custom_retries": 1})
    with patch.object(moa.MoAChatCompletions, "_run_fanout", lambda *_args: []):
        check("P6 detached live method invalidates health", not gate.status()["installed"] and not doctor.run_structured()["ok"])
    check("P7 restored method returns to healthy",
          gate.status()["installed"] and len(gate.status()["wrapped"]) == gate.status()["total_seams"] == (9 if _legacy() else 8))


def _check_presets(moa: Any, assembly: Any, api: Any, name: str, preset: dict[str, Any]) -> None:
    state.save({**state.DEFAULTS, "custom_retries": 1})
    scoped = api.apply_settings_patch({"min_healthy_references": 2}, preset=name)
    common = api.apply_settings_patch({"max_elapsed_s": 14})
    effective = api.build_dashboard_snapshot(preset=name)
    check("S1 a preset inherits subsequent edits while retaining its own quorum",
          scoped["overrides"] == ["min_healthy_references"] and effective["settings"]["max_elapsed_s"] == 14
          and common["settings"]["min_healthy_references"] == 0 and not common["doctor"]["ok"]
          and effective["doctor"]["required"] == 2 and "preset_overrides" not in common["settings"])
    rows = [{"role": "user", "content": "probe"}]
    with patch.object(moa, "_run_references_parallel", return_value=[]) as dispatched:
        prepared = moa.MoAChatCompletions(name).prepare(rows)
        agent = SimpleNamespace(_current_turn_id="scoped")
        if _legacy():
            assembly._append_moa_context(agent, rows, preset, "probe")
        verdict = gate.handle_moa_fanout_verdict(
            preset_name=name, preset_config=preset, active_slots=preset["reference_models"],
            aggregator=preset["aggregator"], reference_outputs=[{"label": "advisor", "text": "OK"}],
        )
        check("S2 persistent, unnamed one-shot and native verdict paths enforce the same preset",
              bool(prepared.get("_true_moa_outage")) and (not _legacy() or bool(agent._true_moa_oneshot.outage))
              and not dispatched.called and (verdict or {}).get("action") == "abort")
    rejected = 0
    for selected, changes in (("absent", {"cooldown_s": 1}), (name, {"enabled": False}), (name, {"language": "vi"})):
        try:
            api.apply_settings_patch(changes, preset=selected)
        except ValueError:
            rejected += 1
    for field, value in (("adaptive_max_interval", 1), ("fallback_trigger_attempts", 0), ("ladder", [1, -1])):
        try:
            api.apply_settings_patch({field: value}, preset=name)
        except ValueError:
            rejected += 1
    invalid_inheritance = 0
    for selected, fields in (("", ["ladder"]), (name, []), (name, ["language"]), (name, ["invalid"])):
        try:
            api.apply_settings_patch({"inherit_fields": fields}, preset=selected)
        except ValueError:
            invalid_inheritance += 1
    state.save_preset(name, {"custom_retries": 3, "sync_hermes_retries": False, "ladder": [0]})
    inherited = api.api_patch_settings(api.SettingsPatchBody(inherit_fields=["ladder"]), preset=name)
    check("Resetting the schedule keeps unrelated preset fields and rejects invalid scope",
          invalid_inheritance == 4 and inherited["overrides"] == ["min_healthy_references"]
          and inherited["settings"]["custom_retries"] == 1 and inherited["settings"]["ladder"] == common["settings"]["ladder"])
    restored = api.apply_settings_patch({}, preset=name, reset=True)
    check("S3 unknown presets and scoped global changes are rejected, reset restores inheritance",
          rejected == 6 and restored["overrides"] == [] and restored["settings"] == common["settings"]
          and restored["doctor"]["ok"] and state.load()["preset_overrides"] == [])
    state.save({"max_elapsed_s": 0})
    backup = "secondary_reference_model"
    toggle = "enable_secondary_fallback"
    for base_enabled, field in ((False, backup), (True, toggle)):
        state.save({backup: "apo:spare" if base_enabled else "", toggle: base_enabled})
        state.save_preset(name, {backup: "" if base_enabled else "apo:spare", toggle: not base_enabled, "cooldown_s": 17})
        before = state.load()
        rejected_restore = False
        try:
            api.apply_settings_patch({"inherit_fields": [field]}, preset=name)
        except ValueError:
            rejected_restore = True
        check(f"Reject incomplete backup inheritance for {field}", rejected_restore and state.load() == before)
        paired = api.apply_settings_patch({"inherit_fields": [backup, toggle]}, preset=name)
        check(f"Restore the pair and keep cooldown with profile failover {base_enabled}",
              paired["overrides"] == ["cooldown_s"] and paired["settings"][toggle] == base_enabled
              and paired["settings"][backup] == before[backup])
    for override, change in (({toggle: True}, {backup: "", toggle: False}), ({backup: ""}, {toggle: True})):
        state.save({toggle: False, backup: "apo:spare"})
        state.save_preset(name, override, reset=True)
        before = state.load()
        blocked = False
        try:
            api.api_patch_settings(api.SettingsPatchBody(**change))
        except api.HTTPException as exc:
            blocked = exc.status_code == 400 and name in exc.detail
        check(f"Profile edits protect presets overriding {next(iter(override))}", blocked and state.load() == before)
    state.save({toggle: False, backup: ""})
    state.save_preset(name, {backup: ""}, reset=True)
    before = state.load()
    ok, reason = slash.configure_fallback(["apo:spare"])
    check("The fallback command checks inherited settings", not ok and name in reason and state.load() == before)
    state.save({backup: "apo:spare"})
    state.save_preset(name, {toggle: True, backup: "apo:custom"}, reset=True)
    api.apply_settings_patch({backup: "", toggle: False})
    saved = state.for_preset(name)
    check("Clearing profile backups preserves a preset with its own chain",
          saved[toggle] and saved[backup] == "apo:custom" and state.load()[backup] == "")
    state.save_preset(name, {}, reset=True)
    state.save({backup: "", toggle: False})

    ref = preset["reference_models"][0]
    config = dict(state.DEFAULTS, ladder=[10], enable_secondary_fallback=True, fallback_trigger_attempts=2,
                  secondary_reference_model=f"alias:{ref['model']}", adaptive_fanout=True, adaptive_cache_keepalive_s=300)
    host = {"moa": {"presets": {name: preset}}, "agent": {"turn_liveness": {"timeout_s": 10}},
            "prompt_caching": {"cache_ttl": "5m"}, "auxiliary": {"moa_reference": {"fallback_chain": [ref]}}}
    with patch("hermes_cli.runtime_provider.resolve_runtime_provider", return_value={"base_url": "http://localhost/v1"}):
        result = doctor.run_structured(config=config, host_config=host, telemetry={})
        checks = {row["id"]: row for row in result["checks"]}
        check("S4 Doctor detects backup aliases, overlapping routes, unreachable retry and cache intervals",
              not result["ok"] and checks["routing"]["level"] == checks["fallback"]["level"] == "fail"
              and "fallback_chain" in checks["routing"]["detail"] and "alias:" in checks["routing"]["detail"]
              and "10s" in checks["ladder"]["detail"] and "2 failures" in checks["ladder"]["detail"]
              and "300s" in checks["cache_efficiency"]["detail"])
        shared = dict(preset, aggregator={"provider": "alias", "model": ref["model"]})
        shared_host = {"moa": {"presets": {name: shared}}}
        disabled = dict(state.DEFAULTS, block_aggregator_fallback=False)
        warning = doctor.run_structured(config=disabled, host_config=shared_host, telemetry={})
        blocked = doctor.run_structured(config=state.DEFAULTS, host_config=shared_host, telemetry={})
        repeated = {"moa": {"presets": {name: dict(shared, reference_models=[ref, ref])}}}
        duplicate = doctor.run_structured(config=disabled, host_config=repeated, telemetry={})
        check("Doctor only permits shared aggregator roles when explicitly configured",
              warning["ready"] and any(c["id"] == "routing" and c["level"] == "warn" for c in warning["checks"])
              and not blocked["ready"] and not duplicate["ready"])


def _check_strategic(moa: Any, assembly: Any, api: Any, name: str, preset: dict[str, Any]) -> None:
    from true_moa import checkpoints, strategic

    agent = SimpleNamespace(session_id="fixture-review", _current_turn_id="one", _interrupt_requested=False)
    client = moa.MoAChatCompletions(name, agent=agent)
    rows = [{"role": "user", "content": "Compare architecture options"}]
    config = api.apply_settings_patch({"advisor_mode": "strategic", "advisor_budget": 3, "simulate_advisor": True}, preset=name)
    check("Strategic settings inherit Classic and opt-in release defaults",
          config["settings"]["advisor_mode"] == "strategic"
          and state.load()["advisor_mode"] == "classic"
          and config["settings"]["advisor_budget"] == 3
          and config["settings"]["review_before_release"] is False
          and config["settings"]["review_after_release"] is False)
    event = {"session_id": agent.session_id, "turn_id": "one", "tool_name": "create_release",
             "tool_call_id": "release", "args": {"target_commitish": "c" * 40, "tag_name": "mock"}}
    proof = {"role": "tool", "name": "ci_check", "content": json.dumps({"commit": "c" * 40, "tests": "passed", "ci": "success"})}
    with patch.object(moa, "_run_references_parallel", return_value=[]) as dispatched:
        prepared = client.prepare(rows)
        default_held = checkpoints.before(**event)
        check("Strategic defaults skip release gating and omit release prompt sentences",
              default_held is None and "Before release obtain" not in str(prepared.get("guidance"))
              and "After release require" not in str(prepared.get("guidance")) and not dispatched.called)
    api.apply_settings_patch({"review_before_release": True, "review_after_release": True}, preset=name)
    with patch.object(moa, "_run_references_parallel", return_value=[]) as dispatched:
        prepared = client.prepare(rows)
        held = checkpoints.before(**event)
        check("Strategic simulation cannot approve release or contact advisors",
              "SIMULATED" in str(prepared.get("guidance")) and (held or {}).get("action") == "block" and not dispatched.called)
    api.apply_settings_patch({"simulate_advisor": False}, preset=name)
    label = moa._slot_label(preset["reference_models"][0])
    for verdict in ("REVISE", "BLOCK", "NEED_EVIDENCE", "ESCALATE", "APPROVE"):
        agent._current_turn_id = event["turn_id"] = verdict
        data = json.dumps({"verdict": verdict, "impact": "scope", "evidence": "unit test", "action": "compare"})
        with patch.object(moa, "_run_references_parallel", return_value=[(label, data, None)]) as refs:
            client.prepare([{"role": "user", "content": "Check the build"}, dict(proof, tool_call_id=f"check-{verdict}")])
            held = checkpoints.before(**event)
            allowed = held is None if verdict == "APPROVE" else (held or {}).get("action") == "block" and verdict in held["message"]
            check(f"Strategic release decision {verdict}", allowed and refs.call_count == 1)
            if verdict == "APPROVE":
                receipt = {"published": True, "release_id": "fixture", "tag_name": "mock", "commit": "c" * 40}
                checkpoints.after(**event, result=receipt, status="ok")
                check("Strategic fresh review uses the published result", refs.call_count == 2 and "release_id" in str(refs.call_args))
    agent._current_turn_id = event["turn_id"] = "evidence"
    question = {"role": "user", "content": "Check the build"}
    proof = dict(proof, tool_call_id="initial")
    with patch.object(moa, "_run_references_parallel", return_value=[(label, data, None)]) as refs:
        for evidence in ([], [proof, {"role": "tool", "content": "1 failed"}],
                         [{"role": "tool", "content": proof["content"].replace("c" * 40, "b" * 40)}]):
            client.prepare([question, *evidence])
            check("Missing, failed or unrelated checks stop release", "NEED_EVIDENCE" in str(checkpoints.before(**event)) and not refs.called)
        client.prepare([question, proof])
        check("Trimming a failure cannot reinstate earlier evidence", "NEED_EVIDENCE" in str(checkpoints.before(**event)) and not refs.called)
        proof = dict(proof, tool_call_id="recheck")
        client.prepare([question, proof])
        shell = dict(event, tool_name="terminal")
        for command in ("gh release create --help", "npm publish --dry-run", "gh release create x --draft", "echo 'gh release create demo'"):
            check(f"Preview or inert text skips review ({command})", checkpoints.before(**dict(shell, args={"command": command})) is None and not refs.called)
        actual = dict(shell, args={"command": "gh -R example/repo release create mock --target " + "c" * 40})
        shell_reply = checkpoints.before(**actual)
        check("Repository flag still requires review and per-call shell approval",
              isinstance(shell_reply, dict) and shell_reply.get("action") == "approve"
              and str(shell_reply.get("rule_key", "")).startswith("true_moa_shell_release:")
              and refs.call_count == 1)
        checkpoints.after(**actual, status="ok", result={"exit_code": 0, "output": "nothing published"})
        post_guidance = str(client.prepare([question, proof])["guidance"])
        check("Exit zero alone cannot confirm a release",
              "UNCONFIRMED" in post_guidance and "SHELL_UNVERIFIED" in post_guidance and refs.call_count == 1)
    agent._current_turn_id = "one-shot"
    if _legacy():
        with patch.object(moa, "_run_references_parallel", return_value=[(label, data, None)]) as refs:
            assembly._append_moa_context(agent, rows, preset, rows[0]["content"])
            check("Strategic one-shot delivers the review once", refs.call_count == 1 and "APPROVE" in rows[0]["content"])
    api.apply_settings_patch({"advisor_budget": 4}, preset=name)
    agent._current_turn_id = "manual"
    client.prepare([question])
    decline = data.replace("APPROVE", "REVISE")
    with patch.object(moa, "_run_references_parallel", side_effect=[[(label, vote, None)] for vote in (decline, data, data, decline)]) as refs:
        for target, result, resolved in (("a", "failed", False), ("b", "passed", False), ("a", "passed", True)):
            args = {"question": "Proceed?", "issue_id": "build", "evidence": json.dumps({"commit": target * 40, "ci": result})}
            answer = json.loads(checkpoints.consult(args, session_id=agent.session_id, turn_id="manual"))
            check(f"Manual review of {target} with {result} checks resolves only its own issue",
                  answer["verdict"] == ("REVISE" if result == "failed" else "APPROVE")
                  and report.summary()["strategic"]["recent"][0]["resolved"] is resolved)
        checkpoints.consult(args, session_id=agent.session_id, turn_id="manual")
        check("Manual approval replay reuses the verdict", refs.call_count == 3)
        args["evidence"] = json.dumps({"commit": "a" * 40, "ci": "failed"})
        for _ in range(2):
            answer = json.loads(checkpoints.consult(args, session_id=agent.session_id, turn_id="manual"))
            check("Recurring manual objection remains open", answer["verdict"] == "REVISE" and refs.call_count == 4)
        agent._current_turn_id = "after-recurrence"
        guidance = client.prepare([question])["guidance"]
        objections = json.loads(guidance.split("\n")[-1])["open_objections"]
        check("The next turn receives the recurring objection once", [item["verdict"] for item in objections] == ["REVISE"]
              and report.summary()["strategic"]["recent"][0]["opened_count"] == 1)
    strategic.close(agent.session_id)
    agent.session_id = "fixture-accounting"
    agent._current_turn_id = "cancelled"
    client.consume_reference_usage()
    start = report.summary()["reference_telemetry"]
    account = moa._RefAccounting(moa.CanonicalUsage(input_tokens=45, output_tokens=3), cost_usd=0.02, cost_status="actual")
    with patch.object(moa, "_run_references_parallel", return_value=[(label, "[skipped: interrupted by user]", None)]) as refs:
        cancelled = client.prepare([{"role": "user", "content": "Compare architecture options"}])
        check("Interrupted review leaves missing token usage unknown",
              cancelled.get("_true_moa_interrupted") and report.summary()["strategic"]["recent"][0].get("task_input_tokens") is None)
        late = refs.call_args.kwargs["late_accounting_sink"]
        late(label, account)
        late(label, account)
    usage, cost = client.consume_reference_usage()
    summary = report.summary()
    total = summary["reference_telemetry"]
    latest = summary["strategic"]["recent"][0]
    check("A replayed late callback reaches Hermes, the turn and model totals exactly once",
          (usage.input_tokens, usage.output_tokens, cost) == (45, 3, 0.02)
          and (latest["task_input_tokens"], latest["task_output_tokens"], latest["task_cost_usd"]) == (45, 3, "0.02")
          and total["calls"] - start["calls"] == 1 and total["total_input_tokens"] - start["total_input_tokens"] == 45)
    strategic.close(agent.session_id)
    api.apply_settings_patch({"advisor_budget": 16}, preset=name)
    _check_resolution_history(moa, name, label)
    api.apply_settings_patch({}, preset=name, reset=True)


def _check_resolution_history(moa: Any, name: str, label: str) -> None:
    from true_moa import checkpoints, strategic

    agent = SimpleNamespace(session_id="resolution-history", _current_turn_id="publish", _interrupt_requested=False)
    client = moa.MoAChatCompletions(name, agent=agent)
    task = {"role": "user", "content": "Check the build"}
    target = {"commit": "a" * 40, "tag": "fixture"}
    operation = dict(session_id=agent.session_id, turn_id="publish", tool_call_id="publish", tool_name="create_release", args=target)

    def row(call: str, **fields: Any) -> dict[str, str]:
        return {"role": "tool", "name": "ci_check", "tool_call_id": call, "content": json.dumps(dict(target, **fields))}

    def vote(verdict: str) -> list[tuple[str, str, None]]:
        return [(label, json.dumps(dict(verdict=verdict, impact="delivery", evidence="fixture", action="verify")), None)]

    with patch.object(moa, "_run_references_parallel", return_value=vote("APPROVE")) as refs:
        client.prepare([task, row("tests", tests=True, ci=True)])
        check("Resolution history starts with a reviewed target", checkpoints.before(**operation) is None)
        checkpoints.after(**operation, status="ok", result=dict(target, published=True))
        total = report.summary()["strategic"].get("resolved", 0)
        for start, stop in ((0, 64), (64, 128), (128, 129)):
            agent._current_turn_id = f"fail-{start}"
            refs.return_value = vote("BLOCK")
            failures = [row(f"bad-{i}", check_id=f"job{i}", error="AssertionError: job") for i in range(start, stop)]
            check(f"New objections up to check {stop} reach the worker", "BLOCK" in client.prepare([task, *failures])["guidance"])
            agent._current_turn_id = f"fix-{start}"
            refs.return_value = vote("APPROVE")
            repairs = [row(f"ok-{i}", check_id=f"job{i}", success=True) for i in range(start, stop)]
            current = json.loads(client.prepare([task, *repairs])["guidance"].split("\n")[-1])
            check(f"All {stop} resolutions survive history rollover",
                  current["verdict"] == "APPROVE" and "open_objections" not in current
                  and sum(len(item["checks"]) for item in current["assessments"]) == stop - start
                  and report.summary()["strategic"]["resolved"] == total + stop)
        checkpoints.after("ci_check", {}, session_id=agent.session_id, turn_id="fix-0", tool_call_id="ok-0", status="cancelled")
        agent._current_turn_id = "after-cancellation"
        status = json.loads(client.prepare([task])["guidance"].split("\n")[-1])
        check("Cancellation restores only the affected check", [item["checks"] for item in status["open_objections"]] == [["job0"]])
        final = client.prepare([task, row("new-0", check_id="job0", success=True)])
        check("A fresh result closes that objection without reopening another",
              "open_objections" not in final["guidance"] and report.summary()["strategic"]["resolved"] == total + 129)
    strategic.close(agent.session_id)


def _check_native_strategic_fail_closed(api_mod: Any, preset_name: str, preset: dict[str, Any]) -> None:
    from true_moa import checkpoints

    class _FakeReg:
        def __init__(self, hooks: dict[str, list[Any]], name: str, cb: Any) -> None:
            self._hooks, self._name, self._cb = hooks, name, cb

        def unregister(self) -> None:
            if self._cb in self._hooks.get(self._name, []):
                self._hooks[self._name].remove(self._cb)

    class _FakeManager:
        def __init__(self, fail_on: str = "") -> None:
            self.hooks: dict[str, list[Any]] = {}
            self.fail_on = fail_on

        def iter_hook_callbacks(self, name: str) -> list[Any]:
            return list(self.hooks.get(name, ()))

    class _FakeCtx:
        def __init__(self, fail_on: str = "") -> None:
            self._manager = _FakeManager(fail_on=fail_on)
            self.tools: list[str] = []

        def register_hook(self, name: str, cb: Any) -> Any:
            if name == self._manager.fail_on:
                raise RuntimeError(f"simulated hook failure: {name}")
            self._manager.hooks.setdefault(name, []).append(cb)
            return _FakeReg(self._manager.hooks, name, cb)

        def register_tool(self, name: str, **_kw: Any) -> None:
            self.tools.append(name)

    orig_ctx = checkpoints._context
    try:
        bad_ctx = _FakeCtx(fail_on="pre_tool_call")
        checkpoints.bind(bad_ctx)
        bad_res = gate.activate_native_hooks(bad_ctx)
        bad_status = gate.status(base_config=state.load(), selected_preset="")
        bad_doc = doctor.run_structured(config=state.load(), selected="")
        bad_snap = api_mod.build_dashboard_snapshot(preset="")
        check("Native partial hook registration failure rolls back and agrees across status/doctor/api",
              bad_res["installed"] is False and bad_res["ok"] is False
              and "hook:pre_tool_call" in bad_res["missing"]
              and bad_ctx._manager.iter_hook_callbacks("moa_fanout_verdict") == []
              and bad_status["compat_ok"] is False and bad_doc["ok"] is False
              and bad_snap["native_compatibility"]["compat_ok"] is False
              and "hook:pre_tool_call" in bad_snap["native_compatibility"]["hooks_missing"],
              f"res={bad_res['missing']}, doc_ok={bad_doc['ok']}")

        good_ctx = _FakeCtx()
        checkpoints.bind(good_ctx)
        res1 = gate.activate_native_hooks(good_ctx)
        res2 = gate.activate_native_hooks(good_ctx)
        check("Native hook activation registers 4 required hooks idempotently without true_moa_consult",
              res1["installed"] is True and res2["installed"] is True and good_ctx.tools == []
              and all(len(good_ctx._manager.iter_hook_callbacks(h)) == 1
                      for h in ("moa_fanout_verdict", "auxiliary_fallback_policy", "pre_tool_call", "on_session_end")),
              str({k: len(v) for k, v in good_ctx._manager.hooks.items()}))

        gate.deactivate_native_hooks()
        state.save({**state.DEFAULTS, "enabled": True, "advisor_mode": "classic"})
        state.save_preset(preset_name, {"advisor_mode": "strategic", "review_before_release": False, "review_after_release": False}, reset=True)
        gate.activate_native_hooks(good_ctx)
        base = state.load()
        compat_all = gate.native_compatibility(base, selected_preset="")
        status_all = gate.status(base_config=base, selected_preset="")
        doc_all = doctor.run_structured(config=base, selected="")
        snap_all = api_mod.build_dashboard_snapshot(preset="")
        verdict_strat = gate.handle_moa_fanout_verdict(
            preset_name=preset_name, preset_config=preset, active_slots=preset["reference_models"],
            aggregator=preset["aggregator"], reference_outputs=[{"label": "a", "text": "ok"}],
            session_id="s-nat", turn_id="t-nat",
        )
        rel_no_ckpt = checkpoints.before_native("create_release", {"commit": "a" * 40}, session_id="s-nat", turn_id="t-nat")
        check("Native default Classic + Strategic override fails closed consistently and aborts verdict",
              compat_all["compat_ok"] is False and compat_all["strategic_overrides"] == [preset_name]
              and status_all["compat_ok"] is False and doc_all["ok"] is False
              and snap_all["native_compatibility"]["compat_ok"] is False
              and (verdict_strat or {}).get("action") == "abort"
              and rel_no_ckpt is None,
              f"compat={compat_all['compat_ok']}, doc={doc_all['ok']}, verdict={verdict_strat}")

        gate.deactivate_native_hooks()
        state.save({**state.DEFAULTS, "enabled": True, "advisor_mode": "strategic", "review_before_release": True})
        state.save_preset(preset_name, {"advisor_mode": "classic"}, reset=True)
        gate.activate_native_hooks(good_ctx)
        base2 = state.load()
        status_classic = gate.status(state.for_preset(preset_name, base2), base_config=base2, selected_preset=preset_name)
        doc_classic = doctor.run_structured(config=base2, selected=preset_name)
        snap_classic = api_mod.build_dashboard_snapshot(preset=preset_name)
        status_def = gate.status(base2, base_config=base2, selected_preset="")
        doc_def = doctor.run_structured(config=base2, selected="")
        snap_def = api_mod.build_dashboard_snapshot(preset="")
        unconfirmed_blk = checkpoints.before_native("create_release", {"commit": "a" * 40}, session_id="s-cls", turn_id="t-cls")
        blank_accept = gate.handle_moa_fanout_verdict(
            preset_name=preset_name, preset_config=preset, active_slots=preset["reference_models"],
            aggregator=preset["aggregator"], reference_outputs=[{"label": "a", "text": "healthy advice"}],
            session_id="", turn_id="t-blank",
        )
        blank_blk = checkpoints.before_native("create_release", {"commit": "a" * 40}, session_id="", turn_id="t-blank")
        cls_accept = gate.handle_moa_fanout_verdict(
            preset_name=preset_name, preset_config=preset, active_slots=preset["reference_models"],
            aggregator=preset["aggregator"], reference_outputs=[{"label": "a", "text": "healthy advice"}],
            session_id="s-cls", turn_id="t-cls",
        )
        cls_allowed = checkpoints.before_native("create_release", {"commit": "a" * 40}, session_id="s-cls", turn_id="t-cls")
        checkpoints.close_native(session_id="s-cls", turn_id="t-cls")
        after_close_blk = checkpoints.before_native("create_release", {"commit": "a" * 40}, session_id="s-cls", turn_id="t-cls")
        check("Native default Strategic + Classic override grants confirmed Classic, denies blank session_id, revokes on close",
              status_classic["compat_ok"] is True and doc_classic["ok"] is True and snap_classic["native_compatibility"]["compat_ok"] is True
              and status_def["compat_ok"] is False and doc_def["ok"] is False and snap_def["native_compatibility"]["compat_ok"] is False
              and (unconfirmed_blk or {}).get("action") == "block"
              and (blank_accept or {}).get("action") == "accept" and (blank_blk or {}).get("action") == "block"
              and (cls_accept or {}).get("action") == "accept" and cls_allowed is None
              and (after_close_blk or {}).get("action") == "block",
              f"cls_allowed={cls_allowed}, blank_blk={blank_blk}, after_close={after_close_blk}")

        rejected_intro = 0
        for action_fn in (
            lambda: state.inherit_preset_fields(preset_name, ["advisor_mode"]),
            lambda: state.save_preset(preset_name, {}, reset=True),
            lambda: api_mod.apply_settings_patch({"inherit_fields": ["advisor_mode"]}, preset=preset_name),
            lambda: api_mod.apply_settings_patch({}, preset=preset_name, reset=True),
        ):
            try:
                action_fn()
            except ValueError:
                rejected_intro += 1
        state.save({"language": "vi"})
        remediated = api_mod.apply_settings_patch({"advisor_mode": "classic", "language": "en"})
        rejected_post = 0
        for action_fn in (
            lambda: state.save({"advisor_mode": "strategic"}),
            lambda: state.save_preset(preset_name, {"advisor_mode": "strategic"}),
        ):
            try:
                action_fn()
            except ValueError:
                rejected_post += 1
        check("Native prospective validation blocks Strategic introduction via inherit/reset/save yet allows Classic remediation",
              rejected_intro == 4 and remediated["settings"]["advisor_mode"] == "classic"
              and remediated["native_compatibility"]["compat_ok"] is True and rejected_post == 2,
              f"rejected_intro={rejected_intro}, rejected_post={rejected_post}")
    finally:
        gate.deactivate_native_hooks()
        checkpoints.bind(orig_ctx)
        state.save({**state.DEFAULTS, "enabled": True})
        state.save_preset(preset_name, {}, reset=True)
        gate.install(force=True)


def _check_provider_policies() -> None:
    advisor = {"provider": "local", "model": "advisor"}
    main = {"provider": "9", "model": "route/next[1m]"}
    preset = {"reference_models": [advisor, dict(advisor, model="unused", enabled=False)], "aggregator": main}
    host = {
        "moa": {"presets": {"check": preset}},
        "providers": {
            9: {"models": {"route/older": {}}, "discover_models": True, "base_url": "http://localhost/main"},
            "local": {"models": [{"id": "advisor"}], "base_url": "http://localhost/advisors"},
        },
    }
    cfg = dict(state.DEFAULTS, secondary_reference_model="local:spare", ladder=[0, 0, 0])
    with patch("hermes_cli.runtime_provider.resolve_runtime_provider", return_value={"base_url": "http://localhost/v1"}):
        for lang, phrase in (("en", "saved catalog"), ("vi", "danh mục đã lưu")):
            result = doctor.run_structured(lang=lang, config=cfg, host_config=host, telemetry={})
            warnings = [row["detail"] for row in result["checks"] if row["level"] == "warn"]
            check(f"S8 Doctor reports an unlisted aggregator without disabling the gate ({lang})",
                  result["ok"] and result["has_warnings"] and len(warnings) == 1
                  and phrase in warnings[0] and "9:route/next[1m]" in warnings[0]
                  and "unused" not in warnings[0] and "spare" not in warnings[0])
        host["providers"][9]["models"][main["model"]] = {}
        clean = doctor.run_structured(config=cfg, host_config=host, telemetry={})
        cfg["enable_secondary_fallback"] = True
        backup = doctor.run_structured(config=cfg, host_config=host, telemetry={})
        host["providers"]["local"]["models"] = []
        unknown = doctor.run_structured(config=cfg, host_config=host, telemetry={})
        check("S9 catalog warnings follow active backups and require a populated catalog",
              clean["ok"] and not clean["has_warnings"] and backup["ok"] and backup["has_warnings"]
              and "local:spare" in backup["text"] and unknown["ok"] and not unknown["has_warnings"])

    state.save({"custom_retries": 0, "sync_hermes_retries": False, "ladder": [0, 0, 0]})
    def verdict(turn, attempt):
        return gate.handle_moa_fanout_verdict(
            preset_name="check", turn_id=turn, active_slots=[advisor], aggregator=main, attempt=attempt,
            reference_outputs=[{"label": "local:advisor", "text": "[failed: HTTP 403 Forbidden]", "failed": True}],
        )

    outcomes = [verdict("first", 1), verdict("second", 1), verdict("first", 2), verdict("second", 2)]
    check("S10 native verdicts track a repeated generic 403 independently for each turn",
          [item["action"] for item in outcomes] == ["retry", "retry", "abort", "abort"]
          and "403" in outcomes[-1]["message"] and "exhausted" not in outcomes[-1]["message"])


def _check_compatibility(moa: Any) -> None:
    for label, incompatible in (
        ("missing", lambda self: None),
        ("reordered", lambda messages, self: None),
        ("added mandatory", lambda self, messages, extra: None),
    ):
        with patch.object(moa.MoAChatCompletions, "prepare", incompatible):
            result = gate.install(force=True)
            check(f"S5 re-verification rejects incompatible parameters ({label}) before replacing any methods",
                  not result["installed"] and "moa.prepare" in gate.status()["compat_error"]
                  and moa.MoAChatCompletions.prepare is incompatible)
    check("S6 restoring compatible methods reactivates the verified hooks",
          gate.install(force=True)["installed"] and len(gate.status()["wrapped"]) == gate.status()["total_seams"])
    with patch.object(moa, "call_llm", lambda **kwargs: None):
        info = gate.status()
        check("S7 a missing measurement hook is visible without disabling strict protection",
              info["installed"] and info["monitor_missing"] == ["moa.call_llm"]
              and "moa.call_llm" in doctor.run_structured(status=info)["text"])


def _check_advice_delivery(moa: Any, assembly: Any, api: Any, preset: dict[str, Any]) -> None:
    class ReadyToSend(Exception):
        pass

    def build(agent: Any, rows: list[dict[str, Any]]) -> str:
        with patch.object(api, "build_request_payload", side_effect=ReadyToSend):
            try:
                api.build_api_request(
                    agent, api_messages=rows, _moa_prepared_request=None, tools_for_api=[], system_message="",
                    messages=rows, original_user_message="probe", approx_tokens=5, total_chars=10,
                    retry_count=0, api_call_count=0, api_request_id="request", api_start_time=0,
                    effective_task_id="task", turn_id=agent._current_turn_id,
                )
            except gate.MoaReferenceOutage:
                return "blocked"
            except ReadyToSend:
                return "ready"
        raise AssertionError("unexpected request path")

    agent = SimpleNamespace(provider="custom", _current_turn_id="first")
    rows: list[dict[str, Any]] = [{"role": "user", "content": "probe"}]
    if not _legacy():
        moa_agent = SimpleNamespace(provider="moa", _current_turn_id="first")
        check("D5 a MoA request without prepared advice is blocked", build(moa_agent, rows) == "blocked")
        return
    result = SimpleNamespace(choices=[SimpleNamespace(message={"content": "offline advice"})])
    with patch.object(moa, "_run_references_parallel", return_value=[("advisor", "ok", None)]), patch.object(moa, "call_llm", return_value=result):
        assembly._append_moa_context(agent, rows, preset, "probe")
        check("D4 complete one-shot advice reaches the main request", build(agent, rows) == "ready")
        dropped = [{"role": "user", "content": "probe"}]
        check("D5 replaced context blocks an unadvised request", build(agent, dropped) == "blocked")
        assembly._append_moa_context(agent, dropped, preset, "probe")
        dropped[0]["content"] = dropped[0]["content"].replace("offline advice", "altered advice")
        check("D6 same-length substitution invalidates the one-shot result", build(agent, dropped) == "blocked")
        parts = [{"role": "user", "content": [{"type": "text", "text": "probe"}]}]
        assembly._append_moa_context(agent, parts, preset, "probe")
        check("D7 multipart advice survives a retry", build(agent, parts) == build(agent, parts) == "ready")
        state.save({"min_healthy_references": 2})
        check("D8 stricter quorum invalidates pending one-shot advice", build(agent, parts) == "blocked")
        state.save({"min_healthy_references": 0})
        assembly._append_moa_context(agent, rows, dict(preset, reference_models=[]), "probe")
        agent._current_turn_id = "second"
        check("D9 cancelled one-shot state expires at the next turn", build(agent, rows) == "ready")


def _check_worker_limits() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    from agent import auxiliary_client

    from true_moa import attempts

    first = {"provider": "lab", "model": "first"}
    second = {"provider": "lab", "model": "second"}
    aggregator = {"provider": "lab", "model": "main"}
    config = state.load()

    @attempts.wrap_call
    def timeout_used(**kwargs: Any) -> float:
        return kwargs["timeout"]

    @attempts.wrap_reference
    def measure(slot: dict[str, Any], timeout: float | None) -> float:
        return timeout_used(task="moa_reference", timeout=timeout)

    with patch.object(auxiliary_client, "_get_auxiliary_task_config", return_value={"timeout": 2}):
        with attempts.capture(aggregator, config, time.monotonic() + 60, {}):
            check("D10 longer advisor budget preserves the Hermes timeout", measure(first, None) == 2)
            check("D11 preset timeout still takes precedence", measure(first, 1.5) == 1.5)
        with attempts.capture(aggregator, config, time.monotonic() + 1, {}):
            check("D12 a shorter budget caps the per-call timeout", 0 < measure(first, None) <= 1)

    barrier = threading.Barrier(2)

    @attempts.wrap_reference
    def choose(slot: dict[str, Any], together: bool = False) -> bool:
        if together:
            barrier.wait(timeout=5)
        result = auxiliary_client._try_configured_fallback_chain("moa_reference", "fixture", reason="request timed out")
        return result[0] is not None

    chain = {"fallback_chain": [{"provider": "lab", "model": "backup"}]}
    with patch.object(auxiliary_client, "_get_auxiliary_task_config", return_value=chain), patch.object(
        auxiliary_client, "resolve_provider_client", return_value=(SimpleNamespace(), "second"),
    ) as resolver:
        with attempts.capture(aggregator, config, None, {"first": first, "second": second}):
            check("D13 a slot cannot claim another advisor as its backup", not choose(first))
            resolver.return_value = SimpleNamespace(), "backup"
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [pool.submit(copy_context().run, choose, slot, True) for slot in (first, second)]
                votes = [job.result(timeout=10) for job in jobs]
            check("D14 a shared backup can fill only one concurrent slot", sum(votes) == 1)
        with attempts.capture(aggregator, config, None, {"first": first, "second": second}):
            check("D15 a new fan-out can reuse the previous backup", choose(first))


def _check_profiles(directory: Path, moa: Any, source_config: Path) -> None:
    from hermes_cli.plugins import PluginManager
    from hermes_cli.plugins_loader import _plugin_home_scope
    from hermes_cli.plugins_manifest import PluginManifest

    for first in (0, 1):
        managers = []
        try:
            for idx in (0, 1):
                folder = directory / f"profile-{first}-{idx}"
                folder.mkdir()
                cfg = json.loads(source_config.read_text(encoding="utf-8"))
                cfg["plugins"] = {"enabled": ["true-moa"], "entries": {"true-moa": {"settings": dict(state.DEFAULTS, custom_retries=1)}}}
                (folder / "config.yaml").write_text(json.dumps(cfg), encoding="utf-8")
                with _plugin_home_scope(folder):
                    manager = PluginManager(scope_key=str(folder))
                    managers.append(manager)
                    manager._load_plugin(PluginManifest(name="true-moa", version=gate.PLUGIN_VERSION, source="user", path=str(PLUGIN_DIR)))
                    loaded = manager._plugins["true-moa"]
                    active = sys.modules[loaded.module.__name__ + ".true_moa.gate"]
                    check(f"P8 profile {first}-{idx} shares verified runtime", loaded.enabled and active.status()["installed"])
            managers[first].unload("true-moa")
            with _plugin_home_scope(managers[1 - first].home_path):
                with patch.object(moa, "_run_references_parallel", return_value=[("advisor", "[failed: HTTP 503]", None)]):
                    client = moa.MoAChatCompletions("offline")
                    prepared = client.prepare([{"role": "user", "content": "probe"}])
                    check(f"P9 remaining profile blocks after unloading profile {first}", bool(prepared.get("_true_moa_outage")))
        finally:
            for manager in managers:
                manager.unload()
        check(f"P10 last unload restores original methods order={first}",
              not hasattr(moa.MoAChatCompletions.prepare, "__true_moa_original__"))


def _failed_advisors(models, *args, **kwargs):
    return [(f"{m['provider']}:{m['model']}", "[failed: all down]", None) for m in models]


def _load_dashboard() -> Any:
    path = PLUGIN_DIR / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("_true_moa_selftest_api", path)
    if not spec or not spec.loader:
        raise ImportError("Cannot load the dashboard API")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_scenario(moa_loop: Any, case: Any, args: tuple[Any, ...]) -> None:
    state.bind_context(_DummyCtx(dict(state.DEFAULTS)))
    state.save({"ladder": [0.2, 0.2]})
    optimize.reset_trackers()
    try:
        with patch.object(moa_loop, "_run_references_parallel", moa_loop._run_references_parallel):
            case(*args)
    except Exception as exc:
        check(case.__name__, False, f"{type(exc).__name__}: {exc}")
    finally:
        state.bind_context(None)
        gate.install(force=True)


def _check_manifest(hermes_cfg: Any) -> None:
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    schema = manifest.get("config_schema") or {}
    expected_fields = {
        "advisor_mode", "advisor_budget", "simulate_advisor", "review_decisions", "review_before_release", "review_after_release",
        "preset_overrides",
        "language", "enabled", "block_aggregator_fallback", "max_wait_budget_s", "ladder", "max_elapsed_s", "cooldown_s",
        "sync_hermes_retries", "custom_retries", "enable_secondary_fallback",
        "secondary_reference_model", "fallback_trigger_attempts", "min_healthy_references",
        "adaptive_fanout", "adaptive_max_interval", "adaptive_cache_keepalive_s",
        "chunked_context_trim", "concise_advisory", "guard_empty_responses", "fallback_sticky_s",
    }
    check("J1 manifest version matches gate PLUGIN_VERSION",
          manifest.get("version") == gate.PLUGIN_VERSION,
          f"{manifest.get('version')} vs {gate.PLUGIN_VERSION}")
    check("J2 Settings schema exposes all gate and recovery fields",
          set(schema) == expected_fields and schema.get("language", {}).get("choices") == ["en", "vi"],
          str(sorted(schema)))
    check("J3 gate, fallback, sync and optimization settings are boolean toggles",
          all(schema.get(key, {}).get("type") == "boolean"
              for key in ("enabled", "block_aggregator_fallback", "sync_hermes_retries",
                          "enable_secondary_fallback", "adaptive_fanout", "chunked_context_trim",
                          "concise_advisory", "guard_empty_responses")))
    check("J4 retry ladder schema preserves six total attempts default",
          schema.get("ladder", {}).get("type") == "list"
          and schema.get("ladder", {}).get("default") == [15, 30, 60, 60, 60])
    check("J4b custom retries schema is non-negative number defaulting to 0",
          schema.get("custom_retries", {}).get("type") == "number"
          and schema.get("custom_retries", {}).get("default") == 0)
    check("J4c effective_ladder respects custom attempts",
          len(state.effective_ladder({"custom_retries": 5})) == 4
          and state.effective_ladder({"custom_retries": 5}) == [10.0, 15.0, 20.0, 30.0])
    host_attempts = int(hermes_cfg.load_config()["agent"]["api_max_retries"])
    check("J4d effective_ladder respects sync_hermes_retries",
          len(state.effective_ladder({"sync_hermes_retries": True})) + 1 == min(25, max(1, host_attempts)))
    check("J4e secondary fallback schema is defined with valid defaults",
          schema.get("secondary_reference_model", {}).get("type") == "string"
          and schema.get("fallback_trigger_attempts", {}).get("default") == 2)
    budget = schema.get("max_wait_budget_s", {})
    budget_description = str(budget.get("description", "")).lower()
    budget_label = str(budget.get("label", "")).lower()
    check("J5 retry sleep budget defaults to uncapped sleep-only semantics",
          budget.get("type") == "number" and budget.get("default") == 0
          and "0" in budget_description and "in-flight" in budget_description
          and "sleep" in budget_label and "rto" not in budget_label)


def _check_outage_and_recovery(moa_loop: Any, preset_name: str, aux_client: Any, first_slot_model: str, original_state: dict[str, Any]) -> None:
    orig_run_references_parallel = moa_loop._run_references_parallel
    calls = {"n": 0}

    def _boom(**_kwargs):
        calls["n"] += 1
        raise ConnectionError("controlled reference outage")

    with patch.object(moa_loop, "call_llm", _boom):
        _exercise_outage(moa_loop, preset_name, aux_client, first_slot_model, original_state, calls, orig_run_references_parallel)
    state.bind_context(_DummyCtx({**state.DEFAULTS, "enabled": True, "custom_retries": 1, "block_aggregator_fallback": True}))
    try:
        before_auto = report.summary()["counters"]["aggregator_fallback_blocked"]
        openrouter_preset = {
            "aggregator": {"provider": "anthropic", "model": "claude-sonnet-4-6"},
            "reference_models": [{"provider": "openrouter", "model": "google/gemini-2.5-flash", "enabled": True}],
            "enabled": True,
        }
        fake_host = {
            "moa": {"default_preset": preset_name, "presets": {preset_name: openrouter_preset}},
            "providers": {"openrouter": {"enabled": False}},
        }
        spy_hits = {"n": 0}
        sentinel = object()

        def _spy_route(*_args: Any, **_kwargs: Any) -> Any:
            spy_hits["n"] += 1
            return sentinel, "claude-sonnet-4-6", "anthropic"

        from hermes_cli import runtime_provider as rp

        real_resolve = rp.resolve_runtime_provider

        def _resolve_disabled(requested: str = "", **kw: Any) -> Any:
            if str(requested).strip().lower() == "openrouter":
                raise RuntimeError("provider 'openrouter' is disabled in config")
            return real_resolve(requested=requested, **kw)

        with patch.object(moa_loop, "_run_references_parallel", orig_run_references_parallel), \
                patch.object(moa_loop, "_resolve_preset_cached", return_value=(openrouter_preset, openrouter_preset)), \
                patch.object(gate.routes, "host_config", return_value=fake_host), \
                patch.object(rp, "resolve_runtime_provider", _resolve_disabled), \
                patch.dict(aux_client._client_cache, {}, clear=True), \
                patch.object(aux_client, "_try_openrouter", return_value=(None, None)), \
                patch.object(aux_client, "_try_main_provider_route", _spy_route), \
                patch.object(aux_client, "_try_discovery_chain", _spy_route):
            route_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
            blocked_prep = route_client.prepare([{"role": "user", "content": "probe auto route"}])
            after_blocked = report.summary()["counters"]["aggregator_fallback_blocked"]
            other_route = aux_client._resolve_auto_route(None, task="compression")
        outage = (blocked_prep.get("_true_moa_outage") or {}) if isinstance(blocked_prep, dict) else {}
        check("F3 unavailable openrouter/custom advisor fails closed without auto-routing to main/discovery",
              "openrouter:google/gemini-2.5-flash" in (outage.get("labels") or ())
              and int(outage.get("attempts") or 0) >= 1 and spy_hits["n"] == 1
              and other_route == (sentinel, "claude-sonnet-4-6", "anthropic")
              and after_blocked > before_auto and not getattr(route_client, "_ref_cache_outputs", None),
              f"outage={outage!r} spy_hits={spy_hits['n']} blocked_delta={after_blocked - before_auto}")
        warm_ctx = _DummyCtx({**state.DEFAULTS, "enabled": False, "custom_retries": 1, "block_aggregator_fallback": False})
        state.bind_context(warm_ctx)
        warm_sentinel = SimpleNamespace()

        def _warm_spy_route(*_args: Any, **_kwargs: Any) -> Any:
            return warm_sentinel, "claude-sonnet-4-6", "anthropic"

        with patch.object(moa_loop, "_run_references_parallel", orig_run_references_parallel), \
                patch.object(moa_loop, "_resolve_preset_cached", return_value=(openrouter_preset, openrouter_preset)), \
                patch.object(gate.routes, "host_config", return_value=fake_host), \
                patch.object(rp, "resolve_runtime_provider", _resolve_disabled), \
                patch.dict(aux_client._client_cache, {}, clear=True), \
                patch.object(aux_client, "_try_openrouter", return_value=(None, None)), \
                patch.object(aux_client, "_try_main_provider_route", _warm_spy_route), \
                patch.object(aux_client, "_try_discovery_chain", _warm_spy_route):
            cold_auto = aux_client._get_cached_client("auto", task="moa_reference")
            cache_warmed = len(aux_client._client_cache)
            warm_ctx.set_config("enabled", True)
            blocked_warm = aux_client._get_cached_client("auto", task="moa_reference")
            warm_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
            warm_prep = warm_client.prepare([{"role": "user", "content": "probe warm auto cache"}])
            other_warm = aux_client._get_cached_client("auto", task="compression")
        warm_outage = (warm_prep.get("_true_moa_outage") or {}) if isinstance(warm_prep, dict) else {}
        check("F3b cached auto client is blocked for moa_reference after enabling mid-process",
              cold_auto == (warm_sentinel, "claude-sonnet-4-6") and cache_warmed >= 1
              and blocked_warm == (None, None)
              and "openrouter:google/gemini-2.5-flash" in (warm_outage.get("labels") or ())
              and int(warm_outage.get("attempts") or 0) >= 1 and not getattr(warm_client, "_ref_cache_outputs", None)
              and other_warm == (warm_sentinel, "claude-sonnet-4-6"),
              f"cold={cold_auto!r} warmed={cache_warmed} blocked={blocked_warm!r} outage={warm_outage!r}")
    finally:
        state.bind_context(None)


def _exercise_outage(
    moa_loop: Any, preset_name: str, aux_client: Any, first_slot_model: str,
    original_state: dict[str, Any], calls: dict[str, int], orig_run_references_parallel: Any,
) -> None:
    client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    messages = [{"role": "user", "content": "recovery probe"}]

    started = time.monotonic()
    prepared = client.prepare(messages)
    elapsed = time.monotonic() - started
    flag = prepared.get("_true_moa_outage") if isinstance(prepared, dict) else None

    check("B1 outage carried out of the fan-out", bool(flag), str(flag))
    check("B2 ladder retried before halting", calls["n"] == 3, f"{calls['n']} reference call(s)")
    check("B3 ladder waited between attempts", elapsed >= 0.35, f"{elapsed:.2f}s elapsed")
    named = " ".join(flag.get("labels") or ()) if flag else ""
    check("C1 outage names the failed slot",
          bool(named) and (not first_slot_model or first_slot_model.split("/")[-1] in named),
          str(flag.get("labels") if flag else None))

    # create() raises inside the retry loop so Hermes finalises the turn cleanly.
    halt = None
    try:
        client.create(**{"_moa_prepared_request": prepared, "messages": messages})
    except gate.MoaReferenceOutage as exc:
        halt = exc
    check("C2 aggregator call refused on outage", halt is not None,
          str(halt) if halt else "create() proceeded to the aggregator")
    check("C3 outage message explains True MoA retry ladder",
          halt is not None and "True MoA ladder=" in str(halt),
          str(halt) if halt else "no outage raised")
    cached = getattr(client, "_ref_cache_outputs", None)
    check("D1 failed advisory never cached", not cached, repr(cached)[:80])
    check("D2 cache key cleared", getattr(client, "_ref_cache_key", None) is None)
    check("D3 failure cache protection is unconditional",
          not getattr(client, "_ref_cache_outputs", None),
          "unconditional failure-cache purge held")

    # Next user turn must get a fresh ladder, never inherit a prior failure latch.
    before = calls["n"]
    started = time.monotonic()
    next_turn = client.prepare(messages)
    next_elapsed = time.monotonic() - started
    next_flag = next_turn.get("_true_moa_outage") if isinstance(next_turn, dict) else None
    check("E1 next turn gets a fresh recovery ladder",
          bool(next_flag) and calls["n"] - before == 3 and next_elapsed >= 0.35,
          f"{calls['n'] - before} calls, {next_elapsed:.2f}s")

    # A healthy turn on the SAME facade clears the previous turn's outage flag.
    moa_loop._run_references_parallel = lambda *a, **k: [("probe/reference", "advisor ok", None)]
    recovered = client.prepare(messages)
    check("E2 next healthy turn clears stale outage state",
          isinstance(recovered, dict) and not recovered.get("_true_moa_outage"))

    before_blocked = report.summary()["counters"]["aggregator_fallback_blocked"]
    passthrough_hits = {"n": 0}
    orig_read_main_provider = aux_client._read_main_provider

    def _spy_main_provider() -> Any:
        passthrough_hits["n"] += 1
        return orig_read_main_provider()

    with patch.object(aux_client, "_read_main_provider", _spy_main_provider):
        blocked = aux_client._try_main_agent_model_fallback("beat", task="moa_reference", reason="rate_limit")
        after_f1_hits = passthrough_hits["n"]
        after_f1_blocked = report.summary()["counters"]["aggregator_fallback_blocked"]
        check("F1 moa_reference fallback refused",
              blocked == (None, None, "") and after_f1_hits == 0 and after_f1_blocked == before_blocked + 1,
              f"blocked={blocked!r}, hits={after_f1_hits}, delta={after_f1_blocked - before_blocked}")
        passthrough = aux_client._try_main_agent_model_fallback("beat", task="titling", reason="rate_limit")
        after_f2_hits = passthrough_hits["n"]
        after_f2_blocked = report.summary()["counters"]["aggregator_fallback_blocked"]
        check("F2 unrelated auxiliary fallback untouched",
              isinstance(passthrough, tuple) and len(passthrough) == 3
              and after_f2_hits == 1 and after_f2_blocked == after_f1_blocked,
              f"passthrough={passthrough!r}, hits={after_f2_hits}, delta={after_f2_blocked - after_f1_blocked}")

    healthy = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    prepared = healthy.prepare(messages)
    check("G1 healthy fan-out returns an aggregator request",
          isinstance(prepared, dict) and bool(prepared.get("messages")))
    check("G2 healthy fan-out is cached for the next iteration",
          bool(getattr(healthy, "_ref_cache_outputs", None)))

    moa_loop._run_references_parallel = orig_run_references_parallel
    state.save({"enabled": True, "ladder": [1.0, 1.0, 1.0], "max_wait_budget_s": 0.25})
    calls["n"] = 0
    budget_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    budget_prepared = budget_client.prepare(messages)
    budget_flag = budget_prepared.get("_true_moa_outage") if isinstance(budget_prepared, dict) else None
    check("H0 max_wait_budget_s stops ladder early when budget exhausted",
          bool(budget_flag) and budget_flag.get("budget_capped") is True and calls["n"] < 4,
          str(budget_flag))

    seed_ctx = _DummyCtx({"enabled": original_state["enabled"]})
    state.bind_context(seed_ctx)
    seeded_value = state.load()
    check("H1 first bind seeds existing state into Settings > Plugins",
          seed_ctx.store.get("enabled") is seeded_value["enabled"] and set(seed_ctx.store) == set(state.DEFAULTS),
          str(seed_ctx.store))
    state.bind_context(None)

    dummy_ctx = _DummyCtx()
    dummy_ctx.store["enabled"] = False
    state.bind_context(dummy_ctx)
    settings_readback = state.load()
    check("H2 Settings > Plugins wins over stale state.json",
          settings_readback["enabled"] is False,
          f"ctx={dummy_ctx.store!r}, resolved={settings_readback!r}")
    dummy_ctx.store["enabled"] = True
    check("H2b UI changes are visible to the gate without a reload", state.enabled())
    state.save({"enabled": False, "max_wait_budget_s": 0.0})
    check("H3 state.save mirrors changes to Settings > Plugins config",
          dummy_ctx.store.get("enabled") is False, str(dummy_ctx.store))

    calls["n"] = 0
    stock = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    stock_prepared = None
    try:
        stock_prepared = stock.prepare(messages)
        stock_raised = False
    except gate.MoaReferenceOutage:
        stock_raised = True
    stock_flag = stock_prepared.get("_true_moa_outage") if isinstance(stock_prepared, dict) else None
    check("H4 disarmed gate is fail-open again",
          not stock_raised and calls["n"] >= 1 and not stock_flag,
          f"raised={stock_raised}, calls={calls['n']}, outage={stock_flag!r}")
    state.bind_context(None)


def _check_backup_cascade(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    refs = [s for s in preset["reference_models"] if s.get("enabled", True)]
    fb_calls = []

    def _mock_run_refs(models, *args, **kwargs):
        called_labels = [moa_loop._slot_label(m) for m in models]
        fb_calls.append(called_labels)
        res = []
        for m in models:
            lbl = moa_loop._slot_label(m)
            if "fallback-target" in lbl:
                res.append((lbl, "secondary reference guidance ok", None))
            else:
                res.append((lbl, "[failed: primary down]", None))
        return res

    moa_loop._run_references_parallel = _mock_run_refs
    state.save({
        "enabled": True,
        "enable_secondary_fallback": True,
        "secondary_reference_model": "apo:fallback-target",
        "fallback_trigger_attempts": 2,
        "ladder": [0.1, 0.1, 0.1],
    })
    fb_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    fb_prep = fb_client.prepare(messages)
    k1_condition = (
        len(fb_calls) == 3
        and not any("fallback-target" in lbl for lbl in fb_calls[0])
        and not any("fallback-target" in lbl for lbl in fb_calls[1])
        and any("fallback-target" in lbl for lbl in fb_calls[2])
    )
    check("K1 secondary fallback activates on threshold",
          k1_condition,
          f"{len(fb_calls)} call batch(es): {fb_calls}")
    switched_count = report.summary()["counters"].get("reference_fallback_switched", 0)
    check("K2 secondary fallback delivers guidance without outage",
          isinstance(fb_prep, dict) and not fb_prep.get("_true_moa_outage")
          and "secondary reference guidance ok" in str(fb_prep.get("guidance", ""))
          and switched_count >= 1,
          f"switched={switched_count}, guidance={fb_prep.get('guidance', '')}")

    cached = fb_client.prepare(messages)
    check("K2b recovered backup advice survives an identical retry", len(fb_calls) == 3 and cached["guidance"] == fb_prep["guidance"])
    optimize.reset_trackers()
    moa_loop._run_references_parallel = _failed_advisors
    dual_prep = fb_client.prepare([{"role": "user", "content": "dual outage probe"}])
    dual_outage = dual_prep.get("_true_moa_outage") if isinstance(dual_prep, dict) else None
    check("K3 dual outage halts turn with fail-closed",
          bool(dual_outage) and dual_outage.get("fallback_activated") is True,
          str(dual_outage))

    agg_prov = str(preset.get("aggregator", {}).get("provider") or "")
    agg_mod = str(preset.get("aggregator", {}).get("model") or "")
    prim_prov = str(refs[0].get("provider") or "")
    prim_mod = str(refs[0].get("model") or "")
    state.save({
        "enabled": True,
        "enable_secondary_fallback": True,
        "secondary_reference_model": f"{agg_prov}:{agg_mod}",
        "fallback_trigger_attempts": 1,
        "ladder": [0.1],
    })
    loophole_prep = fb_client.prepare(messages)
    loophole_outage = loophole_prep.get("_true_moa_outage") if isinstance(loophole_prep, dict) else None
    state.save({
        "enabled": True,
        "enable_secondary_fallback": True,
        "secondary_reference_model": f"{prim_prov}:{prim_mod}",
        "fallback_trigger_attempts": 1,
        "ladder": [0.1],
    })
    same_prim_prep = fb_client.prepare(messages)
    same_prim_outage = same_prim_prep.get("_true_moa_outage") if isinstance(same_prim_prep, dict) else None
    check("K4 aggregator as secondary is rejected",
          bool(loophole_outage) and not loophole_outage.get("fallback_activated")
          and bool(same_prim_outage) and not same_prim_outage.get("fallback_activated"),
          f"agg={loophole_outage}, same_prim={same_prim_outage}")

    switches_before_k5 = report.summary()["counters"].get("reference_fallback_switched", 0)
    state.save({
        "enabled": True,
        "enable_secondary_fallback": True,
        "secondary_reference_model": "apo:fallback-target",
        "fallback_trigger_attempts": 2,
        "ladder": [0.05],
    })
    short_prep = fb_client.prepare(messages)
    short_outage = short_prep.get("_true_moa_outage") if isinstance(short_prep, dict) else None
    switches_after_k5 = report.summary()["counters"].get("reference_fallback_switched", 0)
    check("K5 exhausted ladder at trigger threshold does not log false switch",
          bool(short_outage) and short_outage.get("fallback_activated") is False
          and switches_after_k5 == switches_before_k5,
          f"outage={short_outage}, delta_switches={switches_after_k5 - switches_before_k5}")

    def _mock_chain_refs(models, *args, **kwargs):
        out = []
        for m in models:
            lbl = moa_loop._slot_label(m)
            if "sec-two" in lbl:
                out.append((lbl, "second secondary rescued turn", None))
            else:
                out.append((lbl, f"[failed: {lbl} down]", None))
        return out

    moa_loop._run_references_parallel = _mock_chain_refs
    state.save({
        "enabled": True,
        "enable_secondary_fallback": True,
        "secondary_reference_model": "apo:sec-one, apo:sec-two",
        "fallback_trigger_attempts": 1,
        "ladder": [0.05, 0.05, 0.05],
    })
    chain_prep = fb_client.prepare(messages)
    check("K6 comma-separated secondary chain cascades to healthy backup",
          isinstance(chain_prep, dict) and not chain_prep.get("_true_moa_outage")
          and "second secondary rescued turn" in str(chain_prep.get("guidance", "")),
          str(chain_prep.get("guidance", ""))[:120] if isinstance(chain_prep, dict) else str(chain_prep))


def _check_interrupted_retry(moa: Any, name: str, preset: dict[str, Any]) -> None:
    from concurrent.futures import Future

    state.save({"enabled": True, "custom_retries": 0, "ladder": [0], "enable_secondary_fallback": True,
                "secondary_reference_model": "apo:delta", "fallback_trigger_attempts": 1})
    slots = [{"provider": "apo", "model": model, "enabled": True} for model in ("alpha", "beta")]
    client = moa.MoAChatCompletions(name)
    pending: Future = Future()
    assert pending.set_running_or_notify_cancel()
    account = moa._RefAccounting(moa.CanonicalUsage(input_tokens=45, output_tokens=3), cost_usd=0.02, cost_status="actual")
    batches = []

    def dispatch(models, *args, **kwargs):
        batches.append([slot["model"] for slot in models])
        if len(batches) == 1:
            return [(moa._slot_label(models[0]), "first vote", account), (moa._slot_label(models[1]), "[failed: HTTP 503]", None)]
        results = [None]
        moa._settle_interrupted({pending: 0}, results, models, kwargs["late_accounting_sink"])
        return results

    before = report.summary()
    with patch.object(moa, "_run_references_parallel", dispatch):
        try:
            client._run_fanout(preset, [{"role": "user", "content": "Retry a single advisor"}], slots, preset["aggregator"], None, ("retry",))
        except InterruptedError:
            pending.set_result(("apo:delta", "late vote", account))
        else:
            raise AssertionError("Interrupted backup returned a usable response")
    usage, cost = client.consume_reference_usage()
    after = report.summary()
    total, prior = (row["reference_telemetry"] for row in (after, before))
    last = after["turns"][0]["calls"][-1]
    check("Classic late usage reaches Hermes and the profile once per dispatched call",
          (usage.input_tokens, usage.output_tokens, cost) == (90, 6, 0.04)
          and total["calls"] - prior["calls"] == 3 and total["total_input_tokens"] - prior["total_input_tokens"] == 90
          and total["priced_calls"] - prior["priced_calls"] == 2)
    check("An interrupted backup keeps the original slot and attempt",
          batches == [["alpha", "beta"], ["delta"]] and (last["slot_index"], last["attempt"], last["outcome"]) == (1, 2, "late")
          and last["backup"] and total["backup_calls"] - prior["backup_calls"] == 1
          and after["counters"]["reference_retry"] - before["counters"]["reference_retry"] == 1)


def _check_selective_retry(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    slot_hits: dict[str, int] = {}

    def _mock_selective(models, *args, **kwargs):
        out = []
        for m in models:
            lbl = moa_loop._slot_label(m)
            slot_hits[lbl] = slot_hits.get(lbl, 0) + 1
            if "slot-good" in lbl:
                out.append((lbl, "good advisor output", None))
            elif slot_hits[lbl] == 1:
                out.append((lbl, "[failed: transient 429]", None))
            else:
                out.append((lbl, "recovered flaky output", None))
        return out

    moa_loop._run_references_parallel = _mock_selective
    state.save({
        "enabled": True,
        "enable_secondary_fallback": False,
        "ladder": [0.05, 0.05],
    })
    two_slots = [
        {"provider": "apo", "model": "slot-good", "enabled": True},
        {"provider": "apo", "model": "slot-flaky", "enabled": True},
    ]
    sel_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    sel_outputs = sel_client._run_fanout(preset, messages, two_slots, preset.get("aggregator") or {}, None, ("sel", 1))
    good_calls = sum(v for k, v in slot_hits.items() if "slot-good" in k)
    flaky_calls = sum(v for k, v in slot_hits.items() if "slot-flaky" in k)
    sel_texts = " | ".join(t for _l, t, _a in sel_outputs)
    check("L1 selective retry preserves healthy advisor without re-calling it",
          good_calls == 1 and flaky_calls == 2
          and "good advisor output" in sel_texts and "recovered flaky output" in sel_texts,
          f"hits={slot_hits}, texts={sel_texts}")

    class _InterruptOnRetrySleep:
        def __init__(self) -> None:
            self.batch_done_at: float | None = None

        @property
        def _interrupt_requested(self) -> bool:
            return self.batch_done_at is not None and (time.monotonic() - self.batch_done_at) >= 0.05

    fake_agent = _InterruptOnRetrySleep()

    def _fail_and_arm_interrupt(slots, *a, **kw):
        res = _failed_advisors(slots, *a, **kw)
        if fake_agent.batch_done_at is None:
            fake_agent.batch_done_at = time.monotonic()
        return res

    moa_loop._run_references_parallel = _fail_and_arm_interrupt
    state.save({"enabled": True, "ladder": [5.0, 5.0], "max_wait_budget_s": 0.0})
    int_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=fake_agent)
    int_started = time.monotonic()
    int_prep = int_client.prepare(messages)
    int_elapsed = time.monotonic() - int_started
    int_raised = False
    try:
        int_client.create(**{"_moa_prepared_request": int_prep, "messages": messages})
    except InterruptedError:
        int_raised = True
    except gate.MoaReferenceOutage:
        int_raised = False
    check("L2 user interrupt wakes retry sleep promptly and raises InterruptedError",
          0.05 <= int_elapsed < 1.5 and int_raised and not getattr(int_client, "_ref_cache_outputs", None),
          f"elapsed={int_elapsed:.2f}s, raised={int_raised}")


def _check_one_shot_outages(moa_loop: Any, turn_assembly: Any, turn_api_req: Any, conv_loop: Any) -> None:
    moa_loop._run_references_parallel = _failed_advisors
    state.save({"enabled": True, "ladder": [0.05], "enable_secondary_fallback": False})
    oneshot_agent = SimpleNamespace(
        _interrupt_requested=False,
        provider="custom",
        model="agg-main",
        base_url="http://127.0.0.1:9999/v1",
        api_mode="chat_completions",
        tools=[],
        max_tokens=1024,
        session_id="selftest-oneshot",
        platform="cli",
        _empty_content_retries=0,
        _reset_stream_delivery_tracking=lambda: None,
        _reapply_reasoning_echo_for_provider=lambda _m: None,
        _build_api_kwargs=lambda m, **kw: {"messages": m},
        _is_openrouter_url=lambda: False,
        _api_request_payload_for_hook=lambda kw: kw,
    )
    oneshot_msgs = [{"role": "user", "content": "oneshot probe"}]
    oneshot_cfg = {
        "reference_models": [{"provider": "apo", "model": "oneshot-ref", "enabled": True}],
        "aggregator": {"provider": "apo", "model": "oneshot-agg"},
    }
    if _legacy():
        turn_assembly._append_moa_context(oneshot_agent, oneshot_msgs, oneshot_cfg, "oneshot probe")
    else:
        oneshot_agent.provider = "moa"
    oneshot_halted = False
    try:
        turn_api_req.build_api_request(
            oneshot_agent, api_messages=oneshot_msgs, _moa_prepared_request=None,
            tools_for_api=[], system_message="", messages=oneshot_msgs,
            original_user_message="oneshot probe", approx_tokens=10, total_chars=40,
            retry_count=0, api_call_count=0, api_request_id="req-1",
            api_start_time=time.time(), effective_task_id="t-1", turn_id="turn-1",
        )
    except gate.MoaReferenceOutage:
        oneshot_halted = True
    check("L3 one-shot /moa path halts fail-closed before main API call",
          oneshot_halted and "Proceeding without aggregated guidance" not in oneshot_msgs[0]["content"],
          f"halted={oneshot_halted}, msg={oneshot_msgs[0]['content']!r}")

    reinstalled = gate.install(force=True)
    aliases_synced = getattr(conv_loop.build_api_request, "__true_moa_original__", None) is not None
    loop_init_kwargs: dict[str, Any] = {
        f.name: None
        for f in dataclasses.fields(conv_loop._LoopState)
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    }
    loop_init_kwargs.update({
        "api_messages": oneshot_msgs,
        "_moa_prepared_request": None,
        "tools_for_api": [],
        "system_message": "",
        "messages": oneshot_msgs,
        "original_user_message": "oneshot probe",
        "approx_tokens": 10,
        "total_chars": 40,
        "retry_count": 0,
        "api_call_count": 0,
        "api_request_id": "req-1",
        "api_start_time": time.time(),
        "effective_task_id": "t-1",
        "turn_id": "turn-1",
    })
    loop_state = conv_loop._LoopState(**loop_init_kwargs)
    if _legacy():
        turn_assembly._append_moa_context(oneshot_agent, oneshot_msgs, oneshot_cfg, "oneshot probe")
    phase_outage = False
    try:
        conv_loop._run_phase(conv_loop.build_api_request, oneshot_agent, loop_state)
    except gate.MoaReferenceOutage:
        phase_outage = True
    phase_params = conv_loop._PHASE_PARAMS.get(conv_loop.build_api_request, ())
    expected_phase_params = tuple(
        p for p in inspect.signature(conv_loop.build_api_request.__true_moa_original__).parameters if p != "agent"
    )
    check("L3b conversation_loop._run_phase preserves exact build_api_request signature and post-import alias sync",
          bool(reinstalled.get("ok")) and aliases_synced and phase_outage and "kwargs" not in phase_params and set(phase_params) == set(expected_phase_params),
          f"synced={aliases_synced}, outage={phase_outage}, params={phase_params}")


def _check_commands_and_quorum(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    cli_parser = argparse.ArgumentParser(prog="hermes true-moa")
    cli.setup_parser(cli_parser)
    rc_lad = cli.handle(cli_parser.parse_args(["ladder", "12,24,48"]))
    slash_fb_out = slash.handle("fallback 2 bdd:gemini-3.8-flash,beat:deepseek-v4.1-flash-free")
    loaded_after_cmd = state.load()
    check("L4 CLI ladder and slash fallback commands persist validated settings",
          rc_lad == 0 and loaded_after_cmd["ladder"] == [12.0, 24.0, 48.0]
          and loaded_after_cmd["enable_secondary_fallback"] is True
          and "bdd:gemini-3.8-flash" in loaded_after_cmd["secondary_reference_model"]
          and "fallback" in slash_fb_out.lower(),
          f"rc={rc_lad}, state={loaded_after_cmd}")

    touches: list[str] = []
    live_agent = SimpleNamespace(_interrupt_requested=False, _touch_activity=lambda desc: touches.append(str(desc)))
    moa_loop._run_references_parallel = _failed_advisors
    state.save({"enabled": True, "ladder": [0.15], "enable_secondary_fallback": False, "min_healthy_references": 0})
    live_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=live_agent)
    _ = live_client.prepare(messages)
    check("N1 retry sleep stamps agent._touch_activity for turn-liveness watchdog",
          len(touches) >= 1 and any("retry" in t.lower() or "true-moa" in t.lower() for t in touches),
          f"touches={touches}")

    ui_events: list[tuple[str, dict]] = []
    flaky_ui_attempts = {"n": 0}

    def _flaky_for_ui(slots, *a, **kw):
        flaky_ui_attempts["n"] += 1
        out = []
        for s in slots:
            lbl = f"{s.get('provider')}:{s.get('model')}"
            txt = "[failed: HTTP 503 overloaded]" if flaky_ui_attempts["n"] == 1 else "verified clean answer"
            out.append((lbl, txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
        return out

    moa_loop._run_references_parallel = _flaky_for_ui
    state.save({"enabled": True, "ladder": [0.05], "enable_secondary_fallback": False})
    ui_client = moa_loop.MoAChatCompletions(
        preset_name, reference_callback=lambda ev, **kw: ui_events.append((ev, kw)), agent=None,
    )
    _ = ui_client._run_fanout(
        preset, messages, [{"provider": "apo", "model": "ui-slot", "enabled": True}],
        preset.get("aggregator") or {}, None, ("ui", 1),
    )
    ref_events = [kw for ev, kw in ui_events if ev == "moa.reference"]
    agg_events = [kw for ev, kw in ui_events if ev == "moa.aggregating"]
    check("N2 UI callback suppresses failed intermediate cards and emits final clean output once",
          len(ref_events) == 1 and "[failed:" not in str(ref_events[0].get("text", "")) and len(agg_events) == 1,
          f"ref_events={len(ref_events)}, agg_events={len(agg_events)}, events={[e for e, _ in ui_events]}")

    def _auth_401_or_sec_ok(slots, *a, **kw):
        out = []
        for s in slots:
            lbl = f"{s.get('provider')}:{s.get('model')}"
            if s.get("model") == "sec-fast":
                out.append((lbl, "fast secondary rescue", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
            else:
                out.append((lbl, "[failed: Error code: 401 - Invalid API key]", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
        return out

    moa_loop._run_references_parallel = _auth_401_or_sec_ok
    state.save({
        "enabled": True, "ladder": [4.0, 4.0], "enable_secondary_fallback": True,
        "secondary_reference_model": "apo:sec-fast", "fallback_trigger_attempts": 3,
    })
    fast_t0 = time.monotonic()
    fast_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    fast_out = fast_client._run_fanout(
        preset, messages, [{"provider": "apo", "model": "dead-401", "enabled": True}],
        preset.get("aggregator") or {}, None, ("fast", 1),
    )
    fast_sw_elapsed = time.monotonic() - fast_t0

    state.save({"enabled": True, "ladder": [4.0, 4.0], "enable_secondary_fallback": False})
    halt_t0 = time.monotonic()
    halt_prep = fast_client.prepare(messages)
    halt_elapsed = time.monotonic() - halt_t0
    check("N3 deterministic 401/404 fast-switches to secondary and fast-halts without ladder sleep",
          fast_sw_elapsed < 1.0 and any("fast secondary rescue" in t for _, t, _ in fast_out)
          and halt_elapsed < 1.0 and bool(halt_prep.get("_true_moa_outage")),
          f"sw_elapsed={fast_sw_elapsed:.2f}s, halt_elapsed={halt_elapsed:.2f}s")

    def _two_of_three_ok(slots, *a, **kw):
        out = []
        for s in slots:
            lbl = f"{s.get('provider')}:{s.get('model')}"
            txt = "[failed: HTTP 503 down]" if s.get("model") == "ref-dead" else f"ok from {lbl}"
            out.append((lbl, txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
        return out

    three_slots = [
        {"provider": "apo", "model": "ref-1", "enabled": True},
        {"provider": "apo", "model": "ref-2", "enabled": True},
        {"provider": "apo", "model": "ref-dead", "enabled": True},
    ]
    moa_loop._run_references_parallel = _two_of_three_ok
    state.save({"enabled": True, "ladder": [0.02], "enable_secondary_fallback": False, "min_healthy_references": 2})
    q_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    q_outputs = q_client._run_fanout(preset, messages, three_slots, preset.get("aggregator") or {}, None, ("q", 1))
    q_unpoisoned_cache = not getattr(q_client, "_ref_cache_outputs", None)

    moa_loop._run_references_parallel = _failed_advisors
    zero_halted = False
    try:
        q_client._run_fanout(preset, messages, three_slots, preset.get("aggregator") or {}, None, ("q0", 1))
    except gate.MoaReferenceOutage:
        zero_halted = True
    state.save({"min_healthy_references": 0})
    check("N4 quorum mode accepts >= K healthy advisors, skips degraded cache, and still halts on 0 healthy",
          len([t for _, t, _ in q_outputs if not t.startswith("[failed:")]) == 2
          and q_unpoisoned_cache and zero_halted,
          f"outputs={len(q_outputs)}, cache_clean={q_unpoisoned_cache}, zero_halted={zero_halted}")

    q_msg = slash.handle("quorum 2")
    q_saved = state.load().get("min_healthy_references")
    _ = slash.handle("quorum all")
    q_reset = state.load().get("min_healthy_references")
    doc_out = slash.handle("doctor")
    check("N5 slash quorum and doctor commands validate settings and report health offline",
          q_saved == 2 and q_reset == 0 and "doctor" in doc_out.lower() and "pyproject" in doc_out.lower(),
          f"q_saved={q_saved}, q_reset={q_reset}, doc_head={doc_out.splitlines()[0] if doc_out else ''!r}")


def _check_native_policy() -> None:
    verdict_fn = getattr(gate, "handle_moa_fanout_verdict", None)
    policy_fn = getattr(gate, "handle_auxiliary_fallback_policy", None)
    hook_ok = False
    if callable(verdict_fn) and callable(policy_fn):
        state.save({"enabled": True, "ladder": [0.05], "enable_secondary_fallback": False, "block_aggregator_fallback": True})
        v_retry = verdict_fn(
            preset_name="hook-test", preset_config={}, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "ref-a", "enabled": True}],
            reference_outputs=[{"label": "apo:ref-a", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=1,
        )
        v_abort = verdict_fn(
            preset_name="hook-test", preset_config={}, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "ref-a", "enabled": True}],
            reference_outputs=[{"label": "apo:ref-a", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=2,
        )
        v_accept = verdict_fn(
            preset_name="hook-test", preset_config={}, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "ref-a", "enabled": True}],
            reference_outputs=[{"label": "apo:ref-a", "text": "healthy advice", "failed": False}],
            attempt=2,
        )
        pol_ref = policy_fn(task="moa_reference", failed_provider="apo", failed_model="ref-a", fallback_provider="apo", fallback_model="agg", reason="error")
        pol_vis = policy_fn(task="vision", failed_provider="apo", failed_model="v1", fallback_provider="apo", fallback_model="agg", reason="error")
        hook_ok = (
            isinstance(v_retry, dict) and v_retry.get("action") == "retry"
            and isinstance(v_abort, dict) and v_abort.get("action") == "abort"
            and isinstance(v_accept, dict) and v_accept.get("action") == "accept"
            and pol_ref is False and pol_vis is None
        )
    check("N6 official PR #157214 verdict and fallback-policy hook handlers honor strict gate contract",
          hook_ok,
          f"callable={callable(verdict_fn) and callable(policy_fn)}")


def _check_fallback_siblings(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    verdict_fn = gate.handle_moa_fanout_verdict
    flaky_503_calls = {"n": 0}

    def _mixed_401_and_503(slots, *a, **kw):
        out = []
        for s in slots:
            m = s.get("model")
            lbl = f"{s.get('provider')}:{m}"
            if m == "sec-backup":
                out.append((lbl, "backup advisor ok", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
            elif m == "bad-401":
                out.append((lbl, "[failed: Error code: 401 - Invalid API key]", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
            else:
                flaky_503_calls["n"] += 1
                txt = "flaky advisor recovered" if flaky_503_calls["n"] >= 2 else "[failed: HTTP 503 down]"
                out.append((lbl, txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
        return out

    mixed_slots = [
        {"provider": "apo", "model": "bad-401", "enabled": True},
        {"provider": "apo", "model": "flaky-503", "enabled": True},
    ]
    moa_loop._run_references_parallel = _mixed_401_and_503
    state.save({
        "enabled": True, "ladder": [0.02, 0.02], "enable_secondary_fallback": True,
        "secondary_reference_model": "apo:sec-backup", "fallback_trigger_attempts": 2,
        "min_healthy_references": 0,
    })
    mix_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    mix_out = mix_client._run_fanout(preset, messages, mixed_slots, preset.get("aggregator") or {}, None, ("mix", 1))

    def _mixed_401_and_permanent_503(slots, *a, **kw):
        out = []
        for s in slots:
            m = s.get("model")
            lbl = f"{s.get('provider')}:{m}"
            if m == "sec-backup":
                out.append((lbl, "backup advisor ok", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
            elif m == "bad-401":
                out.append((lbl, "[failed: Error code: 401 - Invalid API key]", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
            else:
                out.append((lbl, "[failed: HTTP 503 permanently down]", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
        return out

    moa_loop._run_references_parallel = _mixed_401_and_permanent_503
    strict_all_halted = False
    try:
        mix_client._run_fanout(preset, messages, mixed_slots, preset.get("aggregator") or {}, None, ("mix2", 1))
    except gate.MoaReferenceOutage:
        strict_all_halted = True

    # Concurrent verdict hook sessions on same preset_name do not overwrite each other's budget/chain state
    iso_ok = False
    if callable(verdict_fn):
        state.save({
            "enabled": True, "ladder": [0.04, 0.04, 0.04], "max_wait_budget_s": 0.05,
            "enable_secondary_fallback": False, "min_healthy_references": 0,
        })
        cfg_session_a = {"session": "a"}
        cfg_session_b = {"session": "b"}
        _ = verdict_fn(
            preset_name="shared", preset_config=cfg_session_a, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
            reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=1,
        )
        _ = verdict_fn(
            preset_name="shared", preset_config=cfg_session_a, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
            reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=2,
        )
        # Session B starts attempt 1 on same preset_name="shared"; must NOT reset Session A's waited_s (0.05 >= 0.05)!
        _ = verdict_fn(
            preset_name="shared", preset_config=cfg_session_b, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "other-503", "enabled": True}],
            reference_outputs=[{"label": "apo:other-503", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=1,
        )
        v_a3 = verdict_fn(
            preset_name="shared", preset_config=cfg_session_a, aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
            reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=3,
        )
        state.save({"max_wait_budget_s": 0.0})
        iso_ok = isinstance(v_a3, dict) and v_a3.get("action") == "abort"

    check("N7 multi-slot secondary switch preserves sibling retries, enforces strict all=N, and isolates concurrent hook turns",
          len(mix_out) == 2 and flaky_503_calls["n"] == 2 and strict_all_halted and iso_ok,
          f"mix_len={len(mix_out)}, flaky_calls={flaky_503_calls['n']}, strict_halted={strict_all_halted}, iso_ok={iso_ok}")


def _check_native_concurrency(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    verdict_fn = gate.handle_moa_fanout_verdict
    mix_client = moa_loop.MoAChatCompletions(preset_name)
    doomed_503_calls = {"n": 0}

    def _doomed_401_and_503(slots, *a, **kw):
        out = []
        for s in slots:
            m = s.get("model")
            lbl = f"{s.get('provider')}:{m}"
            if m == "dead-401":
                out.append((lbl, "[failed: Error code: 401 - Invalid API key]", moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
            else:
                doomed_503_calls["n"] += 1
                txt = "flaky advisor recovered" if doomed_503_calls["n"] >= 2 else "[failed: HTTP 503 down]"
                out.append((lbl, txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage())))
        return out

    doomed_slots = [
        {"provider": "apo", "model": "dead-401", "enabled": True},
        {"provider": "apo", "model": "flaky-503", "enabled": True},
    ]
    moa_loop._run_references_parallel = _doomed_401_and_503
    state.save({
        "enabled": True, "ladder": [0.02, 0.02], "enable_secondary_fallback": False,
        "min_healthy_references": 0,
    })
    doomed_halted = False
    try:
        mix_client._run_fanout(preset, messages, doomed_slots, preset.get("aggregator") or {}, None, ("doomed", 1))
    except gate.MoaReferenceOutage:
        doomed_halted = True
    calls_under_strict_all = doomed_503_calls["n"]

    # Under quorum=1, sibling 503 slot IS still retried and rescues the turn
    doomed_503_calls["n"] = 0
    state.save({"min_healthy_references": 1})
    quorum_rescued = mix_client._run_fanout(preset, messages, doomed_slots, preset.get("aggregator") or {}, None, ("qrescue", 1))
    calls_under_quorum_1 = doomed_503_calls["n"]
    state.save({"min_healthy_references": 0})

    # Native hooks mode stays un-monkeypatched across `/true-moa on` and `/true-moa retry`
    class _HookProbeCtx:
        def __init__(self) -> None:
            self.hooks: list[str] = []

        def register_hook(self, name: str, _fn) -> None:
            self.hooks.append(name)

    no_double_wrap = False
    try:
        gate.activate_native_hooks(_HookProbeCtx())
        _ = slash.handle("on")
        retry_msg = slash.handle("retry")
        st_after = gate.status()
        expected_native = {
            "hook:moa_fanout_verdict",
            "hook:auxiliary_fallback_policy",
            "hook:pre_auxiliary_call",
            "hook:post_auxiliary_call",
            "moa._fanout_cache_key",
            "moa._trim_messages_for_reference",
        }
        no_double_wrap = (
            st_after.get("mode") == "native_hooks"
            and expected_native.issubset(set(st_after.get("wrapped") or []))
            and getattr(moa_loop.MoAChatCompletions._run_fanout, "__true_moa_original__", None) is None
            and getattr(moa_loop.MoAChatCompletions.prepare, "__true_moa_original__", None) is None
            and getattr(moa_loop.MoAChatCompletions.create, "__true_moa_original__", None) is None
            and "native hooks" in retry_msg.lower()
        )
    finally:
        gate.deactivate_native_hooks()
        gate.install()

    # Multi-thread concurrent verdict sessions sharing the exact same cached preset dict
    mt_iso_ok = False
    if callable(verdict_fn):
        state.save({
            "enabled": True, "ladder": [0.04, 0.04, 0.04], "max_wait_budget_s": 0.05,
            "enable_secondary_fallback": False, "min_healthy_references": 0,
        })
        shared_cached_preset = {"reference_models": [{"provider": "apo", "model": "ref-503", "enabled": True}]}
        ev_a_ready = threading.Event()
        ev_b_done = threading.Event()
        mt_results: dict[str, object] = {}

        def _thread_a() -> None:
            _ = verdict_fn(
                preset_name="cached-preset", preset_config=shared_cached_preset, aggregator={"provider": "apo", "model": "agg"},
                active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
                reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
                attempt=1,
            )
            _ = verdict_fn(
                preset_name="cached-preset", preset_config=shared_cached_preset, aggregator={"provider": "apo", "model": "agg"},
                active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
                reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
                attempt=2,
            )
            ev_a_ready.set()
            ev_b_done.wait(timeout=5.0)
            mt_results["a3"] = verdict_fn(
                preset_name="cached-preset", preset_config=shared_cached_preset, aggregator={"provider": "apo", "model": "agg"},
                active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
                reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
                attempt=3,
            )

        def _thread_b() -> None:
            ev_a_ready.wait(timeout=5.0)
            mt_results["b1"] = verdict_fn(
                preset_name="cached-preset", preset_config=shared_cached_preset, aggregator={"provider": "apo", "model": "agg"},
                active_slots=[{"provider": "apo", "model": "ref-503", "enabled": True}],
                reference_outputs=[{"label": "apo:ref-503", "text": "[failed: HTTP 503]", "failed": True}],
                attempt=1,
            )
            ev_b_done.set()

        ta = threading.Thread(target=_thread_a)
        tb = threading.Thread(target=_thread_b)
        ta.start()
        tb.start()
        ta.join(timeout=5.0)
        tb.join(timeout=5.0)
        state.save({"max_wait_budget_s": 0.0})
        res_a3 = mt_results.get("a3")
        mt_iso_ok = isinstance(res_a3, dict) and res_a3.get("action") == "abort"

    check("N8 doomed quorum fast-halts on attempt 1, native hooks resist double-wrapping, and multi-thread hooks isolate shared presets",
          doomed_halted and calls_under_strict_all == 1 and calls_under_quorum_1 == 2 and len(quorum_rescued) == 2 and no_double_wrap and mt_iso_ok,
          f"strict_calls={calls_under_strict_all}, q1_calls={calls_under_quorum_1}, no_double_wrap={no_double_wrap}, mt_iso_ok={mt_iso_ok}")


def _check_language(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    prog_labels: list[str] = []

    def _flaky_for_prog(slots, *a, **kw):
        lbl = f"{slots[0].get('provider')}:{slots[0].get('model')}"
        txt = "ok" if len(prog_labels) >= 1 else "[failed: HTTP 503 busy]"
        return [(lbl, txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]

    moa_loop._run_references_parallel = _flaky_for_prog
    lang_switch_vi = slash.handle("lang vi")
    status_vi = slash.handle("status")
    doctor_vi = slash.handle("doctor")
    state.save({"enabled": True, "ladder": [0.02], "enable_secondary_fallback": False})
    prog_client = moa_loop.MoAChatCompletions(
        preset_name,
        reference_callback=lambda ev, **kw: prog_labels.append(str(kw.get("label", ""))) if ev == "moa.progress" else None,
        agent=None,
    )
    _ = prog_client._run_fanout(
        preset, messages, [{"provider": "apo", "model": "advisor-vi", "enabled": True}],
        preset.get("aggregator") or {}, None, ("prog_vi", 1),
    )
    outage_vi = str(gate.MoaReferenceOutage(("apo:advisor-vi",), 2, 10.0, ladder=[10.0]))

    lang_switch_en = slash.handle("lang en-au")
    status_en = slash.handle("status")
    doctor_en = slash.handle("doctor")
    outage_en = str(gate.MoaReferenceOutage(("apo:advisor-en",), 2, 10.0, ladder=[10.0]))
    bilingual_ok = (
        "tiếng việt" in lang_switch_vi.lower()
        and "đang bật" in status_vi.lower()
        and "chẩn đoán" in doctor_vi.lower()
        and any("apo:advisor-vi" in p and "thử lại" in p.lower() for p in prog_labels)
        and "cố vấn moa" in outage_vi.lower()
        and "english" in lang_switch_en.lower()
        and "armed" in status_en.lower()
        and "offline health check" in doctor_en.lower()
        and "moa reference outage:" in outage_en.lower()
    )
    check("N9 bilingual English/Vietnamese switch localizes slash, doctor, retry progress, and outage messages",
          bilingual_ok,
          f"prog={prog_labels}, vi_status={status_vi.splitlines()[0] if status_vi else ''!r}")


def _check_dashboard(api_mod: Any) -> None:
    from hermes_cli.plugin_validate_desktop import desktop_review_findings, desktop_surface_findings
    desktop_js_path = PLUGIN_DIR / "desktop" / "plugin.js"
    api_py_path = PLUGIN_DIR / "dashboard" / "plugin_api.py"
    unified_ok = False
    if desktop_js_path.is_file() and api_py_path.is_file():
        js_src = desktop_js_path.read_text(encoding="utf-8")
        surf_err = desktop_surface_findings(js_src)
        surf_warn = desktop_review_findings(js_src)
        snap_en = api_mod.build_dashboard_snapshot()
        patched_vi = api_mod.apply_settings_patch({"language": "vi", "min_healthy_references": 2})
        snap_back = api_mod.apply_settings_patch({"language": "en", "min_healthy_references": 0})
        # Snapshot GET remains strictly read-only when gate is uninstalled; reverify re-arms explicitly.
        gate.uninstall()
        readonly_snap = api_mod.build_dashboard_snapshot()
        rearmed_snap = api_mod.api_reverify_gate()
        orig_gate_mod = sys.modules["true_moa.gate"]
        reloaded_gate_proxy = SimpleNamespace(**orig_gate_mod.__dict__)
        hot_reload_rebound = False
        try:
            sys.modules["true_moa.gate"] = reloaded_gate_proxy  # type: ignore[assignment]
            _d_m, resolved_gate_m, _i_m, _r_m, _s_m = api_mod._live_modules()
            hot_reload_rebound = resolved_gate_m is reloaded_gate_proxy and api_mod.gate is reloaded_gate_proxy
        finally:
            sys.modules["true_moa.gate"] = orig_gate_mod
            api_mod._live_modules()
        unified_ok = (
            surf_err == []
            and surf_warn == []
            and snap_en["settings"]["language"] == "en"
            and patched_vi["settings"]["language"] == "vi"
            and patched_vi["settings"]["min_healthy_references"] == 2
            and "chẩn đoán" in patched_vi["doctor"]["title"].lower()
            and snap_back["settings"]["language"] == "en"
            and api_mod.gate is gate
            and readonly_snap["status"]["installed"] is False
            and rearmed_snap["status"]["installed"] is True
            and rearmed_snap["doctor"]["ok"] is True
            and hot_reload_rebound
        )
    check("N10 unified Desktop UI and dashboard API stay inside SDK surface and synchronize bilingual state",
          unified_ok,
          f"js={desktop_js_path.is_file()}, api={api_py_path.is_file()}")


def _check_telemetry(moa_loop: Any, preset_name: str, preset: dict[str, Any]) -> None:
    optimize.reset_trackers()
    n11_seq = {"n": 0}
    n11_slots = [{"provider": "apo", "model": "tel-ref", "enabled": True}]

    def _telemetry_run(slots, ref_msgs, *a, **kw):
        n11_seq["n"] += 1
        idx = n11_seq["n"]
        if idx == 1:
            usage = moa_loop.CanonicalUsage(input_tokens=2000, cache_read_tokens=0, output_tokens=250)
        elif idx == 2:
            usage = moa_loop.CanonicalUsage(input_tokens=150, cache_read_tokens=2000, output_tokens=180)
        else:
            usage = moa_loop.CanonicalUsage(input_tokens=2300, cache_read_tokens=0, output_tokens=200)
        return [(
            "apo:tel-ref",
            f"advice iteration {idx}",
            moa_loop._RefAccounting(usage, model="tel-ref", provider="apo", messages=[{"role": "system", "content": "s"}, *ref_msgs]),
        )]

    moa_loop._run_references_parallel = _telemetry_run
    state.save({"enabled": True, "language": "en", "enable_secondary_fallback": False, "adaptive_fanout": False})
    tel_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    long_prompt = "analyze cache behavior " * 120
    _ = tel_client._run_fanout(preset, [{"role": "user", "content": long_prompt}], n11_slots, preset.get("aggregator") or {}, None, ("n11", 1))
    _ = tel_client._run_fanout(preset, [{"role": "user", "content": long_prompt}, {"role": "assistant", "content": "step 1"}], n11_slots, preset.get("aggregator") or {}, None, ("n11", 2))
    _ = tel_client._run_fanout(preset, [{"role": "user", "content": long_prompt}, {"role": "assistant", "content": "step 1"}], n11_slots, preset.get("aggregator") or {}, None, ("n11", 3))
    gate.handle_pre_auxiliary_call(
        aux_task="moa_reference", api_request_id="req-n11-a1", session_id="sess-n11", provider="apo", model="tel-aux",
        request_messages=[{"role": "system", "content": "s"}, {"role": "user", "content": long_prompt}],
    )
    gate.handle_post_auxiliary_call(
        aux_task="moa_reference", api_request_id="req-n11-a1", session_id="sess-n11", provider="apo", model="tel-aux",
        api_duration=0.42, usage={"input_tokens": 2000, "cache_read_tokens": 0, "output_tokens": 120, "reasoning_tokens": 0},
    )
    gate.handle_pre_auxiliary_call(
        aux_task="moa_reference", api_request_id="req-n11-b1", session_id="sess-n11", provider="apo", model="tel-aux-b",
        request_messages=[{"role": "system", "content": "s"}, {"role": "user", "content": long_prompt}],
    )
    gate.handle_post_auxiliary_call(
        aux_task="moa_reference", api_request_id="req-n11-b1", session_id="sess-n11", provider="apo", model="tel-aux-b",
        api_duration=0.35, usage={"input_tokens": 2000, "cache_read_tokens": 0, "output_tokens": 90, "reasoning_tokens": 0},
    )
    gate.handle_pre_auxiliary_call(
        aux_task="moa_reference", api_request_id="req-n11-a2", session_id="sess-n11", provider="apo", model="tel-aux",
        request_messages=[{"role": "system", "content": "s"}, {"role": "user", "content": long_prompt}, {"role": "assistant", "content": "step 1"}],
    )
    gate.handle_post_auxiliary_call(
        aux_task="moa_reference", api_request_id="req-n11-a2", session_id="sess-n11", provider="apo", model="tel-aux",
        api_duration=0.25, usage={"input_tokens": 150, "cache_read_tokens": 1950, "output_tokens": 100, "reasoning_tokens": 0},
    )
    cache_en = slash.handle("cache")
    _ = slash.handle("lang vi")
    cache_vi = slash.handle("cache")
    _ = slash.handle("lang en")
    n11_summary = report.summary(window_days=1)
    n11_reasons = n11_summary["reference_telemetry"]["miss_reasons"]
    n11_tail_aux = [
        r for r in report.tail(10)
        if isinstance(r, dict) and r.get("event") == "reference_call" and r.get("label") in {"apo:tel-aux", "apo:tel-aux-b"}
    ]
    aux_a_hit = any(r.get("label") == "apo:tel-aux" and r.get("diagnosis") == "hit" for r in n11_tail_aux)
    aux_b_first = any(r.get("label") == "apo:tel-aux-b" and r.get("diagnosis") == "first_call" for r in n11_tail_aux)
    check("N11 per-reference telemetry logs hit and miss diagnoses cleanly and renders bilingual /true-moa cache",
          n11_reasons.get("first_call", 0) >= 2 and n11_reasons.get("hit", 0) >= 2
          and n11_reasons.get("miss_provider_relay", 0) >= 1
          and aux_a_hit and aux_b_first
          and "apo:tel-ref" in cache_en and "thống kê cache" in cache_vi.lower()
          and "lượt" in cache_vi.lower() and "call(s)" not in cache_vi.lower(),
          f"reasons={n11_reasons}, aux_hit={aux_a_hit}, aux_b={aux_b_first}")


def _check_adaptive_steps(moa_loop: Any, preset_name: str) -> None:
    optimize.reset_trackers()
    adapt_calls = {"n": 0}
    orig_agg_fn = moa_loop.MoAChatCompletions._call_prepared_aggregator

    def _adapt_refs(slots, ref_msgs, *a, **kw):
        adapt_calls["n"] += 1
        lbl = f"{slots[0].get('provider')}:{slots[0].get('model')}"
        return [(lbl, f"adaptive advice #{adapt_calls['n']}", moa_loop._RefAccounting(moa_loop.CanonicalUsage(input_tokens=500, output_tokens=80)))]

    moa_loop._run_references_parallel = _adapt_refs
    moa_loop.MoAChatCompletions._call_prepared_aggregator = lambda self_agg, prepared_req, _kw: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="agg ok", tool_calls=None), finish_reason="stop")],
        usage=moa_loop.CanonicalUsage(),
    )
    try:
        state.save({"enabled": True, "adaptive_fanout": True, "adaptive_max_interval": 3, "adaptive_cache_keepalive_s": 0})
        adapt_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
        m1 = [{"role": "user", "content": "fix bug in repo"}]
        adapt_client.create(messages=m1)
        calls_after_t1 = adapt_calls["n"]

        m2 = [*m1, {"role": "assistant", "content": "reading", "tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}]}, {"role": "tool", "content": "def error_handler(is_failed=False): return 0"}]
        adapt_client.create(messages=m2)
        calls_after_mech1 = adapt_calls["n"]

        # Identical retry does not call advisors again or break skip count
        adapt_client.create(messages=m2)
        calls_after_retry = adapt_calls["n"]

        # Tool error forces immediate refresh
        m3_err = [*m2, {"role": "assistant", "content": "testing", "tool_calls": [{"function": {"name": "run_tests", "arguments": "{}"}}]}, {"role": "tool", "content": "Command exited with code 1\nAssertionError: broken"}]
        adapt_client.create(messages=m3_err)
        calls_after_err = adapt_calls["n"]

        # After 3 consecutive mechanical steps, max_interval=3 triggers refresh
        m4_ok = [*m3_err, {"role": "assistant", "content": "r1", "tool_calls": [{"function": {"name": "ls", "arguments": "{}"}}]}, {"role": "tool", "content": "ok1"}]
        adapt_client.create(messages=m4_ok)
        calls_after_step1 = adapt_calls["n"]
        m5_ok = [*m4_ok, {"role": "assistant", "content": "r2", "tool_calls": [{"function": {"name": "ls", "arguments": "{}"}}]}, {"role": "tool", "content": "ok2"}]
        adapt_client.create(messages=m5_ok)
        calls_after_step2 = adapt_calls["n"]
        m6_ok = [*m5_ok, {"role": "assistant", "content": "r3", "tool_calls": [{"function": {"name": "ls", "arguments": "{}"}}]}, {"role": "tool", "content": "ok3"}]
        adapt_client.create(messages=m6_ok)
        calls_after_interval = adapt_calls["n"]
        state.save({"adaptive_fanout": False, "adaptive_max_interval": 5, "adaptive_cache_keepalive_s": 240})
    finally:
        moa_loop.MoAChatCompletions._call_prepared_aggregator = orig_agg_fn

    check("N12 smart adaptive fan-out skips mechanical tool reads, preserves retries, and refreshes on tool errors and max interval",
          calls_after_t1 == 1 and calls_after_mech1 == 1 and calls_after_retry == 1
          and calls_after_err == 2 and calls_after_step1 == 2 and calls_after_step2 == 2 and calls_after_interval == 3,
          f"seq={(calls_after_t1, calls_after_mech1, calls_after_retry, calls_after_err, calls_after_step1, calls_after_step2, calls_after_interval)}")


def _check_prefix_trim(moa_loop: Any) -> None:
    optimize.reset_trackers()
    state.save({"enabled": True, "chunked_context_trim": True, "concise_advisory": True})
    base_sys_len = len(moa_loop._REFERENCE_SYSTEM_PROMPT)
    trim_slot = {"provider": "apo", "model": "trim-10k"}
    trim_runtime = {"provider": "apo", "model": "trim-10k", "base_url": "http://localhost:9999/v1"}
    ctx_cache = {("apo", "trim-10k"): 10500}
    trim_hist = [{"role": "system", "content": moa_loop._REFERENCE_SYSTEM_PROMPT}]
    for idx in range(18):
        trim_hist.append({"role": "user", "content": f"Turn {idx} prompt " + ("x" * 600)})
        trim_hist.append({"role": "assistant", "content": f"Turn {idx} reply " + ("y" * 600)})
    trimmed_a = moa_loop._trim_messages_for_reference(trim_hist, trim_slot, trim_runtime, reserve_output_tokens=1000, context_length_cache=ctx_cache)
    trimmed_b = moa_loop._trim_messages_for_reference(
        [*trim_hist, {"role": "user", "content": "Turn 18 prompt " + ("z" * 400)}, {"role": "assistant", "content": "Turn 18 reply " + ("w" * 400)}],
        trim_slot, trim_runtime, reserve_output_tokens=1000, context_length_cache=ctx_cache,
    )
    state.save({"concise_advisory": False})
    check("N13 chunked trim pins boundary prefix across consecutive turns and concise advisory preserves immutable core prompt",
          len(moa_loop._REFERENCE_SYSTEM_PROMPT) == base_sys_len
          and optimize.CONCISE_ADVISORY_MARKER in str(trimmed_a[0].get("content", ""))
          and len(trimmed_a) >= 4
          and trimmed_a[1] == trimmed_b[1]
          and trimmed_b[:-2] == trimmed_a,
          f"len_a={len(trimmed_a)}, len_b={len(trimmed_b)}, pin_match={trimmed_a[1] == trimmed_b[1] if len(trimmed_a) > 1 and len(trimmed_b) > 1 else False}")


def _check_sticky_and_empty(moa_loop: Any, preset_name: str, preset: dict[str, Any], hermes_plugins: Any) -> None:
    messages = [{"role": "user", "content": "recovery probe"}]
    verdict_fn = gate.handle_moa_fanout_verdict
    optimize.reset_trackers()
    empty_seq = {"n": 0}

    def _empty_then_ok(slots, *a, **kw):
        empty_seq["n"] += 1
        lbl = f"{slots[0].get('provider')}:{slots[0].get('model')}"
        txt = "(empty response)" if empty_seq["n"] == 1 else "I cannot access files." if empty_seq["n"] == 2 else "Concrete diagnosis and step."
        return [(lbl, txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]

    moa_loop._run_references_parallel = _empty_then_ok
    state.save({
        "enabled": True, "ladder": [0.02, 0.02], "guard_empty_responses": True,
        "enable_secondary_fallback": False,
    })
    emp_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    emp_out = emp_client._run_fanout(preset, messages, [{"provider": "apo", "model": "emp-ref", "enabled": True}], preset.get("aggregator") or {}, None, ("emp", 1))

    sticky_seq: list[str] = []

    def _sticky_scenario(slots, *a, **kw):
        lbl = f"{slots[0].get('provider')}:{slots[0].get('model')}"
        sticky_seq.append(lbl)
        # Turn 1 fails primary -> pins backup; Turn 2 reuses backup; Turn 3 backup dies -> recovers primary.
        if "prim-sticky" in lbl:
            if len(sticky_seq) <= 2:
                return [(lbl, "[failed: HTTP 503 down]", moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]
            return [(lbl, "primary recovered after sticky invalidated", moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]
        if len(sticky_seq) <= 3:
            return [(lbl, "warm sticky backup ok", moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]
        return [(lbl, "[failed: HTTP 503 backup down]", moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]

    moa_loop._run_references_parallel = _sticky_scenario
    state.save({
        "enabled": True, "ladder": [0.02, 0.02], "enable_secondary_fallback": True,
        "secondary_reference_model": "apo:sticky-sec", "fallback_trigger_attempts": 1,
        "fallback_sticky_s": 300,
    })
    st_client = moa_loop.MoAChatCompletions(preset_name, reference_callback=None, agent=None)
    st_slots = [{"provider": "apo", "model": "prim-sticky", "enabled": True}]
    t1_out = st_client._run_fanout(preset, messages, st_slots, preset.get("aggregator") or {}, None, ("st1", 1))
    t2_out = st_client._run_fanout(preset, messages, st_slots, preset.get("aggregator") or {}, None, ("st2", 1))
    t3_out = st_client._run_fanout(preset, messages, st_slots, preset.get("aggregator") or {}, None, ("st3", 1))

    verdict_n14_ok = False
    if callable(verdict_fn):
        optimize.reset_trackers()
        state.save({
            "enabled": True, "ladder": [5.0], "guard_empty_responses": True,
            "enable_secondary_fallback": False, "secondary_reference_model": "",
        })
        verdict_empty = verdict_fn(
            preset_name="n14-empty",
            preset_config={"reference_models": [{"provider": "apo", "model": "v-emp", "enabled": True}]},
            aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "v-emp", "enabled": True}],
            reference_outputs=[{"label": "apo:v-emp", "text": "(empty response)", "failed": False}],
            attempt=1,
        )
        warm = {"provider": "apo", "model": "v-warm", "enabled": True}
        primary = decisions._slot_identity({"provider": "apo", "model": "v-prim"})
        optimize.STICKY_FALLBACK_TRACKER.pin(
            (gate.runtime.profile_key(), "n14-sticky", *primary), warm,
            ttl_s=300.0, policy=(300.0, (decisions._slot_identity(warm),)),
        )
        state.save({
            "enabled": True, "ladder": [5.0], "enable_secondary_fallback": True,
            "secondary_reference_model": "apo:v-warm", "fallback_trigger_attempts": 3,
            "fallback_sticky_s": 300,
        })
        verdict_sticky = verdict_fn(
            preset_name="n14-sticky",
            preset_config={"reference_models": [{"provider": "apo", "model": "v-prim", "enabled": True}]},
            aggregator={"provider": "apo", "model": "agg"},
            active_slots=[{"provider": "apo", "model": "v-prim", "enabled": True}],
            reference_outputs=[{"label": "apo:v-prim", "text": "[failed: HTTP 503]", "failed": True}],
            attempt=1,
        )
        verdict_n14_ok = (
            isinstance(verdict_empty, dict) and verdict_empty.get("action") == "retry"
            and isinstance(verdict_sticky, dict) and verdict_sticky.get("action") == "retry"
            and float(verdict_sticky.get("delay_s", -1.0)) == 0.0
            and (verdict_sticky.get("slots") or [{}])[0].get("model") == "v-warm"
        )
        optimize.reset_trackers()
        if hasattr(hermes_plugins, "get_moa_fanout_verdict") and hasattr(moa_loop, "_run_fanout_with_verdict"):
            state.save({
                "enabled": True, "ladder": [0.01, 0.01], "guard_empty_responses": True,
                "enable_secondary_fallback": False, "secondary_reference_model": "",
            })
            prev_hook_verdict = hermes_plugins.get_moa_fanout_verdict
            try:
                hermes_plugins.get_moa_fanout_verdict = verdict_fn
                e2e_1 = {"n": 0}

                def _e2e_empty_1(_slots):
                    e2e_1["n"] += 1
                    txt = "(empty response)" if e2e_1["n"] == 1 else "Clean retry answer"
                    return [("apo:v-e2e1", txt, moa_loop._RefAccounting(moa_loop.CanonicalUsage()))]

                out_1, _c1 = moa_loop._run_fanout_with_verdict(
                    preset_name="n14-e2e1", preset_config={"reference_models": [{"provider": "apo", "model": "v-e2e1", "enabled": True}]},
                    aggregator={"provider": "apo", "model": "agg"}, initial_slots=[{"provider": "apo", "model": "v-e2e1", "enabled": True}],
                    agent=None, run_batch=_e2e_empty_1,
                )
                e2e_2 = {"n": 0}

                def _e2e_empty_2(_slots):
                    e2e_2["n"] += 1
                    if e2e_2["n"] == 1:
                        return [
                            ("apo:v-a", "Good A", moa_loop._RefAccounting(moa_loop.CanonicalUsage())),
                            ("apo:v-b", "(empty response)", moa_loop._RefAccounting(moa_loop.CanonicalUsage())),
                        ]
                    return [
                        ("apo:v-a", "Good A2", moa_loop._RefAccounting(moa_loop.CanonicalUsage())),
                        ("apo:v-b", "Good B2", moa_loop._RefAccounting(moa_loop.CanonicalUsage())),
                    ]

                two_slots = [
                    {"provider": "apo", "model": "v-a", "enabled": True},
                    {"provider": "apo", "model": "v-b", "enabled": True},
                ]
                out_2, _c2 = moa_loop._run_fanout_with_verdict(
                    preset_name="n14-e2e2", preset_config={"reference_models": two_slots},
                    aggregator={"provider": "apo", "model": "agg"}, initial_slots=two_slots,
                    agent=None, run_batch=_e2e_empty_2,
                )
                verdict_e2e_ok = len(out_2) == 2 and [t[1] for t in out_2] == ["Good A2", "Good B2"]
            finally:
                hermes_plugins.get_moa_fanout_verdict = prev_hook_verdict
                optimize.reset_trackers()
            check("N14a native single advisor rejects empty advice and retries",
                  len(out_1) == 1 and out_1[0][1] == "Clean retry answer")
            check("N14b native mixed batch drops rejected guidance", verdict_e2e_ok)
        else:
            CHECKS.append("SKIP  N14a Hermes native fan-out API unavailable (single advisor)")
            CHECKS.append("SKIP  N14b Hermes native fan-out API unavailable (mixed batch)")

    state.save({"enable_secondary_fallback": False, "secondary_reference_model": ""})
    check("N14 empty/refusal guard triggers retry and sticky secondary failover pins warm backup and invalidates cleanly on death",
          empty_seq["n"] == 3 and "Concrete diagnosis" in emp_out[0][1]
          and "warm sticky backup ok" in t1_out[0][1]
          and sticky_seq == ["apo:prim-sticky", "apo:sticky-sec", "apo:sticky-sec", "apo:sticky-sec", "apo:prim-sticky"]
          and "warm sticky backup ok" in t2_out[0][1]
          and "primary recovered" in t3_out[0][1]
          and verdict_n14_ok,
          f"empty_calls={empty_seq['n']}, sticky_seq={sticky_seq}, verdict_n14={verdict_n14_ok}")


def _check_smart_controls(api_mod: Any) -> None:
    from hermes_cli.plugin_validate_desktop import desktop_review_findings, desktop_surface_findings

    desktop_js_path = PLUGIN_DIR / "desktop" / "plugin.js"
    api_py_path = PLUGIN_DIR / "dashboard" / "plugin_api.py"
    smart_res = slash.handle("smart concise on")
    rc_smart = cli.handle(argparse.Namespace(true_moa_command="smart", values=["interval", "7"]))
    smart_cfg = state.load()
    doc_struct = doctor.run_structured(lang="en")
    api_snap_170 = False
    if desktop_js_path.is_file() and api_py_path.is_file():
        js_src_170 = desktop_js_path.read_text(encoding="utf-8")
        s_err_170 = desktop_surface_findings(js_src_170)
        s_warn_170 = desktop_review_findings(js_src_170)
        patched_170 = api_mod.apply_settings_patch({"adaptive_fanout": True, "fallback_sticky_s": 180})
        _ = api_mod.apply_settings_patch({"adaptive_fanout": False, "concise_advisory": False, "adaptive_max_interval": 5, "fallback_sticky_s": 300})
        api_snap_170 = (s_err_170 == [] and s_warn_170 == [] and patched_170["settings"]["adaptive_fanout"] is True
                        and patched_170["settings"]["fallback_sticky_s"] == 180
                        and "reference_telemetry" in patched_170["telemetry"])
    doc_ids = {c["id"] for c in (doc_struct.get("checks") or [])}
    check("N15 slash/CLI smart commands, doctor cache_efficiency check, and Desktop 1.7.0 telemetry API roundtrip cleanly",
          "on" in smart_res.lower() and rc_smart == 0 and smart_cfg["concise_advisory"] is True
          and smart_cfg["adaptive_max_interval"] == 7 and "cache_efficiency" in doc_ids and bool(api_snap_170),
          f"rc={rc_smart}, doc_ids={sorted(doc_ids)}, api_snap={api_snap_170}")


def _check_turn_identity(moa: Any, name: str, preset: dict[str, Any]) -> None:
    rows = [{"role": "user", "content": "same"}]
    longer = [*rows, {"role": "assistant", "content": "response"}, *rows]
    label = moa._slot_label(preset["reference_models"][0])
    for adaptive in (False, True):
        state.save({"adaptive_fanout": adaptive})
        agent = SimpleNamespace(_interrupt_requested=False)
        client = moa.MoAChatCompletions(name, agent=agent)
        counts = []
        with (
            patch.object(moa, "_run_references_parallel", return_value=[(label, "fresh advice", None)]) as refs,
            patch.object(client, "_call_prepared_aggregator", return_value="sent") as actor,
        ):
            for turn, messages in (("one", rows), ("one", rows), ("two", rows), ("three", longer)):
                agent._current_turn_id = turn
                client.create(messages=messages)
                counts.append(refs.call_count)
                refs.reset_mock()
            check(f"New turns refresh identical views, adaptive={adaptive}", counts == [1, 0, 1, 1] and actor.call_count == 4, str(counts))
            prepared = client.prepare(rows)
            other = moa.MoAChatCompletions(name, agent=SimpleNamespace(_current_turn_id="three", _interrupt_requested=False))
            with patch.object(other, "_call_prepared_aggregator", return_value="wrong") as foreign:
                try:
                    other.create(messages=longer, _moa_prepared_request=prepared)
                except decisions.MoaReferenceOutage as exc:
                    stopped = "policy_changed" in exc.labels
                else:
                    stopped = False
                check(f"Anonymous Classic preparation belongs to its client, adaptive={adaptive}",
                      stopped and not foreign.called and client.create(messages=rows, _moa_prepared_request=prepared) == "sent")


def _check_route_changes(moa: Any, assembly: Any, name: str, preset: dict[str, Any]) -> None:
    from hermes_cli import config
    from hermes_cli.moa_config import resolve_moa_preset

    ref = preset["reference_models"][0]
    actor = preset["aggregator"]
    host = {"moa": {"default_preset": name, "presets": {name: preset}}}
    presets = host["moa"]["presets"]
    rows = [{"role": "user", "content": "probe"}]
    agent = SimpleNamespace(_current_turn_id="turn", _interrupt_requested=False, provider="moa")
    client = moa.MoAChatCompletions(name, agent=agent)
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=client))
    state.save({"custom_retries": 1})
    with (
        patch.object(config, "load_config_readonly", return_value=host),
        patch.object(moa, "_run_references_parallel", return_value=[(moa._slot_label(ref), "advice", None)]) as refs,
        patch.object(client, "_call_prepared_aggregator", return_value="sent") as aggregate,
        patch.object(moa, "call_llm") as synthesis,
    ):
        for case, changed in (
            ("empty", dict(preset, reference_models=[])),
            ("partial", dict(preset, reference_models=[{"provider": "test"}])),
            ("mixed", dict(preset, reference_models=[ref, {}])),
            ("missing aggregator", dict(preset, aggregator={})),
            ("disabled", dict(preset, reference_models=[dict(ref, enabled="false")])),
        ):
            presets[name] = changed
            outcome = client.prepare(rows)
            once = SimpleNamespace(_current_turn_id="oneshot")
            if _legacy():
                assembly._append_moa_context(once, [dict(rows[0])], resolve_moa_preset(host["moa"], name), "probe")
            check(f"Invalid preset blocks both request paths before dispatch ({case})",
                  bool(outcome.get("_true_moa_outage")) and (not _legacy() or bool(once._true_moa_oneshot.outage))
                  and not refs.called and not aggregate.called and not synthesis.called and not doctor.run_structured()["ok"])
        for raw in (ref, json.dumps([ref])):
            presets[name] = dict(preset, reference_models=raw)
            health = doctor.run_structured()
            check(f"Legacy {type(raw).__name__} resolves a single advisor", health["ready"] and health["advisors"] == 1)
        presets[name] = preset
        saved = resolve_moa_preset(host["moa"], name)
        for case, altered in (
            ("renamed", {"other": preset}),
            ("removed", {}),
            ("edited", {name: dict(preset, aggregator=dict(actor, model="other"))}),
            ("disabled", {name: dict(preset, enabled=False)}),
        ):
            host["moa"]["presets"] = altered
            if _legacy():
                queued = SimpleNamespace(_current_turn_id="queued")
                assembly._append_moa_context(queued, [dict(rows[0])], saved, "probe")
                rejected = bool(queued._true_moa_oneshot.outage)
            else:
                rejected = bool(gate.routes.one_shot(host, saved).issue)
            check(f"Queued selection rejects {case} preset", rejected and not refs.called and not synthesis.called)
        host["moa"]["presets"] = presets
        twins = {"first": preset, "second": preset, "other": dict(preset, aggregator=dict(actor, model="other"))}
        duplicate_host = {"moa": {"presets": twins, "default_preset": "other"}}
        from true_moa import routes
        check("Unnamed non-default duplicate presets keep profile rules", routes.one_shot(duplicate_host, dict(preset)).name == "")
        duplicate_host["moa"]["default_preset"] = "first"
        check("Unnamed matching default keeps its own policy", routes.one_shot(duplicate_host, dict(preset)).name == "first")
        custom = routes.one_shot(host, dict(preset, aggregator=dict(actor, model="custom")))
        check("Direct custom selection remains usable", not custom.issue and custom.name == "")
        pending, _, _ = assembly._prepare_moa_request(agent, rows, None)
        rebuilt, messages, _ = assembly._prepare_moa_request(agent, [{"role": "user", "content": "compressed"}], pending)
        state.save({"language": "vi"})
        check("Compression and language changes keep valid advice",
              client.create(messages=messages, _moa_prepared_request=rebuilt) == "sent" and refs.call_count == 1)
        aggregate.reset_mock()
        for case, changed in (
            ("aggregator", dict(preset, aggregator=dict(actor, model="replacement"))),
            ("advisor", dict(preset, reference_models=[dict(ref, enabled=False)])),
            ("endpoint", preset),
            ("turn", preset),
        ):
            presets[name] = changed
            host["providers"] = {actor["provider"]: {"base_url": "http://localhost/replaced"}} if case == "endpoint" else {}
            agent._current_turn_id = "next" if case == "turn" else "turn"
            blocked = False
            try:
                client.create(messages=messages, _moa_prepared_request=rebuilt)
            except gate.MoaReferenceOutage:
                blocked = True
            check(f"Rebased request rejects a changed {case}", blocked and not aggregate.called)


def _check_effective_status(api: Any, name: str) -> None:
    state.save({"custom_retries": 13})
    state.save_preset(name, {"custom_retries": 2, "min_healthy_references": 2})
    snapshot = api.build_dashboard_snapshot()
    active = snapshot["doctor"]
    status = slash.handle("status")
    check("Profile editor distinguishes the effective schedule and insufficient advisors",
          snapshot["schedule"]["attempts"] == 13 and active["attempts"] == 2 and not active["ready"]
          and active["advisors"] == 1 and active["required"] == 2 and "NOT READY" in status and "2 attempts" in status)
    with patch.object(report, "summary", side_effect=AssertionError("status loaded full history")):
        chip = api.api_get_status()
        check("Compact status respects preset quorum and omits history",
              not chip["ready"] and set(chip) == {"ready", "installed", "enabled", "has_warnings", "language"})
    state.save_preset(name, {}, reset=True)
    restored = api.build_dashboard_snapshot()["doctor"]
    check("Reset restores active profile readiness", restored["ready"] and restored["attempts"] == 13 and api.api_get_status()["ready"])
    for limit, count, waited in ((5, 1, 0), (20, 2, 10), (0, 13, 540)):
        state.save_preset(name, {"max_elapsed_s": limit})
        with patch("agent.moa_loop.call_llm", side_effect=AssertionError("preview made a model request")) as model:
            view = api.build_dashboard_snapshot(preset=name)
            preview = view["schedule"]["preview"]
            check(f"Retry preview with elapsed limit {limit} seconds",
                  not model.called and view["schedule"]["attempts"] == 13 and preview["attempts"] == count
                  and preview["total_sleep_s"] == waited and view["schedule"]["total_sleep_s"] == 540)
    state.save_preset(name, {}, reset=True)
    with patch.object(doctor, "run_structured", side_effect=AssertionError("history requested a health check")):
        for days in (1, 7, 30, 90):
            history = api.api_get_history(days)
            check(f"History reads only {days}-day telemetry", bool(history["turns"]) and history == report.summary(days))


def _check_storage(temp_report_dir: Path) -> None:
    prune_probe_dir = temp_report_dir / "prune-probe"
    prune_probe_dir.mkdir(parents=True, exist_ok=True)
    stale_log = prune_probe_dir / "gate-20200101.jsonl"
    stale_log.write_text('{"event":"reference_retry"}\n', encoding="utf-8")
    try:
        report.REPORT_DIR = prune_probe_dir
        report.event("gate_RetentionProbe")
    finally:
        report.REPORT_DIR = temp_report_dir
    check("J8 report retention prunes logs older than 90 days across profile directories",
          not stale_log.exists(),
          f"stale_exists={stale_log.exists()}")

    # M1/M2: PM tooling-only declaration + plugin-data runtime storage & legacy migration
    pm_decl_mod = importlib.import_module("pm.plugin_declarations")
    decl = pm_decl_mod.read_python_declaration(PLUGIN_DIR)
    check("M1 pyproject.toml stays tooling-only so PM installs_packages is False",
          decl.installs_packages is False and decl.pyproject_installs is False,
          f"installs_packages={decl.installs_packages}, pyproject_installs={decl.pyproject_installs}")

    mig_sandbox = temp_report_dir / "migration-probe"
    fake_plugin_dir = mig_sandbox / "plugins" / "true-moa"
    fake_data_dir = mig_sandbox / "plugin-data" / "true-moa"
    (fake_plugin_dir / "reports").mkdir(parents=True, exist_ok=True)
    (fake_plugin_dir / "state.json").write_text('{"enabled": false, "custom_retries": 7}\n', encoding="utf-8")
    (fake_plugin_dir / "reports" / "gate-20261118.jsonl").write_text('{"event":"reference_retry"}\n', encoding="utf-8")

    migrated_ok = False
    if hasattr(state, "migrate_legacy_state") and hasattr(report, "migrate_legacy_reports"):
        state.migrate_legacy_state(fake_plugin_dir / "state.json", fake_data_dir / "state.json")
        report.migrate_legacy_reports(fake_plugin_dir / "reports", fake_data_dir / "reports")
        default_state_path = state.resolve_state_path(ignore_override=True)
        default_report_path = report.resolve_report_dir(ignore_override=True)
        migrated_ok = (
            not (fake_plugin_dir / "state.json").exists()
            and not (fake_plugin_dir / "reports").exists()
            and (fake_data_dir / "state.json").is_file()
            and '"custom_retries": 7' in (fake_data_dir / "state.json").read_text(encoding="utf-8")
            and (fake_data_dir / "reports" / "gate-20261118.jsonl").is_file()
            and "plugin-data" in default_state_path.parts
            and "plugins" not in default_state_path.parts
            and "plugin-data" in default_report_path.parts
            and "plugins" not in default_report_path.parts
        )
    check("M2 runtime storage resolves to plugin-data/true-moa and migrates legacy files out of plugin dir",
          migrated_ok,
          f"legacy_left={(fake_plugin_dir / 'state.json').exists() or (fake_plugin_dir / 'reports').exists()}")

    test_log_files = list(temp_report_dir.glob("gate-*.jsonl"))
    check("J6 test events written to isolated directory",
          len(test_log_files) > 0,
          f"{len(test_log_files)} test log file(s)")

    total_test_lines = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in test_log_files)
    check("J7 selftest events isolated in temporary sandbox",
          total_test_lines >= 5 and report.REPORT_DIR == temp_report_dir,
          f"{total_test_lines} test event(s) recorded in sandbox")


def _exercise() -> int:
    hermes_home = Path(os.environ["HERMES_HOME"])
    if str(hermes_home) != os.environ.get("HERMES_TEST_ISOLATION"):
        raise RuntimeError("Run the True MoA suite via selftest.py in its isolated profile")
    hermes_cfg = importlib.import_module("hermes_cli.config")
    config_file_path = hermes_home / "config.yaml"
    live_state_file = hermes_home / "plugin-data" / "true-moa" / "state.json"
    raw_cfg_before = config_file_path.read_bytes() if config_file_path.exists() else None
    raw_state_before = live_state_file.read_bytes() if live_state_file.exists() else None
    sha_cfg_before = hashlib.sha256(raw_cfg_before).hexdigest() if raw_cfg_before is not None else None
    sha_state_before = hashlib.sha256(raw_state_before).hexdigest() if raw_state_before is not None else None

    # Hard isolation: prevent any accidental call to save_config during testing
    orig_save_config = getattr(hermes_cfg, "save_config", None)
    if orig_save_config is None:
        raise RuntimeError("hermes_cli.config.save_config must be resolvable to trap it")
    trap_hits = {"n": 0}
    def _trapped_save_config(*args, **kwargs):
        trap_hits["n"] += 1
        raise RuntimeError("SECURITY VIOLATION: hermes_cli.config.save_config called during selftest!")
    hermes_cfg.save_config = _trapped_save_config

    hermes_plugins = importlib.import_module("hermes_cli.plugins")
    orig_get_verdict = getattr(hermes_plugins, "get_moa_fanout_verdict", None)
    orig_allow_aux = getattr(hermes_plugins, "allow_auxiliary_main_agent_fallback", None)
    if callable(orig_get_verdict):
        hermes_plugins.get_moa_fanout_verdict = lambda *_a, **_kw: None
    if callable(orig_allow_aux):
        hermes_plugins.allow_auxiliary_main_agent_fallback = lambda *_a, **_kw: True

    orig_state_path = state.STATE_PATH
    orig_report_dir = report.REPORT_DIR
    temp_report_dir = Path(tempfile.mkdtemp(prefix="true-moa-test-reports-"))
    report.REPORT_DIR = temp_report_dir
    state.STATE_PATH = temp_report_dir / "state.json"
    original_state = state.load()
    try:
        _check_manifest(hermes_cfg)

        # -- A: compatibility + patch -------------------------------------------------
        result = gate.install(force=True)
        check("A1 gate verified against live core", bool(result.get("ok")),
              result.get("error", "") or f"core {result.get('core_version')}")
        layout = str(result.get("layout") or "")
        expected_layout = (os.environ.get("TRUE_MOA_EXPECT_LAYOUT") or "").strip()
        check("A1b seam layout is a verified one and matches the expected core",
              layout in {"legacy_9", "modern_8"} and (not expected_layout or layout == expected_layout), layout)
        seam_total = 9 if layout == "legacy_9" else 8
        check("A2 every seam wrapped",
              len(result.get("wrapped", [])) == seam_total == result.get("total_seams") == gate.status()["total_seams"],
              str(result.get("wrapped")))

        aux_client = importlib.import_module("agent.auxiliary_client")
        moa_loop = importlib.import_module("agent.moa_loop")
        turn_assembly = importlib.import_module("agent.turn_request_assembly")
        turn_api_req = importlib.import_module("agent.turn_api_request")
        conv_loop = importlib.import_module("agent.conversation_loop")
        seam_targets = [
            ("moa.prepare", moa_loop.MoAChatCompletions.prepare),
            ("moa.create", moa_loop.MoAChatCompletions.create),
            ("moa._run_fanout", moa_loop.MoAChatCompletions._run_fanout),
            ("moa._build_guidance", moa_loop.MoAChatCompletions._build_guidance),
            ("moa._fanout_cache_key", moa_loop.MoAChatCompletions._fanout_cache_key),
            ("moa._trim_messages_for_reference", moa_loop._trim_messages_for_reference),
            ("assembly.build_api_request", turn_api_req.build_api_request),
            ("aux._try_main_agent_model_fallback", aux_client._try_main_agent_model_fallback),
        ]
        if layout == "legacy_9":
            seam_targets.append(("moa.aggregate_moa_context", moa_loop.aggregate_moa_context))
        else:
            check("A2c the modern core has none of the legacy one-shot hooks",
                  not hasattr(moa_loop, "aggregate_moa_context") and not hasattr(turn_assembly, "_append_moa_context"))
        sig_mismatches = []
        for seam_name, seam_fn in seam_targets:
            orig_fn = getattr(seam_fn, "__true_moa_original__", None)
            if getattr(seam_fn, "__wrapped__", None) is not orig_fn or orig_fn is None or inspect.signature(seam_fn) != inspect.signature(orig_fn):
                sig_mismatches.append(seam_name)
        check("A2b every wrapped seam preserves __wrapped__ and exact original signature",
              not sig_mismatches,
              f"mismatches={sig_mismatches}")

        preset_name = (os.environ.get("TRUE_MOA_TEST_PRESET") or "").strip()
        preset = None
        _raw = None
        if preset_name:
            preset, _raw = moa_loop._resolve_preset_cached(preset_name)
        else:
            moa_cfg = (hermes_cfg.load_config() or {}).get("moa") or {}
            candidates = []
            configured_default = str(moa_cfg.get("default_preset") or "").strip()
            if configured_default:
                candidates.append(configured_default)
            candidates.extend(
                name for name in (moa_cfg.get("presets") or {}) if name != configured_default
            )
            for candidate in candidates:
                try:
                    candidate_preset, candidate_raw = moa_loop._resolve_preset_cached(candidate)
                except Exception:
                    continue
                if any(s.get("enabled", True) for s in (candidate_preset.get("reference_models") or [])):
                    preset_name, preset, _raw = candidate, candidate_preset, candidate_raw
                    break
            if preset is None:
                raise SystemExit(
                    "selftest: no MoA preset carrying an enabled reference model was found; "
                    "set TRUE_MOA_TEST_PRESET or configure moa.presets."
                )
        from hermes_cli.moa_config import _normalize_preset

        preset = _normalize_preset(preset)
        refs = [s for s in (preset.get("reference_models") or []) if s.get("enabled", True)]
        check(f"A3 preset '{preset_name}' carries a reference model", bool(refs),
              ", ".join(moa_loop._slot_label(s) for s in refs))
        first_slot_model = str((refs[0].get("model") if refs else "") or "")

        api_mod = _load_dashboard()
        cases = (
            (_check_outage_and_recovery, (moa_loop, preset_name, aux_client, first_slot_model, original_state)),
            (_check_backup_cascade, (moa_loop, preset_name, preset)),
            (_check_selective_retry, (moa_loop, preset_name, preset)),
            (_check_interrupted_retry, (moa_loop, preset_name, preset)),
            (_check_one_shot_outages, (moa_loop, turn_assembly, turn_api_req, conv_loop)),
            (_check_commands_and_quorum, (moa_loop, preset_name, preset)),
            (_check_native_policy, ()),
            (_check_fallback_siblings, (moa_loop, preset_name, preset)),
            (_check_native_concurrency, (moa_loop, preset_name, preset)),
            (_check_language, (moa_loop, preset_name, preset)),
            (_check_dashboard, (api_mod,)),
            (_check_telemetry, (moa_loop, preset_name, preset)),
            (_check_adaptive_steps, (moa_loop, preset_name)),
            (_check_prefix_trim, (moa_loop,)),
            (_check_sticky_and_empty, (moa_loop, preset_name, preset, hermes_plugins)),
            (_check_smart_controls, (api_mod,)),
            (_check_presets, (moa_loop, turn_assembly, api_mod, preset_name, preset)),
            (_check_strategic, (moa_loop, turn_assembly, api_mod, preset_name, preset)),
            (_check_native_strategic_fail_closed, (api_mod, preset_name, preset)),
            (_check_provider_policies, ()),
            (_check_compatibility, (moa_loop,)),
            (_check_policy_changes, (moa_loop, turn_assembly, turn_api_req, preset_name, preset)),
            (_check_advice_delivery, (moa_loop, turn_assembly, turn_api_req, preset)),
            (_check_worker_limits, ()),
            (_check_turn_identity, (moa_loop, preset_name, preset)),
            (_check_route_changes, (moa_loop, turn_assembly, preset_name, preset)),
            (_check_effective_status, (api_mod, preset_name)),
        )
        for case, args in cases:
            _run_scenario(moa_loop, case, args)
        restored = gate.uninstall()
        check("I1 gate removed cleanly", restored.get("ok") and restored.get("restored") == seam_total,
              str(restored))
        check("I2 core attributes are the stock ones again",
              getattr(moa_loop.MoAChatCompletions._run_fanout, "__true_moa_original__", None) is None
              and getattr(moa_loop.MoAChatCompletions._fanout_cache_key, "__true_moa_original__", None) is None
              and getattr(moa_loop._trim_messages_for_reference, "__true_moa_original__", None) is None
              and getattr(conv_loop.build_api_request, "__true_moa_original__", None) is None)

        _check_profiles(temp_report_dir, moa_loop, config_file_path)
        _check_storage(temp_report_dir)

    finally:
        try:
            gate.uninstall()
            optimize.reset_trackers()
        except Exception as exc:
            CHECKS.append(f"FAIL  cleanup: gate.uninstall failed — {exc}")
            FAILURES.append("cleanup: gate.uninstall")
        try:
            report.REPORT_DIR = orig_report_dir
        except Exception:
            pass

        # Unbind test context while sandbox paths and traps are still active
        try:
            state.bind_context(None)
        except Exception as exc:
            CHECKS.append(f"FAIL  cleanup: context unbind failed — {exc}")
            FAILURES.append("cleanup: context unbind")

        # Check safety: ensure real live files were NEVER modified by tests
        def short_h(h):
            return h[:8] if h else "absent"

        try:
            sha_cfg_after = hashlib.sha256(config_file_path.read_bytes()).hexdigest() if config_file_path.exists() else None
            sha_state_after = hashlib.sha256(live_state_file.read_bytes()).hexdigest() if live_state_file.exists() else None
            cfg_dirty = (sha_cfg_after != sha_cfg_before)
            state_dirty = (sha_state_after != sha_state_before)

            detail_cfg = f"{short_h(sha_cfg_before)}... vs {short_h(sha_cfg_after)}..."
            if cfg_dirty:
                detail_cfg += " [MODIFIED during run — review manually; concurrent Hermes write possible]"
            detail_state = f"{short_h(sha_state_before)}... vs {short_h(sha_state_after)}..."
            if state_dirty:
                detail_state += " [MODIFIED during run — review manually; concurrent Hermes write possible]"

            check("Z1 live config.yaml unmodified by selftest", not cfg_dirty, detail_cfg)
            check("Z2 live state.json unmodified by selftest", not state_dirty, detail_state)
            check("Z3 save_config trap never triggered", trap_hits["n"] == 0, f"{trap_hits['n']} hit(s)")
            plugin_tree_clean = not (PLUGIN_DIR / "state.json").exists() and not (PLUGIN_DIR / "reports").exists()
            check("Z4 plugin source directory stays free of state.json and reports/",
                  plugin_tree_clean,
                  f"state={(PLUGIN_DIR / 'state.json').exists()}, reports={(PLUGIN_DIR / 'reports').exists()}")
        except Exception as exc:
            CHECKS.append(f"FAIL  cleanup: hash verification failed — {exc}")
            FAILURES.append("cleanup: hash verification")

        # Restore original paths and untrap save_config last
        try:
            state.STATE_PATH = orig_state_path
            if orig_save_config is not None:
                hermes_cfg.save_config = orig_save_config
            if orig_get_verdict is not None:
                hermes_plugins.get_moa_fanout_verdict = orig_get_verdict
            if orig_allow_aux is not None:
                hermes_plugins.allow_auxiliary_main_agent_fallback = orig_allow_aux
        except Exception:
            pass

        shutil.rmtree(temp_report_dir, ignore_errors=True)

    print("\n".join(CHECKS))
    print("-" * 64)
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: " + ", ".join(FAILURES))
        return 1
    passed = sum(row.startswith("PASS  ") for row in CHECKS)
    skipped = sum(row.startswith("SKIP  ") for row in CHECKS)
    print(f"{passed} passed, {skipped} skipped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
