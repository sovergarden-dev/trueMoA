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
import uuid
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import attempts, cache, checkpoints, delivery, fanout, i18n, optimize, report, routes, runtime, state
from .decisions import (
    MoaReferenceOutage,
    _classify_reference_output,
    _FanoutDecisionState,
    _policy,
    invalid_preset,
    retry_previews,
)
from .decisions import is_non_retryable_failure as is_non_retryable_failure

logger = logging.getLogger(__name__)

PLUGIN_VERSION = "1.9.3"
TARGET_CORE = ">=0.23.0"

_MOA_MODULE = runtime.MOA_MODULE
_AUX_MODULE = "agent.auxiliary_client"
_TURN_API_REQ_MODULE = "agent.turn_api_request"
_ASSEMBLY_MODULE = "agent.turn_request_assembly"
_MAX_VERDICT_STATES = 64
_MAX_AUX_PENDING = 128
_MAX_NATIVE_GRANTS = 256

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
_native_ctx: Any = None
_native_classic_grants: OrderedDict[tuple[str, str, str], tuple[str, int]] = OrderedDict()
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
            if not isinstance(prepared, dict) or not _compat.get("installed") or _live_bindings()[1]:
                raise MoaReferenceOutage(("inactive_gate",), 0, 0.0)
            owner = getattr(getattr(getattr(agent, "client", None), "chat", None), "completions", None)
            packet = dict(prepared)
            delivery._verify_prepared(packet, agent, getattr(owner, "preset_name", ""), owner,
                                      api_messages=kwargs.get("api_messages"))
            if "_true_moa_review_digest" in packet:
                kwargs["_moa_prepared_request"] = packet
                kwargs["api_messages"] = packet["messages"]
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
_LEGACY_TARGET = "moa.aggregate_moa_context"
_LEGACY_SUPPORT = ("config.decode_moa_turn", "assembly._append_moa_context")
_CORE_TARGETS = {key: spec for key, spec in _TARGETS.items() if key != _LEGACY_TARGET}


_SUPPORT: dict[str, tuple[str, tuple[str, ...]]] = {
    "config.resolve_moa_preset": ("resolve_moa_preset", ("config", "name")),
    "config.decode_moa_turn": ("decode_moa_turn", ("message",)),
    "gateway.local": ("one_turn_runtime", ("override",)),
    "cli.moa": ("_cmd_moa", ("cmd_original",)),
    "assembly._append_moa_context": ("_append_moa_context", ("agent", "moa_config")),
    "aux._try_configured_fallback_chain": ("_try_configured_fallback_chain", ("task",)),
    "aux._try_main_fallback_chain": ("_try_main_fallback_chain", ("task",)),
    "aux._try_payment_fallback": ("_try_payment_fallback", ("task",)),
    "aux._resolve_auto_route": ("_resolve_auto_route", ("task",)),
    "aux._get_cached_client": ("_get_cached_client", ("provider", "task")),
    "moa._run_reference": ("_run_reference", ("slot",)),
    "moa._settle_interrupted": ("_settle_interrupted", ("futures", "results", "reference_models", "late_accounting_sink")),
    "moa.call_llm": ("call_llm", ()),
}
_CORE_SUPPORT = {key: spec for key, spec in _SUPPORT.items() if key not in _LEGACY_SUPPORT}
_PROBES = {"moa._run_reference", "moa.call_llm", "moa._settle_interrupted"}


_QUEUED_GATEWAY = {
    "gateway.default_preset": ("default_preset", ()),
    "gateway.stamp": ("stamp_moa_turn", ("event", "envelope")),
    "gateway.restore": ("restore_moa_turn", ("envelope", "event")),
}
_DIRECT_GATEWAY: dict[str, tuple[str, tuple[str, ...]]] = {
    "gateway.command": ("_hm_cmd_moa", ("event", "source", "_quick_key"))
}
_gateway_support: dict[str, tuple[str, tuple[str, ...]]] = {}
_installed_layout = ""
_installed_targets: tuple[str, ...] = ()
_installed_support: dict[str, tuple[str, tuple[str, ...]]] = {}
_ABSENT: Any = object()

