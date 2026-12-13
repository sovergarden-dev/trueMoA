# True MoA acceptance

## Local acceptance on Windows, 2026-12-13

- [x] Exercise HTTP via the Hermes client and a local scripted provider. Across both pinned cores, failed advisors produced zero aggregator requests. Four concurrent sessions across two profiles kept separate counters. Empty and truncated aggregator streams retained their transport semantics.
- [x] Verify that Doctor identifies aliased models, conflicting routes, unreachable backup thresholds and cache timing conflicts. Reject missing, reordered and newly required parameters. Report lost monitoring hooks separately.
- [x] Run Hermes Desktop 1.0.2 with Electron 44.10.2 and a disposable backend. Switch languages and presets, filter metrics by day and model, reload, cancel and confirm reset, reverify and run the offline check. The second preset inherited the 17-second profile budget while preserving its own switch. The settings file contained zero overrides after reset.
- [x] Verify measured P50/P95, partial price coverage and retry recovery. A mixed-history fixture produced 40/890 ms, USD 0.30 across three priced attempts, and one recovery in two completed runs with retries.
- [x] Exercise decision policy, execution, cache and delivery through the shared Hermes dispatchers. Test both profile unload orders and five enable/disable transitions with a saved preference.
- [x] Rehearse the upgrade from 18 saved settings. Both new time controls default to zero and the override list starts empty. The second read required no further write. Update both guides, contributor instructions and the unreleased changelog.

| Command | Hermes 0.23.2 at `ae2a81ccc00e` | Hermes 1.0.2 at `750c82d8c6ea` |
| --- | --- | --- |
| `python selftest.py` | 111 passed, 2 skipped, exit 0 | 111 passed, 2 skipped, exit 0 |
| `python tests/http_acceptance.py` | 21 passed, exit 0 | 21 passed, exit 0 |

N14a and N14b require the Hermes native verdict API. Both pinned cores use the in-process integration. Direct verdict-handler tests cover plugin decisions. End-to-end native dispatch requires a core exposing both verdict methods.

The independent contracts passed on Python 3.11 (20 tests). The Python 3.14 pytest run with Hermes passed 21 tests including the offline wrapper. Ruff, mypy, JavaScript syntax and both Hermes Desktop SDK checks passed. The test environments used synthetic credentials and generated usage records. Live provider billing and hosted CI are outside these measurements.

## Pre-release profile acceptance · 2026-12-13

**Passed within the simulated-provider scope.** A temporary copy of the 23 runtime files carried the candidate version 1.8.0. The test used Hermes Desktop 1.0.2 on Windows, the saved single-advisor policy, local HTTP fixtures and dummy keys. The installed plugin remained disabled. Live model availability, credentials, output quality and billing were outside the test.

| Scenario | Observed result |
| --- | --- |
| Upgrade and activation | All 18 existing fields survived. Both time limits started at zero and the preset override list was empty. Enabling the sandbox plugin activated all nine integration points. |
| Empty responses | 13 advisor calls, 12 real waits totaling 540 seconds on the schedule, 544.41 seconds elapsed, 69 activity updates and zero aggregator or backup calls. The next turn fetched fresh advice. |
| Recovery and cancellation | A successful retry reached the aggregator after 10.32 seconds. A stop signal during backoff ended the wait in 41 ms. The subsequent turn succeeded. |
| HTTP classification | A 401 and an explicit 403 permission denial each stopped after one attempt. A generic 403 consumed all 13 attempts with waits simulated. A short tool-access refusal retried successfully. |
| Adaptive reuse | Four routine tool steps reused advice. Step five, a visible tool failure, a large advisory-context change, a new prompt and simulated expiry of the 240-second keepalive each triggered refresh. Hermes shortens tool outputs before the plugin evaluates the advisory view. |
| One-shot and persistent delivery | A missing advisory block and an incompatible quorum change both stopped delivery. An exhausted one-shot run blocked synthesis and the main request. A later ordinary turn remained usable. |
| History and Desktop | A sanitized replay of 2,927 events across 27 daily files preserved counters. Older rows without cost data yielded unknown cost. Vietnamese settings, schedule, status, health check and re-verification worked at 958 × 1031. The embedded offline suite reported 111 passes and two native API skips. |

The custom Desktop harness initially matched two status labels and included its own process in sandbox shutdown. The final run targeted the version badge and used the parent process to close the isolated workers. Both the UI and post-run settings checks passed. The final process census found no remaining test workers or scratch directories.
