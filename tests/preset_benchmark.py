"""Export fixed bilingual questions or compare recorded responses without making model calls."""

from __future__ import annotations

import argparse
import io
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from true_moa import report

SUITE = "true-moa-v1"
TASKS: dict[str, tuple[str, Any]] = {
    "math-vi-1": ("Một kho có 240 hộp. Xuất 25% số hộp, sau đó nhập 18 hộp và chia đều cho 9 cửa hàng. Mỗi cửa hàng nhận bao nhiêu hộp?", 22),
    "math-en-1": ("A job starts at 23:47:30 and ends at 00:06:15 the next day. Give the elapsed time in seconds.", 1125),
    "math-vi-2": ("Ba người lần lượt hoàn thành 12, 18 và 30 hồ sơ trong 2, 3 và 10 giờ. Tổng số hồ sơ chia cho tổng giờ công là bao nhiêu?", 4),
    "math-en-2": ("A train has 96 seats. Exactly 3/8 are occupied. After 11 people leave and 27 board, how many seats are empty?", 44),
    "logic-vi-1": ("Xếp A, B, C, D vào bốn vị trí. C ngay sau A. B ở cuối. D đứng trước A. Trả về mảng tên theo thứ tự.", ["D", "A", "C", "B"]),
    "logic-en-1": ("Every blue box is sealed. Some sealed boxes are empty. Must any blue box be empty? Answer with a JSON boolean.", False),
    "logic-vi-2": ("Tìm số nguyên dương nhỏ nhất chia cho 5 dư 2, chia cho 7 dư 3 và lớn hơn 20.", 52),
    "logic-en-2": ("Select exactly two of A, B, C. A requires B. B and C cannot be together. Give the selected names in alphabetical order as an array.", ["A", "B"]),
    "data-vi-1": ("Đơn A có 3 món, B có 4 món, C có 2 món. B đã hủy. Trả về đối tượng có khóa don là số đơn còn lại và mon là tổng số món còn lại.", {"don": 2, "mon": 5}),
    "data-en-1": ("Rows (name, score): (Ada,8), (Bo,9), (Chen,8), (Bo,7). Keep the latest score per name, sort by descending score then ascending name. Return the names as an array.", ["Ada", "Chen", "Bo"]),
    "data-vi-2": ('Biên bản ghi “Hẹn gặp lúc 09:30 ở Huế. Chưa chốt ngày.” Trả về đối tượng với ba khóa gio, noi, ngay. Giữ nguyên cách viết và dùng null cho dữ kiện còn thiếu.', {"gio": "09:30", "noi": "Huế", "ngay": None}),
    "data-en-2": ("Given [7,2,7,4,2,5,4,6], remove every value that occurs more than once. Return the remaining array in original order.", [5, 6]),
    "code-vi-1": ("Python 3 thực thi a = [1, 2]; b = a[:]; a.append(3); b[0] = 9. Trả về [a, b].", [[1, 2, 3], [9, 2]]),
    "code-en-1": ("In Python 3, what is the result of [i*i for i in range(8) if i % 3 == 1]?", [1, 16, 49]),
    "code-vi-2": ("Một bộ nhớ đệm LRU trống chứa tối đa 2 khóa. Lần lượt truy cập A, B, A, C, B. Mỗi lần trượt sẽ thêm khóa. Trả về các khóa cuối cùng theo thứ tự từ cũ nhất đến mới nhất.", ["C", "B"]),
    "code-en-2": ("An initially empty FIFO queue receives enqueue(6), enqueue(3), dequeue(), enqueue(9), dequeue(), enqueue(4). Return the remaining queue from front to back.", [9, 4]),
}
TOOL_LOOP_TASKS: dict[str, tuple[str, Any]] = {
    "edit-en-1": (
        'A function clamp(x, lo, hi) currently returns max(lo, min(x, hi)), but fails when lo > hi by returning lo instead of raising ValueError. After adding "if lo > hi: raise ValueError(\'bounds\')" at the start, evaluate [clamp(5, 1, 10), clamp(-2, 1, 10), clamp(12, 1, 10)] and whether clamp(5, 10, 1) raises ValueError. Return {"values": [...], "raises": true|false}.',
        {"values": [5, 1, 10], "raises": True},
    ),
    "debug-en-1": (
        'Test run 1 fails with AssertionError in auth.py:42. Test run 2 after a retry fails with the same AssertionError in auth.py:42, while a wrapper script prints {"tests": true, "stderr": "1 failed in auth.py:42"}. Determine whether the suite passed, whether code changes are needed, and the failing filename. Return {"passed": true|false, "needs_fix": true|false, "failing_file": "..."}.',
        {"passed": False, "needs_fix": True, "failing_file": "auth.py"},
    ),
    "critique-en-1": (
        'A release plan proposes publishing commit aaaa1111 using test results from commit bbbb2222, and a post-release probe returns {"commit": "aaaa1111", "smoke": "passed", "stderr": "AssertionError: smoke failed"}. Return {"stale_target": true|false, "post_check_conflict": true|false, "publish_ready": true|false}.',
        {"stale_target": True, "post_check_conflict": True, "publish_ready": False},
    ),
}
SUITES: dict[str, dict[str, tuple[str, Any]]] = {SUITE: TASKS, "tool-loop-v1": TOOL_LOOP_TASKS}

