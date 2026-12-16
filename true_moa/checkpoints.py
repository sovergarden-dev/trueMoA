"""Hermes tool callbacks for advisory requests, native fail-closed release guards and observed releases."""

from __future__ import annotations

import json
import sys
import time
import uuid
from typing import Any

from . import i18n, release, report, review, runtime, state, strategic

TOOL = "true_moa_consult"
SCHEMA: dict[str, Any] = {
    "name": TOOL,
    "description": "Ask an independent advisor about this turn. Bundle related questions and include only relevant options or evidence. This tool never releases anything.",
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "maxLength": 1200},
            "issue_id": {"type": "string", "maxLength": 160, "description": "Reuse this issue ID when rechecking the same question."},
            "target": {"type": "string", "maxLength": 256, "description": "Commit, artifact digest or other subject of this question."},
            "options": {"type": "string", "maxLength": 1200},
            "evidence": {"type": "string", "maxLength": 2400},
        },
        "required": ["question"],
        "additionalProperties": False,
    },
}
_RECEIPT_TIMEOUT_S = 300
_MUTATIONS = frozenset({"write_file", "patch", "edit_file", "apply_patch", "execute_code"})


def available() -> bool:
    config = state.load()
    default_strat, override_strat = state.strategic_presets(config)
    return bool(config["enabled"] and (default_strat or override_strat))


def consult(args: dict[str, Any], *, session_id: str = "", turn_id: str = "", **kwargs: Any) -> str:
    if not turn_id:
        context = sys.modules.get("approval.context") or sys.modules.get("tools.approval_context")
        if context and getattr(context, "_approval_session_id", None) and context._approval_session_id.get() == session_id:
            turn_id = context._approval_turn_id.get()
    res = strategic._resolve(runtime.profile_key(), session_id, turn_id)
    if res.kind == "AMBIGUOUS":
        return json.dumps({"error": "Ambiguous active turn. Supply an explicit session or turn ID."})
    if res.kind != "STRATEGIC" or res.turn is None:
        return json.dumps({"error": "Select a Strategic Advisor preset for this turn."})
    fields = SCHEMA["parameters"]["properties"]
    if not isinstance(args, dict) or not isinstance(args.get("question"), str) or not args["question"].strip():
        return json.dumps({"error": "Supply a review question."})
    if any(key not in fields or not isinstance(value, str) or len(value) > fields[key]["maxLength"] for key, value in args.items()):
        return json.dumps({"error": "Check the consultation fields and their lengths."})
    details = {key: review.excerpt(value.strip(), fields[key]["maxLength"]) for key, value in args.items()}
    try:
        answer = res.turn.consult("consult", details)
    except Exception:
        return json.dumps({"error": "Review unavailable. Check the selected preset and retry."})
    return json.dumps(answer, ensure_ascii=False)


def _block(turn: strategic.Turn, reason: str) -> dict[str, str]:
    with turn.lock:
        preset_name = turn.request.preset.name
        lang = turn.config["language"]
    report.event("strategic_hold", preset=preset_name, task=turn.identity, outcome=reason)
    return {"action": "block", "message": i18n.msg("review_hold", lang=lang, reason=reason)}


def _approve_shell(command_text: str, lang: str) -> dict[str, str]:
    return {
        "action": "approve",
        "message": i18n.msg("shell_release_approve", lang=lang, command=command_text),
        "rule_key": f"true_moa_shell_release:{uuid.uuid4().hex}",
    }


def before_native(tool_name: str, args: dict[str, Any], session_id: str = "", turn_id: str = "", **kwargs: Any) -> dict[str, str] | None:
    if not state.enabled() or not release.operation(tool_name, args):
        return None
    base = state.load()
    if not state.any_release_checkpoints(base):
        return None
    from . import gate

    if gate.has_native_classic_grant(session_id, turn_id, base):
        return None
    return {"action": "block", "message": i18n.msg("strategic_native", lang=base["language"])}


