"""`/true-moa` — in-session bilingual control switch (`en` default + `vi`)."""

from __future__ import annotations

import json
from typing import Any

from . import doctor, gate, i18n, report, state


def configure_language(tokens: list[str]) -> tuple[bool, str]:
    """Show or update the active True MoA language (`en` or `vi`)."""
    if not tokens:
        lang = i18n.active_language()
        return True, i18n.msg("lang_current", lang=lang)
    raw = " ".join(tokens).strip()
    if not state.is_supported_language(raw):
        return False, i18n.msg("lang_invalid")
    norm = state.normalize_language(raw)
    state.save({"language": norm})
    return True, i18n.msg("lang_set", lang=norm)


def configure_ladder(tokens: list[str]) -> tuple[bool, str]:
    """Show or update the retry ladder from slash or CLI tokens."""
    lang = i18n.active_language()
    if not tokens:
        cfg = state.load()
        current = state.effective_ladder(cfg)
        source, attempts = state.ladder_source(cfg)
        return True, i18n.msg("ladder_show", lang=lang, ladder=" → ".join(f"{x:g}s" for x in current), source=source, attempts=attempts)

    head = tokens[0].strip().lower()
    if head == "sync":
        cfg = state.save({"sync_hermes_retries": True, "custom_retries": 0})
        current = state.effective_ladder(cfg)
        _src, attempts = state.ladder_source(cfg)
        return True, i18n.msg("ladder_synced", lang=lang, attempts=attempts, ladder=" → ".join(f"{x:g}s" for x in current))

    if head == "custom":
        if len(tokens) < 2:
            return False, i18n.msg("ladder_custom_usage", lang=lang)
        try:
            count = int(tokens[1].strip())
        except ValueError:
            return False, i18n.msg("ladder_custom_invalid", lang=lang, raw=tokens[1])
        if count < 0 or count > 25:
            return False, i18n.msg("ladder_custom_range", lang=lang)
        cfg = state.save({"custom_retries": count})
        current = state.effective_ladder(cfg)
        src, attempts = state.ladder_source(cfg)
        return True, i18n.msg("ladder_custom_set", lang=lang, source=src, attempts=attempts, ladder=" → ".join(f"{x:g}s" for x in current))

    raw = ",".join(tokens)
    parsed = state.parse_ladder(raw, strict=True)
    if not parsed:
        return False, i18n.msg("ladder_step_invalid", lang=lang)
    cfg = state.save({"ladder": parsed, "sync_hermes_retries": False, "custom_retries": 0})
    current = state.effective_ladder(cfg)
    return True, i18n.msg("ladder_manual_set", lang=lang, attempts=len(current) + 1, ladder=" → ".join(f"{x:g}s" for x in current))


def configure_fallback(tokens: list[str]) -> tuple[bool, str]:
    """Show or update secondary reference fallback from slash or CLI tokens."""
    lang = i18n.active_language()
    if not tokens:
        cfg = state.load()
        if cfg.get("enable_secondary_fallback") and cfg.get("secondary_reference_model"):
            return True, i18n.msg("fb_show_enabled", lang=lang, models=cfg["secondary_reference_model"], attempts=cfg["fallback_trigger_attempts"])
        return True, i18n.msg("fb_show_disabled", lang=lang)

    if len(tokens) == 1 and tokens[0].strip().lower() in {"off", "disable", "none"}:
        state.save({"enable_secondary_fallback": False})
        return True, i18n.msg("fb_off", lang=lang)

    trigger: int | None = None
    spec_tokens = tokens
    if len(tokens) >= 2 and tokens[0].strip().isdigit():
        trigger = int(tokens[0].strip())
        if trigger < 1 or trigger > 10:
            return False, i18n.msg("fb_trigger_range", lang=lang)
        spec_tokens = tokens[1:]

    raw_spec = ",".join(part.strip() for tok in spec_tokens for part in tok.split(",") if part.strip())
    segments = [seg.strip() for seg in raw_spec.split(",") if seg.strip()]
    chain = state.parse_reference_model_chain(raw_spec)
    if not segments or len(chain) == 0:
        return False, i18n.msg("fb_spec_invalid", lang=lang)
    for seg in segments:
        if state.parse_reference_model_string(seg) is None:
            return False, i18n.msg("fb_entry_invalid", lang=lang, raw=seg)
    if any(entry["provider"].lower() == "moa" for entry in chain):
        return False, i18n.msg("fb_moa_forbidden", lang=lang)

    normalized_spec = ", ".join(f"{entry['provider']}:{entry['model']}" for entry in chain)
    patch: dict[str, object] = {
        "enable_secondary_fallback": True,
        "secondary_reference_model": normalized_spec,
    }
    if trigger is not None:
        patch["fallback_trigger_attempts"] = trigger

    def validate(config: dict[str, Any]) -> None:
        doctor.validate_backup_settings(config, patch)

    try:
        cfg = state.save(patch, validate=validate)
    except ValueError as exc:
        return False, str(exc)
    return True, i18n.msg("fb_armed", lang=lang, models=cfg["secondary_reference_model"], attempts=cfg["fallback_trigger_attempts"])


