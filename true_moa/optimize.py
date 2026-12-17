"""Pure-Python optimization engines for True MoA (stdlib only, zero Hermes imports).

Contains bounded, thread-safe trackers for per-reference prefix-cache diagnosis,
event-driven adaptive fan-out, chunked prefix-preserving context trimming,
concise static system prompting, empty/refusal output detection, and sticky
secondary failover pins.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import threading
import time
from collections import OrderedDict, deque
from contextvars import ContextVar
from typing import Any

CONCISE_ADVISORY_MARKER = "[True MoA Concise Advisory Mode]"
CONCISE_ADVISORY_ADDENDUM = (
    f"\n\n{CONCISE_ADVISORY_MARKER}\n"
    "Be concise and high-signal. Skip preamble, restating the prompt, or meta disclaimers. "
    "Structure your advice under three brief headings:\n"
    "1. Core diagnosis\n"
    "2. Concrete next steps / tool strategy\n"
    "3. Key risks or blind spots"
)

_EMPTY_OR_REFUSAL_MAX_CHARS = 220
_REFUSAL_PATTERNS = (
    re.compile(r"\bi\s+(?:cannot|can't|do\s+not|don't|am\s+unable\s+to)\s+(?:access|read|open|view|browse|run|execute|inspect|check)\b", re.IGNORECASE),
    re.compile(r"\bunable\s+to\s+(?:access|read|open|view|run|execute|inspect)\b", re.IGNORECASE),
    re.compile(r"\bi\s+don'?t\s+have\s+(?:access|tools|the\s+ability)\s+to\b", re.IGNORECASE),
    re.compile(r"\b(?:tôi|mình|tớ|em)?\s*không\s+(?:thể|có quyền|có khả năng)\s+(?:truy cập|đọc|mở|xem|kiểm tra|chạy|thực thi)\b", re.IGNORECASE),
    re.compile(r"\bas\s+an\s+ai(?:\s+(?:language\s+)?model)?\b", re.IGNORECASE),
)
_REFUSAL_CLAUSE = re.compile(r"(?<=[.!?;])\s+|\n+|\s*(?:,\s*)?\b(?:but|however|instead|nhưng|tuy nhiên)\b\s*[:,]?\s+", re.I)
_ADVICE = re.compile(r"\b(?:try|you (?:can|should)|hãy|thử|nên)\s+\S|[,—:]\s*(?:run|use|check|chạy|dùng|kiểm tra)\s+\S", re.I)
_COURTESY = re.compile(r"(?:sorry|i(?:'m| am) sorry|xin lỗi|tôi xin lỗi|mình xin lỗi)[.!…]*", re.I)

_TOOL_ERROR_SIGNAL_RE = re.compile(
    r"(?:"
    r"(?:exited?\s+with\s+code|exit[_\s]?code\s*[:=]|returncode\s*[:=])\s*[1-9]\d*"
    r"|traceback\s+\(most\s+recent\s+call\s+last\)"
    r"|(?:^|\n)\s*(?:E\s+)?(?:AssertionError|SyntaxError|TypeError|ValueError|ImportError|ModuleNotFoundError|KeyError|AttributeError|FileNotFoundError|RuntimeError|ReferenceError)\b(?::|\s*\()"
    r"|(?:^|\n)\s*(?:fatal:|command\s+failed\b|permission\s+denied\b|connection\s+timed\s+out\b|FAILED(?:\s+\(|\s+\S|\b))"
    r"|\b[1-9]\d*\s+failed\b"
    r"|(?:^|\n)\s*(?:error:|access is denied\b|không tìm thấy tệp|lỗi:|bị từ chối truy cập)"
    r"|\bhttp(?:\s+status|\s+error|\s+code)?\s*[45]\d\d\b"
    r"|\berror\s+code:\s*(?:429|500|502|503|504)\b"
    r"|\btimed\s+out\b"
    r")",
    re.IGNORECASE,
)


def _canonical_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type", "text") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, dict):
                cleaned = {k: v for k, v in item.items() if k != "cache_control"}
                parts.append(json.dumps(cleaned, sort_keys=True, ensure_ascii=False, default=str))
            else:
                parts.append(str(item))
        return "\u0001".join(parts)
    try:
        return json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        return str(content)


def _message_digest_pair(msg: dict[str, Any]) -> tuple[str, int]:
    role = str(msg.get("role") or "")
    text = _canonical_content_text(msg.get("content"))
    digest = hashlib.sha256(f"{role}\u0000{text}".encode("utf-8", "replace")).hexdigest()
    return digest, len(text)


def message_signatures(messages: list[dict[str, Any]]) -> tuple[tuple[str, int], ...]:
    return tuple(_message_digest_pair(m) for m in messages if isinstance(m, dict))


def _hash_signatures(signatures: tuple[tuple[str, int], ...]) -> str:
    h = hashlib.sha256()
    for digest, _ in signatures:
        h.update(digest.encode("ascii"))
        h.update(b"\x00")
    return h.hexdigest()


def hash_messages(messages: list[dict[str, Any]]) -> str:
    return _hash_signatures(message_signatures(messages))


class PrefixTracker:
    """Privacy-safe per-reference prefix-hash tracker and cache-miss diagnostician."""

    def __init__(self, max_entries: int = 128) -> None:
        self._max_entries = max(8, int(max_entries))
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, int], tuple[tuple[tuple[str, int], ...], float, str]] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def observe(
        self,
        *,
        preset: str,
        label: str,
        model_key: str,
        messages: list[dict[str, Any]],
        usage: dict[str, int],
        latency_ms: int,
        slot_index: int = 0,
        scope_key: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.monotonic() if now is None else float(now)
        sigs = message_signatures(messages)
        key = (str(scope_key or preset or ""), int(slot_index))
        norm_model = str(model_key or label or "")

        input_tokens = max(0, int(usage.get("input_tokens") or 0))
        cache_read_tokens = max(0, int(usage.get("cache_read_tokens") or 0))
        cache_write_tokens = max(0, int(usage.get("cache_write_tokens") or 0))
        prompt_tokens = input_tokens + cache_read_tokens + cache_write_tokens
        cache_hit_pct = round(100.0 * cache_read_tokens / prompt_tokens, 1) if prompt_tokens > 0 else 0.0

        with self._lock:
            prev = self._entries.pop(key, None)
            self._entries[key] = (sigs, ts, norm_model)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

        if prev is None:
            prefix_match_pct = 0.0
            gap_s = 0.0
            diagnosis = "hit" if cache_hit_pct >= 50.0 else "first_call"
        else:
            prev_sigs, prev_ts, prev_model = prev
            gap_s = round(max(0.0, ts - prev_ts), 1)
            total_prev_chars = sum(length for _h, length in prev_sigs)
            if total_prev_chars == 0:
                prefix_match_pct = 100.0 if sigs == prev_sigs else 0.0
            else:
                matched_chars = 0
                for p_item, c_item in zip(prev_sigs, sigs, strict=False):
                    if p_item != c_item:
                        break
                    matched_chars += p_item[1]
                prefix_match_pct = round(100.0 * matched_chars / total_prev_chars, 1)

            if cache_hit_pct >= 50.0:
                diagnosis = "hit"
            elif 10.0 <= cache_hit_pct < 50.0:
                diagnosis = "partial_hit"
            elif prompt_tokens < 1024:
                diagnosis = "too_short"
            elif prev_model != norm_model:
                diagnosis = "miss_model_switched"
            elif prefix_match_pct < 50.0:
                diagnosis = "miss_prefix_shifted"
            elif prefix_match_pct >= 80.0 and gap_s >= 300.0:
                diagnosis = "miss_ttl_expired"
            elif prefix_match_pct >= 80.0 and gap_s < 300.0:
                diagnosis = "miss_provider_relay"
            else:
                diagnosis = "miss_other"

        return {
            "preset": str(preset or ""),
            "slot_index": key[1],
            "label": str(label or ""),
            "model_key": norm_model,
            "prompt_tokens": prompt_tokens,
            "input_tokens": input_tokens if "input_tokens" in usage else None,
            "cache_read_tokens": cache_read_tokens,
            "cache_write_tokens": cache_write_tokens,
            "output_tokens": usage.get("output_tokens"),
            "reasoning_tokens": usage.get("reasoning_tokens"),
            "cache_hit_pct": cache_hit_pct,
            "prefix_match_pct": prefix_match_pct,
            "gap_s": gap_s,
            "latency_ms": max(0, int(latency_ms)),
            "diagnosis": diagnosis,
        }


def _extract_tool_result_segments(messages: list[dict[str, Any]]) -> list[str]:
    segments: list[str] = []
    marker = "[tool result:"
    call_marker = "\n[called tool:"
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        text = _canonical_content_text(msg.get("content"))
        if role == "tool" and text:
            segments.append(text)
            continue
        pos = 0
        while True:
            idx = text.find(marker, pos)
            if idx < 0:
                break
            body_start = idx + len(marker)
            next_tool = text.find(marker, body_start)
            next_call = text.find(call_marker, body_start)
            stops = [s for s in (next_tool, next_call) if s >= 0]
            end = min(stops) if stops else len(text)
            segments.append(text[body_start:end])
            pos = end
    return segments


BUILD_CHECKS = ("tests", "ci")
CHECK_FIELDS = (*BUILD_CHECKS, "artifact_verified")
PENDING = {"queued", "pending", "running", "waiting", "in_progress", "in progress", "in-progress", "started", "scheduled"}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_SUBSHELLS = frozenset({"bash", "sh", "zsh", "dash", "pwsh", "powershell"})
_BENIGN_EXIT_COMMANDS = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "ack", "diff", "colordiff", "test", "["})
_READONLY_SHELL_COMMANDS = frozenset({
    "ls", "dir", "cat", "head", "tail", "stat", "file", "which", "where", "pwd",
    "rg", "grep", "egrep", "fgrep", "diff", "colordiff", "test", "[", "wc", "find", "fd",
})
_READONLY_GIT_SUBCOMMANDS = frozenset({"status", "log", "show", "diff", "diff-index", "diff-files", "rev-parse"})
_BENIGN_GIT_SUBCOMMANDS = frozenset({"diff", "diff-index", "diff-files"})
_GIT_VALUE_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env", "--super-prefix"})
_FIND_MUTATING_FLAGS = frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"})
_FD_MUTATING_FLAGS = frozenset({"-x", "--exec", "-X", "--exec-batch"})
_BENIGN_CONFLICT_RE = re.compile(r"\b(contradict\w*|mismatch|unexpected result|mâu thuẫn|không khớp|sai lệch)\b", re.I)


def executable_name(token: str) -> str:
    base = re.split(r"[/\\]", token)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        base = base.removesuffix(suffix)
    return base


def has_unquoted_redirection(command_line: str) -> bool:
    in_single = False
    in_double = False
    i = 0
    n = len(command_line)
    while i < n:
        ch = command_line[i]
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single:
            if ch == "`" or (ch == "$" and i + 1 < n and command_line[i + 1] == "("):
                return True
            if not in_double and ch in (">", "<") and (ch == ">" or (i + 1 < n and command_line[i + 1] == "(")):
                return True
        i += 1
    return False


def _skip_flag_value(tokens: list[str], idx: int, value_flags: frozenset[str]) -> int:
    tok = tokens[idx]
    flag, sep, _ = tok.partition("=")
    if not sep and flag in value_flags and idx + 1 < len(tokens):
        return idx + 2
    return idx + 1


def strip_shell_wrappers(tokens: list[str]) -> list[str]:
    cur = list(tokens)
    for _ in range(16):
        if not cur:
            return []
        if _ENV_ASSIGN_RE.match(cur[0]):
            cur = cur[1:]
            continue
        exe = executable_name(cur[0])
        if exe == "env":
            idx = 1
            split_extra: list[str] = []
            while idx < len(cur):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if _ENV_ASSIGN_RE.match(tok):
                    idx += 1
                    continue
                if tok in ("-S", "--split-string") and idx + 1 < len(cur):
                    try:
                        split_extra = shlex.split(cur[idx + 1], posix=True)
                    except ValueError:
                        split_extra = []
                    idx += 2
                    break
                if tok.startswith("--split-string="):
                    try:
                        split_extra = shlex.split(tok.partition("=")[2], posix=True)
                    except ValueError:
                        split_extra = []
                    idx += 1
                    break
                if tok.startswith("-"):
                    idx = _skip_flag_value(cur, idx, frozenset({"-u", "--unset", "-C", "--chdir"}))
                    continue
                break
            cur = [*split_extra, *cur[idx:]]
            continue
        if exe == "command":
            idx = 1
            inspect_only = False
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in ("-v", "-V"):
                    inspect_only = True
                idx += 1
            if inspect_only:
                return cur
            cur = cur[idx:]
            continue
        if exe in ("time", "nohup"):
            idx = 1
            vflags = frozenset({"-f", "--format", "-o", "--output"}) if exe == "time" else frozenset()
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, vflags)
            cur = cur[idx:]
            continue
        if exe == "nice":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-n", "--adjustment"}))
            cur = cur[idx:]
            continue
        if exe == "timeout":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-k", "--kill-after", "-s", "--signal"}))
            if idx < len(cur):
                idx += 1
            cur = cur[idx:]
            continue
        if exe == "stdbuf":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}))
            cur = cur[idx:]
            continue
        if exe == "exec":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-a"}))
            cur = cur[idx:]
            continue
        if exe in ("python", "python3", "py") or re.fullmatch(r"python3(?:\.\d+)?", exe):
            idx = 1
            stripped_m = False
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "-m" and idx + 1 < len(cur):
                    cur = cur[idx + 1:]
                    stripped_m = True
                    break
                if tok in ("-c", "--"):
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-X", "-W"}))
            if stripped_m:
                continue
            break
        if exe == "uv":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"--project", "--directory", "-C", "--python", "-p", "--config-file", "--cache-dir"}))
            if idx < len(cur) and cur[idx] == "run":
                idx += 1
                while idx < len(cur) and cur[idx].startswith("-"):
                    if cur[idx] == "--":
                        idx += 1
                        break
                    idx = _skip_flag_value(cur, idx, frozenset({"--project", "--directory", "-C", "--with", "--with-editable", "--python", "-p", "--extra", "--group"}))
                cur = cur[idx:]
                continue
            break
        if exe in ("poetry", "pipenv"):
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-C", "--directory"}))
            if idx < len(cur) and cur[idx] == "run":
                idx += 1
                if idx < len(cur) and cur[idx] == "--":
                    idx += 1
                cur = cur[idx:]
                continue
            break
        if exe in ("npx", "bunx"):
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-p", "--package"}))
            cur = cur[idx:]
            continue
        if exe == "pnpm":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"-C", "--dir", "--filter", "-F"}))
            if idx < len(cur) and cur[idx] in ("dlx", "exec"):
                idx += 1
                while idx < len(cur) and cur[idx].startswith("-"):
                    if cur[idx] == "--":
                        idx += 1
                        break
                    idx = _skip_flag_value(cur, idx, frozenset({"--package"}))
                cur = cur[idx:]
                continue
            break
        if exe == "yarn":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                if cur[idx] == "--":
                    idx += 1
                    break
                idx = _skip_flag_value(cur, idx, frozenset({"--cwd"}))
            if idx < len(cur) and cur[idx] == "dlx":
                idx += 1
                while idx < len(cur) and cur[idx].startswith("-"):
                    if cur[idx] == "--":
                        idx += 1
                        break
                    idx = _skip_flag_value(cur, idx, frozenset({"-p", "--package"}))
                cur = cur[idx:]
                continue
            break
        break
    return cur


def _extract_subshell_inner(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    exe = executable_name(tokens[0])
    if exe not in _SUBSHELLS:
        return None
    is_ps = exe in ("pwsh", "powershell")
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        low = tok.lower()
        if is_ps:
            if low in ("-c", "-command", "--command"):
                if idx + 1 < len(tokens):
                    return " ".join(tokens[idx + 1:])
                return None
            if low.startswith("-command:"):
                return tok.partition(":")[2]
            if low in ("-noprofile", "-nop", "-noninteractive", "-noni", "-nologo", "-nol"):
                idx += 1
                continue
            if low in ("-executionpolicy", "-ep") and idx + 1 < len(tokens):
                idx += 2
                continue
            return None
        if tok == "--":
            return None
        if tok == "--command" or re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", tok):
            return tokens[idx + 1] if idx + 1 < len(tokens) else None
        if tok.startswith("-"):
            idx += 1
            continue
        return None
    return None


def parse_shell_segments(command_line: str, _depth: int = 0) -> tuple[list[list[str]], bool, bool]:
    """Split a cooperative shell command into unwrapped segments, propagating compound and parse-error flags."""
    if not isinstance(command_line, str) or not command_line.strip():
        return [], False, False
    lexer = shlex.shlex(command_line.replace("\n", " ; "), posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    raw_segments: list[list[str]] = [[]]
    had_operator = False
    try:
        for item in lexer:
            if item and not item.strip(";&|"):
                had_operator = True
                raw_segments.append([])
            else:
                raw_segments[-1].append(item)
    except ValueError:
        return [], True, True
    non_empty = [seg for seg in raw_segments if seg]
    compound = len(non_empty) > 1 or had_operator
    unwrapped: list[list[str]] = []
    parse_error = False
    for seg in non_empty:
        stripped = strip_shell_wrappers(seg)
        if not stripped:
            continue
        inner = _extract_subshell_inner(stripped) if _depth < 3 else None
        if inner is not None:
            sub_segs, sub_compound, sub_err = parse_shell_segments(inner, _depth + 1)
            compound = compound or sub_compound or len(sub_segs) > 1
            parse_error = parse_error or sub_err
            unwrapped.extend(sub_segs)
        else:
            unwrapped.append(stripped)
    return unwrapped, compound, parse_error


def _git_subcommand(tokens: list[str]) -> tuple[str, list[str]]:
    idx = 1
    while idx < len(tokens) and tokens[idx].startswith("-"):
        if tokens[idx] == "--":
            idx += 1
            break
        idx = _skip_flag_value(tokens, idx, _GIT_VALUE_FLAGS)
    if idx >= len(tokens):
        return "", []
    return tokens[idx].lower(), tokens[idx + 1:]


def is_readonly_shell_command(command_line: str) -> bool:
    if not isinstance(command_line, str) or not command_line.strip() or has_unquoted_redirection(command_line):
        return False
    segments, compound, parse_error = parse_shell_segments(command_line)
    if parse_error or compound or len(segments) != 1 or not segments[0]:
        return False
    tokens = segments[0]
    if any(tok == "--in-place" or tok.startswith("--in-place=") for tok in tokens[1:]):
        return False
    exe = executable_name(tokens[0])
    if exe == "git":
        sub, rest = _git_subcommand(tokens)
        if sub not in _READONLY_GIT_SUBCOMMANDS:
            return False
        return not any(tok == "--output" or tok.startswith("--output=") for tok in rest)
    if exe not in _READONLY_SHELL_COMMANDS:
        return False
    if exe == "find" and any(tok in _FIND_MUTATING_FLAGS for tok in tokens[1:]):
        return False
    if exe == "fd" and any(tok in _FD_MUTATING_FLAGS for tok in tokens[1:]):
        return False
    return True


def _parse_int_code(value: Any) -> int | None:
    if type(value) is int and -(2**31) <= value < 2**32:
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,9}", value.strip()):
        return int(value.strip())
    return None


def is_benign_exit(data: dict[str, Any], *, tool_name: str = "", command: str = "") -> bool:
    """True only for known single-command no-match/diff exit 1 with zero error or check-failure signals."""
    if not isinstance(data, dict) or not isinstance(command, str) or not command.strip():
        return False
    if has_unquoted_redirection(command):
        return False
    codes = [_parse_int_code(data[k]) for k in ("exit_code", "returncode") if k in data]
    if not codes or any(c != 1 for c in codes):
        return False
    if data.get("error") or data.get("success") is False or data.get("ok") is False:
        return False
    if any(str(data.get(k, "")).strip().lower() in ("failed", "failure", "error", "cancelled", "timeout")
           for k in ("status", "state", "conclusion")):
        return False
    ve = data.get("verification_evidence")
    if isinstance(ve, dict) and str(ve.get("status") or "").strip().lower() == "failed":
        return False
    if any(negative_check(data.get(k)) for k in CHECK_FIELDS):
        return False
    for key in ("stderr", "output", "stdout", "log", "logs", "message"):
        val = data.get(key)
        if not val:
            continue
        if isinstance(val, dict):
            if any(negative_check(val.get(k)) for k in CHECK_FIELDS) or val.get("error") or val.get("success") is False:
                return False
        text = _canonical_content_text(val)
        if _TOOL_ERROR_SIGNAL_RE.search(text) or _BENIGN_CONFLICT_RE.search(text):
            return False
    segments, compound, parse_error = parse_shell_segments(command)
    if parse_error or compound or len(segments) != 1 or not segments[0]:
        return False
    tokens = segments[0]
    exe = executable_name(tokens[0])
    if exe in _BENIGN_EXIT_COMMANDS:
        return True
    if exe == "git":
        sub, rest = _git_subcommand(tokens)
        return sub in _BENIGN_GIT_SUBCOMMANDS and not any(tok == "--output" or tok.startswith("--output=") for tok in rest)
    return False


def negative_check(value: Any) -> bool:
    return value is False or (isinstance(value, str) and value.strip().lower() in ("false", "failed", "failure", "error"))


def pending_result(result: dict[str, Any]) -> bool:
    return any(str(result.get(key, "")).strip().lower() in PENDING for key in ("status", "state", "conclusion"))


def tool_failure(segment: str, depth: int = 0, *, tool_name: str = "", command: str = "") -> bool:
    text = segment.strip()
    if text.startswith("{"):
        # Hermes wraps a structured tool result in a trailing bracket when folding it into an assistant message.
        try:
            result, end = json.JSONDecoder().raw_decode(text)
        except (ValueError, RecursionError):
            result, end = None, 0
        if isinstance(result, dict) and text[end:].strip() in ("", "]"):
            if depth == 0 and is_benign_exit(result, tool_name=tool_name, command=command):
                return False
            if result.get("error") or result.get("success") is False or result.get("ok") is False:
                return True
            if any(str(result.get(k, "")).strip().lower() in ("failed", "failure", "error", "cancelled", "timeout", "timed_out")
                   for k in ("status", "state", "conclusion")):
                return True
            ve = result.get("verification_evidence")
            if isinstance(ve, dict) and str(ve.get("status") or "").strip().lower() in ("failed", "failure", "error"):
                return True
            if not pending_result(result) and any(negative_check(result.get(key)) for key in CHECK_FIELDS):
                return True
            for key in ("exit_code", "returncode"):
                value = result.get(key)
                if type(value) is int and value != 0:
                    return True
                if isinstance(value, str) and re.fullmatch(r"[+-]?0*[1-9][0-9]*", value.strip()):
                    return True
            if depth >= 8:
                return False
            return any(tool_failure(_canonical_content_text(result[key]), depth + 1)
                       for key in ("output", "stdout", "stderr", "log", "logs") if result.get(key))
    return bool(_TOOL_ERROR_SIGNAL_RE.search(text))


def _extract_call_commands(messages: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    commands: dict[str, tuple[str, str]] = {}
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        calls = msg.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id")
            if not isinstance(call_id, str) or not call_id:
                continue
            fn_val = call.get("function")
            func: dict[str, Any] = fn_val if isinstance(fn_val, dict) else call
            name = str(func.get("name") or call.get("name") or "")
            raw_args = func.get("arguments") if "arguments" in func else call.get("args", call.get("input"))
            parsed: dict[str, Any] = {}
            if isinstance(raw_args, dict):
                parsed = raw_args
            elif isinstance(raw_args, str):
                try:
                    loaded = json.loads(raw_args)
                    if isinstance(loaded, dict):
                        parsed = loaded
                except (ValueError, RecursionError):
                    pass
            cmd = str(parsed.get("command") or parsed.get("cmd") or "")
            commands[call_id] = (name, cmd)
    return commands


def _tool_errors(messages: list[dict[str, Any]]) -> tuple[tuple[int, bytes], ...]:
    call_cmds = _extract_call_commands(messages)
    marker = "[tool result:"
    call_marker = "\n[called tool:"
    items: list[tuple[str, str, str]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        text = _canonical_content_text(msg.get("content"))
        if role == "tool" and text:
            call_id = msg.get("tool_call_id")
            tname, cmd = call_cmds.get(call_id, (str(msg.get("name") or ""), "")) if isinstance(call_id, str) else (str(msg.get("name") or ""), "")
            items.append((text, tname, cmd))
            continue
        pos = 0
        while True:
            idx = text.find(marker, pos)
            if idx < 0:
                break
            body_start = idx + len(marker)
            next_tool = text.find(marker, body_start)
            next_call = text.find(call_marker, body_start)
            stops = [s for s in (next_tool, next_call) if s >= 0]
            end = min(stops) if stops else len(text)
            items.append((text[body_start:end], "", ""))
            pos = end
    return tuple(
        (index, hashlib.sha256(segment.strip().encode("utf-8", "replace")).digest())
        for index, (segment, tname, cmd) in enumerate(items)
        if tool_failure(segment, tool_name=tname, command=cmd)
    )


def has_tool_error_signal(messages: list[dict[str, Any]]) -> bool:
    return bool(_tool_errors(messages))


_ToolState = dict[int, tuple[str, tuple[tuple[int, bytes], ...]]]
source_errors: ContextVar[tuple[tuple[int, bytes], ...] | None] = ContextVar("source_errors", default=None)


def current_tool_errors(messages: list[dict[str, Any]]) -> tuple[tuple[int, bytes], ...]:
    last_user = next((i for i in reversed(range(len(messages))) if messages[i].get("role") == "user"), -1)
    return _tool_errors(messages[last_user + 1:])


class _AdaptiveState:
    __slots__ = (
        "full_sig",
        "last_refresh_ts",
        "last_seen_full_sig",
        "last_seen_slots_sig",
        "msg_count",
        "slots_sig",
        "steps_since_refresh",
        "tools",
        "total_chars",
        "turn_sig",
    )

    def __init__(
        self,
        *,
        turn_sig: str,
        full_sig: str,
        slots_sig: tuple[str, ...],
        msg_count: int,
        total_chars: int,
        tools: _ToolState,
        last_refresh_ts: float,
        steps_since_refresh: int = 0,
    ) -> None:
        self.turn_sig = turn_sig
        self.full_sig = full_sig
        self.slots_sig = slots_sig
        self.last_seen_full_sig = full_sig
        self.last_seen_slots_sig = slots_sig
        self.msg_count = msg_count
        self.total_chars = total_chars
        self.tools = tools
        self.last_refresh_ts = last_refresh_ts
        self.steps_since_refresh = steps_since_refresh


class AdaptiveFanoutTracker:
    """Decide per-iteration whether to refresh advisors or reuse cached turn guidance."""

    def __init__(self, max_facades: int = 64) -> None:
        self._max_facades = max(8, int(max_facades))
        self._lock = threading.Lock()
        self._states: OrderedDict[int, _AdaptiveState] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._states.clear()

    def forget(self, facade_id: int) -> None:
        """Drop cached adaptive state for *facade_id* without clearing sibling facades."""
        with self._lock:
            self._states.pop(facade_id, None)

    def evaluate(
        self,
        *,
        facade_id: int,
        ref_messages: list[dict[str, Any]],
        slots_sig: tuple[str, ...],
        advisory_instruction: str,
        has_cached_outputs: bool,
        max_interval: int,
        keepalive_s: int,
        delta_chars_threshold: int = 16000,
        now: float | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        ts = time.monotonic() if now is None else float(now)
        body_msgs = ref_messages
        if (
            advisory_instruction
            and ref_messages
            and isinstance(ref_messages[-1], dict)
            and ref_messages[-1].get("role") == "user"
            and ref_messages[-1].get("content") == advisory_instruction
        ):
            body_msgs = ref_messages[:-1]

        last_user = next(
            (
                idx
                for idx in range(len(body_msgs) - 1, -1, -1)
                if isinstance(body_msgs[idx], dict)
                and body_msgs[idx].get("role") == "user"
                and body_msgs[idx].get("content") != advisory_instruction
            ),
            None,
        )
        signatures = message_signatures(ref_messages)
        sigs = signatures if body_msgs is ref_messages else signatures[:-1]
        turn_end = last_user + 1 if last_user is not None else len(sigs)
        full_sig = _hash_signatures(signatures)
        turn_sig = full_sig if turn_end == len(signatures) else _hash_signatures(sigs[:turn_end])
        msg_count = len(body_msgs)
        total_chars = sum(length for _h, length in sigs)
        # A folded tool block may be replaced, not just extended. Keep fingerprints, never raw results.
        with self._lock:
            prior = self._states.get(facade_id)
            previous_tools = prior.tools if prior and prior.turn_sig == turn_sig else {}
        tools: _ToolState = {}
        original = source_errors.get()
        if original is not None:
            # The preview can be identical for different errors in the omitted middle.
            if original:
                full_sig = hashlib.sha256((full_sig + repr(original)).encode("ascii")).hexdigest()
            tools[0] = full_sig, original
        else:
            for index in range(turn_end, len(sigs)):
                digest = sigs[index][0]
                previous_digest, prior_errors = previous_tools.get(index, ("", ()))
                errors = prior_errors if digest == previous_digest else _tool_errors([body_msgs[index]])
                tools[index] = digest, errors
        new_error = any(
            errors and set(errors).difference(previous_tools.get(index, ("", ()))[1])
            for index, (_, errors) in tools.items()
        )
        snapshot: dict[str, Any] = {
            "turn_sig": turn_sig,
            "full_sig": full_sig,
            "slots_sig": tuple(slots_sig),
            "msg_count": msg_count,
            "total_chars": total_chars,
            "tools": tools,
            "ts": ts,
        }

        with self._lock:
            prev = self._states.get(facade_id)
            if not has_cached_outputs or prev is None:
                return "refresh", "no_cache", snapshot
            self._states.move_to_end(facade_id)

            if (
                (full_sig == prev.last_seen_full_sig and snapshot["slots_sig"] == prev.last_seen_slots_sig)
                or (full_sig == prev.full_sig and snapshot["slots_sig"] == prev.slots_sig)
            ):
                return "reuse", "identical_retry", snapshot
            if turn_sig != prev.turn_sig:
                return "refresh", "new_turn", snapshot
            if snapshot["slots_sig"] != prev.slots_sig:
                return "refresh", "slots_changed", snapshot
            if msg_count < prev.msg_count:
                return "refresh", "context_shrunk", snapshot

            if new_error:
                return "refresh", "tool_error", snapshot

            if total_chars - prev.total_chars >= max(1000, int(delta_chars_threshold)):
                return "refresh", "large_delta", snapshot
            if keepalive_s > 0 and (ts - prev.last_refresh_ts) >= float(keepalive_s):
                return "refresh", "ttl_keepalive", snapshot

            next_step = prev.steps_since_refresh + 1
            if next_step >= max(2, int(max_interval)):
                return "refresh", "max_interval", snapshot

            prev.last_seen_full_sig = full_sig
            prev.last_seen_slots_sig = snapshot["slots_sig"]
            prev.steps_since_refresh = next_step
            return "reuse", "mechanical_step", snapshot

    def mark_refreshed(self, facade_id: int, snapshot: dict[str, Any]) -> None:
        state_obj = _AdaptiveState(
            turn_sig=str(snapshot["turn_sig"]),
            full_sig=str(snapshot["full_sig"]),
            slots_sig=tuple(snapshot["slots_sig"]),
            msg_count=int(snapshot["msg_count"]),
            total_chars=int(snapshot["total_chars"]),
            tools=snapshot["tools"],
            last_refresh_ts=float(snapshot["ts"]),
            steps_since_refresh=0,
        )
        with self._lock:
            self._states.pop(facade_id, None)
            self._states[facade_id] = state_obj
            while len(self._states) > self._max_facades:
                self._states.popitem(last=False)


class AdvisoryContextTooLarge(ValueError):
    """The current task would be lost before reaching the advisor."""


class ChunkedTrimTracker:
    """Drop overflowing history in chunks and pin the surviving boundary for prefix reuse."""

    def __init__(self, max_slots: int = 64, max_anchors_per_slot: int = 8) -> None:
        self._max_slots = max(8, int(max_slots))
        self._max_anchors = max(2, int(max_anchors_per_slot))
        self._lock = threading.Lock()
        self._pins: OrderedDict[tuple[str, str], deque[tuple[str, str]]] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._pins.clear()

    @staticmethod
    def _anchor_sig(messages: list[dict[str, Any]], idx: int) -> tuple[str, str]:
        first = _message_digest_pair(messages[idx])[0]
        second = _message_digest_pair(messages[idx + 1])[0] if idx + 1 < len(messages) else ""
        return first, second

    def trim(
        self,
        messages: list[dict[str, Any]],
        weights: list[int],
        budget: int,
        *,
        slot_key: tuple[str, str],
        target_ratio: float = 0.75,
        advisory_instruction: str = "",
    ) -> tuple[list[dict[str, Any]], int, bool]:
        if not messages or len(messages) != len(weights):
            return messages, 0, False
        total = sum(weights)
        if total <= budget:
            return messages, 0, False

        has_system = bool(messages) and messages[0].get("role") == "system"
        head_count = 1 if has_system else 0
        head_weight = sum(weights[:head_count])
        n = len(messages)

        def real_user(index: int) -> bool:
            msg = messages[index]
            return msg.get("role") == "user" and not (advisory_instruction and msg.get("content") == advisory_instruction)

        task_start = next((i for i in range(n - 1, head_count - 1, -1) if real_user(i)), None)
        if task_start is None or head_weight + sum(weights[task_start:]) > budget:
            raise AdvisoryContextTooLarge("true_moa_context_limit")

        with self._lock:
            slot_pins = list(self._pins.get(slot_key) or ())

        if slot_pins and n - head_count > 1:
            pin_set = set(slot_pins)
            running_tail = sum(weights[head_count:])
            for idx in range(head_count, min(task_start + 1, n - 1)):
                if idx > head_count:
                    running_tail -= weights[idx - 1]
                if (
                    real_user(idx)
                    and head_weight + running_tail <= budget
                    and self._anchor_sig(messages, idx) in pin_set
                ):
                    with self._lock:
                        if slot_key in self._pins:
                            self._pins.move_to_end(slot_key)
                    return messages[:head_count] + messages[idx:], idx - head_count, True

        target = max(1, min(budget, int(budget * target_ratio)))
        start = head_count
        running_total = total
        while start < task_start and (running_total > target or not real_user(start)):
            running_total -= weights[start]
            start += 1

        if start < n - 1:
            anchor = self._anchor_sig(messages, start)
            with self._lock:
                dq = self._pins.pop(slot_key, None)
                if dq is None:
                    dq = deque(maxlen=self._max_anchors)
                if anchor not in dq:
                    dq.append(anchor)
                self._pins[slot_key] = dq
                while len(self._pins) > self._max_slots:
                    self._pins.popitem(last=False)

        trimmed = messages[:head_count] + messages[start:]
        return trimmed, n - len(trimmed), False


def apply_concise_system_prompt(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a shallow copy with static concise instructions appended to system prompt once."""
    if not messages or not isinstance(messages[0], dict):
        return messages
    sys_msg = messages[0]
    if sys_msg.get("role") != "system":
        return messages
    content = sys_msg.get("content")
    if not isinstance(content, str) or CONCISE_ADVISORY_MARKER in content:
        return messages
    updated = dict(sys_msg)
    updated["content"] = content + CONCISE_ADVISORY_ADDENDUM
    return [updated, *messages[1:]]


