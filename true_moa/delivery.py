"""Verify one-shot and persistent advice at the boundary with the acting model."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import checkpoints, optimize, report, review, routes, state, strategic
from .decisions import MoaReferenceOutage, _policy, _required_healthy_count
from .fanout import _run_gated_fanout
from .runtime import MOA_MODULE

logger = logging.getLogger(__name__)


_CONTEXT_HEADER = "[Mixture of Agents context "


@dataclass
class _OneShot:
    turn_id: str | None
    policy: tuple[Any, ...]
    preset_name: str
    request: routes.Request | None = None
    run: str = field(default_factory=lambda: uuid.uuid4().hex)
    outage: dict[str, Any] | None = None
    interrupted: bool = False
    size: int = 0
    digest: bytes = b""

    def record(self, guidance: str) -> None:
        self.size = len(guidance)
        self.digest = hashlib.sha256(guidance.encode("utf-8", "replace")).digest()

    def contains_advice(self, messages: Any) -> bool:
        if not self.digest:
            return False
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        if not isinstance(messages, list):
            return False
        moa_loop = importlib.import_module(MOA_MODULE)
        for msg in reversed(messages):
            if not isinstance(msg, dict) or msg.get("role") != "user":
                continue
            text = moa_loop.flatten_message_text(msg.get("content"))
            start = text.find(_CONTEXT_HEADER)
            while start >= 0:
                candidate = text[start:start + self.size]
                if hashlib.sha256(candidate.encode("utf-8", "replace")).digest() == self.digest:
                    return True
                start = text.find(_CONTEXT_HEADER, start + len(_CONTEXT_HEADER))
        return False

    def verify(self, messages: Any, policy: tuple[Any, ...]) -> None:
        if self.interrupted:
            raise InterruptedError("MoA reference retry interrupted by user")
        if self.outage:
            _raise_outage(self.outage)
        if self.request is not None:
            self.request.verify()
        if policy == self.policy and self.contains_advice(messages):
            return
        reason = "policy_changed" if policy != self.policy else "missing_guidance"
        self.outage = {"labels": [reason], "attempts": 0}
        report.event("reference_outage", turn=self.run, preset=self.preset_name or "oneshot", failed=[reason], stage="delivery")
        _raise_outage(self.outage)


def _synthesize_oneshot_guidance(
    *,
    moa_loop: Any,
    user_prompt: str,
    final_outputs: list[tuple[str, str, Any]],
    aggregator: dict[str, Any],
    aggregator_temperature: float | None,
    degraded_reference_policy: str,
    agent: Any,
    on_outage_record: Callable[[dict[str, Any]], None],
) -> str:
    """Synthesize verified one-shot `/moa` advisor outputs using Hermes' own helpers."""
    privacy_full = False
    with contextlib.suppress(Exception):
        cfg_mod = importlib.import_module("hermes_cli.config")
        privacy_full = moa_loop._moa_privacy_mode((cfg_mod.load_config() or {}).get("moa")) == "full"
    agg_refs, degraded, all_failed = moa_loop._guidance_inputs(
        final_outputs, privacy_full, degraded_reference_policy
    )
    if all_failed:
        failed_labels = [lbl for lbl, _t, _a in final_outputs]
        outage: dict[str, Any] = {"labels": failed_labels, "attempts": 1, "waited_s": 0.0, "preset": "oneshot"}
        on_outage_record(outage)
        raise MoaReferenceOutage(tuple(failed_labels), 1, 0.0)

    joined = moa_loop._join_reference_outputs(agg_refs, degraded)
    synth_prompt = (
        "You are the aggregator in a Mixture of Agents process. Synthesize the "
        "reference responses into concise, actionable guidance for the main "
        "Hermes agent. Focus on next steps, tool-use strategy, risks, and any "
        "disagreements. Do not answer the user directly unless that is all that "
        "is needed; produce context the main agent should use in its normal loop.\n\n"
        f"Original user prompt:\n{user_prompt}\n\n"
        f"Reference responses:\n{joined}"
    )
    agg_label = moa_loop._slot_label(aggregator)
    agg_runtime = moa_loop._slot_runtime(aggregator)
    moa_loop._touch_fanout_progress(agent, f"MoA: synthesizing aggregator guidance ({agg_label})")
    try:
        synthesis = moa_loop._extract_text(moa_loop.call_llm(
            task="moa_aggregator",
            messages=[{"role": "user", "content": synth_prompt}],
            temperature=aggregator_temperature,
            reasoning_config=moa_loop._aggregator_reasoning_config(aggregator),
            **agg_runtime,
        ))
    except Exception as exc:
        logger.warning("MoA aggregator model %s failed: %s", agg_label, exc)
        synthesis = ""

    return (
        f"{_CONTEXT_HEADER}— use this as private guidance for the "
        "normal Hermes agent loop. You may call tools, continue reasoning, or "
        "finish normally.]\n"
        f"Aggregator: {agg_label}\n"
        f"References: {', '.join(lbl for lbl, _t, _a in agg_refs)}\n\n"
        f"{(synthesis or joined).strip()}"
    )


