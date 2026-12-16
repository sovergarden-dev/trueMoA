"""Recognized Hermes operations, matching check results and terminal receipts."""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass, field
from typing import Any

from . import optimize, review

Order = tuple[int, ...]

SHELL = {"terminal", "shell", "run_command", "exec_command"}
_TOOLS = {"publish_release", "create_release", "release_create", "deploy", "publish_package"}
_COMMANDS = {"gh": ["release", "create"], "twine": ["upload"],
             **{key: ["publish"] for key in ("npm", "pnpm", "yarn", "cargo", "uv")}}
_SEMVER_TAG = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_RELEASE_VERB_HINT = re.compile(r"\b(?:release\s+create|publish|upload|buildx\s+build|git\s+push|docker\s+push)\b", re.I)
_RISKY_DDL_RE = re.compile(
    r"\b(?:prisma\s+migrate\s+deploy|alembic\s+upgrade|manage\.py\s+migrate|drizzle-kit\s+push|"
    r"flyway\s+migrate|liquibase\s+update|drop\s+table|drop\s+database|truncate\s+table)\b",
    re.I,
)
_COMMIT = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", re.I)
_SHA256 = re.compile(r"(?:sha256:)?([a-f0-9]{64})", re.I)
_TARGET_FIELDS = ("commit", "sha", "target_commitish", "artifact_sha256", "digest")
_SCOPE = {"tag_name": "tag", "repository": "repo", "tag": "tag", "repo": "repo", "owner": "owner",
          "environment": "environment", "version": "version", "artifact": "artifact", "name": "name"}
_VALUE_FLAGS = {
    "gh": frozenset({"--title", "-t", "--notes", "-n", "--notes-file", "-F", "--hostname", "--discussion-category", "--notes-start-tag"}),
    "docker": frozenset({"--context", "-c", "--config", "-H", "--host", "-l", "--log-level", "--tlscacert", "--tlscert", "--tlskey", "--platform", "--file", "-f", "--target", "--tag", "-t", "--output", "-o", "--build-arg", "--cache-from", "--cache-to", "--builder", "--progress", "--secret", "--ssh"}),
    "npm": frozenset({"-w", "--workspace", "--registry", "--tag", "--access", "--otp", "--prefix", "--userconfig", "--provenance-file"}),
    "pnpm": frozenset({"-C", "--dir", "--filter", "-F", "--registry", "--tag", "--access", "--otp", "--publish-branch"}),
    "yarn": frozenset({"--cwd", "--registry", "--tag", "--access", "--otp", "--new-version"}),
    "cargo": frozenset({"--manifest-path", "--registry", "--index", "--token", "--target", "--target-dir", "--features", "-F", "--package", "-p", "--jobs", "-j", "--color", "--config", "-Z", "-C"}),
    "uv": frozenset({"--project", "--directory", "-C", "--publish-url", "--index", "--index-url", "--token", "--username", "--password", "--keyring-provider", "--check-url", "--trusted-publishing", "--config-file", "--cache-dir", "--python", "-p"}),
    "twine": frozenset({"--repository", "-r", "--repository-url", "--config-file", "--cert", "--client-cert", "-u", "--username", "-p", "--password", "--comment", "--sign-with", "-i", "--identity"}),
    "git": frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env", "--repo", "--receive-pack", "--exec", "-o", "--push-option", "--recurse-submodules", "--signed", "--force-with-lease", "--upload-pack"}),
}


def command(tool: str, args: dict[str, Any]) -> str:
    return str(args.get("command") or args.get("cmd") or "") if tool in SHELL else ""


def is_risky_command(tool: str, args: dict[str, Any]) -> bool:
    line = command(tool, args)
    if not line:
        return False
    segments, _, parse_error = optimize.parse_shell_segments(line)
    if parse_error:
        return bool(_RISKY_DDL_RE.search(line))
    return any(_RISKY_DDL_RE.search(" ".join(seg)) for seg in segments)


