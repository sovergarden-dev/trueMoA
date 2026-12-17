"""Worker-local timing and retry information propagated through Hermes' context copies."""

from __future__ import annotations

import math
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any

from . import report, state


@dataclass
class Sample:
    slot: dict[str, Any] | None = None
    elapsed_ms: int | None = None
    late: bool = False
    retry_after: float = 0.0
    status_code: int | None = None
    error_detail: str = ""


@dataclass
class Batch:
    aggregator: dict[str, Any]
    config: dict[str, Any]
    deadline: float | None
    reservations: dict[str, dict[str, Any] | None]
    samples: dict[int, Sample] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    interrupted: Callable[[str, Any], bool] | None = None

    def reserve(self, model: str) -> bool:
        key = model.strip().casefold()
        sample = _sample.get()
        owner = sample.slot if sample else None
        with self.lock:
            if key in self.reservations:
                return owner is not None and self.reservations[key] is owner
            self.reservations[key] = owner
            return True


current_batch: ContextVar[Batch | None] = ContextVar("true_moa_batch", default=None)
_sample: ContextVar[Sample | None] = ContextVar("true_moa_sample", default=None)


@contextmanager
def capture(
    aggregator: dict[str, Any], config: dict[str, Any], deadline: float | None,
    reservations: dict[str, dict[str, Any] | None],
) -> Iterator[Batch]:
    batch = Batch(aggregator, config, deadline, reservations)
    token = current_batch.set(batch)
    try:
        yield batch
    finally:
        current_batch.reset(token)


def retry_after(value: Any) -> float:
    try:
        delay = float(value)
    except (ValueError, TypeError, OverflowError):
        try:
            delay = parsedate_to_datetime(str(value)).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            return 0.0
    return max(0.0, delay) if math.isfinite(delay) else 0.0


def wrap_reference(original: Callable[..., Any]) -> Callable[..., Any]:
    def timed(slot: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        batch = current_batch.get()
        if batch is None:
            return original(slot, *args, **kwargs)
        sample = Sample(slot=slot)
        batch.samples[id(slot)] = sample
        token = _sample.set(sample)
        start = time.monotonic()
        try:
            return original(slot, *args, **kwargs)
        finally:
            finished = time.monotonic()
            sample.elapsed_ms = round((finished - start) * 1000)
            sample.late = batch.deadline is not None and finished >= batch.deadline
            _sample.reset(token)
    return timed


def wrap_call(original: Callable[..., Any]) -> Callable[..., Any]:
    def observed(*args: Any, **kwargs: Any) -> Any:
        sample = _sample.get()
        batch = current_batch.get()
        if sample is None or batch is None:
            return original(*args, **kwargs)
        if batch.deadline is not None:
            from agent.auxiliary_client import _effective_aux_timeout

            timeout = _effective_aux_timeout("moa_reference", kwargs.get("timeout"))
            remaining = batch.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("True MoA advisor budget expired")
            kwargs["timeout"] = min(timeout, remaining) if timeout and timeout > 0 else remaining
        try:
            return original(*args, **kwargs)
        except Exception as exc:
            response = getattr(exc, "response", None)
            headers = getattr(response, "headers", None) or getattr(exc, "headers", None) or {}
            sample.retry_after = retry_after(headers.get("Retry-After") or headers.get("retry-after"))
            body = getattr(exc, "body", None)
            if isinstance(body, dict):
                error = body.get("error", body)
                if isinstance(error, dict):
                    sample.error_detail = " ".join(
                        str(error[key]) for key in ("code", "type", "message")
                        if isinstance(error.get(key), (str, int))
                    )[:2048]
            status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
            if isinstance(status, int) or (isinstance(status, str) and status.isdecimal()):
                sample.status_code = int(status)
            raise
    return observed


def protect_route(original: Callable[..., Any]) -> Callable[..., Any]:
    name = original.__name__
    task_index = {"_try_payment_fallback": 1, "_resolve_auto_route": 1, "_get_cached_client": 8}.get(name, 0)

    def guarded(*args: Any, **kwargs: Any) -> Any:
        task = args[task_index] if len(args) > task_index else kwargs.get("task")
        if task != "moa_reference":
            return original(*args, **kwargs)
        batch = current_batch.get()
        config = batch.config if batch else state.load()
        if name == "_get_cached_client":
            provider = args[0] if args else kwargs.get("provider")
            if (str(provider or "").strip().lower() or "auto") != "auto" or not config["enabled"]:
                return original(*args, **kwargs)
            report.event("aggregator_fallback_blocked", reason="auto_route")
            return None, None
        if name == "_resolve_auto_route":
            if not config["enabled"]:
                return original(*args, **kwargs)
            report.event("aggregator_fallback_blocked", reason="auto_route")
            return None, None, ""
        if not (config["enabled"] and config["block_aggregator_fallback"]):
            return original(*args, **kwargs)
        if name == "_try_configured_fallback_chain" and config.get("advisor_mode") != "strategic":
            result = original(*args, **kwargs)
            client, model, label = result
            if client is None:
                return result
            if batch and model and batch.aggregator.get("model"):
                target = str(model).strip().casefold()
                if target and target != str(batch.aggregator["model"]).strip().casefold() and not re.search(r"\(moa\)$", label, re.I):
                    if batch.reserve(target):
                        return result
                    report.event("duplicate_advisor_blocked", model=target)
                    return None, None, ""
        report.event("aggregator_fallback_blocked", reason="auxiliary_chain")
        return None, None, ""
    return guarded


class Cooldowns:
    """Keep per-model backoff local to the profile. A successful call clears its history."""

    def __init__(self) -> None:
        self._until: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._until.clear()

    def remaining(self, key: tuple[str, str]) -> float:
        with self._lock:
            return max(0.0, self._until.get(key, 0.0) - time.monotonic())

    def update(self, key: tuple[str, str], seconds: float) -> None:
        with self._lock:
            now = time.monotonic()
            self._until = {k: end for k, end in self._until.items() if end > now and k != key}
            if seconds > 0:
                if len(self._until) >= 128:
                    self._until.pop(min(self._until, key=self._until.__getitem__))
                self._until[key] = now + seconds


cooldowns = Cooldowns()
