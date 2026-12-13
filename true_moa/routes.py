"""One interpretation of the saved and effective Hermes MoA selection."""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from . import state
from .decisions import MoaReferenceOutage, _policy, provider_runtime


def host_config() -> dict[str, Any]:
    from hermes_cli.config import load_config_readonly

    return load_config_readonly() or {}


@dataclass(frozen=True)
class Preset:
    name: str
    values: dict[str, Any]
    issue: str = ""

    @property
    def advisors(self) -> list[dict[str, Any]]:
        if not self.values.get("enabled", True):
            return []
        return [s for s in self.values.get("reference_models", []) if s.get("enabled", True)]


def parse(name: str, raw: Any) -> Preset:
    from hermes_cli.moa_config import _clean_slot, _normalize_preset, _reference_slots

    if not isinstance(raw, dict):
        return Preset(name, {}, "invalid_route")
    # Hermes substitutes built-in models when all slots are incomplete. Validate before that substitution.
    slots = _reference_slots(raw.get("reference_models"))
    values = _normalize_preset(raw)
    refs = [clean for slot in slots if (clean := _clean_slot(slot, include_enabled=True))]
    values["reference_models"] = refs
    values["aggregator"] = _clean_slot(raw.get("aggregator")) or {}
    if not values["aggregator"] or len(refs) != len(slots):
        return Preset(name, values, "invalid_route")
    if not values["enabled"] or not any(slot["enabled"] for slot in refs):
        return Preset(name, values, "insufficient_advisors")
    return Preset(name, values)


def selected(host: dict[str, Any], name: str = "") -> Preset:
    from hermes_cli.moa_config import DEFAULT_MOA_PRESET_NAME

    moa = host.get("moa")
    if not isinstance(moa, dict):
        return Preset(name, {}, "invalid_route")
    presets = moa.get("presets")
    if not isinstance(presets, dict) or not presets:
        if name and name != DEFAULT_MOA_PRESET_NAME:
            return Preset(name, {}, "invalid_route")
        return parse(DEFAULT_MOA_PRESET_NAME, moa)
    entries = {str(key).strip(): value for key, value in presets.items() if str(key).strip()}
    if not name:
        active = str(moa.get("active_preset") or "").strip()
        default = str(moa.get("default_preset") or "").strip()
        name = next((key for key in (active, default) if key in entries), next(iter(entries), ""))
    return parse(name, entries.get(name))


def one_shot(host: dict[str, Any], supplied: dict[str, Any]) -> Preset:
    from hermes_cli.moa_config import normalize_moa_config

    name = str(supplied.get("preset_name") or supplied.get("name") or "").strip()
    target = parse(name, supplied)
    if target.issue:
        return target
    if not name:
        config = normalize_moa_config(host.get("moa"))
        matches = [key for key, value in config["presets"].items() if value == target.values]
        default = config["default_preset"]
        if default in matches:
            name = default
        elif len(matches) == 1:
            name = matches[0]
        elif any(selected(host, key).issue for key in matches):
            return Preset("", {}, "invalid_route")
        else:
            return target
    saved = selected(host, name)
    if not saved.issue and saved.values != target.values:
        return Preset(name, {}, "policy_changed")
    return saved


def _refresh_cached_destination(slot: dict[str, Any], provider: dict[str, Any]) -> None:
    from agent import moa_loop
    from hermes_constants import hermes_home_key

    cache = getattr(moa_loop, "_runtime_cache", None)
    lock = getattr(moa_loop, "_runtime_cache_lock", None)
    if cache is None or lock is None:
        return
    key = (hermes_home_key(), slot["provider"], slot["model"])
    with lock:
        entry = cache.get(key)
    if not entry:
        return
    cached = entry[1]
    urls = {str(provider[k]).rstrip("/") for k in ("api", "base_url") if provider.get(k)}
    previous = str(cached.get("base_url") or "").rstrip("/")
    mode = provider.get("api_mode")
    if (not urls or urls == {previous}) and (not mode or mode == cached.get("api_mode")):
        return
    # The host TTL spans turns. Recheck aliases without holding its non-reentrant lock.
    try:
        current = provider_runtime(slot["provider"], slot["model"])
    except Exception as exc:
        raise MoaReferenceOutage(("invalid_route",), 0, 0) from exc
    if any(current.get(field) != cached.get(field) for field in ("base_url", "api_mode")):
        with lock:
            if cache.get(key) is entry:
                del cache[key]


def _signature(host: dict[str, Any], preset: Preset, config: dict[str, Any]) -> str:
    slots = [preset.values["aggregator"], *preset.advisors]
    if config.get("enable_secondary_fallback"):
        slots.extend(state.parse_reference_model_chain(config.get("secondary_reference_model", "")))
    providers = host.get("providers") or {}
    endpoints = []
    for slot in slots:
        provider = str(slot["provider"])
        record = providers.get(provider)
        if record is None and provider.isdecimal():
            record = providers.get(int(provider))
        if isinstance(record, dict):
            _refresh_cached_destination(slot, record)
            endpoints.append([provider, *(record.get(k) for k in ("api", "base_url", "api_mode"))])
    selection = [preset.name, preset.values, endpoints, (host.get("moa") or {}).get("privacy_filter")]
    return hashlib.sha256(json.dumps(selection, sort_keys=True, default=str).encode()).hexdigest()


@dataclass(frozen=True)
class Request:
    preset: Preset
    policy: tuple[Any, ...]
    signature: str
    turn: str

    @classmethod
    def capture(cls, host: dict[str, Any], preset: Preset, config: dict[str, Any], agent: Any) -> Request:
        if preset.issue:
            raise MoaReferenceOutage((preset.issue,), 0, 0)
        return cls(preset, _policy(config), _signature(host, preset, config), turn_id(agent))

    def seal(self) -> str:
        return hashlib.sha256(json.dumps([self.policy, self.signature], default=str).encode()).hexdigest()

    def verify(self, agent: Any = None) -> None:
        host = host_config()
        preset = selected(host, self.preset.name) if self.preset.name else one_shot(host, self.preset.values)
        cfg = state.for_preset(preset.name)
        current_turn = turn_id(agent)
        if (preset.issue or self.policy != _policy(cfg) or self.signature != _signature(host, preset, cfg)
                or (self.turn and current_turn and self.turn != current_turn)):
            raise MoaReferenceOutage(("policy_changed",), 0, 0)


def turn_id(agent: Any) -> str:
    return str(getattr(agent, "_current_turn_id", "") or "")


pending: ContextVar[Request | None] = ContextVar("true_moa_request", default=None)