def _direct_git_push(tokens: list[str]) -> dict[str, Any] | None:
    sub, rest = optimize._git_subcommand(tokens)
    if sub != "push":
        return None
    has_tags = False
    operands: list[str] = []
    args = iter(rest)
    vflags = _VALUE_FLAGS["git"]
    for token in args:
        flag, sep, value = token.partition("=")
        if flag in ("--help", "-h", "--dry-run", "-n") and value.lower() != "false":
            return None
        if flag == "--tags" and value.lower() != "false":
            has_tags = True
            continue
        if flag in vflags:
            if not sep:
                next(args, None)
            continue
        if not token.startswith("-"):
            operands.append(token)
    matched_tag = ""
    for pos, refspec in enumerate(operands):
        if pos == 0 and "refs/tags/" not in refspec:
            continue
        for part in refspec.split(":"):
            cleaned = part.lstrip("+")
            if cleaned.startswith("refs/tags/") and len(cleaned) > len("refs/tags/"):
                matched_tag = cleaned.removeprefix("refs/tags/")
                break
            if pos > 0 and _SEMVER_TAG.fullmatch(cleaned):
                matched_tag = cleaned
                break
        if matched_tag:
            break
    if not has_tags and not matched_tag:
        return None
    values: dict[str, Any] = {"family": "git_push"}
    if matched_tag:
        values["tag"] = matched_tag
    return values


def _direct_docker(tokens: list[str]) -> dict[str, Any] | None:
    positional: list[str] = []
    has_push_flag = False
    tag_ref = ""
    args = iter(tokens[1:])
    vflags = _VALUE_FLAGS["docker"]
    for token in args:
        flag, sep, value = token.partition("=")
        if flag in ("--help", "-h", "--dry-run", "--preview") and value.lower() != "false":
            return None
        if flag == "--push" and value.lower() != "false":
            has_push_flag = True
            continue
        if flag in ("--output", "-o"):
            val = value if sep else next(args, "")
            if "push=true" in val:
                has_push_flag = True
            continue
        if flag in ("--tag", "-t"):
            tag_ref = value if sep else next(args, "")
            continue
        if flag in vflags:
            if not sep:
                next(args, None)
            continue
        if not token.startswith("-"):
            positional.append(token)
    if positional[:1] == ["push"]:
        values: dict[str, Any] = {"family": "docker"}
        if len(positional) >= 2:
            ref = positional[1]
            if "@" in ref:
                values["name"], _, values["digest"] = ref.partition("@")
            else:
                values["name"] = ref
        return values
    if positional[:2] == ["buildx", "build"] and has_push_flag:
        values = {"family": "docker"}
        if tag_ref:
            if "@" in tag_ref:
                values["name"], _, values["digest"] = tag_ref.partition("@")
            else:
                values["name"] = tag_ref
        return values
    return None


def _direct(tokens: list[str]) -> dict[str, Any] | None:
    if not tokens:
        return None
    executable = optimize.executable_name(tokens[0])
    if executable == "git":
        return _direct_git_push(tokens)
    if executable == "docker":
        return _direct_docker(tokens)
    verbs = _COMMANDS.get(executable)
    if not verbs:
        return None
    values: dict[str, Any] = {}
    positional: list[str] = []
    vflags = _VALUE_FLAGS.get(executable, frozenset())
    args = iter(tokens[1:])
    for token in args:
        if executable == "cargo" and not positional and token.startswith("+"):
            continue
        flag, sep, value = token.partition("=")
        if flag in ("--help", "-h", "--dry-run", "--preview") and value.lower() != "false":
            return None
        if executable == "gh" and flag in ("--draft", "-d") and value.lower() != "false":
            return None
        if executable == "gh" and (flag in ("--target", "-R", "--repo") or token.startswith("-R")):
            name = "target_commitish" if flag == "--target" else "repo"
            if not sep:
                value = token[2:] if token.startswith("-R") and len(token) > 2 else next(args, "")
            if values.setdefault(name, value) != value:
                values["target_conflict"] = True
                values[name] = ""
        elif flag in vflags:
            if not sep:
                next(args, None)
        elif not token.startswith("-"):
            positional.append(token)
    if positional[:len(verbs)] != verbs:
        return None
    operands = positional[len(verbs):]
    if executable == "gh" and operands:
        values["tag"] = operands[0]
    elif len(operands) == 1:
        values["artifact"] = operands[0]
    values["family"] = executable
    return values


