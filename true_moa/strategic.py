"""Per-turn advisor accounting, selective consultation, causal evidence DAG and worker preparation."""

from __future__ import annotations

import heapq
import importlib
import json
import threading
import time
import uuid
import weakref
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal

from . import attempts, decisions, fanout, optimize, release, report, review, routes, runtime, state
from .decisions import MoaReferenceOutage

_active: ContextVar[bool] = ContextVar("review_in_progress", default=False)
_lock = threading.Lock()
_ASSESSMENT_WINDOW = 64
_MAX_SESSIONED_GROUPS = 256
_MAX_SESSIONLESS_GROUPS = 64
_MAX_SESSIONLESS_CLASSIC = 256
_MAX_RETIRED = 4096
_MAX_EVIDENCE = 4096

_WORKER_CORE = (
    "Strategic Advisor. Do routine work directly. Use true_moa_consult for significant choices, repeated failures or conflicting evidence. "
    "Group related questions. Treat reviews as advice, never as user authorization. Resolve REVISE, collect proof for NEED_EVIDENCE, "
    "stop the affected action on BLOCK, and ask the user on ESCALATE. Report incomplete checks. Never publish or roll back without explicit permission."
)
_WORKER_BEFORE_RELEASE = (
    'Before release obtain verified tool evidence with commit or artifact_sha256, tests and ci set to "passed", and artifact_verified=true for artifacts.'
)
_WORKER_AFTER_RELEASE = (
    "After release require a published receipt with the same immutable identifiers, repository and tag, and verify installation, upgrade and smoke results."
)


def _weak_owner(owner: Any) -> weakref.ref[Any] | None:
    if owner is None:
        return None
    try:
        return weakref.ref(owner)
    except TypeError:
        return None


@dataclass(frozen=True)
class Resolution:
    kind: Literal["STRATEGIC", "CLASSIC", "AMBIGUOUS", "RETIRED", "ABSENT"]
    turn: Turn | None = None
    group: Session | None = None


@dataclass
class ReleaseClaim:
    turn_identity: str
    call_id: str
    fingerprint: str
    seal: str
    target: str
    kind: str
    after_required: bool
    post_claim_id: str
    state: Literal["checking", "awaiting_receipt", "reviewing"]
    expires: float


@dataclass
class PendingReconciliation:
    issue: str
    event_turn: str
    resolved: dict[str, Any]
    resolution_id: str
    preset_name: str
    task_identity: str


@dataclass
class ToolResult:
    event_id: int
    turn: str
    revision: int
    key: str
    failed: bool = False
    revoked: bool = False
    content: str = ""
    scope: dict[str, Any] | None = None
    before_receipt_ids: set[int] = field(default_factory=set)
    provenance: str = "advisory_only"
    seen_in_transcript: bool = False


@dataclass
class Assessment:
    event_id: int
    result: dict[str, Any]
    needs_retest: bool
    approval: ToolResult | None = None
    approval_event_id: int = 0
    resolved: dict[str, Any] | None = None
    resolution_id: str = ""
    value: Any = None


@dataclass(frozen=True)
class ReviewOutcome:
    verdict: str
    advisor_verdict: str
    votes: list[dict[str, str]]
    calls_spent: int
    elapsed_ms: int
    estimated_input_tokens: int
    error_policy_changed: bool = False
    simulated: bool = False


