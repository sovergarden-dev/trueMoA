"""Export fixed bilingual questions or compare recorded responses without making model calls."""

from __future__ import annotations

import argparse
import io
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from decimal import Decimal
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


def questions() -> Iterable[dict[str, str]]:
    for name, (prompt, _) in TASKS.items():
        instruction = ("Chỉ trả về một giá trị JSON hợp lệ. Dùng số nguyên cho kết quả nguyên. Bỏ phần giải thích và Markdown."
                       if "-vi-" in name else "Return one valid JSON value only. Use integers for whole numbers. Omit explanations and Markdown.")
        yield {"suite": SUITE, "case": name, "prompt": f"{prompt} {instruction}"}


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


def summarize(rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    missing = sorted(TASKS.keys() - rows.keys())
    if missing:
        raise ValueError("missing cases: " + ", ".join(missing))
    missed = []
    scores = Counter(dict.fromkeys((name.split("-")[0] for name in TASKS), 0))
    latency: Counter[int] = Counter()
    prices: Counter[str] = Counter()
    cost = Decimal(0)
    for name, (_, expected) in TASKS.items():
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
        "correct": sum(scores.values()), "total": len(TASKS), "accuracy_pct": 100 * sum(scores.values()) / len(TASKS),
        "correct_by_category": dict(scores), "missed": missed,
        "p50_ms": report.percentile(latency, 50), "p95_ms": report.percentile(latency, 95), "timed": sum(latency.values()),
        "known_usd": str(cost) if prices else None, "priced": sum(prices.values()),
        "estimated": prices["estimated"], "included": prices["included"],
    }


def compare(lines: Iterable[str]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line, object_pairs_hook=unique_object)
            if not isinstance(row, dict) or row.get("suite") != SUITE:
                raise ValueError("wrong or missing suite")
            preset = row.get("preset")
            advisor = row.get("advisor", "")
            if not isinstance(preset, str) or not preset.strip() or not isinstance(advisor, str):
                raise ValueError("expected a preset name and optional advisor name")
            group = groups[preset.strip(), advisor.strip()]
            name = row.get("case")
            if not isinstance(name, str) or name not in TASKS or name in group:
                raise ValueError("unknown or duplicate case")
            if not isinstance(row.get("answer"), str):
                raise ValueError("answer must be raw response text, or an empty string for a failed turn")
            latency = row.get("latency_ms")
            if latency is not None and (type(latency) is not int or latency < 0):
                raise ValueError("latency_ms must be a non-negative integer")
            group[name] = row
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"line {number}: {exc}") from exc
    if not groups:
        raise ValueError("no results supplied")
    results = []
    for (preset, advisor), rows in sorted(groups.items()):
        try:
            metrics = summarize(rows)
        except ValueError as exc:
            raise ValueError(f"{preset} {advisor}: {exc}") from exc
        results.append({"suite": SUITE, "preset": preset, "advisor": advisor or None, **metrics})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--questions", action="store_true", help="Write the questions as UTF-8 JSON Lines")
    mode.add_argument("--score", metavar="FILE", help="Read UTF-8 JSON Lines from a file or - for stdin")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.questions:
        for item in questions():
            print(json.dumps(item, ensure_ascii=False))
        return
    try:
        if args.score == "-":
            if isinstance(sys.stdin, io.TextIOWrapper):
                sys.stdin.reconfigure(encoding="utf-8-sig")
            results = compare(sys.stdin)
        else:
            with Path(args.score).open(encoding="utf-8-sig") as source:
                results = compare(source)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