def _shell(command_line: str) -> dict[str, Any] | None:
    segments, compound, parse_error = optimize.parse_shell_segments(command_line)
    commands = [value for tokens in segments if (value := _direct(tokens)) is not None]
    if len(commands) > 1:
        return {"family": "multi", "compound": True, "multi_release": True, "ambiguous_parse": False}
    if parse_error:
        if commands or _RELEASE_VERB_HINT.search(command_line):
            return {"family": "ambiguous", "compound": True, "multi_release": False, "ambiguous_parse": True}
        return None
    if not commands:
        return None
    return {**commands[0], "compound": compound, "multi_release": False, "ambiguous_parse": False}


def _targets(values: dict[str, Any]) -> dict[str, str]:
    targets: dict[str, str] = {}
    for key in _TARGET_FIELDS:
        if key not in values:
            continue
        artifact = key in ("artifact_sha256", "digest")
        name = "artifact_sha256" if artifact else "commit"
        raw = values[key]
        if not isinstance(raw, str) or not (_SHA256 if artifact else _COMMIT).fullmatch(raw):
            return {}
        value = raw.lower().removeprefix("sha256:")
        if targets.setdefault(name, value) != value:
            return {}
    return targets


def _scope(values: dict[str, Any]) -> dict[str, str] | None:
    scope: dict[str, str] = {}
    for alias, key in _SCOPE.items():
        if alias not in values:
            continue
        raw = values[alias]
        if not isinstance(raw, str) or not raw.strip() or len(raw) > 160:
            return None
        if scope.setdefault(key, raw) != raw:
            return None
    if "repo" in scope:
        owner, separator, repo = scope["repo"].partition("/")
        if separator:
            if not owner or not repo or scope.setdefault("owner", owner) != owner:
                return None
            scope["repo"] = repo
    return scope


