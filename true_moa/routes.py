"""One interpretation of the saved and effective Hermes MoA selection."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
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


_SELECTION = "_true_moa_selection"


def _policy_digest(name: str, values: dict[str, Any], config: dict[str, Any]) -> str:
    policy = _policy(state.for_preset(name, config))
    return hashlib.sha256(json.dumps([name, values, policy], sort_keys=True, default=str).encode()).hexdigest()


class SavedSelection(dict[str, Any]):
    """Hermes normalizes away extra fields when it decodes a queued selection."""


def wrap_resolve(original: Callable[..., Any]) -> Callable[..., Any]:
    def resolve(config: Any, name: str | None = None) -> SavedSelection:
        from hermes_cli.moa_config import normalize_moa_config

        values = original(config, name)
        key = str(name or normalize_moa_config(config)["default_preset"]).strip()
        result = SavedSelection(values)
        result[_SELECTION] = {"name": key, "policy": _policy_digest(key, values, state.load())}
        return result

    return resolve


def wrap_decode(original: Callable[..., Any]) -> Callable[..., Any]:
    def decode(message: Any) -> tuple[Any, dict[str, Any] | None]:
        from hermes_cli.moa_config import MOA_MARKER_PREFIX

        prompt, values = original(message)
        if values is None:
            return prompt, None
        saved = SavedSelection(values)
        raw = json.loads(base64.urlsafe_b64decode(message[len(MOA_MARKER_PREFIX):].strip())).get("config")
        if isinstance(raw, dict):
            for field in (_SELECTION, "preset_name", "name"):
                if field in raw:
                    saved[field] = raw[field]
        return prompt, saved

    return decode


def one_shot(host: dict[str, Any], supplied: dict[str, Any]) -> Preset:
    from hermes_cli.moa_config import normalize_moa_config

    marker = supplied.get(_SELECTION, {})
    if not isinstance(marker, dict):
        return Preset("", {}, "policy_changed")
    name = str(marker.get("name") or supplied.get("preset_name") or supplied.get("name") or "").strip()
    target = parse(name, supplied)
    if target.issue:
        return target
    base = state.load()
    if _SELECTION in supplied and (not name or marker.get("policy") != _policy_digest(name, target.values, base)):
        return Preset(name, {}, "policy_changed")
    if not name:
        config = normalize_moa_config(host.get("moa"))
        matches = [key for key, value in config["presets"].items() if value == target.values]
        if not matches:
            return Preset("", {}, "policy_changed") if isinstance(supplied, SavedSelection) else target
        if any(selected(host, key).issue for key in matches):
            return Preset("", {}, "invalid_route")
        policy = _policy(state.for_preset(matches[0], base))
        if any(_policy(state.for_preset(key, base)) != policy for key in matches[1:]):
            return Preset("", {}, "policy_changed")
        default = config["default_preset"]
        if len(matches) > 1 and default not in matches and policy == _policy(base):
            return target
        name = default if default in matches else matches[0]
    saved = selected(host, name)
    if not saved.issue and saved.values != target.values:
        return Preset(name, {}, "policy_changed")
    return saved


class ExplicitPreset(str):
    """The Gateway passes the model name through its one-turn override to the agent."""

    policy: str

    def __str__(self) -> str:
        # bind_moa_runtime converts the override to str before it constructs the client.
        return self

    def strip(self, chars: str | None = None) -> str:
        # Hermes normalizes the model name before building the MoA facade.
        value = super().strip(chars)
        return self if value == self else value

    @classmethod
    def capture(cls, name: str) -> ExplicitPreset:
        preset = selected(host_config(), name)
        value = cls(name)
        value.policy = _policy_digest(name, preset.values, state.load())
        return value

    def verify(self, preset: Preset) -> None:
        if self != preset.name or self.policy != _policy_digest(self, preset.values, state.load()):
            raise MoaReferenceOutage(("policy_changed",), 0, 0)


def wrap_gateway_command(original: Callable[..., Any]) -> Callable[..., Any]:
    async def command(self: Any, event: Any, source: Any, _quick_key: Any) -> Any:
        result = await original(self, event, source, _quick_key)
        if not result[0] and state.enabled():
            override = self._session_state(_quick_key).conversation.model_override
            if override and override.get("provider") == "moa":
                override["model"] = ExplicitPreset.capture(override["model"])
        return result

    return command


def wrap_default(original: Callable[..., Any]) -> Callable[..., Any]:
    async def default_preset() -> str:
        name = await original()
        return ExplicitPreset.capture(name) if state.enabled() else str(name)

    return default_preset


def wrap_stamp(original: Callable[..., Any]) -> Callable[..., Any]:
    def stamp(event: Any, envelope: Any) -> None:
        original(event, envelope)
        preset = getattr(event, "_moa_preset", None)
        if isinstance(preset, ExplicitPreset):
            envelope["moa_turn_v1"][_SELECTION] = preset.policy

    return stamp


def wrap_restore(original: Callable[..., Any]) -> Callable[..., Any]:
    def restore(envelope: Any, event: Any) -> None:
        if not isinstance(envelope, dict):
            original(envelope, event)
            return
        saved = envelope.get("moa_turn_v1")
        if "moa_turn_v1" in envelope:
            name = saved.get("preset") if isinstance(saved, dict) else None
            if not (isinstance(name, str) and name.strip()):
                return
        original(envelope, event)
        if not isinstance(saved, dict):
            return
        name = saved.get("preset")
        if not (isinstance(name, str) and name.strip()):
            return
        stamp = saved.get(_SELECTION)
        if isinstance(stamp, str) and stamp:
            preset = ExplicitPreset(name)
            preset.policy = stamp
            event._moa_preset = preset
        elif state.enabled():
            preset = ExplicitPreset(name)
            preset.policy = ""
            event._moa_preset = preset

    return restore


def wrap_local(original: Callable[..., Any]) -> Callable[..., Any]:
    def local(override: Any, model: Any, runtime_kwargs: Any, config: Any) -> Any:
        resolved, runtime = original(override, model, runtime_kwargs, config)
        name = override.get("model")
        if isinstance(name, ExplicitPreset):
            if name != resolved or runtime.get("provider") != "moa":
                raise MoaReferenceOutage(("policy_changed",), 0, 0)
            return name, runtime
        return resolved, runtime

    return local


def wrap_cli(original: Callable[..., Any]) -> Callable[..., Any]:
    def command(self: Any, cmd_original: str) -> Any:
        result = original(self, cmd_original)
        if getattr(self, "_pending_moa_disable_after_turn", False) and self.provider == "moa" and state.enabled():
            self.model = ExplicitPreset.capture(self.model)
        return result

    return command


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
    cached = entry[1] if entry else {}
    urls = {str(provider[k]).rstrip("/") for k in ("api", "base_url") if provider.get(k)}
    previous = str(cached.get("base_url") or "").rstrip("/")
    mode = provider.get("api_mode")
    if urls and (not entry or (urls == {previous} and (not mode or mode == cached.get("api_mode")))):
        return

    # A missing custom record can coexist with a warm Hermes route. Resolve outside its non-reentrant lock.
    try:
        current = provider_runtime(slot["provider"], slot["model"])
    except Exception as exc:
        if not entry and getattr(exc, "code", None) != "invalid_provider":
            return
        with lock:
            if entry is not None and cache.get(key) is entry:
                del cache[key]
        raise MoaReferenceOutage(("invalid_route",), 0, 0) from exc
    if entry and any(current.get(field) != cached.get(field) for field in ("base_url", "api_mode")):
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
        _refresh_cached_destination(slot, record if isinstance(record, dict) else {})
        if isinstance(record, dict):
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
