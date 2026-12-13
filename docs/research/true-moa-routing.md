# True MoA routing and reliability review

## Start time

2026-12-13, Asia/Saigon.

## Initial purpose

Check whether the unreleased 1.8.0 candidate uses the intended advisors and aggregator, preserves settings and avoids redundant work. The 46-file Windows working tree included 19 modified and 16 untracked files on top of 1.7.1 (`9c8294f`). The SHA-256 prefix of sorted UTF-8 filenames and LF-normalized contents, each followed by a NUL, was `bc3dd9b728a616ba`.

## Strategy

Exercise Hermes 1.0.2 with temporary profiles, synthetic models, simulated transport and local loopback fixtures. Change one input at a time. Count calls at handoff, inspect the effective preset, compare fresh and rebased requests and read saved settings in a fresh process. The scenarios below use `python -B -X utf8 -` probes. The previous [candidate acceptance](../plan/done/true-moa-provider-checks.md) covers both pinned cores.

## Checklist

- [x] Lock scope with `git ls-files --others --exclude-standard --cached`. Check syntax, lint, types, static contracts, plans, release metadata and diff whitespace.
- [x] Trace preset normalization, preparation, cache reuse, synthesis and one-shot delivery. Exercise retry classification and interleaved settings writers.
- [x] Compare Doctor, the slash command and Desktop data. Scan repeated code, reachability, dependencies, UI, bilingual keys, tests and local links.

## Result

### Verification

| Probe | Observation | Control |
| --- | --- | --- |
| Saved preset through `_prepare_moa_request` and `create` | `reference_models=[]` gave Doctor 0, mock advisors 2 and aggregator 1. An incomplete aggregator selected the host default. | One explicitly disabled advisor gave 0 calls and `insufficient_advisors`. A complete preset called the selected advisor and aggregator once each. |
| One-shot `_append_moa_context` and receipt verification | The resolved empty-list preset produced two mock advisors, one synthesis and a valid receipt. | Passing the raw empty list blocked before any calls. |
| Same client, edit between preparation and first send | Changing only the aggregator from `primary` to `new` left the pending target at `primary`. Disabling the only advisor still allowed the pending synthesis. | Fresh preparation blocked after disable. A stricter quorum blocked rebase. Language-only edits allowed it. |
| Same client with adaptive mode on and off | Fresh batches for first request, same-turn retry, new turn with identical advisory view, and same question appended to history were `[1, 0, 0, 1]` in both modes. | The appended question called the advisor again. |
| Failed responses on a 13-attempt schedule | Generic 403 with `request_id=abc503def` and explicit denial with `request_id=abc429def` each scheduled 13 attempts and 540 seconds. A 401 with `x504y` did too. | Generic 403 with `abc123def` stopped at 2 attempts and 10 seconds. Plain permission denial stopped at 1 and 0 seconds. Waits were simulated. |
| Two processes using `save_preset` | Pause A before its call to `save`, commit B's cooldown of 23, resume A's elapsed limit of 62. Both returned success. A fresh reader saw only 62. | Sequential writes preserved both settings. |
| `slash.handle("status")` and `api_get_state` | With a 2-attempt preset requiring 2 of 1 advisors, status showed ARMED and the profile's 13 attempts. | Doctor failed the preset. Its explicit dashboard view showed 2 attempts. |
| Instrumented 90-day and 7-day state calls | Each invoked `load_config_readonly` 39 times, provider resolution 6 times and Doctor once. Two distinct targets accounted for three resolutions each. | Direct `report.summary(7)` matched the fixture's 7-day telemetry with counts of 0, 0, 0. These are function counts. |

### Confirmed findings and corroborating links

