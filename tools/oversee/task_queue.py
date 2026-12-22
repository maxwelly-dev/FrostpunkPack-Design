"""Persistent, explicitly claimed task queue for Oversee.

Claiming creates a paused runner record; it never sends a BB request. A claimed
entry remains attached to its run after restart, including uncertain attempts.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .pipeline import PipelineRunner, load_config


class QueueConflict(RuntimeError):
    pass


_STAMP = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_TERMINAL = frozenset({"completed", "failed", "cancelled"})


class TaskQueue:
    def __init__(self, runner: PipelineRunner):
        self.runner = runner
        # The runner installs the legacy schema first. This migration adds only
        # queue-owned objects and is safe to repeat on an existing database.
        with runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(f"""CREATE TABLE IF NOT EXISTS task_queue (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                config TEXT NOT NULL,
                position INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN
                    ('queued','active','paused','completed','blocked','failed','cancelled')),
                run_id TEXT UNIQUE REFERENCES runs(id),
                error TEXT,
                created_at TEXT NOT NULL DEFAULT ({_STAMP}),
                updated_at TEXT NOT NULL DEFAULT ({_STAMP}),
                started_at TEXT,
                completed_at TEXT
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS task_queue_order ON task_queue(position, id)")
            db.execute("""CREATE TABLE IF NOT EXISTS task_id_sequences (
                prefix TEXT PRIMARY KEY, next_value INTEGER NOT NULL)""")

    def allocate_task_id(self, prefix: str = "TASK") -> str:
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", prefix):
            raise ValueError("Generated task ID prefix must be letters and digits, beginning with a letter")
        prefix = prefix.upper()
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT next_value FROM task_id_sequences WHERE prefix=?", (prefix,)).fetchone()
            number = row[0] if row else 1
            occupied = {row[0] for row in db.execute("SELECT task_id FROM task_queue")}
            occupied.update(json.loads(row[0]).get("task_id") for row in db.execute("SELECT config FROM runs"))
            while True:
                task_id = f"{prefix}-{number:06d}"
                if task_id not in occupied:
                    break
                number += 1
            db.execute("INSERT OR REPLACE INTO task_id_sequences VALUES(?,?)", (prefix, number + 1))
            return task_id

    def duplicate(self, config: dict) -> bool:
        """Detect a reused logical task ID; reruns remain explicit."""
        with self.runner._db() as db:
            return db.execute("SELECT 1 FROM task_queue WHERE task_id=? LIMIT 1",
                              (config["task_id"],)).fetchone() is not None

    @staticmethod
    def _entry(row: sqlite3.Row) -> dict[str, Any]:
        entry = dict(row)
        entry["config"] = json.loads(entry["config"])
        return entry

    @staticmethod
    def _get(db: sqlite3.Connection, entry_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM task_queue WHERE id=?", (entry_id,)).fetchone()
        if row is None:
            raise KeyError(entry_id)
        return row

    @staticmethod
    def _refresh(db: sqlite3.Connection) -> None:
        """Project operator pauses and runner outcomes without dispatching."""
        db.execute(f"""UPDATE task_queue SET
            state=(SELECT CASE state WHEN 'completed' THEN 'completed'
                       WHEN 'cancelled' THEN 'cancelled'
                       WHEN 'paused' THEN 'paused' ELSE 'blocked' END
                   FROM runs WHERE runs.id=task_queue.run_id),
            error=(SELECT error FROM runs WHERE runs.id=task_queue.run_id),
            updated_at={_STAMP},
            completed_at=CASE WHEN (SELECT state FROM runs WHERE runs.id=task_queue.run_id)
                                  IN ('completed','cancelled') THEN {_STAMP}
                              ELSE completed_at END
            WHERE state='active' AND run_id IS NOT NULL AND (
                (SELECT state FROM runs WHERE runs.id=task_queue.run_id)
                    IN ('completed','cancelled','blocked') OR
                (SELECT state FROM runs WHERE runs.id=task_queue.run_id)='paused' AND
                (SELECT error FROM runs WHERE runs.id=task_queue.run_id)='Paused by operator')""")

    def enqueue(self, config_path: str | Path, *, allow_rerun: bool = True) -> dict[str, Any]:
        """Validate and snapshot all prompts before entering the database."""
        return self.enqueue_many([load_config(config_path)], allow_rerun=allow_rerun)[0]

    def enqueue_many(self, configs: list[dict[str, Any]], *, allow_rerun: bool | list[bool] = True) -> list[dict[str, Any]]:
        """Insert already validated snapshots in one transaction, without claiming."""
        if not configs:
            raise ValueError("At least one task is required")
        for config in configs:
            self.runner._validate_snapshot(config)
        entries = []
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            flags = [allow_rerun] * len(configs) if isinstance(allow_rerun, bool) else allow_rerun
            if len(flags) != len(configs):
                raise ValueError("Rerun flags must match task count")
            seen = set()
            for config, permitted in zip(configs, flags):
                if not permitted:
                    if config["task_id"] in seen or db.execute(
                        "SELECT 1 FROM task_queue WHERE task_id=? LIMIT 1", (config["task_id"],)
                    ).fetchone():
                        raise QueueConflict("Duplicate task submission; allow an intentional rerun explicitly")
                seen.add(config["task_id"])
            position = db.execute("SELECT COALESCE(MAX(position),-1)+1 FROM task_queue").fetchone()[0]
            for config in configs:
                entry_id = uuid.uuid4().hex
                db.execute("INSERT INTO task_queue(id,task_id,config,position,state) VALUES(?,?,?,?,?)",
                           (entry_id, config["task_id"], json.dumps(config), position, "queued"))
                entries.append(self._entry(self._get(db, entry_id)))
                position += 1
        return entries

    def list(self) -> list[dict[str, Any]]:
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            return [self._entry(row) for row in db.execute(
                "SELECT * FROM task_queue ORDER BY position, id")]

    def inspect(self, entry_id: str) -> dict[str, Any]:
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            return self._entry(self._get(db, entry_id))

    def reorder(self, entry_id: str, before_id: str | None) -> dict[str, Any]:
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            source = self._get(db, entry_id)
            if source["state"] not in ("queued", "paused") or source["run_id"]:
                raise QueueConflict("Only unclaimed entries can be reordered")
            waiting = [row["id"] for row in db.execute(
                "SELECT id FROM task_queue WHERE state IN ('queued','paused') AND run_id IS NULL ORDER BY position,id")]
            waiting.remove(entry_id)
            if before_id is not None:
                if before_id not in waiting:
                    raise QueueConflict("Target is not another unclaimed entry")
                waiting.insert(waiting.index(before_id), entry_id)
            else:
                waiting.append(entry_id)
            # Keep claimed/history positions stable. Waiting entries need only
            # sort relative to one another; dense positions are safe in this txn.
            positions = [row[0] for row in db.execute(
                "SELECT position FROM task_queue WHERE state IN ('queued','paused') AND run_id IS NULL ORDER BY position,id")]
            for position, item_id in zip(positions, waiting):
                db.execute(f"UPDATE task_queue SET position=?,updated_at={_STAMP} WHERE id=?",
                           (position, item_id))
            return self._entry(self._get(db, entry_id))

    def claim(self, entry_id: str) -> dict[str, Any]:
        """Exactly one claimant receives a run; a retry is a conflict."""
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            row = self._get(db, entry_id)
            if row["state"] != "queued" or row["run_id"] is not None:
                raise QueueConflict("Entry is not available for claim")
            run_id = self.runner.insert_run(db, json.loads(row["config"]))
            db.execute(f"""UPDATE task_queue SET state='active',run_id=?,
                       started_at={_STAMP},updated_at={_STAMP} WHERE id=?""", (run_id, entry_id))
            return self._entry(self._get(db, entry_id))

    def pause(self, entry_id: str) -> dict[str, Any]:
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            row = self._get(db, entry_id)
            if row["state"] not in ("queued", "active"):
                raise QueueConflict("Entry cannot be paused")
            if row["run_id"]:
                db.execute("UPDATE runs SET state='paused',error='Paused by operator' WHERE id=?",
                           (row["run_id"],))
            db.execute(f"UPDATE task_queue SET state='paused',updated_at={_STAMP} WHERE id=?", (entry_id,))
            return self._entry(self._get(db, entry_id))

    def resume(self, entry_id: str) -> dict[str, Any]:
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._get(db, entry_id)
            if row["state"] not in ("paused", "blocked"):
                raise QueueConflict("Entry is not paused or blocked")
            if row["run_id"]:
                run = db.execute("SELECT state,error FROM runs WHERE id=?", (row["run_id"],)).fetchone()
                if row["state"] == "paused" and (run["state"] != "paused" or run["error"] != "Paused by operator"):
                    raise QueueConflict("Run changed while entry was paused")
                if row["state"] == "blocked" and run["state"] not in ("blocked", "paused"):
                    raise QueueConflict("Run changed while entry was blocked")
                db.execute("UPDATE runs SET state='paused',error=NULL WHERE id=?", (row["run_id"],))
            state = "active" if row["run_id"] else "queued"
            db.execute(f"UPDATE task_queue SET state=?,error=NULL,updated_at={_STAMP} WHERE id=?", (state, entry_id))
            return self._entry(self._get(db, entry_id))

    def cancel(self, entry_id: str) -> dict[str, Any]:
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            row = self._get(db, entry_id)
            if row["state"] in _TERMINAL:
                raise QueueConflict("Entry is terminal")
            if row["run_id"]:
                db.execute("UPDATE runs SET state='cancelled',error=NULL WHERE id=?", (row["run_id"],))
            db.execute(f"""UPDATE task_queue SET state='cancelled',error=NULL,
                       updated_at={_STAMP},completed_at={_STAMP} WHERE id=?""", (entry_id,))
            return self._entry(self._get(db, entry_id))

    def fail(self, entry_id: str, reason: str) -> dict[str, Any]:
        """Record an operator-confirmed failure; no automatic retry follows."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Failure reason is required")
        with self.runner._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db)
            row = self._get(db, entry_id)
            if row["state"] not in ("active", "blocked", "paused") or not row["run_id"]:
                raise QueueConflict("Only a claimed entry can fail")
            db.execute("UPDATE runs SET state='blocked',error=? WHERE id=?", (reason, row["run_id"]))
            db.execute(f"""UPDATE task_queue SET state='failed',error=?,
                       updated_at={_STAMP},completed_at={_STAMP} WHERE id=?""", (reason, entry_id))
            return self._entry(self._get(db, entry_id))