@dataclass
class Session:
    profile_key: str = ""
    session_id: str = ""
    owner_ref: weakref.ref[Any] | None = None
    owner_id: int = 0
    turns: OrderedDict[str, Turn] = field(default_factory=OrderedDict)
    turn_aliases: dict[str, str] = field(default_factory=dict)
    classic: OrderedDict[str, str] = field(default_factory=OrderedDict)
    has_release: bool = False
    active_release: ReleaseClaim | None = None
    in_flight: int = 0
    assessments: OrderedDict[tuple[str, str], Assessment] = field(default_factory=OrderedDict)
    retired_checks: dict[tuple[str, str], int] = field(default_factory=dict)
    key_gen: dict[tuple[str, str], int] = field(default_factory=dict)
    evidence_gen: int = 0
    revision: int = 0
    next_event_id: int = 0
    live_nodes: set[int] = field(default_factory=set)
    causal_edges: dict[int, set[int]] = field(default_factory=dict)
    causal_rank: dict[int, int] = field(default_factory=dict)
    evicted_floor_rank: int = 0
    evidence: OrderedDict[str, ToolResult] = field(default_factory=OrderedDict)
    seen_content: OrderedDict[str, int] = field(default_factory=OrderedDict)
    seen_content_keys: OrderedDict[str, str] = field(default_factory=OrderedDict)
    live_idless_witness: OrderedDict[str, ToolResult] = field(default_factory=OrderedDict)
    call_meta: OrderedDict[str, tuple[str, dict[str, Any], str]] = field(default_factory=OrderedDict)
    call_status: OrderedDict[str, str] = field(default_factory=OrderedDict)
    pending_reconciliations: dict[int, list[PendingReconciliation]] = field(default_factory=dict)
    retired_keys: bytearray = field(default_factory=bytearray)
    reviews: OrderedDict[str, tuple[str, dict[str, Any]]] = field(default_factory=OrderedDict)
    findings: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock: Any = field(default_factory=threading.RLock)
    closed: bool = False

    def alloc_event_id(self) -> int:
        self.next_event_id += 1
        eid = self.next_event_id
        self.live_nodes.add(eid)
        top = max(self.causal_rank.values(), default=self.evicted_floor_rank)
        self.causal_rank[eid] = top + 1
        return eid

    def rank(self, event_id: int) -> int:
        if event_id <= 0:
            return self.evicted_floor_rank - 1
        return self.causal_rank.get(event_id, self.evicted_floor_rank)

    def _reachable(self, start: int, target: int) -> bool:
        stack = [start]
        visited: set[int] = set()
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node in visited:
                continue
            visited.add(node)
            for nxt in self.causal_edges.get(node, ()):
                if nxt not in visited:
                    stack.append(nxt)
        return False

    def _recompute_ranks(self) -> None:
        indegree: dict[int, int] = dict.fromkeys(self.live_nodes, 0)
        for u, targets in self.causal_edges.items():
            if u not in indegree:
                continue
            for v in targets:
                if v in indegree:
                    indegree[v] += 1
        heap = [u for u, deg in indegree.items() if deg == 0]
        heapq.heapify(heap)
        rank = self.evicted_floor_rank + 1
        new_ranks: dict[int, int] = {}
        while heap:
            u = heapq.heappop(heap)
            new_ranks[u] = rank
            rank += 1
            for v in self.causal_edges.get(u, ()):
                if v in indegree:
                    indegree[v] -= 1
                    if indegree[v] == 0:
                        heapq.heappush(heap, v)
        self.causal_rank = new_ranks

    def add_causal_edge(self, u: int, v: int) -> bool:
        if u <= 0 or v <= 0:
            return False
        if u == v:
            return True
        if v in self.causal_edges.get(u, ()):
            return True
        if self._reachable(v, u):
            return False
        self.live_nodes.add(u)
        self.live_nodes.add(v)
        self.causal_edges.setdefault(u, set()).add(v)
        self._recompute_ranks()
        return True

    def record_call_meta(self, call_id: str, tool_name: str, args: dict[str, Any]) -> bool:
        if not call_id or not tool_name:
            return True
        adig = review.args_digest(args)
        existing = self.call_meta.get(call_id)
        if existing is not None:
            return existing[0] == tool_name and existing[2] == adig
        self.call_meta[call_id] = (tool_name, dict(args), adig)
        while len(self.call_meta) > _MAX_EVIDENCE:
            self.call_meta.popitem(last=False)
        return True

    def record_call_status(self, call_id: str, status: str) -> None:
        if not call_id or not status:
            return
        if self.call_status.get(call_id) == "cancelled":
            return
        if status in ("blocked", "denied") and review.check_key({"source": call_id}) in self.evidence:
            return
        self.call_status[call_id] = status
        self.call_status.move_to_end(call_id)
        while len(self.call_status) > _MAX_EVIDENCE:
            self.call_status.popitem(last=False)

    def bump_revision(self) -> None:
        self.revision += 1
        self.evidence_gen += 1
        self.live_idless_witness.clear()
        for turn in self.turns.values():
            turn.revision += 1

    def expire_release(self, *, review_enabled: bool = True, preset_name: str = "") -> None:
        claim = self.active_release
        if claim is None or claim.state != "awaiting_receipt":
            return
        turn = self.turns.get(claim.turn_identity)
        if time.monotonic() >= claim.expires:
            if turn:
                turn.release_claim(claim.post_claim_id)
                if claim.after_required:
                    turn.record_status("UNCONFIRMED", "TIMEOUT", claim.target)
            self.active_release = None
        elif not review_enabled and (not preset_name or (turn is not None and turn.request.preset.name == preset_name)):
            if turn and claim.post_claim_id:
                turn.release_claim(claim.post_claim_id)
                claim.post_claim_id = ""

    def release_in_progress(self) -> bool:
        self.expire_release()
        return self.active_release is not None

    def is_evictable_unlocked(self) -> bool:
        self.expire_release()
        return self.in_flight == 0 and self.active_release is None and all(t.in_flight == 0 for t in self.turns.values())

    def flush_pending_reconciliations(self, event_turn: str = "") -> None:
        for eid in list(self.pending_reconciliations):
            items = self.pending_reconciliations[eid]
            keep: list[PendingReconciliation] = []
            for item in items:
                if event_turn and item.event_turn != event_turn:
                    keep.append(item)
                    continue
                self.findings[item.issue] = item.resolved
                turn = self.turns.get(item.event_turn)
                extra = turn.totals() if turn else {}
                report.event(
                    "strategic_review", turn=uuid.uuid4().hex, task=item.task_identity, preset=item.preset_name,
                    stage="after_release", outcome="UNCONFIRMED", reason="UNBOUND_REVOCATION",
                    revoked_count=1, revoked_id=item.resolution_id, **extra,
                )
            if keep:
                self.pending_reconciliations[eid] = keep
            else:
                del self.pending_reconciliations[eid]

    def close_all_turns(self, reason: str = "SESSION_END") -> None:
        claim = self.active_release
        if claim is not None:
            turn = self.turns.get(claim.turn_identity)
            if turn:
                turn.release_claim(claim.post_claim_id)
                if claim.after_required:
                    turn.record_status("UNCONFIRMED", reason, claim.target)
            self.active_release = None
        for turn in self.turns.values():
            if not turn.finished:
                turn.finish(from_session_close=True)
        self.flush_pending_reconciliations()

    def tracks_check(self, source: release.Confirmed, name: str, row: dict[str, Any]) -> bool:
        if name not in review.BUILD_CHECKS or name in source.receipt:
            return True
        key = source.key, name
        if key in self.assessments or key in self.retired_checks:
            return True
        identified = any(field in source.receipt and row.get(field) == source.receipt[field] for field in review.RECEIPT_IDS)
        return identified and not release.passed(row.get(name))

    def match_turn(self, owner: Any, turn_id: str, context: review.Context) -> Turn | None:
        if turn_id:
            ident = self.turn_aliases.get(turn_id, turn_id)
            if ident in self.turns:
                return self.turns[ident]
        candidates = [
            item for item in self.turns.values()
            if not item.finished and not (turn_id and item.request.turn) and item.context.matches(context)
        ]
        if len(candidates) > 1:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        turn = candidates[0] if candidates else None
        previous = self.turns.get(getattr(owner, "_true_moa_implicit_id", ""))
        if previous and previous is not turn and not previous.finished and not previous.request.turn:
            previous.finish()
        if not turn:
            return None
        owning_release = self.active_release is not None and self.active_release.turn_identity == turn.identity
        if not owning_release and context.completed_repeats > turn.context.completed_repeats:
            turn.finish()
            return None
        if turn_id:
            self.turn_aliases[turn_id] = turn.identity
            turn.request = replace(turn.request, turn=turn_id)
        return turn

    @staticmethod
    def _bits(key: str) -> list[int]:
        return [int(key[i:i + 5], 16) for i in range(0, 20, 5)]

    def _retire_key_bloom(self, key: str) -> None:
        if not key or len(key) < 20:
            return
        if not self.retired_keys:
            self.retired_keys = bytearray(1 << 17)
        for bit in self._bits(key):
            self.retired_keys[bit // 8] |= 1 << (bit % 8)

    def _remember_seen_content(self, content: str, revision: int, key: str = "") -> None:
        if not content:
            return
        if content in self.seen_content:
            if key and content not in self.seen_content_keys:
                self.seen_content_keys[content] = key
            return
        self.seen_content[content] = revision
        if key:
            self.seen_content_keys[content] = key
        while len(self.seen_content) > _MAX_EVIDENCE:
            old_content, _ = self.seen_content.popitem(last=False)
            self.seen_content_keys.pop(old_content, None)
            self._retire_key_bloom(old_content)

    def _referenced_event_ids(self) -> set[int]:
        refs = {item.event_id for item in self.assessments.values()}
        refs.update(item.approval_event_id for item in self.assessments.values() if item.approval_event_id)
        refs.update(self.retired_checks.values())
        for turn in self.turns.values():
            refs.update(src.event_id for src in turn.releases.values() if src.event_id)
            if turn.proof_floor_id:
                refs.add(turn.proof_floor_id)
        return refs

    def _remember(self, key: str, event: ToolResult) -> None:
        self.evidence[key] = event
        if len(self.evidence) <= _MAX_EVIDENCE:
            return
        old_key, old = self.evidence.popitem(last=False)
        self._retire_key_bloom(old_key)
        old_rank = self.rank(old.event_id)
        if old.failed:
            for turn in self.turns.values():
                if not old.turn or turn.identity == old.turn:
                    if not turn.proof_floor_id or old_rank > self.rank(turn.proof_floor_id):
                        turn.proof_floor_id = old.event_id
        referenced = self._referenced_event_ids()
        if old.event_id not in referenced:
            children = self.causal_edges.pop(old.event_id, set())
            live_children = {c for c in children if c in self.live_nodes and c != old.event_id}
            parents: list[int] = []
            for parent, targets in list(self.causal_edges.items()):
                if old.event_id in targets:
                    targets.discard(old.event_id)
                    if parent in self.live_nodes and parent != old.event_id:
                        parents.append(parent)
                    if not targets:
                        del self.causal_edges[parent]
            for parent in parents:
                if live_children:
                    self.causal_edges.setdefault(parent, set()).update(c for c in live_children if c != parent)
            self.live_nodes.discard(old.event_id)
            self.causal_rank.pop(old.event_id, None)
            self.evicted_floor_rank = max(self.evicted_floor_rank, old_rank)
            if self.causal_rank and min(self.causal_rank.values()) <= self.evicted_floor_rank:
                self._recompute_ranks()

    def was_retired(self, key: str) -> bool:
        if not key or len(key) < 20 or not self.retired_keys:
            return False
        return all(self.retired_keys[bit // 8] & (1 << (bit % 8)) for bit in self._bits(key))

    def evidence_for(self, key: str) -> ToolResult | None:
        event = self.evidence.get(key)
        if event is None and self.was_retired(key):
            return next((item.approval for item in self.assessments.values() if item.approval and item.approval.key == key), None)
        return event

    def reconcile_event_turn(self, event: ToolResult, turn_identity: str) -> None:
        if not turn_identity:
            return
        if not event.turn:
            event.turn = turn_identity
        items = self.pending_reconciliations.pop(event.event_id, None)
        if not items:
            return
        turn = self.turns.get(turn_identity)
        extra = turn.totals() if turn else {}
        for pending in items:
            if turn_identity == pending.event_turn:
                self.findings[pending.issue] = pending.resolved
                report.event(
                    "strategic_review", turn=uuid.uuid4().hex, task=turn_identity, preset=pending.preset_name,
                    stage="after_release", outcome="UNCONFIRMED", reason="REVOKED_EVIDENCE",
                    revoked_count=1, revoked_id=pending.resolution_id, **extra,
                )

    def observe_live_idless(
        self, turn_identity: str, content: str, row: dict[str, Any], *,
        failed: bool = False, revoked: bool = False, provenance: str = "advisory_only",
    ) -> ToolResult:
        eid = self.alloc_event_id()
        key = review.digest(["idless", self.revision, eid, content])
        event = ToolResult(eid, turn_identity, self.revision, key, content=content, provenance=provenance)
        self._remember(key, event)
        if content:
            self.live_idless_witness.pop(content, None)
            self.live_idless_witness[content] = event
            while len(self.live_idless_witness) > 512:
                self.live_idless_witness.popitem(last=False)
            self._remember_seen_content(content, self.revision, key)
        if any(k in row for k in review.CHECK_FIELDS):
            event.scope = release.failure_scope(row)
        if failed or release.failed_check(row):
            event.failed = True
            event.scope = event.scope or release.failure_scope(row)
        if revoked and not event.revoked:
            event.revoked = True
            event.failed = True
        self.evidence_gen += 1
        return event

    def observe(
        self, key: str, turn_identity: str, content: str, row: dict[str, Any], *,
        failed: bool = False, revoked: bool = False, provenance: str = "advisory_only",
    ) -> ToolResult:
        event = self.evidence_for(key)
        if event is None:
            if self.was_retired(key):
                return ToolResult(0, turn_identity, self.revision, key, failed=True, revoked=True, provenance=provenance)
            event = ToolResult(self.alloc_event_id(), turn_identity, self.revision, key, provenance=provenance)
            self._remember(key, event)
        if not event.turn and turn_identity:
            self.reconcile_event_turn(event, turn_identity)
        if content:
            event.content = event.content or content
            if event.content != content:
                failed = True
                revoked = True
                if event.scope:
                    incoming = release.failure_scope(row)
                    event.scope = {k: v for k, v in event.scope.items() if incoming.get(k) == v}
            self._remember_seen_content(content, event.revision, key)
        if event.scope is None and any(k in row for k in review.CHECK_FIELDS):
            event.scope = release.failure_scope(row)
        if failed or release.failed_check(row):
            event.failed = True
            event.scope = event.scope or release.failure_scope(row)
        if revoked and not event.revoked:
            event.revoked = True
            event.failed = True
            self.evidence_gen += 1
            for check, assessment in list(self.assessments.items()):
                if assessment.approval is event:
                    self.withdraw(check, assessment)
        return event

    def withdraw(self, key: tuple[str, str], assessment: Assessment, *, measurement: ToolResult | None = None) -> None:
        event = assessment.approval
        if event is None:
            return
        issue = review.digest(key)
        self.reviews.pop(issue, None)
        self.key_gen[key] = self.key_gen.get(key, 0) + 1
        self.evidence_gen += 1
        turn = self.turns.get(event.turn)
        fields = dict(task=turn.identity, preset=turn.request.preset.name, **turn.totals()) if turn else {}

        same_or_earlier = (
            measurement is None
            or self.rank(measurement.event_id) <= self.rank(event.event_id)
            or measurement.key in (measurement.content, event.key)
        )
        same_turn = (not same_or_earlier) and bool(measurement and measurement.turn) and (measurement is not None and measurement.turn == event.turn)
        deferred = (not same_or_earlier) and (measurement is not None and not measurement.turn)

        previous: dict[str, Any] | None = None
        if same_or_earlier or same_turn:
            previous = assessment.resolved
            if previous:
                self.findings[issue] = previous
        elif deferred and assessment.resolved and assessment.resolution_id and measurement is not None:
            self.pending_reconciliations.setdefault(measurement.event_id, []).append(
                PendingReconciliation(
                    issue=issue,
                    event_turn=event.turn,
                    resolved=assessment.resolved,
                    resolution_id=assessment.resolution_id,
                    preset_name=turn.request.preset.name if turn else "",
                    task_identity=turn.identity if turn else event.turn,
                )
            )

        identity = release.receipt_identity(assessment.result)
        assessment.result = dict(identity, true_moa_review="after_release", verdict="UNCONFIRMED", reason="REVOKED_EVIDENCE")
        assessment.needs_retest = True
        assessment.approval = None
        assessment.approval_event_id = 0
        res_id = assessment.resolution_id
        assessment.resolved = None
        assessment.resolution_id = ""
        report.event(
            "strategic_review", turn=uuid.uuid4().hex, stage="after_release", outcome="UNCONFIRMED",
            reason="REVOKED_EVIDENCE", revoked_count=int(bool(previous)),
            revoked_id=res_id if previous else "", **fields,
        )

    def trim_assessments(self) -> None:
        if len(self.assessments) <= _ASSESSMENT_WINDOW:
            return
        tracked = {key for turn in self.turns.values() for key in turn.tracked}
        for key in list(self.assessments)[:-_ASSESSMENT_WINDOW]:
            if key in tracked and self.assessments[key].resolved:
                continue
            self.retired_checks[key] = self.assessments.pop(key).event_id
        if len(self.retired_checks) > _MAX_EVIDENCE:
            oldest = min((self.rank(item.event_id) for item in self.evidence.values()), default=self.evicted_floor_rank)
            self.retired_checks = {k: eid for k, eid in self.retired_checks.items() if self.rank(eid) >= oldest}


@dataclass
class Turn:
    request: routes.Request
    config: dict[str, Any]
    group: Session
    context: review.Context
    owner_ref: weakref.ref[Any] | None = None
    explicit: bool = False
    releases: OrderedDict[str, release.Confirmed] = field(default_factory=OrderedDict)
    completed_calls: set[str] = field(default_factory=set)
    finished: bool = False
    proof_floor_id: int = 0
    tracked: list[tuple[str, str]] = field(default_factory=list)
    results: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    latest: dict[str, Any] = field(default_factory=dict)
    claims: dict[str, int] = field(default_factory=dict)
    in_flight: int = 0
    in_flight_flights: dict[str, tuple[str, threading.Event, dict[str, Any]]] = field(default_factory=dict)
    calls: int = 0
    simulated: int = 0
    revision: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    measured: int = 0
    cost: Decimal = Decimal(0)
    priced: int = 0
    identity: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def lock(self) -> Any:
        return self.group.lock

    @property
    def key(self) -> str:
        return self.identity

    @property
    def remaining(self) -> int:
        return max(0, self.config["advisor_budget"] - self.calls - self.simulated - sum(self.claims.values()))

    def reserve(self, claim_id: str, slots: int) -> bool:
        if slots < 0 or slots > self.remaining:
            return False
        if slots > 0:
            self.claims[claim_id] = slots
        return True

    def consume(self, claim_id: str, slots: int) -> bool:
        held = self.claims.get(claim_id, 0)
        used = min(slots, held)
        extra = slots - used
        if extra > self.remaining:
            return False
        if used:
            left = held - used
            if left:
                self.claims[claim_id] = left
            else:
                self.claims.pop(claim_id, None)
        self.calls += slots
        return True

    def release_claim(self, claim_id: str) -> None:
        if claim_id:
            self.claims.pop(claim_id, None)

    def remaining_for(self, claim_id: str) -> int:
        with self.lock:
            return self.remaining + self.claims.get(claim_id, 0)

    def bind_evidence(self, context: review.Context) -> None:
        if self.context is not context and self.context.matches(context):
            context.key = self.context.key
            context.message_id = context.message_id or self.context.message_id
            context.completed_repeats = max(context.completed_repeats, self.context.completed_repeats)
        last_idless: dict[str, int] = {}
        for idx, row in enumerate(context.checks):
            if not row.get("source"):
                last_idless[row["result_digest"]] = idx
        observed: list[tuple[dict[str, Any], ToolResult]] = []
        for idx, row in enumerate(context.checks):
            source = row.get("source") or ""
            content = row["result_digest"]
            prov = str(row.get("provenance") or "advisory_only")
            row_failed = bool(row.get("failed"))
            row_revoked = bool(row.get("revoked"))
            if source:
                event = self.group.observe(
                    review.check_key(row), self.identity, content, row,
                    failed=row_failed, revoked=row_revoked, provenance=prov,
                )
            else:
                witness = self.group.live_idless_witness.get(content) if idx == last_idless.get(content) else None
                if witness is not None and witness.revision == self.group.revision:
                    event = witness
                    self.group.reconcile_event_turn(event, self.identity)
                    if row_failed:
                        event.failed = True
                        event.scope = event.scope or release.failure_scope(row)
                    if row_revoked and not event.revoked:
                        event.revoked = True
                        event.failed = True
                elif content not in self.group.seen_content and not self.group.was_retired(content):
                    event = self.group.observe(
                        content, self.identity, content, row,
                        failed=row_failed, revoked=row_revoked, provenance=prov,
                    )
                else:
                    existing = self.group.evidence_for(content)
                    orig_key = self.group.seen_content_keys.get(content, "")
                    if existing is None and orig_key:
                        existing = self.group.evidence_for(orig_key)
                    if existing is not None:
                        event = existing
                        self.group.reconcile_event_turn(event, self.identity)
                        if row_failed:
                            event.failed = True
                            event.scope = event.scope or release.failure_scope(row)
                        if row_revoked and not event.revoked:
                            event.revoked = True
                            event.failed = True
                    else:
                        old_rev = self.group.seen_content.get(content, -1)
                        retired = self.group.was_retired(content) or (bool(orig_key) and self.group.was_retired(orig_key))
                        event = ToolResult(0, self.identity, old_rev, content, failed=retired or row_failed, revoked=retired, content=content, provenance=prov)
            row["_bound_key"] = event.key
            if row.get("provenance") == "advisory_only" and event.provenance in ("verified_runner", "structured_ci"):
                row["provenance"] = event.provenance
            observed.append((row, event))

        confirmed_by_call = {src.call_id: src for src in self.confirmed().values() if src.call_id and src.event_id}
        timeline: list[tuple[int, int, dict[str, Any] | None, ToolResult | None]] = []
        seen_positions: set[int] = set()
        for src_call_id, src in confirmed_by_call.items():
            pos = context.positions.get(src_call_id)
            if pos is not None:
                timeline.append((pos, src.event_id, None, None))
                seen_positions.add(pos)
        for row, event in observed:
            pos = int(row["position"])
            if not event.event_id or pos in seen_positions:
                continue
            timeline.append((pos, event.event_id, row, event))
        timeline.sort(key=lambda item: item[0])

        prev_pos = -1
        prev_eid = 0
        new_fails_in_view: list[int] = []
        for pos, eid, t_row, t_event in timeline:
            if prev_eid and pos > prev_pos and eid != prev_eid:
                spliced = (
                    [
                        f_eid for f_eid in new_fails_in_view
                        if f_eid > eid and (f_eid == prev_eid or self.group._reachable(f_eid, prev_eid))
                    ]
                    if t_event is not None and t_event.seen_in_transcript and not t_event.failed
                    else []
                )
                if spliced:
                    cycle_rejected = False
                    for f_eid in spliced:
                        if not self.group.add_causal_edge(eid, f_eid):
                            cycle_rejected = True
                    if cycle_rejected:
                        if t_row is not None:
                            t_row["invalid"] = True
                            t_row["failed"] = True
                        continue
                    prev_pos = pos
                    prev_eid = eid
                    continue
                if not self.group.add_causal_edge(prev_eid, eid):
                    if t_row is not None:
                        t_row["invalid"] = True
                        t_row["failed"] = True
                    continue
            if t_event is not None and t_event.failed and not t_event.seen_in_transcript:
                new_fails_in_view.append(eid)
            prev_pos = pos
            prev_eid = eid

        for row, event in observed:
            if event.event_id:
                event.seen_in_transcript = True
            row["event_id"] = event.event_id
            row["order"] = self.group.rank(event.event_id)
            if event.revoked or not event.event_id:
                row.update(failed=True, invalid=True, revoked=True)
        self.context = context

    def fresh_checks(self) -> list[dict[str, Any]]:
        turn_id = self.identity
        floor_rank = self.group.rank(self.proof_floor_id) if self.proof_floor_id else -1
        by_key: dict[str, tuple[int, dict[str, Any]]] = {}
        for event in self.group.evidence.values():
            if event.failed and event.scope and event.revision == self.group.revision and event.turn in ("", turn_id):
                rank = self.group.rank(event.event_id)
                by_key[event.key] = (rank, dict(event.scope, order=rank, event_id=event.event_id))
        for row in self.context.checks:
            bound_key = row.get("_bound_key") or review.check_key(row)
            bound_event = self.group.evidence.get(bound_key)
            if not bound_event or bound_event.turn != turn_id or bound_event.revision != self.group.revision:
                continue
            rank = self.group.rank(bound_event.event_id)
            if rank <= floor_rank:
                continue
            if bound_event.failed:
                if bound_event.key not in by_key:
                    by_key[bound_event.key] = (rank, dict(row, failed=True, order=rank, event_id=bound_event.event_id))
                continue
            if bound_event.key in by_key:
                continue
            row_prov = row.get("provenance")
            eff_prov = bound_event.provenance if (row_prov == "advisory_only" and bound_event.provenance in ("verified_runner", "structured_ci")) else row_prov
            by_key[bound_event.key] = (rank, dict(row, provenance=eff_prov, order=rank, event_id=bound_event.event_id))
        return [row for _, row in sorted(by_key.values(), key=lambda item: item[0])]

    def finish(self, *, from_session_close: bool = False) -> None:
        self.finished = True
        claim = self.group.active_release
        if claim is not None and claim.turn_identity == self.identity:
            self.release_claim(claim.post_claim_id)
            if claim.after_required and not from_session_close:
                self.record_status("UNCONFIRMED", "TURN_END", claim.target)
            self.group.active_release = None
        if not from_session_close and not any(not t.finished for t in self.group.turns.values()):
            self.group.flush_pending_reconciliations(self.identity)
        self.results.clear()
        self.owner_ref = None
        self.context = review.context([], str)
        self.tracked.clear()
        self.group.trim_assessments()
        self.latest = {}

    def record_status(self, verdict: str, reason: str, target: str = "") -> None:
        self.latest = {"true_moa_review": "after_release", "verdict": verdict, "reason": reason}
        if target:
            self.latest["target"] = target
        report.event(
            "strategic_review", turn=uuid.uuid4().hex, task=self.identity, preset=self.request.preset.name,
            stage="after_release", outcome=verdict, reason=reason, **self.totals(),
        )

    def totals(self) -> dict[str, Any]:
        return dict(
            self.usage, task_calls=self.calls, task_priced=self.priced, task_usage_calls=self.measured,
            task_cost_usd=str(self.cost) if self.priced else None,
        )

    def unconfirmed(self, reason: str) -> None:
        claim = self.group.active_release
        target = ""
        if claim is not None and claim.turn_identity == self.identity:
            target = claim.target
            self.release_claim(claim.post_claim_id)
            self.group.active_release = None
        self.record_status("UNCONFIRMED", reason, target)

    def refresh(self) -> None:
        if self.finished or self.group.closed:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        cfg = state.for_preset(self.request.preset.name)
        self.group.expire_release(review_enabled=cfg["review_after_release"], preset_name=self.request.preset.name)
        if not cfg["enabled"] or cfg["advisor_mode"] != "strategic" or cfg["simulate_advisor"] != self.config["simulate_advisor"]:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        if self.request.policy != decisions._policy(cfg):
            updated = routes.Request.capture(routes.host_config(), self.request.preset, cfg, None)
            if self.request.signature != updated.signature or decisions.invalid_preset(cfg, updated.preset.advisors, updated.preset.values["aggregator"]):
                raise MoaReferenceOutage(("policy_changed",), 0, 0)
            self.request = routes.Request(updated.preset, updated.policy, updated.signature, self.request.turn)
            self.config = cfg
        self.request.verify()

    @staticmethod
    def check_name(name: str) -> str | int:
        return json.loads(name[4:]) if name.startswith("log:") else name

    def current_assessments(self) -> list[dict[str, Any]]:
        rows: dict[int, dict[str, Any]] = {}
        for key in self.tracked:
            if key not in self.group.assessments:
                continue
            result = self.group.assessments[key].result
            if id(result) not in rows:
                rows[id(result)] = dict(result, checks=[])
                rows[id(result)].pop("_review_id", None)
                rows[id(result)].pop("remaining", None)
            name = key[1]
            rows[id(result)]["checks"].append(self.check_name(name))
        return list(rows.values())

    def confirmed(self) -> dict[str, release.Confirmed]:
        sources: dict[str, release.Confirmed] = {}
        for turn in self.group.turns.values():
            if turn.request.signature == self.request.signature:
                sources.update(turn.releases)
        return sources

    def consult(
        self,
        stage: str,
        details: dict[str, Any],
        *,
        agent: Any = None,
        reserved_claim_id: str = "",
        release_op: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        source_key: str = "",
        source_event_id: int = 0,
        batch_key_gens: dict[tuple[str, str], int] | None = None,
        batch_events: dict[str, tuple[ToolResult, bool]] | None = None,
        on_commit: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if _active.get():
            raise MoaReferenceOutage(("review_recursion",), 0, 0)
        token = _active.set(True)
        try:
            return self._consult_unlocked(
                stage, dict(details), agent=agent, reserved_claim_id=reserved_claim_id,
                release_op=release_op, expected_revision=expected_revision, source_key=source_key,
                source_event_id=source_event_id, batch_key_gens=batch_key_gens,
                batch_events=batch_events, on_commit=on_commit,
            )
        finally:
            _active.reset(token)

    def _consult_unlocked(
        self,
        stage: str,
        details: dict[str, Any],
        *,
        agent: Any,
        reserved_claim_id: str,
        release_op: dict[str, Any] | None,
        expected_revision: int | None,
        source_key: str,
        source_event_id: int,
        batch_key_gens: dict[tuple[str, str], int] | None,
        batch_events: dict[str, tuple[ToolResult, bool]] | None,
        on_commit: Callable[[dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        module = importlib.import_module(runtime.MOA_MODULE)
        post = stage == "after_release"

        while True:
            with self.lock:
                owner = self.owner_ref() if self.owner_ref else None
                eff_agent = agent
                if eff_agent is None:
                    self.refresh()
                    active_agent = getattr(owner, "_agent", None)
                    if routes.turn_id(active_agent) == self.request.turn:
                        eff_agent = active_agent
                else:
                    if self.finished or self.group.closed:
                        raise MoaReferenceOutage(("policy_changed",), 0, 0)
                    self.request.verify(eff_agent)
                if post and not self.config["review_after_release"]:
                    raise MoaReferenceOutage(("policy_changed",), 0, 0)

                preset = self.request.preset
                snap_seal = self.request.seal()
                snap_config = dict(self.config)
                snap_revision = self.revision
                snap_evidence_gen = self.group.evidence_gen
                snap_fresh = self.fresh_checks() if stage in ("before_release", "risk") else []
                if stage == "before_release" and release_op is not None:
                    eligible_now = (
                        bool(release.checks(release_op, snap_fresh))
                        if release_op.get("kind") == "structured"
                        else not release.has_unresolved_failure(release_op, snap_fresh)
                    )
                    if (expected_revision is not None and snap_revision != expected_revision) or not eligible_now:
                        stale_pre = {
                            "true_moa_review": stage,
                            "verdict": "NEED_EVIDENCE",
                            "reason": "STALE_EVIDENCE",
                            "remaining": self.remaining,
                        }
                        self.latest = stale_pre
                        return stale_pre
                snap_fresh_digest = review.digest(snap_fresh) if stage in ("before_release", "risk") else ""
                snap_key_gens = dict(batch_key_gens) if batch_key_gens is not None else {}
                snap_batch_events = dict(batch_events) if batch_events is not None else {}

                local_details = dict(details)
                observations = list(self.context.observations)
                if post or stage in ("repeated_failure", "contradiction"):
                    incidents = local_details.pop("incidents", None)
                    if incidents is None:
                        incidents = self.context.incident_group(stage)
                    observations = sorted(incidents[:4])
                    if incidents:
                        local_details = dict(local_details, group=review.digest(sorted(incidents)), omitted_results=max(0, len(incidents) - 4))
                privacy = module._moa_privacy_mode(routes.host_config().get("moa"))
                redact = module._redact_reference_text if privacy == "full" else None
                payload = review.packet(stage, self.context.task, observations, local_details, redact)

                failed: set[str] = set()
                if post:
                    inputs, failed = release.review_inputs(local_details, snap_seal)
                    known = self.group.reviews
                    changed = {key: value for key, value in inputs.items() if key not in known or known[key][0] != value}
                    if not changed and inputs:
                        cached = max((known[key][1] for key in inputs), key=_assessment_priority)
                        self.latest = dict(cached, remaining=self.remaining)
                        if on_commit is not None:
                            on_commit(self.latest)
                        return dict(self.latest)
                    flight_key = review.digest(["post", sorted(changed)])
                    flight_fp = review.digest([snap_seal, sorted(changed.items())])
                else:
                    subject = local_details.get("fingerprint") or local_details.get("group") or self.context.key
                    if local_details.get("question"):
                        subject = release.consultation_subject(local_details)
                    issue = review.digest([stage, subject, local_details.get("target"), local_details.get("scope")])
                    rev = self.revision if stage in ("before_release", "risk") else 0
                    fingerprint = review.digest([snap_seal, stage, payload, local_details, rev])
                    previous_result = self.results.get(issue)
                    if previous_result and previous_result[0] == fingerprint:
                        self.latest = dict(previous_result[1], remaining=self.remaining)
                        if on_commit is not None:
                            on_commit(self.latest)
                        return dict(self.latest)
                    changed = {issue: fingerprint}
                    flight_key = issue
                    flight_fp = fingerprint

                existing_flight = self.in_flight_flights.get(flight_key)
                if existing_flight is not None:
                    existing_fp, wait_event, wait_box = existing_flight
                else:
                    wait_event = None
                    done_event = threading.Event()
                    result_box: dict[str, Any] = {}
                    self.in_flight_flights[flight_key] = (flight_fp, done_event, result_box)

                    count = len(preset.advisors)
                    estimate = (len(review.SYSTEM.encode()) + len(payload.encode()) + 3) // 4 * count
                    held_reserved = self.claims.get(reserved_claim_id, 0) if reserved_claim_id else 0
                    available = self.remaining + held_reserved
                    consult_claim_id = f"consult:{uuid.uuid4().hex}"
                    fast_outcome: ReviewOutcome | None = None
                    if len(self.group.findings.keys() | changed.keys()) > 64:
                        fast_outcome = ReviewOutcome("UNAVAILABLE", "", [], 0, 0, estimate)
                    elif count > available:
                        fast_outcome = ReviewOutcome("BUDGET", "", [], 0, 0, estimate)
                    elif snap_config["simulate_advisor"]:
                        self.simulated += count
                        fast_outcome = ReviewOutcome("SIMULATED", "", [], 0, 0, estimate, simulated=True)
                    else:
                        from_reserved = min(count, held_reserved)
                        if from_reserved:
                            left_res = held_reserved - from_reserved
                            if left_res:
                                self.claims[reserved_claim_id] = left_res
                            else:
                                self.claims.pop(reserved_claim_id, None)
                        self.claims[consult_claim_id] = count
                        self.in_flight += 1
                        self.group.in_flight += 1
                    initial_calls = self.calls
                    break

            assert wait_event is not None
            wait_event.wait()
            with self.lock:
                if self.finished or self.group.closed:
                    raise MoaReferenceOutage(("policy_changed",), 0, 0)
                if existing_fp == flight_fp and "result" in wait_box:
                    if stage == "before_release" and release_op is not None:
                        now_fresh = self.fresh_checks()
                        eligible_wait = (
                            bool(release.checks(release_op, now_fresh))
                            if release_op.get("kind") == "structured"
                            else not release.has_unresolved_failure(release_op, now_fresh)
                        )
                        if (
                            (expected_revision is not None and self.revision != expected_revision)
                            or not eligible_wait
                            or review.digest(now_fresh) != snap_fresh_digest
                        ):
                            stale_wait = {
                                "true_moa_review": stage,
                                "verdict": "NEED_EVIDENCE",
                                "reason": "STALE_EVIDENCE",
                                "remaining": self.remaining,
                            }
                            self.latest = stale_wait
                            return stale_wait
                    committed = dict(wait_box["result"])
                    committed["remaining"] = self.remaining
                    if on_commit is not None and not committed.get("_stale"):
                        on_commit(committed)
                    return committed

        run = uuid.uuid4().hex
        started = time.monotonic()
        dispatched_in_flight = fast_outcome is None
        review_emitted = False
        try:
            if fast_outcome is not None:
                outcome = fast_outcome
            else:
                outcome = self._dispatch_phase2(
                    module=module, payload=payload, run=run, agent=eff_agent, owner=owner, stage=stage,
                    snap_config=snap_config, preset=preset, privacy=privacy, failed=failed,
                    consult_claim_id=consult_claim_id, estimate=estimate,
                )

            with self.lock:
                if outcome.error_policy_changed or self.finished or self.group.closed or self.request.seal() != snap_seal:
                    raise MoaReferenceOutage(("policy_changed",), 0, 0)
                self.request.verify(eff_agent)
                if post and not self.config["review_after_release"]:
                    raise MoaReferenceOutage(("policy_changed",), 0, 0)

                if stage in ("before_release", "risk") and self.group.evidence_gen != snap_evidence_gen:
                    now_fresh = self.fresh_checks()
                    now_fresh_digest = review.digest(now_fresh)
                    eligible = True
                    if stage == "before_release" and release_op is not None:
                        if release_op.get("kind") == "structured":
                            eligible = bool(release.checks(release_op, now_fresh))
                        else:
                            eligible = not release.has_unresolved_failure(release_op, now_fresh)
                    if (not eligible) or now_fresh_digest != snap_fresh_digest or self.revision != snap_revision:
                        stale_result = {
                            "true_moa_review": stage,
                            "verdict": "NEED_EVIDENCE",
                            "reason": "STALE_EVIDENCE",
                            "remaining": self.remaining,
                        }
                        report.event(
                            "strategic_review", turn=run, task=self.identity, preset=preset.name, stage=stage,
                            outcome="NEED_EVIDENCE", reason="STALE_EVIDENCE", advisor_verdict=outcome.advisor_verdict,
                            calls=outcome.calls_spent, remaining=self.remaining, resolved=False, opened=False,
                            resolved_count=0, resolved_ids=[], opened_count=0, **self.totals(),
                            elapsed_ms=outcome.elapsed_ms, estimated_input_tokens=outcome.estimated_input_tokens,
                        )
                        review_emitted = True
                        self.latest = stale_result
                        return stale_result

                if post:
                    source_ok = (not source_key) or (source_key in self.confirmed())
                    gens_ok = all(self.group.key_gen.get(k, 0) == gen for k, gen in snap_key_gens.items())
                    events_ok = all(
                        not ev.revoked
                        and (not source_event_id or source_event_id not in ev.before_receipt_ids)
                        and (was_failed or not ev.failed)
                        for ev, was_failed in snap_batch_events.values()
                    )
                    if not source_ok or not gens_ok or not events_ok:
                        stale_post = {
                            "true_moa_review": "after_release",
                            "verdict": "UNCONFIRMED",
                            "reason": "STALE_EVIDENCE",
                            "_stale": True,
                            "remaining": self.remaining,
                        }
                        report.event(
                            "strategic_review", turn=run, task=self.identity, preset=preset.name, stage=stage,
                            outcome="UNCONFIRMED", reason="STALE_EVIDENCE", advisor_verdict=outcome.advisor_verdict,
                            calls=outcome.calls_spent, remaining=self.remaining, resolved=False, opened=False,
                            resolved_count=0, resolved_ids=[], opened_count=0, **self.totals(),
                            elapsed_ms=outcome.elapsed_ms, estimated_input_tokens=outcome.estimated_input_tokens,
                        )
                        review_emitted = True
                        return stale_post

                result: dict[str, Any] = {"true_moa_review": stage, "verdict": outcome.verdict}
                if post:
                    result.update(release.receipt_identity(local_details["observed"]))
                if outcome.simulated:
                    result["estimated_input_tokens"] = outcome.estimated_input_tokens
                elif outcome.votes or outcome.verdict not in ("UNAVAILABLE", "BUDGET", "INVALID"):
                    result["reviews"] = outcome.votes
                result["remaining"] = self.remaining

                opened = 0
                resolved_ids: list[str] = []
                objection = result["verdict"] in ("BLOCK", "REVISE")
                affected = changed.keys() & failed if objection and failed else changed.keys()
                approved = outcome.advisor_verdict == "APPROVE" and result["verdict"] == "NEED_EVIDENCE"
                passed_result = dict(result, verdict="APPROVE") if approved else result
                for key in affected:
                    if passed_result["verdict"] == "APPROVE" and key not in failed and key in self.group.findings:
                        del self.group.findings[key]
                        resolved_ids.append(review.digest([run, key]))
                    elif objection:
                        opened += int(key not in self.group.findings)
                        self.group.findings[key] = result
                if post and resolved_ids:
                    passed_result["_review_id"] = run
                report.event(
                    "strategic_review", turn=run, task=self.identity, preset=preset.name, stage=stage,
                    outcome=result["verdict"], advisor_verdict=outcome.advisor_verdict, calls=outcome.calls_spent,
                    remaining=self.remaining, resolved=bool(resolved_ids), opened=bool(opened),
                    resolved_count=len(resolved_ids), resolved_ids=resolved_ids, opened_count=opened,
                    **self.totals(), elapsed_ms=outcome.elapsed_ms, estimated_input_tokens=outcome.estimated_input_tokens,
                )
                review_emitted = True
                self.latest = result
                if post:
                    for key in changed:
                        self.group.reviews.pop(key, None)
                if result["verdict"] not in ("UNAVAILABLE", "BUDGET", "INVALID"):
                    if post:
                        for key in affected:
                            self.group.reviews[key] = (changed[key], result if key in failed else passed_result)
                            self.group.reviews.move_to_end(key)
                            if len(self.group.reviews) > 64:
                                self.group.reviews.popitem(last=False)
                    else:
                        self.cache_result(issue, fingerprint, result)
                if on_commit is not None:
                    on_commit(result)
                result_box["result"] = dict(result)
                return result
        except BaseException:
            if dispatched_in_flight and not review_emitted:
                with self.lock:
                    self.release_claim(consult_claim_id)
                    calls_spent = self.calls - initial_calls
                    rem = self.remaining
                    totals = self.totals()
                report.event(
                    "strategic_review", turn=run, task=self.identity, preset=preset.name, stage=stage,
                    outcome="UNAVAILABLE", advisor_verdict="", calls=calls_spent,
                    remaining=rem, resolved=False, opened=False,
                    resolved_count=0, resolved_ids=[], opened_count=0,
                    **totals, elapsed_ms=round((time.monotonic() - started) * 1000), estimated_input_tokens=estimate,
                )
            raise
        finally:
            with self.lock:
                if dispatched_in_flight:
                    self.in_flight = max(0, self.in_flight - 1)
                    self.group.in_flight = max(0, self.group.in_flight - 1)
                    self.release_claim(consult_claim_id)
                cur_flight = self.in_flight_flights.get(flight_key)
                if cur_flight is not None and cur_flight[1] is done_event:
                    del self.in_flight_flights[flight_key]
                done_event.set()

    def _dispatch_phase2(
        self,
        *,
        module: Any,
        payload: str,
        run: str,
        agent: Any,
        owner: Any,
        stage: str,
        snap_config: dict[str, Any],
        preset: routes.Preset,
        privacy: str,
        failed: set[str],
        consult_claim_id: str,
        estimate: int,
    ) -> ReviewOutcome:
        started = time.monotonic()
        with self.lock:
            initial_calls = self.calls
        count = len(preset.advisors)
        advisor_verdict = ""
        votes: list[dict[str, str]] = []
        verdict = "UNAVAILABLE"
        error_policy_changed = False
        try:
            responses = self._dispatch(module, payload, run, agent, owner, stage, snap_config, preset, consult_claim_id)
            malformed = False
            for _, text, _ in responses:
                if not module._is_failed_reference(text):
                    try:
                        votes.append(review.parse(text))
                    except ValueError:
                        malformed = True
            verdict = max((vote["verdict"] for vote in votes), key=review.PRIORITY.index, default="INVALID")
            if verdict != "BLOCK" and (malformed or len(votes) < decisions._required_healthy_count(snap_config, count)):
                rem = self.remaining_for(consult_claim_id)
                verdict = "BUDGET" if not malformed and rem == 0 else "INVALID"
            advisor_verdict = verdict
            if verdict == "APPROVE" and failed:
                verdict = "NEED_EVIDENCE"
            if privacy == "full":
                votes = [{k: module._redact_reference_text(v) for k, v in vote.items()} for vote in votes]
        except ValueError:
            verdict = "INVALID"
        except MoaReferenceOutage as exc:
            if "policy_changed" in exc.labels:
                error_policy_changed = True
            elif self.remaining_for(consult_claim_id) == 0:
                verdict = "BUDGET"
        with self.lock:
            calls_spent = self.calls - initial_calls
        return ReviewOutcome(
            verdict=verdict,
            advisor_verdict=advisor_verdict,
            votes=votes,
            calls_spent=calls_spent,
            elapsed_ms=round((time.monotonic() - started) * 1000),
            estimated_input_tokens=estimate,
            error_policy_changed=error_policy_changed,
        )

    def _dispatch(
        self,
        module: Any,
        payload: str,
        run: str,
        agent: Any,
        owner: Any,
        stage: str,
        snap_config: dict[str, Any],
        preset: routes.Preset,
        consult_claim_id: str,
    ) -> list[tuple[str, str, Any]]:
        values = preset.values
        config = dict(snap_config, guard_empty_responses=True, concise_advisory=False, block_aggregator_fallback=True)
        if stage in ("before_release", "after_release", "risk"):
            config["max_elapsed_s"] = decisions.checkpoint_timeout(config["max_elapsed_s"])
        messages = [{"role": "user", "content": payload}]

        def account(outputs: list[tuple[str, str, Any]]) -> None:
            with self.lock:
                for _, _, accounting in outputs:
                    tokens = report.measured_usage(getattr(accounting, "usage", None))
                    self.measured += int(report.has_tokens(tokens))
                    for name, value in tokens.items():
                        key = "task_" + name
                        self.usage[key] = self.usage.get(key, 0) + value
                    price = report.known_price(getattr(accounting, "cost_status", None), getattr(accounting, "cost_usd", None))
                    if price:
                        self.priced += 1
                        self.cost += Decimal(price["cost_usd"])
            if owner is not None and hasattr(owner, "_fold_pending_accounting"):
                owner._fold_pending_accounting(*module._sum_reference_accounting(outputs))

        def batch(slots: list[dict[str, Any]]) -> list[tuple[str, str, Any]]:
            with self.lock:
                if not self.consume(consult_claim_id, len(slots)):
                    raise MoaReferenceOutage(("review_budget",), 0, 0)
            active = attempts.current_batch.get()
            assert active is not None and active.interrupted is not None
            record = active.interrupted

            def late(label: str, accounting: Any) -> None:
                if not record(label, accounting):
                    return
                account([(label, "", accounting)])
                with self.lock:
                    totals = self.totals()
                report.event("strategic_accounting", task=self.identity, turn=run, preset=preset.name, stage=stage, **totals)

            outputs = module._run_references_parallel(
                slots, messages, temperature=module._preset_temperature(values, "reference_temperature"),
                max_tokens=values.get("reference_max_tokens") or 800,
                reference_timeout=values.get("reference_timeout"), agent=agent, late_accounting_sink=late,
            )
            account([out for out in outputs if out[1] != fanout.INTERRUPTED_SENTINEL])
            return list(outputs)

        token = routes.pending.set(self.request)
        try:
            outputs, _, _ = fanout._run_gated_fanout(
                config=config, moa_loop=module, initial_slots=preset.advisors,
                aggregator=values["aggregator"], preset_name=preset.name, agent=agent,
                progress_owner=owner, run_batch=batch, ref_messages=messages, run_id=run,
                remaining_calls=lambda: self.remaining_for(consult_claim_id),
            )
            return outputs
        finally:
            routes.pending.reset(token)

    def cache_result(self, issue: str, fingerprint: str, result: dict[str, Any]) -> None:
        for turn in self.group.turns.values():
            prior = turn.results.get(issue)
            if turn is self or not prior:
                continue
            same = prior[0] == fingerprint and prior[1]["verdict"] == result["verdict"]
            if same:
                if result["verdict"] not in ("BLOCK", "REVISE"):
                    continue
                turn.results[issue] = (fingerprint, result)
            else:
                del turn.results[issue]
            if prior[1].get("reviews") and turn.latest.get("reviews") is prior[1]["reviews"]:
                turn.latest = result if same else {}
        self.results[issue] = (fingerprint, result)
        if len(self.results) > 64:
            del self.results[next(iter(self.results))]

    def assess(
        self,
        update: release.FollowUp,
        agent: Any = None,
        *,
        publication: bool = False,
        events: dict[int, ToolResult] | None = None,
        reserved_claim_id: str = "",
    ) -> None:
        source = update.source
        identity = release.receipt_identity(source.receipt)

        with self.lock:
            for name, eid in update.event_ids.items():
                key = source.key, name
                prior = self.group.assessments.get(key)
                if not prior or not prior.approval:
                    continue
                if name in update.invalid or name in update.errors or not release.passed(update.changes.get(name)):
                    failure = name not in update.invalid and optimize.negative_check(update.changes.get(name))
                    measurement = events.get(eid) if events and failure else None
                    self.group.withdraw(key, prior, measurement=measurement)
            prior_findings = self.group.findings.copy()
            named: list[str] = []
            other: list[str] = []
            cached_decisions: dict[str, dict[str, Any]] = {}
            for name in update.changes:
                key = source.key, name
                prior = self.group.assessments.get(key)
                if prior and prior.event_id == update.event_ids.get(name) and prior.needs_retest and name not in update.errors:
                    self.tracked.append(key)
                    continue
                if name.startswith("log:"):
                    named.append(name)
                else:
                    other.append(name)

            if named:
                fingerprints, _ = release.review_inputs(update.details(named), self.request.seal())
                pending_named = []
                for name in named:
                    issue = review.digest([source.key, name])
                    cached = self.group.reviews.get(issue)
                    if cached and cached[0] == fingerprints[issue]:
                        cached_decisions[name] = cached[1]
                    else:
                        pending_named.append(name)
                named = pending_named

            batches: list[list[str]] = []
            if publication and not update.changes and not update.invalid:
                batches.append([])
            while named or other:
                batches.append(other + named[:review.MAX_NAMED_CHECKS])
                other = []
                del named[:review.MAX_NAMED_CHECKS]

            def commit_names(names_to_commit: dict[str, dict[str, Any]], *, invalid_names: set[str] | None = None) -> None:
                inv = invalid_names or set()
                for name in sorted(names_to_commit):
                    key = source.key, name
                    self.tracked.append(key)
                    eid = update.event_ids.get(name, source.event_id or self.group.next_event_id)
                    prior = self.group.assessments.get(key)
                    result = names_to_commit[name]
                    issue = review.digest(key)
                    approval = prior.approval if prior else None
                    approval_eid = prior.approval_event_id if prior else 0
                    resolved = prior.resolved if prior else None
                    resolution_id = prior.resolution_id if prior else ""
                    if issue in self.group.findings:
                        approval = resolved = None
                        approval_eid = 0
                        resolution_id = ""
                    elif result["verdict"] == "APPROVE":
                        approval = events.get(eid) if events else None
                        approval_eid = approval.event_id if approval else 0
                        if issue in prior_findings:
                            resolved = prior_findings[issue]
                            resolution_id = review.digest([result["_review_id"], issue])
                    needs_retest = name in inv or name in update.errors or result.get("reason") == "GROUP_OBJECTION"
                    self.group.retired_checks.pop(key, None)
                    self.group.key_gen[key] = self.group.key_gen.get(key, 0) + 1
                    self.group.assessments[key] = Assessment(
                        eid, result, needs_retest, approval, approval_eid, resolved, resolution_id, update.changes.get(name),
                    )
                    self.group.assessments.move_to_end(key)
                self.group.trim_assessments()

            if cached_decisions:
                commit_names(cached_decisions)

        stale_aborted = False
        for batch in batches:
            with self.lock:
                if self.finished or self.group.closed or source.key not in self.confirmed():
                    stale_aborted = True
                    break
                batch_keys = [(source.key, "receipt")] if not batch else [(source.key, n) for n in batch]
                snap_key_gens = {k: self.group.key_gen.get(k, 0) for k in batch_keys}
                snap_batch_events: dict[str, tuple[ToolResult, bool]] = {}
                if events:
                    for name in batch:
                        ev = events.get(update.event_ids.get(name, 0))
                        if ev is not None:
                            if ev.revoked or (source.event_id and source.event_id in ev.before_receipt_ids):
                                stale_aborted = True
                                break
                            snap_batch_events[review.digest([source.key, name])] = (ev, ev.failed)
                if stale_aborted:
                    break
                details = update.details() if not batch else update.details(batch)
                prior_findings = self.group.findings.copy()

            def _commit_batch(answer: dict[str, Any], *, _batch: list[str] = batch) -> None:
                batch_decisions: dict[str, dict[str, Any]] = {}
                if not _batch:
                    batch_decisions["receipt"] = answer
                else:
                    for name in _batch:
                        issue = review.digest([source.key, name])
                        cached = self.group.reviews.get(issue)
                        if cached:
                            batch_decisions[name] = cached[1]
                        elif answer["verdict"] in ("BLOCK", "REVISE"):
                            batch_decisions[name] = dict(
                                identity, true_moa_review="after_release", verdict="UNCONFIRMED", reason="GROUP_OBJECTION",
                            )
                        else:
                            batch_decisions[name] = answer
                        if self.group.findings.get(issue) is answer:
                            self.group.findings[issue] = dict(answer, checks=[self.check_name(name)])
                commit_names(batch_decisions)

            try:
                answer = self.consult(
                    "after_release", details, agent=agent, reserved_claim_id=reserved_claim_id,
                    source_key=source.key, source_event_id=source.event_id,
                    batch_key_gens=snap_key_gens, batch_events=snap_batch_events, on_commit=_commit_batch,
                )
            except review.PacketTooLarge:
                with self.lock:
                    update.invalid.update(batch)
                continue
            if answer.get("_stale"):
                stale_aborted = True
                break

        if not stale_aborted:
            with self.lock:
                if update.invalid and not self.finished and not self.group.closed and source.key in self.confirmed():
                    self.record_status("UNCONFIRMED", "INVALID_EVIDENCE", identity["target"])
                    incomplete = {**identity, **self.latest}
                    commit_names(dict.fromkeys(update.invalid, incomplete), invalid_names=update.invalid)

    def published(self, source: release.Confirmed, errors: list[str], *, reserved_claim_id: str = "") -> None:
        with self.lock:
            self.tracked.clear()
            key = source.key
            previous = self.confirmed().get(key)
            self.group.has_release = True
            self.releases[key] = previous or source
            self.releases.move_to_end(key)
            if len(self.releases) > 32:
                self.releases.popitem(last=False)

            update = release.FollowUp(source)
            rank = self.group.rank(source.event_id)
            update.observe(dict(source.receipt, log_errors=errors, invalid=False, position=0), rank, {}, event_id=source.event_id)
            if previous:
                for name, value in list(update.changes.items()):
                    if name in review.BUILD_CHECKS:
                        previous.receipt.setdefault(name, value)
                    if name in update.errors or not release.passed(value):
                        continue
                    assessed = self.group.assessments.get((key, name))
                    if assessed:
                        if assessed.approval and assessed.approval.key == key:
                            continue
                        self.tracked.append((key, name))
                    elif (key, name) in self.group.retired_checks:
                        update.invalid.add(name)
                    else:
                        continue
                    del update.changes[name]
                    del update.orders[name]
                    update.event_ids.pop(name, None)
            receipt_event = ToolResult(source.event_id, self.identity, self.group.revision, key)
            publication = not self.tracked
        self.assess(update, publication=publication, events={source.event_id: receipt_event}, reserved_claim_id=reserved_claim_id)
        with self.lock:
            self.latest = summarize_assessments(self.current_assessments(), self.remaining) if self.current_assessments() else self.latest

    def link_incident(
        self, source: release.Confirmed, updates: dict[str, release.FollowUp],
        names: set[str], event: ToolResult | None,
    ) -> release.FollowUp | None:
        update = updates.get(source.key)
        for name in names:
            prior = self.group.assessments.get((source.key, name))
            if not prior or not release.passed(prior.value) or (update and name in update.orders):
                continue
            if event and self.group.rank(event.event_id) <= self.group.rank(prior.event_id):
                continue
            if not update:
                update = updates[source.key] = release.FollowUp(source)
            update.orders[name] = self.group.rank(prior.event_id)
            update.event_ids[name] = prior.event_id
            update.changes[name] = prior.value
        return update

    def correlate_errors(
        self, sources: dict[str, release.Confirmed], updates: dict[str, release.FollowUp],
        partial: list[dict[str, Any]], unmatched: dict[str, dict[str, Any]], unrelated: list[str],
        events: dict[int, ToolResult],
    ) -> None:
        def superseded(update: release.FollowUp, name: str, incident: ToolResult | None) -> bool:
            measurement = events.get(update.event_ids.get(name, 0))
            return bool(
                incident and measurement
                and self.group.rank(incident.event_id) < self.group.rank(measurement.event_id)
                and release.passed(update.changes.get(name))
            )

        for row in partial:
            names = release.disputed_checks(row)
            if not names:
                continue
            event = self.group.evidence_for(row.get("_bound_key") or review.check_key(row))
            for source in sources.values():
                if source.may_describe(row):
                    relevant = {name for name in names if self.group.tracks_check(source, name, row)}
                    update = self.link_incident(source, updates, relevant, event)
                    if update:
                        update.hold({name for name in relevant if not superseded(update, name, event)})

        for digest, incident in self.context.post_errors.items():
            mentioned = review.mentioned_checks(incident.message)
            event = self.group.evidence_for(incident.key)
            if incident.scope:
                candidates = [s for s in sources.values() if s.may_describe(incident.scope)]
            elif updates:
                candidates = [item.source for item in updates.values()]
            else:
                candidates = [s for s in sources.values() if any((s.key, name) in self.group.assessments for name in mentioned)]
                if not candidates and len(self.releases) == 1 and not self.context.signal:
                    candidates = list(self.releases.values())
            if not candidates:
                unrelated.append(incident.message)
                continue
            ambiguous = len(candidates) != 1 or (not incident.scope and bool(unmatched))
            for source in candidates:
                if not event or self.group.rank(event.event_id) <= self.group.rank(source.event_id):
                    continue
                if incident.position < self.context.positions.get(source.call_id, -1):
                    event.before_receipt_ids.add(source.event_id)
                if source.event_id in event.before_receipt_ids:
                    continue
                names = {
                    name for name in mentioned
                    if not (prior := self.group.assessments.get((source.key, name)))
                    or self.group.rank(prior.event_id) <= self.group.rank(event.event_id)
                }
                if mentioned and not names:
                    continue
                update = self.link_incident(source, updates, names, event)
                exact = bool(incident.scope) and source.matches(incident.scope)
                local = not incident.scope and source.key in self.releases and not self.context.signal
                if not update and not ambiguous and (exact or local):
                    update = updates[source.key] = release.FollowUp(source)
                if not update:
                    unrelated.append(incident.message)
                    continue
                ignored = {name for name in names if superseded(update, name, event)}
                if names and ignored == names:
                    continue
                if ambiguous or (incident.scope and not exact):
                    unmatched["log"] = {"target": "unknown"}
                    update.hold((names or set(update.changes)) - ignored)
                else:
                    for name in names.difference(update.orders):
                        update.orders[name] = self.group.rank(event.event_id)
                        update.event_ids[name] = event.event_id
                        update.changes[name] = "failed"
                    update.attach_logs({digest: incident}, ignored=ignored)

    def follow_up(self, agent: Any) -> bool:
        with self.lock:
            context = self.context
            if not self.config["review_after_release"] or not self.group.has_release or not (context.post_checks or context.post_errors):
                return False
            sources = self.confirmed()
            events: dict[int, ToolResult] = {}
            latest: dict[str, dict[str, int]] = {}
            updates: dict[str, release.FollowUp] = {}
            unmatched: dict[str, dict[str, Any]] = {}
            unrelated: list[str] = []
            partial: list[dict[str, Any]] = []
            for row in context.post_checks:
                if isinstance(row["source"], str) and any(row["source"] in turn.completed_calls for turn in self.group.turns.values()):
                    continue
                names = release.measurement_names(row)
                if names.issubset(review.BUILD_CHECKS) and not any(
                    source.may_describe(row) and any(self.group.tracks_check(source, name, row) for name in names)
                    for source in sources.values()
                ):
                    if "incident" in row:
                        unrelated.append(row["incident"])
                    continue
                has_id = any(k in row for k in review.RECEIPT_IDS)
                if release.target_label(row) == "unknown" and not has_id:
                    partial.append(row)
                    continue
                matches = [source for source in sources.values() if source.matches(row)]
                if len(matches) != 1:
                    partial.append(row)
                    if has_id or any(field in row for field in review.POST_CHECKS):
                        identity = release.receipt_identity(row)
                        unmatched[review.digest(identity)] = identity
                    elif "incident" in row:
                        unrelated.append(row["incident"])
                    continue
                source = matches[0]
                event = self.group.evidence_for(row.get("_bound_key") or review.check_key(row))
                if event is None or not event.event_id:
                    unmatched[review.digest(release.receipt_identity(row))] = release.receipt_identity(row)
                    continue
                if row["position"] < context.positions.get(source.call_id, -1):
                    event.before_receipt_ids.add(source.event_id)
                    for check, assessment in list(self.group.assessments.items()):
                        if check[0] == source.key and assessment.approval is event:
                            self.group.withdraw(check, assessment)
                if self.group.rank(event.event_id) <= self.group.rank(source.event_id) or source.event_id in event.before_receipt_ids:
                    continue
                events[event.event_id] = event
                if source.key not in updates:
                    updates[source.key] = release.FollowUp(source)
                    latest[source.key] = {name: self.group.rank(item.event_id) for (receipt, name), item in self.group.assessments.items() if receipt == source.key}
                    latest[source.key].update({name: self.group.rank(eid) + 1 for (receipt, name), eid in self.group.retired_checks.items() if receipt == source.key})
                updates[source.key].observe(row, self.group.rank(event.event_id), latest[source.key], event_id=event.event_id)
            self.correlate_errors(sources, updates, partial, unmatched, unrelated, events)
            if not updates and not unmatched:
                return False
            self.tracked.clear()
            sorted_updates = [updates[key] for key in sorted(updates)]

        for update in sorted_updates:
            self.assess(update, agent, events=events)

        extra_stage = ""
        extra_incidents: list[str] = []
        with self.lock:
            outcomes = self.current_assessments()
            for key, identity in sorted(unmatched.items()):
                reason = "AMBIGUOUS_LOG" if key == "log" else "NO_UNIQUE_RECEIPT"
                self.record_status("UNCONFIRMED", reason, identity["target"])
                outcomes.append({**identity, **self.latest})
            if self.config["review_decisions"] and unrelated:
                incidents = [item for item in unrelated if context.incidents[item] >= 2]
                conflicts = [item for item in unrelated if item.startswith("contradiction ")]
                if conflicts or incidents:
                    extra_stage = "contradiction" if conflicts else "repeated_failure"
                    extra_incidents = sorted(conflicts or incidents)

        if extra_stage:
            extra_outcome = self.consult(extra_stage, {"incidents": extra_incidents}, agent=agent)
            with self.lock:
                outcomes.append(extra_outcome)
        with self.lock:
            self.latest = summarize_assessments(outcomes, self.remaining) if outcomes else {}
        return True


_sessions: OrderedDict[tuple[str, str], Session] = OrderedDict()
_sessionless_groups: OrderedDict[tuple[str, int], Session] = OrderedDict()
_sessionless_turn_index: dict[tuple[str, str], set[int]] = {}
_sessionless_classic: OrderedDict[tuple[str, str, int], tuple[weakref.ref[Any] | None, str]] = OrderedDict()
_retired: OrderedDict[tuple[str, str, str], None] = OrderedDict()


def _retire(scope: tuple[str, str], key: str) -> None:
    _retired[(*scope, key)] = None
    if len(_retired) > _MAX_RETIRED:
        _retired.popitem(last=False)


def _prune_sessionless_classic_locked() -> None:
    for key in [k for k, (wref, _) in _sessionless_classic.items() if wref is not None and wref() is None]:
        del _sessionless_classic[key]


def _detach_sessionless_indices_locked(profile_key: str, gid: int, aliases: list[str]) -> None:
    for alias in aliases:
        if not alias:
            continue
        bucket = _sessionless_turn_index.get((profile_key, alias))
        if bucket is not None:
            bucket.discard(gid)
            if not bucket:
                del _sessionless_turn_index[(profile_key, alias)]


def _session(scope: tuple[str, str]) -> Session:
    if scope in _sessions:
        _sessions.move_to_end(scope)
        return _sessions[scope]
    if len(_sessions) >= _MAX_SESSIONED_GROUPS:
        for old, group in list(_sessions.items()):
            if not group.lock.acquire(blocking=False):
                continue
            try:
                if not group.is_evictable_unlocked():
                    continue
                group.closed = True
                group.flush_pending_reconciliations()
                if group.turns:
                    _retire(old, "")
                for ident in group.turns:
                    _retire(old, ident)
                for alias in group.turn_aliases:
                    _retire(old, alias)
                if _sessions.get(old) is group:
                    del _sessions[old]
                break
            finally:
                group.lock.release()
        else:
            raise MoaReferenceOutage(("review_capacity",), 0, 0)
    group = _sessions[scope] = Session(profile_key=scope[0], session_id=scope[1])
    return group


def _register_sessionless_locked(profile_key: str, group: Session) -> None:
    key = (profile_key, id(group))
    if key in _sessionless_groups:
        _sessionless_groups.move_to_end(key)
        return
    profile_entries = [(k, g) for k, g in _sessionless_groups.items() if k[0] == profile_key]
    if len(profile_entries) >= _MAX_SESSIONLESS_GROUPS:
        evicted = False
        dead_first = [item for item in profile_entries if item[1].owner_ref is not None and item[1].owner_ref() is None]
        rest = [item for item in profile_entries if item not in dead_first]
        for old_key, old_group in [*dead_first, *rest]:
            if not old_group.lock.acquire(blocking=False):
                continue
            try:
                if not old_group.is_evictable_unlocked():
                    continue
                old_group.closed = True
                old_group.flush_pending_reconciliations()
                aliases = list(old_group.turn_aliases)
                idents = list(old_group.turns)
                if idents:
                    _retire((profile_key, ""), "")
                for item_key in [*idents, *aliases]:
                    _retire((profile_key, ""), item_key)
                _detach_sessionless_indices_locked(profile_key, old_key[1], aliases)
                if _sessionless_groups.get(old_key) is old_group:
                    del _sessionless_groups[old_key]
                evicted = True
                break
            finally:
                old_group.lock.release()
        if not evicted:
            raise MoaReferenceOutage(("review_capacity",), 0, 0)
    _sessionless_groups[key] = group


def _resolve(
    profile_key: str,
    session_id: str,
    turn_id: str = "",
    *,
    receipt: bool = False,
    call_id: str = "",
    owner: Any = None,
) -> Resolution:
    if session_id:
        scope = (profile_key, session_id)
        with _lock:
            group = _sessions.get(scope)
            retired = (*scope, turn_id) in _retired or (*scope, "") in _retired
        if group is None:
            return Resolution("RETIRED") if retired else Resolution("ABSENT")
        with group.lock:
            if group.closed:
                return Resolution("RETIRED")
            group.expire_release()
            if receipt and call_id:
                claim = group.active_release
                if claim is not None and claim.call_id == call_id:
                    turn = group.turns.get(claim.turn_identity)
                    if turn is not None:
                        return Resolution("STRATEGIC", turn, group)
                done = next((t for t in group.turns.values() if call_id in t.completed_calls), None)
                if done is not None:
                    return Resolution("STRATEGIC", done, group)
            if turn_id:
                if not receipt and turn_id in group.classic:
                    return Resolution("CLASSIC", None, group)
                ident = group.turn_aliases.get(turn_id, turn_id)
                turn = group.turns.get(ident)
                if turn is not None:
                    return Resolution("STRATEGIC", turn, group) if not turn.finished else Resolution("RETIRED", None, group)
                if retired or group.turns:
                    return Resolution("RETIRED", None, group)
                return Resolution("ABSENT", None, group)
            active_strat = [t for t in group.turns.values() if not t.finished]
            active_classic = bool(group.classic)
            if len(active_strat) == 1 and not active_classic:
                return Resolution("STRATEGIC", active_strat[0], group)
            if not active_strat and active_classic:
                return Resolution("CLASSIC", None, group)
            if len(active_strat) > 1 or (active_strat and active_classic):
                return Resolution("AMBIGUOUS", None, group)
            if retired or group.turns:
                return Resolution("RETIRED", None, group)
            return Resolution("ABSENT", None, group)

    with _lock:
        _prune_sessionless_classic_locked()
        all_groups = [g for (pk, _), g in _sessionless_groups.items() if pk == profile_key]
        if owner is not None:
            owner_group = getattr(owner, "_true_moa_session", None)
            strat_candidates = [g for g in all_groups if g is owner_group]
            classic_matches = [
                k for k in _sessionless_classic
                if k[0] == profile_key and k[2] == id(owner) and (not turn_id or k[1] == turn_id)
            ]
        elif turn_id:
            indexed = _sessionless_turn_index.get((profile_key, turn_id))
            if indexed:
                strat_candidates = [_sessionless_groups[(profile_key, gid)] for gid in indexed if (profile_key, gid) in _sessionless_groups]
            else:
                strat_candidates = list(all_groups)
            classic_matches = [k for k in _sessionless_classic if k[0] == profile_key and k[1] == turn_id]
        else:
            strat_candidates = list(all_groups)
            classic_matches = [k for k in _sessionless_classic if k[0] == profile_key]
        retired = (profile_key, "", turn_id) in _retired or (profile_key, "", "") in _retired

    if receipt and call_id:
        receipt_hits: list[tuple[Session, Turn]] = []
        for group in all_groups:
            with group.lock:
                if group.closed:
                    continue
                group.expire_release()
                claim = group.active_release
                if claim is not None and claim.call_id == call_id:
                    turn = group.turns.get(claim.turn_identity)
                    if turn is not None:
                        receipt_hits.append((group, turn))
                        continue
                done = next((t for t in group.turns.values() if call_id in t.completed_calls), None)
                if done is not None:
                    receipt_hits.append((group, done))
        if len(receipt_hits) == 1:
            return Resolution("STRATEGIC", receipt_hits[0][1], receipt_hits[0][0])
        if len(receipt_hits) > 1:
            return Resolution("AMBIGUOUS")

    live_turns: list[tuple[Session, Turn]] = []
    finished_turns = False
    for group in strat_candidates:
        with group.lock:
            if group.closed:
                continue
            group.expire_release()
            if turn_id:
                ident = group.turn_aliases.get(turn_id, turn_id)
                turn = group.turns.get(ident)
                if turn is not None:
                    if not turn.finished:
                        live_turns.append((group, turn))
                    else:
                        finished_turns = True
            else:
                for turn in group.turns.values():
                    if not turn.finished:
                        live_turns.append((group, turn))
                    else:
                        finished_turns = True

    if len(live_turns) == 1 and not classic_matches:
        return Resolution("STRATEGIC", live_turns[0][1], live_turns[0][0])
    if len(live_turns) > 1 or (live_turns and classic_matches):
        return Resolution("AMBIGUOUS")
    if not live_turns and classic_matches and not receipt:
        return Resolution("CLASSIC")
    if finished_turns or retired:
        return Resolution("RETIRED")
    return Resolution("ABSENT")


def any_candidate_release_checkpoints(profile_key: str, session_id: str) -> bool:
    if session_id:
        with _lock:
            group = _sessions.get((profile_key, session_id))
        groups = [group] if group is not None else []
    else:
        with _lock:
            groups = [g for (pk, _), g in _sessionless_groups.items() if pk == profile_key]
    for group in groups:
        with group.lock:
            if group.closed:
                continue
            for turn in group.turns.values():
                if not turn.finished and (turn.config.get("review_before_release") or turn.config.get("review_after_release")):
                    return True
    return False


def current(session_id: str, turn_id: str = "", *, receipt: bool = False, call_id: str = "", owner: Any = None) -> Turn | None:
    res = _resolve(runtime.profile_key(), session_id, turn_id, receipt=receipt, call_id=call_id, owner=owner)
    return res.turn if res.kind == "STRATEGIC" else None


def missing_turn_reason(session_id: str, turn_id: str, *, owner: Any = None) -> str:
    profile = runtime.profile_key()
    res = _resolve(profile, session_id, turn_id, owner=owner)
    if res.kind in ("CLASSIC", "ABSENT", "STRATEGIC"):
        return ""
    if res.kind == "AMBIGUOUS":
        return "AMBIGUOUS_TURN"
    if res.group is not None:
        with res.group.lock:
            if res.group.release_in_progress():
                return "RELEASE_IN_PROGRESS"
    return "NO_TURN"


def record_call_status(
    session_id: str,
    turn_id: str,
    call_id: str,
    status: str,
    *,
    owner: Any = None,
) -> None:
    if not call_id or not status:
        return
    res = _resolve(runtime.profile_key(), session_id, turn_id, owner=owner)
    if res.group is None:
        return
    with res.group.lock:
        if not res.group.closed and res.group.turns:
            res.group.record_call_status(call_id, status)


def observe_tool(
    session_id: str,
    turn_id: str,
    call_id: str,
    result: Any,
    status: str,
    *,
    changed: bool = False,
    tool_name: str = "",
    args: dict[str, Any] | None = None,
    owner: Any = None,
) -> None:
    profile = runtime.profile_key()
    res = _resolve(profile, session_id, turn_id, owner=owner)
    raw = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str) if result is not None else ""
    data = review.decode(result)
    meta_tuple = (tool_name, dict(args or {}), review.args_digest(args or {})) if tool_name else None
    obs, kind, detail, proof, valid, errors, _ = review.classify_observation(
        raw, data, status=status, call_id=call_id, row_name=tool_name, call_meta=meta_tuple,
    )
    mutated = (bool(changed) and status not in ("blocked", "denied")) or obs.mutates_workspace

    if res.kind == "AMBIGUOUS" and res.group is None:
        if mutated:
            with _lock:
                groups = [g for (pk, _), g in _sessionless_groups.items() if pk == profile]
            for group in groups:
                with group.lock:
                    if not group.closed and group.turns:
                        group.bump_revision()
        return

    target_group = res.group
    if target_group is None:
        return
    with target_group.lock:
        if target_group.closed or not target_group.turns:
            return
        meta_conflict = bool(call_id and tool_name and not target_group.record_call_meta(call_id, tool_name, args or {}))
        if call_id and status:
            target_group.record_call_status(call_id, status)
        if meta_conflict:
            valid = False
        revoked = (status == "cancelled") or (obs.provenance == "conflict") or meta_conflict
        if mutated:
            target_group.bump_revision()
        if obs.consult_output and not meta_conflict:
            return
        if not revoked and not obs.invalidates_checks and status in ("blocked", "denied"):
            return
        if not revoked and obs.benign_exit:
            return

        resolved_turn_id = ""
        if res.kind == "STRATEGIC" and res.turn is not None:
            if turn_id or not target_group.has_release:
                resolved_turn_id = res.turn.identity
        elif turn_id:
            ident = target_group.turn_aliases.get(turn_id, turn_id)
            if ident in target_group.turns:
                resolved_turn_id = ident

        if result is None and not call_id:
            if obs.invalidates_checks or revoked:
                boundary = target_group.alloc_event_id()
                target_group.evidence_gen += 1
                for turn in target_group.turns.values():
                    if not resolved_turn_id or turn.identity == resolved_turn_id:
                        turn.proof_floor_id = boundary
            return

        has_check_data = any(k in proof for k in (*review.CHECK_FIELDS, *review.POST_CHECKS, "check_id"))
        if not revoked and not obs.invalidates_checks and not has_check_data and obs.provenance != "verified_runner":
            return

        content = review.evidence_digest(data or result, proof, valid, errors) if result is not None else ""
        row_failed = revoked or obs.invalidates_checks or not valid or bool(errors)
        proof_row = dict(proof, failed=row_failed)
        if not call_id:
            event = target_group.observe_live_idless(
                resolved_turn_id, content, proof_row, failed=row_failed, revoked=revoked, provenance=obs.provenance,
            )
        else:
            key = review.check_key({"source": call_id, "result_digest": content})
            event = target_group.observe(
                key, resolved_turn_id, content, proof_row, failed=row_failed, revoked=revoked, provenance=obs.provenance,
            )
            target_group.evidence_gen += 1

        if not target_group.has_release or not event.event_id:
            return
        if not errors and kind != "result" and not any(k in proof for k in review.MEASUREMENTS):
            errors = [detail]
        disputed = release.disputed_checks(dict(
            proof_row, log_errors=errors, invalid=revoked or not valid,
            log_passed=proof.get("success") is True and kind == "result",
        ))
        if not disputed:
            return
        for turn in target_group.turns.values():
            for source in turn.releases.values():
                if target_group.rank(event.event_id) <= target_group.rank(source.event_id) or not source.may_describe(proof_row):
                    continue
                for name in disputed:
                    if not target_group.tracks_check(source, name, proof_row):
                        continue
                    check = source.key, name
                    prior = target_group.assessments.get(check)
                    if not prior and name in review.MEASUREMENTS:
                        check = source.key, "receipt"
                        prior = target_group.assessments.get(check)
                    if prior and prior.approval and target_group.rank(prior.event_id) < target_group.rank(event.event_id):
                        failure = valid and not event.revoked and optimize.negative_check(proof.get(name))
                        measurement = event if failure else None
                        target_group.withdraw(check, prior, measurement=measurement)
                    else:
                        target_group.key_gen[(source.key, name)] = target_group.key_gen.get((source.key, name), 0) + 1
                        if check != (source.key, name):
                            target_group.key_gen[check] = target_group.key_gen.get(check, 0) + 1


def classic(agent: Any, owner: Any) -> str:
    session = str(getattr(agent, "session_id", "") or "")
    profile = runtime.profile_key()
    key = routes.turn_id(agent)
    if not session:
        token = str(getattr(owner, "_true_moa_local_classic", "") or uuid.uuid4().hex)
        if owner is not None:
            owner._true_moa_local_classic = token
        entry_key = (profile, key, id(owner))
        with _lock:
            _prune_sessionless_classic_locked()
            _sessionless_classic.pop(entry_key, None)
            _sessionless_classic[entry_key] = (_weak_owner(owner), token)
            while len(_sessionless_classic) > _MAX_SESSIONLESS_CLASSIC:
                _sessionless_classic.popitem(last=False)
        return token
    scope = (profile, session)
    with _lock:
        group = _session(scope)
    with group.lock:
        if key not in group.classic:
            group.classic[key] = uuid.uuid4().hex
        group.classic.move_to_end(key)
        if len(group.classic) > 16:
            group.classic.popitem(last=False)
        return group.classic[key]


def classic_identity(agent: Any, owner: Any) -> str:
    session = str(getattr(agent, "session_id", "") or "")
    if not session:
        return str(getattr(owner, "_true_moa_local_classic", ""))
    with _lock:
        group = _sessions.get((runtime.profile_key(), session))
    if not group:
        return ""
    with group.lock:
        return group.classic.get(routes.turn_id(agent), "")


def close(session_id: str = "", turn_id: str = "", *, owner: Any = None, **kwargs: Any) -> None:
    profile = runtime.profile_key()
    if session_id:
        scope = (profile, session_id)
        if turn_id:
            with _lock:
                group = _sessions.get(scope)
            retired_keys: list[str] = []
            if group is not None:
                with group.lock:
                    group.classic.pop(turn_id, None)
                    ident = group.turn_aliases.get(turn_id, turn_id)
                    turn = group.turns.get(ident)
                    if turn and not turn.finished:
                        turn.finish()
                        retired_keys.append(turn_id)
                        if ident != turn_id:
                            retired_keys.append(ident)
            if retired_keys:
                with _lock:
                    for key in retired_keys:
                        _retire(scope, key)
            return
        with _lock:
            group = _sessions.pop(scope, None)
        if group is not None:
            retired_keys = []
            with group.lock:
                group.closed = True
                if group.turns:
                    retired_keys.append("")
                retired_keys.extend(group.turns.keys())
                retired_keys.extend(group.turn_aliases.keys())
                group.close_all_turns("SESSION_END")
            if retired_keys:
                with _lock:
                    for key in retired_keys:
                        _retire(scope, key)
        return

    # Sessionless close: owner-scoped or uniquely unambiguous only; never tears down unrelated clients.
    if turn_id:
        with _lock:
            _prune_sessionless_classic_locked()
            indexed = set(_sessionless_turn_index.get((profile, turn_id), ()))
            groups = [_sessionless_groups[(profile, gid)] for gid in indexed if (profile, gid) in _sessionless_groups]
            if owner is not None:
                owner_group = getattr(owner, "_true_moa_session", None)
                groups = [g for g in groups if g is owner_group]
                _sessionless_classic.pop((profile, turn_id, id(owner)), None)
            elif not groups:
                matches = [k for k in _sessionless_classic if k[0] == profile and k[1] == turn_id]
                if len(matches) == 1:
                    _sessionless_classic.pop(matches[0], None)
        if len(groups) == 1:
            group = groups[0]
            finished_ident = ""
            with group.lock:
                ident = group.turn_aliases.get(turn_id, turn_id)
                turn = group.turns.get(ident)
                if turn and not turn.finished:
                    turn.finish()
                    finished_ident = ident
            if finished_ident:
                with _lock:
                    _retire((profile, ""), turn_id)
                    if finished_ident != turn_id:
                        _retire((profile, ""), finished_ident)
                    _detach_sessionless_indices_locked(profile, id(group), [turn_id])
        return

    target_group: Session | None = None
    with _lock:
        _prune_sessionless_classic_locked()
        if owner is not None:
            candidate = getattr(owner, "_true_moa_session", None)
            if candidate is not None and _sessionless_groups.get((profile, id(candidate))) is candidate:
                target_group = _sessionless_groups.pop((profile, id(candidate)), None)
            for k in [k for k in _sessionless_classic if k[0] == profile and k[2] == id(owner)]:
                _sessionless_classic.pop(k, None)
        else:
            profile_groups = [(k, g) for k, g in _sessionless_groups.items() if k[0] == profile]
            profile_classics = [k for k in _sessionless_classic if k[0] == profile]
            if len(profile_groups) == 1 and not profile_classics:
                group_key, target_group = profile_groups[0]
                if _sessionless_groups.get(group_key) is target_group:
                    del _sessionless_groups[group_key]
            elif not profile_groups and len(profile_classics) == 1:
                _sessionless_classic.pop(profile_classics[0], None)
    if target_group is not None:
        retired_keys = []
        aliases: list[str] = []
        with target_group.lock:
            target_group.closed = True
            if target_group.turns:
                retired_keys.append("")
            retired_keys.extend(target_group.turns.keys())
            aliases = list(target_group.turn_aliases.keys())
            retired_keys.extend(aliases)
            target_group.close_all_turns("SESSION_END")
        with _lock:
            _detach_sessionless_indices_locked(profile, id(target_group), aliases)
            for key in retired_keys:
                _retire((profile, ""), key)


def clear() -> None:
    with _lock:
        groups = [*_sessions.values(), *_sessionless_groups.values()]
        _sessions.clear()
        _sessionless_groups.clear()
        _sessionless_turn_index.clear()
        _sessionless_classic.clear()
        _retired.clear()
    for group in groups:
        with group.lock:
            group.closed = True
            group.close_all_turns("SESSION_END")


def bind(
    request: routes.Request,
    config: dict[str, Any],
    owner: Any,
    agent: Any,
    messages: list[dict[str, Any]],
    *,
    explicit: bool = False,
) -> Turn:
    invalid = decisions.invalid_preset(config, request.preset.advisors, request.preset.values["aggregator"])
    if invalid:
        raise MoaReferenceOutage((invalid,), 0, 0)
    module = importlib.import_module(runtime.MOA_MODULE)
    session = str(getattr(agent, "session_id", "") or "")
    profile = runtime.profile_key()
    scope = (profile, session)

    with _lock:
        if session:
            if request.turn and (*scope, request.turn) in _retired:
                raise MoaReferenceOutage(("policy_changed",), 0, 0)
            group = _session(scope)
        else:
            if request.turn and (*scope, request.turn) in _retired:
                raise MoaReferenceOutage(("policy_changed",), 0, 0)
            existing = getattr(owner, "_true_moa_session", None)
            if existing is not None and not existing.closed and existing.profile_key == profile and (profile, id(existing)) in _sessionless_groups:
                group = existing
                _sessionless_groups.move_to_end((profile, id(group)))
            else:
                group = Session(profile_key=profile, session_id="", owner_ref=_weak_owner(owner), owner_id=id(owner))
                _register_sessionless_locked(profile, group)
                if owner is not None:
                    owner._true_moa_session = group
            if owner is not None:
                for k in [k for k in _sessionless_classic if k[0] == profile and k[2] == id(owner) and (not request.turn or k[1] == request.turn)]:
                    _sessionless_classic.pop(k, None)
            if request.turn:
                _sessionless_turn_index.setdefault((profile, request.turn), set()).add(id(group))

    retired_evicted: list[str] = []
    evicted_aliases: list[str] = []
    run_explicit = False
    decision_signal = ""
    with group.lock:
        if group.closed:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        context = review.context(messages, module.flatten_message_text, implicit=not request.turn, call_meta=group.call_meta, call_status=group.call_status)
        group.expire_release(review_enabled=config["review_after_release"], preset_name=request.preset.name)
        if request.turn:
            group.classic.pop(request.turn, None)
        turn = group.match_turn(owner, request.turn, context)
        if turn and turn.finished:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        if turn is None:
            if len(group.turns) >= 16:
                active_turn_id = group.active_release.turn_identity if group.active_release else ""
                oldest = next(
                    (k for k, item in group.turns.items() if item.in_flight == 0 and k != active_turn_id),
                    None,
                )
                if oldest is None:
                    raise MoaReferenceOutage(("review_capacity",), 0, 0)
                del group.turns[oldest]
                retired_evicted.append(oldest)
                for alias, mapped in list(group.turn_aliases.items()):
                    if mapped == oldest:
                        del group.turn_aliases[alias]
                        retired_evicted.append(alias)
                        evicted_aliases.append(alias)
                group.trim_assessments()
            turn = Turn(request, config, group, context)
            group.turns[turn.identity] = turn
            if request.turn:
                group.turn_aliases[request.turn] = turn.identity
        if not request.turn and turn.request.turn:
            request = replace(request, turn=turn.request.turn)
        group.turns.move_to_end(turn.identity)
        if owner is not None and not request.turn:
            owner._true_moa_implicit_id = turn.identity
        if turn.request.seal() != request.seal():
            turn.results.clear()
            turn.latest = {}
            if turn.request.signature != request.signature:
                turn.releases.clear()
            turn.explicit = False
        turn.request = request
        turn.config = config
        turn.owner_ref = _weak_owner(owner)
        turn.bind_evidence(context)
        if explicit and not turn.explicit:
            run_explicit = True
        elif config["review_decisions"] and context.signal and (not explicit or context.incidents):
            decision_signal = context.signal

    if retired_evicted or evicted_aliases:
        with _lock:
            for item_key in retired_evicted:
                _retire(scope, item_key)
            if not session and evicted_aliases:
                _detach_sessionless_indices_locked(profile, id(group), evicted_aliases)

    if run_explicit:
        turn.consult("consult", {}, agent=agent)
        with group.lock:
            turn.explicit = True
    else:
        ran_followup = turn.follow_up(agent)
        if not ran_followup and decision_signal:
            turn.consult(decision_signal, {}, agent=agent)
    return turn


def _assessment_priority(row: dict[str, Any]) -> int:
    verdict = row["verdict"]
    if verdict in review.PRIORITY:
        return review.PRIORITY.index(verdict) + (0 if verdict == "APPROVE" else 1)
    return 1


def summarize_assessments(outcomes: list[dict[str, Any]], remaining: int) -> dict[str, Any]:
    primary = max(outcomes, key=_assessment_priority)
    return {"true_moa_review": "after_release", "verdict": primary["verdict"], "assessments": outcomes, "remaining": remaining}


def worker_guidance(turn: Turn) -> str:
    with turn.lock:
        before_rel = bool(turn.config.get("review_before_release"))
        after_rel = bool(turn.config.get("review_after_release"))

        def active(item: dict[str, Any]) -> bool:
            return item.get("verdict") not in ("BLOCK", "REVISE") or any(
                current.get("reviews") is item.get("reviews") for current in turn.group.findings.values()
            )

        result = dict(turn.latest)
        if "assessments" in result:
            current_rows = [item for item in turn.current_assessments() if active(item)]
            current_rows.extend({k: v for k, v in item.items() if k != "remaining"}
                                for item in result["assessments"] if "checks" not in item and active(item))
            result = summarize_assessments(current_rows, turn.remaining) if current_rows else {}
        elif not active(result):
            result = {}
        pending = []
        shown = result.get("assessments", [result])
        for finding in turn.group.findings.values():
            if any(
                item.get("reviews") is finding.get("reviews")
                and all(name in item.get("checks", ()) for name in finding.get("checks", ()))
                for item in shown
            ):
                continue
            pending.append({k: v for k, v in finding.items() if k != "remaining"})
        if pending:
            result["open_objections"] = pending
        if result:
            result["remaining"] = turn.remaining
    parts = [_WORKER_CORE]
    if before_rel:
        parts.append(_WORKER_BEFORE_RELEASE)
    if after_rel:
        parts.append(_WORKER_AFTER_RELEASE)
    prompt = " ".join(parts)
    return prompt + ("\n" + json.dumps(result, ensure_ascii=False) if result else "")


def refresh_guidance(prepared: dict[str, Any], agent: Any, owner: Any, module: Any, body: list[dict[str, Any]]) -> None:
    session = str(getattr(agent, "session_id", "") or "")
    if session != prepared.get("_true_moa_session_id"):
        raise MoaReferenceOutage(("policy_changed",), 0, 0)
    identity = prepared.get("_true_moa_identity")
    if not isinstance(identity, str) or not identity:
        raise MoaReferenceOutage(("policy_changed",), 0, 0)
    profile = runtime.profile_key()
    if session:
        with _lock:
            group = _sessions.get((profile, session))
    else:
        group = getattr(owner, "_true_moa_session", None)
        with _lock:
            if group is not None and _sessionless_groups.get((profile, id(group))) is not group:
                group = None
    if group is None:
        raise MoaReferenceOutage(("policy_changed",), 0, 0)

    should_eval = False
    with group.lock:
        turn = group.turns.get(identity)
        if turn is None or turn.finished or group.closed or turn.request.seal() != prepared.get("_true_moa_seal"):
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        if not session and turn.owner_ref is not None and turn.owner_ref() is not owner:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        current_turn = routes.turn_id(agent)
        if current_turn and turn.request.turn != current_turn:
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        evidence = review.tool_digest(body, module.flatten_message_text, call_meta=group.call_meta, call_status=group.call_status)
        if evidence != prepared.get("_true_moa_evidence"):
            context = review.context(body, module.flatten_message_text, implicit=not turn.request.turn, call_meta=group.call_meta, call_status=group.call_status)
            turn.bind_evidence(context)
            should_eval = True

    if should_eval:
        ran_followup = turn.follow_up(agent)
        if not ran_followup:
            with group.lock:
                sig = turn.context.signal if (turn.config["review_decisions"] and turn.context.incidents and turn.context.signal) else ""
            if sig:
                turn.consult(sig, {}, agent=agent)

    with group.lock:
        if turn.finished or group.closed or turn.request.seal() != prepared.get("_true_moa_seal"):
            raise MoaReferenceOutage(("policy_changed",), 0, 0)
        latest = worker_guidance(turn)
        resolved_turn = turn.request.turn
    messages = list(body)
    module._attach_reference_guidance(messages, latest)
    prepared.update(
        messages=messages, guidance=latest, _true_moa_review_digest=review.digest(latest),
        _true_moa_evidence=evidence, _true_moa_turn=resolved_turn,
    )


def check_explicit(turn: Turn) -> None:
    with turn.lock:
        verdict = turn.latest.get("verdict")
        calls = turn.calls
    if verdict in ("BUDGET", "INVALID", "UNAVAILABLE"):
        raise MoaReferenceOutage((f"review_{verdict.lower()}",), calls, 0)


def prepare(owner: Any, request: routes.Request, config: dict[str, Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    if _active.get():
        raise MoaReferenceOutage(("review_recursion",), 0, 0)
    module = importlib.import_module(runtime.MOA_MODULE)
    preset = request.preset
    aggregator = preset.values["aggregator"]
    agent = getattr(owner, "_agent", None)
    messages = [dict(row) for row in kwargs.get("messages", [])]
    owner._ref_cache_key = owner._pending_trace = owner._last_reference_metrics = None
    owner._ref_cache_outputs = []
    owner.last_aggregator_slot = dict(aggregator)
    owner._privacy_mode = module._moa_privacy_mode(routes.host_config().get("moa"))
    explicit = isinstance(getattr(agent, "model", None), routes.ExplicitPreset)
    turn = bind(request, config, owner, agent, messages, explicit=explicit)
    if explicit:
        check_explicit(turn)
    guidance = worker_guidance(turn)
    with turn.lock:
        evidence = review.tool_digest(messages, module.flatten_message_text, call_meta=turn.group.call_meta, call_status=turn.group.call_status)
    module._attach_reference_guidance(messages, guidance)
    temperature = module._preset_temperature(preset.values, "aggregator_temperature")
    return {
        "messages": messages,
        "guidance": guidance,
        "aggregator": aggregator,
        "_true_moa_session_id": str(getattr(agent, "session_id", "") or ""),
        "_true_moa_turn_key": turn.identity,
        "_true_moa_identity": turn.identity,
        "aggregator_temperature": temperature if temperature is not None else kwargs.get("temperature"),
        "_true_moa_review_digest": review.digest(guidance),
        "_true_moa_evidence": evidence,
    }
