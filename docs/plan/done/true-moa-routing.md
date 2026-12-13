# True MoA routing and reliability

## Candidate 1.8.0 · Windows · 2026-12-13

Passed local acceptance with simulated providers. The staged copies used 1.8.0 in the two manifests and gate. The 24 source files before substitution had SHA-256 prefix `8970025333856ee8` (relative path, NUL, file bytes and NUL in [Desktop staging order](../../../tests/desktop_acceptance.py#L23), with sorted Python modules). The repository baseline was 1.7.1 at `9c8294f`. [Original findings and controls](../../research/true-moa-routing.md)

## Completed checks

- [x] **N6. Routing.** Invalid, empty and disabled selections stopped persistent and one-shot requests before any advisor or synthesis call. Pending requests rejected changed advisors, aggregator, endpoint, turn and missing guidance. Same-turn compression and language changes retained valid guidance. New calls reached the revised local path on each provider independently, then the original path after restoration. Verified legacy mapping and JSON-list forms, flat presets, missing names and ambiguity.
- [x] **N7. Cache.** New advisor counts were `[1, 0, 1, 1]` for the initial call, identical retry, identical context with a new turn ID, and a repeated question appended to history. Both adaptive and delegated modes passed. The ID-less path reused mechanical steps and refreshed on tool errors.
- [x] **N8. Denials.** Local HTTP fixtures included opaque IDs containing 429, 502, 503 and 504. Explicit denials and 401 stopped after one call. Two consecutive generic 403s stopped before synthesis. Proxy challenges recovered on attempt three. A fresh turn and eligible backup used their own counters.
- [x] **N9. Settings.** A writer paused before acquiring the shared lock while another writer changed the same preset. A third process read both values, a 23-second cooldown and a 62-second elapsed limit, from both Hermes and the CLI snapshot. The HTTP regression also interleaved separate presets and a scoped reset.
- [x] **N10. Readiness.** CLI and slash output matched in both languages. Doctor and Desktop reported the effective attempt limit and required versus enabled advisors. An impossible quorum reported unavailable with all nine methods attached. The profile editor showed its defaults. Editing and resetting a preset on the isolated Desktop changed the displayed attempts from 13 to 2 to 13.
- [x] **N11. History and timing.** The one-advisor state probe used 15 configuration lookups and 2 provider resolutions, down from 39 and 6. Filtered history matched full telemetry at 1, 7, 30 and 90 days with zero further Doctor runs, configuration lookups or provider resolutions. Profile switching A–B–A kept each history separate. A delayed 30-day response could not replace today's result. A scripted 7-day failure recovered on retry. A simulated clock recorded 86,401,250 ms for an 86,400-second Retry-After. A 30-second budget stopped before sleeping.
- [x] **N12. Simplification.** The offline entry point runs isolated scenario groups. An injected exception failed its own case and later checks and cleanup completed. Electron covered shared numeric inputs, Enter, Save, draft preservation, statistics, EN/VI switching, cancellation and confirmation of reset, offline checks and reload. The Desktop SDK returned zero findings.

## Acceptance evidence

| Local command or probe | Result |
| --- | --- |
| `python selftest.py` on each staged core | 135 passed, 2 skipped, exit 0 |
| `python tests/http_acceptance.py` on each staged core | 33 passed, 0 skipped, exit 0 |
| `python -m pytest tests/ -q -rs` with each core | 23 passed per core, exit 0. Includes the offline wrapper with a different retry setting. |
| Static contracts, Python 3.11 and 3.14 | 22 passed each, exit 0 |
| Ruff, mypy, Node syntax, Desktop SDK | Passed. Mypy checked 19 files. |
| `python tests/soak.py --turns 10000` on Hermes 1.0.2 | 7,500 delivered, including 2,500 recovered, and 2,500 blocked. Retained Python heap grew 0.008 MiB over 125.13 seconds after warmup. |
| Isolated Desktop 1.0.2 and [Electron regression](../../../tests/desktop_acceptance.cjs) | Passed on the synthetic fixture and a sanitized preset at 958 × 1031. A separate fixture exercised delayed and failed history requests. |

The [pinned source revisions](../../../.github/workflows/ci.yml#L52) were Hermes 0.23.2 at `ae2a81ccc00e9b7c06301523e5bb09608397149c` and 1.0.2 at `750c82d8c6ea29fe0d431cd71d4baef86692eb64`. Both lack the native fan-out API required by N14a and N14b. The in-process integration was active.

The isolated upgrade preserved all 18 previous settings, initialized the two new limits to zero and started with an empty override list. Reading again produced byte-identical settings. The protected 1.0.2 empty-response run made 13 advisor requests, zero backup requests and zero synthesis requests. Its 12 waits totaled 540.008 seconds against 540 scheduled, with a maximum recorded deviation of 1 ms. Total elapsed time was 544.81 seconds, including 3.734 seconds in advisor workers. The next turn succeeded in 0.14 seconds. The earlier [42.19-second interval](true-moa-provider-checks.md#L10) did not recur in this run. Its cause remains undetermined.

Model requests used loopback destinations and dummy credentials. The harness blocked external network access including Hermes model metadata lookups. Reports excluded the sample prompt, response text and dummy key. Candidate profiles and gateways were disposable. The live Hermes configuration matched its initial bytes. Live provider availability, billing and hosted CI remain outside this local acceptance.
