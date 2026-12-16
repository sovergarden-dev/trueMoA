"""Per-advisor outcomes, retry schedules, fallback routing and quorum decisions."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from . import attempts, i18n, optimize, report, runtime, state

logger = logging.getLogger(__name__)

_HTTP_STATUS = re.compile(
    r"(?:\[failed:\s*|\bhttp(?:/\d(?:\.\d)?)?\s*|\berror\s+code:\s*|"
    r"\bstatus(?:_code|\s+code)?\s*[:=]\s*)(\d{3})\b|\b(403)\s+forbidden\b",
    re.IGNORECASE,
)
_OPAQUE_ID = re.compile(r"""\b(?:request|trace|correlation)[_\s-]?id['"]?\s*[:=]\s*['"]?[\w./:+-]+""", re.I)
_TRANSIENT = re.compile(
    r"\b(?:rate[ _-]?limit(?:ed|ing)?|too many requests|timed? out|timeout|overloaded|"
    r"connection|temporarily|cloudflare|ray id|just a moment|challenge|turnstile|waf|"
    r"quota|capacity|busy|try again|retry-after\s*[:=]\s*[1-9]\d*)\b",
    re.IGNORECASE,
)
_NON_RETRYABLE_RE = re.compile(
    r"(?:\b(?:error\s+code:\s*(?:401|404)|http\s*(?:401|404)|"
    r"status(?:_code|\s+code)?\s*[:=]\s*(?:401|404)|401\s+unauthorized|"
    r"invalid[_\s-]api[_\s-]key|incorrect\s+api\s+key|authentication[_\s-]error|"
    r"permission[_\s-]denied|insufficient[_\s-]permissions|access[_\s-]denied|"
    r"model[_\s-]not[_\s-]found)\b|does\s+not\s+exist|not\s+found\s+for\s+api\s+version)",
    re.IGNORECASE,
)


class MoaReferenceOutage(RuntimeError):
    """Every reference model failed the ladder. The aggregator must not act."""

    def __init__(
        self,
        labels: tuple[str, ...],
        attempts: int,
        waited: float,
        ladder: list[float] | None = None,
        budget_capped: bool = False,
        forbidden: bool = False,
    ) -> None:
        self.labels = labels
        self.attempts = attempts
        self.waited = waited
        self.ladder = ladder
        self.budget_capped = budget_capped
        self.forbidden = forbidden
        lang = i18n.active_language()
        names = ", ".join(i18n.msg(label, lang=lang) if label in {
            "insufficient_advisors", "duplicate_advisors", "aggregator_collision", "invalid_route", "policy_changed",
            "missing_guidance", "inactive_gate", "advisor_batch", "elapsed_budget", "context_limit", "cooldown",
            "review_capacity", "review_budget", "review_invalid", "review_unavailable",
        } else label for label in labels) or "unknown"
        ladder_desc = ""
        if budget_capped:
            if "elapsed_budget" not in labels:
                ladder_desc = i18n.msg("outage_budget_reached", lang=lang)
        elif forbidden:
            ladder_desc = i18n.msg("outage_forbidden", lang=lang)
        elif ladder and attempts > len(ladder):
            ladder_desc = i18n.msg("outage_ladder_exhausted", lang=lang, ladder=ladder)
        super().__init__(
            i18n.msg(
                "outage_message",
                lang=lang,
                names=names,
                attempts=attempts,
                waited=waited,
                ladder_desc=ladder_desc,
            )
        )


def _failure_kind(text: Any) -> str:
    if not isinstance(text, str) or not text.lstrip().lower().startswith("[failed:"):
        return "retry"
    detail = _OPAQUE_ID.sub("", text[:2048])
    match = _HTTP_STATUS.search(detail)
    status = int(match.group(1) or match.group(2)) if match else None
    if status in (401, 404):
        return "permanent"
    if status == 429 or (status is not None and status >= 500):
        return "retry"
    if _NON_RETRYABLE_RE.search(detail):
        return "permanent"
    if status == 403 and not _TRANSIENT.search(detail.replace("_", " ")):
        return "forbidden"
    return "retry"


def is_non_retryable_failure(text: Any) -> bool:
    """True for deterministic auth/permission/missing-model errors where sleeping cannot recover."""
    return _failure_kind(text) == "permanent"


