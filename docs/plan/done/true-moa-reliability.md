# True MoA reliability

The safety condition is that an enabled MoA turn can reach the acting model only with sufficient independent, usable advice under the active profile's policy.

## Gate

- [x] Load two profiles in one process, unload either in both orders and verify the other blocks a failed turn. Check live method identity after reload, report drift and recover through explicit re-verification.
- [x] Stop empty, duplicate, insufficient and failed fan-outs before synthesis or request dispatch. Reject auxiliary routes back to the acting model. Keep normal non-MoA calls and deliberate opt-out working.
- [x] Invalidate incompatible cache and prepared requests on policy changes, preserve recovered advice and exercise stop, fallback and quorum through the real Hermes entry points.

## Recovery and measurement

- [x] Count every advisor attempt on both paths, isolate profile data, measure each worker and record metadata-only outcomes. Test legacy reports, date windows and incremental refresh.
- [x] Reduce settings reads, protect grouped writes and preserve previous settings on errors. Exercise both CLI and Dashboard.
- [x] Test separate retry and elapsed budgets, provider delays, per-slot recovery and temporary cooldown. Verify English and Vietnamese response classification and tool results.

## User verification

- [x] Show effective health, profile, recent decisions, model choices, ordered failover, offline diagnostics and time filters in both languages. Validate the Desktop SDK and API together.
- [x] Run isolated acceptance checks against Hermes, expose unsupported cases as skips, run independent contracts, lint and typing, and synchronize documentation and metadata.

## Offline acceptance

Tested on Windows with Python 3.14 using the Hermes 0.23.2 and 1.0.2 source revisions pinned in the [CI workflow](../../../.github/workflows/ci.yml). Each run passed 102 checks. Two native verdict cases reported SKIP because both revisions lack the required APIs. The 18 independent checks passed on Python 3.11.

The reload probe observed 9, 2 and 9 attached primary methods before reload, after reload and after re-verification. The request builder blocked the failed turn in every state. The upgrade probe preserved all 18 previous values and added two disabled options in a single grouped write.

The one-shot delivery checks cover dropped or replaced advice, multipart retries, quorum changes and cancellation before dispatch. A separate request-builder probe covered both messages and input payloads. With a 60-second fan-out budget the configured 2-second Hermes timeout stayed at 2 seconds. Two concurrent slots could claim a shared backup only once.

The plugin manager loaded a staged copy in a temporary profile with the saved protection preference enabled. The sequence disabled → enabled → disabled → enabled → disabled restored the original methods on every disable and blocked failed turns on every enable.

The FastAPI checks used isolated Hermes profiles. React interactions used the Desktop SDK contract with simulated host components. Hosted CI, live provider traffic and an installed Electron session are outside this local acceptance record.
