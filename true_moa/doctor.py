"""Offline configuration and environment diagnostics for `/true-moa doctor`."""

from __future__ import annotations

import importlib
import json
import math
from typing import Any

import tomllib

from . import decisions, gate, i18n, report, routes, state


def _load_hermes_config() -> dict[str, Any]:
    try:
        cfg_mod = importlib.import_module("hermes_cli.config")
        loaded = getattr(cfg_mod, "load_config_readonly", cfg_mod.load_config)()
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        pass
    cfg_path = state.resolve_hermes_home() / "config.yaml"
    if cfg_path.is_file():
        try:
            try:
                import yaml
            except ImportError:
                yaml = importlib.import_module("hermes_yaml")
            loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    return {}


def _check_slot_credentials(slot: dict[str, Any]) -> str | None:
    provider = str(slot.get("provider") or "").strip()
    model = str(slot.get("model") or "").strip()
    if not provider or not model:
        return "missing provider or model"
    if provider.lower() == "moa":
        return "recursive 'moa' provider is forbidden"
    try:
        rt = decisions.provider_runtime(provider, model)
        api_key = str(rt.get("api_key") or "").strip()
        base_url = str(rt.get("base_url") or "").strip().lower()
        is_local = any(host in base_url for host in ("127.0.0.1", "localhost", "0.0.0.0"))
        if (not api_key or api_key == "no-key-required") and not is_local:
            return f"credential for '{provider}:{model}' resolved to empty/placeholder"
    except Exception as exc:
        return f"provider '{provider}' resolution error ({type(exc).__name__})"
    return None


def active_preset(config: dict[str, Any], selected: str = "") -> tuple[str, dict[str, Any]]:
    current = routes.selected(config, selected)
    return current.name, current.values


def validate_backups(spec: str, lang: str, selected: str = "") -> None:
    _, preset = active_preset(_load_hermes_config(), selected)
    aggregator = preset.get("aggregator") or {}
    chain = state.parse_reference_model_chain(spec)
    if not chain:
        raise ValueError(i18n.msg("fb_required", lang=lang))
    occupied = {decisions._slot_identity(s) for s in preset.get("reference_models") or [] if isinstance(s, dict) and s.get("enabled", True)}
    if isinstance(aggregator, dict) and aggregator:
        occupied.add(decisions._slot_identity(aggregator))
    for model in chain:
        identity = decisions._slot_identity(model)
        if identity in occupied or model["provider"].lower() == "moa":
            raise ValueError(i18n.msg("fb_conflict", lang=lang))
        occupied.add(identity)


def _seconds(value: Any, default: float = 0) -> float:
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds >= 0 else default
    except (ValueError, TypeError, OverflowError):
        return default


def _saved_catalogs(host: dict[str, Any]) -> dict[str, set[str]]:
    providers = host.get("providers")
    entries = dict(providers) if isinstance(providers, dict) else {}
    legacy = host.get("custom_providers")
    if isinstance(legacy, list):
        for entry in legacy:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                entries.setdefault(entry["name"], entry)
    catalogs: dict[str, set[str]] = {}
    for provider, entry in entries.items():
        models = entry.get("models") if isinstance(entry, dict) else None
        if not isinstance(models, (dict, list)):
            continue
        ids: set[str] = set()
        for item in models:
            model = (item.get("id") or item.get("name")) if isinstance(item, dict) else item
            if isinstance(model, str) and model.strip() and model not in {"__discovered_model_catalog__", "__explicit_model_allowlist__"}:
                ids.add(model.strip())
        if ids:
            catalogs[str(provider).strip().casefold()] = ids
    return catalogs