def configure_quorum(tokens: list[str]) -> tuple[bool, str]:
    """Show or update min_healthy_references (`all` or `1..8`)."""
    lang = i18n.active_language()
    if not tokens:
        cfg = state.load()
        q = int(cfg.get("min_healthy_references") or 0)
        label = i18n.msg("status_quorum_all", lang=lang) if q <= 0 else i18n.msg("status_quorum_min", lang=lang, count=q)
        return True, i18n.msg("quorum_show", lang=lang, label=label)

    head = tokens[0].strip().lower()
    if head in {"all", "0", "strict", "off"}:
        state.save({"min_healthy_references": 0})
        return True, i18n.msg("quorum_all_set", lang=lang)

    try:
        count = int(head)
    except ValueError:
        return False, i18n.msg("quorum_usage", lang=lang)
    if count < 1 or count > 8:
        return False, i18n.msg("quorum_range", lang=lang)
    cfg = state.save({"min_healthy_references": count})
    return True, i18n.msg("quorum_set", lang=lang, count=cfg["min_healthy_references"])


def _parse_on_off(raw: str) -> bool | None:
    norm = raw.strip().lower()
    if norm in {"on", "enable", "true", "1"}:
        return True
    if norm in {"off", "disable", "false", "0"}:
        return False
    return None


def configure_smart(tokens: list[str]) -> tuple[bool, str]:
    """Show or update Smart Caching & Cost Optimization toggles."""
    lang = i18n.active_language()
    on_tag = i18n.msg("state_on", lang=lang)
    off_tag = i18n.msg("state_off", lang=lang)
    if not tokens:
        cfg = state.load()
        return True, i18n.msg(
            "smart_show",
            lang=lang,
            adaptive=on_tag if cfg.get("adaptive_fanout") else off_tag,
            interval=int(cfg.get("adaptive_max_interval") or 5),
            keepalive=int(cfg.get("adaptive_cache_keepalive_s") or 0),
            trim=on_tag if cfg.get("chunked_context_trim", True) else off_tag,
            concise=on_tag if cfg.get("concise_advisory") else off_tag,
            empty=on_tag if cfg.get("guard_empty_responses", True) else off_tag,
            sticky=int(cfg.get("fallback_sticky_s") or 0),
        )

    head = tokens[0].strip().lower()
    direct_flag = _parse_on_off(head)
    if direct_flag is not None and len(tokens) == 1:
        cfg = state.save({"adaptive_fanout": direct_flag})
        return True, i18n.msg(
            "smart_adaptive_set",
            lang=lang,
            state=on_tag if cfg["adaptive_fanout"] else off_tag,
            interval=cfg["adaptive_max_interval"],
            keepalive=cfg["adaptive_cache_keepalive_s"],
        )

    if head in {"adaptive", "concise", "trim", "empty"} and len(tokens) == 2:
        flag = _parse_on_off(tokens[1])
        if flag is None:
            return False, i18n.msg("smart_usage", lang=lang)
        key_map = {
            "adaptive": ("adaptive_fanout", "smart_adaptive_set"),
            "concise": ("concise_advisory", "smart_concise_set"),
            "trim": ("chunked_context_trim", "smart_trim_set"),
            "empty": ("guard_empty_responses", "smart_empty_set"),
        }
        setting_key, msg_key = key_map[head]
        cfg = state.save({setting_key: flag})
        return True, i18n.msg(
            msg_key,
            lang=lang,
            state=on_tag if cfg[setting_key] else off_tag,
            interval=cfg["adaptive_max_interval"],
            keepalive=cfg["adaptive_cache_keepalive_s"],
        )

    if head in {"interval", "keepalive", "sticky"} and len(tokens) == 2:
        spec = {
            "interval": ("adaptive_max_interval", 2, 20, "smart_interval_set", "smart_interval_invalid"),
            "keepalive": ("adaptive_cache_keepalive_s", 0, 3600, "smart_keepalive_set", "smart_keepalive_invalid"),
            "sticky": ("fallback_sticky_s", 0, 3600, "smart_sticky_set", "smart_sticky_invalid"),
        }[head]
        skey, lo, hi, ok_msg, err_msg = spec
        try:
            num = int(tokens[1].strip())
        except ValueError:
            return False, i18n.msg(err_msg, lang=lang)
        if num < lo or num > hi:
            return False, i18n.msg(err_msg, lang=lang)
        cfg = state.save({skey: num})
        return True, i18n.msg(ok_msg, lang=lang, interval=cfg[skey], keepalive=cfg[skey], sticky=cfg[skey])

    return False, i18n.msg("smart_usage", lang=lang)


