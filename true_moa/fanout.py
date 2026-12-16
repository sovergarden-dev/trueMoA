"""Execute advisor batches, keep the session responsive and publish per-attempt accounting."""

from __future__ import annotations

import contextlib
import importlib
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from contextvars import copy_context
from typing import Any

from . import attempts, i18n, optimize, report, routes, state
from .decisions import (
    MoaReferenceOutage,
    _classify_reference_output,
    _FanoutDecisionState,
    _slot_identity,
    invalid_preset,
)
from .runtime import MOA_MODULE

logger = logging.getLogger(__name__)

_SLICE = 0.1
_LIVENESS_TOUCH_INTERVAL_S = 10.0
INTERRUPTED_SENTINEL = "[skipped: interrupted by user]"


def _is_interrupted(agent: Any, outputs: list[tuple[str, str, Any]] | None = None) -> bool:
    if agent is not None and bool(getattr(agent, "_interrupt_requested", False)):
        return True
    if outputs:
        return any(str(text).strip() == INTERRUPTED_SENTINEL for _lbl, text, _acct in outputs)
    return False


def _touch_liveness(agent: Any, description: str) -> None:
    touch = getattr(agent, "_touch_activity", None)
    if callable(touch):
        with contextlib.suppress(Exception):
            touch(description)


def _sleep(seconds: float, agent: Any = None, *, label: str = "", countdown: Callable[[int], None] | None = None) -> str:
    """Wait *seconds*, keeping turn-liveness warm and waking immediately on disable or interrupt."""
    wait_s = max(0.0, float(seconds))
    deadline = time.monotonic() + wait_s
    last_second = math.ceil(wait_s)
    desc = label or "True MoA: waiting on reference retry backoff"
    last_touch = time.monotonic()
    if wait_s > 0.0:
        _touch_liveness(agent, desc)
    while True:
        if not state.enabled():
            return "disabled"
        if agent is not None and bool(getattr(agent, "_interrupt_requested", False)):
            return "interrupted"
        now = time.monotonic()
        if wait_s > 0.0 and (now - last_touch) >= _LIVENESS_TOUCH_INTERVAL_S:
            last_touch = now
            _touch_liveness(agent, desc)
        remaining = deadline - now
        if remaining <= 0:
            return "slept"
        left = math.ceil(remaining)
        if countdown and left != last_second:
            countdown(left)
            last_second = left
        time.sleep(min(_SLICE, remaining))


def _emit_progress(owner: Any, done: int, total: int, label: str) -> None:
    emit = getattr(owner, "_emit", None)
    if not callable(emit):
        return
    try:
        emit("moa.progress", refs_done=done, refs_total=total, label=label)
    except Exception:
        pass


def _sync_facade_merged_outputs(
    facade: Any,
    moa_loop: Any,
    cache_key: Any,
    merged_outputs: list[tuple[str, str, Any]],
    *,
    allow_cache: bool = True,
) -> None:
    """Keep cache, trace and reference metrics coherent after selective slot retries."""
    facade._ref_cache_key = cache_key if allow_cache else None
    facade._ref_cache_outputs = list(merged_outputs) if allow_cache else []
    privacy_mode = getattr(facade, "_privacy_mode", "")
    redact_txt = getattr(moa_loop, "_redact_reference_text", lambda x: x)
    redact_acct = getattr(moa_loop, "_redact_trace_accounting", lambda x: x)
    trace_refs = (
        [(lbl, redact_txt(txt), redact_acct(acct)) for lbl, txt, acct in merged_outputs]
        if privacy_mode
        else list(merged_outputs)
    )
    pending_trace = getattr(facade, "_pending_trace", None)
    if isinstance(pending_trace, dict):
        pending_trace["reference_outputs"] = trace_refs
    try:
        from agent.moa_trace import slot_metrics
        facade._last_reference_metrics = [slot_metrics(acct, lbl, output=txt) for lbl, txt, acct in trace_refs]
    except Exception:
        pass


