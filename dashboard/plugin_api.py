"""FastAPI REST endpoints for the True MoA Desktop Settings UI (`/api/plugins/true-moa/*`)."""

from __future__ import annotations

import importlib
import importlib.util
import math
import sys
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_PKG_DIR = _PLUGIN_ROOT / "true_moa"
_PKG_INIT = (_PKG_DIR / "__init__.py").resolve()
_FALLBACK_PKG = "_true_moa_dashboard_pkg"


def _find_non_fallback_package() -> str | None:
    shared = sys.modules.get("_true_moa_process_v1")
    registry = getattr(shared, "registry", None)
    if registry is not None:
        active = registry.package()
        if active and active in sys.modules:
            return active
    for mod_name, mod_obj in list(sys.modules.items()):
        if mod_name == _FALLBACK_PKG:
            continue
        mod_file = getattr(mod_obj, "__file__", None)
        if not mod_file:
            continue
        try:
            if Path(mod_file).resolve() == _PKG_INIT:
                candidate = sys.modules.get(f"{mod_name}.gate")
                if registry and getattr(candidate, "_token", None) in registry.clients:
                    continue
                return mod_name
        except OSError:
            continue
    return None


def _is_sandbox_mode() -> bool:
    pkg = sys.modules.get(_FALLBACK_PKG)
    if pkg is None:
        return False
    st = sys.modules.get(f"{_FALLBACK_PKG}.state")
    return st is not None and getattr(st, "STATE_PATH", None) is not None