USAGE_INT_FIELDS: tuple[str, ...] = (
    "input_tokens", "output_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens", "calls", "retries",
)
ROLE_METRIC_FIELDS: tuple[str, ...] = (*USAGE_INT_FIELDS, "prompt_tokens", "total_tokens")
USAGE_KEYS: frozenset[str] = frozenset((*USAGE_INT_FIELDS, "cost_usd", "cost_status"))
_VALID_COST_STATUSES: frozenset[str] = frozenset({"actual", "estimated", "included", "unknown"})


def _tasks_for(suite: str) -> dict[str, tuple[str, Any]]:
    if suite not in SUITES:
        raise ValueError(f"unknown suite: {suite}")
    return SUITES[suite]


def questions(suite: str = SUITE) -> Iterable[dict[str, str]]:
    tasks = _tasks_for(suite)
    for name, (prompt, _) in tasks.items():
        instruction = ("Chỉ trả về một giá trị JSON hợp lệ. Dùng số nguyên cho kết quả nguyên. Bỏ phần giải thích và Markdown."
                       if "-vi-" in name else "Return one valid JSON value only. Use integers for whole numbers. Omit explanations and Markdown.")
        yield {"suite": suite, "case": name, "prompt": f"{prompt} {instruction}"}


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def correct(answer: str, expected: Any) -> bool:
    try:
        value = json.loads(answer, object_pairs_hook=unique_object)
        actual = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (ValueError, RecursionError):
        return False
    return unicodedata.normalize("NFC", actual) == json.dumps(expected, sort_keys=True, ensure_ascii=False)


def _validate_role_usage(raw: Any, role: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{role} must be a JSON object")
    unknown = sorted(set(raw) - USAGE_KEYS)
    if unknown:
        raise ValueError(f"{role} contains unknown fields: {', '.join(unknown)}")
    for field in USAGE_INT_FIELDS:
        val = raw.get(field)
        if val is not None and (type(val) is not int or val < 0):
            raise ValueError(f"{role}.{field} must be a non-negative integer")
    reasoning = raw.get("reasoning_tokens")
    output = raw.get("output_tokens")
    if reasoning is not None and output is not None and reasoning > output:
        raise ValueError(f"{role}.reasoning_tokens cannot exceed output_tokens")
    retries = raw.get("retries")
    calls = raw.get("calls")
    if retries is not None and calls is not None and retries > calls:
        raise ValueError(f"{role}.retries cannot exceed calls")
    cost_status = raw.get("cost_status")
    if cost_status is not None and (not isinstance(cost_status, str) or cost_status not in _VALID_COST_STATUSES):
        raise ValueError(f"{role}.cost_status must be one of {sorted(_VALID_COST_STATUSES)}")
    cost_usd = raw.get("cost_usd")
    if cost_usd is not None:
        if isinstance(cost_usd, bool):
            raise ValueError(f"{role}.cost_usd must be a non-negative finite number")
        try:
            amount = Decimal(str(cost_usd))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"{role}.cost_usd must be a non-negative finite number") from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError(f"{role}.cost_usd must be a non-negative finite number")
        if cost_status == "included" and amount != 0:
            raise ValueError(f"{role}.cost_usd must be 0 when cost_status is included")
    return raw


