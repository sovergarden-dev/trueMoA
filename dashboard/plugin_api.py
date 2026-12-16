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
    advisor_mode: str | None = None
    advisor_budget: int | None = None
    simulate_advisor: bool | None = None
    review_decisions: bool | None = None
    review_before_release: bool | None = None
    review_after_release: bool | None = None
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
    host_config = doctor_mod._load_hermes_config()
    base = state_mod.load(host_config=host_config)
    presets = _list_presets(host_config)
    if preset and preset not in presets:
        raise HTTPException(status_code=404, detail=_i18n_mod.msg("doctor_unknown_preset", lang=base["language"]))
    cfg = state_mod.for_preset(preset, base)
    lang = state_mod.normalize_language(cfg.get("language"))
    active_name, selection = doctor_mod.active_preset(host_config, preset)
    reviewers = [slot for slot in selection.get("reference_models", []) if slot.get("enabled", True)]
    status = gate_mod.status(cfg, host_config=host_config, advisors=len(reviewers), base_config=base, selected_preset=preset)
    native_compat = gate_mod.native_compatibility(base, selected_preset=preset)
    src, attempts = status["ladder_source"], status["ladder_attempts"]
    eff_ladder = status["ladder"]
    telemetry = report_mod.summary(days)

    def model_label(slot: dict[str, Any]) -> str:
        return f"{slot['provider']}:{slot['model']}" if slot.get("provider") and slot.get("model") else ""

    health_status = status
    if not preset and state_mod.overrides_for(active_name, base):
        health_status = gate_mod.status(
            state_mod.for_preset(active_name, base),
            host_config=host_config,
            advisors=len(reviewers),
            base_config=base,
            selected_preset="",
        )
    paired = []
    if preset:
        if base["enable_secondary_fallback"] and not cfg["secondary_reference_model"]:
            paired.append("enable_secondary_fallback")
        if cfg["enable_secondary_fallback"] and not base["secondary_reference_model"]:
            paired.append("secondary_reference_model")
    health = doctor_mod.run_structured(lang=lang, config=base, status=health_status, telemetry=telemetry, host_config=host_config, selected=preset)
    return {
        "presets": presets,
        "selected_preset": preset,
        "worker": model_label(selection.get("aggregator") or {}),
        "reviewers": [model_label(slot) for slot in reviewers],
        "overrides": list(state_mod.overrides_for(preset, base)),
        "paired_restores": paired,
        "settings": {key: value for key, value in cfg.items() if key != "preset_overrides"},
        "schedule": {
            "source": src,
            "attempts": attempts,
            "effective_ladder": eff_ladder,
            "total_sleep_s": round(sum(eff_ladder), 2),
            "preview": status["preview"],
            "release_preview": status.get("release_preview"),
        },
        "status": status,
        "native_compatibility": native_compat,
        "doctor": health,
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

    def validate_backup(effective: dict[str, Any]) -> None:
        _doctor_mod.validate_backup_settings(effective, patch, preset)

    if "inherit_fields" in patch:
        fields = patch["inherit_fields"]
        if not preset or len(patch) != 1 or not isinstance(fields, list) or not fields or any(
            not isinstance(key, str) or key not in state_mod.DEFAULTS or key in state_mod.GLOBAL_FIELDS for key in fields
        ):
            raise ValueError(i18n_mod.msg("settings_invalid", lang=base["language"], field="inherit_fields"))
        validator = validate_backup if state_mod.BACKUP_FIELDS.intersection(fields) else None
        state_mod.inherit_preset_fields(preset, fields, validate=validator)
        return build_dashboard_snapshot(preset=preset)
    if "preset_overrides" in patch or (preset and state_mod.GLOBAL_FIELDS.intersection(patch)):
        raise ValueError(i18n_mod.msg("settings_invalid", lang=base["language"], field="preset"))
    current = state_mod.for_preset(preset, base)
    lang = state_mod.normalize_language(patch.get("language") or current.get("language"))
    clean_patch = {k: v for k, v in patch.items() if k in state_mod.DEFAULTS and v is not None}
    if "advisor_mode" in clean_patch and clean_patch["advisor_mode"] not in ("classic", "strategic"):
        raise ValueError(i18n_mod.msg("settings_invalid", lang=lang, field="advisor_mode"))
    if clean_patch.get("advisor_mode") == "strategic" and gate_mod.native_compatibility(base, selected_preset=preset)["native_active"]:
        raise ValueError(i18n_mod.msg("strategic_native", lang=lang))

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
    validator = validate_backup if reset or state_mod.BACKUP_FIELDS.intersection(clean_patch) else None
    if preset and (clean_patch or reset):
        state_mod.save_preset(preset, clean_patch, reset=reset, validate=validator)
    elif clean_patch:
        if clean_patch.get("enabled") is True and not gate_mod.status(current).get("installed"):
            if not gate_mod.install().get("ok"):
                raise RuntimeError(i18n_mod.msg("inactive_gate", lang=lang))
        state_mod.save(clean_patch, validate=validator)
    return build_dashboard_snapshot(preset=preset)


router = APIRouter()


def _check_days(days: int) -> None:
    if days not in (1, 7, 30, 90):
        raise HTTPException(status_code=400, detail="days must be 1, 7, 30 or 90")


@router.get("/state")
def api_get_state(days: int = 90, preset: str = "") -> dict[str, Any]:
    _check_days(days)
    return build_dashboard_snapshot(days, preset)


@router.get("/status")
def api_get_status() -> dict[str, Any]:
    doctor_mod, _, _, _, state_mod = _live_modules()
    host = doctor_mod._load_hermes_config()
    base = state_mod.load(host_config=host)
    return doctor_mod.run_structured(config=base, host_config=host, compact=True)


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
        _, _, i18n_mod, _, state_mod = _live_modules()
        lang = state_mod.normalize_language(body.language) if body.language else i18n_mod.active_language()
        raise HTTPException(status_code=500, detail=i18n_mod.msg("save_failed", lang=lang)) from exc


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