def _resolve_true_moa_package(*, allow_discover: bool = False) -> str:
    live_name = _find_non_fallback_package()
    if live_name is not None:
        return live_name
    if allow_discover and not _is_sandbox_mode():
        try:
            plugins_mod = importlib.import_module("hermes_cli.plugins")
            plugins_mod.get_plugin_manager().discover_and_load()
        except Exception:
            pass
        live_name = _find_non_fallback_package()
        if live_name is not None:
            return live_name
    if _FALLBACK_PKG in sys.modules:
        return _FALLBACK_PKG
    spec = importlib.util.spec_from_file_location(
        _FALLBACK_PKG,
        _PKG_INIT,
        submodule_search_locations=[str(_PKG_DIR)],
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create module spec for {_PKG_INIT}")
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[_FALLBACK_PKG] = pkg
    spec.loader.exec_module(pkg)
    return _FALLBACK_PKG


_PKG = _resolve_true_moa_package(allow_discover=False)
doctor = importlib.import_module(f"{_PKG}.doctor")
gate = importlib.import_module(f"{_PKG}.gate")
i18n = importlib.import_module(f"{_PKG}.i18n")
report = importlib.import_module(f"{_PKG}.report")
state = importlib.import_module(f"{_PKG}.state")


def _live_modules() -> tuple[Any, Any, Any, Any, Any]:
    global _PKG, doctor, gate, i18n, report, state
    pkg = _resolve_true_moa_package(allow_discover=True)
    modules = tuple(importlib.import_module(f"{pkg}.{name}") for name in ("doctor", "gate", "i18n", "report", "state"))
    _PKG = pkg
    doctor, gate, i18n, report, state = modules
    return modules


class SettingsPatchBody(BaseModel):
    inherit_fields: list[str] | None = None
    language: str | None = None
    enabled: bool | None = None
    block_aggregator_fallback: bool | None = None
    min_healthy_references: int | None = None
    sync_hermes_retries: bool | None = None
    custom_retries: int | None = None
    ladder: list[float] | str | None = None
    max_wait_budget_s: float | None = None
    max_elapsed_s: float | None = None
    cooldown_s: int | None = None
    enable_secondary_fallback: bool | None = None
    secondary_reference_model: str | None = None
    fallback_trigger_attempts: int | None = None
    fallback_sticky_s: int | None = None
    adaptive_fanout: bool | None = None
    adaptive_max_interval: int | None = None
    adaptive_cache_keepalive_s: int | None = None
    chunked_context_trim: bool | None = None
    concise_advisory: bool | None = None
    guard_empty_responses: bool | None = None


def _list_presets(host_config: dict[str, Any]) -> list[str]:
    block = host_config.get("moa")
    presets = block.get("presets") if isinstance(block, dict) else None
    if not isinstance(presets, dict):
        return []
    return sorted(name for name, value in presets.items() if isinstance(name, str) and name.strip() and isinstance(value, dict))


def build_dashboard_snapshot(days: int = 90, preset: str = "") -> dict[str, Any]:
    """Return current settings, active retry schedule, gate health, doctor report, and counters."""
    doctor_mod, gate_mod, _i18n_mod, report_mod, state_mod = _live_modules()
    base = state_mod.load()
    host_config = doctor_mod._load_hermes_config()
    presets = _list_presets(host_config)
    if preset and preset not in presets:
        raise HTTPException(status_code=404, detail=_i18n_mod.msg("doctor_unknown_preset", lang=base["language"]))
    cfg = state_mod.for_preset(preset, base)
    lang = state_mod.normalize_language(cfg.get("language"))
    status = gate_mod.status(cfg)
    src, attempts = status["ladder_source"], status["ladder_attempts"]
    eff_ladder = status["ladder"]
    telemetry = report_mod.summary(days)
    active_name, _ = doctor_mod.active_preset(host_config, preset)
    health_status = status
    if not preset and state_mod.overrides_for(active_name, base):
        health_status = gate_mod.status(state_mod.for_preset(active_name, base))
    return {
        "presets": presets,
        "selected_preset": preset,
        "overrides": list(state_mod.overrides_for(preset, base)),
        "settings": {key: value for key, value in cfg.items() if key != "preset_overrides"},
        "schedule": {
            "source": src,
            "attempts": attempts,
            "effective_ladder": eff_ladder,
            "total_sleep_s": round(sum(eff_ladder), 2),
        },
        "status": status,
        "doctor": doctor_mod.run_structured(lang=lang, config=base, status=health_status, telemetry=telemetry, host_config=host_config, selected=preset),
        "telemetry": telemetry,
        "recent": telemetry["recent"],
    }


def apply_settings_patch(patch: dict[str, Any], preset: str = "", reset: bool = False) -> dict[str, Any]:
    """Validate and persist a partial settings update, returning the refreshed snapshot."""
    _doctor_mod, gate_mod, i18n_mod, _report_mod, state_mod = _live_modules()
    base = state_mod.load()
    if preset and preset not in _list_presets(_doctor_mod._load_hermes_config()):
        raise ValueError(i18n_mod.msg("doctor_unknown_preset", lang=base["language"]))
    if reset and (not preset or patch):
        raise ValueError(i18n_mod.msg("settings_invalid", lang=base["language"], field="preset"))
    if "inherit_fields" in patch:
        fields = patch["inherit_fields"]
        if not preset or len(patch) != 1 or not isinstance(fields, list):
            raise ValueError(i18n_mod.msg("settings_invalid", lang=base["language"], field="inherit_fields"))
        try:
            state_mod.inherit_preset_fields(preset, fields)
        except ValueError as exc:
            raise ValueError(i18n_mod.msg("settings_invalid", lang=base["language"], field="inherit_fields")) from exc
        return build_dashboard_snapshot(preset=preset)
    if "preset_overrides" in patch or (preset and state_mod.GLOBAL_FIELDS.intersection(patch)):
        raise ValueError(i18n_mod.msg("settings_invalid", lang=base["language"], field="preset"))
    current = state_mod.for_preset(preset, base)
    lang = state_mod.normalize_language(patch.get("language") or current.get("language"))
    clean_patch = {k: v for k, v in patch.items() if k in state_mod.DEFAULTS and v is not None}

    if "secondary_reference_model" in clean_patch:
        raw_sec = str(clean_patch["secondary_reference_model"]).strip()
        if raw_sec:
            entries = [part.strip() for part in raw_sec.split(",") if part.strip()]
            for entry in entries:
                parsed = state_mod.parse_reference_model_string(entry)
                if parsed is None:
                    raise ValueError(i18n_mod.msg("fb_entry_invalid", lang=lang, raw=entry))
                if parsed["provider"].lower() == "moa":
                    raise ValueError(i18n_mod.msg("fb_moa_forbidden", lang=lang))
            chain = state_mod.parse_reference_model_chain(raw_sec)
            clean_patch["secondary_reference_model"] = ", ".join(
                f"{slot['provider']}:{slot['model']}" for slot in chain
            )
        else:
            clean_patch["secondary_reference_model"] = ""

    for field, (low, high) in state_mod.INTEGER_LIMITS.items():
        if field in clean_patch and not low <= clean_patch[field] <= high:
            raise ValueError(i18n_mod.msg("settings_invalid", lang=lang, field=field))
    for field in ("max_elapsed_s", "max_wait_budget_s"):
        value = clean_patch.get(field)
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError(i18n_mod.msg("settings_invalid", lang=lang, field=field))
    if "ladder" in clean_patch:
        clean_patch["ladder"] = state_mod.parse_ladder(clean_patch["ladder"], strict=True)
        if not clean_patch["ladder"]:
            raise ValueError(i18n_mod.msg("settings_invalid", lang=lang, field="ladder"))
    if {"secondary_reference_model", "enable_secondary_fallback"} & clean_patch.keys():
        next_config = {**current, **clean_patch}
        if next_config["enable_secondary_fallback"] or clean_patch.get("secondary_reference_model"):
            _doctor_mod.validate_backups(next_config["secondary_reference_model"], lang, preset)
    if preset and (clean_patch or reset):
        state_mod.save_preset(preset, clean_patch, reset=reset)
    elif clean_patch:
        if clean_patch.get("enabled") is True and not gate_mod.status(current).get("installed"):
            if not gate_mod.install().get("ok"):
                raise RuntimeError(i18n_mod.msg("inactive_gate", lang=lang))
        state_mod.save(clean_patch)
    return build_dashboard_snapshot(preset=preset)


router = APIRouter()


def _check_days(days: int) -> None:
    if days not in (1, 7, 30, 90):
        raise HTTPException(status_code=400, detail="days must be 1, 7, 30 or 90")


@router.get("/state")
def api_get_state(days: int = 90, preset: str = "") -> dict[str, Any]:
    _check_days(days)
    return build_dashboard_snapshot(days, preset)


@router.get("/history")
def api_get_history(days: int = 90) -> dict[str, Any]:
    _check_days(days)
    report_mod = _live_modules()[3]
    return report_mod.summary(days)


@router.post("/settings")
def api_patch_settings(body: SettingsPatchBody, preset: str = "", reset: bool = False) -> dict[str, Any]:
    try:
        return apply_settings_patch(body.model_dump(exclude_none=True), preset, reset)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=i18n.msg("save_failed")) from exc


@router.post("/doctor")
def api_run_doctor(preset: str = "") -> dict[str, Any]:
    return build_dashboard_snapshot(preset=preset)


@router.post("/reverify")
def api_reverify_gate(preset: str = "") -> dict[str, Any]:
    _doctor_mod, gate_mod, _i18n_mod, _report_mod, _state_mod = _live_modules()
    res = gate_mod.install(force=True)
    snap = build_dashboard_snapshot(preset=preset)
    snap["reverify"] = res
    return snap


_probe_lock = threading.Lock()


@router.post("/offline-check")
def api_offline_check() -> dict[str, Any]:
    if not _probe_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="True MoA check already running")
    try:
        _, active_gate, _, _, _ = _live_modules()
        offline = importlib.import_module(f"{active_gate.__package__}.offline")
        result = offline.run()
        return {key: result[key] for key in ("ok", "passed", "failed", "skipped")}
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        _probe_lock.release()