def _case_metrics(usage: dict[str, Any] | None) -> dict[str, int | None]:
    metrics: dict[str, int | None] = {field: (usage.get(field) if isinstance(usage, dict) else None) for field in USAGE_INT_FIELDS}
    inp = metrics["input_tokens"]
    prompt = inp + (metrics["cache_read_tokens"] or 0) + (metrics["cache_write_tokens"] or 0) if inp is not None else None
    out = metrics["output_tokens"]
    metrics["prompt_tokens"] = prompt
    # reasoning_tokens is a subset of output_tokens and must never be added a second time.
    metrics["total_tokens"] = prompt + out if prompt is not None and out is not None else None
    return metrics


def _advisor_active(row: dict[str, Any]) -> bool:
    usage = row.get("advisor_usage")
    if isinstance(usage, dict):
        if (
            usage.get("calls") == 0
            and not any(usage.get(field) for field in USAGE_INT_FIELDS)
            and not report.known_price(usage.get("cost_status"), usage.get("cost_usd"))
        ):
            return False
        return True
    return bool(str(row.get("advisor") or "").strip())


def _cost_status(priced: int, total_cases: int) -> str:
    if priced == 0:
        return "unknown"
    return "complete" if priced == total_cases else "partial"


def _summarize_roles(rows: dict[str, dict[str, Any]], names: list[str]) -> dict[str, dict[str, Any]]:
    total_cases = len(names)
    sums: dict[str, dict[str, int]] = {role: dict.fromkeys(ROLE_METRIC_FIELDS, 0) for role in ("worker", "advisor", "total")}
    counts: dict[str, dict[str, int]] = {role: dict.fromkeys(ROLE_METRIC_FIELDS, 0) for role in ("worker", "advisor", "total")}
    priced: dict[str, int] = {"worker": 0, "advisor": 0, "total": 0}
    costs: dict[str, Decimal] = {"worker": Decimal(0), "advisor": Decimal(0), "total": Decimal(0)}
    for name in names:
        row = rows[name]
        worker_raw = row.get("worker_usage")
        advisor_raw = row.get("advisor_usage")
        worker_m = _case_metrics(worker_raw)
        advisor_m = _case_metrics(advisor_raw)
        advisor_active = _advisor_active(row)
        for field in ROLE_METRIC_FIELDS:
            w_val = worker_m[field]
            a_val = advisor_m[field]
            if w_val is not None:
                sums["worker"][field] += w_val
                counts["worker"][field] += 1
            if a_val is not None:
                sums["advisor"][field] += a_val
                counts["advisor"][field] += 1
            if w_val is not None and (not advisor_active or a_val is not None):
                sums["total"][field] += w_val + (a_val if advisor_active and a_val is not None else 0)
                counts["total"][field] += 1
        w_price = report.known_price(worker_raw.get("cost_status"), worker_raw.get("cost_usd")) if isinstance(worker_raw, dict) else {}
        a_price = report.known_price(advisor_raw.get("cost_status"), advisor_raw.get("cost_usd")) if isinstance(advisor_raw, dict) else {}
        if w_price:
            priced["worker"] += 1
            costs["worker"] += Decimal(w_price["cost_usd"])
        if a_price:
            priced["advisor"] += 1
            costs["advisor"] += Decimal(a_price["cost_usd"])
        if w_price and (not advisor_active or a_price):
            priced["total"] += 1
            costs["total"] += Decimal(w_price["cost_usd"]) + (Decimal(a_price["cost_usd"]) if advisor_active and a_price else Decimal(0))
    result: dict[str, dict[str, Any]] = {}
    for role in ("worker", "advisor", "total"):
        entry: dict[str, Any] = {field: (sums[role][field] if counts[role][field] > 0 else None) for field in ROLE_METRIC_FIELDS}
        entry.update({
            "priced": priced[role],
            "total_cases": total_cases,
            "cost_usd": str(costs[role]) if priced[role] > 0 else None,
            "cost_status": _cost_status(priced[role], total_cases),
        })
        result[role] = entry
    return result