def is_empty_or_refusal_response(text: Any) -> bool:
    """True for blank responses, empty sentinel, or short tool-access refusals lacking substance."""
    if text is None:
        return True
    if not isinstance(text, str):
        text = str(text)
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.lower() == "(empty response)":
        return True
    if len(stripped) > _EMPTY_OR_REFUSAL_MAX_CHARS:
        return False
    if "```" in stripped:
        return False
    # Filenames and command arguments can contain punctuation and action verbs.
    normalized = re.sub(r"`[^`\n]+`", "<quoted>", stripped.replace("\u2019", "'"))
    clauses = [part.strip() for part in _REFUSAL_CLAUSE.split(normalized)]
    statements = [part for part in clauses if part and not _COURTESY.fullmatch(part)]
    return bool(statements) and all(
        not _ADVICE.search(part) and any(pattern.search(part) for pattern in _REFUSAL_PATTERNS)
        for part in statements
    )


class StickyFallbackTracker:
    """Keep a healthy backup reference warm for a bounded TTL after primary failover."""

    def __init__(self, max_entries: int = 64) -> None:
        self._max_entries = max(8, int(max_entries))
        self._lock = threading.Lock()
        self._pins: OrderedDict[tuple[str, ...], tuple[dict[str, Any], float, tuple[Any, ...]]] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._pins.clear()

    def pin(
        self,
        primary_id: tuple[str, ...],
        backup_slot: dict[str, Any],
        *,
        ttl_s: float,
        policy: tuple[Any, ...] = (),
        now: float | None = None,
    ) -> None:
        if ttl_s <= 0:
            return
        ts = time.monotonic() if now is None else float(now)
        expiry = ts + float(ttl_s)
        with self._lock:
            self._pins.pop(primary_id, None)
            self._pins[primary_id] = (dict(backup_slot), expiry, policy)
            while len(self._pins) > self._max_entries:
                self._pins.popitem(last=False)

    def get(self, primary_id: tuple[str, ...], *, policy: tuple[Any, ...] = (), now: float | None = None) -> dict[str, Any] | None:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            entry = self._pins.get(primary_id)
            if entry is None:
                return None
            slot, expiry, saved_policy = entry
            if ts >= expiry or policy != saved_policy:
                self._pins.pop(primary_id, None)
                return None
            self._pins.move_to_end(primary_id)
            return dict(slot)

    def invalidate(self, primary_id: tuple[str, ...]) -> None:
        with self._lock:
            self._pins.pop(primary_id, None)

    def clear_scope(self, scope: tuple[str, str]) -> None:
        with self._lock:
            for key in list(self._pins):
                if key[:2] == scope:
                    del self._pins[key]

    def active_count(self, *, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            expired = [k for k, (_, expiry, _) in self._pins.items() if ts >= expiry]
            for k in expired:
                self._pins.pop(k, None)
            return len(self._pins)


PREFIX_TRACKER = PrefixTracker()
ADAPTIVE_TRACKER = AdaptiveFanoutTracker()
CHUNKED_TRIM_TRACKER = ChunkedTrimTracker()
STICKY_FALLBACK_TRACKER = StickyFallbackTracker()


def reset_trackers() -> None:
    """Reset all in-memory optimization trackers (called on uninstall and test teardown)."""
    PREFIX_TRACKER.clear()
    ADAPTIVE_TRACKER.clear()
    CHUNKED_TRIM_TRACKER.clear()
    STICKY_FALLBACK_TRACKER.clear()
