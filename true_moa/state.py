"""Runtime configuration for the True MoA gate.

The live Hermes PluginContext settings are authoritative while the gateway is
running. ``<HERMES_HOME>/plugin-data/true-moa/state.json`` is the standalone CLI
snapshot and fallback when no PluginContext has been bound — never inside the
plugin source directory, which Hermes PM hashes for workspace currency.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent.parent
# Optional sandbox override used by offline tests; None resolves dynamically to plugin-data/true-moa/state.json.
STATE_PATH: Path | None = None
SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "vi")
DEFAULT_LANGUAGE = "en"

DEFAULTS: dict[str, Any] = {
    "language": "en",
    "enabled": True,
    "sync_hermes_retries": False,
    "custom_retries": 0,
    "ladder": [15, 30, 60, 60, 60],
    "block_aggregator_fallback": True,
    "max_wait_budget_s": 0.0,
    "max_elapsed_s": 0.0,
    "cooldown_s": 0,
    "enable_secondary_fallback": False,
    "secondary_reference_model": "",
    "fallback_trigger_attempts": 2,
    "min_healthy_references": 0,
    "advisor_mode": "classic",
    "advisor_budget": 4,
    "simulate_advisor": False,
    "review_decisions": True,
    "review_before_release": False,
    "review_after_release": False,
    "adaptive_fanout": False,
    "adaptive_max_interval": 5,
    "adaptive_cache_keepalive_s": 240,
    "chunked_context_trim": True,
    "concise_advisory": False,
    "guard_empty_responses": True,
    "fallback_sticky_s": 300,
    "preset_overrides": [],
}
GLOBAL_FIELDS = frozenset({"enabled", "language", "preset_overrides"})
RETRY_FIELDS = frozenset({"sync_hermes_retries", "custom_retries", "ladder"})
BACKUP_FIELDS = frozenset({"secondary_reference_model", "enable_secondary_fallback"})

_VI_ALIASES = frozenset({"vi", "vn", "vi-vn", "vietnamese", "tiếng việt", "tieng viet"})
_EN_ALIASES = frozenset({"en", "en-us", "en-gb", "english", "tiếng anh", "tieng anh"})


def is_supported_language(raw: Any) -> bool:
    """Return True when raw names a supported English or Vietnamese locale."""
    if not isinstance(raw, str):
        return False
    cleaned = raw.strip().lower().replace("_", "-")
    return cleaned in _VI_ALIASES or cleaned in _EN_ALIASES or cleaned.startswith("vi-") or cleaned.startswith("en-")


def normalize_language(raw: Any) -> str:
    """Normalize user language choice to 'en' (default) or 'vi'."""
    if not isinstance(raw, str):
        return DEFAULT_LANGUAGE
    cleaned = raw.strip().lower().replace("_", "-")
    if cleaned in _VI_ALIASES or cleaned.startswith("vi-"):
        return "vi"
    if cleaned in _EN_ALIASES or cleaned.startswith("en-"):
        return "en"
    return DEFAULT_LANGUAGE


def resolve_hermes_home() -> Path:
    """Resolve the active Hermes home at call time (supports multi-profile scopes)."""
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        pass
    raw_env = os.environ.get("HERMES_HOME", "").strip()
    if raw_env:
        return Path(os.path.expanduser(os.path.expandvars(raw_env)))
    suffix = os.environ.get("HERMES_DATA_DIR_SUFFIX", "")
    if os.name == "nt":
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
        return base / f"hermes{suffix}"
    return Path.home() / f".hermes{suffix}"


def plugin_data_root() -> Path:
    """Return ``<HERMES_HOME>/plugin-data/true-moa`` outside the plugin install tree."""
    return resolve_hermes_home() / "plugin-data" / "true-moa"


def resolve_state_path(*, ignore_override: bool = False) -> Path:
    """Return the active state.json path (sandbox override if set, else plugin-data)."""
    if not ignore_override and STATE_PATH is not None:
        return STATE_PATH
    return plugin_data_root() / "state.json"


def _parse_single_reference_model(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        p = str(raw.get("provider") or "").strip()
        m = str(raw.get("model") or "").strip()
        if p and m:
            return {"provider": p, "model": m, "enabled": True}
        return None
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or ":" not in val:
        return None
    provider, model = val.split(":", 1)
    if provider.strip() and model.strip():
        return {"provider": provider.strip(), "model": model.strip(), "enabled": True}
    return None


def parse_reference_model_chain(raw: Any) -> list[dict[str, Any]]:
    """Parse comma-separated 'provider:model' specs or list/dict into deduplicated slot specs."""
    items: list[Any]
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    elif isinstance(raw, dict):
        items = [raw]
    else:
        return []
    chain: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        parsed = _parse_single_reference_model(item)
        if parsed is None:
            continue
        key = (parsed["provider"].lower(), parsed["model"].lower())
        if key not in seen:
            seen.add(key)
            chain.append(parsed)
    return chain


def parse_reference_model_string(raw: Any) -> dict[str, Any] | None:
    """Parse 'provider:model' or dict into a valid Hermes reference model spec."""
    if isinstance(raw, str) and "," in raw:
        chain = parse_reference_model_chain(raw)
        return chain[0] if chain else None
    return _parse_single_reference_model(raw)


def _parse_custom_retries(val: Any) -> int:
    try:
        f = float(val or 0)
        return max(0, min(25, int(f))) if math.isfinite(f) else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def _read_hermes_api_max_retries(host_config: dict[str, Any] | None = None) -> int:
    try:
        if host_config is None:
            from hermes_cli import config
            host_config = getattr(config, "load_config_readonly", config.load_config)()
        cfg = host_config or {}
        val = int(cfg.get("agent", {}).get("api_max_retries", 3))
        return max(1, min(25, val))
    except Exception:
        pass
    try:
        import yaml
        cfg = yaml.safe_load((resolve_hermes_home() / "config.yaml").read_text(encoding="utf-8")) or {}
        val = int(cfg.get("agent", {}).get("api_max_retries", 3))
        return max(1, min(25, val))
    except Exception:
        return 3


def generate_ladder(attempts: int) -> list[float]:
    if attempts <= 1:
        return []
    intervals = min(24, attempts - 1)
    base_ramp = [10.0, 15.0, 20.0, 30.0, 45.0, 60.0]
    if intervals <= len(base_ramp):
        return [float(x) for x in base_ramp[:intervals]]
    return [float(x) for x in (base_ramp + [60.0] * (intervals - len(base_ramp)))]


def effective_ladder(config: dict[str, Any] | None = None, *, host_config: dict[str, Any] | None = None) -> list[float]:
    if config is None:
        config = load()
    custom = _parse_custom_retries(config.get("custom_retries"))
    if custom > 0:
        return generate_ladder(custom)
    if config.get("sync_hermes_retries"):
        attempts = _read_hermes_api_max_retries(host_config)
        return generate_ladder(attempts)
    return [float(x) for x in config.get("ladder") or DEFAULTS["ladder"]]


def ladder_source(config: dict[str, Any] | None = None, *, ladder: list[float] | None = None) -> tuple[str, int]:
    """Returns (source_name, attempts_count) e.g. ('custom', 5), ('sync', 13), ('manual', len(ladder)+1)."""
    if config is None:
        config = load()
    attempts = len(effective_ladder(config) if ladder is None else ladder) + 1
    custom = _parse_custom_retries(config.get("custom_retries"))
    if custom > 0:
        return "custom", attempts
    if config.get("sync_hermes_retries"):
        return "sync", attempts
    return "manual", attempts


_lock = threading.RLock()
_ctx_ref: Any = None
_legacy_state_checked = False
_config_generation = 0


def config_generation() -> int:
    with _lock:
        return _config_generation


def strategic_presets(config: dict[str, Any] | None = None) -> tuple[bool, list[str]]:
    cfg = load() if config is None else config
    default_strategic = cfg.get("advisor_mode") == "strategic"
    overrides = sorted(
        entry["name"]
        for entry in cfg.get("preset_overrides", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and (entry.get("settings") or {}).get("advisor_mode") == "strategic"
    )
    return default_strategic, overrides


def any_release_checkpoints(config: dict[str, Any] | None = None) -> bool:
    cfg = load() if config is None else config
    if cfg.get("advisor_mode") == "strategic" and (cfg.get("review_before_release") or cfg.get("review_after_release")):
        return True
    for entry in cfg.get("preset_overrides", []):
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        effective = for_preset(entry["name"], cfg)
        if effective.get("advisor_mode") == "strategic" and (effective.get("review_before_release") or effective.get("review_after_release")):
            return True
    return False


def _native_mode_active() -> bool:
    if not __package__:
        return False
    try:
        from . import gate
    except ImportError:
        return False
    return bool(getattr(gate, "_native_mode_active", False))


def validate_prospective_config(
    current_base: dict[str, Any], merged_base: dict[str, Any], *, native_mode: bool, lang: str = "",
) -> None:
    if not native_mode:
        return
    cur_default, cur_overrides = strategic_presets(current_base)
    new_default, new_overrides = strategic_presets(merged_base)
    introduced = (new_default and not cur_default) or bool(set(new_overrides) - set(cur_overrides))
    if not introduced:
        names = {
            entry["name"]
            for source in (current_base, merged_base)
            for entry in source.get("preset_overrides", [])
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        }
        introduced = any(
            for_preset(name, merged_base).get("advisor_mode") == "strategic"
            and for_preset(name, current_base).get("advisor_mode") != "strategic"
            for name in names
        )
    if introduced:
        target_lang = normalize_language(lang or merged_base.get("language"))
        message = "Strategic Advisor requires the in-process Hermes integration."
        if __package__:
            try:
                from . import i18n
                message = i18n.msg("strategic_native", lang=target_lang)
            except ImportError:
                pass
        raise ValueError(message)


def migrate_legacy_state(legacy_path: Path | None = None, target_path: Path | None = None) -> bool:
    """Evacuate legacy ``plugins/true-moa/state.json`` into ``plugin-data/true-moa/state.json``."""
    global _legacy_state_checked
    default_paths = legacy_path is None and target_path is None
    if default_paths and _legacy_state_checked:
        return False
    src = legacy_path if legacy_path is not None else (PLUGIN_DIR / "state.json")
    dst = target_path if target_path is not None else resolve_state_path(ignore_override=True)
    with _lock:
        if default_paths and _legacy_state_checked:
            return False
        if not src.exists():
            if default_paths:
                _legacy_state_checked = True
            return False
        try:
            if src.resolve() == dst.resolve():
                if default_paths:
                    _legacy_state_checked = True
                return False
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                handle, temp_path = tempfile.mkstemp(prefix=".state-mig-", suffix=".json", dir=str(dst.parent))
                os.close(handle)
                try:
                    shutil.copy2(src, temp_path)
                    os.replace(temp_path, dst)
                except BaseException:
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass
                    raise
            src.unlink(missing_ok=True)
            if default_paths and not src.exists():
                _legacy_state_checked = True
            return True
        except OSError as exc:
            logger.warning("true-moa: could not migrate legacy state.json (%s)", exc)
            return False


def bind_context(ctx: Any) -> None:
    """Bind the process PluginContext so the settings UI and gate share one source."""
    global _ctx_ref
    with _lock:
        _ctx_ref = ctx


def _read_state_file() -> dict[str, Any] | None:
    if STATE_PATH is None:
        migrate_legacy_state()
    target = resolve_state_path()
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("true-moa: state.json unreadable (%s) — using defaults", exc)
        return None
    return value if isinstance(value, dict) else None


def _hermes_context() -> bool:
    return type(_ctx_ref).__module__ in {"hermes_cli.plugins_context", "hermes_cli.plugins"} and getattr(_ctx_ref, "plugin_id", "") == "true-moa"


def _entry_settings(config: dict[str, Any]) -> dict[str, Any]:
    entry = (config.get("plugins") or {}).get("entries", {}).get("true-moa") or {}
    source = {**(entry.get("config") or {}), **(entry.get("settings") or {})}
    return {k: source[k] for k in DEFAULTS if source.get(k) is not None}


def _read_ctx_settings(host_config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = _ctx_ref
    if _hermes_context() or ctx is None:
        if host_config is not None:
            return _entry_settings(host_config)
        try:
            from hermes_cli.config import load_config_readonly
        except ImportError:
            pass
        else:
            return _entry_settings(load_config_readonly() or {})
    if ctx is None or not callable(getattr(ctx, "get_config", None)):
        return None
    values: dict[str, Any] = {}
    for key in DEFAULTS:
        try:
            value = ctx.get_config(key, None)
        except Exception as exc:
            logger.warning("true-moa: could not read plugin setting %s (%s)", key, exc)
            continue
        if value is not None:
            values[key] = value
    return values or None


INTEGER_LIMITS = {
    "advisor_budget": (0, 32),
    "custom_retries": (0, 25),
    "cooldown_s": (0, 3600),
    "fallback_trigger_attempts": (1, 10),
    "min_healthy_references": (0, 8),
    "adaptive_max_interval": (2, 20),
    "adaptive_cache_keepalive_s": (0, 3600),
    "fallback_sticky_s": (0, 3600),
}


def parse_ladder(value: Any, *, strict: bool = False) -> list[float]:
    if isinstance(value, str):
        try:
            if value.lstrip().startswith("["):
                value = json.loads(value)
            else:
                value = [float(part) for part in value.split(",") if part.strip()]
        except (ValueError, OverflowError):
            return []
    if not isinstance(value, list) or (strict and len(value) > 24):
        return []
    clean = []
    for step in value[:24]:
        if isinstance(step, (float, int)) and not isinstance(step, bool) and 0 <= step <= sys.float_info.max:
            clean.append(float(step))
        elif strict:
            return []
    return clean if math.isfinite(sum(clean)) else []


def _normalise_values(raw: Any) -> dict[str, Any]:
    config: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return config
    if "language" in raw and raw.get("language") is not None:
        config["language"] = normalize_language(raw.get("language"))
    if isinstance(raw.get("enabled"), bool):
        config["enabled"] = raw["enabled"]
    if raw.get("advisor_mode") in ("classic", "strategic"):
        config["advisor_mode"] = raw["advisor_mode"]

    ladder = parse_ladder(raw.get("ladder"))
    if ladder:
        config["ladder"] = ladder

    for bool_key in (
        "simulate_advisor", "review_decisions", "review_before_release", "review_after_release",
        "sync_hermes_retries",
        "block_aggregator_fallback",
        "enable_secondary_fallback",
        "adaptive_fanout",
        "chunked_context_trim",
        "concise_advisory",
        "guard_empty_responses",
    ):
        if isinstance(raw.get(bool_key), bool):
            config[bool_key] = raw[bool_key]

    for key, (low, high) in INTEGER_LIMITS.items():
        value = raw.get(key)
        if not isinstance(value, (int, float, str)) or isinstance(value, bool):
            continue
        try:
            number = int(value)
        except (ValueError, OverflowError):
            continue
        if number >= low or (key == "adaptive_max_interval" and number == 1):
            config[key] = min(high, max(low, number))

    for key in ("max_wait_budget_s", "max_elapsed_s"):
        budget = raw.get(key)
        if (isinstance(budget, (int, float)) and not isinstance(budget, bool)
                and 0 <= budget <= sys.float_info.max):
            config[key] = float(budget)

    sec_model = raw.get("secondary_reference_model")
    if isinstance(sec_model, str):
        config["secondary_reference_model"] = sec_model.strip()

    return config


def _normalise(raw: Any) -> dict[str, Any]:
    config = {**DEFAULTS, **_normalise_values(raw)}
    entries = raw.get("preset_overrides") if isinstance(raw, dict) else None
    overrides: dict[str, dict[str, Any]] = {}
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            patch = entry.get("settings")
            if not isinstance(name, str) or not name.strip() or not isinstance(patch, dict):
                continue
            normalized = _normalise_values(patch)
            values = {k: v for k, v in normalized.items() if k not in GLOBAL_FIELDS}
            if values:
                overrides[name] = values
    config["preset_overrides"] = [{"name": name, "settings": values} for name, values in overrides.items()]
    return config


def overrides_for(name: str, config: dict[str, Any]) -> dict[str, Any]:
    return next((dict(item["settings"]) for item in config.get("preset_overrides", []) if item["name"] == name), {})


def for_preset(name: str | None, config: dict[str, Any] | None = None) -> dict[str, Any]:
    base = load() if config is None else config
    return {**base, **overrides_for(name, base)} if name else base


def one_shot_preset(preset: dict[str, Any]) -> str:
    from . import routes

    return routes.one_shot(routes.host_config(), preset).name


SettingsValidator = Callable[[dict[str, Any]], None]


def inherit_preset_fields(name: str, fields: list[str], *, validate: SettingsValidator | None = None) -> dict[str, Any]:
    if not fields or any(not isinstance(key, str) for key in fields):
        raise ValueError("Invalid preset fields")
    keys = set(fields)
    if not RETRY_FIELDS.isdisjoint(keys):
        keys.update(RETRY_FIELDS)
    return save_preset(name, dict.fromkeys(keys), validate=validate)


def save_preset(
    name: str, patch: dict[str, Any], *, reset: bool = False, validate: SettingsValidator | None = None,
) -> dict[str, Any]:
    if not name.strip() or any(k not in DEFAULTS or k in GLOBAL_FIELDS for k in patch):
        raise ValueError("Invalid preset override")

    def apply(base: dict[str, Any]) -> dict[str, Any]:
        overrides = overrides_for(name, base)
        if reset:
            overrides.clear()
        for field, value in patch.items():
            if value is None:
                overrides.pop(field, None)
            else:
                overrides[field] = value
        entries = [item for item in base["preset_overrides"] if item["name"] != name]
        if overrides:
            entries.append({"name": name, "settings": overrides})
        return {"preset_overrides": entries}

    return _save(apply, preset=name, validate=validate)


def _write_state_file(value: dict[str, Any]) -> None:
    if STATE_PATH is None:
        migrate_legacy_state()
    target = resolve_state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
    handle, temp_path = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=str(target.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, target)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


@contextmanager
def _settings_transaction() -> Iterator[Any]:
    if _hermes_context() or _ctx_ref is None:
        try:
            from hermes_cli import config as host
            from hermes_cli.plugins_state import _locked_plugin_state
        except ImportError:
            pass
        else:
            with _locked_plugin_state(host.get_config_path()), host._CONFIG_LOCK:
                yield host
            return
    yield None


def _transaction_values(host: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    stored = _read_state_file() or {}
    live = _entry_settings(host.read_user_config_raw()) if host else (_read_ctx_settings() or {})
    return _normalise({**stored, **live}), live


def _write_ctx_settings(patch: dict[str, Any], host: Any) -> None:
    if not patch:
        return
    if host is not None:
        from hermes_cli import managed_scope

        paths = {("plugins", "entries", "true-moa", "settings", key) for key in patch}
        if host.is_managed() or any(managed_scope.is_key_managed(".".join(path)) for path in paths):
            raise PermissionError("True MoA settings are managed by the administrator")
        partial = {"plugins": {"entries": {"true-moa": {"settings": patch}}}}
        host.save_config(partial, preserve_keys=paths, merge_existing=True)
        return
    if _ctx_ref is None:
        from hermes_cli.config import load_config, save_config

        config = load_config()
        entries = config.setdefault("plugins", {}).setdefault("entries", {})
        entries.setdefault("true-moa", {}).setdefault("settings", {}).update(patch)
        save_config(config)
        return
    ctx = _ctx_ref
    previous = {key: ctx.get_config(key, None) for key in patch}
    committed: list[str] = []
    try:
        for key, value in patch.items():
            ctx.set_config(key, value)
            committed.append(key)
    except Exception:
        for key in reversed(committed):
            ctx.set_config(key, previous[key])
        raise


def load(*, host_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve live plugin settings first, then state.json, then safe defaults."""
    with _lock:
        raw_file = _read_state_file()
        raw_ctx = _read_ctx_settings(host_config)
        value = _normalise({**(raw_file or {}), **(raw_ctx or {})})
        seed = _ctx_ref is not None and callable(getattr(_ctx_ref, "set_config", None))
        missing = seed and DEFAULTS.keys() - (raw_ctx or {}).keys()
        if missing or (raw_ctx and raw_file != value):
            try:
                with _settings_transaction() as host:
                    value, latest = _transaction_values(host)
                    if seed:
                        _write_ctx_settings({k: value[k] for k in DEFAULTS if k not in latest}, host)
                    _write_state_file(value)
            except (OSError, RuntimeError) as exc:
                logger.warning("true-moa: could not synchronize settings (%s)", exc)
        return dict(value)


