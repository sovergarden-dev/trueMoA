"""Hermes cache-key selection and prefix-preserving history trimming."""

from __future__ import annotations

import importlib
import json
import uuid
from collections.abc import Callable
from typing import Any

from . import attempts, optimize, report, routes, state
from .decisions import MoaReferenceOutage, _policy
from .runtime import MOA_MODULE


def _wrap_fanout_cache_key(original: Callable[..., Any]) -> Callable[..., Any]:
    def _fanout_cache_key(
        self: Any,
        preset: dict[str, Any],
        ref_messages: list[dict[str, Any]],
        reference_models: list[dict[str, Any]],
    ) -> Any:
        config = state.for_preset(self.preset_name)
        request = routes.pending.get()
        if request is not None:
            if routes.parse(self.preset_name, preset).values != request.preset.values or reference_models != request.preset.advisors:
                raise MoaReferenceOutage(("policy_changed",), 0, 0)
            selection = request.signature
        else:
            selection = json.dumps([preset.get("aggregator"), reference_models, preset.get("fanout")], sort_keys=True, default=str)
        agent = getattr(self, "_agent", None)
        policy = (_policy(config), selection, routes.turn_id(agent), getattr(agent, "session_id", ""), getattr(self, "_true_moa_classic", ""))
        if getattr(self, "_true_moa_policy", None) != policy:
            self._ref_cache_key = None
            self._ref_cache_outputs = []
            self._true_moa_pending_adaptive = None
            optimize.ADAPTIVE_TRACKER.forget(id(self))
            self._true_moa_policy = policy
        if not config["enabled"] or not config.get("adaptive_fanout") or not reference_models:
            self._true_moa_pending_adaptive = None
            optimize.ADAPTIVE_TRACKER.forget(id(self))
            return original(self, preset, ref_messages, reference_models)

        pending = getattr(self, "_true_moa_pending_adaptive", None)
        if isinstance(pending, tuple) and len(pending) == 2:
            pending_key, pending_snap = pending
            self._true_moa_pending_adaptive = None
            if (
                isinstance(pending_snap, dict)
                and getattr(self, "_ref_cache_key", None) == pending_key
                and getattr(self, "_ref_cache_outputs", None)
            ):
                optimize.ADAPTIVE_TRACKER.mark_refreshed(id(self), pending_snap)

        moa_loop: Any = importlib.import_module(MOA_MODULE)
        slot_label_fn = getattr(
            moa_loop,
            "_slot_label",
            lambda s: f"{s.get('provider')}:{s.get('model')}" if s.get("provider") else str(s.get("model")),
        )
        slots_sig = tuple(slot_label_fn(s) for s in reference_models)
        advisory_instr = str(getattr(moa_loop, "_ADVISORY_INSTRUCTION", "") or "")
        has_cache = bool(
            getattr(self, "_ref_cache_outputs", None)
            and getattr(self, "_ref_cache_key", None) is not None
        )
        action, reason, snapshot = optimize.ADAPTIVE_TRACKER.evaluate(
            facade_id=id(self),
            ref_messages=ref_messages,
            slots_sig=slots_sig,
            advisory_instruction=advisory_instr,
            has_cached_outputs=has_cache,
            max_interval=int(config.get("adaptive_max_interval") or 5),
            keepalive_s=int(config.get("adaptive_cache_keepalive_s") or 0),
        )
        if action == "reuse" and has_cache:
            if reason == "mechanical_step":
                report.event("advice_reused", turn=uuid.uuid4().hex, preset=self.preset_name, outcome="reused",
                             healthy=len(self._ref_cache_outputs), total=len(reference_models))
                report.event(
                    "adaptive_fanout_skipped",
                    preset=str(getattr(self, "preset_name", "") or ""),
                    reason=reason,
                )
            return self._ref_cache_key

        adaptive_key = (str(getattr(self, "preset_name", "") or ""), snapshot["full_sig"], slots_sig, "adaptive")
        self._true_moa_pending_adaptive = (adaptive_key, snapshot)
        return adaptive_key

    return _fanout_cache_key


def _wrap_trim_messages_for_reference(original: Callable[..., Any]) -> Callable[..., Any]:
    def _trim_messages_for_reference(
        messages: list[dict[str, Any]],
        slot: dict[str, str],
        runtime: dict[str, Any],
        *,
        reserve_output_tokens: int | None = None,
        context_length_cache: Any = None,
    ) -> list[dict[str, Any]]:
        batch = attempts.current_batch.get()
        config = batch.config if batch else state.load()
        if config["enabled"] and config.get("advisor_mode") == "strategic" and batch:
            from .review import SYSTEM

            messages = [{"role": "system", "content": SYSTEM}, *[row for row in messages if row.get("role") != "system"]]
        elif config["enabled"] and config.get("concise_advisory"):
            messages = optimize.apply_concise_system_prompt(messages)

        if not config["enabled"] or not config.get("chunked_context_trim", True):
            return original(
                messages,
                slot,
                runtime,
                reserve_output_tokens=reserve_output_tokens,
                context_length_cache=context_length_cache,
            )
        if not messages or not slot.get("model"):
            return messages

        try:
            moa_loop: Any = importlib.import_module(MOA_MODULE)
            model_meta: Any = importlib.import_module("agent.model_metadata")
            context_length = moa_loop._reference_context_length(slot, runtime, context_length_cache)
            if not isinstance(context_length, int) or context_length <= 0:
                return messages
            default_reserve = int(getattr(moa_loop, "_REFERENCE_DEFAULT_OUTPUT_RESERVE", 8192))
            safety_fraction = float(getattr(moa_loop, "_REFERENCE_TRIM_SAFETY_FRACTION", 0.10))
            reserve = (
                reserve_output_tokens
                if isinstance(reserve_output_tokens, int) and reserve_output_tokens > 0
                else default_reserve
            )
            budget = int(context_length * (1.0 - safety_fraction)) - reserve
            if int(model_meta.estimate_messages_tokens_rough(messages)) <= budget:
                return messages
            weights = [int(model_meta.estimate_messages_tokens_rough([m])) for m in messages]
        except Exception:
            return original(
                messages,
                slot,
                runtime,
                reserve_output_tokens=reserve_output_tokens,
                context_length_cache=context_length_cache,
            )

        route = str(runtime.get("base_url") or runtime.get("provider") or slot.get("provider") or "").strip().rstrip("/").lower()
        model_id = str(slot.get("model") or runtime.get("model") or "").strip().lower()
        trimmed, dropped, reused_pin = optimize.CHUNKED_TRIM_TRACKER.trim(
            messages,
            weights,
            budget,
            slot_key=(route, model_id),
            advisory_instruction=getattr(moa_loop, "_ADVISORY_INSTRUCTION", ""),
        )
        if dropped > 0:
            report.event(
                "chunked_trim_applied",
                provider=str(slot.get("provider") or ""),
                model=str(slot.get("model") or ""),
                dropped=dropped,
                reused_pin=reused_pin,
            )
        return trimmed

    return _trim_messages_for_reference