def _emit_final_fanout_ui(
    facade: Any,
    moa_loop: Any,
    final_outputs: list[tuple[str, str, Any]],
    aggregator: dict[str, Any],
) -> None:
    """Emit advisor answers and the aggregator phase once after retries settle."""
    emit = getattr(facade, "_emit", None)
    if not callable(emit):
        return
    is_failed = getattr(moa_loop, "_is_failed_reference", lambda t: str(t).lstrip().lower().startswith(("[failed:", "[skipped:")))
    redact_txt = getattr(moa_loop, "_redact_reference_text", lambda x: x)
    slot_label_fn = getattr(
        moa_loop, "_slot_label",
        lambda s: f"{s.get('provider')}:{s.get('model')}" if s.get("provider") else str(s.get("model")),
    )
    privacy_mode = getattr(facade, "_privacy_mode", "")
    healthy = [(lbl, txt, acct) for lbl, txt, acct in final_outputs if not is_failed(txt)]
    ref_count = len(healthy)
    for idx, (lbl, txt, _acct) in enumerate(healthy, start=1):
        emit("moa.reference", index=idx, count=ref_count, label=lbl, text=redact_txt(txt) if privacy_mode else txt)
    if ref_count:
        agg_label = slot_label_fn(aggregator)
        emit("moa.phase", phase="aggregator", refs_done=ref_count, refs_total=len(final_outputs), aggregator=agg_label)
        emit("moa.aggregating", aggregator=agg_label, ref_count=ref_count)