def _wrap_aggregate_moa_context(original: Callable[..., Any]) -> Callable[..., Any]:
    def aggregate_moa_context(
        *,
        user_prompt: str,
        api_messages: list[dict[str, Any]],
        reference_models: list[dict[str, Any]],
        aggregator: dict[str, Any],
        temperature: float | None = None,
        aggregator_temperature: float | None = None,
        reference_max_tokens: int | None = None,
        reference_timeout: float | None = None,
        degraded_reference_policy: str = "loud",
        agent: Any = None,
    ) -> str:
        receipt = getattr(agent, "_true_moa_oneshot", None)
        preset_name = receipt.preset_name if receipt else ""
        config = state.for_preset(preset_name)
        if not config["enabled"]:
            return str(original(
                user_prompt=user_prompt, api_messages=api_messages, reference_models=reference_models,
                aggregator=aggregator, temperature=temperature, aggregator_temperature=aggregator_temperature,
                reference_max_tokens=reference_max_tokens, reference_timeout=reference_timeout,
                degraded_reference_policy=degraded_reference_policy, agent=agent,
            ))

        moa_loop: Any = importlib.import_module(MOA_MODULE)
        direct = routes.parse(preset_name, {"reference_models": reference_models, "aggregator": aggregator})
        if direct.issue:
            raise MoaReferenceOutage((direct.issue,), 0, 0)
        enabled_slots = direct.advisors
        if config["advisor_mode"] == "strategic":
            if receipt is None or receipt.request is None:
                raise MoaReferenceOutage(("policy_changed",), 0, 0)
            try:
                turn = strategic.bind(receipt.request, config, agent, agent, api_messages, explicit=True)
                strategic.check_explicit(turn)
            except MoaReferenceOutage as exc:
                receipt.outage = {"labels": list(exc.labels), "attempts": exc.attempts}
                raise
            guidance = f"{_CONTEXT_HEADER}— Strategic Advisor]\n{strategic.worker_guidance(turn)}"
            receipt.record(guidance)
            return guidance
        ref_msgs = moa_loop._reference_messages(api_messages)

        def _record_oneshot_outage(outage: dict[str, Any]) -> None:
            if receipt is not None:
                receipt.outage = outage

        try:
            final_outputs, _attempts, _allow_cache = _run_gated_fanout(
                config=config,
                moa_loop=moa_loop,
                initial_slots=enabled_slots,
                aggregator=aggregator,
                preset_name=preset_name or "oneshot",
                agent=agent,
                progress_owner=None,
                run_batch=lambda bs: moa_loop._run_references_parallel(
                    bs, ref_msgs, temperature=temperature, max_tokens=reference_max_tokens,
                    reference_timeout=reference_timeout, agent=agent,
                ),
                on_failure_purge=None,
                on_outage_record=_record_oneshot_outage,
                ref_messages=ref_msgs,
                run_id=receipt.run if receipt is not None else None,
            )
        except InterruptedError:
            if receipt is not None:
                receipt.interrupted = True
            raise
        except MoaReferenceOutage as exc:
            if receipt is not None and not receipt.outage:
                _record_oneshot_outage({"labels": list(exc.labels), "attempts": exc.attempts, "waited_s": exc.waited})
            raise

        if receipt is not None and receipt.request is not None:
            receipt.request.verify(agent)
        guidance = _synthesize_oneshot_guidance(
            moa_loop=moa_loop, user_prompt=user_prompt, final_outputs=final_outputs,
            aggregator=aggregator, aggregator_temperature=aggregator_temperature,
            degraded_reference_policy=degraded_reference_policy, agent=agent,
            on_outage_record=_record_oneshot_outage,
        )
        if receipt is not None and guidance:
            receipt.record(guidance)
        return guidance

    return aggregate_moa_context


