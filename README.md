# True MoA (Mixture of Agents Strict Failover)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-blueviolet.svg)](https://hermes-agent.nousresearch.com)
[![Version](https://img.shields.io/badge/version-1.9.2-green.svg)](CHANGELOG.md)
[![Architecture: Fail-Closed](https://img.shields.io/badge/Architecture-Fail--Closed-red.svg)](#architectural-seams--guarantees)

[ **English** ](README.md) | [ **Tiếng Việt** ](README.vi.md)

---

**True MoA** is an in-process, zero-core-modification reliability plugin for [Hermes Agent](https://github.com/NousResearch/Hermes-Agent) (`>=0.23.0`). 

It enforces a **strict fail-closed policy** for Classic Mixture of Agents (MoA) and adds an opt-in **Strategic Advisor** mode: in Classic mode, failed advisors are retried with warm-pinned backup failover, broken advisories are never cached, and the aggregator is blocked from acting alone; in Strategic mode, the worker runs routine steps directly and consults independent advisors on demand or at selected checkpoints.

---

## The Problem: Stock MoA is Fail-Open

In stock Hermes MoA implementations, reference model failures are designed to be fail-open:
- If a reference model fails or times out, its response is replaced with a `[failed: ...]` string.
- The Aggregator is instructed to *"act on your own judgment"*, silently answering user requests as if it were a solo model.
- Broken responses are cached in the fan-out cache, polluting subsequent turns.
- If auxiliary fallback is enabled, the system may even silently answer reference tasks using the aggregator model itself.

```mermaid
flowchart TD
    subgraph Stock_Hermes_MoA [Stock Hermes MoA: Fail-Open]
        A1[User Prompt] --> B1[Fan-out to Reference Models]
        B1 -->|Reference Fails / Times out| C1[Advisory: '[failed: timeout]']
        C1 --> D1[Aggregator Model Acts Alone]
        D1 --> E1[User receives unverified answer]
        C1 -.-> F1[Fan-out Cache Poisoned]
    end

    subgraph True_MoA_Gate [True MoA: Fail-Closed & Verified]
        A2[User Prompt] --> B2[Fan-out to Reference Models]
        B2 -->|Reference Fails| C2{Retry Ladder / Sync Active?}
        C2 -->|Retries Remaining| D2[Progressive Sleep & Auto Retry]
        D2 --> B2
        C2 -->|Ladder Exhausted| E2[Halt Turn Gracefully]
        E2 --> F2[Fail-Closed: Prevent Aggregator From Acting]
        E2 --> G2[Purge Cache Unconditionally]
        B2 -->|Reference Succeeds| H2[Aggregator Synthesizes Verified Guidance]
    end

    style Stock_Hermes_MoA fill:#ffebee,stroke:#c62828,stroke-width:2px
    style True_MoA_Gate fill:#e8f5e9,stroke:#2e7d32,stroke-width:2px
```

---

## Key Features

1. **Strict Fail-Closed Enforcement (`gate.py`):**
   - When reference models fail across the ladder, the turn halts cleanly through Hermes' error handler before the Aggregator can generate an unguided response.
2. **Aggregator Fallback Blocking:**
   - Auxiliary fallbacks for `moa_reference` tasks are intercepted and refused (`(None, None, "")`). The aggregator model never answers for its own references.
3. **Adaptive Retry Ladder & Hermes Synchronization (v1.2.0):**
   - **Sync Mode:** Optionally inherits `agent.api_max_retries` from Hermes configuration (e.g. 13 attempts) and generates a progressive backoff ladder (`10s → 15s → 20s → 30s → 45s → 60s...`).
   - **Custom Counter:** Enter a direct attempt count (e.g. `5` or `13`) without manually entering arrays.
   - **Manual Ladder:** Configure exact per-step sleep durations.
4. **Unconditional Cache Hygiene:**
   - Any advisory containing `[failed: ...]` immediately purges `_ref_cache_outputs` and `_ref_cache_key`, preventing poisoned results from bleeding across turns.
5. **Zero Core Modifications:**
   - 100% in-process plugin. Operates without altering any core Hermes codebase files, ensuring clean upgrades when Hermes updates.
6. **Smart Prefix-Cache Optimization & Telemetry (v1.7.0):**
   - **Per-Reference Cache Diagnostics (`/true-moa cache`):** Tracks uncached/cached/output/reasoning tokens per advisor slot cleanly without logging prompt text and diagnoses misses (`miss_prefix_shifted`, `miss_ttl_expired`, `miss_model_switched`, `miss_provider_relay`).
   - **Smart Adaptive Fan-Out (opt-in):** Runs advisors on every user turn, skips redundant mechanical tool-loop steps, and refreshes on tool failures, context shrinkage, large deltas, TTL keepalive, or max step interval.
   - **Prefix-Safe Chunked Trim & Concise Advisory:** Preserves KV prefixes when trimming oversized advisor histories and optionally appends static 3-part formatting instructions.
   - **Empty/Refusal Guard & Sticky Warm Backup:** Retries blank/refusal HTTP 200 responses and keeps healthy backups pinned for a configurable TTL.
7. **Bilingual Desktop UI, Preset Overrides & Live Control (`en` / `vi`):**
   - `/true-moa status`, `/true-moa smart`, `/true-moa cache`, `/true-moa doctor`, `/true-moa lang [en|vi]`, `/true-moa on`, `/true-moa off`, `/true-moa report`.
   - Interactive bilingual panel (`English` default + `Tiếng Việt`) in **Settings > Plugins > True MoA** with per-preset overrides and inheritance, retry previews, live Doctor diagnostics, advisor cache KPIs, `Ctrl+K` actions, and an optional status-bar indicator.
8. **Strategic Advisor Mode (opt-in, per-preset):**
   - Select **Strategic Advisor** per preset so the worker handles routine work directly, calls `true_moa_consult` on demand, and triggers independent reviews on design choices, contradictions, irreversible database migrations, and repeated failures under a hard per-turn call budget.
   - Optional release checkpoints (`review_before_release`, `review_after_release`, off by default) add structured evidence verification and cooperative shell release guardrails. See [Strategic Advisor Reference](docs/feat/strategic-advisor.md).

---

## Installation

### Method 1: Using Hermes Plugin CLI (Recommended)

```bash
hermes plugins install https://github.com/sovergarden-dev/trueMoA
```

Enable the plugin:
```bash
hermes plugins enable true-moa
```

### Method 2: Manual Installation

Clone or copy this repository into your local Hermes plugins directory:

**Windows:**
```powershell
git clone https://github.com/sovergarden-dev/trueMoA.git "$env:LOCALAPPDATA\hermes\plugins\true-moa"
hermes plugins enable true-moa
```

**Linux / macOS:**
```bash
git clone https://github.com/sovergarden-dev/trueMoA.git ~/.hermes/plugins/true-moa
hermes plugins enable true-moa
```

Verify installation:
```bash
hermes true-moa status
```

---

## Configuration

Edit True MoA settings in **Settings → Plugins → True MoA**, with slash commands, or in `config.yaml`.

### Opening the Full Desktop UI

Hermes keeps the Desktop half of a unified plugin opt-in, so opening the lowercase **Settings → Plugins → true-moa** page shows Hermes's auto-generated English form with plain text inputs and no model picker.

1. Enable the plugin with `hermes plugins enable true-moa`, then turn on True MoA's Desktop half in Hermes **Plugins**.
2. Restart Hermes Gateway and Desktop.
3. Open **Settings → Plugins → True MoA** in the global Settings (outside a pinned Agent Settings profile) to switch to Vietnamese (`vi`), choose backup models from the catalog with **Add model**, and review run history.

| Setting | Type | Default | Description |
| :--- | :---: | :---: | :--- |
| **`language`** | `string` | `"en"` | Display language across Settings UI, `/true-moa` chat commands, CLI output, health checks, and outage notices (`"en"` = English default, `"vi"` = Vietnamese). |
| **`enabled`** | `boolean` | `true` | Toggle the strict fail-closed gate. When off, Hermes reverts to default fail-open behavior. |
| **`sync_hermes_retries`** | `boolean` | `false` | When enabled, automatically adopts the attempt count from `Settings > Advanced > Agent limits > API Retries` and generates an adaptive ladder. |
| **`custom_retries`** | `number` | `0` | Direct numerical attempt count (e.g. `5` or `13`). Takes highest precedence when `> 0`. `0` uses sync or manual ladder. |
| **`block_aggregator_fallback`** | `boolean` | `true` | Prevents the aggregator model from answering reference calls on failure or rate-limit. |
| **`max_wait_budget_s`** | `number` | `0` | Caps cumulative sleep time between retries (seconds). `0` uses the full ladder. (Does not abort in-flight HTTP requests). |
| **`max_elapsed_s`** | `number` | `0` | Time budget in seconds for one advisor fan-out, including retries. Each request uses the shorter of the remaining budget and the effective Hermes or preset timeout. Late advice is rejected. Zero disables this budget. |
| **`cooldown_s`** | `number` | `0` | Pause a model for 1-3600 seconds after `fallback_trigger_attempts` consecutive failures. A later request probes it after the pause. Zero disables cooldown. |
| **`enable_secondary_fallback`** | `boolean` | `false` | **Opt-in.** After repeated primary-reference failures, switch to a secondary reference for the remaining retries. Off by default; the gate stays fail-closed. |
| **`secondary_reference_model`** | `string` | `""` | Secondary reference in `provider:model` form, or a comma-separated cascade (`p1:m1, p2:m2`). Ignored when the toggle is off or empty. |
| **`fallback_trigger_attempts`** | `number` | `2` | Failed primary attempts before switching (clamped to `1..10`). |
| **`fallback_sticky_s`** | `number` | `300` | Seconds (`0..3600`, `0` = off) to keep routing directly to a healthy backup after switching so its prompt cache stays warm. |
| **`min_healthy_references`** | `number` | `0` | `0` (default) requires **all** enabled references to succeed. `1..8` enables Quorum mode: after retries/fallback exhaust, accepts `>= K` healthy advisors without caching degraded runs (`0` advisors never allowed). |
| **`adaptive_fanout`** | `boolean` | `false` | In Classic mode, refresh advice on new sessions, new user turns, new tool errors, compaction, large deltas, and TTL keepalive. Checks original tool results before Hermes shortens previews, counts negative `ci`, `tests`, or `artifact_verified` results as errors, ignores benign single-command search/diff exits, and reuses advice on identical retries. |
| **`adaptive_max_interval`** | `number` | `5` | Maximum tool iterations (`2..20`) before Smart Adaptive Fan-Out forces a fresh advisor check-in. |
| **`adaptive_cache_keepalive_s`** | `number` | `240` | Seconds (`0..3600`, `0` = off) before forcing an advisor refresh during a long tool loop to keep the provider's 5-minute prefix cache warm. |
| **`chunked_context_trim`** | `boolean` | `true` | Trim older history toward 75% of the available window. Keep the current task and its tool results together. If those alone exceed the available space, the advisor request stops before sending. |
| **`concise_advisory`** | `boolean` | `false` | **Opt-in.** Append a static 3-section formatting instruction to the reference system prompt to cut verbose output/reasoning spend without altering prefix cache. |
| **`guard_empty_responses`** | `boolean` | `true` | Treat empty HTTP 200 answers or brief bare tool-access refusals from advisors as retryable failures. |
| **`ladder`** | `list` | `[15, 30, 60, 60, 60]` | Manual array of sleep intervals (seconds) between retries (used when sync and custom are inactive). |
| **`preset_overrides`** | `list` | `[]` | A list of `name` and `settings` pairs in `plugins.entries.true-moa.settings`. Omitted fields inherit profile settings. |

Both modes bind each prepared request to its original session and turn, with full sessionless (`session_id=""`) support across request preparation, build, delivery, `true_moa_consult`, and tool hooks. Concurrent sessionless clients stay isolated by client instance and turn ID; supply stable turn IDs when running overlapping tasks.

### Strategic Advisor

In **Settings → Plugins → True MoA → Settings for**, choose a Hermes MoA preset and set **Advisor mode → Strategic Advisor** (Classic MoA remains the default for existing profiles). The preset's aggregator acts as the **Worker** and its enabled references act as **Advisors** in fresh contexts.

| Setting | Default | Effect |
| --- | :---: | --- |
| `advisor_mode` | `classic` | Select `strategic` for on-demand consultation and automatic decision/failure reviews. |
| `advisor_budget` | `4` | Maximum advisor dispatches per user turn (0-32), including retries and backups. Zero disables consultations and blocks enabled release checkpoints. |
| `simulate_advisor` | `false` | Estimate advisor input tokens (UTF-8 bytes / 4) without calling advisors. The worker still runs. Simulation cannot approve enabled release checkpoints. |
| `review_decisions` | `true` | Review design choices, contradictions, irreversible database migrations, and repeated tool failures. |
| `review_before_release` | `false` | **Opt-in.** Require pre-release evidence and `APPROVE` for structured release tools; run pre-release checks and request per-command human approval for recognized shell release commands. |
| `review_after_release` | `false` | **Opt-in.** Reserve a fresh review batch for confirmed structured release receipts after execution. Plain-text or compound shell output settles as `UNCONFIRMED`. |

- **Core workflow (`review_before_release` / `review_after_release` off by default):** The worker runs routine steps directly and calls `true_moa_consult` (bundling question, options, and evidence) when it needs advice. Advisors return structured verdicts (`APPROVE`, `REVISE`, `NEED_EVIDENCE`, `BLOCK`, `ESCALATE`). Advisor reviews are guidance, never user authorization to publish or roll back. Explicit saved `true` values on upgraded profiles are preserved.
- **Honest release checkpoint scope (opt-in):** Structured tools (`create_release`, `release_create`, `publish_release`, `deploy`, `publish_package`) require an immutable commit or SHA-256 digest, verified test/CI evidence from recognized verifier tools, and `APPROVE`; post-release confirmation requires an explicit positive terminal receipt (`published: true`, ISO-8601 `published_at`, or terminal state `published`/`released`/`deployed`). Recognized shell release commands (`gh release create`, `docker push`, `docker buildx build --push`, `npm`/`pnpm`/`yarn`/`cargo`/`uv publish`, `twine upload`, tag `git push`) are a **cooperative-agent guardrail, not an unbypassable shell sandbox**: multi-release or ambiguous compound commands are blocked, single commands run pre-release checks without deadlocking package CLIs, and approved shell releases request Hermes human approval via a fresh single-use UUID4 `rule_key`. Note: Hermes operator allow policies (`approvals.cron_mode`, `single_query`, YOLO mode) can auto-approve Hermes approval prompts, whereas advisor vetoes and simulation return hard `block` actions that approval policies cannot bypass.
- **Native hooks fail-closed:** Strategic Advisor requires in-process Hermes integration. If Hermes enables official `native_hooks`, Strategic presets (in profile defaults or `preset_overrides`) fail closed across status, Doctor, Dashboard, and `moa_fanout_verdict`, while confirmed Classic turns keep running and operators can switch presets back to Classic immediately.
- **Detailed contract:** See [Strategic Advisor Reference](docs/feat/strategic-advisor.md) for the complete 2×2 checkpoint matrix, verifier provenance allowlists, causal ordering, lock narrowing, and telemetry schema.

### Profile and preset settings

Under **Settings → Plugins → True MoA → Settings for**, choose **Profile defaults** or a named Hermes preset. The main protection switch and language apply to the profile. Other edits in a preset apply to that preset alone. Select **Use profile default** beside a custom setting to restore inheritance for that item. Retry mode, fixed count and manual waits reset together. **Restore defaults** asks for confirmation before removing every override in this preset. The CLI and slash commands edit profile defaults. The health check uses the selected preset, or the active or default preset in the profile view.

If restoring one backup setting would enable failover with an empty list, choose **Restore both backup settings** or **Cancel**. If a preset blocks a change to profile defaults, choose a backup or turn off failover in the named preset first. A warm backup belongs to its profile and preset. Changing the ordered chain or its retention time invalidates the old choice.

The header identifies the preset under inspection and the required and active advisor counts. In Classic, the configured attempts per advisor and the forecast appear together. The forecast assumes immediate failures and applies the time and wait limits. For example, with five attempts and the generated schedule, a five-second limit allows one attempt and a twenty-second limit allows two. Use `/true-moa status` or `hermes true-moa status` to inspect the active or default preset. A preset with too few advisors reports **NOT READY** even if all integration points are installed.

True MoA records the preset and its policy for queued one-shot requests. An older unnamed selection can run when its normalized settings identify one preset or all matches have the same effective policy. If the matches differ or the saved policy changes, select the preset again and retry. Explicit `/moa` consultations report exhausted budgets and invalid verdicts. Direct custom configurations remain supported. True MoA rechecks cached routes when a provider or address disappears.

### Retry precedence

$$\text{custom\_retries} > 0 \;\longrightarrow\; \text{sync\_hermes\_retries: true} \;\longrightarrow\; \text{manual ladder}$$

Manual schedules accept 1 to 24 non-negative waits in seconds, including zero and fractional values. An invalid schedule leaves the previous settings in place.

**Retry preview** estimates attempts and total waits for immediate transient failures with no backup switch or provider-requested delay. With 13 configured attempts and a first wait of 10 seconds, an elapsed limit of 5 seconds allows one attempt. A 20-second limit allows two. A wait cap can shorten a delay. Actual request durations and provider responses affect the outcome.

### Checking a turn

The status chip shows readiness for the current profile. Choose a MoA preset in chat or use `/moa` to request advice. Select today, 7, 30 or 90 days to inspect profile totals and up to 12 recent runs. The history filter reads only the selected period's telemetry. The chip reads a compact status. Overlapping reads can reuse a matching health result for three seconds. The request path verifies its own destinations.

Expand a run to see each call's duration, timing source, HTTP status when available and outcome. Retry waits show the planned delay and the measured duration when recorded. A positive `Retry-After` adds the provider's retry time. Use **Stop** to cancel a wait.

Doctor checks for aliases pointing to the same endpoint and model, conflicting backup routes, retry delays that reach the Hermes inactivity timeout, unreachable backup thresholds and cache refresh intervals that reach the configured lifetime. It also identifies incompatible methods and missing timing hooks. When self-answer protection is off, Doctor warns if an advisor shares the aggregator's model and endpoint. Duplicate advisors and conflicting backups still fail the check.

**Model routing** compares the exact model IDs for the aggregator, enabled advisors and active backups with each provider's saved catalog. A missing ID produces a warning when that catalog contains entries. Check the ID or refresh the catalog in Hermes, then run Doctor again. A dynamic provider can serve models beyond its saved list. Doctor leaves the preset usable and makes no model request for this check.

True MoA stops dispatching to a route as soon as Hermes reports an explicit HTTP 403 permission denial. In mock tests with an agent, Hermes 0.23.0 retried a streaming request without streaming, sending two HTTP requests for one dispatch. Versions 0.23.1, 0.23.2 and 1.0.1–1.0.3 sent one. All six sent one without an agent. A generic 403 gets one confirmation retry if the schedule and budgets permit. A second consecutive generic 403 on the same advisor route triggers an eligible backup or a quorum decision. If quorum is impossible, the turn stops before synthesis. Rate limits, proxy challenges, temporary capacity problems and positive Retry-After delays follow the regular retry policy. Each turn and replacement model starts with a fresh count. The status and error details drive this decision. Digits embedded in a request ID do not count as an HTTP status.

Choose a provider and model for the aggregator and each advisor. The in-process gate checks the saved preset before dispatch, including older single-object and JSON-list formats. An incomplete slot, a disabled preset, an empty list or insufficient distinct enabled advisors stops the turn. Select **Re-verify Gate** if a runtime reload leaves methods missing.

When Hermes supplies a turn ID, each new turn starts with fresh advice even if the entire advisor context repeats. A retry or compression within the same turn can reuse valid guidance. If the selected models or their configured endpoints change before delivery, start the turn again.

For one-shot `/moa`, True MoA checks that the advice survived context selection and request middleware. A change to the protection policy or removal of the advice stops the request. The check uses an in-memory digest scoped to the turn. When self-answering is blocked, a configured Hermes fallback model can fill only one advisor slot per fan-out.

### Secondary Reference Fallback (opt-in)

Expand **Backup and cache settings**. Use **Add from Hermes** to build the ordered list, move entries with the arrow buttons, then save before enabling failover. A backup must differ from the acting model and active advisors. Each replacement has its own failure count.

Disabled by default. When `enable_secondary_fallback` is on and a reference has failed `fallback_trigger_attempts` times, the gate swaps in `secondary_reference_model` for the remaining ladder steps and emits a `reference_fallback_switched` telemetry event. Healthy references are retained.

The switch **never relaxes the fail-closed guarantee**:

- If the secondary also fails, the turn still halts — no aggregator-alone answer.
- A secondary matching the aggregator (or using the `moa` provider) is refused, preventing aggregator impersonation.
- Failed advisories are still never cached.

---

## CLI & Slash Commands

In any active Hermes session:
- `/true-moa status` — Inspect gate state, active ladder, smart cache mode, and outage telemetry.
- `/true-moa smart [on|off | concise on|off | trim on|off | empty on|off | interval <N> | keepalive <S> | sticky <S>]` — View or update smart caching & cost controls.
- `/true-moa cache` — Show 90-day per-reference prefix cache hit %, token usage, and root-cause miss breakdown.
- `/true-moa lang [en | vi]` — Show or switch True MoA display language between English (`en`, default) and Vietnamese (`vi`).
- `/true-moa on` / `/true-moa off` — Arm or temporarily disarm the gate.
- `/true-moa ladder [sync | custom <N> | 10,20,40]` — Show or update the retry ladder in place.
- `/true-moa fallback [off | [<attempts>] <provider:model[,...]>]` — Show, arm, or disable secondary reference fallback.
- `/true-moa quorum [all | <1..8>]` — Require every reference (`all`) or at least `K` healthy advisors after retries.
- `/true-moa doctor` — Run offline health diagnostics across seams, PM workspace hygiene, presets, credentials, and cache efficiency.
- `/true-moa report` — Display recent gate failure and retry telemetry (90-day rolling retention).
- `/true-moa retry` — Force re-probe and re-wrap all verified seams.

From terminal:
```bash
hermes true-moa status
hermes true-moa smart on
hermes true-moa cache
hermes true-moa doctor
hermes true-moa lang vi
hermes true-moa lang en
hermes true-moa on
hermes true-moa off
hermes true-moa ladder 10,20,40
hermes true-moa fallback 2 bdd:gemini-3.8-flash
hermes true-moa quorum 2
```

---

<a id="architecture"></a>
## Architectural Seams & Guarantees

In-process mode verifies eight core methods on Hermes 1.0.5 and later (nine on Hermes 0.23.0–1.0.3, which still ship the legacy inline-marker one-shot hook), shares their dispatchers across profiles, and registers the Strategic tool (`true_moa_consult`) and lifecycle hooks (`pre_tool_call`, `post_tool_call`, `on_session_end`). Additional adapters cover the one-shot request boundary, auxiliary fallback selection, and per-worker timing. The last profile releases the dispatchers. When Hermes exposes official `native_hooks` (`moa_fanout_verdict`, `auxiliary_fallback_policy`), Hermes owns Classic retry dispatch while Strategic presets fail closed until switched back to Classic.

| Seam | Rule & Guarantee |
| :--- | :--- |
| `MoAChatCompletions.prepare` | Catches outage or user interrupt during request assembly, returning a tagged stub for clean loop handling. |
| `MoAChatCompletions.create` | Raises `MoaReferenceOutage` or `InterruptedError` inside Hermes' retry loop so turns finalize cleanly. |
| `MoAChatCompletions._run_fanout` | Retries only failed slots, cascades warm-pinned secondary backups, rejects empty/refusal answers, records per-reference telemetry, wakes on user Stop, and purges failed caches. |
| `MoAChatCompletions._build_guidance` | Ensures an all-failed advisory list never converts to unguided prompt text. |
| `MoAChatCompletions._fanout_cache_key` | Runs Smart Adaptive Fan-Out decisions to skip redundant mechanical tool iterations while keeping errors/compaction/keepalive covered. |
| `moa_loop._trim_messages_for_reference` | Applies static concise advisory guidance and prefix-safe 25% chunked history trimming when over window. |
| `moa_loop.aggregate_moa_context` | Hermes 0.23.0–1.0.3 only (removed in 1.0.5, where `/moa` runs as a queued Gateway turn): extends selective retry, secondary fallback, and fail-closed gating to one-shot `/moa` turns. |
| `turn_api_request.build_api_request` | Surfaces one-shot `/moa` outages inside Hermes' API error handler before the main model is called. |
| `auxiliary_client._try_main_agent_model_fallback` | Refuses fallback for `moa_reference` tasks (`(None, None, "")`). |

### Running the Acceptance Test Suite

Use a Python 3.11+ development environment for the independent checks.

````bash
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m mypy true_moa tests/test_static_contract.py tests/preset_benchmark.py
python -m pytest tests/test_static_contract.py -q -rs
````

Run `python selftest.py` from the plugin root using a Python environment with Hermes and its dependencies installed. The runner creates a temporary profile with a synthetic preset, blocks outbound calls, and removes the profile on exit. The same probe is available under **Settings → Plugins → True MoA → Test protection offline**.

Run `python tests/http_acceptance.py` in the same environment to exercise Hermes against a local HTTP server on an ephemeral port. The suite checks endpoint changes, opaque request IDs, recovery, timeouts, broken streams, concurrent profile use and interleaved preset saves. The log shows startup time, elapsed time per case and POST counts for transport scenarios. The fixture skips the Hermes delay between transient retries while retaining the HTTP requests and timeouts. On a 90-second timeout, the error includes the latest available progress. The Desktop offline check runs separately with networking blocked.

CI checks the contracts on Python 3.11 and 3.14 on Linux and Windows. A separate integration job pins Hermes 0.23.2, 1.0.3 and 1.0.6 by commit and runs both suites on Python 3.14. Each run reports PASS, FAIL and SKIP separately. The native hook cases require both Hermes verdict APIs.

---

### Endurance, Desktop and preset comparison

Run `python tests/soak.py` for 3,000 simulated turns and `python tests/desktop_acceptance.py` for the isolated Electron regression. Use `python tests/soak.py --strategic --turns 10000` to exercise interleaved turns, duplicate callbacks, cancellations, and retries. The Desktop suite requires a built Hermes checkout. Export benchmark prompts with `python tests/preset_benchmark.py --questions` (default `true-moa-v1`, or `--suite tool-loop-v1` for multi-step tool loops) and score recorded runs with `python tests/preset_benchmark.py --score results.jsonl`, including optional per-role `worker_usage` and `advisor_usage` token/cost fields. [Setup and results format](CONTRIBUTING.md#comparing-presets-and-advisors)

## Telemetry & Privacy

**Advisor performance** and `/true-moa cache` summarize the profile. One advisor attempt can involve multiple HTTP requests inside Hermes. Success uses attempts with classified outcomes. Recovery counts completed runs that actually retried an advisor slot and met the required advisor count. Skipping a paused model does not count as a retry. A late response is recorded separately and cannot satisfy the requirement. P50 and P95 use nearest ranks over individually timed attempts. Batch estimates and older rows without timing provenance are excluded from percentiles.

Advisor cost sums known USD amounts from Hermes. Estimates are labeled, subscription coverage is shown as included, and missing prices stay unknown. A fraction such as `1/2 priced` shows the coverage. Every advisor call is tagged with `advisor_mode`, `role="advisor"`, and an `attempt_id` to prevent double counting across normal and late completions. Desktop and `/true-moa cache` average output over measured calls (`avg_measured_output_tokens`, `output_calls`), compute reasoning share over calls reporting both counts (`measured_reasoning_pct`, `reasoning_output_calls`), and mark historical `1.8.1` missing zeros as `uncertain_usage_calls`.

True MoA maintains an append-only, privacy-preserving operational log in `<HERMES_HOME>/plugin-data/true-moa/reports/gate-YYYYMMDD.jsonl` (outside the plugin code directory so Hermes PM environment stamps remain immutable).

A 90-day window includes today and the preceding 89 local dates. During upgrade, True MoA verifies dated log files at their destination before removing the originals. Doctor identifies the old directory if unrelated files or links remain. A new write separates an unfinished last line from the next event. Readers skip malformed records and non-finite numbers. Token counts and latency values outside the safe integer range for Desktop contribute zero to totals.

- Logs include a random run identifier, timestamps, event names, slot labels, attempt numbers, outcomes, status codes, token counts and durations. Daily totals are cached in memory. Rows from earlier releases still contribute to totals.
- **Never logs:** Prompts, user message bodies, completions, or authentication credentials.
- Telemetry files are ignored by git to protect deployment privacy.

---

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) before submitting Pull Requests.

---

## License

This project is licensed under the [MIT License](LICENSE) © 2026 Syrin (sovergarden-dev).