def close_native(session_id: str = "", turn_id: str = "", **kwargs: Any) -> None:
    from . import gate

    gate.revoke_native_classic_grant(session_id, turn_id)


def before(
    tool_name: str,
    args: dict[str, Any],
    session_id: str = "",
    turn_id: str = "",
    tool_call_id: str = "",
    **kwargs: Any,
) -> dict[str, str] | None:
    if tool_name == TOOL:
        return None
    operation = release.operation(tool_name, args)
    profile = runtime.profile_key()
    res = strategic._resolve(profile, session_id, turn_id)
    if res.kind != "STRATEGIC" or res.turn is None:
        if operation and available():
            if res.kind in ("CLASSIC", "ABSENT"):
                return None
            base = state.load()
            if res.kind == "AMBIGUOUS":
                if state.any_release_checkpoints(base) or strategic.any_candidate_release_checkpoints(profile, session_id):
                    return {"action": "block", "message": i18n.msg("review_hold", lang=base["language"], reason="AMBIGUOUS_TURN")}
                return None
            if res.kind == "RETIRED" and state.any_release_checkpoints(base):
                reason = "NO_TURN"
                if res.group is not None:
                    with res.group.lock:
                        if res.group.release_in_progress():
                            reason = "RELEASE_IN_PROGRESS"
                return {"action": "block", "message": i18n.msg("review_hold", lang=base["language"], reason=reason)}
        return None

    turn = res.turn
    risk = release.is_risky_command(tool_name, args)
    if not operation and not risk:
        return None

    claim: strategic.ReleaseClaim | None = None
    post_claim_id = ""
    consult_stage = ""
    consult_details: dict[str, Any] = {}
    before_required = False
    is_shell_op = bool(operation and operation["kind"] == "shell")
    lang = "en"
    pre_rev: int | None = None

    try:
        with turn.lock:
            turn.refresh()
            lang = turn.config["language"]
            before_required = bool(turn.config["review_before_release"])
            after_required = bool(turn.config["review_after_release"])
            if operation and not before_required and not after_required and not risk:
                return None
            if missing():
                return _block(turn, "INCOMPLETE_HOOKS")
            if not operation or (not before_required and not after_required and risk):
                if not turn.config["review_decisions"]:
                    return None
                consult_stage = "risk"
                consult_details = {
                    "operation": tool_name,
                    "fingerprint": review.digest(args),
                    "command": review.excerpt(release.command(tool_name, args), 500),
                }
            else:
                if turn.config["simulate_advisor"]:
                    return _block(turn, "SIMULATED")
                if turn.group.release_in_progress():
                    return _block(turn, "RELEASE_IN_PROGRESS")
                if tool_call_id and tool_call_id in turn.completed_calls:
                    return _block(turn, "ALREADY_CONFIRMED")
                if is_shell_op:
                    if operation["multi_release"]:
                        return _block(turn, "MULTI_RELEASE_COMMAND")
                    if operation["ambiguous_parse"]:
                        return _block(turn, "AMBIGUOUS_RELEASE_COMMAND")
                    if operation["target_invalid"]:
                        return _block(turn, "NEED_IMMUTABLE_TARGET")
                else:
                    if not operation["target"]:
                        return _block(turn, "NEED_IMMUTABLE_TARGET")

                if before_required:
                    fresh = turn.fresh_checks()
                    if is_shell_op:
                        if release.has_unresolved_failure(operation, fresh):
                            return _block(turn, "NEED_EVIDENCE")
                        consult_details = dict(
                            operation,
                            shell_release=True,
                            immutable_target_verified=bool(operation["target"]),
                            verification_evidence=list(turn.context.verification_evidence),
                            evidence_digest=review.digest(fresh),
                        )
                        if operation["targets"]:
                            maybe_proof = release.checks(operation, fresh)
                            if maybe_proof:
                                consult_details["checks"] = maybe_proof
                    else:
                        proof = release.checks(operation, fresh)
                        if not proof:
                            return _block(turn, "NEED_EVIDENCE")
                        consult_details = dict(operation, checks=proof, evidence_digest=review.digest(fresh))

                if after_required:
                    reserved = len(turn.request.preset.advisors)
                    post_claim_id = f"post:{uuid.uuid4().hex}"
                    if not turn.reserve(post_claim_id, reserved):
                        return _block(turn, "POST_REVIEW_BUDGET")

                claim = strategic.ReleaseClaim(
                    turn_identity=turn.identity,
                    call_id=tool_call_id,
                    fingerprint=operation["fingerprint"],
                    seal=turn.request.seal(),
                    target=operation["target"],
                    kind=operation["kind"],
                    after_required=after_required,
                    post_claim_id=post_claim_id,
                    state="checking" if before_required else "awaiting_receipt",
                    expires=time.monotonic() + _RECEIPT_TIMEOUT_S,
                )
                turn.group.active_release = claim
                pre_rev = turn.revision
                if before_required:
                    consult_stage = "before_release"

        if consult_stage == "risk":
            answer = turn.consult("risk", consult_details)
            if answer["verdict"] != "APPROVE":
                return _block(turn, answer.get("reason") or answer["verdict"])
            return None

        if consult_stage == "before_release":
            committed_ok = False

            def _commit_release(result: dict[str, Any]) -> None:
                nonlocal committed_ok, lang
                lang = turn.config["language"]
                if (
                    result.get("verdict") == "APPROVE"
                    and claim is not None
                    and turn.group.active_release is claim
                    and not turn.finished
                    and not turn.group.closed
                ):
                    claim.state = "awaiting_receipt"
                    claim.expires = time.monotonic() + _RECEIPT_TIMEOUT_S
                    committed_ok = True

            answer = turn.consult(
                "before_release", consult_details, release_op=operation,
                expected_revision=pre_rev, on_commit=_commit_release,
            )
            with turn.lock:
                lang = turn.config["language"]
                if not committed_ok or claim is None or claim.state != "awaiting_receipt" or turn.group.active_release is not claim:
                    turn.release_claim(post_claim_id)
                    if turn.group.active_release is claim:
                        turn.group.active_release = None
                    return _block(turn, answer.get("reason") or answer["verdict"])

        if is_shell_op and operation is not None:
            return _approve_shell(operation["command"], lang)
        return None
    except Exception:
        if claim is not None:
            with turn.lock:
                turn.release_claim(post_claim_id)
                if turn.group.active_release is claim:
                    turn.group.active_release = None
        return _block(turn, "UNAVAILABLE")