def _wrap_append_context(original: Callable[..., Any]) -> Callable[..., Any]:
    def append(agent: Any, api_messages: Any, moa_config: Any, original_user_message: Any) -> Any:
        base = state.load()
        if not base["enabled"]:
            agent._true_moa_oneshot = None
            return original(agent, api_messages, moa_config, original_user_message)
        host = routes.host_config()
        preset = routes.one_shot(host, moa_config)
        config = state.for_preset(preset.name, base)
        receipt = _OneShot(getattr(agent, "_current_turn_id", None), _policy(config), preset.name)
        agent._true_moa_oneshot = receipt
        try:
            receipt.request = routes.Request.capture(host, preset, config, agent)
        except MoaReferenceOutage as exc:
            receipt.outage = {"labels": list(exc.labels), "attempts": 0}
            report.event("reference_outage", turn=receipt.run, preset=preset.name, failed=list(exc.labels), attempts=0)
            return None
        token = routes.pending.set(receipt.request)
        try:
            return original(agent, api_messages, preset.values, original_user_message)
        finally:
            routes.pending.reset(token)
    return append


def _raise_outage(outage: dict[str, Any]) -> None:
    ladder = outage.get("ladder")
    raise MoaReferenceOutage(
        tuple(outage.get("labels") or ()), int(outage.get("attempts") or 0), float(outage.get("waited_s") or 0.0),
        ladder=list(ladder) if isinstance(ladder, (list, tuple)) else None,
        budget_capped=bool(outage.get("budget_capped")),
        forbidden=bool(outage.get("forbidden")),
    )


def _wrap_build_guidance(original: Callable[..., Any]) -> Callable[..., Any]:
    def _build_guidance(
        self: Any,
        reference_outputs: list[tuple[str, str, Any]],
        aggregator: dict[str, Any],
        degraded_reference_policy: str,
        stale: bool = False,
    ) -> Any:
        config = state.for_preset(self.preset_name)
        if config["enabled"]:
            moa_loop = importlib.import_module(MOA_MODULE)
            guard = config["guard_empty_responses"]
            healthy = [
                item for item in reference_outputs
                if not moa_loop._is_failed_reference(item[1]) and not (guard and optimize.is_empty_or_refusal_response(item[1]))
            ]
            if len(healthy) < _required_healthy_count(config, len(reference_outputs)):
                labels = tuple(label for label, text, _ in reference_outputs if moa_loop._is_failed_reference(text))
                self._ref_cache_key = None
                self._ref_cache_outputs = []
                self._true_moa_cache_poisoned = True
                report.event("reference_outage", preset=getattr(self, "preset_name", ""), failed=list(labels), stage="guidance")
                raise MoaReferenceOutage(labels or ("insufficient_advisors",), 0, 0.0)
            if guard:
                reference_outputs = [
                    (label, "[failed: empty or refusal advisor response]" if optimize.is_empty_or_refusal_response(text) else text, acct)
                    for label, text, acct in reference_outputs
                ]
        return original(self, reference_outputs, aggregator, degraded_reference_policy, stale)

    return _build_guidance


def _wrap_prepare(original: Callable[..., Any]) -> Callable[..., Any]:
    def prepare(self: Any, messages: list[dict[str, Any]]) -> dict[str, Any]:
        # Scope outage/interrupt state to one turn so fan-out cache cannot replay across turns.
        self._true_moa_outage = None
        self._true_moa_interrupted = False
        if getattr(self, "_true_moa_cache_poisoned", False):
            self._ref_cache_key = None
            self._ref_cache_outputs = []
            self._true_moa_cache_poisoned = False
        try:
            prepared = original(self, messages)
        except InterruptedError:
            return {
                "messages": [dict(m) if isinstance(m, dict) else m for m in (messages or [])],
                "guidance": None,
                "_true_moa_interrupted": True,
            }
        except MoaReferenceOutage as exc:
            # Defer raising to create() so Hermes' retry-loop error handler finalises history cleanly.
            exc_ladder = exc.ladder
            outage = getattr(self, "_true_moa_outage", None) or {
                "labels": list(exc.labels),
                "attempts": exc.attempts,
                "waited_s": round(exc.waited, 1),
                "preset": str(getattr(self, "preset_name", "") or ""),
                "ladder": list(exc_ladder) if exc_ladder is not None else None,
                "budget_capped": bool(exc.budget_capped),
                "forbidden": exc.forbidden,
            }
            report.event(
                "turn_halted",
                preset=outage.get("preset", ""),
                failed=list(outage.get("labels") or []),
                attempts=outage.get("attempts", 0),
                waited_s=outage.get("waited_s", 0),
            )
            return {
                "messages": [dict(m) if isinstance(m, dict) else m for m in (messages or [])],
                "guidance": None,
                "_true_moa_outage": outage,
            }
        outage = getattr(self, "_true_moa_outage", None)
        if outage and isinstance(prepared, dict):
            prepared = dict(prepared)
            prepared["_true_moa_outage"] = outage
        return dict(prepared) if isinstance(prepared, dict) else {"messages": messages, "guidance": None}

    return prepare


