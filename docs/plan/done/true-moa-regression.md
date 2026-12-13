# True MoA regression and preset evaluation

## Local verification on Windows, 2026-12-13

- [x] Measure simulated Hermes 1.0.2 turns after 256 warmup turns. The 3,000-turn run took 23.21 seconds with 750 recoveries, 750 blocked turns and 0.005 MiB retained Python heap growth. The 10,000-turn run took 80.34 seconds with 2,500 recoveries, 2,500 blocked turns and 0.011 MiB growth. RSS moved from 73.54 to 73.60 MiB during the longer run.
- [x] Run the isolated Electron regression on Hermes Desktop 1.0.2. Verify the status chip, English and Vietnamese, model filters, price coverage, inherited limits, cancellation, reset, re-verification, offline results and persisted settings. Configure weekly and manual CI. The hosted Linux job awaits its first run.
- [x] Exercise the 16-question scorer with synthetic results for two presets and an advisor. Expected scores were 16/16, 12/16 and 15/16, with incomplete and duplicate submissions rejected. Provider comparisons require recorded responses.
- [x] Verify the offline and HTTP suites on both pinned cores, with 111 passes, two unavailable native cases and 21 HTTP passes per core. Document the commands in the contributor guide and both READMEs. Record the features under Unreleased.