_resolutions: ContextVar[dict[tuple[str, str], dict[str, Any]] | None] = ContextVar("doctor_routes", default=None)


@contextmanager
def resolution_scope() -> Iterator[None]:
    token = _resolutions.set({})
    try:
        yield
    finally:
        _resolutions.reset(token)


def provider_runtime(provider: str, model: str) -> dict[str, Any]:
    from hermes_cli.runtime_provider import resolve_runtime_provider

    cache = _resolutions.get()
    key = (provider, model)
    if cache is not None and key in cache:
        return cache[key]
    resolved: dict[str, Any] = resolve_runtime_provider(requested=provider, target_model=model)
    if cache is not None:
        cache[key] = resolved
    return resolved


def _slot_identity(slot: dict[str, Any]) -> tuple[str, str]:
    """Canonical (endpoint-or-provider, model) key so custom aliases ('be' vs 'beat') compare equal."""
    prov = str(slot.get("provider") or "").strip().lower()
    model = str(slot.get("model") or "").strip().lower()
    if prov:
        try:
            rt = provider_runtime(str(slot["provider"]).strip(), str(slot.get("model") or "").strip())
            base_url = str(rt.get("base_url") or "").strip().rstrip("/").lower()
            if base_url:
                return (f"url:{base_url}", model)
        except Exception:
            pass
    return (prov, model)