def _routing_conflicts(
    host: dict[str, Any], refs: list[dict[str, Any]], aggregator: dict[str, Any], cfg: dict[str, Any], lang: str,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    occupied: dict[tuple[str, str], tuple[str, str]] = {}
    backups = state.parse_reference_model_chain(cfg.get("secondary_reference_model")) if cfg["enable_secondary_fallback"] else []
    catalogs = _saved_catalogs(host)
    for role, slots in (("aggregator", [aggregator]), ("advisor", refs), ("backup", backups)):
        missing = []
        for slot in slots:
            provider = str(slot.get("provider") or "").strip()
            model = str(slot.get("model") or "").strip()
            if not model:
                continue
            label = f"{provider}:{model}"
            key = decisions._slot_identity(slot)
            if key in occupied:
                previous_role, previous_label = occupied[key]
                models = f"{previous_label}, {label}"
                if decisions.blocks_collision(cfg, previous_role, role):
                    errors.append(i18n.msg("doctor_alias", lang=lang, models=models))
                else:
                    warnings.append(i18n.msg("doctor_shared_role", lang=lang, models=models))
            occupied[key] = role, label
            catalog = catalogs.get(provider.casefold())
            if catalog and model not in catalog:
                missing.append(label)
        if missing:
            warnings.append(i18n.msg(f"doctor_catalog_{role}", lang=lang, models=", ".join(missing)))
    auxiliary = host.get("auxiliary")
    aux = auxiliary.get("moa_reference") if isinstance(auxiliary, dict) else None
    chain = aux.get("fallback_chain") if isinstance(aux, dict) else None
    for entry in chain if isinstance(chain, list) else []:
        if not isinstance(entry, dict) or not entry.get("model"):
            continue
        if decisions._slot_identity(entry) in occupied:
            label = f"{entry.get('provider')}:{entry['model']}"
            warnings.append(i18n.msg("doctor_aux_conflict", lang=lang, models=label))
    return errors, warnings


@decisions.resolution_scope()
def run_structured(
    lang: str | None = None, *, config: dict[str, Any] | None = None,
    status: dict[str, Any] | None = None, telemetry: dict[str, Any] | None = None,
    host_config: dict[str, Any] | None = None, selected: str = "",
) -> dict[str, Any]:
    """Return structured health checks and formatted text in English or Vietnamese."""
    hermes_cfg = _load_hermes_config() if host_config is None else host_config
    selection = routes.selected(hermes_cfg, selected)
    preset_name, preset = selection.name, selection.values
    cfg = state.for_preset(preset_name, config)
    target_lang = state.normalize_language(lang) if lang is not None else i18n.active_language(cfg)
    issues: list[str] = []
    warnings: list[str] = []
    checks: list[dict[str, str]] = []

    def add_check(check_id: str, level: str, col_name: str, detail: str) -> None:
        checks.append({"id": check_id, "level": level, "name": col_name, "detail": detail})

    info = gate.status(cfg) if status is None else status
    mode = info.get("mode", "in_process")
    total_seams = int(info.get("total_seams") or len(gate._TARGETS))
    if info["installed"]:
        seam_desc = (
            i18n.msg("status_mode_native", lang=target_lang)
            if mode == "native_hooks"
            else f"{len(info['wrapped'])}/{total_seams} in-process seams" if target_lang == "en"
            else f"{len(info['wrapped'])}/{total_seams} điểm chặn in-process"
        )
        add_check(
            "gate",
            "ok",
            "gate",
            i18n.msg("doctor_gate_ok", lang=target_lang, plugin_version=info["plugin_version"], core_version=info["core_version"], seam_desc=seam_desc),
        )
    else:
        err = info.get("compat_error") or "gate not installed"
        issues.append(f"gate inactive: {err}")
        add_check("gate", "fail", "gate", i18n.msg("doctor_changed", lang=target_lang, names=err))

    pyproject_path = state.PLUGIN_DIR / "pyproject.toml"
    pm_problems: list[str] = []
    if pyproject_path.is_file():
        try:
            doc = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            bad_tables = [k for k in ("project", "build-system", "dependency-groups") if k in doc]
            if bad_tables:
                pm_problems.append(f"pyproject.toml declares packaging table(s) {bad_tables}")
        except Exception as exc:
            pm_problems.append(f"pyproject.toml parse error: {exc}")
    try:
        pm_decl = importlib.import_module("pm.plugin_declarations")
        decl = pm_decl.read_python_declaration(state.PLUGIN_DIR)
        if decl.installs_packages:
            pm_problems.append("PM read_python_declaration reports installs_packages=True")
    except Exception:
        pass
    if (state.PLUGIN_DIR / "state.json").exists():
        pm_problems.append("legacy state.json still inside plugin source directory")
    legacy_dir = state.PLUGIN_DIR / "reports"
    if legacy_dir.exists() or legacy_dir.is_symlink():
        detail = i18n.msg("legacy_files", lang=target_lang, path=str(legacy_dir))
        warnings.append(detail)
        add_check("legacy_reports", "warn", "reports", detail)
    if not pm_problems:
        add_check("pyproject_pm", "ok", "pyproject/pm", i18n.msg("doctor_pm_ok", lang=target_lang))
    else:
        issues.extend(pm_problems)
        add_check("pyproject_pm", "fail", "pyproject/pm", i18n.msg("doctor_pm_fail", lang=target_lang, detail="; ".join(pm_problems)))

    data_root = state.plugin_data_root()
    state_file = state.resolve_state_path()
    storage_ok = "plugins" not in data_root.parts
    if state_file.is_file():
        try:
            parsed_state = json.loads(state_file.read_text(encoding="utf-8"))
            if not isinstance(parsed_state, dict):
                storage_ok = False
                issues.append("state.json root is not a JSON object")
        except Exception as exc:
            storage_ok = False
            issues.append(f"state.json unreadable: {exc}")
    if storage_ok:
        add_check("plugin_data", "ok", "plugin-data", i18n.msg("doctor_data_ok", lang=target_lang, path=str(data_root)))
    else:
        add_check("plugin_data", "fail", "plugin-data", i18n.msg("doctor_data_fail", lang=target_lang, path=str(state_file)))

    aggregator = preset.get("aggregator") or {}
    refs = selection.advisors
    if selection.issue:
        key = "doctor_preset_zero" if selection.issue == "insufficient_advisors" else selection.issue
        issues.append(i18n.msg(key, lang=target_lang, preset=preset_name))
        add_check("moa_preset", "fail", "moa preset", issues[-1])
    else:
        cred_problems = [p for s in ([aggregator, *refs] if aggregator else refs) if (p := _check_slot_credentials(s))]
        if cred_problems:
            warnings.extend(cred_problems)
            add_check("moa_preset", "warn", "moa preset", i18n.msg("doctor_preset_warn", lang=target_lang, preset=preset_name, count=len(refs), problems="; ".join(cred_problems)))
        else:
            add_check("moa_preset", "ok", "moa preset", i18n.msg("doctor_preset_ok", lang=target_lang, preset=preset_name, count=len(refs)))

    route_errors, route_warnings = _routing_conflicts(hermes_cfg, refs, aggregator, cfg, target_lang)
    issues.extend(route_errors)
    warnings.extend(route_warnings)
    notes = route_errors + route_warnings
    add_check("routing", "fail" if route_errors else "warn" if notes else "ok", i18n.msg("doctor_routes", lang=target_lang),
              " ".join(notes) or i18n.msg("doctor_health_ready", lang=target_lang))

    if cfg.get("enable_secondary_fallback"):
        raw_sec = cfg.get("secondary_reference_model", "")
        chain = state.parse_reference_model_chain(raw_sec)
        valid_chain = decisions._valid_secondary_chain(raw_sec, aggregator or None)
        if not chain:
            issues.append("enable_secondary_fallback is True but secondary_reference_model is empty/invalid")
            add_check("fallback", "fail", "fallback", i18n.msg("doctor_fb_empty", lang=target_lang))
        elif len(valid_chain) != len(chain) or route_errors:
            issues.append(i18n.msg("doctor_fix_backup", lang=target_lang))
            add_check("fallback", "fail", "fallback", issues[-1])
        else:
            sec_probs = [p for s in valid_chain if (p := _check_slot_credentials(s))]
            if sec_probs:
                warnings.extend(sec_probs)
                add_check("fallback", "warn", "fallback", i18n.msg("doctor_fb_warn", lang=target_lang, count=len(valid_chain), problems="; ".join(sec_probs)))
            else:
                labels = ", ".join(f"{s['provider']}:{s['model']}" for s in valid_chain)
                add_check("fallback", "ok", "fallback", i18n.msg("doctor_fb_ok", lang=target_lang, labels=labels, attempts=cfg["fallback_trigger_attempts"]))
    else:
        add_check("fallback", "ok", "fallback", i18n.msg("doctor_fb_off", lang=target_lang))

    ladder = info["ladder"]
    budget = float(cfg.get("max_wait_budget_s") or 0.0)
    total_sleep = sum(ladder)
    agent = hermes_cfg.get("agent")
    liveness = agent.get("turn_liveness") if isinstance(agent, dict) else None
    timeout = _seconds(liveness.get("timeout_s"), 600) if isinstance(liveness, dict) else 600
    waits = min([total_sleep] + [n for n in (budget, cfg.get("max_elapsed_s", 0)) if n > 0])
    ladder_notes = []
    if ladder and 0 < budget < ladder[0]:
        ladder_notes.append(i18n.msg("doctor_ladder_warn", lang=target_lang, budget=budget, first=ladder[0]))
    if timeout and waits >= timeout:
        ladder_notes.append(i18n.msg("doctor_budget", lang=target_lang, wait=waits, timeout=timeout))
    if cfg["enable_secondary_fallback"] and cfg["fallback_trigger_attempts"] >= len(ladder) + 1:
        ladder_notes.append(i18n.msg("doctor_unreachable", lang=target_lang, threshold=cfg["fallback_trigger_attempts"], attempts=len(ladder) + 1))
    warnings.extend(ladder_notes)
    normal = i18n.msg("doctor_ladder_ok", lang=target_lang, attempts=len(ladder) + 1, total_sleep=total_sleep, hb_note="")
    add_check("ladder", "warn" if ladder_notes else "ok", "ladder", " ".join(ladder_notes) or normal)

    quorum = int(cfg.get("min_healthy_references") or 0)
    conflict = decisions.invalid_preset(cfg, refs, aggregator) if preset else ""
    if conflict:
        detail = i18n.msg("quorum_impossible", lang=target_lang, required=quorum or 1, available=len(refs)) if conflict == "insufficient_advisors" else i18n.msg(conflict, lang=target_lang)
        issues.append(detail)
        add_check("quorum", "fail", "quorum", detail)
    else:
        add_check("quorum", "ok", "quorum", i18n.msg("doctor_quorum_all", lang=target_lang) if quorum <= 0 else i18n.msg("doctor_quorum_min", lang=target_lang, count=quorum))

    summary_data = report.summary() if telemetry is None else telemetry
    tel = summary_data.get("reference_telemetry") or {}
    tel_calls = int(tel.get("calls") or 0)
    miss_reasons = tel.get("miss_reasons") or {}
    cache_warnings: list[str] = []
    caching = hermes_cfg.get("prompt_caching")
    ttl = str(caching.get("cache_ttl") if isinstance(caching, dict) else caching).lower()
    gap = cfg["adaptive_cache_keepalive_s"] if cfg["adaptive_fanout"] else 0
    ttl_seconds = {"5m": 300, "1h": 3600}.get(ttl)
    if gap and ttl in {"off", "false", "disabled", "0"}:
        cache_warnings.append(i18n.msg("doctor_cache_disabled", lang=target_lang))
    if gap and ttl_seconds and gap >= ttl_seconds:
        cache_warnings.append(i18n.msg("doctor_cache_gap", lang=target_lang, gap=gap, ttl=ttl_seconds))
    if info.get("monitor_missing"):
        cache_warnings.append(i18n.msg("doctor_changed", lang=target_lang, names=", ".join(info["monitor_missing"])))
    if str(preset.get("fanout") or "").strip().lower() == "per_iteration" and not cfg.get("adaptive_fanout"):
        cache_warnings.append(i18n.msg("doctor_warn_per_iter", lang=target_lang))
    relay_misses = int(miss_reasons.get("miss_provider_relay") or 0)
    if relay_misses > 0:
        cache_warnings.append(i18n.msg("doctor_warn_relay", lang=target_lang, count=relay_misses))
    avg_out = int(tel.get("avg_output_tokens") or 0)
    if tel_calls >= 3 and avg_out >= 4000 and not cfg.get("concise_advisory"):
        cache_warnings.append(i18n.msg("doctor_warn_verbose", lang=target_lang, avg_out=avg_out))
    if mode == "native_hooks" and info.get("opt_seams_degraded") and (
        cfg.get("adaptive_fanout") or cfg.get("chunked_context_trim", True) or cfg.get("concise_advisory")
    ):
        cache_warnings.append(
            i18n.msg("doctor_warn_opt_degraded", lang=target_lang, error=info.get("opt_seams_error") or "unavailable")
        )

    on_tag = i18n.msg("state_on", lang=target_lang)
    off_tag = i18n.msg("state_off", lang=target_lang)
    smart_state = i18n.msg(
        "status_smart_summary",
        lang=target_lang,
        adaptive=on_tag if cfg.get("adaptive_fanout") else off_tag,
        trim=on_tag if cfg.get("chunked_context_trim", True) else off_tag,
        concise=on_tag if cfg.get("concise_advisory") else off_tag,
        empty=on_tag if cfg.get("guard_empty_responses", True) else off_tag,
    )
    tel_note = (
        i18n.msg("doctor_cache_measured", lang=target_lang, calls=tel_calls, hit_pct=float(tel.get("cache_hit_pct") or 0.0), avg_out=avg_out)
        if tel_calls > 0
        else i18n.msg("doctor_cache_no_data", lang=target_lang)
    )
    if cache_warnings:
        warnings.extend(cache_warnings)
        detail = "; ".join(cache_warnings)
        if tel_calls > 0:
            detail = f"{detail} ({tel_note})"
        add_check("cache_efficiency", "warn", "cache & cost", i18n.msg("doctor_cache_warn", lang=target_lang, detail=detail))
    else:
        add_check("cache_efficiency", "ok", "cache & cost", i18n.msg("doctor_cache_ok", lang=target_lang, smart_state=smart_state, telemetry_note=tel_note))

    ok = len(issues) == 0
    title = i18n.msg("doctor_title", lang=target_lang)
    verdict_line = (
        i18n.msg("doctor_verdict_healthy", lang=target_lang)
        if ok and not warnings
        else i18n.msg("doctor_verdict_warnings", lang=target_lang)
        if ok
        else i18n.msg("doctor_verdict_issues", lang=target_lang, count=len(issues))
    )
    badge_map = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]"}
    lines = [title, *[f"  {badge_map[c['level']]} {c['name']:<13} {c['detail']}" for c in checks], verdict_line]
    return {
        "ok": ok,
        "has_warnings": bool(warnings),
        "title": title,
        "verdict": verdict_line,
        "checks": checks,
        "preset": preset_name,
        "advisors": len(refs),
        "required": decisions._required_healthy_count(cfg, len(refs)),
        "attempts": info["ladder_attempts"],
        "ready": bool(ok and info["installed"] and cfg["enabled"]),
        "issues": issues,
        "warnings": warnings,
        "text": "\n".join(lines),
    }


def run(lang: str | None = None) -> tuple[bool, str]:
    """Run static health checks without network calls or token spend."""
    res = run_structured(lang=lang)
    return bool(res["ok"]), str(res["text"])
