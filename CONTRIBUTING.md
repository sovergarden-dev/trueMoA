# Contributing to True MoA

Thank you for your interest in contributing to **True MoA**! 

True MoA is designed with strict reliability standards to safeguard multi-agent architectures. We welcome contributions that improve reliability, broaden test coverage, or enhance user experience.

---

## Code of Conduct

Please maintain a collaborative, respectful, and constructive environment in all issues, pull requests, and discussions.

---

## Development & Testing Workflow

### Prerequisites
- Python 3.11+ (CI tests Python 3.11 & 3.14 on Linux and Windows)
- Hermes Agent `>=0.23.0` installed locally (for integration tests)

### Running Offline Verification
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

Run `python -m pytest tests/ -q -rs` with the Hermes dependencies available to exercise the pytest wrapper. Its integration case uses a different API retry count to detect machine-specific assumptions. Report the skipped cases with their reasons in the PR.

Every PR must pass all applicable architectural test guarantees with zero regressions.

---

### Extended regression runs

Run `python tests/soak.py` in the Hermes Python environment with psutil available. It drives 256 warmup turns, then 3,000 measured turns on a reusable Hermes client. Synthetic advisor and aggregator functions exercise the real retry, delivery, cache and telemetry paths. The test checks each response marker, exact attempt and recovery counts, and retained Python heap after garbage collection. It reports process RSS separately. Use `--turns 10000` for a longer run. The default `--max-growth-mib 4` is a regression threshold for this workload.

Run `python tests/desktop_acceptance.py` with Node on PATH and PYTHONPATH pointing to the Hermes 1.0.2 checkout containing the built Desktop app and its Playwright and Electron dependencies. On Linux use `xvfb-run -a python tests/desktop_acceptance.py`. The runner creates a temporary profile, installs the working tree there, opts in to the Desktop half, checks real controls and stops its private gateway. CI builds the pinned app and runs these two tests on manual dispatch and Sundays at 20:17 UTC.

### Comparing presets and advisors

`python tests/preset_benchmark.py --questions` writes 16 UTF-8 JSON Lines records from suite `true-moa-v1`. Give each target the same prompts in fresh contexts. Keep the model settings, temperature, tools and retry limits consistent for comparable runs. Measure elapsed milliseconds from submission to the terminal response including retries. For each preset, record its final response or each advisor's response in a separate group identified by `advisor`.

Each line of the results file represents one case. Store the raw response as a string in `answer`. Use an empty string for failed turns. The following line illustrates the format.

````json
{"suite":"true-moa-v1","case":"math-vi-1","preset":"careful","answer":"22","latency_ms":820,"cost_status":"estimated","cost_usd":"0.0032"}
````

Run `python tests/preset_benchmark.py --score results.jsonl` or pass `--score -` for stdin. Each preset or named advisor must have all 16 distinct case IDs. The scorer accepts a single JSON answer with the requested types, ignoring whitespace and object key order. It reports overall and per-category scores, missed IDs, latency percentiles, and the sum and coverage of known USD amounts. For preset totals supply the full turn cost, including every advisor and the aggregator. Omit missing measurements. Hermes price statuses are `actual`, `estimated`, `included` (zero), and `unknown`. Compare cost and timing coverage before drawing conclusions. The scorer processes recorded responses locally.

## Integration boundaries

`true_moa/gate.py` verifies Hermes signatures and installs adapters. `runtime.py` shares dispatchers across profiles. `routes.py` checks the saved selection and current provider destinations. `decisions.py` selects retries, backups and quorum. `fanout.py` runs advisor batches and records outcomes, using `attempts.py` for worker timings and fallback reservations. `cache.py` handles reuse and trimming. `delivery.py` checks the advice passed through one-shot and persistent request assembly.

For Desktop verification, use a disposable Hermes home, isolated backend and separate Electron user-data directory. Enable both halves of the plugin in that sandbox. Confirm language switching, preset inheritance after reload, cancellation and confirmation of reset, the status indicator, model filters and the offline check.

## Guidelines for Changes

1. **Zero Core Modifications:** True MoA must operate strictly as an in-process plugin. Do not introduce requirements that modify Hermes core files.
2. **Fail-Closed Invariant:** The Aggregator model must never be allowed to answer alone when reference models fail, unless the user explicitly configures a degraded reference policy.
3. **Cache Protection:** Faulty reference results (such as `[failed: ...]`) must never be cached across turns or iterations.
4. **Bilingual Documentation:** If introducing new configuration schema fields, update both `README.md` (English) and `README.vi.md` (Vietnamese).

---

## Submitting Pull Requests

1. Fork the repository and create your feature branch:
   ```bash
   git checkout -b feature/my-enhancement
   ```
2. Ensure code passes linting and tests:
   ```bash
   ruff check .
   mypy true_moa tests/test_static_contract.py tests/preset_benchmark.py
   .venv/bin/python -m pytest tests/test_static_contract.py -q -rs
   python selftest.py
   ```
3. Commit your changes with clear, descriptive commit messages.
4. Open a Pull Request against `main` describing the rationale and test evidence.