def _valid_secondary_chain(raw_spec: Any, aggregator: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Filter parsed secondary specs against moa recursion and aggregator impersonation."""
    candidates = state.parse_reference_model_chain(raw_spec)
    safe: list[dict[str, Any]] = []
    agg_p = str((aggregator or {}).get("provider") or "").lower()
    agg_m = str((aggregator or {}).get("model") or "").lower()
    agg_id = _slot_identity(aggregator) if (aggregator and agg_p) else None

    for cand in candidates:
        sec_p = str(cand.get("provider") or "").lower()
        sec_m = str(cand.get("model") or "").lower()
        label = f"{cand.get('provider')}:{cand.get('model')}"
        if sec_p == "moa":
            logger.warning("true-moa: secondary reference %s cannot use 'moa' provider — candidate skipped", label)
            continue
        if aggregator:
            same_slot = (_slot_identity(cand) == agg_id) if (sec_p and agg_id is not None) else (sec_m == agg_m)
            if same_slot:
                logger.warning(
                    "true-moa: secondary reference %s matches aggregator %s — candidate skipped to prevent impersonation",
                    label, aggregator,
                )
                continue
        safe.append(cand)
    return safe


def _required_healthy_count(config: dict[str, Any], total_slots: int) -> int:
    return int(config.get("min_healthy_references") or 0) or max(1, total_slots)


def blocks_collision(config: dict[str, Any], first: str, second: str) -> bool:
    return config.get("advisor_mode") == "strategic" or (first, second) != ("aggregator", "advisor") or bool(config["block_aggregator_fallback"])


def invalid_preset(
    config: dict[str, Any], slots: list[dict[str, Any]], aggregator: dict[str, Any] | None,
) -> str:
    required = _required_healthy_count(config, len(slots))
    if len(slots) < required:
        return "insufficient_advisors"
    identities = {_slot_identity(s) for s in slots}
    if len(identities) != len(slots):
        return "duplicate_advisors"
    if blocks_collision(config, "aggregator", "advisor") and aggregator and _slot_identity(aggregator) in identities:
        return "aggregator_collision"
    return ""


def _policy(config: dict[str, Any]) -> tuple[Any, ...]:
    return (runtime.profile_key(), tuple(state.effective_ladder(config)), *(config.get(key) for key in (
        "sync_hermes_retries", "custom_retries", "max_elapsed_s", "max_wait_budget_s",
        "cooldown_s", "fallback_trigger_attempts", "fallback_sticky_s",
        "enabled", "min_healthy_references", "block_aggregator_fallback", "guard_empty_responses",
        "enable_secondary_fallback", "secondary_reference_model", "adaptive_fanout",
        "adaptive_max_interval", "adaptive_cache_keepalive_s", "chunked_context_trim", "concise_advisory",
        "advisor_mode", "advisor_budget", "simulate_advisor", "review_decisions", "review_before_release", "review_after_release",
    )))


def _classify_reference_output(
    label: str,
    text: str,
    *,
    explicit_failed: bool,
    is_failed_fn: Callable[[str], bool],
    guard_empty: bool,
    preset_name: str,
) -> tuple[bool, bool]:
    """Return ``(is_failed, rejected_empty)`` using one shared rule for both modes."""
    if explicit_failed or is_failed_fn(text):
        return True, False
    if guard_empty and optimize.is_empty_or_refusal_response(text):
        report.event("empty_response_rejected", preset=preset_name, label=label)
        return True, True
    return False, False


def _retry_wait(
    scheduled: float, retry_after: float, waited: float, wait_cap: float, remaining: float | None,
) -> tuple[float, str]:
    if wait_cap > 0 and waited >= wait_cap:
        return 0.0, "wait"
    if wait_cap > 0:
        scheduled = min(scheduled, wait_cap - waited)
    delay = max(scheduled, retry_after)
    if remaining is not None and delay >= remaining:
        return delay, "elapsed"
    if wait_cap > 0 and delay > wait_cap - waited:
        return delay, "wait"
    return delay, ""


def checkpoint_timeout(elapsed: float) -> float:
    return min(elapsed or 20, 20)


def retry_preview(config: dict[str, Any], ladder: list[float], advisors: int = 1, *, before_release: bool = False) -> dict[str, Any]:
    """Immediate transient failures, zero request time, no switches or Retry-After."""
    elapsed = float(config.get("max_elapsed_s") or 0)
    wait_cap = float(config.get("max_wait_budget_s") or 0)
    waits: list[float] = []
    spent = 0.0
    reason = ""
    attempts = len(ladder) + 1
    if config.get("advisor_mode") == "strategic":
        if before_release:
            elapsed = checkpoint_timeout(elapsed)
        reserved = advisors if before_release and config["review_after_release"] else 0
        attempts = (config["advisor_budget"] - reserved) // max(advisors, 1)
        if attempts <= 0 or config["simulate_advisor"] or not advisors:
            return {"attempts": 0, "waits": [], "total_sleep_s": 0.0, "limited_by": "calls"}
    for step in ladder:
        if len(waits) + 1 >= attempts:
            reason = "calls"
            break
        remaining = elapsed - spent if elapsed > 0 else None
        delay, reason = _retry_wait(step, 0.0, spent, wait_cap, remaining)
        if reason:
            break
        waits.append(delay)
        spent += delay
    return {"attempts": len(waits) + 1, "waits": waits, "total_sleep_s": spent, "limited_by": reason}


def retry_previews(config: dict[str, Any], ladder: list[float], advisors: int) -> dict[str, Any]:
    previews = {"preview": retry_preview(config, ladder, advisors)}
    if config.get("advisor_mode") == "strategic" and config["review_before_release"]:
        previews["release_preview"] = retry_preview(config, ladder, advisors, before_release=True)
    return previews


class _FanoutDecisionState:
    """Single source of truth for selective retries, secondary cascades, and quorum checks."""

    def __init__(
        self,
        *,
        config: dict[str, Any],
        initial_slots: list[dict[str, Any]],
        aggregator: dict[str, Any] | None,
        preset_name: str,
        slot_label_fn: Callable[[dict[str, Any]], str],
        apply_sticky_initial: bool = True,
    ) -> None:
        self.preset_name = preset_name
        self.slot_label_fn = slot_label_fn
        self.primary_slots: list[dict[str, Any]] = [dict(m) for m in initial_slots]
        self.slots: list[dict[str, Any]] = [dict(m) for m in initial_slots]
        self.total_slots = len(self.slots)
        self.required_healthy = _required_healthy_count(config, self.total_slots)
        self.ladder = [float(item) for item in state.effective_ladder(config)]
        self.max_wait_budget = float(config.get("max_wait_budget_s") or 0.0)
        self.enable_fallback = bool(config.get("enable_secondary_fallback"))
        self.fallback_trigger = int(config.get("fallback_trigger_attempts") or 2)
        self.sticky_ttl_s = float(config.get("fallback_sticky_s") or 0.0)
        self.secondary_chain = (
            _valid_secondary_chain(config.get("secondary_reference_model"), aggregator)
            if self.enable_fallback
            else []
        )
        self.secondary_idx = 0
        self.failures = [0] * self.total_slots
        self.pending_forbidden: set[int] = set()
        self.started = time.monotonic()
        self.elapsed_budget = float(config.get("max_elapsed_s") or 0)
        self.deadline = self.started + self.elapsed_budget if self.elapsed_budget else None
        self.cooldown_s = float(config.get("cooldown_s") or 0)
        self.fallback_activated = False
        self.switched_from: list[str] = []
        self.sticky_source_by_slot: dict[int, tuple[tuple[str, str], str]] = {}
        self.deferred_sticky_by_slot: dict[int, tuple[tuple[str, str], dict[str, Any]]] = {}
        self.resolved: list[Any | None] = [None] * self.total_slots
        self.last_failed_by_slot: dict[int, Any] = {}
        self.permanently_failed_labels: list[str] = []
        self.permanently_failed_indices: set[int] = set()
        self.pending_indices: list[int] = list(range(self.total_slots))
        self.failed_identities: set[tuple[str, str]] = set()
        self.waited_s = 0.0

        self.pin_scope = (runtime.profile_key(), preset_name)
        chain = {_slot_identity(cand): cand for cand in self.secondary_chain}
        self.pin_policy = (self.sticky_ttl_s, tuple(chain))
        if self.sticky_ttl_s > 0.0 and chain:
            agg_id = _slot_identity(aggregator) if (aggregator and aggregator.get("provider")) else None
            occupied = {_slot_identity(s) for s in self.slots}
            for idx, prim_slot in enumerate(self.slots):
                prim_id = _slot_identity(prim_slot)
                pinned = optimize.STICKY_FALLBACK_TRACKER.get((*self.pin_scope, *prim_id), policy=self.pin_policy)
                if pinned is None:
                    continue
                pinned_id = _slot_identity(pinned)
                if pinned_id not in chain or pinned_id == agg_id or pinned_id in (occupied - {prim_id}):
                    continue
                pinned = chain[pinned_id]
                if apply_sticky_initial:
                    prim_lbl = self.slot_label_fn(prim_slot)
                    sec_lbl = self.slot_label_fn(pinned)
                    occupied.discard(prim_id)
                    self.slots[idx] = dict(pinned)
                    occupied.add(pinned_id)
                    self.sticky_source_by_slot[idx] = (prim_id, prim_lbl)
                    report.event(
                        "sticky_fallback_reused",
                        preset=self.preset_name,
                        primary=prim_lbl,
                        secondary=sec_lbl,
                    )
                else:
                    self.deferred_sticky_by_slot[idx] = (prim_id, dict(pinned))
        else:
            optimize.STICKY_FALLBACK_TRACKER.clear_scope(self.pin_scope)

    def _pin_warm_backups(self) -> None:
        if not (self.enable_fallback and self.sticky_ttl_s > 0.0):
            return
        for idx in range(self.total_slots):
            if self.resolved[idx] is None or idx in self.sticky_source_by_slot:
                continue
            prim_id = _slot_identity(self.primary_slots[idx])
            cur_id = _slot_identity(self.slots[idx])
            if cur_id != prim_id:
                optimize.STICKY_FALLBACK_TRACKER.pin((*self.pin_scope, *prim_id), self.slots[idx],
                                                   ttl_s=self.sticky_ttl_s, policy=self.pin_policy)

    def reset_for_full_retry(self) -> list[dict[str, Any]]:
        """Drop batch-cached healthy items when Hermes retries with ``merge_healthy=False``."""
        self.resolved = [None] * self.total_slots
        self.pending_indices = [
            i for i in range(self.total_slots) if i not in self.permanently_failed_indices
        ]
        return [dict(self.slots[i]) for i in self.pending_indices]

    def assemble_outputs(self) -> list[Any]:
        merged: list[Any] = []
        for idx in range(self.total_slots):
            entry = self.resolved[idx] if self.resolved[idx] is not None else self.last_failed_by_slot.get(idx)
            if entry is not None:
                merged.append(entry)
        return merged

    def _score_batch(
        self, batch_items: list[tuple[str, str, Any, bool]], retry_delays: dict[int, float]
    ) -> tuple[list[int], list[str], set[int]]:
        still_pending: list[int] = []
        failed_labels: list[str] = []
        non_retryable_slots: set[int] = set()
        forbidden: set[int] = set()
        for pos, slot_idx in enumerate(self.pending_indices):
            if pos >= len(batch_items):
                lbl = self.slot_label_fn(self.slots[slot_idx])
                still_pending.append(slot_idx)
                failed_labels.append(lbl)
                self.failed_identities.add(_slot_identity(self.slots[slot_idx]))
                continue
            lbl, txt, payload, is_fail = batch_items[pos]
            if is_fail:
                still_pending.append(slot_idx)
                if txt == "[failed: true_moa_context_limit]":
                    lbl = "context_limit"
                    non_retryable_slots.add(slot_idx)
                elif txt == "[failed: advisor cooling down]":
                    lbl = "cooldown"
                    non_retryable_slots.add(slot_idx)
                failed_labels.append(lbl)
                self.last_failed_by_slot[slot_idx] = payload
                self.failed_identities.add(_slot_identity(self.slots[slot_idx]))
                kind = _failure_kind(txt)
                if kind == "forbidden" and retry_delays.get(slot_idx, 0) <= 0:
                    forbidden.add(slot_idx)
                if kind == "permanent":
                    non_retryable_slots.add(slot_idx)
            else:
                self.resolved[slot_idx] = payload
                self.last_failed_by_slot.pop(slot_idx, None)
                deferred_pin = self.deferred_sticky_by_slot.pop(slot_idx, None)
                if deferred_pin is not None:
                    optimize.STICKY_FALLBACK_TRACKER.invalidate((*self.pin_scope, *deferred_pin[0]))
        non_retryable_slots.update(forbidden & self.pending_forbidden)
        self.pending_forbidden = forbidden
        return still_pending, failed_labels, non_retryable_slots

    def _invalidate_failed_sticky(self, still_pending: list[int]) -> set[int]:
        sticky_failed_slots: set[int] = set()
        for failed_idx in still_pending:
            sticky_info = self.sticky_source_by_slot.pop(failed_idx, None)
            if sticky_info is None:
                continue
            prim_id, prim_lbl = sticky_info
            optimize.STICKY_FALLBACK_TRACKER.invalidate((*self.pin_scope, *prim_id))
            self.fallback_activated = True
            if prim_lbl not in self.switched_from:
                self.switched_from.append(prim_lbl)
            sticky_failed_slots.add(failed_idx)
        return sticky_failed_slots

    def _apply_deferred_sticky(
        self, still_pending: list[int], non_retryable_slots: set[int], has_next: bool
    ) -> tuple[set[int], list[str]]:
        switched: set[int] = set()
        targets: list[str] = []
        if not (self.enable_fallback and has_next and self.deferred_sticky_by_slot):
            if not has_next:
                self.deferred_sticky_by_slot.clear()
            return switched, targets
        occupied = {
            _slot_identity(self.slots[i])
            for i in range(self.total_slots)
            if self.resolved[i] is not None or i in still_pending
        }
        for target_idx in still_pending:
            deferred_info = self.deferred_sticky_by_slot.pop(target_idx, None)
            if deferred_info is None:
                continue
            prim_id, pinned_slot = deferred_info
            pinned_id = _slot_identity(pinned_slot)
            target_old_id = _slot_identity(self.slots[target_idx])
            if pinned_id in self.failed_identities or pinned_id in (occupied - {target_old_id}):
                optimize.STICKY_FALLBACK_TRACKER.invalidate((*self.pin_scope, *prim_id))
                continue
            prim_lbl = self.slot_label_fn(self.primary_slots[target_idx])
            sec_lbl = self.slot_label_fn(pinned_slot)
            occupied.discard(target_old_id)
            self.slots[target_idx] = dict(pinned_slot)
            occupied.add(pinned_id)
            self.sticky_source_by_slot[target_idx] = (prim_id, prim_lbl)
            non_retryable_slots.discard(target_idx)
            switched.add(target_idx)
            targets.append(sec_lbl)
            self.fallback_activated = True
            if prim_lbl not in self.switched_from:
                self.switched_from.append(prim_lbl)
            report.event("sticky_fallback_reused", preset=self.preset_name, primary=prim_lbl, secondary=sec_lbl)
        return switched, targets

    def _apply_secondary_cascade(
        self,
        *,
        still_pending: list[int],
        non_retryable_slots: set[int],
        sticky_failed_slots: set[int],
        deferred_switched_now: set[int],
        attempt_num: int,
        due: set[int],
        fast_switch_due: bool,
    ) -> tuple[set[int], list[str]]:
        switched: set[int] = set()
        targets: list[str] = []
        urgent = non_retryable_slots | sticky_failed_slots
        eligible = [i for i in still_pending if i not in deferred_switched_now and i in (due | urgent)]
        eligible.sort(key=lambda i: i not in urgent)
        occupied = {
            _slot_identity(self.slots[i])
            for i in range(self.total_slots)
            if self.resolved[i] is not None or i in still_pending
        }
        for target_idx in eligible:
            target_old_id = _slot_identity(self.slots[target_idx])
            chosen: dict[str, Any] | None = None
            while self.secondary_idx < len(self.secondary_chain):
                cand = self.secondary_chain[self.secondary_idx]
                self.secondary_idx += 1
                cand_id = _slot_identity(cand)
                if cand_id in self.failed_identities or cand_id in (occupied - {target_old_id}) or (self.cooldown_s and attempts.cooldowns.remaining(cand_id)):
                    logger.warning(
                        "true-moa: secondary reference %s:%s matches a failed or active slot — skipping candidate",
                        cand.get("provider"), cand.get("model"),
                    )
                    continue
                chosen = cand
                break
            if chosen is None and target_idx in sticky_failed_slots:
                prim_cand = dict(self.primary_slots[target_idx])
                prim_cand_id = _slot_identity(prim_cand)
                if prim_cand_id not in self.failed_identities and prim_cand_id not in (occupied - {target_old_id}):
                    occupied.discard(target_old_id)
                    self.slots[target_idx] = prim_cand
                    occupied.add(prim_cand_id)
                    non_retryable_slots.discard(target_idx)
                    switched.add(target_idx)
                    targets.append(self.slot_label_fn(prim_cand))
            elif chosen is not None:
                old_lbl = self.slot_label_fn(self.slots[target_idx])
                sec_lbl = self.slot_label_fn(chosen)
                occupied.discard(target_old_id)
                self.slots[target_idx] = dict(chosen)
                occupied.add(_slot_identity(chosen))
                non_retryable_slots.discard(target_idx)
                switched.add(target_idx)
                targets.append(sec_lbl)
                self.fallback_activated = True
                if old_lbl not in self.switched_from:
                    self.switched_from.append(old_lbl)
                report.event(
                    "reference_fallback_switched",
                    preset=self.preset_name,
                    primary=[old_lbl],
                    secondary=sec_lbl,
                    attempt=attempt_num,
                    fast_switch=fast_switch_due and target_idx not in due,
                )
                logger.warning(
                    "true-moa: reference %s failed %d attempt(s) — switched to secondary reference %s",
                    old_lbl, attempt_num, sec_lbl,
                )
        return switched, targets

    def evaluate_batch(
        self,
        batch_items: list[tuple[str, str, Any, bool]],
        *,
        attempt_num: int,
        retry_delays: dict[int, float] | None = None,
        remaining_calls: int | None = None,
    ) -> dict[str, Any]:
        expired = self.deadline is not None and time.monotonic() >= self.deadline
        if expired and remaining_calls is None:
            return {"action": "abort", "failed": ["elapsed_budget"], "budget_capped": True}
        still_pending, failed_labels, non_retryable_slots = self._score_batch(batch_items, retry_delays or {})
        for index in still_pending:
            self.failures[index] += 1
        healthy_count = sum(1 for r in self.resolved if r is not None)
        if not still_pending:
            if healthy_count >= self.required_healthy:
                self._pin_warm_backups()
                all_clean = (healthy_count == self.total_slots) and not self.permanently_failed_labels
                return {
                    "action": "accept",
                    "outputs": self.assemble_outputs(),
                    "allow_cache": all_clean,
                    "quorum": not all_clean,
                    "healthy": healthy_count,
                    "failed": list(self.permanently_failed_labels),
                }
            return {
                "action": "abort",
                "failed": list(dict.fromkeys([*self.permanently_failed_labels, *failed_labels])),
                "budget_capped": False,
            }

        sticky_failed_slots = self._invalidate_failed_sticky(still_pending)
        attempt_idx = max(0, attempt_num - 1)
        budget_exhausted = self.max_wait_budget > 0.0 and self.waited_s >= self.max_wait_budget
        calls_exhausted = remaining_calls is not None and len(still_pending) > remaining_calls
        has_next = attempt_idx < len(self.ladder) and not (expired or budget_exhausted or calls_exhausted)

        deferred_switched_now, deferred_targets = self._apply_deferred_sticky(
            still_pending, non_retryable_slots, has_next
        )
        due = {i for i in still_pending if self.failures[i] >= self.fallback_trigger}
        fast_switch_due = bool(non_retryable_slots) or bool(sticky_failed_slots)
        due.difference_update(non_retryable_slots)
        switched_now = set(deferred_switched_now)
        switched_targets = list(deferred_targets)
        if self.enable_fallback and has_next and (due or fast_switch_due):
            cascaded_slots, cascaded_targets = self._apply_secondary_cascade(
                still_pending=still_pending,
                non_retryable_slots=non_retryable_slots,
                sticky_failed_slots=sticky_failed_slots,
                deferred_switched_now=deferred_switched_now,
                attempt_num=attempt_num,
                due=due,
                fast_switch_due=fast_switch_due,
            )
            switched_now |= cascaded_slots
            switched_targets.extend(cascaded_targets)
        for index in switched_now:
            self.failures[index] = 0
        self.pending_forbidden.difference_update(switched_now)

        candidates = set(still_pending) - non_retryable_slots
        only_fast_switched = bool(switched_now) and candidates <= switched_now and (not due or candidates <= deferred_switched_now)
        scheduled = self.ladder[attempt_idx] if has_next and not only_fast_switched else 0.0
        retry_after = max(((retry_delays or {}).get(i, 0) for i in candidates - switched_now), default=0)
        remaining = self.deadline - time.monotonic() if self.deadline is not None else None
        delay, limited_by = _retry_wait(scheduled, retry_after, self.waited_s, self.max_wait_budget, remaining)
        if has_next and self.cooldown_s:
            for index in candidates:
                if attempts.cooldowns.remaining(_slot_identity(self.slots[index])) > delay:
                    non_retryable_slots.add(index)
                    if "cooldown" not in failed_labels:
                        failed_labels.append("cooldown")

        if non_retryable_slots:
            for dead_idx in sorted(non_retryable_slots):
                self.permanently_failed_indices.add(dead_idx)
                raw_dead = self.last_failed_by_slot.get(dead_idx)
                dead_lbl = raw_dead[0] if isinstance(raw_dead, tuple) and raw_dead else self.slot_label_fn(self.slots[dead_idx])
                if dead_lbl not in self.permanently_failed_labels:
                    self.permanently_failed_labels.append(str(dead_lbl))
            still_pending = [idx for idx in still_pending if idx not in non_retryable_slots]

        self.pending_indices = still_pending
        healthy_count = sum(1 for r in self.resolved if r is not None)
        max_possible_healthy = healthy_count + len(self.pending_indices)
        if not self.pending_indices or not has_next or max_possible_healthy < self.required_healthy or limited_by:
            all_failed_names = list(dict.fromkeys([*self.permanently_failed_labels, *failed_labels]))
            if healthy_count >= self.required_healthy:
                self._pin_warm_backups()
                return {
                    "action": "accept",
                    "outputs": self.assemble_outputs(),
                    "allow_cache": False,
                    "quorum": True,
                    "healthy": healthy_count,
                    "failed": all_failed_names,
                }
            if remaining_calls is not None and healthy_count:
                # Strategic must retain dissent even when a partial batch cannot authorize the operation.
                return {"action": "partial", "outputs": self.assemble_outputs(), "allow_cache": False,
                        "quorum": False, "healthy": healthy_count, "failed": all_failed_names}
            return {
                "action": "abort",
                "failed": ["elapsed_budget"] if limited_by == "elapsed" else all_failed_names,
                "forbidden": bool(non_retryable_slots & self.pending_forbidden),
                "budget_capped": bool(limited_by or (
                    budget_exhausted
                    and max_possible_healthy >= self.required_healthy
                    and attempt_idx < len(self.ladder)
                    and bool(self.pending_indices)
                )),
            }

        return {
            "action": "retry",
            "slots": [dict(self.slots[i]) for i in self.pending_indices],
            "delay_s": delay,
            "retry_after_s": retry_after,
            "failed": failed_labels,
            "healthy": healthy_count,
            "switched_to": switched_targets,
        }
