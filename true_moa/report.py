"""Append-only recovery log for the True MoA gate.

One JSON object per line, one file per day under
``<HERMES_HOME>/plugin-data/true-moa/reports/``. Storing logs in ``plugin-data``
keeps the plugin install directory immutable so Hermes PM's workspace stamp
remains clean across every turn. No prompt text, no message bodies, no credentials.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import math
import os
import stat
import sys
import tempfile
import threading
import time
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import Iterator
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import state

logger = logging.getLogger(__name__)

# Optional sandbox override used by offline tests; None resolves dynamically to plugin-data/true-moa/reports.
REPORT_DIR: Path | None = None
RETENTION_DAYS = 90
_MAX_SEEN_ATTEMPT_IDS = 2048

_lock = threading.Lock()
_last_pruned_key: tuple[Path | None, str] = (None, "")
_legacy_reports_checked = False


def resolve_report_dir(*, ignore_override: bool = False) -> Path:
    """Return the active reports directory (sandbox override if set, else plugin-data)."""
    if not ignore_override and REPORT_DIR is not None:
        return REPORT_DIR
    return state.plugin_data_root() / "reports"


def _log_date(path: Path) -> datetime.date | None:
    if not path.name.startswith("gate-") or path.suffix != ".jsonl":
        return None
    digits = path.stem[5:]
    if len(digits) != 8 or not digits.isascii() or not digits.isdecimal():
        return None
    try:
        return datetime.date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None


def _regular(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if sys.platform == "win32" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)


def _report_lock(directory: Path) -> Any:
    try:
        from hermes_cli.plugins_state import _locked_plugin_state
    except ImportError:
        return nullcontext()
    return _locked_plugin_state(directory)


def _merge_legacy(source: Path, dest: Path) -> None:
    # A committed prefix survives an interrupted unlink and later appends.
    existing = os.path.lexists(dest)
    if existing and not _regular(dest):
        raise OSError(f"Not a regular report: {dest}")
    source_stat = source.stat()
    digest = hashlib.sha256()
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as output:
            temp = Path(output.name)
            end = b""
            with source.open("rb") as old:
                while chunk := old.read(65536):
                    output.write(chunk)
                    digest.update(chunk)
                    end = chunk[-1:]
            if end and end != b"\n":
                output.write(b"\n")
                digest.update(b"\n")
            if existing:
                with dest.open("rb") as current:
                    prefix = hashlib.sha256()
                    remaining = output.tell()
                    while remaining and (part := current.read(min(65536, remaining))):
                        prefix.update(part)
                        remaining -= len(part)
                    if remaining or prefix.digest() != digest.digest():
                        current.seek(0)
                    while chunk := current.read(65536):
                        output.write(chunk)
                        digest.update(chunk)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, dest)
        with dest.open("rb") as saved:
            verified = hashlib.file_digest(saved, "sha256").digest() == digest.digest()
        latest = source.lstat()
        if not verified or not os.path.samestat(source_stat, latest) or (latest.st_size, latest.st_mtime_ns) != (source_stat.st_size, source_stat.st_mtime_ns):
            raise OSError(f"Legacy report changed or verification failed: {source}")
        source.unlink()
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def migrate_legacy_reports(legacy_dir: Path | None = None, target_dir: Path | None = None) -> int:
    """Transfer only dated report files, keeping any unrelated files in place."""
    global _legacy_reports_checked
    default_paths = legacy_dir is None and target_dir is None
    if default_paths and _legacy_reports_checked:
        return 0
    src_dir = legacy_dir if legacy_dir is not None else state.PLUGIN_DIR / "reports"
    dst_dir = target_dir if target_dir is not None else resolve_report_dir(ignore_override=True)
    moved = 0
    with _lock:
        try:
            if _regular(src_dir, directory=True) and src_dir.resolve() != dst_dir.resolve():
                dst_dir.mkdir(parents=True, exist_ok=True)
                if not _regular(dst_dir, directory=True):
                    return 0
                with _report_lock(dst_dir):
                    if not _regular(src_dir, directory=True):
                        return 0
                    for item in sorted(src_dir.iterdir()):
                        if _log_date(item) and _regular(item):
                            _merge_legacy(item, dst_dir / item.name)
                            moved += 1
                    if not any(src_dir.iterdir()):
                        src_dir.rmdir()
            if default_paths:
                _legacy_reports_checked = True
        except OSError as exc:
            logger.warning("true-moa: could not migrate legacy reports (%s)", exc)
    return moved


def _path_for(report_dir: Path, when: float) -> Path:
    return report_dir / f"gate-{time.strftime('%Y%m%d', time.localtime(when))}.jsonl"


def _first_day(today: datetime.date, days: int) -> datetime.date:
    return today - datetime.timedelta(days=days - 1)


def _prune_expired(report_dir: Path, now: float) -> None:
    global _last_pruned_key
    today_str = time.strftime("%Y%m%d", time.localtime(now))
    prune_key = (report_dir, today_str)
    if _last_pruned_key == prune_key or RETENTION_DAYS <= 0:
        return
    _last_pruned_key = prune_key
    cutoff = _first_day(datetime.datetime.fromtimestamp(now).date(), RETENTION_DAYS)
    for path in report_dir.glob("gate-????????.jsonl"):
        day = _log_date(path)
        if day and day < cutoff and _regular(path):
            try:
                path.unlink()
            except OSError:
                pass


def event(name: str, **fields: Any) -> None:
    """Record one gate event. Never raises — a broken log must not break a turn."""
    now = time.time()
    record = {"ts": round(now, 3), "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "event": name}
    if name == "reference_call":
        record["usage_reported"] = has_tokens(fields)
    for key, value in fields.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            record[key] = value
        elif isinstance(value, (list, tuple, set)):
            record[key] = [str(item) for item in value][:16]
        else:
            record[key] = str(value)[:400]
    try:
        line = json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return
    if REPORT_DIR is None:
        migrate_legacy_reports()
    active_dir = resolve_report_dir()
    try:
        with _lock:
            active_dir.mkdir(parents=True, exist_ok=True)
            with _report_lock(active_dir):
                _prune_expired(active_dir, now)
                with _path_for(active_dir, now).open("a+b") as fh:
                    if fh.tell():
                        fh.seek(-1, os.SEEK_END)
                        if fh.read(1) != b"\n":
                            line = b"\n" + line
                    fh.write(line + b"\n")
    except (OSError, ImportError) as exc:
        logger.debug("true-moa: report write failed: %s", exc)


def _finite_number(raw: str) -> int | float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Invalid report number")
    return int(raw) if raw.removeprefix("-").isdigit() else value


def _parse_event(line: bytes) -> dict[str, Any] | None:
    try:
        row = json.loads(line, parse_int=_finite_number, parse_float=_finite_number, parse_constant=_finite_number)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if isinstance(row, dict) and isinstance(row.get("event"), str) and row["event"]:
        return row
    return None


def _reverse_events(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("rb") as stream:
        position = stream.seek(0, os.SEEK_END)
        fragments: list[bytes] = []
        complete = False
        while position:
            size = min(65536, position)
            position -= size
            stream.seek(position)
            pieces = stream.read(size).split(b"\n")
            for piece in reversed(pieces[1:]):
                if complete:
                    fragments.append(piece)
                    row = _parse_event(b"".join(reversed(fragments)))
                    if row is not None:
                        yield row
                complete = True
                fragments.clear()
            if complete:
                fragments.append(pieces[0])
        if fragments:
            row = _parse_event(b"".join(reversed(fragments)))
            if row is not None:
                yield row


def tail(limit: int = 20) -> list[dict[str, Any]]:
    """Return the newest complete events in chronological order."""
    if limit <= 0:
        return []
    if REPORT_DIR is None:
        migrate_legacy_reports()
    active_dir = resolve_report_dir()
    rows: list[dict[str, Any]] = []
    today = datetime.date.today()
    first = _first_day(today, RETENTION_DAYS)
    for path in sorted(active_dir.glob("gate-????????.jsonl"), reverse=True):
        day = _log_date(path)
        if not day or not first <= day <= today or not _regular(path):
            continue
        try:
            for row in _reverse_events(path):
                rows.append(row)
                if len(rows) == limit:
                    return rows[::-1]
        except OSError:
            continue
    return rows[::-1]


_EVENTS = (
    "reference_retry", "reference_fallback_switched", "reference_outage", "aggregator_fallback_blocked",
    "quorum_accepted", "gate_installed", "adaptive_fanout_skipped", "sticky_fallback_reused",
    "chunked_trim_applied", "empty_response_rejected", "gate_interrupted", "duplicate_advisor_blocked",
)
_METRICS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens", "latency_ms")


def measured_count(value: Any) -> int | None:
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 16:
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**53 else None


def _number(value: Any) -> int:
    return measured_count(value) or 0


def _reasoning_count(raw: Any) -> int | None:
    def field(obj: Any, key: str) -> Any:
        return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)

    counts = [measured_count(field(raw, "reasoning_tokens"))]
    for detail, key in (("output_tokens_details", "reasoning_tokens"), ("completion_tokens_details", "reasoning_tokens"),
                        ("output_tokens_details", "thinking_tokens")):
        counts.append(measured_count(field(field(raw, detail), key)))
    return next((n for n in counts if n), 0 if 0 in counts else None)


def measured_usage(usage: Any) -> dict[str, int]:
    aliases = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens"}
    fields = {}
    raw = getattr(usage, "raw_usage", usage)
    for name in _METRICS:
        if name == "latency_ms":
            continue
        if name == "reasoning_tokens" and raw is not None:
            reasoning = _reasoning_count(raw)
            if reasoning is not None:
                fields[name] = reasoning
            continue
        keys = (name, aliases[name]) if name in aliases else (name,)
        for key in keys:
            value = measured_count(usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None))
            if value is not None:
                break
        if value is None:
            continue
        # Hermes creates zero-filled CanonicalUsage even when the provider omitted usage.
        if raw is None and value == 0:
            continue
        if isinstance(raw, dict) and name in aliases and not any(measured_count(raw.get(k)) is not None for k in keys):
            continue
        fields[name] = value
    return fields


def has_tokens(fields: dict[str, Any]) -> bool:
    return all(measured_count(fields.get(key)) is not None for key in ("input_tokens", "output_tokens"))


def known_price(status: Any, amount: Any) -> dict[str, str]:
    if status not in ("actual", "estimated", "included") or amount is None:
        return {}
    try:
        cost = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return {}
    if not cost.is_finite() or cost < 0 or not math.isfinite(float(cost)) or (status == "included" and cost != 0):
        return {}
    return {"cost_status": status, "cost_usd": str(cost)}


def percentile(histogram: Counter[int], percent: int) -> int | None:
    rank = math.ceil(sum(histogram.values()) * percent / 100)
    for elapsed in sorted(histogram):
        rank -= histogram[elapsed]
        if rank <= 0:
            return elapsed
    return None


def _output_metrics(metrics: Counter[str]) -> dict[str, Any]:
    measured = metrics["output_calls"]
    return {
        "output_calls": measured,
        "uncertain_usage_calls": metrics["uncertain_usage_calls"],
        "avg_output_tokens": round(metrics["output_tokens"] / max(1, metrics["calls"])),
        "avg_measured_output_tokens": round(metrics["output_tokens"] / measured) if measured else None,
    }


def _quality(metrics: Counter[str], latency: Counter[int], cost: Decimal) -> dict[str, Any]:
    timed = sum(latency.values())
    known = metrics["classified"]
    priced = metrics["priced"]
    return {
        **{f"total_{key}": metrics[key] for key in _METRICS},
        "usage_calls": metrics["usage_calls"],
        "success_pct": round(100 * metrics["successful"] / known, 1) if known else None,
        "classified_calls": known, "backup_calls": metrics["backup"],
        "reasoning_calls": metrics["reasoning_calls"],
        "p50_ms": percentile(latency, 50), "p95_ms": percentile(latency, 95),
        "timed_calls": timed, "cost_usd": str(cost) if priced else None,
        "avg_latency_ms": round(sum(ms * count for ms, count in latency.items()) / timed) if timed else None,
        "input_calls": metrics["input_calls"],
        **_output_metrics(metrics),
        "priced_calls": priced, "estimated_calls": metrics["estimated"], "included_calls": metrics["included"],
    }


class _Totals:
    def __init__(self) -> None:
        self.events = Counter(dict.fromkeys(_EVENTS, 0))
        self.latencies: defaultdict[str, Counter[int]] = defaultdict(Counter)
        self.costs: defaultdict[str, Decimal] = defaultdict(Decimal)
        self.retried = 0
        self.recovered = 0
        self.models: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.diagnoses: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.mode_metrics: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.mode_latencies: defaultdict[str, Counter[int]] = defaultdict(Counter)
        self.mode_costs: defaultdict[str, Decimal] = defaultdict(Decimal)
        self.seen_attempt_ids: OrderedDict[str, None] = OrderedDict()
        self.recent: deque[dict[str, Any]] = deque(maxlen=32)
        self.history: deque[dict[str, Any]] = deque(maxlen=512)
        self.reviews: deque[dict[str, Any]] = deque(maxlen=12)
        self.review_counts: Counter[str] = Counter()
        self.resolution_ids: set[str] = set()
        self.revocations: set[str] = set()
        self.legacy_resolutions: Counter[str] = Counter()
        self.legacy_updates: dict[tuple[str, str], int] = {}
        self.late_usage: dict[str, dict[str, Any]] = {}

    def _apply_usage(self, row: dict[str, Any]) -> None:
        task = row.get("task")
        if not isinstance(task, str) or not task:
            return
        for entry in reversed(self.reviews):
            if entry.get("task") == task:
                entry.update({key: value for key, value in row.items() if key.startswith("task_")})
                return
        # Late updates are cumulative. A task can receive many updates after midnight.
        if len(self.reviews) != self.reviews.maxlen:
            self.late_usage[task] = row

    def _count_resolutions(self, row: dict[str, Any]) -> None:
        ids = row.get("resolved_ids")
        revoked = row.get("revoked_id")
        if isinstance(ids, list) and ids:
            self.resolution_ids.update(key for key in ids if isinstance(key, str) and key)
        if isinstance(revoked, str) and revoked:
            self.revocations.add(revoked)
        if ids or revoked:
            return
        # Older rows can identify the task but not the individual resolution.
        task = row.get("task")
        resolved = _number(row.get("resolved_count", int(row.get("resolved") is True)))
        if isinstance(task, str) and task:
            delta = resolved - _number(row.get("revoked_count"))
            turn = row.get("turn")
            if delta and isinstance(turn, str) and turn:
                self.legacy_updates[task, turn] = delta
            elif delta:
                self.legacy_resolutions[task] += delta
        else:
            self.review_counts["resolved"] += resolved

    def add(self, row: dict[str, Any]) -> None:
        name = str(row.get("event", ""))
        self.recent.append(row)
        if name == "strategic_accounting":
            self._apply_usage(row)
            return
        if name == "strategic_review":
            self.reviews.append(row)
            if len(self.reviews) == self.reviews.maxlen:
                self.late_usage.clear()
            self.review_counts["reviews"] += 1
            self.review_counts["calls"] += _number(row.get("calls"))
            opened = row.get("opened", row.get("outcome") in ("BLOCK", "REVISE"))
            self.review_counts["findings"] += _number(row.get("opened_count", int(bool(opened))))
            self._count_resolutions(row)
            return
        if name == "reference_call":
            attempt_id = row.get("attempt_id")
            if isinstance(attempt_id, str) and attempt_id:
                if attempt_id in self.seen_attempt_ids:
                    self.seen_attempt_ids.move_to_end(attempt_id)
                    return
                self.seen_attempt_ids[attempt_id] = None
                while len(self.seen_attempt_ids) > _MAX_SEEN_ATTEMPT_IDS:
                    self.seen_attempt_ids.popitem(last=False)
        if name in self.events and not (name == "reference_retry" and row.get("scheduled")):
            self.events[name] += 1
        if name == "reference_call" and row.get("retry_batch"):
            self.events["reference_retry"] += 1
        if name in {"advisor_turn", "reference_call", "reference_outage", "gate_interrupted", "advice_reused",
                    "reference_retry", "reference_wait"}:
            self.history.append(row)
        outcome = row.get("outcome")
        if name == "advisor_turn" and outcome in ("accepted", "quorum", "halt"):
            retries = _number(row["retry_calls"]) if "retry_calls" in row else _number(row.get("attempts")) - 1
            if retries <= 0:
                return
            self.retried += 1
            if outcome in ("accepted", "quorum"):
                self.recovered += 1
        if name != "reference_call":
            return
        label = str(row.get("label") or row.get("model_key") or "unknown")
        raw_mode = row.get("advisor_mode")
        mode_key = raw_mode if raw_mode in ("classic", "strategic") else "unknown"
        model = self.models[label]
        mode_m = self.mode_metrics[mode_key]
        for bucket in (model, mode_m):
            bucket["calls"] += 1
        # Older Hermes logs used zero for both missing and measured counters.
        ambiguous = "usage_reported" not in row or (row.get("usage_reported") is False and has_tokens(row))
        uncertain = False
        for token in ("input", "output", "reasoning"):
            count = measured_count(row.get(token + "_tokens"))
            if count == 0 and ambiguous:
                uncertain |= token != "reasoning"
            elif count is not None:
                model[token + "_calls"] += 1
                mode_m[token + "_calls"] += 1
        output = measured_count(row.get("output_tokens"))
        reasoning = measured_count(row.get("reasoning_tokens"))
        if output is not None and reasoning is not None and not (ambiguous and (output == 0 or reasoning == 0)):
            for bucket in (model, mode_m):
                bucket["paired_calls"] += 1
                bucket["paired_output"] += output
                bucket["paired_reasoning"] += reasoning
        if uncertain:
            model["uncertain_usage_calls"] += 1
            mode_m["uncertain_usage_calls"] += 1
        elif row.get("usage_reported", True) is True and has_tokens(row):
            model["usage_calls"] += 1
            mode_m["usage_calls"] += 1
        if outcome in ("failed", "empty", "late", "ok"):
            for bucket in (model, mode_m):
                bucket["classified"] += 1
                bucket["successful" if outcome == "ok" else "failed"] += 1
        if row.get("backup") is True:
            model["backup"] += 1
            mode_m["backup"] += 1
        if row.get("latency_source") == "worker" and measured_count(row.get("latency_ms")) is not None:
            ms_val = int(row["latency_ms"])
            self.latencies[label][ms_val] += 1
            self.mode_latencies[mode_key][ms_val] += 1
        price = known_price(row.get("cost_status"), row.get("cost_usd"))
        if price:
            dec_cost = Decimal(price["cost_usd"])
            self.costs[label] += dec_cost
            self.mode_costs[mode_key] += dec_cost
            for bucket in (model, mode_m):
                bucket["priced"] += 1
                bucket[price["cost_status"]] += 1
        for field in _METRICS:
            num = _number(row.get(field))
            model[field] += num
            mode_m[field] += num
        if row.get("latency_source") == "batch":
            model["batch_estimates"] += 1
            mode_m["batch_estimates"] += 1
        diagnosis = str(row.get("diagnosis") or "miss_other")
        self.diagnoses[label][diagnosis] += 1
        if diagnosis != "first_call":
            try:
                model["prefix_sum"] += round(10 * float(row.get("prefix_match_pct") or 0))
            except (ValueError, TypeError, OverflowError):
                return
            model["prefix_count"] += 1

    def merge(self, day: _Totals) -> None:
        self.events.update(day.events)
        self.retried += day.retried
        self.recovered += day.recovered
        self.recent.extend(day.recent)
        self.history.extend(day.history)
        for update in day.late_usage.values():
            self._apply_usage(update)
        self.reviews.extend(dict(entry) for entry in day.reviews)
        self.review_counts.update(day.review_counts)
        self.resolution_ids.update(day.resolution_ids)
        self.revocations.update(day.revocations)
        self.legacy_resolutions.update(day.legacy_resolutions)
        self.legacy_updates.update(day.legacy_updates)
        for label, data in day.models.items():
            self.models[label].update(data)
            self.latencies[label].update(day.latencies[label])
            self.costs[label] += day.costs[label]
            self.diagnoses[label].update(day.diagnoses[label])
        for mode_key, data in day.mode_metrics.items():
            self.mode_metrics[mode_key].update(data)
            self.mode_latencies[mode_key].update(day.mode_latencies[mode_key])
            self.mode_costs[mode_key] += day.mode_costs[mode_key]

    def telemetry(self) -> dict[str, Any]:
        totals: Counter[str] = Counter()
        latency: Counter[int] = Counter()
        reasons: Counter[str] = Counter()
        rows = []
        for label, metrics in self.models.items():
            totals.update(metrics)
            latency.update(self.latencies[label])
            reasons.update(self.diagnoses[label])
            n = metrics["calls"]
            rows.append({
                **_quality(metrics, self.latencies[label], self.costs[label]),
                "label": label, "calls": n, "failed": metrics["failed"],
                "cache_hit_pct": _hit_rate(metrics),
                "top_diagnosis": self.diagnoses[label].most_common(1)[0][0],
            })
        by_mode: dict[str, dict[str, Any]] = {}
        for mode_key in ("classic", "strategic", "unknown"):
            if mode_key not in self.mode_metrics:
                continue
            metrics = self.mode_metrics[mode_key]
            by_mode[mode_key] = {
                **_quality(metrics, self.mode_latencies[mode_key], self.mode_costs[mode_key]),
                "calls": metrics["calls"],
                "failed": metrics["failed"],
                "cache_hit_pct": _hit_rate(metrics),
            }
        return {
            **_quality(totals, latency, sum(self.costs.values(), Decimal(0))),
            "retried_runs": self.retried, "recovered_runs": self.recovered,
            "recovery_pct": round(100 * self.recovered / self.retried, 1) if self.retried else None,
            "calls": totals["calls"], "failed": totals["failed"],
            "batch_estimates": totals["batch_estimates"],
            "cache_hit_pct": _hit_rate(totals),
            "avg_reasoning_pct": round(100 * totals["reasoning_tokens"] / totals["output_tokens"], 1) if totals["output_tokens"] else 0.0,
            "reasoning_output_calls": totals["paired_calls"],
            "measured_reasoning_pct": round(100 * totals["paired_reasoning"] / totals["paired_output"], 1) if totals["paired_output"] else None,
            "avg_prefix_match_pct": round(totals["prefix_sum"] / (10 * max(1, totals["prefix_count"])), 1),
            "miss_reasons": dict(reasons),
            "by_model": sorted(rows, key=lambda item: (-item["calls"], item["label"])),
            "by_mode": by_mode,
        }

    def turns(self) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for row in self.history:
            turn = row.get("turn")
            if not isinstance(turn, str):
                continue
            entry = groups.pop(turn, {"turn": turn, "calls": [], "waits": [], "outcome": "pending"})
            entry.update({key: row[key] for key in ("utc", "preset", "attempts", "rounds", "retry_calls", "total", "healthy", "elapsed_ms", "reason") if key in row})
            if row["event"] == "reference_call":
                entry["calls"].append({key: row.get(key) for key in (
                    "label", "outcome", "latency_ms", "latency_source", "attempt", "status_code", "slot_index", "backup",
                )})
            elif row["event"] == "reference_retry":
                entry["waits"].append({key: row.get(key) for key in ("attempt", "delay_s", "retry_after_s", "ts")})
            elif row["event"] == "reference_wait":
                waits = entry["waits"]
                if waits and waits[-1]["attempt"] == row.get("attempt"):
                    waits[-1].update(actual_ms=row.get("actual_ms"), result=row.get("wait_result"))
                if row.get("wait_result") == "disabled":
                    entry["outcome"] = "interrupted"
            else:
                entry["outcome"] = row.get("outcome") or ("interrupted" if row["event"] == "gate_interrupted" else "halt")
                if row.get("failed"):
                    entry["failed"] = row["failed"]
            groups[turn] = entry
        return list(reversed(list(groups.values())[-12:]))


def _hit_rate(values: Counter[str]) -> float:
    tokens = values["input_tokens"] + values["cache_read_tokens"] + values["cache_write_tokens"]
    return round(100 * values["cache_read_tokens"] / tokens, 1) if tokens else 0.0


class _Day:
    def __init__(self) -> None:
        self.offset = 0
        self.signature = (0, 0, 0)
        self.totals = _Totals()
        self.boundary = b""

    def refresh(self, path: Path) -> None:
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            signature = (info.st_ino, info.st_size, info.st_mtime_ns)
            if signature == self.signature:
                return
            # An in-place replacement may be longer and retain its inode.
            stream.seek(self.offset - len(self.boundary))
            intact = stream.read(len(self.boundary)) == self.boundary
            if not intact or info.st_ino != self.signature[0] or info.st_size <= self.signature[1]:
                self.offset = 0
                self.totals = _Totals()
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                row = _parse_event(line)
                if row is not None:
                    self.totals.add(row)
                self.offset += len(line)
            stream.seek(max(0, self.offset - 128))
            self.boundary = stream.read(min(128, self.offset))
            self.signature = signature


_days: dict[Path, _Day] = {}


def _daily_totals(window_days: int) -> Iterator[_Totals]:
    if REPORT_DIR is None:
        migrate_legacy_reports()
    active_dir = resolve_report_dir()
    today = datetime.date.today()
    first = _first_day(today, window_days)
    with _lock:
        paths = sorted(active_dir.glob("gate-????????.jsonl"))
        for stale in set(_days).difference(paths):
            del _days[stale]
        for path in paths:
            day_date = _log_date(path)
            if not day_date or not first <= day_date <= today or not _regular(path):
                continue
            day = _days.setdefault(path, _Day())
            try:
                day.refresh(path)
            except OSError:
                continue
            yield day.totals


def health_metrics() -> dict[str, Any]:
    """Only the aggregates used for status warnings."""
    metrics: Counter[str] = Counter()
    relay = 0
    for day in _daily_totals(RETENTION_DAYS):
        for label, data in day.models.items():
            metrics.update(data)
            relay += day.diagnoses[label]["miss_provider_relay"]
    return {"reference_telemetry": {
        "calls": metrics["calls"], **_output_metrics(metrics),
        "miss_reasons": {"miss_provider_relay": relay},
    }}


def summary(window_days: int = RETENTION_DAYS) -> dict[str, Any]:
    """Merge append-only daily totals within a local calendar window."""
    days = min(window_days, RETENTION_DAYS) if window_days > 0 else RETENTION_DAYS
    totals = _Totals()
    for day in _daily_totals(days):
        totals.merge(day)
    totals.review_counts["resolved"] += len(totals.resolution_ids - totals.revocations)
    for (task, _), delta in totals.legacy_updates.items():
        totals.legacy_resolutions[task] += delta
    totals.review_counts["resolved"] += sum(max(0, value) for value in totals.legacy_resolutions.values())
    strat_m = totals.mode_metrics.get("strategic", Counter())
    strat_cost = totals.mode_costs.get("strategic", Decimal(0))
    return {
        "days": days, "counters": dict(totals.events), "reference_telemetry": totals.telemetry(),
        "strategic": {
            **totals.review_counts,
            "tokens": {
                "input_tokens": strat_m["input_tokens"],
                "output_tokens": strat_m["output_tokens"],
                "reasoning_tokens": strat_m["reasoning_tokens"],
                "cache_read_tokens": strat_m["cache_read_tokens"],
                "cache_write_tokens": strat_m["cache_write_tokens"],
                "calls": strat_m["calls"],
                "cost_usd": str(strat_cost) if strat_m["priced"] else None,
                "priced_calls": strat_m["priced"],
            },
            "recent": list(reversed(totals.reviews)),
        },
        "last": totals.recent[-1] if totals.recent else None,
        "recent": list(totals.recent)[-8:], "turns": totals.turns(),
    }