def _verify_prepared(prepared: dict[str, Any], agent: Any = None, preset_name: str = "", owner: Any = None,
                     *, api_messages: list[dict[str, Any]] | None = None) -> None:
    if prepared.get("_true_moa_interrupted"):
        raise InterruptedError("MoA reference retry interrupted by user")
    outage = prepared.get("_true_moa_outage")
    if isinstance(outage, dict) and outage:
        _raise_outage(outage)
    name = prepared.get("_true_moa_preset")
    if name is not None or state.enabled():
        if not isinstance(name, str) or (preset_name and name != preset_name):
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        host = routes.host_config()
        current = routes.selected(host, name)
        config = state.for_preset(name)
        request = routes.Request.capture(host, current, config, agent)
        previous_turn = prepared.get("_true_moa_turn")
        turn_mismatch = previous_turn != request.turn and not (
            config["advisor_mode"] == "strategic" and previous_turn == "" and bool(prepared.get("_true_moa_identity"))
        )
        if (request.seal() != prepared.get("_true_moa_seal")
                or prepared.get("_true_moa_session_id") != str(getattr(agent, "session_id", "") or "")
                or (config["advisor_mode"] == "classic" and (not prepared.get("_true_moa_classic")
                    or prepared["_true_moa_classic"] != strategic.classic_identity(agent, owner)))
                or turn_mismatch
                or prepared.get("aggregator") != current.values["aggregator"]):
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        messages = prepared.get("messages")
        guidance = prepared.get("guidance")
        if config["advisor_mode"] == "strategic" and prepared.get("_true_moa_review_digest") != review.digest(guidance):
            raise MoaReferenceOutage(("missing_guidance",), 0, 0)
        moa_loop = importlib.import_module(MOA_MODULE)
        body = moa_loop.peel_reference_guidance(messages, guidance)
        if not messages or not guidance or body is messages:
            raise MoaReferenceOutage(("missing_guidance",), 0, 0.0)
        if config["advisor_mode"] == "strategic":
            if checkpoints.missing():
                raise MoaReferenceOutage(("inactive_gate",), 0, 0)
            if api_messages is not None and api_messages is not messages:
                body = moa_loop.peel_reference_guidance(api_messages, guidance)
            strategic.refresh_guidance(prepared, agent, owner, moa_loop, body)


def _wrap_create(original: Callable[..., Any]) -> Callable[..., Any]:
    def create(self: Any, **api_kwargs: Any) -> Any:
        prepared = api_kwargs.get("_moa_prepared_request")
        agent = getattr(self, "_agent", None)
        if isinstance(prepared, dict):
            prepared = dict(prepared)
            _verify_prepared(prepared, agent, self.preset_name, self)
            api_kwargs["_moa_prepared_request"] = prepared
            return original(self, **api_kwargs)
        config = state.for_preset(self.preset_name)
        if config["advisor_mode"] == "classic" or not config["enabled"]:
            self._true_moa_classic = strategic.classic(agent, self)
        if not config["enabled"]:
            return original(self, **api_kwargs)
        host = routes.host_config()
        preset = routes.selected(host, self.preset_name)
        explicit = getattr(agent, "model", None)
        if isinstance(explicit, routes.ExplicitPreset):
            explicit.verify(preset)
        request = routes.Request.capture(host, preset, config, agent)
        token = routes.pending.set(request)
        try:
            if config["advisor_mode"] == "strategic":
                result = strategic.prepare(self, request, config, api_kwargs)
            else:
                errors = optimize.current_tool_errors(api_kwargs.get("messages") or []) if config["adaptive_fanout"] else None
                original_errors = optimize.source_errors.set(errors)
                try:
                    result = original(self, **{**api_kwargs, "_moa_prepare_only": True})
                finally:
                    optimize.source_errors.reset(original_errors)
        finally:
            routes.pending.reset(token)
        prepared = dict(result, _true_moa_preset=preset.name, _true_moa_seal=request.seal(), _true_moa_turn=request.turn)
        if config["advisor_mode"] == "classic":
            prepared.update(_true_moa_classic=self._true_moa_classic, _true_moa_session_id=str(getattr(agent, "session_id", "") or ""))
        if api_kwargs.get("_moa_prepare_only"):
            return prepared
        _verify_prepared(prepared, agent, self.preset_name, self)
        return original(self, **{**api_kwargs, "_moa_prepared_request": prepared})

    return create
