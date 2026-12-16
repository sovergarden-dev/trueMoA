# Strategic Advisor

> updated 2026-12-16 · v1.8.1

Strategic Advisor (`advisor_mode: strategic`) splits each Hermes MoA preset into a **Worker** (the preset's aggregator) that performs routine steps directly and one or more **Advisors** (the preset's enabled reference models) consulted in fresh contexts on demand or at selected checkpoints. Classic MoA remains the default on existing profiles.

## Core Strategic Workflow

- **On-demand consultation (`true_moa_consult`):** The worker bundles a `question`, optional `issue_id`, `target`, `options`, and `evidence` into one call. Advisors receive the task, up to four bounded tool excerpts, and checkpoint metadata within an 8,192-byte UTF-8 packet.
- **Automatic decision and failure triggers (`review_decisions: true`):** Reviews fire on design/risk signals, contradictory tool outputs, irreversible database migration commands (`prisma migrate deploy`, `alembic upgrade`, `manage.py migrate`, `drizzle-kit push`, `flyway migrate`, `liquibase update`, `drop table`, `drop database`, `truncate table`), and repeated distinct tool failures (including negative `ci`, `tests`, or `artifact_verified` results across JSON key orders).
- **Dynamic worker guidance:** Base worker instructions cover core Strategic behavior only. Pre-release evidence rules append only when `review_before_release` is `true`; post-release receipt rules append only when `review_after_release` is `true`. Advisor verdicts (`APPROVE`, `REVISE`, `NEED_EVIDENCE`, `BLOCK`, `ESCALATE`) are advice and never substitute for user authorization.
- **Per-turn call budget (`advisor_budget`, `0-32`, default `4`):** Counts every advisor dispatch, plugin retry, and backup attempt through a single `Turn.claims` reservation ledger. Setting `0` disables consultations and blocks enabled release checkpoints.
- **Simulation (`simulate_advisor`, default `false`):** Estimates advisor input tokens (`len(utf8) // 4`) without contacting advisors. The worker still executes; simulation cannot approve enabled release checkpoints.

## Opt-In Release Checkpoints

Both `review_before_release` and `review_after_release` default to `false` on new profiles (explicit saved `true` values are preserved on upgrade). When both are `false`, no release gating runs, Doctor reports core readiness without release warnings, and retry previews omit `release_preview`.

| `(before, after)` | Structured release tools | Recognized shell release commands |
|---|---|---|
| `(false, false)` | No release gating. | No release gating. |
| `(true, false)` | Require immutable target (`commit`/`sha`/`target_commitish` or `artifact_sha256`/`digest`), verified `tests` + `ci` (+ boolean `artifact_verified: true` for packages), and advisor `APPROVE`. | Reject multi-release or unparseable commands (`MULTI_RELEASE_COMMAND`, `AMBIGUOUS_RELEASE_COMMAND`), validate explicit target flags if supplied, block on unresolved build/test/CI failures, consult advisor, and return Hermes native `pre_tool_call` `approve` with a fresh single-use UUID4 `rule_key`. |
| `(false, true)` | Reserve post-release advisor slots and verify an explicit positive terminal receipt after execution. | Reserve post-release slots, return Hermes `pre_tool_call` `approve` with a fresh UUID4 `rule_key`, and verify non-compound JSON receipt or settle `UNCONFIRMED` (`SHELL_UNVERIFIED`). |
| `(true, true)` | Reserve post-release slots before `before_release` review; atomically transition `checking -> awaiting_receipt -> reviewing -> None` and run fresh-context `after_release` review on confirmed receipt. | Reserve post-release slots, run pre-release checks and `before_release` review, prompt via fresh UUID4 `rule_key`, and verify non-compound JSON receipt or settle `UNCONFIRMED` (`SHELL_UNVERIFIED`). |

- **Structured tool scope:** Leaf tool names `create_release`, `release_create`, `publish_release`, `deploy`, and `publish_package` (ignoring `draft`, `isDraft`, `dry_run`, `preview`, or `help`).
- **Cooperative shell boundary:** Shell recognition covers `gh release create`, `docker push`, `docker buildx build --push`, `npm`/`pnpm`/`yarn`/`cargo`/`uv publish`, `twine upload`, and `git push` with `--tags`, `refs/tags/*`, or semver tag refs, unwrapping common env/runner wrappers (`VAR=val`, `env`, `command`, `time`, `nice`, `timeout`, `nohup`, `stdbuf`, `python -m`, `uv run`, `poetry run`, `pipenv run`, `npx`, `pnpm dlx`, and nested `bash`/`sh`/`pwsh` `-c` up to depth 3). Skip flags (`--help`, `--dry-run`, `--draft`) apply only to the segment containing them. This is a **cooperative-agent guardrail, not an unbypassable shell sandbox**.
- **Hermes approval policy disclosure:** Approved shell releases return `{"action": "approve", ...}` with a fresh 128-bit UUID4 `rule_key` so Hermes `[s]ession`/`[a]lways` approval caches never carry over between release commands. Explicit Hermes operator allow policies (`approvals.cron_mode`, `single_query`, YOLO mode) can auto-approve Hermes `approve` prompts; advisor vetoes and simulation always return hard `{"action": "block", ...}` actions that approval policies cannot bypass.
- **Strict terminal receipts & post-release checks:** Post-release confirmation requires tool status `ok`/`success`/`completed`, zero error/draft layers, matching immutable targets and scope, and an explicit positive publication signal (`published: true`, valid ISO-8601 `published_at`, or terminal state `published`/`released`/`deployed`). Shell receipts additionally require a non-compound command, an immutable target, exit code `0`, and structured inner JSON; plain-text `gh`/`docker` logs and targetless package CLIs settle as `UNCONFIRMED` (`SHELL_UNVERIFIED`). Blocked, cancelled, or denied calls release reservations without triggering `RECEIPT_MISMATCH`.