def summarize(rows: dict[str, dict[str, Any]], suite: str = SUITE) -> dict[str, Any]:
    tasks = _tasks_for(suite)
    missing = sorted(tasks.keys() - rows.keys())
    if missing:
        raise ValueError("missing cases: " + ", ".join(missing))
    missed = []
    scores = Counter(dict.fromkeys((name.split("-")[0] for name in tasks), 0))
    latency: Counter[int] = Counter()
    prices: Counter[str] = Counter()
    cost = Decimal(0)
    for name, (_, expected) in tasks.items():
        row = rows[name]
        category = name.split("-")[0]
        if correct(row["answer"], expected):
            scores[category] += 1
        else:
            missed.append(name)
        if row.get("latency_ms") is not None:
            latency[row["latency_ms"]] += 1
        price = report.known_price(row.get("cost_status"), row.get("cost_usd"))
        if price:
            cost += Decimal(price["cost_usd"])
            prices[price["cost_status"]] += 1
    return {
        "correct": sum(scores.values()), "total": len(tasks), "accuracy_pct": 100 * sum(scores.values()) / len(tasks),
        "correct_by_category": dict(scores), "missed": missed,
        "p50_ms": report.percentile(latency, 50), "p95_ms": report.percentile(latency, 95), "timed": sum(latency.values()),
        "known_usd": str(cost) if prices else None, "priced": sum(prices.values()),
        "estimated": prices["estimated"], "included": prices["included"],
        "roles": _summarize_roles(rows, list(tasks.keys())),
    }


def compare(lines: Iterable[str], suite: str | None = None) -> list[dict[str, Any]]:
    active_suite: str | None = None
    if suite is not None:
        _tasks_for(suite)
        active_suite = suite
    groups: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line, object_pairs_hook=unique_object)
            if not isinstance(row, dict):
                raise ValueError("wrong or missing suite")
            row_suite = row.get("suite")
            if not isinstance(row_suite, str) or row_suite not in SUITES:
                raise ValueError("wrong or missing suite")
            if active_suite is None:
                active_suite = row_suite
            elif row_suite != active_suite:
                raise ValueError(f"mixed suites: expected {active_suite}, got {row_suite}")
            tasks = SUITES[active_suite]
            preset = row.get("preset")
            advisor = row.get("advisor", "")
            if not isinstance(preset, str) or not preset.strip() or not isinstance(advisor, str):
                raise ValueError("expected a preset name and optional advisor name")
            group = groups[preset.strip(), advisor.strip()]
            name = row.get("case")
            if not isinstance(name, str) or name not in tasks or name in group:
                raise ValueError("unknown or duplicate case")
            if not isinstance(row.get("answer"), str):
                raise ValueError("answer must be raw response text, or an empty string for a failed turn")
            latency = row.get("latency_ms")
            if latency is not None and (type(latency) is not int or latency < 0):
                raise ValueError("latency_ms must be a non-negative integer")
            _validate_role_usage(row.get("worker_usage"), "worker_usage")
            _validate_role_usage(row.get("advisor_usage"), "advisor_usage")
            group[name] = row
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"line {number}: {exc}") from exc
    if not groups or active_suite is None:
        raise ValueError("no results supplied")
    results = []
    for (preset, advisor), rows in sorted(groups.items()):
        try:
            metrics = summarize(rows, suite=active_suite)
        except ValueError as exc:
            raise ValueError(f"{preset} {advisor}: {exc}") from exc
        results.append({"suite": active_suite, "preset": preset, "advisor": advisor or None, **metrics})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--questions", action="store_true", help="Write the questions as UTF-8 JSON Lines")
    mode.add_argument("--score", metavar="FILE", help="Read UTF-8 JSON Lines from a file or - for stdin")
    parser.add_argument("--suite", choices=sorted(SUITES), default=None, help="Benchmark suite name (default: true-moa-v1 for --questions)")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.questions:
        for item in questions(args.suite or SUITE):
            print(json.dumps(item, ensure_ascii=False))
        return
    try:
        if args.score == "-":
            if isinstance(sys.stdin, io.TextIOWrapper):
                sys.stdin.reconfigure(encoding="utf-8-sig")
            results = compare(sys.stdin, suite=args.suite)
        else:
            with Path(args.score).open(encoding="utf-8-sig") as source:
                results = compare(source, suite=args.suite)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
