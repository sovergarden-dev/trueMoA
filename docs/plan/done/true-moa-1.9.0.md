# True MoA 1.9.0 Plan

Execution and local certification record for True MoA 1.9.0 (Adjusted Option A) on top of `1.8.1` (`46f04c6c600c462853b257550a47da36d4984a11`). Minted as `1.9.0` on 2026-12-16.

## Scope & Status

- [x] Freeze pre-redesign 1.9.0 baseline and lock Adjusted Option A architecture spec after two Codex `gpt-6.3-astra` red-team rounds (10/10 Round 1, 33/33 Round 2, and 5 simplifications incorporated).
- [x] Separate Core Strategic Advisor (`review_decisions: true`) from opt-in Release Checkpoints (`review_before_release: false`, `review_after_release: false` defaults; explicit saved `true` preserved on upgrade) with honest cooperative shell guardrails and fresh single-use UUID4 `rule_key` Hermes approval prompts.
- [x] Complete core runtime refactor (`__init__.py`, `true_moa/*`): unified sessionless (`session_id=""`) lifecycle, strict fail-closed `native_hooks` compatibility, unified evidence/benign-exit/provenance pipeline, deterministic causal DAG with deferred blank-`turn_id` reconciliation and live post-edit witness, unlocked HTTP dispatch (`Turn.claims` / `ReleaseClaim`), and per-mode telemetry tagging (`advisor_mode`, `role="advisor"`, `attempt_id`).
- [x] Update bilingual i18n (`true_moa/i18n.py`: 172/172 EN/VI parity, 0 dead keys), manifest (`plugin.yaml`), Dashboard API (`dashboard/plugin_api.py`), Desktop UI (`desktop/plugin.js`), condensed `README.md`/`README.vi.md`, `CHANGELOG.md` `[Unreleased]`, `docs/feat/strategic-advisor.md`, and `docs/index.md`; retire the 12 intermediate pre-redesign acceptance logs.
- [x] Upgrade test suite and benchmark harness (`selftest.py`, `tests/*`): all 8 acceptance gate groups, `RULE-test.md` assertion fixes, and per-role `tool-loop-v1` benchmark scoring (`worker_usage`/`advisor_usage`, `cost_status`).
- [x] Complete Phase 4 independent Codex `gpt-6.3-astra` diff red-team audit and close all confirmed findings (2 P1: eviction causal rank floor and atomic `before_release` approval handoff; 2 P2: spliced DAG cycle rejection and bounded 2,048-entry `seen_attempt_ids` LRU with atomic single-claim `reference_call`; 2 cleanups: 120s HTTP acceptance timeout headroom and unused `shell_release_unverified_post` key removal), spot-audited PASS.
- [x] Pass Phase 5 independent local certification: 29/29 full matrix checks across all 6 archived Hermes cores (`v0.23.0` to `v1.0.3`), 16/16 Hermes `v1.0.3` adversarial runtime probes, Windows Electron Desktop E2E (11/11), 10,000-turn Classic and Strategic soaks, and all static/lint/hygiene checks.
- [x] Track the new `docs/` files (`docs/index.md`, `docs/feat/strategic-advisor.md`, `docs/plan/done/true-moa-1.9.0.md`) so `plan_lint.py` exits 0 with zero `[UNTRACKED]` notices.
- [x] Mint `1.9.0` across `plugin.yaml`, `dashboard/manifest.json`, `true_moa/gate.py`, `README.md`, `README.vi.md`, `CHANGELOG.md`, and the `docs/feat/strategic-advisor.md` stamp, and move this plan to `docs/plan/done/`.
- [-] Live paid-provider benchmark (`true-moa-v1` / `tool-loop-v1`) skipped: owner release scope excludes paid API quota.

## Phase 5 Local Certification (2026-12-16)

### Certified Digests

- Source tree (`1.8.1`, `HEAD=46f04c6`, 57 candidate files): `non_md_sha256` `c0b7ab1a11f6f678079b87e65d199359542ff79a983f05a833027f8887171831`, `runtime_sha256` `407e73cab70b091af8abcd3e7c967a2fed6f59f665163924b7765c0d58fefd21`.
- Staged disposable `1.9.0` copy (`plugin.yaml`, `dashboard/manifest.json`, `true_moa/gate.py` bumped in temp copy only): `non_md_sha256` `d53ff826be8d31e76113fd0f24331a4775f2f7b1daefd8f824e3afcabfdbfe9e`, `runtime_sha256` `153eef08d34754ac1066c041a321f320ac68da5b3478e915093a50fc416c1644`.

### 6-Core Archived Hermes Matrix (18/18 PASS, Python 3.14.9)

| Hermes | Commit | `selftest.py` (203 pass / 2 skip `N14a`/`N14b`) | `http_acceptance.py` (121 pass / 0 skip, 120s cap) | `pytest tests/` (52 pass / 0 skip) |
| --- | --- | ---: | ---: | ---: |
| `0.23.0` | `2bd378ed1b8` | 28.70s (exit 0) | 63.85s (exit 0) | 31.06s (exit 0) |
| `0.23.1` | `3b421578588` | 28.28s (exit 0) | 63.81s (exit 0) | 31.01s (exit 0) |
| `0.23.2` | `ae2a81ccc00` | 28.48s (exit 0) | 64.42s (exit 0) | 31.87s (exit 0) |
| `1.0.1` | `1432f26bd6d` | 30.15s (exit 0) | 80.25s (exit 0) | 33.95s (exit 0) |
| `1.0.2` | `750c82d8c6e` | 31.45s (exit 0) | 81.02s (exit 0) | 34.43s (exit 0) |
| `1.0.3` | `0d1146454c1` | 30.95s (exit 0) | 82.59s (exit 0) | 33.37s (exit 0) |

### Desktop E2E, Soak, Adversarial & Static Gates

- **Electron Desktop E2E (`tests/desktop_acceptance.py`, Hermes 1.0.3):** 11/11 PASS in 98.54s (exit 0; offline check `203 passed · 2 skipped · Native fan-out API unavailable`; zero `pageerror`); `hermes_cli.plugin_validate_desktop` returned `surface=[]`, `review=[]` (exit 0).
- **10,000-Turn Soak (`tests/soak.py`, warmup 256, 4.0 MiB ceiling):** Classic PASS (`growth=0.324 MiB`, flat `1.411-1.412 MiB` turns 2,000 to 10,000; 7,500 delivered, 2,500 blocked, 2,500 recovered); Strategic PASS (`growth=1.004 MiB`, `reserved=0`, flat `1.229-1.231 MiB` turns 3,000 to 10,000; 10,000 workers, 10,000 calls).
- **Adversarial Hermes `v1.0.3` Probes:** 16/16 PASS against real `tools.terminal_tool_result.finalize_foreground_result` and `PluginManager` (exit 0).
- **Static & Hygiene Gates:** `ruff 0.17.5 check --no-cache .`, `mypy 1.15.0` (23 files, 0 issues), `pytest -q -rs tests/test_static_contract.py` (51 passed, 0 skipped), `node --check desktop/plugin.js` and `tests/desktop_acceptance.cjs`, `tests/preset_benchmark.py` (`true-moa-v1` and `tool-loop-v1`), `scythe.py` (57 files, 0 hits), `suite_lint.py`, `release_lint.py --latest`, and `git diff --check` all exited 0.
- **Offline Boundary:** All local acceptance used isolated profiles and mock loopback providers (0 paid API quota spent); live paid-provider model quality/token savings remain unmeasured offline. Linux/Ubuntu GitHub Actions CI runs after the release push and is watched with `gh run watch`.