def after(
    tool_name: str,
    args: dict[str, Any],
    result: Any = None,
    status: str = "",
    session_id: str = "",
    turn_id: str = "",
    tool_call_id: str = "",
    **kwargs: Any,
) -> None:
    if tool_name == TOOL:
        return
    operation = release.operation(tool_name, args)
    if not operation:
        strategic.observe_tool(
            session_id, turn_id, tool_call_id, result, status,
            changed=(tool_name in _MUTATIONS and status not in ("blocked", "denied")),
            tool_name=tool_name, args=args,
        )
    elif status in ("blocked", "denied") and tool_call_id:
        strategic.record_call_status(session_id, turn_id, tool_call_id, status)
    res = strategic._resolve(runtime.profile_key(), session_id, turn_id, receipt=True, call_id=tool_call_id)
    if res.kind != "STRATEGIC" or res.turn is None:
        return
    turn = res.turn

    claim: strategic.ReleaseClaim | None = None
    post_claim_id = ""
    source: release.Confirmed | None = None
    errors: list[str] = []

    with turn.lock:
        turn.group.expire_release()
        if tool_call_id and status:
            turn.group.record_call_status(tool_call_id, status)
        claim = turn.group.active_release
        if claim is None or claim.turn_identity != turn.identity or claim.call_id != tool_call_id:
            return
        if tool_call_id and tool_call_id in turn.completed_calls:
            return
        if status in ("blocked", "cancelled", "denied"):
            turn.release_claim(claim.post_claim_id)
            turn.group.active_release = None
            return
        if status not in ("ok", "success", "completed"):
            target, after_req = claim.target, claim.after_required
            turn.release_claim(claim.post_claim_id)
            turn.group.active_release = None
            if after_req:
                turn.record_status("UNCONFIRMED", "TOOL_FAILED", target)
            return
        if not claim.after_required:
            if tool_call_id:
                turn.completed_calls.add(tool_call_id)
            turn.release_claim(claim.post_claim_id)
            turn.group.active_release = None
            return
        if not operation or claim.fingerprint != operation["fingerprint"]:
            turn.unconfirmed("CALL_MISMATCH")
            return
        try:
            turn.refresh()
        except Exception:
            turn.unconfirmed("POLICY_CHANGED")
            return
        if not claim.post_claim_id or claim.post_claim_id not in turn.claims or not turn.config["review_after_release"] or claim.seal != turn.request.seal():
            turn.unconfirmed("POLICY_CHANGED")
            return
        if missing():
            turn.unconfirmed("INCOMPLETE_HOOKS")
            return
        proof = release.receipt(operation, result, status)
        if not proof:
            if operation.get("kind") == "shell":
                outer = review.decode(result)
                code = review.exit_code(outer)
                if code is not None and code != 0:
                    reason = "TOOL_FAILED"
                elif operation.get("compound") or not operation.get("target") or len(review.result_layers(outer)) < 2:
                    reason = "SHELL_UNVERIFIED"
                else:
                    reason = "RECEIPT_MISMATCH"
            else:
                reason = "RECEIPT_MISMATCH"
            turn.unconfirmed(reason)
            return
        errors = proof.pop("log_errors", [])
        eid = turn.group.alloc_event_id()
        source = release.Confirmed(operation, proof, event_id=eid, call_id=tool_call_id)
        if tool_call_id:
            turn.completed_calls.add(tool_call_id)
        claim.state = "reviewing"
        post_claim_id = claim.post_claim_id

    assert source is not None and operation is not None
    try:
        turn.published(source, errors, reserved_claim_id=post_claim_id)
    except Exception:
        with turn.lock:
            turn.record_status("UNAVAILABLE", "REVIEW_FAILED", operation["target"])
    finally:
        with turn.lock:
            turn.release_claim(post_claim_id)
            if turn.group.active_release is claim:
                turn.group.active_release = None


