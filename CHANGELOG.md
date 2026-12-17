# Changelog

All notable changes to the **True MoA** plugin will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.9.4] - 2026-12-17

### Fixed

- Guard `aux._get_cached_client` for `provider="auto"` and `task="moa_reference"` so a client cached while the gate was disabled is never reused after enabling True MoA mid-process.
- Share explicit failure-status detection between `is_benign_exit()` and `tool_failure()` so benign-exit suppression does not mask `timed_out` states or `verification_evidence.status` failures (`failure`, `error`) when an allowlisted read-only command exits `1`.

## [1.9.3] - 2026-12-17

### Changed

- Pin the modern CI integration and Desktop regression legs to Hermes `1.0.6` (`bfc3c81caa28`) alongside `0.23.2` and `1.0.3`.

### Fixed

- Block `_resolve_auto_route` for `moa_reference` tasks when the gate is armed so unavailable `openrouter`, `custom`, or `auto` advisor routes fail closed instead of silently routing to the aggregator or an unrelated provider.
- Guard malformed queued Gateway `moa_turn_v1` envelopes before delegating to Hermes `restore_moa_turn`, preventing `KeyError` and `TypeError` when `moa_turn_v1` is not a dict or lacks a non-empty string `preset`.
- Detect tool failures reported via `state`, `conclusion`, or `verification_evidence.status` even when `exit_code` is `0`.

## [1.9.2] - 2026-12-16

### Changed

- Verify one of two seam layouts per Hermes core (`modern_8` on Hermes `1.0.5` and later, `legacy_9` on `0.23.0`–`1.0.3`), reject any partial mix of the legacy one-shot hooks and any later layout drift, and report the verified seam total in `gate.status()`, Doctor, `/true-moa status` and the Desktop badge instead of a fixed nine.
- Run the CI integration matrix on Hermes `0.23.2`, `1.0.3` and `1.0.5` and pin the Desktop regression job to Hermes `1.0.5`, each with the expected seam layout.

### Fixed

- Install on Hermes `1.0.5`, which removed the legacy inline-marker `/moa` seams (`aggregate_moa_context`, `decode_moa_turn`, `_append_moa_context`), so the gate no longer fails to attach and leaves a fresh process on stock fail-open.
- Stop a queued Gateway `/moa` turn with `policy_changed` when its saved policy stamp is missing or the preset policy changed, and ignore malformed queued envelopes instead of raising.
- Keep prepared MoA requests failing closed after a failed forced re-verification.

## [1.9.1] - 2026-12-16

### Changed

- Explain in `plugin.yaml` and both READMEs how to enable the Desktop half and open **Settings → Plugins → True MoA**, so users who land on Hermes's auto-generated `true-moa` form find the Vietnamese UI and the backup model catalog picker.
- Run GitHub Actions on Hermes `1.0.3` instead of `1.0.2` for the integration and Desktop jobs, and add `tests/soak.py --strategic` beside the Classic soak.

### Fixed