SeamSpec = dict[str, tuple[str, tuple[str, ...]]]


def resolve_seam_layout(
    moa: Any, moa_config: Any, assembly: Any, gateway: SeamSpec,
) -> tuple[str, tuple[str, ...], SeamSpec, list[str], str]:
    """Pick the verified seam layout: all legacy one-shot hooks present (9) or all absent (8), never a mix."""
    legacy = {
        _LEGACY_TARGET: getattr(moa, "aggregate_moa_context", _ABSENT),
        "config.decode_moa_turn": getattr(moa_config, "decode_moa_turn", _ABSENT),
        "assembly._append_moa_context": getattr(assembly, "_append_moa_context", _ABSENT),
        "config.MOA_MARKER_PREFIX": getattr(moa_config, "MOA_MARKER_PREFIX", _ABSENT),
    }
    present = [key for key, value in legacy.items() if value is not _ABSENT]
    if len(present) == len(legacy):
        marker = legacy["config.MOA_MARKER_PREFIX"]
        if not (isinstance(marker, str) and marker.strip()):
            return "", (), {}, ["config.MOA_MARKER_PREFIX (invalid marker)"], "Invalid legacy MoA marker"
        return "legacy_9", tuple(_TARGETS), dict(_SUPPORT), [], ""
    if not present:
        if gateway != _QUEUED_GATEWAY:
            return "", (), {}, ["gateway.session_moa_turn (required without the legacy one-shot path)"], \
                "Unsupported MoA layout without the queued gateway"
        return "modern_8", tuple(_CORE_TARGETS), dict(_CORE_SUPPORT), [], ""
    return "", (), {}, [key for key in legacy if key not in present], "Partial legacy MoA seam layout"


def _clear_layout() -> None:
    global _gateway_support, _installed_layout, _installed_targets, _installed_support
    _gateway_support = {}
    _installed_layout = ""
    _installed_targets = ()
    _installed_support = {}


def _load_gateway() -> dict[str, tuple[str, tuple[str, ...]]]:
    # Older Hermes releases handle /moa directly in GatewayInboundMixin.
    core = Path(inspect.getfile(importlib.import_module("hermes_cli"))).resolve().parent.parent
    queued = (core / "gateway" / "session_moa_turn.py").is_file()
    module = importlib.import_module("gateway.session_moa_turn" if queued else "gateway.run_inbound")
    if not Path(inspect.getfile(module)).resolve().is_relative_to(core):
        raise ImportError(f"{module.__name__} belongs to a different Hermes installation")
    return _QUEUED_GATEWAY if queued else _DIRECT_GATEWAY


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
        "config.resolve_moa_preset": sys.modules.get("hermes_cli.moa_config"),
        "config.decode_moa_turn": sys.modules.get("hermes_cli.moa_config"),
        "gateway.command": getattr(sys.modules.get("gateway.run_inbound"), "GatewayInboundMixin", None),
        "gateway.default_preset": sys.modules.get("gateway.session_moa_turn"),
        "gateway.stamp": sys.modules.get("gateway.session_moa_turn"),
        "gateway.restore": sys.modules.get("gateway.session_moa_turn"),
        "gateway.local": sys.modules.get("gateway.session_cli_turn"),
        "cli.moa": getattr(sys.modules.get("hermes_cli.cli_model_switch_mixin"), "CLIModelSwitchMixin", None),
        "assembly._append_moa_context": sys.modules.get(_ASSEMBLY_MODULE),
        "aux._try_main_agent_model_fallback": sys.modules.get(_AUX_MODULE),
        "aux._try_configured_fallback_chain": sys.modules.get(_AUX_MODULE),
        "aux._try_main_fallback_chain": sys.modules.get(_AUX_MODULE),
        "aux._try_payment_fallback": sys.modules.get(_AUX_MODULE),
        "aux._resolve_auto_route": sys.modules.get(_AUX_MODULE),
        "aux._get_cached_client": sys.modules.get(_AUX_MODULE),
        "moa._run_reference": moa,
        "moa._settle_interrupted": moa,
        "moa.call_llm": moa,
    }