def _run_gated_fanout(
    *,
    config: dict[str, Any],
    moa_loop: Any,
    initial_slots: list[dict[str, Any]],
    aggregator: dict[str, Any],
    preset_name: str,
    agent: Any,
    progress_owner: Any,
    run_batch: Callable[[list[dict[str, Any]]], list[tuple[str, str, Any]]],
    on_failure_purge: Callable[[], None] | None = None,
    on_outage_record: Callable[[dict[str, Any]], None] | None = None,
    ref_messages: list[dict[str, Any]] | None = None,
    run_id: str | None = None,
    remaining_calls: Callable[[], int] | None = None,
) -> tuple[list[tuple[str, str, Any]], int, bool]:
    """Shared selective-retry, secondary-cascade, quorum and interruptible-sleep engine."""
    is_failed = getattr(moa_loop, "_is_failed_reference")
    slot_label_fn = getattr(
        moa_loop, "_slot_label",
        lambda s: f"{s.get('provider')}:{s.get('model')}" if s.get("provider") else str(s.get("model")),
    )
    turn = run_id or uuid.uuid4().hex
    invalid = invalid_preset(config, initial_slots, aggregator)
    if invalid:
        if on_failure_purge is not None:
            on_failure_purge()
        report.event("reference_outage", turn=turn, preset=preset_name, failed=[invalid], attempts=0, waited_s=0)
        raise MoaReferenceOutage((invalid,), 0, 0.0)
    decision = _FanoutDecisionState(
        config=config,
        initial_slots=initial_slots,
        aggregator=aggregator,
        preset_name=preset_name,
        slot_label_fn=slot_label_fn,
    )
    # A fallback must not fill two votes, including a vote retained across retries.
    reserved: dict[str, dict[str, Any] | None] = {
        str(slot["model"]).strip().casefold(): None for slot in decision.secondary_chain
    }
    reserved.update({str(slot.get("model", "")).strip().casefold(): slot for slot in decision.slots})
    attempt = 0
    dispatched = 0
    calls_per_slot = [0] * decision.total_slots
    retry_calls = 0
    started = time.monotonic()

    while True:
        if decision.deadline is not None and time.monotonic() >= decision.deadline:
            healthy = sum(item is not None for item in decision.resolved)
            if remaining_calls is not None and healthy:
                report.event("advisor_turn", preset=preset_name, turn=turn, attempts=dispatched, rounds=attempt,
                             retry_calls=retry_calls, healthy=healthy, total=decision.total_slots,
                             outcome="quorum" if healthy >= decision.required_healthy else "halt",
                             elapsed_ms=round((time.monotonic() - started) * 1000))
                return decision.assemble_outputs(), attempt, False
            if on_failure_purge is not None:
                on_failure_purge()
            report.event("reference_outage", turn=turn, preset=preset_name, failed=["elapsed_budget"], attempts=dispatched)
            raise MoaReferenceOutage(("elapsed_budget",), dispatched, time.monotonic() - started, budget_capped=True)
        if _is_interrupted(agent):
            if on_failure_purge is not None:
                on_failure_purge()
            report.event("gate_interrupted", turn=turn, preset=preset_name, attempt=attempt + 1)
            raise InterruptedError("MoA reference fan-out interrupted by user")

        if attempt and (request := routes.pending.get()) is not None:
            request.verify(agent)
        before = list(decision.pending_indices)
        batch_slots = [decision.slots[i] for i in before]
        active = [s for s in batch_slots if not decision.cooldown_s or not attempts.cooldowns.remaining(_slot_identity(s))]
        advisor_mode = "strategic" if config.get("advisor_mode") == "strategic" else "classic"
        batch_start = time.monotonic()
        attempt_ids: dict[int, str] = {}
        try:
            dispatched_slots: dict[str, tuple[int, int, bool, str]] = {}
            for index, slot in zip(before, batch_slots, strict=True):
                if slot in active:
                    aid = uuid.uuid4().hex
                    attempt_ids[index] = aid
                    dispatched_slots[slot_label_fn(slot)] = (
                        index, calls_per_slot[index] + 1, slot != decision.primary_slots[index], aid,
                    )
            interrupted = _interrupted_recorder(preset_name, turn, dispatched_slots, advisor_mode=advisor_mode)
            with attempts.capture(aggregator, config, decision.deadline, reserved) as batch:
                batch.interrupted = interrupted
                raw = iter(run_batch(active) if active else [])
                batch_outputs = [
                    next(raw, (slot_label_fn(s), "[failed: missing response]", None)) if s in active
                    else (slot_label_fn(s), "[failed: advisor cooling down]", None)
                    for s in batch_slots
                ]
        except InterruptedError:
            if on_failure_purge:
                on_failure_purge()
            raise
        except Exception as exc:
            if on_failure_purge:
                on_failure_purge()
            report.event("reference_outage", preset=preset_name, turn=turn, attempts=dispatched + 1,
                         failed=["advisor_batch"], error_type=type(exc).__name__)
            raise MoaReferenceOutage(("advisor_batch",), dispatched + 1, time.monotonic() - started) from exc
        batch_ms = round((time.monotonic() - batch_start) * 1000)

        if _is_interrupted(agent, batch_outputs):
            for label, text, accounting in batch_outputs:
                if text != INTERRUPTED_SENTINEL:
                    interrupted(label, accounting)
            if on_failure_purge is not None:
                on_failure_purge()
            report.event("gate_interrupted", turn=turn, preset=preset_name, attempt=attempt + 1)
            raise InterruptedError("MoA reference fan-out interrupted by user")

        expired = decision.deadline is not None and time.monotonic() >= decision.deadline
        guard_empty = bool(config.get("guard_empty_responses", True))
        batch_items: list[tuple[str, str, Any, bool]] = []
        delays: dict[int, float] = {}
        batch_called = False
        retry_batch = False
        for slot_idx, slot, out in zip(before, batch_slots, batch_outputs, strict=True):
            lbl, txt, acct = out
            sample = batch.samples.get(id(slot), attempts.Sample())
            if sample.status_code and is_failed(txt):
                txt = f"[failed: HTTP {sample.status_code} {sample.error_detail or txt}]"
            if sample.retry_after:
                delays[slot_idx] = sample.retry_after
            item_fail, rejected_empty = _classify_reference_output(
                lbl,
                txt,
                explicit_failed=False,
                is_failed_fn=is_failed,
                guard_empty=guard_empty,
                preset_name=preset_name,
            )
            if slot in active and txt != "[failed: true_moa_context_limit]":
                batch_called = True
                calls_per_slot[slot_idx] += 1
                retry = calls_per_slot[slot_idx] > 1
                retry_calls += int(retry)
                outcome = "empty" if rejected_empty else "failed" if item_fail else "ok"
                if sample.late or (expired and sample.elapsed_ms is None):
                    outcome = "late"
                    item_fail = True
                    txt = "[failed: late advisor response]"
                    out = (lbl, txt, acct)
                if interrupted.claim(slot_label_fn(slot)):
                    _emit_reference_telemetry(
                        preset_name=preset_name, slot_idx=slot_idx, output=out, ref_messages=ref_messages or [],
                        latency_ms=sample.elapsed_ms if sample.elapsed_ms is not None else batch_ms,
                        measured=sample.elapsed_ms is not None, facade_id=id(progress_owner) if progress_owner else 0,
                        outcome=outcome, retry_batch=retry and not retry_batch,
                        turn=turn, attempt=calls_per_slot[slot_idx], status_code=sample.status_code,
                        backup=slot != decision.primary_slots[slot_idx],
                        advisor_mode=advisor_mode, attempt_id=attempt_ids.get(slot_idx, uuid.uuid4().hex),
                    )
                retry_batch = retry_batch or retry
                if decision.cooldown_s and outcome != "late":
                    if not item_fail:
                        attempts.cooldowns.update(_slot_identity(slot), 0)
                    elif decision.failures[slot_idx] + 1 >= decision.fallback_trigger:
                        attempts.cooldowns.update(_slot_identity(slot), max(decision.cooldown_s, sample.retry_after))
            if rejected_empty:
                sentinel_txt = "[failed: empty or refusal advisor response]"
                batch_items.append((lbl, sentinel_txt, (lbl, sentinel_txt, acct), True))
            else:
                batch_items.append((lbl, txt, out, item_fail))
        dispatched += int(batch_called)
        step = decision.evaluate_batch(batch_items, attempt_num=attempt + 1, retry_delays=delays,
                                      remaining_calls=remaining_calls() if remaining_calls else None)
        if step["action"] != "retry":
            report.event("advisor_turn", preset=preset_name, turn=turn, attempts=dispatched, rounds=attempt + 1,
                         retry_calls=retry_calls,
                         healthy=sum(item is not None for item in decision.resolved), total=decision.total_slots,
                         outcome="halt" if step["action"] in ("partial", "abort") else "quorum" if step["quorum"] else "accepted",
                         elapsed_ms=round((time.monotonic() - started) * 1000))

        if step["action"] in ("accept", "partial"):
            if step["quorum"]:
                if on_failure_purge is not None:
                    on_failure_purge()
                report.event(
                    "quorum_accepted",
                    preset=preset_name,
                    healthy=step["healthy"],
                    total=decision.total_slots,
                    failed=step["failed"],
                )
            return list(step["outputs"]), attempt, bool(step["allow_cache"])

        if on_failure_purge is not None:
            on_failure_purge()

        if step["action"] == "abort":
            waited = time.monotonic() - started
            effective_labels = list(step["failed"])
            budget_capped = bool(step["budget_capped"])
            forbidden = bool(step.get("forbidden"))
            outage = {
                "labels": effective_labels,
                "attempts": dispatched,
                "waited_s": round(waited, 1),
                "preset": preset_name,
                "budget_capped": budget_capped,
                "forbidden": forbidden,
                "ladder": list(decision.ladder),
                "fallback_activated": decision.fallback_activated,
                "switched_from": list(decision.switched_from),
            }
            if on_outage_record is not None:
                on_outage_record(outage)
            report.event(
                "reference_outage",
                turn=turn, preset=preset_name,
                failed=effective_labels,
                attempts=dispatched,
                waited_s=round(waited, 1),
                budget_capped=budget_capped,
            )
            logger.error(
                "true-moa: reference outage holds the turn — %s failed %d attempt(s) over %.0fs%s",
                ", ".join(effective_labels), dispatched, waited,
                " (budget reached)" if budget_capped else "",
            )
            raise MoaReferenceOutage(
                tuple(effective_labels),
                dispatched,
                waited,
                ladder=list(decision.ladder),
                budget_capped=budget_capped,
                forbidden=forbidden,
            )

        attempt += 1
        if not batch_called and not step["delay_s"]:
            continue
        sleep_state = _wait_for_retry(decision, step, attempt, turn, agent, progress_owner, i18n.active_language(config))
        if sleep_state == "disabled":
            logger.warning("true-moa: gate disabled during reference retry — standing down")
            report.event("gate_stood_down", preset=preset_name)
            fallback_by_pos = dict(zip(before, batch_outputs, strict=True))
            stood_down_outputs = [
                item
                for i in range(decision.total_slots)
                if (item := decision.resolved[i] or fallback_by_pos.get(i)) is not None
            ]
            return stood_down_outputs, attempt, False
        if sleep_state == "interrupted":
            if on_failure_purge is not None:
                on_failure_purge()
            report.event("gate_interrupted", turn=turn, preset=preset_name, attempt=attempt)
            raise InterruptedError("MoA reference retry interrupted by user")


