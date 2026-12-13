# Advisor denial handling and offline model catalog checks

## Candidate 1.8.0 · 2026-12-13

Passed the local simulated-provider acceptance on Hermes Desktop 1.0.2 for Windows. A disposable copy of the 23 runtime files carried the candidate number. The source fingerprint before version substitution was `da955bfcb13bb23a` (SHA-256 prefix). Provider addresses were replaced with loopback fixtures and keys with dummy values.

- [x] Confirm generic HTTP 403 once when another attempt is allowed. Four simultaneous runs each stopped after two denials with no synthesis. The timed single-advisor run took 13.32 seconds including a 10-second wait. A fresh turn recovered. Explicit permission denial stopped after one attempt. A temporary challenge recovered on attempt three. In a separate opt-in test, the backup ran immediately after the second denial. Strict and relaxed quorum outcomes matched the selected policy.
- [x] Verify Doctor in English and Vietnamese. The exact missing aggregator ID produced a routing warning and the gate stayed ready. Populating the matching ID in the fixture cleared the warning. An empty catalog and an inactive backup caused no warning. The catalog comparison made zero completion requests.
- [x] Exercise one-shot and persistent requests, streaming, cancellation, recovery, adaptive reuse, and legacy reports. All 18 saved fields survived. The 958 × 1031 Desktop viewport showed all nine integration points, the expected warning and the counters from 27 sanitized history files. The embedded check passed 115 cases with two skips.
- [x] Recheck the normal failure schedule. Thirteen empty responses produced 12 real waits, 69 activity updates and zero aggregator or backup requests. Scheduled waits totaled 540 seconds. Measured elapsed time was 567.24 seconds, including one 42.19-second inter-request interval at a 20-second scheduled step. The cause of the additional latency was not established. The next turn succeeded.
- [x] Run the local matrix and update the bilingual guides. Each pinned core (0.23.2 and 1.0.2) passed 115 offline cases and 25 HTTP cases, exit 0. Native cases N14a and N14b require unavailable Hermes methods. The independent contracts passed 22 tests. The 3,000-turn soak recorded 750 recoveries, 750 safe stops and 0.008 MiB retained heap growth.

Live model availability, live authentication, billing and hosted CI were outside this acceptance. The earlier [profile acceptance](true-moa-acceptance.md) records the previous generic 403 behavior.
