# TOOL-AUTO-08 — local web interface implementation report

Snapshot date: 2026-12-21. This report records the implementation at verification time; later changes should get a new report.

## Delivered

Run `start.bat` from the checkout. It creates a local `.venv`, installs `requirements-oversee.txt`, and starts Flask at `http://127.0.0.1:8765`. The server binds to loopback, disables the debug reloader, checks the request host, and requires a per-process token plus same-origin checks for mutation requests.

The interface edits pipeline metadata, roles, provider/model/reasoning choices, ordered stages and prompts. It validates with the existing `load_config` rules, saves templates in the same SQLite database, creates paused runs, and exposes run state, per-stage thread IDs, prompts, outputs, errors, and progress. Dispatch and resume require a browser confirmation and an explicit server-side `confirm: true` body. Creating a run or template does not dispatch BB work.

Each dispatched run has a supervised daemon worker that calls the existing `PipelineRunner` and `run_continuously`. The runner retains SQLite checkpoints, result gating, run locks, and uncertain-submission protections. The UI polls read-only state every two seconds; HTTP requests return before a BB stage finishes. Pause and cancel use the runner's existing state transitions. A worker exception is recorded as a blocked run. An operator pause during an in-flight turn is preserved before result advancement.

## Verification

`node --check tools/oversee/web_static/app.js` passed. `.venv\Scripts\python.exe -m unittest tools.oversee.test_web tools.oversee.test_bb_cli tools.oversee.test_pipeline tools.oversee.test_continuous -q` passed 45 tests. Web tests use a mocked BB adapter and verify validation, templates, paused creation, explicit dispatch confirmation, state inspection, prompt forwarding, token and origin checks. No test dispatched a live BB thread. No gameplay file was modified.

## Limits

Workers live in the Flask process. Stopping the server stops supervision; restart the server and explicitly resume the checkpointed run. The interface does not resolve a pending BB interaction or reconcile an uncertain spawn automatically. Flask's built-in local server is intended for one operator on the same machine.