def _wait_for_retry(
    decision: _FanoutDecisionState, step: dict[str, Any], attempt: int, turn: str, agent: Any, owner: Any, lang: str,
) -> str:
    delay = float(step["delay_s"])
    retry_after = float(step.get("retry_after_s", 0))
    failed = list(step["failed"])
    total = len(decision.ladder)
    report.event("reference_retry", turn=turn, preset=decision.preset_name, failed=failed, attempt=attempt, scheduled=True,
                 delay_s=delay, retry_after_s=retry_after)
    logger.warning("true-moa: reference %s failed — retry %d/%d in %.0fs (aggregator held)",
                   ", ".join(failed), attempt, total, delay)
    if step.get("switched_to"):
        switched = i18n.msg("progress_switched", lang=lang, secondary=", ".join(step["switched_to"]))
        _emit_progress(owner, int(step["healthy"]), decision.total_slots, switched)

    def show_wait(remaining: float) -> None:
        key = "progress_retry_after" if retry_after and retry_after >= delay else "progress_retry"
        progress = i18n.msg(key, lang=lang, delay=remaining, models=", ".join(failed), attempt=attempt, total=total)
        _emit_progress(owner, int(step["healthy"]), decision.total_slots, progress)

    show_wait(delay)
    started = time.monotonic()
    result = _sleep(delay, agent=agent, label=f"True MoA: retry {attempt}/{total} backoff ({delay:g}s)",
                    countdown=show_wait if owner is not None else None)
    elapsed = max(0.0, time.monotonic() - started)
    decision.waited_s += elapsed
    report.event("reference_wait", turn=turn, preset=decision.preset_name, attempt=attempt,
                 actual_ms=round(elapsed * 1000), wait_result=result)
    return result


