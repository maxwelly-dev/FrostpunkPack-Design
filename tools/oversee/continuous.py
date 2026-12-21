"""Foreground execution of a checkpointed pipeline."""

from __future__ import annotations

import time
from typing import Callable

from .pipeline import PipelineRunner


TERMINAL_STATES = frozenset({"completed", "cancelled", "blocked"})
RETRYABLE_PAUSES = frozenset({"Wait timed out; stage remains in flight", "Submission remains queued"})


def _progress(snapshot: dict) -> str:
    run = snapshot["run"]
    stage_id = run["current_stage"]
    if run["state"] == "completed":
        return f"{run['id']}: completed"
    if run["state"] == "cancelled":
        return f"{run['id']}: cancelled"
    label = f"{run['id']} [{stage_id}]"
    if run["error"]:
        return f"{label}: {run['state']}: {run['error']}"
    if stage_id is None:
        return f"{label}: {run['state']}"
    stage = next(row for row in snapshot["stages"] if row["stage_id"] == stage_id)
    return f"{label}: {stage['state']}"


def run_continuously(
    runner: PipelineRunner,
    run_id: str,
    *,
    poll_seconds: float = 5,
    wait_seconds: float = 30,
    sleep: Callable[[float], None] = time.sleep,
    report: Callable[[str], None] = print,
) -> dict:
    """Advance safe stages until completion or a condition requiring an operator.

    Each iteration delegates to resume, preserving its submission intent and lock.
    A timeout or queued send is polled; all other pauses require manual action.
    KeyboardInterrupt propagates without changing the SQLite checkpoint.
    """
    if poll_seconds <= 0 or wait_seconds <= 0:
        raise ValueError("poll_seconds and wait_seconds must be positive")
    snapshot = runner.inspect(run_id)
    previous_line = None
    while True:
        line = _progress(snapshot)
        if line != previous_line:
            report(line)
            previous_line = line
        run = snapshot["run"]
        if run["state"] in TERMINAL_STATES:
            return snapshot
        if run["error"] and run["error"] not in RETRYABLE_PAUSES:
            return snapshot
        transient = run["error"] in RETRYABLE_PAUSES
        if transient:
            sleep(poll_seconds)
            # Inspect again so cancellation or an operator pause is seen before
            # the next BB call. A restart follows the same checkpoint path.
            snapshot = runner.inspect(run_id)
            if snapshot["run"]["error"] not in RETRYABLE_PAUSES:
                continue
        snapshot = runner.resume(run_id, wait_seconds=wait_seconds)
