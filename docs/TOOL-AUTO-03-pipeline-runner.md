# TOOL-AUTO-03 — local sequential pipeline runner

The runner lives in `tools/oversee/pipeline.py`; local commands are exposed by `python -m tools.oversee`. The implementation was tested with fake BB responses only. `start` creates local state and does not dispatch. Each `resume` call advances at most one stage, which may dispatch a real BB prompt when used outside tests.

## Configuration

JSON example:

```json
{
  "task_id": "TASK-123",
  "project": "proj_example",
  "roles": {
    "writer": {"provider": "codex", "model": "model-id", "reasoning": "high", "environment": "env_example"}
  },
  "stages": [
    {"id": "draft", "role": "writer", "prompt_file": "prompts/draft.txt", "next": "review", "required_checks": ["unit"]},
    {"id": "review", "role": "writer", "prompt": "Review this result:\n{{previous_output}}"}
  ]
}
```

`prompt_file` is resolved relative to the config file and copied into the SQLite config snapshot at `start`. Use either `prompt` or `prompt_file`. The only template token is `{{previous_output}}`, replaced with the JSON result that led to the current stage. A role reuses its recorded thread ID in later stages.

## Result gate and transitions

The runner appends the expected result format and IDs to each prompt. The final assistant text must contain exactly one JSON object. The runner matches `task_id`, `run_id`, `stage_id`, and the unique `attempt_id` before using its status. A repeated stage receives a fresh attempt ID. The record includes `status`, an `evidence_refs` array of strings, `implementation_commit` (a full lowercase Git commit ID or null if unavailable), and a `verification` array of objects with `name` and `status`. List each configured `required_checks` name once. Check statuses are `PASS`, `FAIL`, and `NOT_RUN`.

A result of `PASS` requires a commit, evidence, and passing verification. Review, re-review and final report results must refer to the current implementation commit when they provide a commit or return `PASS` or `FAIL`. A `FAIL` requires evidence and can represent a review finding even when every check passed. `BLOCKED`, `NEEDS_DESIGN`, and `NEEDS_MANUAL_TEST` pause the run. Missing, stale, malformed and contradictory results also pause. Resume reads the existing thread for a corrected result with the same attempt ID.

For `PASS`, set `on.PASS` or `next` to a later stage, or use null to finish. With neither field, the next listed stage runs. Set `kind` and `on` to configure the workflow. For example, the following stage list follows implementation with review and allows up to two trips through redo:

```json
[
  {"id":"implement","role":"writer","prompt":"Implement the task."},
  {"id":"review","role":"writer","kind":"review","prompt":"Review the candidate.","on":{"PASS":"report","FAIL":"redo"}},
  {"id":"redo","role":"writer","kind":"redo","prompt":"Address these findings: {{previous_output}}"},
  {"id":"re-review","role":"writer","kind":"re-review","prompt":"Review the corrected candidate.","on":{"PASS":"report","FAIL":"redo"}},
  {"id":"report","role":"writer","kind":"final-report","prompt":"Write the final result with evidence.","next":null}
]
```

Only a failed review or re-review can enter redo, and a passing redo goes to re-review. A third review failure pauses the run with the budget exhausted. SQLite commits the accepted result, next stage, and rework count together. Inspect includes the archived attempts when a stage repeats.

## Commands

```text
python -m tools.oversee --db run.sqlite start pipeline.json
python -m tools.oversee --db run.sqlite inspect RUN_ID
python -m tools.oversee --db run.sqlite resume RUN_ID --wait-seconds 30
python -m tools.oversee --db run.sqlite pause RUN_ID
python -m tools.oversee --db run.sqlite cancel RUN_ID
```

SQLite stores run state, per-stage state, thread ID, prompt text and SHA-256, send outcome, log sequence, and output. A process lock prevents concurrent `resume` calls on one run. `pause` stops later advancement; `cancel` prevents later dispatch but does not stop or retract a BB turn already sent. One `resume` call handles at most one stage. A bounded wait timeout leaves that stage in flight for a later call.

## Recovery and limits

Before a BB call, the runner commits a `submitting` intent. If a spawn is interrupted before BB returns an ID, the runner blocks for manual reconciliation. For an existing thread, it compares new `client/turn/requested` log events after the stored baseline with the exact prompt before treating an uncertain submission as sent. It never resends an uncertain prompt. Pending interactions, thread errors, unavailable model choices, and other execution errors block the run. `inspect` exposes the reason.

Idle permits result retrieval. The gate checks IDs, the commit format and candidate, evidence reference presence, and the reported verification outcomes. Evidence contents and Git objects are outside the gate's scope. A queued send stays pending while BB reports it in the queue. Prompt text and outputs are stored in SQLite. An unfinished submission from an older runner without an attempt ID pauses and requires a new run for gated execution. Historical completed runs remain readable as recorded.

Verification: `python -m unittest tools.oversee.test_bb_cli tools.oversee.test_pipeline -q` uses mocked CLI/BB responses and dispatches no real task.