class _InterruptedRecorder:
    def __init__(
        self, preset: str, turn: str, pending: dict[str, tuple[int, int, bool, str]], *, advisor_mode: str = "classic",
    ) -> None:
        self._preset = preset
        self._turn = turn
        self._pending = pending
        self._advisor_mode = advisor_mode
        self._lock = threading.Lock()
        self._context = copy_context()
        self._retry_recorded = False

    def claim(self, label: str) -> bool:
        with self._lock:
            return self._pending.pop(label, None) is not None

    def __call__(self, label: str, accounting: Any) -> bool:
        with self._lock:
            slot = self._pending.pop(label, None)
            if slot is None:
                return False
            index, attempt, backup, attempt_id = slot
            retry_batch = attempt > 1 and not self._retry_recorded
            self._retry_recorded |= retry_batch
        tokens = report.measured_usage(getattr(accounting, "usage", None))
        price = report.known_price(getattr(accounting, "cost_status", None), getattr(accounting, "cost_usd", None))
        self._context.copy().run(
            report.event, "reference_call", preset=self._preset, label=label, turn=self._turn, slot_index=index,
            attempt=attempt, backup=backup, retry_batch=retry_batch, outcome="late", latency_source="unknown",
            advisor_mode=self._advisor_mode, role="advisor", attempt_id=attempt_id,
            usage_reported=report.has_tokens(tokens), **tokens, **price,
        )
        return True


def _interrupted_recorder(
    preset: str, turn: str, pending: dict[str, tuple[int, int, bool, str]], *, advisor_mode: str = "classic",
) -> _InterruptedRecorder:
    return _InterruptedRecorder(preset, turn, pending, advisor_mode=advisor_mode)


def wrap_interrupted(original: Callable[..., Any]) -> Callable[..., Any]:
    def settle(futures: Any, results: Any, reference_models: Any, late_accounting_sink: Any) -> Any:
        batch = attempts.current_batch.get()
        if batch is None or batch.config.get("advisor_mode") == "strategic" or batch.interrupted is None:
            return original(futures, results, reference_models, late_accounting_sink)
        record = batch.interrupted

        def late(label: str, accounting: Any) -> None:
            if record(label, accounting) and late_accounting_sink is not None:
                late_accounting_sink(label, accounting)

        return original(futures, results, reference_models, late)

    return settle