def format_cache_telemetry() -> str:
    """Render measured per-reference prefix-cache hit rates and miss diagnoses."""
    lang = i18n.active_language()
    summary = report.summary()
    counters = summary["counters"]
    tel = summary.get("reference_telemetry") or {}
    calls = int(tel.get("calls") or 0)
    if calls == 0:
        return i18n.msg("cache_empty", lang=lang, days=summary["days"])

    miss_reasons = tel.get("miss_reasons") or {}
    diag_parts = [
        f"{i18n.msg(f'diag_{k}', lang=lang)}={v}"
        for k, v in sorted(miss_reasons.items(), key=lambda kv: (-kv[1], kv[0]))
        if v > 0
    ]
    def average(metrics: dict[str, Any], field: str, unit: str = "") -> str:
        value = metrics.get(field)
        return f"{value:,}{unit}" if value is not None else "—"

    by_model = tel.get("by_model") or []
    model_lines = [
        i18n.msg(
            "cache_model_row",
            lang=lang,
            label=item["label"],
            calls=int(item["calls"]),
            hit_pct=float(item["cache_hit_pct"]),
            avg_out=average(item, "avg_measured_output_tokens"),
            latency_ms=average(item, "avg_latency_ms", " ms"),
            diag=i18n.msg("diag_" + str(item["top_diagnosis"]), lang=lang),
        )
        for item in by_model
    ]
    none_tag = i18n.msg("cache_none", lang=lang)
    total_prompt = (
        int(tel.get("total_input_tokens") or 0)
        + int(tel.get("total_cache_read_tokens") or 0)
        + int(tel.get("total_cache_write_tokens") or 0)
    )
    price = "—"
    if tel["priced_calls"]:
        price = "$" + str(tel["cost_usd"])
        if tel["included_calls"] == tel["priced_calls"]:
            price = i18n.msg("cost_included", lang=lang)
        elif tel["estimated_calls"]:
            price = i18n.msg("cost_estimated", lang=lang, price=price)
    latency = f"{tel['p50_ms']} / {tel['p95_ms']} ms" if tel["timed_calls"] else "—"
    recovery = f"{tel['recovered_runs']}/{tel['retried_runs']}" if tel["retried_runs"] else "—"
    legacy = tel["uncertain_usage_calls"]
    paired = tel["reasoning_output_calls"]
    percent = tel["measured_reasoning_pct"]
    reasoning = f"{percent:.1f}%" if percent is not None else "—"
    if 0 < paired < calls:
        reasoning += f" · {paired}/{calls}"
    return i18n.msg(
        "cache_report",
        price=price, priced=tel["priced_calls"], latency=latency, recovery=recovery, backups=tel["backup_calls"],
        legacy_usage=(" · " + i18n.msg("legacy_usage", lang=lang, count=legacy)) if legacy else "",
        success=f"{tel['success_pct']}%" if tel["classified_calls"] else "—",
        lang=lang,
        days=summary["days"],
        calls=calls,
        adaptive_skips=counters.get("adaptive_fanout_skipped", 0),
        sticky_reused=counters.get("sticky_fallback_reused", 0),
        hit_pct=float(tel.get("cache_hit_pct") or 0.0),
        cache_read=int(tel.get("total_cache_read_tokens") or 0),
        prompt_total=total_prompt,
        input_tokens=int(tel.get("total_input_tokens") or 0),
        cache_write=int(tel.get("total_cache_write_tokens") or 0),
        prefix_pct=float(tel.get("avg_prefix_match_pct") or 0.0),
        latency_ms=average(tel, "avg_latency_ms", " ms"),
        output_tokens=average(tel, "total_output_tokens") if tel["output_calls"] else "—",
        avg_out=average(tel, "avg_measured_output_tokens"),
        reasoning_pct=reasoning,
        trims=counters.get("chunked_trim_applied", 0),
        empty_rej=counters.get("empty_response_rejected", 0),
        diag_summary=", ".join(diag_parts) or none_tag,
        models_body="\n".join(model_lines) or f"    · {none_tag}",
    )