_context: Any = None
_HOOKS = {"pre_tool_call": before, "post_tool_call": after, "on_session_end": strategic.close}
_NATIVE_HOOKS = {"pre_tool_call": before_native, "on_session_end": close_native}


def bind(ctx: Any) -> None:
    global _context
    _context = ctx


def missing() -> list[str]:
    if _context is None:
        return []
    from tools.registry import registry

    manager = _context._manager
    entry = registry.get_entry(TOOL, scope=manager.scope_key)
    absent = [] if entry is not None and entry.handler is consult else [TOOL]
    return absent + [key for key, callback in _HOOKS.items() if manager.iter_hook_callbacks(key).count(callback) != 1]


def missing_native(ctx: Any = None) -> list[str]:
    target = _context if ctx is None else ctx
    if target is None:
        return []
    manager = getattr(target, "_manager", None)
    if manager is None or not callable(getattr(manager, "iter_hook_callbacks", None)):
        return []
    return [key for key, callback in _NATIVE_HOOKS.items() if manager.iter_hook_callbacks(key).count(callback) != 1]


def register() -> None:
    for key in missing():
        if key == TOOL:
            _context.register_tool(name=TOOL, toolset="true_moa", schema=SCHEMA, handler=consult, check_fn=available)
        elif _HOOKS[key] not in _context._manager.iter_hook_callbacks(key):
            _context.register_hook(key, _HOOKS[key])