1. **Routing.** Hermes 1.0.2 rejects incomplete writes in `hermes_cli/web_routers/models.py:366` but fills empty slots on read in `hermes_cli/moa_config.py:212`. For pre-existing or manually edited presets the [fan-out check](../../true_moa/fanout.py#L162) sees the substituted list. This conflicts with the [empty-list contract](../../README.md#L162). The [Doctor count](../../true_moa/doctor.py#L234) also differs from Hermes for a single mapping or a JSON list string (0 vs 1), a string-valued false flag (1 vs 0), or a valid plus incomplete slot (2 vs 1). Probe the raw and resolved forms separately.
2. **Pending requests.** The [delivery check](../../true_moa/delivery.py#L313) compares [plugin policy](../../true_moa/decisions.py#L158) while [cache selection](../../true_moa/cache.py#L24) separately records the routes. The rebase probe reached a previously selected destination after the active selection changed.
3. **Turn identity.** The [cache wrapper](../../true_moa/cache.py#L23) and [identical-retry shortcut](../../true_moa/optimize.py#L349) allow the identical view probe to cross a user-turn boundary. Hermes supplies an ID in `agent/turn_context.py:667`. The [adaptive contract](../../README.md#L133) promises a refresh each turn.
4. **Denial handling.** The [substring classifier](../../true_moa/decisions.py#L78) checks transient hints before denial signals. The [HTTP status captured by the worker](../../true_moa/attempts.py#L112) gets folded into the same string at [fan-out](../../true_moa/fanout.py#L231). Opaque IDs changed the [documented retry outcome](../../README.md#L160).
5. **Persistence.** The [preset update](../../true_moa/state.py#L445) builds the complete list before the [shared writer lock](../../true_moa/state.py#L505). The two-process probe lost an independent edit to the same preset.
6. **Readiness.** [Slash status](../../true_moa/slash.py#L293) uses profile settings and installation state. The [dashboard](../../dashboard/plugin_api.py#L138) also checks the active preset when editing defaults. The probe exposed two different meanings of readiness.
7. **Repeated work.** [History polling](../../desktop/plugin.js#L674) requests the [full dashboard](../../dashboard/plugin_api.py#L130) again at shorter ranges. [Wait accounting](../../true_moa/fanout.py#L355) measures elapsed sleep but [turn history](../../true_moa/report.py#L240) omits retry events. The [earlier 42.19-second interval](../plan/done/true-moa-provider-checks.md#L10) on a 20-second step remains unexplained.

### Simplification candidates

- Python AST spans identified [the 1,506-line integration exercise](../../selftest.py#L383), [234-line fan-out](../../true_moa/fanout.py#L140) and [232-line Doctor](../../true_moa/doctor.py#L152). Isolating the integration cases has the clearest testability benefit. Size alone gives little evidence for splitting runtime logic.
- A literal scan of 88 class strings in [SettingsEditor](../../desktop/plugin.js#L660) found four long strings used at least three times. Numeric controls at lines 479, 1057 and 1202 repeat input styling and Enter handling. Two statistics grids repeat the same card and text size at lines 1311 and 1331. The scan excludes dynamically computed classes.
- In the decision-only probe, a positive `Retry-After` of 86,400 seconds yielded a 24-hour wait under unlimited settings. A 30-second wait budget stopped the turn. An explicit reason and next eligible time would explain long pauses. [Budget decision](../../true_moa/decisions.py#L551)

### Retention checks

- **Reachability and abstraction.** Four apparent single-use functions are FastAPI routes. Pytest discovers 22 standalone contracts. The [Electron launcher](../../tests/desktop_acceptance.py#L122) resolves its companion by suffix. Each serves an entry point.
- **Guards and duplication.** The AST scan found zero identical adjacent nested checks and zero identical runtime function bodies spanning seven or more lines. Delivery and fan-out checks protect different stages. The project has seven exact `_policy(` occurrences including its definition, one full override-list save and one transient-hint substring check.
- **Dependencies and operations.** The five development requirements support linting, tests, YAML parsing and type checking. The scan found zero SQL DDL operations. Profile upgrades remain covered by [the previous upgrade rehearsal](../plan/done/true-moa-acceptance.md).
- **Docs and content.** Local Markdown links resolved. All four completed plans had closed checklists. The Desktop dictionaries matched on 152 top-level keys per language. The behavioral discrepancies above affect both [English](../../README.md#L132) and [Vietnamese](../../README.vi.md#L132) guidance.
- **Tests.** The scan found zero duplicated top-level test names and zero test functions lacking both assertions and check helpers. Existing [denial fixtures](../../tests/http_acceptance.py#L65) lack opaque numeric identifiers. Existing [one-shot checks](../../selftest.py#L292) pass an empty list directly.

**Coverage.** Five mechanical sweeps over 46 files, including 25 Python files. The last two yielded no further removal candidates after following runtime registration and relative file loading. Ruff, mypy, 22 static contracts, syntax, diff, scythe, suite, release and plan checks passed. Vue, CSS-file and TypeScript checks had no matching sources. New behavior probes used Hermes 1.0.2. Live providers, hosted CI and reproduction on the older core remain outside these probes. Absolute minimality cannot be measured by the scans.

## Decision

**Action.** Hold the candidate for the [fixes and acceptance criteria](../plan/done/true-moa-routing.md). Reassess release readiness after the routing, turn, retry, persistence and readiness cases pass on the supported matrix.

**No action.** Retain the offline runner, profile dispatch, compatibility exports, existing retry defaults and cancellation checks. Revisit cancellation polling if timing measurements attribute a material delay to it. The available measurements support trimming dashboard work first.