def _status_block() -> str:
    base = state.load()
    host = doctor._load_hermes_config()
    preset, _ = doctor.active_preset(host)
    cfg = state.for_preset(preset, base)
    lang = i18n.active_language(cfg)
    info = gate.status(cfg, host_config=host, base_config=base, selected_preset="")
    summary = report.summary()
    health = doctor.run_structured(lang, config=base, host_config=host, status=info, telemetry=summary)
    counters = summary["counters"]
    ladder = " → ".join(f"{item:g}s" for item in info["ladder"])
    budget = float(info.get("max_wait_budget_s") or 0.0)
    budget_label = i18n.msg("status_budget_cap", lang=lang, budget=budget) if budget > 0 else i18n.msg("status_budget_unbounded", lang=lang)
    source = str(info.get("ladder_source") or "manual")
    attempts = int(info.get("ladder_attempts") or (len(info["ladder"]) + 1))
    quorum = int(info.get("min_healthy_references") or 0)
    quorum_desc = i18n.msg("status_quorum_all", lang=lang) if quorum <= 0 else i18n.msg("status_quorum_min", lang=lang, count=quorum)
    total_seams = int(info.get("total_seams") or len(gate._TARGETS))
    mode_tag = (
        i18n.msg("status_mode_native", lang=lang)
        if info.get("mode") == "native_hooks"
        else i18n.msg("status_mode_seams", lang=lang, count=len(info["wrapped"]), total=total_seams)
    )
    headline = (
        i18n.msg("status_armed" if health["ready"] else "status_not_ready", lang=lang)
        if info["installed"] and info["enabled"]
        else i18n.msg("status_standby", lang=lang)
        if info["installed"]
        else i18n.msg("status_uninstalled", lang=lang)
    )
    fallback_desc = (
        i18n.msg(
            "status_fb_enabled",
            lang=lang,
            models=info.get("secondary_reference_model", ""),
            attempts=info.get("fallback_trigger_attempts", 2),
            sticky=info.get("fallback_sticky_s", 300),
        )
        if info.get("enable_secondary_fallback") and info.get("secondary_reference_model")
        else i18n.msg("status_fb_disabled", lang=lang)
    )
    on_tag = i18n.msg("state_on", lang=lang)
    off_tag = i18n.msg("state_off", lang=lang)
    smart_desc = i18n.msg(
        "status_smart_summary",
        lang=lang,
        adaptive=on_tag if info.get("adaptive_fanout") else off_tag,
        trim=on_tag if info.get("chunked_context_trim", True) else off_tag,
        concise=on_tag if info.get("concise_advisory") else off_tag,
        empty=on_tag if info.get("guard_empty_responses", True) else off_tag,
    )
    if health.get("capabilities"):
        smart_desc = health["capabilities"]["label"]
    text = i18n.msg(
        "status_block",
        lang=lang,
        headline=headline,
        preset=preset or "-",
        available=health["advisors"],
        required=health["required"],
        core_version=info["core_version"],
        target_core=info["target_core"],
        plugin_version=info["plugin_version"],
        mode_tag=mode_tag,
        wrapped=", ".join(info["wrapped"]) or "none",
        ladder=ladder,
        budget_label=budget_label,
        source=source,
        attempts=attempts,
        budget=budget,
        quorum_desc=quorum_desc,
        impersonation=i18n.msg("status_blocked" if info["block_aggregator_fallback"] else "status_allowed", lang=lang),
        fallback_desc=fallback_desc,
        smart_desc=smart_desc,
        cache_desc=i18n.msg("status_cache_unconditional", lang=lang),
        days=summary["days"],
        retries=counters["reference_retry"],
        switches=counters["reference_fallback_switched"],
        sticky_hits=counters.get("sticky_fallback_reused", 0),
        adaptive_skips=counters.get("adaptive_fanout_skipped", 0),
        quorum_hits=counters.get("quorum_accepted", 0),
        outages=counters["reference_outage"],
        blocked=counters["aggregator_fallback_blocked"],
    )
    if info["enabled"] and info["installed"] and health["issues"]:
        text += "\n  " + health["issues"][0]
    if info["compat_error"]:
        extra = [i18n.msg("status_compat_failed", lang=lang, error=info["compat_error"])]
        extra.extend(f"                  · {item}" for item in info["compat_missing"])
        return text + "\n" + "\n".join(extra)
    if cfg["advisor_mode"] == "strategic":
        text += "\n" + i18n.msg("advisor_status", lang=lang, mode=i18n.msg("strategic_mode_label", lang=lang), budget=cfg["advisor_budget"],
                                simulation=on_tag if cfg["simulate_advisor"] else off_tag)
        text += "\n" + health["capabilities"]["detail"]
    else:
        text += "\n" + i18n.msg("classic_preview", lang=lang, configured=health["configured_attempts"],
                                attempts=health["attempts"], wait=health["preview"]["total_sleep_s"])
    return text


