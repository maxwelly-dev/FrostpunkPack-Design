# TOOL-AUTO-06 — immutable implementation report

Snapshot date: 2026-12-21. This report records the verified implementation state. Add a new report for later changes rather than editing this snapshot.

## Delivered

- `python -m tools.oversee --db run.sqlite run RUN_ID` advances validated stages in the foreground until the run completes or requires intervention. `--wait-seconds` bounds each BB wait (default 30); `--poll-seconds` controls the delay after an in-flight timeout or queued send (default 5). Both must be positive.
- The loop uses the existing SQLite-backed `resume` transaction and run lock for each advancement. Restarting after Ctrl+C uses the saved stage, attempt ID, thread ID, prompt, and submission state. Uncertain submissions are reconciled by the existing log gate; uncertain spawns and unproved sends stop without retransmission.
- Output is one concise line per changed stage state or stop reason. Completion exits 0, blocking or paused conditions exit 1, and Ctrl+C exits 130 with the checkpoint left intact.
- Explicit `pause` now records `Paused by operator`, so continuous execution does not interpret it as a normal between-stage checkpoint. `cancel` remains terminal. Human result statuses, invalid results, BB errors, pending interactions, and exhausted rework budgets stop the loop.

## Verification

`python -m unittest tools.oversee.test_bb_cli tools.oversee.test_pipeline tools.oversee.test_continuous -q` — 42 tests passed. The new tests use `FakeBB` or a mocked CLI entry point. They cover two-stage completion, in-flight restart, queued delivery, uncertain spawn, interrupted submission reconciliation, human statuses, invalid output, cancellation, operator pause, retry exhaustion, and CLI options. No automated test dispatched a live BB thread.

SHA-256 at verification:

- `tools/oversee/continuous.py`: `A0157FCBDC8E4EA333BFD85E5423EE7D2462A1F9EEE341B8CEF98DE2D92C9754`
- `tools/oversee/__main__.py`: `ADC89CE039035D94483C2565B7F057F1A0175F3288657812FD8BE4E9A84BE2E7`
- `tools/oversee/pipeline.py`: `54D1B73500CCC01B4D7F6E2305554F8E4DEC0D437F8A4632CEF6E3A583CA9CC5`
- `tools/oversee/test_continuous.py`: `3BE272F55F6CC8EACB2AF38FC2BE846B35CA178FB7697848718D0927B90D57C0`

## Operational boundary

The command runs only while its foreground process is active. Ctrl+C does not retract a BB turn already dispatched. A missing thread ID after an uncertain spawn still requires manual reconciliation. The test suite verifies behavior against mocked BB responses; this change did not run another live smoke test.