def _emit_reference_telemetry(
    *, preset_name: str, slot_idx: int, output: tuple[str, str, Any], ref_messages: list[dict[str, Any]],
    latency_ms: int, measured: bool, facade_id: int, outcome: str, turn: str, attempt: int, status_code: int | None,
    backup: bool, retry_batch: bool, advisor_mode: str = "classic", attempt_id: str = "",
) -> None:
    scope_key = f"{preset_name}:f{facade_id}" if facade_id else preset_name
    lbl, _, acct = output
    usage_dict = report.measured_usage(getattr(acct, "usage", None))
    sent_msgs = getattr(acct, "messages", None) if acct is not None else None
    msg_list = list(sent_msgs) if isinstance(sent_msgs, list) else list(ref_messages)
    prov_name = str(getattr(acct, "provider", "") or "") if acct is not None else ""
    mod_name = str(getattr(acct, "model", "") or "") if acct is not None else ""
    model_key = f"{prov_name}:{mod_name}" if prov_name and mod_name else lbl
    tel = optimize.PREFIX_TRACKER.observe(
        preset=preset_name,
        label=lbl,
        model_key=model_key,
        messages=msg_list,
        usage=usage_dict,
        latency_ms=latency_ms,
        slot_index=slot_idx,
        scope_key=scope_key,
    )
    price = report.known_price(getattr(acct, "cost_status", None), getattr(acct, "cost_usd", None))
    report.event(
        "reference_call", **tel, turn=turn, attempt=attempt, outcome=outcome, backup=backup, retry_batch=retry_batch,
        status_code=status_code, latency_source="worker" if measured else "batch",
        advisor_mode=advisor_mode, role="advisor", attempt_id=attempt_id or uuid.uuid4().hex,
        usage_reported=report.has_tokens(usage_dict), **price,
    )


def _wrap_run_fanout(original: Callable[..., Any]) -> Callable[..., Any]:
    def _run_fanout(
        self: Any,
        preset: dict[str, Any],
        ref_messages: list[dict[str, Any]],
        reference_models: list[dict[str, Any]],
        aggregator: dict[str, Any],
        aggregator_temperature: Any,
        cache_key: Any,
    ) -> Any:
        config = state.for_preset(self.preset_name)
        if not config["enabled"]:
            self._true_moa_pending_adaptive = None
            return original(self, preset, ref_messages, reference_models, aggregator,
                            aggregator_temperature, cache_key)

        moa_loop: Any = importlib.import_module(MOA_MODULE)
        preset_name = str(getattr(self, "preset_name", "") or "")
        pending_adaptive_entry = getattr(self, "_true_moa_pending_adaptive", None)
        self._true_moa_pending_adaptive = None

        def _purge_cache() -> None:
            self._ref_cache_key = None
            self._ref_cache_outputs = []
            self._true_moa_cache_poisoned = True

        def _record_outage(outage: dict[str, Any]) -> None:
            self._true_moa_outage = outage

        orig_emit = getattr(self, "_emit", None)
        had_instance_emit = "_emit" in getattr(self, "__dict__", {})

        def _progress_only_emit(event_name: str, **kwargs: Any) -> None:
            if event_name == "moa.progress" and callable(orig_emit):
                orig_emit(event_name, **kwargs)

        if callable(orig_emit):
            self._emit = _progress_only_emit

        def run_batch(slots: list[dict[str, Any]]) -> Any:
            return original(self, preset, ref_messages, slots, aggregator, aggregator_temperature, cache_key)

        try:
            final_outputs, attempts_used, allow_cache = _run_gated_fanout(
                config=config,
                moa_loop=moa_loop,
                initial_slots=reference_models,
                aggregator=aggregator,
                preset_name=preset_name,
                agent=getattr(self, "_agent", None),
                progress_owner=self,
                run_batch=run_batch,
                ref_messages=ref_messages,
                on_failure_purge=_purge_cache,
                on_outage_record=_record_outage,
            )
        finally:
            if callable(orig_emit):
                if had_instance_emit:
                    self._emit = orig_emit
                else:
                    self.__dict__.pop("_emit", None)

        self._true_moa_outage = None
        self._true_moa_cache_poisoned = not allow_cache
        pending_snap = (
            pending_adaptive_entry[1]
            if isinstance(pending_adaptive_entry, tuple) and len(pending_adaptive_entry) == 2
            else None
        )
        if allow_cache and isinstance(pending_snap, dict):
            optimize.ADAPTIVE_TRACKER.mark_refreshed(id(self), pending_snap)
        if not allow_cache or attempts_used > 0 or len(final_outputs) != len(getattr(self, "_ref_cache_outputs", []) or []):
            _sync_facade_merged_outputs(self, moa_loop, cache_key, final_outputs, allow_cache=allow_cache)
        _emit_final_fanout_ui(self, moa_loop, final_outputs, aggregator)
        return final_outputs

    return _run_fanout
