# Advisor context, recovery and preset inheritance

## Candidate 1.8.1 · Windows · 2026-12-13

Local acceptance used two isolated Hermes cores and simulated providers. The baseline was tag 1.8.0 at `c198571`. The staged candidate used 1.8.1 in the two manifests and the runtime version. The 24 runtime files in [Desktop staging order](../../../tests/desktop_acceptance.py#L22), with Python modules sorted, had SHA-256 prefix `11e54408cc85b036` before substitution and `d4c938e640c7d21a` after substitution. The hash includes each relative path, NUL, file contents and NUL.

## Acceptance criteria

- [x] **N13. Context.** With a 5,891-token estimated history, the current task, tool result, system text and advisory instruction took 1,073 tokens. Both pinned cores preserved them at budgets of 1,180, 1,394 and 1,609. With an oversized current task the advisor and aggregator received zero calls. The [trim tests](../../../tests/test_static_contract.py) also cover a pinned split and a subsequent turn.
- [x] **N14. Migration.** A simulated interruption before replacement preserved the original files. An interrupted source removal followed by a new event and a retry left one copy of each record. Unrelated text, nested files, invalid dates and a Windows junction survived. File symlinks were unavailable on this host, so a simulated reparse attribute covered that branch.
- [x] **N15. Refusals.** Pure refusals in both languages, including a quoted filename with spaces, caused no synthesis. Two distinct actionable replies passed. With two advisors only the refusing slot retried. Strict mode stopped the turn. A threshold of one allowed synthesis without the refusal or a partial cache entry. The one-shot probe exercised the switch in both states.
- [x] **N16. Attempts.** With a 60-second cooldown and one-second retry delay, a halted turn recorded one advisor call and zero waits. A new turn during the pause made zero calls. A healthy sibling satisfying quorum produced zero retried or recovered runs. The expiry and backup probes exercised a real second dispatch, while a late response produced a separate outcome, zero healthy votes and an elapsed-limit message in both languages.
- [x] **N17. Readiness.** An explicitly permitted shared model produced a warning and a ready status. With self-answer protection on, dispatch stopped before the first call. Alias, duplicate-advisor and backup checks ran in the [offline suite](../../../selftest.py). CLI and chat statuses agreed in English and Vietnamese.
- [x] **N18. Reports.** Tested UTF-8 across block boundaries, LF, CRLF, incomplete lines, non-object records and 48 combinations of input size and limit. The 90-day window retained age 89 and pruned ages 90 and 91. On the same 50,000-row synthetic input, reading ten recent events peaked at about 0.27 MiB of traced Python allocations, down from 11.34 MiB.
- [x] **N19. Retry input.** Both command surfaces accepted zero, fractions and 24 intervals. They rejected 25 intervals, negative values, non-finite values and a non-finite total while preserving the previous saved schedule.
- [x] **N20. Adaptive reuse.** A 1,001-message sample required 1,001 per-message digests on both first use and an identical retry, down from 3,003. Multipart Unicode content and the synthetic instruction produced the same ordered bytes as the independent hash calculation.
- [x] **N21. Inheritance.** Desktop restored the schedule as one group and a time budget independently, kept a second preset isolated and followed later profile edits across reload. The [interleaved writer test](../../../tests/http_acceptance.py) confirmed that removing a field preserved a different field committed by another process.

## Test matrix

Each command exited 0. Commands ran in disposable profiles with dummy credentials. The [CI revisions](../../../.github/workflows/ci.yml#L52) used the local Python 3.14.9 dependency environment. Hermes 0.23.2 ran from a local Git export. Hermes 1.0.2 ran from the installed checkout at the pinned revision with local host changes.

| Check | Observed result |
| --- | --- |
| Ruff, mypy and Node syntax | Passed. Mypy checked 19 source files. |
| `pytest tests/test_static_contract.py -q -rs` | 26 passed on each of Python 3.11.9 and 3.14.9 |
| `python -m pytest tests/ -q -rs` | 27 passed on each core |
| `python selftest.py` | 137 passed and 2 skipped on each core. N14a and N14b require the native fan-out API absent in both pinned cores. |
| `python tests/http_acceptance.py` | 35 passed on each core, zero skips |
| `python tests/desktop_acceptance.py` | Windows Electron passed, including offline checks and settings after shutdown |
| `python tests/soak.py --turns 10000` | 7,500 delivered including 2,500 recovered, 2,500 stopped. Retained Python heap increased by 0.004 MiB after warmup. |

## Profile rehearsal

The copied settings used one advisor, separate provider routes, synchronized retries, adaptive reuse and disabled backups. Provider identifiers, model names, endpoints and credentials were replaced by local fixtures. The upgrade preserved the 18 supplied settings, added zero time and cooldown limits and an empty override list. Reading twice produced identical snapshot bytes. The Vietnamese Desktop check at 958 × 1031 showed nine active integration points. The maximum attempt count changed from 13 to 2 and back to 13, retaining the separate 22-second time budget across reload. Restoring that field recovered the original values.

A real-time run on the first candidate (`2437b41eff57d03a`) exercised 13 simulated empty responses, zero backup calls and zero synthesis calls. Twelve waits totaled 540.008 seconds against 540 scheduled. The following turn succeeded in 0.167 seconds. After refining non-empty refusal classification, the final candidate repeated this schedule with simulated waits and identical call counts. Explicit permission denial stopped after one request and a generic 403 after two. The final ten-thousand-turn run used simulated responses.

Live provider availability and billing, native API execution, Linux Desktop and hosted CI were outside this local run. No model quota was used. The original configuration and state snapshot matched their initial hashes.