def _apply_seams(target_keys: tuple[str, ...]) -> tuple[list[str], list[str], list[str], str]:
    global _gateway_support, _installed_layout, _installed_targets, _installed_support
    checked = list(target_keys)
    missing: list[str] = []
    native = target_keys == _NATIVE_OPT_SEAMS
    layout = ""
    support: SeamSpec = {}
    try:
        importlib.import_module(_MOA_MODULE)
        if not native:
            for module in (_AUX_MODULE, _TURN_API_REQ_MODULE, _ASSEMBLY_MODULE, "hermes_cli.moa_config",
                           "gateway.session_cli_turn", "hermes_cli.cli_model_switch_mixin"):
                importlib.import_module(module)
            gateway = _load_gateway()
    except Exception as exc:
        return checked, [], missing, f"import failed: {exc}"

    if not native:
        layout, target_keys, support, layout_missing, layout_error = resolve_seam_layout(
            sys.modules.get(_MOA_MODULE), sys.modules.get("hermes_cli.moa_config"),
            sys.modules.get(_ASSEMBLY_MODULE), gateway)
        if layout_error:
            return checked, [], layout_missing, layout_error
        checked = list(target_keys)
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
        "config.resolve_moa_preset": routes.wrap_resolve,
        "config.decode_moa_turn": routes.wrap_decode,
        "gateway.command": routes.wrap_gateway_command,
        "gateway.default_preset": routes.wrap_default,
        "gateway.stamp": routes.wrap_stamp,
        "gateway.restore": routes.wrap_restore,
        "gateway.local": routes.wrap_local,
        "cli.moa": routes.wrap_cli,
        "assembly._append_moa_context": delivery._wrap_append_context,
        "aux._try_main_agent_model_fallback": _wrap_model_fallback,
        "aux._try_configured_fallback_chain": attempts.protect_route,
        "aux._try_main_fallback_chain": attempts.protect_route,
        "aux._try_payment_fallback": attempts.protect_route,
        "aux._resolve_auto_route": attempts.protect_route,
        "aux._get_cached_client": attempts.protect_route,
        "moa._run_reference": attempts.wrap_reference,
        "moa._settle_interrupted": fanout.wrap_interrupted,
        "moa.call_llm": attempts.wrap_call,
    }
    selected = {key: _TARGETS[key] for key in target_keys}
    if not native:
        selected.update(support)
        selected.update(gateway)
    bindings: dict[str, runtime.Binding] = {}
    for key, (name, expected) in selected.items():
        owner = owners[key]
        current = getattr(owner, name, None)
        if current is None and key in support and (key.startswith("aux.") or key == "moa._settle_interrupted"):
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
    if not native:
        _gateway_support = gateway
        _installed_layout, _installed_targets, _installed_support = layout, target_keys, support
    return checked, list(target_keys), [], ""


def _live_bindings() -> tuple[list[str], list[str]]:
    with _lock:
        owners = _owners()
        keys = _NATIVE_OPT_SEAMS if _native_mode_active else (_installed_targets or tuple(_TARGETS))
        active = [key for key in keys if runtime.registry.active(_token, key, owners[key])]
        missing = [key for key in keys if key not in active]
        if not _native_mode_active:
            missing.extend(_layout_drift())
            for key, (name, _) in {**(_installed_support or _SUPPORT), **_gateway_support}.items():
                if key in _PROBES:
                    continue
                if key.startswith("aux.") and not hasattr(owners[key], name):
                    continue
                if not runtime.registry.active(_token, key, owners[key]):
                    missing.append(key)
            missing.extend(checkpoints.missing())
        return active, missing


