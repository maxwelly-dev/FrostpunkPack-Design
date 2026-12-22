"""Durable, single-stage BB prompt pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .bb_cli import BBCLI, BBProtocolError, BBTimeout
from .results import MAX_REWORK, REVIEW_KINDS, STAGE_KINDS, ResultError, result_prompt, validate_result


class PipelineError(RuntimeError):
    pass


def _pass_target(stages: list[dict], index: int) -> str | None:
    stage = stages[index]
    if "PASS" in stage.get("on", {}):
        return stage["on"]["PASS"]
    if "next" in stage:
        return stage["next"]
    return stages[index + 1]["id"] if index + 1 < len(stages) else None


def load_config(path: str | Path) -> dict[str, Any]:
    source = Path(path).resolve()
    config = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Config must be a JSON object")
    if "repository" in config:
        if not isinstance(config["repository"], str) or not config["repository"].strip():
            raise ValueError("repository must be a nonempty path")
        config["repository"] = str((source.parent / config["repository"]).resolve())
    if not isinstance(config, dict) or not isinstance(config.get("project"), str):
        raise ValueError("Config requires project ID")
    if not isinstance(config.get("task_id"), str) or not config["task_id"].strip():
        raise ValueError("Config requires task_id")
    roles, stages = config.get("roles"), config.get("stages")
    if not isinstance(roles, dict) or not roles or not isinstance(stages, list) or not stages:
        raise ValueError("Config requires roles and stages")
    ids = set()
    for role in roles.values():
        if not isinstance(role, dict) or not all(isinstance(role.get(k), str) for k in ("provider", "model")):
            raise ValueError("Each role requires provider and model")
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
        if stage["id"] in ids or stage["role"] not in roles:
            raise ValueError("Duplicate stage ID or unknown role")
        ids.add(stage["id"])
    positions = {stage["id"]: i for i, stage in enumerate(stages)}
    for i, stage in enumerate(stages):
        kind = stage.get("kind", "task")
        checks = stage.get("required_checks", [])
        routes = stage.get("on", {})
        if kind not in STAGE_KINDS:
            raise ValueError(f"Unknown stage kind for {stage['id']}")
        if (not isinstance(checks, list) or any(not isinstance(c, str) or not c.strip() for c in checks)
                or len(checks) != len(set(checks))):
            raise ValueError("required_checks must contain unique, nonempty names")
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
        if state == "paused" and error != "Paused by operator":
            return
        if state not in ("paused", "completed", "cancelled", "blocked"):
            return
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_queue'").fetchone() is None:
            return
        stamp = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
        completed = f",completed_at={stamp}" if state in ("completed", "cancelled") else ""
        db.execute(f"""UPDATE task_queue SET state=?,error=?,updated_at={stamp}{completed}
                   WHERE run_id=? AND state='active'""", (state, error, run_id))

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
            """)
            db.execute("BEGIN IMMEDIATE")
            for table, columns in (
                ("runs", {"rework_cycles": "INTEGER NOT NULL DEFAULT 0",
                          "candidate_commit": "TEXT", "previous_output": "TEXT"}),
                ("stages", {"attempt_id": "TEXT", "result": "TEXT"}),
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
        with self._db() as db:
            return self.insert_run(db, config)

    def inspect(self, run_id: str) -> dict[str, Any]:
        with self._db() as db:
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(run_id)
            stages = db.execute("SELECT * FROM stages WHERE run_id=? ORDER BY rowid", (run_id,)).fetchall()
            history = db.execute("SELECT record FROM stage_history WHERE run_id=? ORDER BY rowid", (run_id,))
            return {"run": dict(run), "stages": [dict(s) for s in stages],
                    "stage_history": [json.loads(row["record"]) for row in history]}

    def pause(self, run_id: str) -> None:
        self._set_state(run_id, "paused", "Paused by operator")

    def cancel(self, run_id: str) -> None:
        # Local cancellation does not stop or retract a dispatched BB turn.
        self._set_state(run_id, "cancelled")

    def _set_state(self, run_id: str, state: str, error: str | None = None) -> None:
        with self._db() as db:
            old = db.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
            if old is None:
                raise KeyError(run_id)
            if old["state"] in ("completed", "cancelled"):
                raise PipelineError("Run is terminal")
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
                               output=NULL, result=NULL WHERE run_id=? AND stage_id=?""", (run_id, target))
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

    def _blocked(self, run_id: str, reason: str) -> dict:
        self._set_state(run_id, "blocked", reason)
        return self.inspect(run_id)

    def _pending_interactions(self, thread_id: str) -> list[dict]:
        return [row for row in self.bb.interactions(thread_id)
                if row.get("status") in ("pending", "open", "waiting") or row.get("resolvedAt") is None and row.get("status") is None]

    def resume(self, run_id: str, *, wait_seconds: float = 1) -> dict[str, Any]:
        """Advance at most one stage, then return. Call again for the next stage."""
        if wait_seconds <= 0:
            raise ValueError("wait_seconds must be positive")
        with self._run_lock(run_id):
            return self._resume_locked(run_id, wait_seconds=wait_seconds)

    def _resume_locked(self, run_id: str, *, wait_seconds: float) -> dict[str, Any]:
        snapshot = self.inspect(run_id)
        run = snapshot["run"]
        if run["state"] in ("completed", "cancelled"):
            return snapshot
        config = json.loads(run["config"])
        stage_id = run["current_stage"]
        if stage_id is None:
            return snapshot
        stage = self._stage(config, stage_id)
        record = next(s for s in snapshot["stages"] if s["stage_id"] == stage_id)
        role = config["roles"][stage["role"]]
        self._set_state(run_id, "running")
        try:
            if record["state"] in ("submitting", "in_flight") and not record["attempt_id"]:
                self._set_state(run_id, "paused", "Missing result identity for a pre-gate submission")
                return self.inspect(run_id)
            if record["state"] == "pending":
                self.bb.version()
                attempt_id = uuid.uuid4().hex
                identity = self._identity(config, run_id, stage_id, attempt_id)
                prompt = stage["prompt"].replace("{{previous_output}}", run["previous_output"] or "")
                candidate = run["candidate_commit"] if stage.get("kind") in (*REVIEW_KINDS, "final-report") else None
                prompt = result_prompt(prompt, identity, stage.get("required_checks", []), candidate)
                digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
                with self._db() as db:
                    known = db.execute("SELECT thread_id FROM role_threads WHERE run_id=? AND role=?", (run_id, stage["role"])).fetchone()
                    thread_id = known[0] if known else None
                self.bb.validate_selection(role["provider"], role["model"], role.get("reasoning"), environment=role.get("environment"))
                baseline = self._latest_seq(thread_id) if thread_id else 0
                with self._db() as db:
                    db.execute("""UPDATE stages SET state='submitting',thread_id=?,prompt_hash=?,prompt_text=?,
                               send_outcome='unknown',log_seq=?,attempt_id=? WHERE run_id=? AND stage_id=?""",
                               (thread_id, digest, prompt, baseline, attempt_id, run_id, stage_id))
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
                if not any(e.get("type") == "client/turn/requested" and
                           any(item.get("type") == "text" and item.get("text") == record["prompt_text"]
                               for item in e.get("data", {}).get("input", [])) for e in events):
                    return self._blocked(run_id, "Uncertain submission: prompt not proved in new log events")
                with self._db() as db:
                    db.execute("UPDATE stages SET state='in_flight',send_outcome='reconciled' WHERE run_id=? AND stage_id=?", (run_id, stage_id))
                self._checkpoint_log(run_id, stage_id, thread_id)
            elif record["state"] != "in_flight":
                raise PipelineError(f"Cannot advance stage in state {record['state']}")
            thread_id = record["thread_id"]
            status = self.bb.status(thread_id)
            if self._pending_interactions(thread_id):
                return self._blocked(run_id, "Pending user interaction")
            if record["send_outcome"] == "queued" and self.bb.queue(thread_id):
                self._set_state(run_id, "paused", "Submission remains queued")
                return self.inspect(run_id)
            if status["thread"]["status"] == "error":
                return self._blocked(run_id, "BB thread error")
            self._checkpoint_log(run_id, stage_id, thread_id)
            if status["thread"]["status"] != "idle":
                try:
                    self.bb.wait(thread_id, timeout_seconds=wait_seconds)
                except BBTimeout:
                    self._set_state(run_id, "paused", "Wait timed out; stage remains in flight")
                    return self.inspect(run_id)
                status = self.bb.status(thread_id)
            if status["thread"]["status"] != "idle" or self._pending_interactions(thread_id):
                return self._blocked(run_id, "Thread not safely idle or awaiting interaction")
            self._checkpoint_log(run_id, stage_id, thread_id)
            identity = self._identity(config, run_id, stage_id, record["attempt_id"])
            try:
                output = self.bb.output(thread_id)
                result = validate_result(output, identity, stage, run["candidate_commit"])
            except (ResultError, BBProtocolError) as exc:
                self._set_state(run_id, "paused", str(exc))
                return self.inspect(run_id)
            try:
                self._record_result(run_id, config, stage, output, result)
            except PipelineError as exc:
                self._set_state(run_id, "paused", str(exc))
            return self.inspect(run_id)
        except Exception as exc:
            return self._blocked(run_id, f"{type(exc).__name__}: {exc}")
