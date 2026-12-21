# TOOL-AUTO-09 — immutable Oversee lifecycle implementation report

Snapshot date: 2026-12-21. This report records the verified implementation state. Record later changes in a new report.

## Delivered

- The existing continuous runner advances stages sequentially from SQLite checkpoints. PASS follows the configured forward target; review FAIL enters redo; a third review failure pauses after two rework cycles. BLOCKED, NEEDS_DESIGN, NEEDS_MANUAL_TEST, pending interactions, invalid results, and uncertain submissions stop supervision for operator action.
- Pipeline validation now requires disjoint implementer and reviewer roles, which use separate persistent BB threads. Redo reuses the implementer thread and re-review reuses the reviewer thread.
- Before accepting any PASS, the runner independently checks that the full candidate ID resolves to a Git commit in the local repository. `repository` may specify the checkout path; otherwise the server working directory is used. A failed check pauses the run with the in-flight attempt intact.
- The web UI now has JSON file import and export, a FAIL route editor, a repository path field, and a compact per-stage result summary with commit, checks, evidence, and thread ID. Existing SQLite schema, intent checkpoints, run locks, and reconciliation safeguards remain in place.

## Verification

`.venv\Scripts\python.exe -m unittest tools.oversee.test_bb_cli tools.oversee.test_pipeline tools.oversee.test_continuous tools.oversee.test_web -q` — 52 tests passed. `node --check tools/oversee/web_static/app.js` passed. The lifecycle regression covers task → review FAIL → redo → re-review PASS → final report with mocked BB responses, one rework cycle, candidate replacement, and distinct persistent role threads. Tests also cover a rejected local Git candidate and same-role review configuration. The expected Flask error-handler test logs an exception while asserting its JSON 500 response.

No live BB agents were dispatched in this verification. No Minecraft gameplay code was modified.

## SHA-256 snapshot

- `tools/oversee/pipeline.py`: `580B900F2C374A606C0809D030270D27F0B0FF384FEE2C3F906F26EF46049A2C`
- `tools/oversee/web.py`: `23F409E74BD8F806C7A2A0B8DB6C4C2503A2F6C2B55FCA45A6F4D60CB7FBE319`
- `tools/oversee/web_static/app.js`: `D2D64AD23CA204F17381FA75B4D153FC67A6D9218A26D4BCA70078AB797DF6CC`
- `tools/oversee/web_templates/index.html`: `C0F5C1618DD985A1EC3E83BD2FE68126852540045FF27E189B817D2E1530E7B9`
- `tools/oversee/test_pipeline.py`: `2F0AC0F55EFA6A3F0FBEC25CB043C7AD391F69F8D206A4487C6FB7FB8DCAF14A`
- `tools/oversee/test_continuous.py`: `42C791054D343FD1921DF5AEBFB38402B62A84D1C810C4DBBA46D8E1DC09DD0B`
- `tools/oversee/test_web.py`: `0864B6AB47FD85C2C727D7AA9A0E8A203952E0701F56863979B57164AB2B2365`

## Operational limit

The Git check verifies object existence and type in the selected local repository. It does not prove that the reviewer examined the commit's contents. When BB uses another checkout, set `repository` to that checkout before dispatching.
