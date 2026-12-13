"""Install and verify the Hermes integration and route native plugin events."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import logging
import re
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import attempts, cache, delivery, fanout, optimize, report, runtime, state
from .decisions import (
    MoaReferenceOutage,
    _classify_reference_output,
    _FanoutDecisionState,
    _policy,
    invalid_preset,
)
from .decisions import is_non_retryable_failure as is_non_retryable_failure

logger = logging.getLogger(__name__)

PLUGIN_VERSION = "1.8.0"
TARGET_CORE = ">=0.23.0"

_MOA_MODULE = runtime.MOA_MODULE
_AUX_MODULE = "agent.auxiliary_client"
_TURN_API_REQ_MODULE = "agent.turn_api_request"
_ASSEMBLY_MODULE = "agent.turn_request_assembly"
_MAX_VERDICT_STATES = 64
_MAX_AUX_PENDING = 128

# name -> (attribute, required parameter names in order). Verified before patching.
_TARGETS: dict[str, tuple[str, tuple[str, ...]]] = {
    "moa.prepare": ("prepare", ("self", "messages")),
    "moa.create": ("create", ("self",)),
    "moa._run_fanout": (
        "_run_fanout",
        ("self", "preset", "ref_messages", "reference_models", "aggregator",
         "aggregator_temperature", "cache_key"),
    ),
    "moa._build_guidance": (
        "_build_guidance",
        ("self", "reference_outputs", "aggregator", "degraded_reference_policy"),
    ),
    "moa._fanout_cache_key": (
        "_fanout_cache_key",
        ("self", "preset", "ref_messages", "reference_models"),
    ),
    "moa._trim_messages_for_reference": (
        "_trim_messages_for_reference",
        ("messages", "slot", "runtime"),
    ),
    "moa.aggregate_moa_context": (
        "aggregate_moa_context",
        ("user_prompt", "api_messages", "reference_models", "aggregator"),
    ),
    "assembly.build_api_request": (
        "build_api_request",
        ("agent", "api_messages", "_moa_prepared_request"),
    ),
    "aux._try_main_agent_model_fallback": (
        "_try_main_agent_model_fallback",
        ("failed_provider", "task", "reason", "failed_model", "failed_base_url", "failure_scope"),
    ),
}

_lock = runtime.registry.lock
_token = object()
_native_mode_active = False
_verdict_turn_state: dict[str, Any] = {}
_aux_pending_msgs: dict[str, list[dict[str, Any]]] = {}
_compat: dict[str, Any] = {
    "ok": False,
    "installed": False,
    "mode": "in_process",
    "core_version": "",
    "plugin_version": PLUGIN_VERSION,
    "checked": [],
    "missing": [],
    "error": "",
}


def _core_version() -> str:
    """Identity of the running core, read from its own install stamp."""
    try:
        spec = importlib.util.find_spec("hermes_cli")
        root = Path(spec.origin).resolve().parent.parent if spec and spec.origin else None
    except Exception:
        root = None
    if root is not None:
        for stamp_path in (root / "install-stamp.json", root.parent / "install-stamp.json"):
            try:
                data = json.loads(stamp_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            display = str(data.get("displayVersion") or data.get("baseVersion") or "")
            if display:
                return display
        try:
            text = (root / "hermes_cli" / "__init__.py").read_text(encoding="utf-8", errors="replace")
            match = re.search(r'__release_date__\s*=\s*"([^"]+)"', text)
            if match:
                return f"release {match.group(1)}"
        except OSError:
            pass
    return "unknown"


def _signature_problem(target: Any, wrapper: Any, expected: tuple[str, ...]) -> str:
    try:
        core = inspect.signature(target).parameters
        adapter = inspect.signature(wrapper).parameters
    except (TypeError, ValueError) as exc:
        return f"signature unavailable ({exc})"
    missing = [name for name in expected if name not in core]
    if missing:
        return f"missing parameter(s) {missing}"
    positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    adapter_positions = [p.name for p in adapter.values() if p.kind in positional]
    core_positions = [p.name for p in core.values() if p.kind in positional]
    if core_positions[:len(adapter_positions)] != adapter_positions:
        return f"parameter order changed from {adapter_positions} to {core_positions}"
    accepts_keywords = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in adapter.values())
    accepts_positions = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in adapter.values())
    for name, param in core.items():
        if name in adapter or param.default != inspect.Parameter.empty:
            continue
        if param.kind in positional and not accepts_positions:
            return f"unsupported positional parameter {name}"
        if param.kind == inspect.Parameter.KEYWORD_ONLY and not accepts_keywords:
            return f"unsupported keyword parameter {name}"
    return ""


def _wrap_build_api_request(original: Callable[..., Any]) -> Callable[..., Any]:
    def build_api_request(agent: Any, **kwargs: Any) -> Any:
        receipt = getattr(agent, "_true_moa_oneshot", None)
        turn_id = kwargs.get("turn_id") or getattr(agent, "_current_turn_id", None)
        if receipt is not None and receipt.turn_id and turn_id and receipt.turn_id != turn_id:
            agent._true_moa_oneshot = receipt = None
        if receipt is not None:
            receipt.turn_id = receipt.turn_id or turn_id
            receipt.verify(kwargs.get("api_messages"), _policy(state.for_preset(receipt.preset_name)))
        if getattr(agent, "provider", None) == "moa" and state.enabled():
            prepared = kwargs.get("_moa_prepared_request")
            if not isinstance(prepared, dict) or _live_bindings()[1]:
                raise MoaReferenceOutage(("inactive_gate",), 0, 0.0)
            delivery._verify_prepared(prepared, agent)
        built = original(agent, **kwargs)
        if receipt is not None:
            payload = built.api_kwargs
            receipt.verify(payload.get("messages", payload.get("input")), _policy(state.for_preset(receipt.preset_name)))
        return built

    return build_api_request


def _wrap_model_fallback(original: Callable[..., Any]) -> Callable[..., Any]:
    def _try_main_agent_model_fallback(
        failed_provider: str,
        task: str | None = None,
        reason: str = "error",
        failed_model: str | None = None,
        failed_base_url: str = "",
        failure_scope: Any = None,
    ) -> Any:
        batch = attempts.current_batch.get()
        config = batch.config if batch else state.load()
        if config["enabled"] and config["block_aggregator_fallback"] and task == "moa_reference":
            report.event(
                "aggregator_fallback_blocked",
                failed_provider=failed_provider,
                failed_model=failed_model or "",
                reason=reason,
            )
            logger.warning(
                "true-moa: refused main-agent fallback for moa_reference (%s/%s, %s) — "
                "the aggregator does not answer for a reference",
                failed_provider, failed_model or "?", reason,
            )
            return None, None, ""
        return original(
            failed_provider, task=task, reason=reason, failed_model=failed_model,
            failed_base_url=failed_base_url, failure_scope=failure_scope,
        )

    return _try_main_agent_model_fallback


_NATIVE_OPT_SEAMS: tuple[str, ...] = ("moa._fanout_cache_key", "moa._trim_messages_for_reference")


_SUPPORT: dict[str, tuple[str, tuple[str, ...]]] = {
    "assembly._append_moa_context": ("_append_moa_context", ("agent", "moa_config")),
    "aux._try_configured_fallback_chain": ("_try_configured_fallback_chain", ("task",)),
    "aux._try_main_fallback_chain": ("_try_main_fallback_chain", ("task",)),
    "aux._try_payment_fallback": ("_try_payment_fallback", ("task",)),
    "moa._run_reference": ("_run_reference", ("slot",)),
    "moa.call_llm": ("call_llm", ()),
}
_PROBES = {"moa._run_reference", "moa.call_llm"}


def _owners() -> dict[str, Any]:
    moa = sys.modules.get(_MOA_MODULE)
    facade = getattr(moa, "MoAChatCompletions", None)
    return {
        "moa.prepare": facade,
        "moa.create": facade,
        "moa._run_fanout": facade,
        "moa._build_guidance": facade,
        "moa._fanout_cache_key": facade,
        "moa._trim_messages_for_reference": moa,
        "moa.aggregate_moa_context": moa,
        "assembly.build_api_request": sys.modules.get(_TURN_API_REQ_MODULE),
        "assembly._append_moa_context": sys.modules.get(_ASSEMBLY_MODULE),
        "aux._try_main_agent_model_fallback": sys.modules.get(_AUX_MODULE),
        "aux._try_configured_fallback_chain": sys.modules.get(_AUX_MODULE),
        "aux._try_main_fallback_chain": sys.modules.get(_AUX_MODULE),
        "aux._try_payment_fallback": sys.modules.get(_AUX_MODULE),
        "moa._run_reference": moa,
        "moa.call_llm": moa,
    }


def _apply_seams(target_keys: tuple[str, ...]) -> tuple[list[str], list[str], list[str], str]:
    checked = list(target_keys)
    missing: list[str] = []
    native = target_keys == _NATIVE_OPT_SEAMS
    try:
        importlib.import_module(_MOA_MODULE)
        if not native:
            for module in (_AUX_MODULE, _TURN_API_REQ_MODULE, _ASSEMBLY_MODULE):
                importlib.import_module(module)
    except Exception as exc:
        return checked, [], missing, f"import failed: {exc}"

    owners = _owners()
    factories = {
        "moa.prepare": delivery._wrap_prepare,
        "moa.create": delivery._wrap_create,
        "moa._run_fanout": fanout._wrap_run_fanout,
        "moa._build_guidance": delivery._wrap_build_guidance,
        "moa._fanout_cache_key": cache._wrap_fanout_cache_key,
        "moa._trim_messages_for_reference": cache._wrap_trim_messages_for_reference,
        "moa.aggregate_moa_context": delivery._wrap_aggregate_moa_context,
        "assembly.build_api_request": _wrap_build_api_request,
        "assembly._append_moa_context": delivery._wrap_append_context,
        "aux._try_main_agent_model_fallback": _wrap_model_fallback,
        "aux._try_configured_fallback_chain": attempts.protect_route,
        "aux._try_main_fallback_chain": attempts.protect_route,
        "aux._try_payment_fallback": attempts.protect_route,
        "moa._run_reference": attempts.wrap_reference,
        "moa.call_llm": attempts.wrap_call,
    }
    selected = {key: _TARGETS[key] for key in target_keys}
    if not native:
        selected.update(_SUPPORT)
    bindings: dict[str, runtime.Binding] = {}
    for key, (name, expected) in selected.items():
        owner = owners[key]
        current = getattr(owner, name, None)
        if current is None and key in _SUPPORT and key.startswith("aux."):
            continue
        if not callable(current):
            missing.append(f"{key} (attribute absent)")
            continue
        original = runtime.registry.original(key, current)
        problem = _signature_problem(original, factories[key](original), expected)
        if problem or getattr(original, "__true_moa_original__", None) is not None:
            missing.append(f"{key} ({problem or 'foreign wrapper'})")
            continue
        bindings[key] = (owner, name, original, factories[key])
    if missing:
        return checked, [], missing, "Hermes hooks differ from the verified layout"
    try:
        runtime.registry.attach(_token, __package__ or "true_moa", bindings)
    except Exception as exc:
        return checked, [], missing, f"patch failed: {exc}"
    return checked, list(target_keys), [], ""


def _live_bindings() -> tuple[list[str], list[str]]:
    with _lock:
        owners = _owners()
        keys = _NATIVE_OPT_SEAMS if _native_mode_active else tuple(_TARGETS)
        active = [key for key in keys if runtime.registry.active(_token, key, owners[key])]
        missing = [key for key in keys if key not in active]
        if not _native_mode_active:
            for key, (name, _) in _SUPPORT.items():
                if key in _PROBES:
                    continue
                if key.startswith("aux.") and not hasattr(owners[key], name):
                    continue
                if not runtime.registry.active(_token, key, owners[key]):
                    missing.append(key)
        return active, missing


def install(force: bool = False) -> dict[str, Any]:
    global _compat
    with _lock:
        if _native_mode_active:
            if force:
                _, wrapped, _, error = _apply_seams(_NATIVE_OPT_SEAMS)
                hooks = [v for v in _compat["wrapped"] if v.startswith("hook:")]
                _compat.update(wrapped=hooks + wrapped, opt_seams_degraded=bool(error), opt_seams_error=error)
            return dict(_compat)
        if not force and _compat.get("installed") and not _live_bindings()[1]:
            return dict(_compat)
        checked, wrapped, missing, error = _apply_seams(tuple(_TARGETS))
        _compat = {
            "ok": not error, "installed": not error, "mode": "in_process",
            "core_version": _core_version(), "plugin_version": PLUGIN_VERSION, "target_core": TARGET_CORE,
            "checked": checked, "wrapped": wrapped, "missing": missing, "error": error,
        }
        if error:
            report.event("gate_install_failed", core_version=_compat["core_version"], missing=missing)
            logger.warning("true-moa: cannot apply gate (%s) — %s", error, missing)
        else:
            report.event("gate_installed", core_version=_compat["core_version"], plugin_version=PLUGIN_VERSION,
                         wrapped=wrapped, enabled=state.enabled())
        return dict(_compat)


def native_hooks_supported() -> bool:
    """True when the running Hermes core exposes PR #157214's official MoA hooks."""
    try:
        plugins_mod = importlib.import_module("hermes_cli.plugins")
        valid = set(getattr(plugins_mod, "VALID_HOOKS", ()))
        return {"moa_fanout_verdict", "auxiliary_fallback_policy"}.issubset(valid)
    except Exception:
        return False