def handle(raw_args: str) -> str:
    parts = (raw_args or "").strip().split()
    action = parts[0].lower() if parts else "status"
    lang = i18n.active_language()

    if action in {"on", "enable", "arm"}:
        config = state.set_enabled(True)
        installed = gate.install()
        if not installed.get("ok"):
            missing = "\n".join(f"  · {item}" for item in installed.get("missing", []))
            return i18n.msg("armed_fail", lang=lang, error=installed.get("error", "unknown"), missing=missing)
        report.event("gate_armed")
        ladder = " → ".join(f"{item:g}s" for item in state.effective_ladder(config))
        return i18n.msg("armed_ok", lang=lang, ladder=ladder)

    if action in {"off", "disable", "disarm"}:
        state.set_enabled(False)
        report.event("gate_disarmed")
        return i18n.msg("disarmed_ok", lang=lang)

    if action in {"retry", "reinstall"}:
        result = gate.install(force=True)
        if not result.get("ok"):
            missing = "\n".join(f"  · {item}" for item in result.get("missing", []))
            return i18n.msg("reverify_fail", lang=lang, error=result.get("error", "unknown"), missing=missing)
        if result.get("mode") == "native_hooks":
            return i18n.msg("reverified_native", lang=lang, core_version=result["core_version"], wrapped=", ".join(result.get("wrapped", [])))
        return i18n.msg("reverified_seams", lang=lang, core_version=result["core_version"], count=len(result.get("wrapped", [])))

    if action in {"lang", "language", "locale"}:
        _ok, msg_text = configure_language(parts[1:])
        return msg_text

    if action == "ladder":
        _ok, msg_text = configure_ladder(parts[1:])
        return msg_text

    if action == "fallback":
        _ok, msg_text = configure_fallback(parts[1:])
        return msg_text

    if action == "quorum":
        _ok, msg_text = configure_quorum(parts[1:])
        return msg_text

    if action == "smart":
        _ok, msg_text = configure_smart(parts[1:])
        return msg_text

    if action in {"cache", "telemetry"}:
        return format_cache_telemetry()

    if action == "doctor":
        _ok, msg_text = doctor.run()
        return msg_text

    if action == "report":
        summary = report.summary()
        rows = report.tail(10)
        body = "\n".join(
            f"  {row.get('utc', '')} {row.get('event', '')} "
            + json.dumps({k: v for k, v in row.items() if k not in {"ts", "utc", "event"}}, ensure_ascii=False)
            for row in rows
        )
        return i18n.msg(
            "report_header",
            lang=lang,
            days=summary["days"],
            counters=json.dumps(summary["counters"]),
            body=body or i18n.msg("report_empty", lang=lang),
        )

    if action in {"status", "show", ""}:
        return _status_block()

    return i18n.msg("usage", lang=lang)