def _layout_drift() -> list[str]:
    moa_config = sys.modules.get("hermes_cli.moa_config")
    if _installed_layout == "legacy_9":
        marker = getattr(moa_config, "MOA_MARKER_PREFIX", _ABSENT)
        return [] if isinstance(marker, str) and marker.strip() else ["config.MOA_MARKER_PREFIX"]
    if _installed_layout == "modern_8":
        legacy = (
            (sys.modules.get(_MOA_MODULE), "aggregate_moa_context"), (moa_config, "decode_moa_turn"),
            (moa_config, "MOA_MARKER_PREFIX"), (sys.modules.get(_ASSEMBLY_MODULE), "_append_moa_context"),
        )
        if any(getattr(module, name, _ABSENT) is not _ABSENT for module, name in legacy):
            return ["layout_drift"]
    return []


def install(force: bool = False) -> dict[str, Any]:
    global _compat
    with _lock:
        if _native_mode_active:
            if force:
                if _native_ctx is not None:
                    return activate_native_hooks(_native_ctx)
                _, wrapped, _, error = _apply_seams(_NATIVE_OPT_SEAMS)
                hooks = [v for v in _compat["wrapped"] if v.startswith("hook:")]
                _compat.update(wrapped=hooks + wrapped, opt_seams_degraded=bool(error), opt_seams_error=error)
            return dict(_compat)
        if not force and _compat.get("installed") and not _live_bindings()[1]:
            return dict(_compat)
        checkpoints.register()
        checked, wrapped, missing, error = _apply_seams(tuple(_TARGETS))
        missing.extend(checkpoints.missing())
        if missing and not error:
            error = "Incomplete Strategic Advisor integration"
        _compat = {
            "ok": not error, "installed": not error, "mode": "in_process",
            "core_version": _core_version(), "plugin_version": PLUGIN_VERSION, "target_core": TARGET_CORE,
            "checked": checked, "wrapped": wrapped, "missing": missing, "error": error,
            "layout": _installed_layout, "total_seams": len(_installed_targets),
        }
        if error:
            report.event("gate_install_failed", core_version=_compat["core_version"], missing=missing)
            logger.warning("true-moa: cannot apply gate (%s) — %s", error, missing)
        else:
            report.event("gate_installed", core_version=_compat["core_version"], plugin_version=PLUGIN_VERSION,
                         wrapped=wrapped, enabled=state.enabled(), layout=_installed_layout)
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
    usage_dict = report.measured_usage(kwargs.get("usage"))
    provider = str(kwargs.get("provider") or "")
    model = str(kwargs.get("model") or "")
    model_key = f"{provider}:{model}" if provider and model else (model or "unknown")
    session_id = str(kwargs.get("session_id") or "").strip()
    scope_key = f"{session_id}|{model_key}" if session_id else f"moa|{model_key}"
    duration = kwargs.get("api_duration")
    latency_ms = None
    if isinstance(duration, (float, int)) and not isinstance(duration, bool) and 0 <= duration < 2**53 / 1000:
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
    report.event("reference_call", **tel, advisor_mode="classic", role="advisor", attempt_id=uuid.uuid4().hex,
                 outcome="failed" if kwargs.get("error") is not None else "ok",
                 latency_source="worker" if latency_ms is not None else "unknown", usage_reported=report.has_tokens(usage_dict),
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


def record_native_classic_grant(session_id: str, turn_id: str, preset_name: str, config_gen: int) -> None:
    if not session_id:
        return
    key = (runtime.profile_key(), session_id, turn_id)
    with _lock:
        _native_classic_grants.pop(key, None)
        _native_classic_grants[key] = (preset_name, config_gen)
        while len(_native_classic_grants) > _MAX_NATIVE_GRANTS:
            _native_classic_grants.popitem(last=False)


def revoke_native_classic_grant(session_id: str, turn_id: str = "") -> None:
    if not session_id:
        return
    profile = runtime.profile_key()
    with _lock:
        if turn_id:
            _native_classic_grants.pop((profile, session_id, turn_id), None)
            return
        for key in [k for k in _native_classic_grants if k[0] == profile and k[1] == session_id]:
            _native_classic_grants.pop(key, None)


def has_native_classic_grant(session_id: str, turn_id: str, base: dict[str, Any]) -> bool:
    if not session_id:
        return False
    profile = runtime.profile_key()
    cur_gen = state.config_generation()
    with _lock:
        entry = _native_classic_grants.get((profile, session_id, turn_id))
        if entry is None and turn_id == "":
            matches = [val for k, val in _native_classic_grants.items() if k[0] == profile and k[1] == session_id]
            entry = matches[0] if len(matches) == 1 else None
        elif entry is not None and turn_id == "":
            others = [k for k in _native_classic_grants if k[0] == profile and k[1] == session_id and k[2] != ""]
            if others:
                entry = None
    if entry is None:
        return False
    grant_preset, grant_gen = entry
    return grant_gen == cur_gen and state.for_preset(grant_preset, base).get("advisor_mode") == "classic"


def _native_required_hooks() -> dict[str, Callable[..., Any]]:
    return {
        "moa_fanout_verdict": handle_moa_fanout_verdict,
        "auxiliary_fallback_policy": handle_auxiliary_fallback_policy,
        "pre_tool_call": checkpoints.before_native,
        "on_session_end": checkpoints.close_native,
    }


def _native_missing_hooks(ctx: Any) -> list[str]:
    missing: list[str] = []
    if ctx is None:
        missing.extend(checkpoints.missing_native())
        return missing
    manager = getattr(ctx, "_manager", None)
    if manager is not None and callable(getattr(manager, "iter_hook_callbacks", None)):
        for hook_name, callback in _native_required_hooks().items():
            if hook_name in ("pre_tool_call", "on_session_end"):
                continue
            if manager.iter_hook_callbacks(hook_name).count(callback) != 1:
                missing.append(f"hook:{hook_name}")
    for hook_name in checkpoints.missing_native(ctx):
        missing.append(f"hook:{hook_name}")
    return missing


def native_compatibility(
    base_config: dict[str, Any] | None = None,
    *,
    selected_preset: str = "",
    native_active: bool | None = None,
) -> dict[str, Any]:
    base = state.load() if base_config is None else base_config
    active = _native_mode_active if native_active is None else bool(native_active)
    mode = "native_hooks" if active else "in_process"
    lang = state.normalize_language(base.get("language"))
    strategic_default, strategic_overrides = state.strategic_presets(base)
    effective = state.for_preset(selected_preset, base) if selected_preset else base
    selected_strategic = effective.get("advisor_mode") == "strategic"
    any_strategic = strategic_default or bool(strategic_overrides)
    any_rel = state.any_release_checkpoints(base)
    hooks_missing: list[str] = []
    if active:
        with _lock:
            recorded_missing = list(_compat.get("missing") or []) if not _compat.get("installed") else []
            live_missing = _native_missing_hooks(_native_ctx)
        hooks_missing = list(dict.fromkeys([*recorded_missing, *live_missing]))
    if not active:
        compat_ok = True
        compat_error = ""
        compat_missing: list[str] = []
    else:
        compat_ok = (not hooks_missing) and (not selected_strategic) and (selected_preset != "" or not any_strategic)
        compat_missing = list(hooks_missing)
        if hooks_missing:
            compat_error = "; ".join(hooks_missing)
        elif selected_strategic:
            compat_error = i18n.msg("strategic_native", lang=lang)
        elif selected_preset == "" and strategic_overrides:
            compat_error = i18n.msg("strategic_native_presets", lang=lang, presets=", ".join(strategic_overrides))
        else:
            compat_error = ""
    return {
        "mode": mode,
        "native_active": active,
        "strategic_default": strategic_default,
        "strategic_overrides": strategic_overrides,
        "selected_strategic": selected_strategic,
        "any_strategic": any_strategic,
        "any_release_checkpoints": any_rel,
        "hooks_missing": hooks_missing,
        "compat_ok": compat_ok,
        "compat_error": compat_error,
        "compat_missing": compat_missing,
    }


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
    base = state.load()
    if not base["enabled"]:
        return None
    if not preset_name and preset_config:
        chosen = routes.one_shot(routes.host_config(), preset_config)
        if chosen.issue:
            return {"action": "abort", "message": str(MoaReferenceOutage((chosen.issue,), 0, 0))}
        preset_name = chosen.name
    config = state.for_preset(preset_name, base)
    session_id = str(kwargs.get("session_id") or "").strip()
    turn_id = str(kwargs.get("turn_id") or "").strip()
    if config["advisor_mode"] == "strategic":
        revoke_native_classic_grant(session_id, turn_id)
        report.event("reference_outage", preset=str(preset_name or "oneshot"), failed=["strategic_native"], attempts=attempt, waited_s=0.0)
        return {"action": "abort", "message": i18n.msg("strategic_native", lang=config["language"])}
    outputs = list(reference_outputs or [])
    slots = [dict(s) for s in (active_slots or [])]
    if not outputs:
        revoke_native_classic_grant(session_id, turn_id)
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
                revoke_native_classic_grant(session_id, turn_id)
                _verdict_turn_state.pop(key, None)
                return {"action": "abort", "message": str(MoaReferenceOutage(("missing_guidance",), attempt, decision.waited_s))}
            _verdict_turn_state.pop(key, None)
            if session_id:
                record_native_classic_grant(session_id, turn_id, preset_name or "", state.config_generation())
            if step["quorum"]:
                report.event("quorum_accepted", preset=preset_tag, healthy=step["healthy"], total=decision.total_slots, failed=step["failed"])
            return {"action": "accept", "cache": bool(step["allow_cache"])}

        if step["action"] == "abort":
            revoke_native_classic_grant(session_id, turn_id)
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


def _rollback_registrations(registrations: list[Any]) -> None:
    for reg in reversed(registrations):
        for method in ("unregister", "release", "remove"):
            fn = getattr(reg, method, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
                break


def activate_native_hooks(ctx: Any) -> dict[str, Any]:
    """Bind official PR #157214 hooks plus fail-closed release guards and opt-in cache/trim seams."""
    global _compat, _native_mode_active, _native_ctx
    with _lock:
        if _token in runtime.registry.clients:
            uninstall()
        _native_ctx = ctx
        manager = getattr(ctx, "_manager", None)
        inspect_hooks = getattr(manager, "iter_hook_callbacks", None) if manager is not None else None
        required = _native_required_hooks()
        registrations: list[Any] = []
        registered: list[str] = []
        failed_hooks: list[str] = []
        for hook_name, callback in required.items():
            try:
                already = callable(inspect_hooks) and callback in inspect_hooks(hook_name)
                if not already:
                    reg = ctx.register_hook(hook_name, callback)
                    if reg is not None:
                        registrations.append(reg)
                registered.append(f"hook:{hook_name}")
            except Exception as exc:
                logger.warning("true-moa: failed to register native hook %s (%s)", hook_name, exc)
                failed_hooks.append(f"hook:{hook_name}")
        missing = list(failed_hooks)
        if callable(inspect_hooks):
            for hook_name, callback in required.items():
                tag = f"hook:{hook_name}"
                if tag not in missing and inspect_hooks(hook_name).count(callback) != 1:
                    missing.append(tag)
        if missing:
            _rollback_registrations(registrations)
            _native_classic_grants.clear()
            _verdict_turn_state.clear()
            _aux_pending_msgs.clear()
            _native_mode_active = True
            _compat = {
                "ok": False,
                "installed": False,
                "mode": "native_hooks",
                "core_version": _core_version(),
                "plugin_version": PLUGIN_VERSION,
                "target_core": TARGET_CORE,
                "checked": [f"hook:{k}" for k in required],
                "wrapped": [],
                "missing": missing,
                "error": "Native hook registration incomplete",
                "opt_seams_degraded": False,
                "opt_seams_error": "",
            }
            report.event("gate_install_failed", core_version=_compat["core_version"], missing=missing)
            return dict(_compat)

        try:
            plugins_mod = importlib.import_module("hermes_cli.plugins")
            valid = set(getattr(plugins_mod, "VALID_HOOKS", ()))
            if {"pre_auxiliary_call", "post_auxiliary_call"}.issubset(valid):
                for aux_name, aux_cb in (("pre_auxiliary_call", handle_pre_auxiliary_call), ("post_auxiliary_call", handle_post_auxiliary_call)):
                    if not (callable(inspect_hooks) and aux_cb in inspect_hooks(aux_name)):
                        ctx.register_hook(aux_name, aux_cb)
                    registered.append(f"hook:{aux_name}")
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
    global _native_mode_active, _native_ctx, _compat
    with _lock:
        _native_mode_active = False
        _native_ctx = None
        _native_classic_grants.clear()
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
        _clear_layout()
        _compat = dict(_compat, installed=_native_mode_active, ok=_native_mode_active, wrapped=[], layout="", total_seams=0)
        if restored:
            report.event("gate_removed", restored=restored)
        return {"restored": restored, "ok": True}


def status(
    config: dict[str, Any] | None = None,
    *,
    host_config: dict[str, Any] | None = None,
    advisors: int = 1,
    base_config: dict[str, Any] | None = None,
    selected_preset: str = "",
) -> dict[str, Any]:
    config = state.load() if config is None else config
    base = config if base_config is None else base_config
    ladder = state.effective_ladder(config, host_config=host_config)
    source, count = state.ladder_source(config, ladder=ladder)
    wrapped, missing = _live_bindings()
    monitor_missing: list[str] = []
    if not _native_mode_active and wrapped:
        with _lock:
            owners = _owners()
            monitor_missing = sorted(k for k in _PROBES if not runtime.registry.active(_token, k, owners[k]))
    if _native_mode_active:
        wrapped = [k for k in _compat["wrapped"] if k.startswith("hook:")] + wrapped
    compat = native_compatibility(base, selected_preset=selected_preset)
    if _native_mode_active:
        installed = bool(_compat.get("installed")) and not compat["hooks_missing"]
        compat_ok = bool(installed and compat["compat_ok"])
        compat_error = compat["compat_error"] or ("" if installed else str(_compat.get("error") or ""))
        compat_missing = list(compat["compat_missing"])
    else:
        installed = bool(_compat.get("installed")) and not missing
        compat_ok = installed
        compat_error = "" if installed else "; ".join(_compat.get("missing") or missing) or _compat.get("error", "")
        compat_missing = [] if installed else list(_compat.get("missing") or missing)
    return {
        "installed": installed,
        "profile": state.resolve_hermes_home().name,
        "mode": "native_hooks" if _native_mode_active else "in_process",
        "advisor_mode": config["advisor_mode"],
        "advisor_budget": config["advisor_budget"],
        "simulate_advisor": config["simulate_advisor"],
        "enabled": bool(config["enabled"]),
        "ladder": ladder,
        **retry_previews(config, ladder, advisors),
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
        "layout": "native_hooks" if _native_mode_active else (_installed_layout or str(_compat.get("layout") or "")),
        "total_seams": len(_NATIVE_OPT_SEAMS) if _native_mode_active else (len(_installed_targets) or int(_compat.get("total_seams") or 0)),
        "opt_seams_degraded": bool(_native_mode_active and (missing or _compat.get("opt_seams_degraded"))),
        "opt_seams_error": str(_compat.get("opt_seams_error") or (", ".join(missing) if _native_mode_active else "")),
        "core_version": _compat.get("core_version") or _core_version(),
        "plugin_version": PLUGIN_VERSION,
        "target_core": TARGET_CORE,
        "compat_ok": compat_ok,
        "compat_error": compat_error,
        "monitor_missing": monitor_missing,
        "compat_missing": compat_missing,
        "native_compatibility": compat,
        "wrapped": wrapped,
    }