def _aux_call_key(kwargs: dict[str, Any]) -> str:
    req_id = str(kwargs.get("api_request_id") or "").strip()
    if req_id:
        return req_id
    return f"t{threading.get_ident()}:{kwargs.get('provider') or ''}:{kwargs.get('model') or ''}"


def handle_pre_auxiliary_call(**kwargs: Any) -> None:
    """Capture outgoing ``moa_reference`` messages for native-mode prefix diagnosis."""
    if str(kwargs.get("aux_task") or "") != "moa_reference":
        return
    if not state.load()["enabled"]:
        return
    key = _aux_call_key(kwargs)
    msgs = [dict(m) if isinstance(m, dict) else m for m in (kwargs.get("request_messages") or [])]
    with _lock:
        while len(_aux_pending_msgs) >= _MAX_AUX_PENDING:
            _aux_pending_msgs.pop(next(iter(_aux_pending_msgs)), None)
        _aux_pending_msgs[key] = msgs


def handle_post_auxiliary_call(**kwargs: Any) -> None:
    """Record per-reference token, cache, latency, and miss-cause telemetry in native mode."""
    if str(kwargs.get("aux_task") or "") != "moa_reference":
        return
    key = _aux_call_key(kwargs)
    with _lock:
        msg_list = _aux_pending_msgs.pop(key, None) or []
    if kwargs.get("streaming"):
        return
    if not state.load()["enabled"]:
        return
    raw_usage = kwargs.get("usage")

    def _u(field: str, fallback: str = "") -> int:
        if raw_usage is None:
            return 0
        val = raw_usage.get(field) if isinstance(raw_usage, dict) else getattr(raw_usage, field, None)
        if not val and fallback:
            val = raw_usage.get(fallback) if isinstance(raw_usage, dict) else getattr(raw_usage, fallback, None)
        return int(val or 0)

    usage_dict = {
        "input_tokens": _u("input_tokens", "prompt_tokens"),
        "cache_read_tokens": _u("cache_read_tokens"),
        "cache_write_tokens": _u("cache_write_tokens"),
        "output_tokens": _u("output_tokens"),
        "reasoning_tokens": _u("reasoning_tokens"),
    }
    provider = str(kwargs.get("provider") or "")
    model = str(kwargs.get("model") or "")
    model_key = f"{provider}:{model}" if provider and model else (model or "unknown")
    session_id = str(kwargs.get("session_id") or "").strip()
    scope_key = f"{session_id}|{model_key}" if session_id else f"moa|{model_key}"
    duration = kwargs.get("api_duration")
    latency_ms = None
    if isinstance(duration, (float, int)) and 0 <= duration < float("inf"):
        latency_ms = round(duration * 1000)
    tel = optimize.PREFIX_TRACKER.observe(
        preset="moa",
        label=model_key,
        model_key=model_key,
        messages=msg_list,
        usage=usage_dict,
        latency_ms=latency_ms or 0,
        slot_index=0,
        scope_key=scope_key,
    )
    report.event("reference_call", **tel, outcome="failed" if kwargs.get("error") is not None else "ok",
                 latency_source="worker" if latency_ms is not None else "unknown",
                 **report.known_price(kwargs.get("cost_status"), kwargs.get("cost_usd")))


