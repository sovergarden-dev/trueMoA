# True MoA (Mixture of Agents Strict Failover)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-blueviolet.svg)](https://hermes-agent.nousresearch.com)
[![Version](https://img.shields.io/badge/version-1.8.1-green.svg)](CHANGELOG.md)
[![Architecture: Fail-Closed](https://img.shields.io/badge/Architecture-Fail--Closed-red.svg)](#architecture)

[ **English** ](README.md) | [ **Tiếng Việt** ](README.vi.md)

---

**True MoA** is an in-process, zero-core-modification reliability plugin for [Hermes Agent](https://github.com/NousResearch/Hermes-Agent) (`>=0.23.0`). 

It enforces a **strict fail-closed policy** for Mixture of Agents (MoA): if reference models fail, the aggregator is strictly blocked from acting alone without reference guidance, failed advisories are never cached, and auxiliary clients are barred from impersonating references.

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
7. **Bilingual Desktop UI, Health Check & Live Control (`en` / `vi`):**
   - `/true-moa status`, `/true-moa smart`, `/true-moa cache`, `/true-moa doctor`, `/true-moa lang [en|vi]`, `/true-moa on`, `/true-moa off`, `/true-moa report`.
   - Interactive bilingual panel (`English` default + `Tiếng Việt`) in **Settings > Plugins > True MoA** with progressive retry and smart-caching controls, live Doctor diagnostics, live cache KPI cards, `Ctrl+K` actions, and an optional status-bar indicator.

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

| Setting | Type | Default | Description |
| :--- | :---: | :---: | :--- |
| **`language`** | `string` | `"en"` | Display language across Settings UI, `/true-moa` chat commands, CLI output, health checks, and outage notices (`"en"` = English default, `"vi"` = Vietnamese). |
| **`enabled`** | `boolean` | `true` | Toggle the strict fail-closed gate. When off, Hermes reverts to default fail-open behavior. |
| **`sync_hermes_retries`** | `boolean` | `false` | When enabled, automatically adopts the attempt count from `Settings > Advanced > Agent limits > API Retries` and generates an adaptive ladder. |
| **`custom_retries`** | `number` | `0` | Direct numerical attempt count (e.g. `5` or `13`). Takes highest precedence when `> 0`. `0` uses sync or manual ladder. |
| **`block_aggregator_fallback`** | `boolean` | `true` | Prevents the aggregator model from answering reference calls on failure or rate-limit. |
| **`max_wait_budget_s`** | `number` | `0` | Caps cumulative sleep time between retries (seconds). `0` uses the full ladder. (Does not abort in-flight HTTP requests). |
| **`max_elapsed_s`** | `number` | `0` | Time budget in seconds for one advisor fan-out, including retries. Each request uses the shorter of the remaining budget and the effective Hermes or preset timeout. Late advice is rejected. Zero disables this budget. |
| **`cooldown_s`** | `number` | `0` | Pause a model for 1–3600 seconds after `fallback_trigger_attempts` consecutive failures. A later request probes it after the pause. Zero disables cooldown. |
| **`enable_secondary_fallback`** | `boolean` | `false` | **Opt-in.** After repeated primary-reference failures, switch to a secondary reference for the remaining retries. Off by default; the gate stays fail-closed. |
| **`secondary_reference_model`** | `string` | `""` | Secondary reference in `provider:model` form, or a comma-separated cascade (`p1:m1, p2:m2`). Ignored when the toggle is off or empty. |
| **`fallback_trigger_attempts`** | `number` | `2` | Failed primary attempts before switching (clamped to `1..10`). |
| **`fallback_sticky_s`** | `number` | `300` | Seconds (`0..3600`, `0` = off) to keep routing directly to a healthy backup after switching so its prompt cache stays warm. |
| **`min_healthy_references`** | `number` | `0` | `0` (default) requires **all** enabled references to succeed. `1..8` enables Quorum mode: after retries/fallback exhaust, accepts `>= K` healthy advisors without caching degraded runs (`0` advisors never allowed). |
| **`adaptive_fanout`** | `boolean` | `false` | **Opt-in.** Refresh advisors on every new user turn, skip redundant mechanical tool-loop iterations, and trigger refreshes on tool errors, compaction, large deltas, or TTL keepalive. |
| **`adaptive_max_interval`** | `number` | `5` | Maximum tool iterations (`2..20`) before Smart Adaptive Fan-Out forces a fresh advisor check-in. |
| **`adaptive_cache_keepalive_s`** | `number` | `240` | Seconds (`0..3600`, `0` = off) before forcing an advisor refresh during a long tool loop to keep the provider's 5-minute prefix cache warm. |
| **`chunked_context_trim`** | `boolean` | `true` | Trim older history toward 75% of the available window. Keep the current task and its tool results together. If those alone exceed the available space, the advisor request stops before sending. |
| **`concise_advisory`** | `boolean` | `false` | **Opt-in.** Append a static 3-section formatting instruction to the reference system prompt to cut verbose output/reasoning spend without altering prefix cache. |
| **`guard_empty_responses`** | `boolean` | `true` | Treat empty HTTP 200 answers or brief bare tool-access refusals from advisors as retryable failures. |
| **`ladder`** | `list` | `[15, 30, 60, 60, 60]` | Manual array of sleep intervals (seconds) between retries (used when sync and custom are inactive). |
| **`preset_overrides`** | `list` | `[]` | A list of `name` and `settings` pairs in `plugins.entries.true-moa.settings`. Omitted fields inherit profile settings. |

### Profile and preset settings

Under **Settings → Plugins → True MoA → Settings for**, choose **Profile defaults** or a named Hermes preset. The main protection switch and language apply to the profile. Other edits in a preset apply to that preset alone. Select **Use profile default** beside a custom setting to restore inheritance for that item. Retry mode, fixed count and manual waits reset together. **Restore defaults** asks for confirmation before removing every override in this preset. The CLI and slash commands edit profile defaults. The health check uses the selected preset, or the active or default preset in the profile view.

The header shows the preset under inspection, its effective attempt limit and the required and active advisor counts. In the profile editor the retry controls show the inherited defaults. Use `/true-moa status` or `hermes true-moa status` to check the active or default preset. A preset with too few advisors reports **NOT READY** even if all nine integration points are installed.

Hermes can omit the preset name from a one-shot `/moa` request. True MoA matches the normalized settings against the default preset first, then a unique match. An ambiguous match outside the default uses profile settings.

### Retry precedence

$$\text{custom\_retries} > 0 \;\longrightarrow\; \text{sync\_hermes\_retries: true} \;\longrightarrow\; \text{manual ladder}$$

Manual schedules accept 1 to 24 non-negative waits in seconds, including zero and fractional values. An invalid schedule leaves the previous settings in place.

### Checking a turn

The status chip shows readiness for the current profile. Choose a MoA preset in chat or use `/moa` to request advice. Select today, 7, 30 or 90 days to inspect profile totals and up to 12 recent runs. The history filter reads only the selected period's telemetry.

Expand a run to see each call's duration, timing source, HTTP status when available and outcome. Retry waits show the planned delay and the measured duration when recorded. A positive `Retry-After` adds the provider's retry time. Use **Stop** to cancel a wait.

Doctor checks for aliases pointing to the same endpoint and model, conflicting backup routes, retry delays that reach the Hermes inactivity timeout, unreachable backup thresholds and cache refresh intervals that reach the configured lifetime. It also identifies incompatible methods and missing timing hooks. When self-answer protection is off, Doctor warns if an advisor shares the aggregator's model and endpoint. Duplicate advisors and conflicting backups still fail the check.

**Model routing** compares the exact model IDs for the aggregator, enabled advisors and active backups with each provider's saved catalog. A missing ID produces a warning when that catalog contains entries. Check the ID or refresh the catalog in Hermes, then run Doctor again. A dynamic provider can serve models beyond its saved list. Doctor leaves the preset usable and makes no model request for this check.

An explicit HTTP 403 permission denial ends attempts on that route immediately. A generic 403 gets one confirmation retry if the schedule and budgets permit. A second consecutive generic 403 on the same advisor route triggers an eligible backup or a quorum decision. If quorum is impossible, the turn stops before synthesis. Rate limits, proxy challenges, temporary capacity problems and positive Retry-After delays follow the regular retry policy. Each turn and replacement model starts with a fresh count. The status and error details drive this decision. Digits embedded in a request ID do not count as an HTTP status.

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
- `/true-moa retry` — Force re-probe and re-wrap all 9 seams.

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

In-process mode verifies nine primary methods and shares their dispatchers across profiles. Additional adapters cover the one-shot request boundary, auxiliary fallback selection and per-worker timing. The last profile releases the dispatchers. With the native verdict and fallback hooks present, Hermes owns retry dispatch and the plugin reports native mode separately.

| Seam | Rule & Guarantee |
| :--- | :--- |
| `MoAChatCompletions.prepare` | Catches outage or user interrupt during request assembly, returning a tagged stub for clean loop handling. |
| `MoAChatCompletions.create` | Raises `MoaReferenceOutage` or `InterruptedError` inside Hermes' retry loop so turns finalize cleanly. |
| `MoAChatCompletions._run_fanout` | Retries only failed slots, cascades warm-pinned secondary backups, rejects empty/refusal answers, records per-reference telemetry, wakes on user Stop, and purges failed caches. |
| `MoAChatCompletions._build_guidance` | Ensures an all-failed advisory list never converts to unguided prompt text. |
| `MoAChatCompletions._fanout_cache_key` | Runs Smart Adaptive Fan-Out decisions to skip redundant mechanical tool iterations while keeping errors/compaction/keepalive covered. |
| `moa_loop._trim_messages_for_reference` | Applies static concise advisory guidance and prefix-safe 25% chunked history trimming when over window. |
| `moa_loop.aggregate_moa_context` | Extends selective retry, secondary fallback, and fail-closed gating to one-shot `/moa` turns. |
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

Run `python tests/http_acceptance.py` in the same environment to exercise Hermes against a local HTTP server on an ephemeral port. The suite checks endpoint changes, opaque request IDs, recovery, timeouts, broken streams, concurrent profile use and interleaved preset saves. The Desktop offline check runs separately with networking blocked.

CI checks the contracts on Python 3.11 and 3.14 on Linux and Windows. A separate integration job pins Hermes 0.23.2 and 1.0.2 by commit and runs both suites on Python 3.14. Each run reports PASS, FAIL and SKIP separately. The native hook cases require both Hermes verdict APIs.

---

### Endurance, Desktop and preset comparison

Run `python tests/soak.py` for 3,000 simulated turns and `python tests/desktop_acceptance.py` for the isolated Electron regression. The Desktop suite requires a built Hermes checkout. Export the 16 English and Vietnamese questions with `python tests/preset_benchmark.py --questions`. Score existing answers with `python tests/preset_benchmark.py --score results.jsonl`. The comparison covers arithmetic, logic, data extraction and code tracing. [Setup and results format](CONTRIBUTING.md#comparing-presets-and-advisors)

## Telemetry & Privacy

**Advisor performance** and `/true-moa cache` summarize the profile. One advisor attempt can involve multiple HTTP requests inside Hermes. Success uses attempts with classified outcomes. Recovery counts completed runs that actually retried an advisor slot and met the required advisor count. Skipping a paused model does not count as a retry. A late response is recorded separately and cannot satisfy the requirement. P50 and P95 use nearest ranks over individually timed attempts. Batch estimates and older rows without timing provenance are excluded from percentiles.

Advisor cost sums known USD amounts from Hermes. Estimates are labeled, subscription coverage is shown as included, and missing prices stay unknown. A fraction such as `1/2 priced` shows the coverage. This total covers advisors only.

True MoA maintains an append-only, privacy-preserving operational log in `<HERMES_HOME>/plugin-data/true-moa/reports/gate-YYYYMMDD.jsonl` (outside the plugin code directory so Hermes PM environment stamps remain immutable).

A 90-day window includes today and the preceding 89 local dates. During upgrade, True MoA verifies dated log files at their destination before removing the originals. Doctor identifies the old directory if unrelated files or links remain.

- Logs include a random run identifier, timestamps, event names, slot labels, attempt numbers, outcomes, status codes, token counts and durations. Daily totals are cached in memory. Rows from earlier releases still contribute to totals.
- **Never logs:** Prompts, user message bodies, completions, or authentication credentials.
- Telemetry files are ignored by git to protect deployment privacy.

---

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) before submitting Pull Requests.

---

## License

This project is licensed under the [MIT License](LICENSE) © 2026 Syrin (sovergarden-dev).