def enabled() -> bool:
    getter = getattr(_ctx_ref, "get_config", None)
    if callable(getter):
        value = getter("enabled", None)
        if isinstance(value, bool):
            return value
    return bool(load()["enabled"])


def save(patch: dict[str, Any], *, validate: SettingsValidator | None = None) -> dict[str, Any]:
    """Persist a partial update to live plugin settings and the CLI snapshot."""
    return _save(lambda _: patch, validate=validate)


def _save(
    update: Callable[[dict[str, Any]], dict[str, Any]], *, preset: str = "", validate: SettingsValidator | None = None,
) -> dict[str, Any]:
    global _config_generation
    try:
        with _lock, _settings_transaction() as host:
            current, live = _transaction_values(host)
            patch = update(current)
            merged = _normalise({**current, **patch})
            validate_prospective_config(current, merged, native_mode=_native_mode_active(), lang=merged["language"])
            if validate is not None:
                validate(for_preset(preset, merged))
            fields = set(patch).intersection(DEFAULTS)
            if _ctx_ref is not None:
                fields.update(DEFAULTS.keys() - live.keys())
            _write_ctx_settings({k: merged[k] for k in merged if k in fields}, host)
            try:
                _write_state_file(merged)
            except OSError as exc:
                logger.warning("true-moa: saved in Hermes, CLI snapshot refresh pending (%s)", exc)
            _config_generation += 1
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(f"could not persist True MoA settings: {exc}") from exc
    if STATE_PATH is None:
        try:
            from hermes_cli.plugin_events import broadcast_plugin_event
            broadcast_plugin_event("true-moa", "updated", {"language": merged["language"], "enabled": merged["enabled"]})
        except Exception:
            pass
    return dict(merged)


def set_enabled(flag: bool) -> dict[str, Any]:
    return save({"enabled": bool(flag)})