def handle_auxiliary_fallback_policy(
    *,
    task: str | None = None,
    failed_provider: str = "",
    failed_model: str | None = None,
    reason: str = "error",
    preset_name: str | None = None,
    **_kwargs: Any,
) -> bool | None:
    """Official ``auxiliary_fallback_policy`` hook handler (PR #157214)."""
    config = state.for_preset(preset_name)
    if config["enabled"] and config["block_aggregator_fallback"] and task == "moa_reference":
        report.event(
            "aggregator_fallback_blocked",
            failed_provider=failed_provider,
            failed_model=failed_model or "",
            reason=reason,
        )
        return False
    return None


def _verdict_session_key(preset_name: str | None, preset_config: dict[str, Any] | None, kwargs: dict[str, Any]) -> str:
    explicit = kwargs.get("turn_id") or kwargs.get("api_request_id") or kwargs.get("session_id")
    if explicit:
        return f"{preset_name or 'oneshot'}:{explicit}"
    tid = threading.get_ident()
    if preset_config is not None:
        return f"{preset_name or 'oneshot'}:t{tid}:cfg-{id(preset_config)}"
    return f"{preset_name or 'oneshot'}:t{tid}"


def handle_moa_fanout_verdict(
    *,
    preset_name: str | None = None,
    preset_config: dict[str, Any] | None = None,
    aggregator: dict[str, Any] | None = None,
    active_slots: list[dict[str, Any]] | None = None,
    reference_outputs: list[dict[str, Any]] | None = None,
    attempt: int = 1,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """Official ``moa_fanout_verdict`` hook handler (PR #157214) backed by ``_FanoutDecisionState``."""
    if not preset_name and preset_config:
        preset_name = state.one_shot_preset(preset_config)
    config = state.for_preset(preset_name)
    if not config["enabled"]:
        return None
    outputs = list(reference_outputs or [])
    slots = [dict(s) for s in (active_slots or [])]
    if not outputs:
        with _lock:
            _verdict_turn_state.pop(_verdict_session_key(preset_name, preset_config, kwargs), None)
        return {"action": "abort", "message": str(MoaReferenceOutage(("insufficient_advisors",), attempt, 0))}

    slot_label_fn = lambda s: f"{s.get('provider')}:{s.get('model')}" if s.get("provider") else str(s.get("model"))  # noqa: E731
    is_failed_txt = lambda t: str(t).lstrip().lower().startswith(("[failed:", "[skipped:"))  # noqa: E731
    preset_tag = str(preset_name or "oneshot")
    key = _verdict_session_key(preset_name, preset_config, kwargs)

    with _lock:
        if attempt <= 1 or key not in _verdict_turn_state:
            while len(_verdict_turn_state) >= _MAX_VERDICT_STATES:
                _verdict_turn_state.pop(next(iter(_verdict_turn_state)), None)
            seed_slots = slots if len(slots) >= len(outputs) else [
                slots[i] if i < len(slots) else {"provider": "unknown", "model": f"slot-{i}"}
                for i in range(len(outputs))
            ]
            invalid = invalid_preset(config, seed_slots, aggregator)
            if invalid:
                _verdict_turn_state.pop(key, None)
                return {"action": "abort", "message": str(MoaReferenceOutage((invalid,), attempt, 0))}
            _verdict_turn_state[key] = _FanoutDecisionState(
                config=config,
                initial_slots=seed_slots,
                aggregator=aggregator,
                preset_name=preset_tag,
                slot_label_fn=slot_label_fn,
                apply_sticky_initial=False,
            )
        decision: _FanoutDecisionState = _verdict_turn_state[key]

        # PR #157214 passes preserved_healthy + current batch_outputs; slice the current pending batch tail.
        pending_len = len(decision.pending_indices)
        current_slice = outputs[-pending_len:] if pending_len and len(outputs) >= pending_len else outputs
        guard_empty = bool(config.get("guard_empty_responses", True))
        batch_items: list[tuple[str, str, Any, bool]] = []
        had_empty_rejection = False
        delays: dict[int, float] = {}
        for slot_index, r in zip(decision.pending_indices, current_slice, strict=False):
            lbl = str(r.get("label") or "unknown")
            txt = str(r.get("text") or "")
            status_code = r.get("status_code")
            if status_code and (r.get("failed") or is_failed_txt(txt)):
                txt = f"[failed: HTTP {status_code} {txt}]"
            if r.get("retry_after"):
                delays[slot_index] = attempts.retry_after(r["retry_after"])
            is_fail, rejected_empty = _classify_reference_output(
                lbl,
                txt,
                explicit_failed=bool(r.get("failed")),
                is_failed_fn=is_failed_txt,
                guard_empty=guard_empty,
                preset_name=preset_tag,
            )
            if rejected_empty:
                had_empty_rejection = True
            batch_items.append((lbl, txt, r, is_fail))
        step = decision.evaluate_batch(batch_items, attempt_num=attempt, retry_delays=delays)

        if step["action"] == "accept":
            if had_empty_rejection:
                _verdict_turn_state.pop(key, None)
                return {"action": "abort", "message": str(MoaReferenceOutage(("missing_guidance",), attempt, decision.waited_s))}
            _verdict_turn_state.pop(key, None)
            if step["quorum"]:
                report.event("quorum_accepted", preset=preset_tag, healthy=step["healthy"], total=decision.total_slots, failed=step["failed"])
            return {"action": "accept", "cache": bool(step["allow_cache"])}

        if step["action"] == "abort":
            _verdict_turn_state.pop(key, None)
            outage_exc = MoaReferenceOutage(
                tuple(step["failed"]),
                attempt,
                decision.waited_s,
                ladder=list(decision.ladder),
                budget_capped=bool(step["budget_capped"]),
                forbidden=bool(step.get("forbidden")),
            )
            report.event("reference_outage", preset=preset_tag, failed=step["failed"], attempts=attempt, waited_s=round(decision.waited_s, 1))
            return {"action": "abort", "message": str(outage_exc)}

        delay_s = float(step["delay_s"])
        decision.waited_s += delay_s
        report.event("reference_retry", preset=preset_tag, failed=step["failed"], attempt=attempt, delay_s=delay_s)
        # Hermes keeps non-[failed: strings in preserved_healthy when merge_healthy=True; force a clean retry so blank/refusal outputs cannot leak into Aggregator.
        if had_empty_rejection:
            return {"action": "retry", "slots": decision.reset_for_full_retry(), "delay_s": delay_s, "merge_healthy": False}
        return {"action": "retry", "slots": list(step["slots"]), "delay_s": delay_s, "merge_healthy": True}


def activate_native_hooks(ctx: Any) -> dict[str, Any]:
    """Bind official PR #157214 hooks plus opt-in cache/trim seams when running in-process."""
    global _compat, _native_mode_active
    with _lock:
        if _token in runtime.registry.clients:
            uninstall()
        ctx.register_hook("moa_fanout_verdict", handle_moa_fanout_verdict)
        ctx.register_hook("auxiliary_fallback_policy", handle_auxiliary_fallback_policy)
        registered = ["hook:moa_fanout_verdict", "hook:auxiliary_fallback_policy"]
        try:
            plugins_mod = importlib.import_module("hermes_cli.plugins")
            valid = set(getattr(plugins_mod, "VALID_HOOKS", ()))
            if {"pre_auxiliary_call", "post_auxiliary_call"}.issubset(valid):
                ctx.register_hook("pre_auxiliary_call", handle_pre_auxiliary_call)
                ctx.register_hook("post_auxiliary_call", handle_post_auxiliary_call)
                registered.extend(["hook:pre_auxiliary_call", "hook:post_auxiliary_call"])
        except Exception as exc:
            logger.debug("true-moa: auxiliary telemetry hooks skipped (%s)", exc)

        opt_checked, opt_wrapped, _opt_missing, opt_error = _apply_seams(_NATIVE_OPT_SEAMS)
        if opt_error:
            logger.warning(
                "true-moa: native optimization seams unavailable (%s) — adaptive/chunk-trim/concise inactive",
                opt_error,
            )

        _native_mode_active = True
        _compat = {
            "ok": True,
            "installed": True,
            "mode": "native_hooks",
            "core_version": _core_version(),
            "plugin_version": PLUGIN_VERSION,
            "target_core": TARGET_CORE,
            "checked": [*registered, *opt_checked],
            "wrapped": [*registered, *opt_wrapped],
            "missing": [],
            "error": "",
            "opt_seams_degraded": bool(opt_error),
            "opt_seams_error": opt_error,
        }
        report.event(
            "gate_installed",
            core_version=_compat["core_version"],
            plugin_version=PLUGIN_VERSION,
            mode="native_hooks",
            wrapped=_compat["wrapped"],
            enabled=state.enabled(),
        )
        return dict(_compat)


def deactivate_native_hooks() -> None:
    global _native_mode_active, _compat
    with _lock:
        _native_mode_active = False
        _verdict_turn_state.clear()
        _aux_pending_msgs.clear()
        if _token in runtime.registry.clients:
            uninstall()
        _compat = dict(_compat, installed=False, wrapped=[], ok=False)


def uninstall() -> dict[str, Any]:
    """Restore every wrapped attribute. Safe to call when nothing is patched."""
    global _compat
    with _lock:
        restored = len(_compat.get("wrapped", [])) if runtime.registry.detach(_token) else 0
        attempts.cooldowns.clear()
        _verdict_turn_state.clear()
        _aux_pending_msgs.clear()
        optimize.reset_trackers()
        _compat = dict(_compat, installed=_native_mode_active, ok=_native_mode_active, wrapped=[])
        if restored:
            report.event("gate_removed", restored=restored)
        return {"restored": restored, "ok": True}


def status(config: dict[str, Any] | None = None) -> dict[str, Any]:
    config = state.load() if config is None else config
    ladder = state.effective_ladder(config)
    source, count = state.ladder_source(config, ladder=ladder)
    wrapped, missing = _live_bindings()
    monitor_missing: list[str] = []
    if not _native_mode_active and wrapped:
        with _lock:
            owners = _owners()
            monitor_missing = sorted(k for k in _PROBES if not runtime.registry.active(_token, k, owners[k]))
    if _native_mode_active:
        wrapped = [k for k in _compat["wrapped"] if k.startswith("hook:")] + wrapped
    installed = bool(_compat.get("installed")) and (_native_mode_active or not missing)
    return {
        "installed": installed,
        "profile": state.resolve_hermes_home().name,
        "mode": "native_hooks" if _native_mode_active else "in_process",
        "enabled": bool(config["enabled"]),
        "ladder": ladder,
        "ladder_source": source,
        "ladder_attempts": count,
        "sync_hermes_retries": bool(config.get("sync_hermes_retries", False)),
        "custom_retries": int(config.get("custom_retries", 0)),
        "max_wait_budget_s": float(config.get("max_wait_budget_s") or 0.0),
        "max_elapsed_s": config["max_elapsed_s"],
        "cooldown_s": config["cooldown_s"],
        "budget_description": "Caps cumulative sleep between Reference retries only; does not include or cancel in-flight requests.",
        "enable_secondary_fallback": bool(config.get("enable_secondary_fallback", False)),
        "secondary_reference_model": str(config.get("secondary_reference_model", "")),
        "fallback_trigger_attempts": int(config.get("fallback_trigger_attempts", 2)),
        "fallback_sticky_s": int(config.get("fallback_sticky_s", 300)),
        "min_healthy_references": int(config.get("min_healthy_references") or 0),
        "block_aggregator_fallback": bool(config["block_aggregator_fallback"]),
        "adaptive_fanout": bool(config.get("adaptive_fanout", False)),
        "adaptive_max_interval": int(config.get("adaptive_max_interval", 5)),
        "adaptive_cache_keepalive_s": int(config.get("adaptive_cache_keepalive_s", 240)),
        "chunked_context_trim": bool(config.get("chunked_context_trim", True)),
        "concise_advisory": bool(config.get("concise_advisory", False)),
        "guard_empty_responses": bool(config.get("guard_empty_responses", True)),
        "total_seams": len(_TARGETS),
        "opt_seams_degraded": bool(_native_mode_active and (missing or _compat.get("opt_seams_degraded"))),
        "opt_seams_error": str(_compat.get("opt_seams_error") or (", ".join(missing) if _native_mode_active else "")),
        "core_version": _compat.get("core_version") or _core_version(),
        "plugin_version": PLUGIN_VERSION,
        "target_core": TARGET_CORE,
        "compat_ok": installed,
        "compat_error": "" if installed else "; ".join(_compat.get("missing") or missing) or _compat.get("error", ""),
        "monitor_missing": monitor_missing,
        "compat_missing": [] if installed else list(_compat.get("missing") or missing),
        "wrapped": wrapped,
    }