- Fix the broken Architecture badge anchor in `README.md` (#2).

## [1.9.0] - 2026-12-16

### Added

- Add per-preset opt-in **Strategic Advisor** mode (`advisor_mode: strategic`, `advisor_budget`, `simulate_advisor`, `review_decisions`, `true_moa_consult`) so the worker runs routine steps directly and consults independent advisors on demand or for design choices, contradictions, irreversible database migrations, and repeated failures while keeping Classic MoA as the default.
- Add opt-in **Release Checkpoints** (`review_before_release`, `review_after_release`, both `false` by default; explicit saved `true` preserved on upgrade) with immutable-target and verified test/CI gates for structured release tools plus cooperative shell release guardrails using fresh single-use UUID4 `rule_key` Hermes approval prompts and strict terminal receipt verification (`SHELL_UNVERIFIED` for plain-text or compound shell output).
- Preview configured retry schedules against elapsed-time, wait-cap, and call-budget limits in Doctor, `/true-moa status`, and Desktop without dispatching model requests, and offer a confirmed paired restore when inheriting one backup field would leave failover enabled without a model.
- Tag every `reference_call` producer with `advisor_mode`, `role="advisor"`, and `attempt_id` deduplication (`report.summary()["strategic"]["tokens"]`, `reference_telemetry["by_mode"]`), and add per-role usage scoring (`worker_usage`, `advisor_usage`, `cost_status`) and `--suite tool-loop-v1` to `tests/preset_benchmark.py`.

### Changed

- Unify turn lifecycle and full sessionless (`session_id=""`) support across Classic and Strategic paths with immutable turn identities, bounded pinned sessionless tracking, typed `Resolution` outcomes, and safe scoped `close()`.
- Enforce strict fail-closed `native_hooks` compatibility through one `gate.native_compatibility()` source of truth, transactional prospective validation in `state._save()` across `POST /settings`, `inherit_fields`, and `reset=True` (allowing remediation back to Classic), scoped Classic grants, and `pre_tool_call` protection when release checkpoints are active.
- Narrow Strategic locking by releasing `group.lock` during advisor HTTP I/O and retry sleeps, backed by a single `Turn.claims` budget ledger, single-flight coalescing, atomic `ReleaseClaim` transitions, and Phase 3 `evidence_gen`/`key_gen`/`seal` revalidation.
- Unify evidence classification, single-command benign-exit detection, positive verifier provenance allowlists, deterministic causal DAG ordering, deferred blank-`turn_id` withdrawal reconciliation, and live `observe_tool` post-edit freshness witnesses across callbacks and transcript history.
- Share a compact profile status endpoint between the Desktop status chip and command palette, add Strategic Desktop controls, `native_hooks` warnings, localized check/verdict/cost formatting, and accessibility labels, and remove 5 dead keys from `true_moa/i18n.py`.

### Fixed

- Recheck removed provider routes before reusing cached destinations, isolate warm backups by profile and preset, validate backup edits inside the locked save across all inheriting presets, and preserve one-shot `/moa` policies across direct and queued Hermes Gateway admission.
- Refresh Classic Adaptive advice on new negative `ci`, `tests`, and `artifact_verified` results before Hermes shortens previews, ignore benign single-command search/diff exits, and reuse assessments on identical retries.
- Distinguish uncertain historical `1.8.1` token zeros (`uncertain_usage_calls`) from measured zeros, average output and latency strictly over measured and individually timed calls, compute reasoning share over calls reporting both counts, and harden daily JSONL reads against torn lines and non-finite numbers.
- Fix Desktop `review_decisions` help text reuse, untranslated Vietnamese Doctor check labels (`advisor_mode`, `legacy_reports`), Profile-defaults `enabled` toggle wording in Strategic mode, missing `release_preview` warnings, and `advisors` count propagation in `dashboard/plugin_api.py`.

## [1.8.1] - 2026-12-13

### Added

- Restore individual preset overrides from Desktop. Retry mode, fixed count and the manual ladder inherit together in one locked update.

### Changed

- Reuse each message signature across adaptive turn and full-context comparisons.
- Read recent events backwards in blocks, skip malformed records and apply the same 90 local calendar days to retention and reporting.

### Fixed

- Keep the current question, tool results and trailing advisory instruction together during chunked trimming. Stop an oversized advisor request before dispatch when the current task cannot fit.
- Verify migrated daily reports before removing their sources. Preserve unrelated files, directories and links in the legacy location, check reparse points only on Windows and surface leftovers in Doctor.
- Reject brief English and Vietnamese refusals that repeat limitations or quote a filename while retaining actionable advice.
- Skip waits for unavailable advisors, count dispatched retries separately from scheduling rounds and identify late results and elapsed limits.
- Align Doctor with runtime behavior when a preset explicitly allows the acting model to serve as an advisor. Duplicate advisors and conflicting backups still fail validation.
- Reject invalid and oversized manual retry schedules in chat and CLI before saving.

## [1.8.0] - 2026-12-13

### Added

- Show effective attempt limits and advisor requirements for the inspected preset. Expand a run to compare planned retry delays, measured waits and provider retry times with individual call durations.
- Doctor warns in English and Vietnamese when the aggregator, an enabled advisor or an active backup is absent from its provider's populated local catalog. The check preserves routing and quorum.
- Add a network-free endurance test, an Electron regression with a dedicated test database outside the default profile and redacted gateway diagnostics, and a bilingual 16-question offline comparison of recorded preset and advisor answers.
- Add preset-specific settings with profile inheritance and confirmed reset in English and Vietnamese. Doctor checks model aliases, auxiliary fallback overlap, retry and cache limits, and integration compatibility.
- Show advisor success, recovery after retries, backup calls, measured P50/P95 latency and known cost coverage in Desktop and the cache report.
- Add an isolated, offline protection check, profile and integration health, ordered backup selection from the Hermes catalog, and advisor history with 1, 7, 30 and 90 day filters.
- Add optional elapsed-time and cooldown budgets, provider Retry-After handling, and an interruptible countdown.

### Changed

- Load filtered history separately and share provider lookups within each health check. Group backup and cache settings in a collapsible section and share keyboard and Save behavior across numeric inputs.
- Isolate offline integration scenarios so an exception in one group still allows independent checks and cleanup to run.
- Separate decision policy, advisor execution, cache control and request delivery from Hermes hook registration. Run loopback HTTP checks using each pinned Hermes core's frozen dependency lock to honor its Pillow override.
- Count rejected and retried advisor attempts, one-shot calls and per-worker durations. Merge daily totals incrementally and keep reading older reports.
- Read current settings in bulk and save grouped updates with the Hermes configuration lock. Run the isolated acceptance suite against two pinned Hermes versions in CI and report skipped native cases explicitly.

### Fixed

- Stop incomplete presets before Hermes can use substitute models. Recheck the selected advisors, aggregator and endpoints before delivery and refresh stale destination entries on the next request.
- Refresh identical advisory contexts when the Hermes turn ID changes, preserving same-turn retries and valid compressed requests.
- Keep numeric request identifiers out of denial classification. Report insufficient advisors consistently in Desktop, CLI and chat.
- Merge preset edits under the Hermes interprocess lock so simultaneous updates and scoped resets preserve unrelated settings.
- Stop retrying an advisor after two consecutive generic HTTP 403 responses in one run. Allow a configured backup to take over and preserve the regular schedule for transient provider signals. Report the early stop accurately in persistent and one-shot turns.
- Ignore invalid preset fields and unusable price amounts. Reject incompatible Hermes parameter changes before installing handlers.
- Recheck delivered advice and the current profile policy before a one-shot request can proceed. Clear stale one-shot state at the turn boundary and refuse prepared requests missing their advisory block.
- Preserve shorter Hermes and preset timeouts when applying the advisor budget. Reserve each implicit fallback model for a single slot across retries.
- Keep the gate active when another profile unloads, report replaced methods, and recover shared bindings on explicit re-verification.
- Stop protected turns with unusable advisors, impossible quorum, missing guidance or a failed one-shot executor. Guard auxiliary fallback routes against aggregator substitution.
- Invalidate advice on policy changes, retain fully recovered results and count failures separately for each replacement model.
- Improve Vietnamese and English refusal handling, distinguish successful tool reports from failures, and align Dashboard metadata with the plugin manifest.

## [1.7.1] - 2026-11-25

### Changed
- Decompose `_FanoutDecisionState.evaluate_batch` into focused single-responsibility helpers (`_score_batch`, `_invalidate_failed_sticky`, `_apply_deferred_sticky`, `_apply_secondary_cascade`, `reset_for_full_retry`) and remove dead `optimize` / `sticky_active_slots` plumbing (`true_moa/gate.py`, `dashboard/plugin_api.py`).

### Fixed
- Prevent rejected blank or refusal advisor responses from surviving Hermes `preserved_healthy` filtering and leaking into aggregator context or `_ref_cache_outputs` in `native_hooks` mode by unifying classification in `_classify_reference_output()` and returning `merge_healthy=False` with a clean full-slot retry reset when `guard_empty_responses` rejects output (`true_moa/gate.py`, `selftest.py`).
- Isolate `PrefixTracker` observations per `(session_id, model_key)` in `handle_post_auxiliary_call` and per `(preset_name, facade_id)` in `_emit_reference_telemetry` so multi-advisor presets and concurrent sessions never overwrite slot `0` and trigger false `miss_model_switched` diagnostics (`true_moa/optimize.py`, `true_moa/gate.py`).
- Measure single-batch provider latency inside `_wrap_run_fanout` instead of summing retry sleep durations, and clear stale `ADAPTIVE_TRACKER` facade state whenever `adaptive_fanout` is turned off (`true_moa/optimize.py`, `true_moa/gate.py`).
- Expose degraded `native_hooks` optimization seam attachment (`opt_seams_degraded`, `opt_seams_error`) via `logger.warning`, `gate.status()`, and Doctor `cache_efficiency` diagnostics instead of failing silently at debug level, and keep measured cache telemetry visible alongside warnings (`true_moa/gate.py`, `true_moa/doctor.py`).
- Localize per-model rows and empty fallbacks cleanly in `/true-moa cache` for both English and Vietnamese (`true_moa/i18n.py`, `true_moa/slash.py`).

---

## [1.7.0] - 2026-11-25

### Added
- **Per-Reference Prefix-Cache Telemetry & Root-Cause Diagnosis (`true_moa/optimize.py`, `true_moa/report.py`, `/true-moa cache`)**: Record privacy-safe per-reference metrics (`input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `reasoning_tokens`, `latency_ms`, char-weighted `prefix_match_pct`) on every fan-out call and diagnose cache misses as `hit`, `partial_hit`, `first_call`, `too_short`, `miss_model_switched`, `miss_prefix_shifted`, `miss_ttl_expired`, `miss_provider_relay`, or `miss_other`.
- **Smart Adaptive Advisor Fan-Out (opt-in `adaptive_fanout`, `adaptive_max_interval`, `adaptive_cache_keepalive_s`, `/true-moa smart`)**: Wraps `MoAChatCompletions._fanout_cache_key` (seam #8) to always run advisors on new user turns, deduplicate retries without double-counting, reuse cached guidance across mechanical tool reads, and refresh automatically on `[tool result:]` error signals, context compression, large deltas (`>= 16 KB`), TTL keepalive (`default 240s`), or max interval (`2..20`, default `5`).
- **Prefix-Safe Chunked Context Trim (`chunked_context_trim`, default on) & Concise Structured Advisory Mode (`concise_advisory`, opt-in)**: Wraps `moa_loop._trim_messages_for_reference` (seam #9) to drop oversized histories in 25% chunks and pin surviving start boundaries across turns while optionally appending static structured guidance without mutating Hermes core prompts.
- **Empty/Refusal Response Guard (`guard_empty_responses`, default on) & Sticky Backup Failover (`fallback_sticky_s`, default `300s`)**: Treat blank HTTP 200 answers or brief bare tool-access refusals as retryable failures, and keep warm healthy backups pinned across consecutive turns within a configurable TTL (auto-invalidating if the sticky backup fails).
- **Doctor Efficiency Audit, CLI Controls & Live Telemetry Card (`doctor.py`, `slash.py`, `cli.py`, `desktop/plugin.js`)**: Add offline `cache_efficiency` diagnostics (`per_iteration` without adaptive fan-out, relay 0%-hit mismatch, verbose outputs), `/true-moa smart|cache` commands, bilingual Desktop controls under Settings > Plugins > True MoA, and a 90-day Reference Cache Telemetry card.

### Changed
- Expand verified runtime seams from 7 to 9 (`moa._fanout_cache_key`, `moa._trim_messages_for_reference`), expose `total_seams` dynamically in status/doctor/Desktop UI, and clear all bounded in-memory trackers via `optimize.reset_trackers()` on gate uninstall.
- Deliver full 1.7.0 telemetry, adaptive fan-out, chunked context trim, concise advisory, empty/refusal guard, and sticky backup failover in hybrid `native_hooks` mode via `pre_auxiliary_call` / `post_auxiliary_call` hooks and the two non-hook optimization seams without patching `moa_loop` retry/abort control.
- Add `hermes_yaml` import fallback alongside `yaml` in `doctor.py` and `selftest.py` so offline checks run natively inside Hermes `0.23.x` environments without extra YAML packages.

---

## [1.6.3] - 2026-11-22

### Fixed
- Preserve `__wrapped__` and the exact `inspect.signature` across all 7 wrapped Hermes seams via `functools.update_wrapper()` in `true_moa/gate.py`, fixing the `AttributeError: '_LoopState' object has no attribute 'kwargs'` crash inside `agent.conversation_loop._run_phase()` across all providers (`A2b`, `L3b`).
- Synchronize `agent.conversation_loop.build_api_request` and clear stale `agent.conversation_loop._PHASE_PARAMS` cache entries during `gate.install()`, install rollback, and `gate.uninstall()` so startup import-order races and runtime unload never leave stale references behind (`L3b`, `I2`).
- Remove the implicit `gate.install()` side effect from `dashboard/plugin_api.py`'s read-only `build_dashboard_snapshot()` (`GET /api/plugins/true-moa/state`) so viewing plugin status never silently re-arms an uninstalled gate (`N10`).

---

## [1.6.2] - 2026-11-21

### Fixed
- Rebind `dashboard/plugin_api.py` submodules (`doctor`, `gate`, `i18n`, `report`, `state`) by live module object identity (`live_gate is not gate`) in addition to package name so `PluginManager.discover_and_load(force=True)` hot-reloads never leave the Dashboard API holding stale unloaded `gate` references (`N10`).

---

## [1.6.1] - 2026-11-21

### Changed
- Consolidate language-locale validation into `state.is_supported_language()` (`state.py`, `i18n.py`) so `slash.configure_language()` supports full regional locale prefixes (such as `en-au`, `vi-vn`) from a single source of truth without duplicating alias sets.

### Fixed
- Bind `dashboard/plugin_api.py` dynamically to `PluginManager`'s active `hermes_plugins.true_moa.true_moa` module (and trigger `discover_and_load()` / `gate.install()` when enabled) so `web_server.py` import-before-discovery never splits runtime state or reports false `gate: inactive` health errors in Settings > Plugins > True MoA (`N10`).
- Localize `hermes true-moa on` failure output in `true_moa/cli.py` via `i18n.msg("armed_fail", ...)` and keep Desktop Command Palette labels in `desktop/plugin.js` synchronized between `English` and `Tiếng Việt`.

---

## [1.6.0] - 2026-11-21

### Added
- **Unified Bilingual Desktop Settings & Health Check UI (`desktop/plugin.js` + `dashboard/plugin_api.py` + `dashboard/manifest.json`)**: Ship an interactive `@hermes/plugin-sdk` Settings page under `Settings > Plugins > True MoA` with instant **English (default) / Tiếng Việt** language switching, progressive disclosure for retry modes (`Manual` / `Sync` / `Custom`) and backup failover, an inline **Doctor** health-check card, 90-day recovery counters, `Ctrl+K` palette commands, and a toggleable status-bar indicator (`N10`).
- **Full Runtime Localization (`true_moa/i18n.py`, `language`, `/true-moa lang`)**: Add `language` (`en` default, `vi` optional) across `state.DEFAULTS`, `plugin.yaml`, `/true-moa lang [en|vi]`, and `hermes true-moa lang [en|vi]`, localizing `slash.py`, `cli.py`, `doctor.py`, and `MoaReferenceOutage` with verified `en`/`vi` key-set parity (`N9`, expanding `selftest.py` to **64 guarantees**).

### Changed
- Rewrite `plugin.yaml` description and all 11 `config_schema` labels and descriptions into pure, plain-language English without mixed Vietnamese phrases or internal Hermes symbol jargon, and broadcast `plugin.true-moa.updated` from `state.save()` so Desktop UI and chat/CLI stay synchronized.
- Include the exact failing advisor model name(s) in live `moa.progress` retry and backup-switch status messages inside `true_moa/gate.py`, and align `SECURITY.md` (`1.6.x`/`1.5.x`) and `CONTRIBUTING.md` (`Python 3.11 & 3.14` CI matrix).

---

## [1.5.2] - 2026-11-18

### Changed
- Include `threading.get_ident()` in `_verdict_session_key` inside `true_moa/gate.py` so concurrent gateway threads sharing Hermes' cached `preset` object remain isolated under `PR #157214` native hooks, expanding `selftest.py` to **62 guarantees** (`N8`).

### Fixed
- Fast-halt immediately in `_FanoutDecisionState.evaluate_batch` whenever permanent `401`/`403`/`404` slot eliminations drop `healthy_count + len(pending_indices)` below `required_healthy` so doomed multi-reference runs never sleep or burn API retries on surviving sibling slots.
- Preserve `native_hooks` mode inside `gate.install()` (and report native hook status in `/true-moa retry`) when `_native_mode_active` is true so `/true-moa on` and `/true-moa retry` never stack 7 in-process monkeypatch wrappers onto active native hooks.

---

## [1.5.1] - 2026-11-18

### Changed
- Unify selective retry, secondary fallback selection, and quorum evaluation into `_FanoutDecisionState` in `true_moa/gate.py` so in-process seam wrapping and `handle_moa_fanout_verdict` share one single state machine with per-turn session isolation and bounded state retention (`_MAX_VERDICT_STATES = 64`), expanding `selftest.py` to **61 guarantees** (`N7`).

### Fixed
- Preserve sibling failing slots in `pending_indices` during multi-reference secondary switches and enforce `healthy_count >= required_healthy` across every exit path so a single backup slot cannot drop concurrent retries or bypass `min_healthy_references == 0` (`all`).
- Narrow `gate.is_non_retryable_failure()` on `HTTP 403` responses to explicit credential/permission rejections (`permission_denied`, `insufficient_permissions`, `access_denied`) and exclude Cloudflare/WAF/quota/capacity markers so transient proxy challenges still retry normally.

---

## [1.5.0] - 2026-11-18

### Added
- **Offline Health Diagnostics (`/true-moa doctor`)**: Add `true_moa/doctor.py` and `/true-moa doctor` (`hermes true-moa doctor`) to audit seam status, PM `pyproject.toml` workspace hygiene, `plugin-data` storage, MoA preset credentials, secondary fallback collisions, and retry-ladder vs `turn_liveness` alignment without network calls.
- **Multi-Reference Quorum Mode (`min_healthy_references` / `/true-moa quorum`)**: Add opt-in quorum threshold (`1..8`, default `0` = strict `all`) so multi-advisor presets can synthesize from `>= K` healthy advisors after full retry and fallback exhaustion without caching degraded runs or ever permitting `0` references.
- **Deterministic `401`/`403`/`404` Fast-Switch & Fast-Halt**: Classify non-recoverable authentication, permission, and missing-model errors via `gate.is_non_retryable_failure()` to switch immediately (`0s` sleep) to `secondary_reference_model` or halt fail-closed without burning backoff sleeps.
- **Official Upstream Hook Bridge (`PR #157214`)**: Add `handle_moa_fanout_verdict`, `handle_auxiliary_fallback_policy`, and automatic `native_hooks` activation when supported by Hermes core while preserving 7-seam in-process wrapping on `0.23.x`.
- **Cross-Platform CI Matrix & Static Typechecking**: Expand `.github/workflows/ci.yml` to `ubuntu-latest` and `windows-latest` across Python `3.11` and `3.14` with `mypy` static typechecking, and extend `selftest.py` to **60 guarantees** (`N1`–`N6`).

### Changed
- Extract one-shot `/moa` aggregator synthesis into `_synthesize_oneshot_guidance()` and standardize wrapper metadata via `_mark_wrapper()` so `hermes plugins validate` passes `no core override` without runtime attribute rebinds.
- Key 90-day report retention pruning per `(report_dir, day)` tuple in `true_moa/report.py` so multi-profile `HERMES_HOME` switches within the same day prune each profile directory independently without touching private state in `selftest.py`.
- Latch completed default-path legacy migration checks per process in `true_moa/state.py` and `true_moa/report.py`, reuse `state.PLUGIN_DIR` as the single plugin-root source of truth, and remove the fixed `time.sleep` thread in `selftest.py` (`L2`).

### Fixed
- Stamp `agent._touch_activity()` during `_sleep()` retry backoffs so Hermes' `agent.turn_liveness` watchdog (`600s` default) never force-aborts an active long retry ladder.
- Suppress premature `[failed: ...]` `moa.reference` cards and `moa.aggregating` phase transitions emitted by `MoAChatCompletions._run_fanout` during intermediate failed retry attempts, emitting the verified advisor set and aggregator transition once when the fan-out settles.

---

## [1.4.1] - 2026-11-18

### Changed
- Move developer lint and test dependencies (`ruff`, `pyyaml`, `pytest`) out of `pyproject.toml` into `requirements-dev.txt`, update `.github/workflows/ci.yml` and contributor setup docs accordingly, and expand `selftest.py` to **54 guarantees** (`M1`, `M2`, `Z4` plus `test_pyproject_is_tooling_only`).

### Fixed
- Strip `[project]` and `[project.optional-dependencies]` from `pyproject.toml` so `pm.plugin_declarations.read_python_declaration()` keeps `installs_packages == False` instead of enrolling `true-moa` as a `uv` workspace member and triggering repeated Hermes Python environment rebuilds.
- Relocate runtime `state.json` and `reports/gate-YYYYMMDD.jsonl` from `plugins/true-moa/` to `<HERMES_HOME>/plugin-data/true-moa/` with automatic one-time migration and legacy cleanup so `gate_installed` telemetry writes never invalidate `pm.venv_is_current()` or stall Hermes Desktop startup.

---

## [1.4.0] - 2026-11-18

### Added
- **Selective Failed-Slot Retry**: In multi-reference presets, `true_moa/gate.py` now preserves outputs from already-healthy advisors across retries and re-queries only failing slots, keeping cache, trace, and accounting coherent without duplicate advisor calls.
- **One-Shot `/moa` Fail-Closed Coverage**: Extend the gate to `moa_loop.aggregate_moa_context` and `turn_api_request.build_api_request` (7 total verified seams) so one-shot `/moa` turns receive the same retry ladder, secondary fallback, and fail-closed halt before the main model acts.
- **Interruptible Retry Sleep**: `_sleep()` polls `agent._interrupt_requested` every `0.1s` and raises `InterruptedError` into Hermes' native interrupt handler instead of holding a cancelled turn across long backoff sleeps or retrying `[skipped: interrupted by user]` notes.
- **Cascading Secondary Reference Chains**: `secondary_reference_model` now accepts comma-separated `provider:model` lists (`parse_reference_model_chain`), advancing sequentially across healthy non-aggregator backups without adding extra schema keys.
- **Interactive Slash & CLI Ladder/Fallback Controls**: Support `/true-moa ladder [sync | custom <N> | s1,s2,...]` and `/true-moa fallback [off | [<attempts>] <provider:model[,...]>]` identically in chat and `hermes true-moa`.
- **Rolling 90-Day Telemetry Retention**: `true_moa/report.py` automatically prunes `gate-YYYYMMDD.jsonl` files older than 90 days and bounds `summary()` to the active retention window.
- Expand the offline acceptance suite in `selftest.py` from 44 to **51 guarantees** (`K5–K6`, `L1–L4`, `J8`) and add CLI/chain contract tests in `tests/test_static_contract.py`.

### Changed
- Consolidate all manifest, `tomllib`, and CLI parser checks into `tests/test_static_contract.py` so `.github/workflows/ci.yml` executes a single source of truth, and switch `selftest.py` core imports to `importlib.import_module` so `hermes plugins validate` passes with zero private-import warnings.

### Fixed
- Fix `hermes true-moa ladder <steps>` failing with `argparse: unrecognized arguments` when arguments were passed as shown in `--help`.
- Guard secondary reference switching on remaining ladder/sleep budget (`has_next_attempt`) so `fallback_activated` and `reference_fallback_switched` never fire on the terminal attempt when zero retries remain.

---

## [1.3.1] - 2026-11-18

### Changed
- Canonicalize custom-provider slot comparison via `resolve_runtime_provider` endpoint identity in `true_moa/gate.py` so alias pairs (e.g. `be` vs `beat`) are recognized as the same endpoint in aggregator-impersonation and failed-primary checks.
- Track `reference_fallback_switched` in `true_moa.report.summary()` counters and surface fallback switch counts in `/true-moa status` and `/true-moa report`.
- Enforce single-source version parity across `plugin.yaml`, `pyproject.toml`, and `true_moa/gate.py` (`PLUGIN_VERSION`) in CI and `tests/test_static_contract.py`, remove write-only `_cache` state from `true_moa/state.py`, drop legacy `cache_success_only` test input from `selftest.py`, and align issue templates with the 9-key schema.

### Fixed
- Keep `_true_moa_outage["fallback_activated"]` `False` (and `switched_from` empty) when a configured `secondary_reference_model` matches a failed primary reference and fallback is skipped.

---

## [1.3.0] - 2026-11-18

### Added
- **Secondary Reference Fallback** (opt-in, default off): `enable_secondary_fallback`, `secondary_reference_model`, and `fallback_trigger_attempts` let the gate switch to a secondary reference after repeated primary failures. A secondary matching the aggregator or using the `moa` provider is refused, and a dual outage still halts the turn — the strict fail-closed policy is unchanged.
- The canonical `selftest.py` carries the **44 guarantees** (J/K/Z groups) inherited from commit `dc302cc`, including a hard `save_config` trap and SHA-256 checks proving live `config.yaml` / `state.json` stay untouched. No guarantee is added or removed. Relative to `dc302cc` the only assertion change is `J1`, which tracks 1.3.0; the second duplicate `H2` check (`UI changes are visible ...`) is relabeled `H2b` so all 44 labels are distinct, with its assertion unchanged. The test tiers (CI static vs. local live) and the docs are aligned with that suite here.

### Fixed
- CI manifest validation derives the settings schema solely from `plugin.yaml` / `state.DEFAULTS` (PR #1 run `43656528162` failed on a stale hard-coded six-key set). Both key sets are compared for exact equality, not subset, so drift in either source fails the step.
- Split the test tiers: CI runs `ruff check .`, the manifest check and `tests/test_static_contract.py` **only** — it never collects the live suite, so no test is skipped there. The 44 live guarantees remain a local Hermes-environment check to report in the PR.
- `tests/test_gate.py` is now a thin wrapper around `selftest.py` instead of a verbatim copy of its 36-check predecessor. Measured with AST over both trees: `v1.2.0` had 36 `check()` calls (35 distinct labels, `H2` twice) and the suite now has 44 calls / 44 distinct labels. 33 assertion bodies are unchanged; `J1` tracks 1.3.0 and `J3` adds `enable_secondary_fallback` to the boolean set. The second duplicate `H2` check is relabeled `H2b` with an unchanged body, and 8 new labels are added (J4e, K1-K4, Z1-Z3). `J2`'s message was renamed from "six" to "nine fields" with an unchanged body. No recovery guarantee was dropped.
- Pinned `ruff==0.17.5`, `pyyaml==6.0.3`, `pytest==8.3.4` in CI and `[project.optional-dependencies].dev`; CI and CONTRIBUTING both use `ruff check .`.
- `selftest.py` resolves the MoA preset from `moa.default_preset`, falling back to the first preset with an enabled reference, instead of the removed hard-coded `main` preset. The live suite now runs on a stock config without `TRUE_MOA_TEST_PRESET`, and exits with an explicit error when no preset carries an enabled reference.
- Bilingual docs list all nine settings, report 44 guarantees, and give a verified Python 3.11 dev-venv recipe (Windows `py -3.11`, Linux/macOS `python3.11`, plus `ruamel.yaml` for the Hermes-core live suite).

---

## [1.2.0] - 2026-11-14

### Added
- **Sync with Hermes API Retries (`sync_hermes_retries`)**: Optional toggle in Settings > Plugins > true-moa that automatically inherits the retry count configured in Hermes Agent limits (`agent.api_max_retries`) and dynamically generates an adaptive backoff ladder.
- **Custom Reference Retries (`custom_retries`)**: Direct numerical attempt counter (e.g. 5, 13) that takes highest precedence over manual ladders and sync mode.
- **Adaptive Ladder Generator**: Progressive backoff schedule (`10s → 15s → 20s → 30s → 45s → 60s...`) supporting up to 25 attempts.
- **Source Attribution Telemetry**: `/true-moa status` and CLI output now clearly attribute the active ladder source (`[custom: N attempts]`, `[sync: N attempts]`, or `[manual: N attempts]`).
- **Telemetry Sandbox Isolation**: Selftest suite now runs in an isolated ephemeral directory, ensuring offline verification never pollutes operational telemetry files.
- Extended architectural recovery test suite to **36 guarantees**.

### Changed
- Clarified error message when the recovery ladder is exhausted: now displays the active ladder schedule to prevent user confusion with global agent settings.
- Raised internal ladder truncation ceiling from 10 to 24 steps in state normalizer.

---

## [1.1.0] - 2026-11-10

### Added
- Full Hermes Plugin manifest (`plugin.yaml`) with four declarative `config_schema` fields rendered natively in Hermes Desktop (**Settings > Plugins > true-moa**).
- Two-way settings synchronization: In-process `PluginContext` configuration binds live to `state.json` and CLI without drift.
- Unconditional failure cache clearing: Poisoned advisories containing `[failed: ...]` are purged immediately regardless of user configuration.
- Offline acceptance test suite (`selftest.py`) verifying 30 recovery guarantees.

### Changed
- Clarified `max_wait_budget_s` semantics: acts strictly as a cumulative sleep-budget cap between retries, rather than a hard total-turn RTO.

---

## [1.0.0] - 2026-11-09

### Added
- Initial release of **True MoA** plugin for Hermes Agent `>=0.23.0`.
- In-process monkeypatching of 5 critical Hermes seams (`moa.prepare`, `moa.create`, `moa._run_fanout`, `moa._build_guidance`, `aux._try_main_agent_model_fallback`).
- Strict fail-closed policy: completely prevents the Aggregator model from generating standalone answers when reference models fail.
- Blocked Aggregator fallback: prevents auxiliary client from silently answering reference prompts with the aggregator model.
- Append-only gate telemetry logging (`reports/gate-YYYYMMDD.jsonl`).
- Interactive slash command `/true-moa` for on-the-fly toggling.
