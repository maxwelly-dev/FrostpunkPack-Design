"""Durable, single-stage BB prompt pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .bb_cli import BBCLI, BBProtocolError, BBTimeout
from .results import MAX_REWORK, REVIEW_KINDS, STAGE_KINDS, ResultError, result_prompt, validate_result


class PipelineError(RuntimeError):
    pass


RECOVERY_DEFAULTS = {"automatic_result_repair": True, "automatic_readiness_recovery": True,
                     "automatic_result_reconciliation": True, "poll_seconds": 2.0,
                     "backoff": 1.5, "readiness_timeout_seconds": 120.0,
                     "result_timeout_seconds": 1800.0, "max_format_repairs": 2}
AUTO_WAIT_REASONS = frozenset({"Waiting for thread readiness", "Agent working",
                               "Waiting for final structured result", "Repairing malformed result",
                               "Submission remains queued", "Wait timed out; stage remains in flight"})


def recovery_options(config: dict) -> dict:
    if not isinstance(config.get("recovery", {}), dict):
        raise ValueError("recovery must be an object")
    options = {**RECOVERY_DEFAULTS, **config.get("recovery", {})}
    for key in ("poll_seconds", "backoff", "readiness_timeout_seconds", "result_timeout_seconds"):
        if isinstance(options[key], bool) or not isinstance(options[key], (float, int)) or options[key] <= 0:
            raise ValueError(f"recovery.{key} must be positive")
    if options["backoff"] < 1:
        raise ValueError("recovery.backoff must be at least one")
    if not isinstance(options["max_format_repairs"], int) or not 0 <= options["max_format_repairs"] <= 2:
        raise ValueError("recovery.max_format_repairs must be 0, 1, or 2")
    for key in ("automatic_result_repair", "automatic_readiness_recovery", "automatic_result_reconciliation"):
        if not isinstance(options[key], bool):
            raise ValueError(f"recovery.{key} must be boolean")
    return options


def _pass_target(stages: list[dict], index: int) -> str | None:
    stage = stages[index]
    if "PASS" in stage.get("on", {}):
        return stage["on"]["PASS"]
    if "next" in stage:
        return stage["next"]
    return stages[index + 1]["id"] if index + 1 < len(stages) else None


def load_config(path: str | Path, *, preset: bool = False) -> dict[str, Any]:
    source = Path(path).resolve()
    config = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Config must be a JSON object")
    if "repository" in config:
        if not isinstance(config["repository"], str) or not config["repository"].strip():
            raise ValueError("repository must be a nonempty path")
        config["repository"] = str((source.parent / config["repository"]).resolve())
    if not isinstance(config, dict) or not isinstance(config.get("project"), str) or not config["project"].strip():
        raise ValueError("Config requires project ID")
    if not isinstance(config.get("task_id"), str) or not config["task_id"].strip():
        raise ValueError("Config requires task_id")
    recovery_options(config)
    from .task_identity import is_placeholder, valid_task_id, unresolved_placeholders, declared_task, primary_prompt
    if not preset and (is_placeholder(config["task_id"]) or not valid_task_id(config["task_id"])):
        raise ValueError("Executable task_id is unresolved or invalid")
    roles, stages = config.get("roles"), config.get("stages")
    if not isinstance(roles, dict) or not roles or not isinstance(stages, list) or not stages:
        raise ValueError("Config requires roles and stages")
    ids = set()
    for role_name, role in roles.items():
        if not isinstance(role_name, str) or not role_name.strip() or not isinstance(role, dict) or not all(isinstance(role.get(k), str) and role[k].strip() for k in ("provider", "model")):
            raise ValueError("Each role requires a nonempty ID, provider and model")
    for stage in stages:
        if not isinstance(stage, dict) or not all(isinstance(stage.get(k), str) for k in ("id", "role")):
            raise ValueError("Each stage requires id and role")
        if ("prompt" in stage) == ("prompt_file" in stage):
            raise ValueError("Each stage requires exactly one prompt or prompt_file")
        if "prompt_file" in stage:
            template = (source.parent / stage.pop("prompt_file")).resolve()
            stage["prompt"] = template.read_text(encoding="utf-8")
        if not isinstance(stage["prompt"], str):
            raise ValueError("Prompt must be text")
        if not preset and unresolved_placeholders(stage["prompt"]):
            raise ValueError(f"{stage['id']} contains unresolved task ID placeholders: {', '.join(unresolved_placeholders(stage['prompt']))}")
        if not stage["id"].strip() or not stage["role"].strip() or stage["id"] in ids or stage["role"] not in roles:
            raise ValueError("Duplicate stage ID or unknown role")
        ids.add(stage["id"])
    if not preset:
        declared, _ = declared_task(primary_prompt(config))
        if declared and config["task_id"].upper() != declared:
            raise ValueError(f"Executable task ID {config['task_id']} conflicts with primary Task declaration {declared}")
    positions = {stage["id"]: i for i, stage in enumerate(stages)}
    for i, stage in enumerate(stages):
        kind = stage.get("kind", "task")
        checks = stage.get("required_checks", [])
        routes = stage.get("on", {})
        if kind not in STAGE_KINDS:
            raise ValueError(f"Unknown stage kind for {stage['id']}")
        if (not isinstance(checks, list) or any(not isinstance(c, str) or not c.strip() for c in checks)
                or len(checks) != len(set(checks))):
            raise ValueError(f"{stage['id']}.required_checks must be a structured array of unique, nonempty names")
        exemption = stage.get("verification_exemption", config.get("verification_exemption"))
        if not preset and not checks and not (isinstance(exemption, str) and exemption.strip()):
            raise ValueError(f"{stage['id']} requires required_checks or a documented verification_exemption")
        if not isinstance(routes, dict) or routes.keys() - {"PASS", "FAIL"}:
            raise ValueError("Only PASS and FAIL can have transition targets")
        if "PASS" in routes and "next" in stage:
            raise ValueError("Use either on.PASS or next")
        for target in (*routes.values(), stage.get("next")):
            if target is not None and (not isinstance(target, str) or target not in positions):
                raise ValueError(f"Unknown next stage: {target}")
        passed = _pass_target(stages, i)
        if passed is not None:
            if positions[passed] <= i:
                raise ValueError("PASS transitions must move forward")
            if stages[positions[passed]].get("kind") == "redo":
                raise ValueError("A redo must be entered from a failed review")
        if kind == "final-report" and passed is not None:
            raise ValueError("A final report must be terminal")
        if kind == "redo" and (passed is None or stages[positions[passed]].get("kind") != "re-review"):
            raise ValueError("A redo must pass to re-review")
        failed = routes.get("FAIL")
        if failed is not None and (kind not in REVIEW_KINDS or stages[positions[failed]].get("kind") != "redo"):
            raise ValueError("FAIL may route only from review or re-review to redo")
    if stages[0].get("kind") == "redo":
        raise ValueError("The first stage cannot be a redo")
    implementers = {s["role"] for s in stages if s.get("kind", "task") in ("task", "redo")}
    reviewers = {s["role"] for s in stages if s.get("kind") in REVIEW_KINDS}
    if implementers & reviewers:
        raise ValueError("Implementer and reviewer stages require separate roles and threads")
    return config


def verify_commit(repository: str, commit: str) -> None:
    """Resolve a candidate in the local repository without trusting BB output."""
    try:
        result = subprocess.run(
            ["git", "-C", repository, "cat-file", "-t", commit],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PipelineError(f"Candidate Git verification unavailable: {exc}") from exc
    if result.returncode != 0 or result.stdout.strip() != "commit":
        raise PipelineError(f"Candidate Git commit was not verified in {repository}: {commit}")


class PipelineRunner:
    @staticmethod
    def _sync_queue(db: sqlite3.Connection, run_id: str, state: str, error: str | None) -> None:
        """Project operator pauses and runner outcomes into an installed queue."""
        if state == "paused":
            if error is None or error in AUTO_WAIT_REASONS:
                return
            if error != "Paused by operator":
                state = "blocked"
        if state not in ("paused", "completed", "cancelled", "blocked"):
            return
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_queue'").fetchone() is None:
            return
        stamp = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
        completed = f",completed_at={stamp}" if state in ("completed", "cancelled") else ""
        db.execute(f"""UPDATE task_queue SET state=?,error=?,updated_at={stamp}{completed}
                   WHERE run_id=? AND state IN ('active','paused','blocked')""", (state, error, run_id))

    def __init__(self, database: str | Path, bb: BBCLI | None = None):
        self.database = str(database)
        self.bb = bb or BBCLI()
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, config TEXT NOT NULL, state TEXT NOT NULL,
                    current_stage TEXT, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS stages (
                    run_id TEXT NOT NULL, stage_id TEXT NOT NULL, state TEXT NOT NULL,
                    thread_id TEXT, prompt_hash TEXT, prompt_text TEXT, send_outcome TEXT,
                    log_seq INTEGER NOT NULL DEFAULT 0, output TEXT,
                    PRIMARY KEY (run_id, stage_id), FOREIGN KEY (run_id) REFERENCES runs(id)
                );
                CREATE TABLE IF NOT EXISTS role_threads (
                    run_id TEXT NOT NULL, role TEXT NOT NULL, thread_id TEXT NOT NULL,
                    PRIMARY KEY (run_id, role)
                );
                CREATE TABLE IF NOT EXISTS stage_history (
                    run_id TEXT NOT NULL, attempt_id TEXT NOT NULL, record TEXT NOT NULL,
                    PRIMARY KEY (run_id, attempt_id)
                );
                CREATE TABLE IF NOT EXISTS recovery_history (
                    run_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
                    kind TEXT NOT NULL, detail TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS recovery_claims (
                    run_id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at REAL NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            for table, columns in (
                ("runs", {"rework_cycles": "INTEGER NOT NULL DEFAULT 0",
                          "candidate_commit": "TEXT", "previous_output": "TEXT",
                          "last_resume_error": "TEXT"}),
                ("stages", {"attempt_id": "TEXT", "result": "TEXT",
                            "baseline_seq": "INTEGER NOT NULL DEFAULT 0", "repair_count": "INTEGER NOT NULL DEFAULT 0",
                            "repair_state": "TEXT", "raw_output": "TEXT", "recovery_started_at": "TEXT",
                            "readiness_count": "INTEGER NOT NULL DEFAULT 0", "last_thread_state": "TEXT",
                            "repair_prompt": "TEXT", "repair_baseline_seq": "INTEGER NOT NULL DEFAULT 0",
                            "poll_count": "INTEGER NOT NULL DEFAULT 0", "recovery_state": "TEXT",
                            "last_scan_seq": "INTEGER NOT NULL DEFAULT -1"}),
            ):
                existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns.items():
                    if name not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def _run_lock(self, run_id: str):
        lock_path = Path(self.database).resolve().with_name(Path(self.database).name + f".{run_id}.lock")
        with lock_path.open("a+b") as handle:
            handle.seek(0)
            if handle.read(1) == b"":
                handle.seek(0)
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise PipelineError("Run is already being advanced") from exc
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def start(self, config_path: str | Path) -> str:
        config = load_config(config_path)
        return self.start_config(config)

    @staticmethod
    def insert_run(db: sqlite3.Connection, config: dict[str, Any]) -> str:
        """Insert a paused run in an existing transaction (also used by queue claims)."""
        run_id = uuid.uuid4().hex
        db.execute("INSERT INTO runs(id,config,state,current_stage) VALUES(?,?,?,?)",
                   (run_id, json.dumps(config), "paused", config["stages"][0]["id"]))
        db.executemany("INSERT INTO stages(run_id,stage_id,state) VALUES(?,?,?)",
                       [(run_id, s["id"], "pending") for s in config["stages"]])
        return run_id

    def start_config(self, config: dict[str, Any]) -> str:
        self._validate_snapshot(config)
        with self._db() as db:
            return self.insert_run(db, config)

    @staticmethod
    def _validate_snapshot(config: dict) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            load_config(path)

    def inspect(self, run_id: str) -> dict[str, Any]:
        with self._db() as db:
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(run_id)
            stages = db.execute("SELECT * FROM stages WHERE run_id=? ORDER BY rowid", (run_id,)).fetchall()
            history = db.execute("SELECT record FROM stage_history WHERE run_id=? ORDER BY rowid", (run_id,))
            recovery = db.execute("SELECT * FROM recovery_history WHERE run_id=? ORDER BY rowid", (run_id,))
            return {"run": dict(run), "stages": [dict(s) for s in stages],
                    "stage_history": [json.loads(row["record"]) for row in history],
                    "recovery_history": [dict(row) for row in recovery]}

    def _event(self, run_id: str, attempt_id: str | None, kind: str, detail: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO recovery_history(run_id,attempt_id,kind,detail) VALUES(?,?,?,?)",
                       (run_id, attempt_id or "", kind, detail))

    def claim_recovery(self, run_id: str, owner: str, *, ttl: float = 60) -> bool:
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM recovery_claims WHERE expires_at<?", (now,))
            current = db.execute("SELECT owner FROM recovery_claims WHERE run_id=?", (run_id,)).fetchone()
            if current and current["owner"] != owner:
                return False
            db.execute("INSERT OR REPLACE INTO recovery_claims VALUES(?,?,?)", (run_id, owner, now + ttl))
            return True

    def release_recovery(self, run_id: str, owner: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM recovery_claims WHERE run_id=? AND owner=?", (run_id, owner))

    def recoverable_runs(self) -> list[str]:
        with self._db() as db:
            has_queue = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_queue'").fetchone()
            queue_filter = """AND NOT EXISTS (SELECT 1 FROM task_queue WHERE task_queue.run_id=runs.id
                                AND task_queue.state IN ('paused','cancelled','failed'))""" if has_queue else ""
            return [row["id"] for row in db.execute(f"""SELECT runs.id FROM runs JOIN stages
                ON stages.run_id=runs.id AND stages.stage_id=runs.current_stage
                WHERE (stages.state IN ('submitting','in_flight') OR
                       stages.state='pending' AND runs.error='Waiting for thread readiness') AND
                (runs.state='running' AND (runs.last_resume_error IS NULL OR
                    runs.last_resume_error IN ('Waiting for thread readiness','Agent working',
                    'Waiting for final structured result','Repairing malformed result',
                    'Submission remains queued','Wait timed out; stage remains in flight',
                    'Thread not safely idle or awaiting interaction'))
                 OR runs.state='paused' AND runs.error IN
                 ('Waiting for thread readiness','Agent working','Waiting for final structured result',
                  'Repairing malformed result','Submission remains queued','Wait timed out; stage remains in flight')
                 OR runs.state='blocked' AND runs.error='Thread not safely idle or awaiting interaction')
                {queue_filter}""")]

    def pause(self, run_id: str) -> None:
        self._set_state(run_id, "paused", "Paused by operator")

    def cancel(self, run_id: str) -> None:
        # Local cancellation does not stop or retract a dispatched BB turn.
        self._set_state(run_id, "cancelled")

    def _set_state(self, run_id: str, state: str, error: str | None = None) -> None:
        with self._db() as db:
            old = db.execute("SELECT state,error FROM runs WHERE id=?", (run_id,)).fetchone()
            if old is None:
                raise KeyError(run_id)
            if old["state"] in ("completed", "cancelled"):
                raise PipelineError("Run is terminal")
            if old["state"] == "paused" and old["error"] == "Paused by operator" and state != "cancelled" and not (state == "paused" and error == "Paused by operator"):
                return
            if state == "running":
                db.execute("UPDATE runs SET state=?,error=?,last_resume_error=? WHERE id=?",
                           (state, error, old["error"], run_id))
            else:
                db.execute("UPDATE runs SET state=?,error=? WHERE id=?", (state, error, run_id))
            self._sync_queue(db, run_id, state, error)

    def _stage(self, config: dict, stage_id: str) -> dict:
        return next(s for s in config["stages"] if s["id"] == stage_id)

    @staticmethod
    def _identity(config: dict, run_id: str, stage_id: str, attempt_id: str) -> dict:
        return {"task_id": config.get("task_id", run_id), "run_id": run_id,
                "stage_id": stage_id, "attempt_id": attempt_id}

    def _record_result(self, run_id: str, config: dict, stage: dict, output: str, result: dict) -> None:
        status = result["status"]
        stage_id = stage["id"]
        if status == "PASS":
            verify_commit(config.get("repository", str(Path.cwd())), result["implementation_commit"])
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            current = db.execute("SELECT state,result FROM stages WHERE run_id=? AND stage_id=?", (run_id, stage_id)).fetchone()
            if run["current_stage"] != stage_id or current["state"] in ("completed", "rejected"):
                return
            if run["state"] == "cancelled" or (run["state"] == "paused" and run["error"] == "Paused by operator"):
                return
            cycles = run["rework_cycles"]
            state, reason, target = "paused", None, None
            if status == "PASS":
                target = _pass_target(config["stages"], config["stages"].index(stage))
                state = "paused" if target else "completed"
            elif status == "FAIL":
                target = stage.get("on", {}).get("FAIL")
                if target and cycles >= MAX_REWORK:
                    target, reason = None, "Rework limit exhausted after two cycles"
                elif target:
                    cycles += 1
                else:
                    reason = "Result FAIL has no rework transition"
            else:
                reason = f"Result {status} requires human input"

            stage_state = "in_flight" if reason else ("completed" if status == "PASS" else "rejected")
            db.execute("UPDATE stages SET state=?, output=?, result=? WHERE run_id=? AND stage_id=?",
                       (stage_state, output, json.dumps(result), run_id, stage_id))
            if target:
                prior = db.execute("SELECT * FROM stages WHERE run_id=? AND stage_id=?", (run_id, target)).fetchone()
                if prior["state"] != "pending":
                    if prior["state"] not in ("completed", "rejected"):
                        raise PipelineError("Transition target already has an unresolved attempt")
                    db.execute("INSERT INTO stage_history VALUES (?, ?, ?)",
                               (run_id, prior["attempt_id"], json.dumps(dict(prior))))
                    db.execute("""UPDATE stages SET state='pending', thread_id=NULL, attempt_id=NULL,
                               prompt_hash=NULL, prompt_text=NULL, send_outcome=NULL, log_seq=0,
                               output=NULL, result=NULL, baseline_seq=0, repair_count=0,
                               repair_state=NULL, raw_output=NULL, recovery_started_at=NULL,
                               readiness_count=0, last_thread_state=NULL, repair_prompt=NULL,
                               repair_baseline_seq=0, poll_count=0, recovery_state=NULL,
                               last_scan_seq=-1
                               WHERE run_id=? AND stage_id=?""", (run_id, target))
            candidate = run["candidate_commit"]
            if status == "PASS" and (not candidate or stage.get("kind", "task") in ("task", "redo")):
                candidate = result["implementation_commit"]
            db.execute("""UPDATE runs SET state=?, current_stage=?, error=?, rework_cycles=?,
                       candidate_commit=?, previous_output=? WHERE id=?""",
                       (state, stage_id if reason else target, reason, cycles, candidate,
                        run["previous_output"] if reason else output, run_id))
            self._sync_queue(db, run_id, state, reason)

    def _checkpoint_log(self, run_id: str, stage_id: str, thread_id: str, *, persist: bool = True) -> list[dict]:
        with self._db() as db:
            seq = db.execute("SELECT log_seq FROM stages WHERE run_id=? AND stage_id=?", (run_id, stage_id)).fetchone()[0]
        events = []
        cursor = seq
        while True:
            page = self.bb.log(thread_id, after_seq=cursor)
            events.extend(page)
            if not page or len(page) < 100:
                break
            cursor = max(e["seq"] for e in page)
        if events and persist:
            sequences = [e["seq"] for e in events if isinstance(e.get("seq"), int)]
            if not sequences:
                raise PipelineError("Log events lack sequence numbers")
            max_seq = max(sequences)
            with self._db() as db:
                db.execute("UPDATE stages SET log_seq=? WHERE run_id=? AND stage_id=?", (max_seq, run_id, stage_id))
        return events

    def _latest_seq(self, thread_id: str) -> int:
        cursor = 0
        while True:
            page = self.bb.log(thread_id, after_seq=cursor)
            if not page:
                return cursor
            cursor = max(e["seq"] for e in page)
            if len(page) < 100:
                return cursor

    def _completed_messages(self, thread_id: str, after_seq: int) -> list[str]:
        """BB output is only the latest turn; log retains earlier completed turns."""
        cursor = after_seq
        messages, last = [], None
        while True:
            page = self.bb.log(thread_id, after_seq=cursor)
            for event in page:
                if event.get("type") == "item/completed":
                    item = event.get("data", {}).get("item", {})
                    if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                        last = item["text"]
                elif event.get("type") == "turn/completed" and last is not None:
                    messages.append(last)
                    last = None
            if not page or len(page) < 100:
                break
            cursor = max(e["seq"] for e in page)
        return messages

    @staticmethod
    def _elapsed(start: str | None) -> float:
        if not start:
            return 0
        return (datetime.now(timezone.utc) - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()

    def _waiting(self, run_id: str, record: dict, reason: str, *, readiness: bool = False) -> dict:
        with self._db() as db:
            previous = db.execute("SELECT recovery_state FROM stages WHERE run_id=? AND stage_id=?",
                                  (run_id, record["stage_id"])).fetchone()[0]
            db.execute("""UPDATE stages SET recovery_started_at=COALESCE(recovery_started_at,
                       strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                       readiness_count=readiness_count+?, poll_count=poll_count+1
                       ,recovery_state=?
                       WHERE run_id=? AND stage_id=?""",
                       (1 if readiness else 0, reason, run_id, record["stage_id"]))
        if previous != reason:
            self._event(run_id, record.get("attempt_id"), "waiting", reason)
        try:
            self._set_state(run_id, "paused", reason)
        except PipelineError:
            pass
        return self.inspect(run_id)

    def _repair_prompt(self, identity: dict, stage: dict, diagnostic: str) -> str:
        return ("Correct only the format of your previous final JSON in this existing thread. "
                "Do not repeat implementation, rerun tests, modify files, create commits, or push. "
                "Preserve actual technical evidence, commit IDs, limitations, failures, and blockers. "
                "Never change a failed or unrun check to PASS without real evidence. "
                "Return exactly one JSON object with no Markdown. "
                f"Identifiers: {json.dumps(identity)}. "
                f"Required verification names: {json.dumps(stage.get('required_checks', []))}. "
                "Allowed result statuses: PASS, FAIL, BLOCKED, NEEDS_DESIGN, NEEDS_MANUAL_TEST. "
                "Allowed verification statuses: PASS, FAIL, NOT_RUN. "
                f"Validation error: {diagnostic}")

    def _send_repair(self, run_id: str, config: dict, stage: dict, record: dict, diagnostic: str, raw: str) -> dict:
        identity = self._identity(config, run_id, stage["id"], record["attempt_id"])
        prompt = self._repair_prompt(identity, stage, diagnostic)
        baseline = self._latest_seq(record["thread_id"])
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE stages SET repair_count=repair_count+1, repair_state='sending',
                       raw_output=?, repair_prompt=?, repair_baseline_seq=?,
                       recovery_started_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                       WHERE run_id=? AND stage_id=?""", (raw, prompt, baseline, run_id, stage["id"]))
        self._event(run_id, record["attempt_id"], "format_repair_requested",
                    json.dumps({"diagnostic": diagnostic, "raw_output": raw}))
        role = config["roles"][stage["role"]]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "repair.txt"
            path.write_text(prompt, encoding="utf-8")
            response = self.bb.submit(record["thread_id"], prompt_file=path,
                                      provider=role["provider"], model=role["model"],
                                      reasoning=role.get("reasoning"), environment=role.get("environment"))
        if response.get("delivery") not in ("sent", "queued"):
            raise PipelineError("Format repair delivery uncertain")
        with self._db() as db:
            db.execute("UPDATE stages SET repair_state='sent' WHERE run_id=? AND stage_id=?", (run_id, stage["id"]))
        return self._waiting(run_id, record, "Repairing malformed result")

    def _blocked(self, run_id: str, reason: str) -> dict:
        try:
            self._set_state(run_id, "blocked", reason)
        except PipelineError:
            pass
        return self.inspect(run_id)

    def _pending_interactions(self, thread_id: str) -> list[dict]:
        return [row for row in self.bb.interactions(thread_id)
                if row.get("status") in ("pending", "open", "waiting") or row.get("resolvedAt") is None and row.get("status") is None]

    def resume(self, run_id: str, *, wait_seconds: float = 1,
               allow_operator_resume: bool = False) -> dict[str, Any]:
        """Advance at most one stage, then return. Call again for the next stage."""
        if wait_seconds <= 0:
            raise ValueError("wait_seconds must be positive")
        with self._run_lock(run_id):
            return self._resume_locked(run_id, wait_seconds=wait_seconds,
                                       allow_operator_resume=allow_operator_resume)

    def _resume_locked(self, run_id: str, *, wait_seconds: float,
                       allow_operator_resume: bool = False) -> dict[str, Any]:
        snapshot = self.inspect(run_id)
        run = snapshot["run"]
        if run["state"] in ("completed", "cancelled"):
            return snapshot
        with self._db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_queue'").fetchone():
                queued = db.execute("SELECT state FROM task_queue WHERE run_id=?", (run_id,)).fetchone()
                if queued and queued["state"] in ("failed", "cancelled"):
                    raise PipelineError("Queue entry is terminal")
        if run["state"] == "paused" and run["error"] == "Paused by operator":
            if not allow_operator_resume:
                return snapshot
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_queue'").fetchone():
                    queued = db.execute("SELECT state FROM task_queue WHERE run_id=?", (run_id,)).fetchone()
                    if queued and queued["state"] != "active":
                        raise PipelineError("Resume the queue entry before its run")
                db.execute("UPDATE runs SET error=NULL WHERE id=? AND state='paused' AND error='Paused by operator'", (run_id,))
        config = json.loads(run["config"])
        stage_id = run["current_stage"]
        if stage_id is None:
            return snapshot
        stage = self._stage(config, stage_id)
        record = next(s for s in snapshot["stages"] if s["stage_id"] == stage_id)
        role = config["roles"][stage["role"]]
        options = recovery_options(config)
        self._set_state(run_id, "running")
        try:
            if record["state"] in ("submitting", "in_flight") and not record["attempt_id"]:
                self._set_state(run_id, "paused", "Missing result identity for a pre-gate submission")
                return self.inspect(run_id)
            if record["state"] == "pending":
                self._validate_snapshot(config)
                self.bb.version()
                with self._db() as db:
                    known = db.execute("SELECT thread_id FROM role_threads WHERE run_id=? AND role=?", (run_id, stage["role"])).fetchone()
                    thread_id = known[0] if known else None
                if thread_id:
                    thread = self.bb.status(thread_id)["thread"]
                    with self._db() as db:
                        db.execute("UPDATE stages SET last_thread_state=? WHERE run_id=? AND stage_id=?",
                                   (thread.get("status"), run_id, stage_id))
                    if thread.get("status") != "idle" or self._pending_interactions(thread_id):
                        if not options["automatic_readiness_recovery"] or self._elapsed(record["recovery_started_at"]) > options["readiness_timeout_seconds"]:
                            return self._blocked(run_id, "Recovery exhausted: thread readiness timeout or disabled")
                        return self._waiting(run_id, record, "Waiting for thread readiness", readiness=True)
                    # Check prior results before any new request to this role thread.
                    if record["recovery_started_at"]:
                        self._event(run_id, None, "readiness_recovered", thread_id)
                attempt_id = uuid.uuid4().hex
                identity = self._identity(config, run_id, stage_id, attempt_id)
                prompt = stage["prompt"].replace("{{previous_output}}", run["previous_output"] or "")
                candidate = run["candidate_commit"] if stage.get("kind") in (*REVIEW_KINDS, "final-report") else None
                prompt = result_prompt(prompt, identity, stage.get("required_checks", []), candidate)
                digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
                self.bb.validate_selection(role["provider"], role["model"], role.get("reasoning"), environment=role.get("environment"))
                baseline = self._latest_seq(thread_id) if thread_id else 0
                with self._db() as db:
                    db.execute("""UPDATE stages SET state='submitting',thread_id=?,prompt_hash=?,prompt_text=?,
                               send_outcome='unknown',log_seq=?,baseline_seq=?,attempt_id=?,recovery_started_at=NULL
                               WHERE run_id=? AND stage_id=?""",
                               (thread_id, digest, prompt, baseline, baseline, attempt_id, run_id, stage_id))
                # This committed intent is deliberately before the external call.
                with tempfile.TemporaryDirectory() as directory:
                    prompt_file = Path(directory) / "prompt.txt"
                    prompt_file.write_text(prompt, encoding="utf-8", newline="\n")
                    if thread_id:
                        response = self.bb.submit(thread_id, prompt_file=prompt_file, provider=role["provider"],
                                                  model=role["model"], reasoning=role.get("reasoning"), environment=role.get("environment"))
                        outcome = response.get("delivery")
                        if outcome not in ("sent", "queued"):
                            raise PipelineError("Unrecognized send outcome")
                    else:
                        response = self.bb.spawn(project=config["project"], prompt_file=prompt_file,
                                                 provider=role["provider"], model=role["model"],
                                                 reasoning=role.get("reasoning"), environment=role.get("environment"))
                        thread_id = response["id"]
                        outcome = "sent"
                with self._db() as db:
                    db.execute("UPDATE stages SET state='in_flight',thread_id=?,send_outcome=? WHERE run_id=? AND stage_id=?",
                               (thread_id, outcome, run_id, stage_id))
                    db.execute("INSERT OR REPLACE INTO role_threads(run_id,role,thread_id) VALUES(?,?,?)", (run_id, stage["role"], thread_id))
                record = next(s for s in self.inspect(run_id)["stages"] if s["stage_id"] == stage_id)
            elif record["state"] == "submitting":
                thread_id = record["thread_id"]
                if not thread_id:
                    return self._blocked(run_id, "Uncertain spawn: thread ID unavailable; manual reconciliation required")
                events = self._checkpoint_log(run_id, stage_id, thread_id, persist=False)
                proved = any(e.get("type") == "client/turn/requested" and
                           any(item.get("type") == "text" and item.get("text") == record["prompt_text"]
                               for item in e.get("data", {}).get("input", [])) for e in events)
                if not proved:
                    identity = self._identity(config, run_id, stage_id, record["attempt_id"])
                    for message in self._completed_messages(thread_id, record["baseline_seq"]):
                        try:
                            validate_result(message, identity, stage, run["candidate_commit"])
                            proved = True
                            break
                        except ResultError:
                            pass
                if not proved:
                    return self._blocked(run_id, "Uncertain submission: prompt not proved in new log events")
                with self._db() as db:
                    db.execute("UPDATE stages SET state='in_flight',send_outcome='reconciled' WHERE run_id=? AND stage_id=?", (run_id, stage_id))
                self._checkpoint_log(run_id, stage_id, thread_id)
            elif record["state"] != "in_flight":
                raise PipelineError(f"Cannot advance stage in state {record['state']}")
            thread_id = record["thread_id"]
            identity = self._identity(config, run_id, stage_id, record["attempt_id"])
            if record["repair_state"] == "sending":
                # The intent precedes the external call. A restart cannot infer delivery.
                events = []
                cursor = record["repair_baseline_seq"]
                while True:
                    page = self.bb.log(thread_id, after_seq=cursor)
                    events.extend(page)
                    if not page or len(page) < 100:
                        break
                    cursor = max(e["seq"] for e in page)
                proved = any(e.get("type") == "client/turn/requested" and
                             any(item.get("type") == "text" and item.get("text") == record["repair_prompt"]
                                 for item in e.get("data", {}).get("input", [])) for e in events)
                if not proved:
                    for message in self._completed_messages(thread_id, record["repair_baseline_seq"]):
                        try:
                            validate_result(message, identity, stage, run["candidate_commit"])
                            proved = True
                            break
                        except ResultError:
                            pass
                if not proved:
                    return self._blocked(run_id, "Delivery uncertain for format repair; manual reconciliation required")
                with self._db() as db:
                    db.execute("UPDATE stages SET repair_state='sent' WHERE run_id=? AND stage_id=?", (run_id, stage_id))
                self._event(run_id, record["attempt_id"], "repair_delivery_reconciled", thread_id)
                record = next(s for s in self.inspect(run_id)["stages"] if s["stage_id"] == stage_id)
            status = self.bb.status(thread_id)
            state = status["thread"].get("status")
            with self._db() as db:
                db.execute("UPDATE stages SET last_thread_state=? WHERE run_id=? AND stage_id=?",
                           (state, run_id, stage_id))
            if self._pending_interactions(thread_id):
                return self._blocked(run_id, "Pending user interaction")
            if record["send_outcome"] == "queued" and self.bb.queue(thread_id):
                return self._waiting(run_id, record, "Submission remains queued")
            if state == "error":
                return self._blocked(run_id, "BB thread error")
            self._checkpoint_log(run_id, stage_id, thread_id)
            if state != "idle":
                try:
                    self.bb.wait(thread_id, timeout_seconds=wait_seconds)
                    if self.bb.status(thread_id)["thread"].get("status") == "idle":
                        return self._resume_locked(run_id, wait_seconds=wait_seconds)
                except BBTimeout:
                    pass
                if self._elapsed(record["recovery_started_at"]) > options["result_timeout_seconds"]:
                    return self._blocked(run_id, "Recovery exhausted: final result timeout")
                return self._waiting(run_id, record, "Agent working")
            with self._db() as db:
                current_seq = db.execute("SELECT log_seq FROM stages WHERE run_id=? AND stage_id=?",
                                         (run_id, stage_id)).fetchone()[0]
            should_scan = record["last_scan_seq"] < current_seq
            messages = self._completed_messages(thread_id, record["baseline_seq"]) if should_scan else []
            if should_scan:
                with self._db() as db:
                    db.execute("UPDATE stages SET last_scan_seq=? WHERE run_id=? AND stage_id=?",
                               (current_seq, run_id, stage_id))
            if not messages and should_scan:
                try:
                    messages = [self.bb.output(thread_id)]
                except BBProtocolError:
                    messages = []
            found = None
            malformed = None
            stale = False
            for output in messages:
                if not (output.strip().startswith(("{", "[")) or
                        record["attempt_id"] in output and '"task_id"' in output):
                    continue
                try:
                    candidate = json.loads(output)
                except ValueError:
                    candidate = None
                if isinstance(candidate, dict) and any(k in candidate and candidate[k] != v for k, v in identity.items()):
                    stale = True
                    continue
                if isinstance(candidate, dict) and not any(k in candidate for k in identity):
                    continue
                try:
                    result = validate_result(output, identity, stage, run["candidate_commit"])
                    found = (output, result)
                    malformed = None
                except ResultError as exc:
                    malformed = (output, exc)
                    found = None
            if found and (options["automatic_result_reconciliation"] or messages[-1] == found[0]):
                output, result = found
                if record["result"] and record["output"] == output:
                    self._set_state(run_id, run["state"], run["error"])
                    return self.inspect(run_id)
                if options["automatic_result_reconciliation"]:
                    self._event(run_id, record["attempt_id"], "result_reconciled", "Completed result found in thread history")
            elif malformed and state == "idle":
                output, error = malformed
                if error.kind != "format":
                    with self._db() as db:
                        db.execute("UPDATE stages SET raw_output=? WHERE run_id=? AND stage_id=?", (output, run_id, stage_id))
                    self._set_state(run_id, "paused", str(error))
                    return self.inspect(run_id)
                if record["repair_state"] == "sent" and record["raw_output"] == output:
                    return self._waiting(run_id, record, "Waiting for final structured result")
                if options["automatic_result_repair"] and record["repair_count"] < options["max_format_repairs"]:
                    return self._send_repair(run_id, config, stage, record, str(error), output)
                with self._db() as db:
                    db.execute("UPDATE stages SET raw_output=? WHERE run_id=? AND stage_id=?", (output, run_id, stage_id))
                if not options["automatic_result_repair"]:
                    self._set_state(run_id, "paused", str(error))
                    return self.inspect(run_id)
                return self._blocked(run_id, f"Recovery exhausted: {error}")
            else:
                if stale and state == "idle" and not options["automatic_result_repair"]:
                    self._set_state(run_id, "paused", "Stale result: identifiers do not match the current attempt")
                    return self.inspect(run_id)
                if self._elapsed(record["recovery_started_at"]) > options["result_timeout_seconds"]:
                    return self._blocked(run_id, "Recovery exhausted: final result timeout")
                return self._waiting(run_id, record, "Waiting for final structured result")
            try:
                self._record_result(run_id, config, stage, output, result)
            except PipelineError as exc:
                self._set_state(run_id, "paused", str(exc))
            return self.inspect(run_id)
        except Exception as exc:
            return self._blocked(run_id, f"{type(exc).__name__}: {exc}")