## Evidence Provenance, Causal Ordering & Concurrency

- **Positive verifier provenance:** Only verified shell test/build/CI runners (or results carrying Hermes `verification_evidence.status == "passed"`) and recognized structured verification tools can certify `release.checks()`. Compound shell chains, `echo`/`cat`/`jq`, inline `python -c`/`node -e`, unknown tools, and unnamed rows remain `advisory_only` (visible for failures/contradictions, never certifying). Conflicting tool metadata between `post_tool_call` and transcript `assistant.tool_calls` invalidates provenance.
- **Single-command benign exits & workspace mutations:** Exit code `1` from a known single non-compound search/diff command (`rg`, `grep`, `diff`, `test`, read-only `git diff`) with no error fields preserves valid checks in both Strategic and Classic Adaptive modes. Non-build read-only tools and blocked tool calls preserve valid checks; file edit tools (`write_file`, `patch`, `edit_file`, `apply_patch`, `execute_code`) and mutating or unknown shell commands bump `group.revision`, `turn.revision`, and `evidence_gen`.
- **Deterministic causal DAG & post-edit witness:** Tool results carry immutable `event_id` integers ordered by a bounded causal DAG (Kahn topological sort, rejecting contradictory reorder cycles). Blank-`turn_id` failures use deferred `PendingReconciliation` reconciled once when bound to a turn (or revoked conservatively on session close). Post-edit ID-less reruns with identical output require a trusted live `observe_tool` witness at the current `group.revision` rather than transcript position.
- **Full sessionless (`session_id=""`) isolation:** Every turn keeps an immutable `turn.identity` mapped via `turn_aliases` and one weak `owner_ref`. Sessionless sessions are indexed per profile up to 64 groups, pinned while `in_flight > 0` or a release claim is active, and isolated across concurrent Classic and Strategic clients (`AMBIGUOUS_TURN` on overlapping blank-turn releases; owner-scoped or unique-only blank `close()`).
- **Unlocked HTTP dispatch:** `group.lock` is released during all advisor HTTP I/O and retry sleeps. Single-flight coalescing prevents duplicate concurrent spend on the same issue, and Phase 3 commit re-validates `seal`, `evidence_gen`, and per-key `key_gen` under `group.lock` so stale or withdrawn approvals never commit.

## Native Hooks Fail-Closed Policy

Strategic Advisor requires in-process Hermes integration (`__init__.py` seams + tool/hooks). When Hermes activates official `native_hooks` (`moa_fanout_verdict`, `auxiliary_fallback_policy`):

- `gate.native_compatibility()` serves as the single compatibility source of truth across `gate.status()`, Doctor, `/true-moa status`, and `dashboard/plugin_api.py`, checking both profile defaults and every `preset_overrides` entry.
- `state._save()` runs transactional prospective validation across `POST /settings`, `inherit_fields`, and `reset=True`, rejecting edits that introduce Strategic mode under `native_hooks` while always allowing remediation back to `classic` or edits to `enabled`/`language`.
- `handle_moa_fanout_verdict()` aborts any Strategic preset turn with `strategic_native`; confirmed Classic turns with non-empty `session_id` receive scoped Classic grants checked before `strategic_default` so Classic presets keep running while protected release operations fail closed when any release checkpoint is configured.

## Telemetry & Benchmark Suites

- All three `reference_call` producers (`fanout._emit_reference_telemetry`, `fanout._interrupted_recorder`, `gate.handle_post_auxiliary_call`) tag `advisor_mode`, `role="advisor"`, and an immutable `attempt_id` so normal and late completions never double-count.
- `report.summary()` exposes `strategic.tokens` and additive `reference_telemetry.by_mode` (`classic`, `strategic`, and `unknown` for pre-1.9.0 logs).
- `tests/preset_benchmark.py` preserves `--suite true-moa-v1` (default) and adds `--suite tool-loop-v1`, supporting optional `worker_usage` and `advisor_usage` objects with missing-vs-zero fidelity and `complete`/`partial`/`unknown` `cost_status`.