def operation(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    line = command(tool, args)
    if tool in SHELL:
        values = _shell(line)
        if values is None:
            return None
        kind = "shell"
        if values.get("multi_release") or values.get("ambiguous_parse"):
            return {
                "kind": kind,
                "operation": tool,
                "family": str(values.get("family") or "shell"),
                "scope": {},
                "targets": {},
                "target": "",
                "fingerprint": review.digest([tool, args]),
                "command": review.excerpt(line, 500),
                "compound": True,
                "multi_release": bool(values.get("multi_release")),
                "ambiguous_parse": bool(values.get("ambiguous_parse")),
                "target_invalid": False,
            }
    elif tool.split("__")[-1] in _TOOLS:
        if any(args.get(key) is True for key in ("draft", "isDraft", "dry_run", "preview", "help")):
            return None
        values = args
        kind = "structured"
    else:
        return None
    targets = _targets(values)
    scope = _scope(values)
    family = str(values.get("family") if kind == "shell" else tool.split("__")[-1])
    supplied_target = any(key in values for key in _TARGET_FIELDS) or bool(values.get("target_conflict"))
    target_invalid = bool((supplied_target and not targets) or scope is None or values.get("target_conflict"))
    if kind == "structured":
        if family in ("create_release", "release_create", "publish_release") and "commit" not in targets:
            targets = {}
        if family == "publish_package" and "artifact_sha256" not in targets:
            targets = {}
    if target_invalid:
        targets = {}
    return {
        "kind": kind,
        "operation": tool,
        "family": family,
        "scope": scope or {},
        "targets": targets,
        "target": next(iter(targets.values()), ""),
        "fingerprint": review.digest([tool, args]),
        "command": review.excerpt(line, 500),
        "compound": bool(values.get("compound")) if kind == "shell" else False,
        "multi_release": False,
        "ambiguous_parse": False,
        "target_invalid": target_invalid,
    }


def _conflicts(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return any(left[key] != right[key] for key in left.keys() & right.keys())


def _matches(proof: dict[str, Any], action: dict[str, Any]) -> bool:
    scope = _scope(proof)
    return (scope is not None and action["scope"].items() <= scope.items()
            and action["targets"].items() <= _targets(proof).items())


def failed_check(row: dict[str, Any]) -> bool:
    if row.get("failed") or _scope(row) is None:
        return True
    checks = [key for key in review.CHECK_FIELDS if key in row]
    return bool(checks) and (not _targets(row) or any(review.check_outcome(key, row[key]) is not True for key in checks))


def failure_scope(row: dict[str, Any]) -> dict[str, Any]:
    targets = _targets(row)
    scope = _scope(row)
    if not targets or scope is None:
        return {"failed": True}
    return {**targets, **scope, "failed": True}


def checks(action: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    required = ["tests", "ci"]
    if "artifact_sha256" in action["targets"]:
        required.append("artifact_verified")
    found: dict[str, Any] = {}
    combined: dict[str, str] = {}
    for row in rows:
        targets = _targets(row)
        scope = _scope(row)
        if _conflicts(targets, action["targets"]) or (scope and _conflicts(scope, action["scope"])):
            continue
        if row.get("provenance") == "conflict" or failed_check(row):
            found.clear()
            combined.clear()
            continue
        provenance = row.get("provenance")
        if provenance is not None and provenance not in ("verified_runner", "structured_ci"):
            continue
        if scope is None or not action["targets"].items() <= targets.items():
            continue
        measured = {key: row[key] for key in required if key in row}
        if not measured:
            continue
        identity = {**targets, **scope}
        if _conflicts(combined, identity):
            found.clear()
            combined.clear()
        combined.update(identity)
        found.update(measured)
    return found if len(found) == len(required) else {}


def has_unresolved_failure(action: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    failed_fields: set[str] = set()
    generic_failed = False
    for row in rows:
        targets = _targets(row)
        scope = _scope(row)
        if action.get("targets") and targets and _conflicts(targets, action["targets"]):
            continue
        if action.get("scope") and scope and _conflicts(scope, action["scope"]):
            continue
        if row.get("provenance") == "conflict" or failed_check(row):
            neg = {k for k in review.CHECK_FIELDS if k in row and review.check_outcome(k, row[k]) is not True}
            if neg:
                failed_fields.update(neg)
            else:
                generic_failed = True
            continue
        provenance = row.get("provenance")
        if provenance is not None and provenance not in ("verified_runner", "structured_ci"):
            continue
        passed_fields = {k for k in review.CHECK_FIELDS if k in row and review.check_outcome(k, row[k]) is True}
        failed_fields.difference_update(passed_fields)
        if provenance == "verified_runner" or passed_fields.intersection(review.BUILD_CHECKS):
            generic_failed = False
    return bool(failed_fields or generic_failed)


def target_label(values: dict[str, Any]) -> str:
    return next(iter(_targets(values).values()), "unknown")


def receipt_identity(values: dict[str, Any]) -> dict[str, Any]:
    return {"target": target_label(values), **_targets(values), **(_scope(values) or {}),
            **{k: values[k] for k in review.RECEIPT_IDS if k in values}}


def consultation_subject(details: dict[str, Any]) -> str:
    raw = review.decode(details.get("evidence"))
    subject = details.get("issue_id") or details["question"]
    evidence, valid = review.evidence_result(review.result_layers(raw, scope_only=True))
    invalid_target = any(k in evidence for k in _TARGET_FIELDS) and not _targets(evidence)
    if not valid or invalid_target or _scope(evidence) is None:
        return review.digest([subject, "conflicting_identity", raw])
    return review.digest([subject, receipt_identity(evidence)])


def receipt_key(action: dict[str, Any], observed: dict[str, Any]) -> str:
    identity = receipt_identity(observed)
    if any(name in identity for name in review.RECEIPT_IDS):
        return review.digest(identity)
    return review.digest([action["fingerprint"], identity])


def receipt(action: dict[str, Any], result: Any, status: str) -> dict[str, Any]:
    outer = review.decode(result)
    if status not in ("ok", "success", "completed"):
        return {}
    layers = review.result_layers(outer)
    is_shell = action.get("kind") == "shell" or action["operation"] in SHELL
    if is_shell and (action.get("compound") or not action.get("target") or review.exit_code(outer) != 0 or len(layers) < 2):
        return {}
    data, valid = review.evidence_result(layers)
    if not valid or not action["targets"] or not _matches(data, action):
        return {}
    proof = layers[-1]
    timestamp = proof.get("published_at")
    if timestamp is not None:
        if not isinstance(timestamp, str) or not timestamp.strip():
            return {}
        try:
            datetime.datetime.fromisoformat(timestamp)
        except (TypeError, ValueError):
            return {}
    states = {str(proof[k]).strip().lower() for k in ("status", "state", "conclusion") if k in proof}
    if not (proof.get("published") is True or bool(timestamp) or bool(states.intersection({"published", "released", "deployed"}))):
        return {}
    fields = (*review.RECEIPT_IDS, "published_at", "html_url")
    confirmed = {"published": True, **_targets(data), **(_scope(data) or {}), **{k: data[k] for k in fields if k in data}}
    confirmed.update({key: review.measurement(data[key]) for key in review.MEASUREMENTS if key in data})
    errors = review.failure_excerpts(layers)
    if errors:
        confirmed["log_errors"] = errors
    return confirmed


@dataclass
class Confirmed:
    action: dict[str, Any]
    receipt: dict[str, Any]
    event_id: int = 0
    call_id: str = ""

    @property
    def key(self) -> str:
        return receipt_key(self.action, self.receipt)

    def matches(self, row: dict[str, Any]) -> bool:
        confirmed = {"targets": _targets(self.receipt), "scope": _scope(self.receipt)}
        return _matches(row, confirmed) and all(
            row[key] == self.receipt.get(key) for key in review.RECEIPT_IDS if key in row
        )

    def may_describe(self, fields: dict[str, Any]) -> bool:
        return compatible_targets(fields, self.receipt)

    def assessment(self, updates: dict[str, Any]) -> dict[str, Any]:
        # A receipt is historical evidence. Later checks can only change fields they actually measured.
        observed = {k: v for k, v in self.receipt.items() if k not in review.MEASUREMENTS}
        observed.update({k: v for k, v in updates.items() if k in review.MEASUREMENTS})
        return dict(self.action, observed=observed, evidence_digest=review.digest(observed))


def compatible_targets(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Incomplete evidence can disprove a measurement without proving success."""
    if _conflicts(_targets(left), _targets(right)) or _conflicts(_scope(left) or {}, _scope(right) or {}):
        return False
    return all(left[key] == right[key] for key in review.RECEIPT_IDS
               if key in left and key in right and review.valid_id(left[key]) and review.valid_id(right[key]))


def check_id(value: str | int) -> str:
    return "log:" + json.dumps(value, ensure_ascii=False)


def measurement_names(row: dict[str, Any]) -> set[str]:
    fields = {name for name in review.MEASUREMENTS if name in row}
    if row.get("check_id") and not fields.intersection(review.POST_CHECKS):
        return {check_id(row["check_id"])}
    return fields


def disputed_checks(row: dict[str, Any]) -> set[str]:
    fields = measurement_names(row)
    messages = row["log_errors"]
    if row.get("check_id") and not fields.intersection(review.POST_CHECKS):
        return fields if messages or row["invalid"] or not row["log_passed"] else set()
    disputed = {name for name in fields if row["invalid"] or not passed(row[name])}
    for message in messages:
        disputed.update(review.mentioned_checks(message) or fields)
    return disputed


@dataclass
class FollowUp:
    source: Confirmed
    changes: dict[str, Any] = field(default_factory=dict)
    invalid: set[str] = field(default_factory=set)
    errors: dict[str, list[str]] = field(default_factory=dict)
    retested: dict[str, int] = field(default_factory=dict)
    orders: dict[str, int] = field(default_factory=dict)
    event_ids: dict[str, int] = field(default_factory=dict)

    def observe(self, row: dict[str, Any], order: Order | int, latest: dict[str, int], *, event_id: int = 0) -> None:
        rank = order[-1] if isinstance(order, tuple) else int(order)
        eid = event_id or int(row.get("event_id") or 0) or rank
        fields = [name for name in review.MEASUREMENTS if name in row]
        messages = row["log_errors"]
        if not any(name in row for name in review.POST_CHECKS) and row.get("check_id"):
            key = check_id(row["check_id"])
            if not self.advance(key, rank, latest, eid):
                return
            if row.get("pending") or row.get("revoked"):
                self.invalid.add(key)
            elif messages:
                self.errors[key] = messages
                self.changes[key] = review.digest(messages)
            elif row["log_passed"] and not row["invalid"]:
                self.changes[key] = True
            else:
                self.invalid.add(key)
            return
        for name in fields:
            failed_before = name in self.errors or (name in self.changes and not passed(self.changes[name]))
            if not self.advance(name, rank, latest, eid):
                continue
            if failed_before:
                self.retested[name] = row["position"]
            if row["invalid"] or row[name] is None or str(row[name]).strip().lower() in review.PENDING:
                self.invalid.add(name)
            else:
                self.changes[name] = row[name]
        for message in messages:
            related = review.mentioned_checks(message) or set(fields)
            if row.get("published"):
                related = related or {"receipt"}
                for name in related.difference(fields):
                    self.changes[name] = "failed"
                    self.orders[name] = rank
                    self.event_ids[name] = eid
            for name in related:
                if name in self.changes and self.orders[name] == rank:
                    self.errors.setdefault(name, []).append(message)

    def advance(self, name: str, rank: int, latest: dict[str, int], event_id: int = 0) -> bool:
        if rank < max(latest.get(name, -1), self.orders.get(name, -1)):
            return False
        self.orders[name] = rank
        self.event_ids[name] = event_id or rank
        self.invalid.discard(name)
        self.changes.pop(name, None)
        self.errors.pop(name, None)
        return True

    def details(self, names: list[str] | None = None) -> dict[str, Any]:
        values = self.changes if names is None else {k: self.changes[k] for k in names}
        details = self.source.assessment(values)
        details["log_checks"] = {k: v for k, v in values.items() if k not in review.MEASUREMENTS}
        errors = {k: v for k, v in self.errors.items() if k in values}
        details["check_errors"] = errors
        details["incidents"] = list(dict.fromkeys(
            message for messages in reversed(list(errors.values())) for message in messages
        ))
        conflicts = [name for name in review.MEASUREMENTS if name in errors and passed(values[name])]
        if conflicts:
            details["conflicts"] = conflicts
        return details

    def hold(self, names: set[str]) -> None:
        for name in names.intersection(self.changes):
            self.invalid.add(name)
            del self.changes[name]
            self.errors.pop(name, None)

    def attach_logs(self, logs: dict[str, review.Incident], *, ignored: set[str] | None = None) -> None:
        for key, incident in logs.items():
            position, message = incident.position, incident.message
            related = review.mentioned_checks(message) & (self.changes.keys() | self.invalid)
            if related:
                for name in related.difference(ignored or ()):
                    if position >= self.retested.get(name, 0) and name in self.changes and message not in self.errors.get(name, ()):
                        self.errors.setdefault(name, []).append(message)
            else:
                self.errors["anonymous:" + key] = [message]
                self.changes["anonymous:" + key] = review.digest(message)


def passed(value: Any) -> bool:
    return value is True or value in (*review.PASSED, "ok")


def review_inputs(action: dict[str, Any], policy: str) -> tuple[dict[str, str], set[str]]:
    observed = dict(action["observed"])
    identity = receipt_key(action, observed)
    signals = {key: observed.pop(key) for key in review.MEASUREMENTS if key in observed}
    logs = action.get("log_checks", {})
    signals.update(logs)
    if not signals:
        signals["receipt"] = action["evidence_digest"]
    fingerprints = {}
    failed = set()
    for name, value in signals.items():
        key = review.digest([identity, name])
        conflict = name in action.get("conflicts", ())
        messages = action.get("check_errors", {}).get(name, [])
        group = action.get("group") if name.startswith("anonymous:") else None
        fingerprints[key] = review.digest([policy, observed, value, sorted(set(messages)), group])
        if conflict or messages or (name != "receipt" and not passed(value)):
            failed.add(key)
    return fingerprints, failed
