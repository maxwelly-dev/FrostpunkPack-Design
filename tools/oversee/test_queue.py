import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tools.oversee.pipeline import PipelineRunner
from tools.oversee.task_queue import QueueConflict, TaskQueue
from tools.oversee.test_pipeline import FakeBB
from tools.oversee.web import create_app


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "state.db"
        self.config = Path(self.tmp.name) / "pipeline.json"
        self.config.write_text(json.dumps({
            "task_id": "QUEUE-TEST", "project": "project", "verification_exemption": "Legacy queue fixture",
            "roles": {"worker": {"provider": "codex", "model": "model-a"}},
            "stages": [{"id": "one", "role": "worker", "prompt": "Do work"}],
        }), encoding="utf-8")
        self.bb = FakeBB()
        self.runner = PipelineRunner(self.db, self.bb)
        self.queue = TaskQueue(self.runner)

    def tearDown(self):
        self.tmp.cleanup()

    def test_persistence_ordering_and_complete_config(self):
        entries = [self.queue.enqueue(self.config) for _ in range(3)]
        self.assertEqual(len({entry["id"] for entry in entries}), 3)
        self.assertEqual(entries[0]["config"]["stages"][0]["prompt"], "Do work")
        self.queue.reorder(entries[2]["id"], entries[0]["id"])
        self.assertEqual([x["id"] for x in TaskQueue(PipelineRunner(self.db, self.bb)).list()],
                         [entries[2]["id"], entries[0]["id"], entries[1]["id"]])
        self.assertTrue(entries[0]["created_at"].endswith("Z"))
        self.assertIsNone(entries[0]["started_at"])
        self.assertIsNone(entries[0]["completed_at"])
        self.assertEqual(self.bb.calls, [])

    def test_prompt_file_is_snapshotted_before_claim(self):
        prompt = Path(self.tmp.name) / "prompt.txt"
        prompt.write_text("Original instructions", encoding="utf-8")
        config = json.loads(self.config.read_text())
        config["stages"][0] = {"id": "one", "role": "worker", "prompt_file": "prompt.txt"}
        self.config.write_text(json.dumps(config), encoding="utf-8")
        entry = self.queue.enqueue(self.config)
        prompt.unlink()
        claimed = self.queue.claim(entry["id"])
        saved = json.loads(self.runner.inspect(claimed["run_id"])["run"]["config"])
        self.assertEqual(saved["stages"][0]["prompt"], "Original instructions")
        self.assertNotIn("prompt_file", saved["stages"][0])

    def test_pause_resume_cancel_and_terminal_history(self):
        unclaimed = self.queue.enqueue(self.config)
        self.assertEqual(self.queue.cancel(unclaimed["id"])["state"], "cancelled")
        self.assertIsNone(self.queue.inspect(unclaimed["id"])["run_id"])
        entry = self.queue.enqueue(self.config)
        self.queue.pause(entry["id"])
        with self.assertRaises(QueueConflict):
            self.queue.claim(entry["id"])
        self.queue.resume(entry["id"])
        claimed = self.queue.claim(entry["id"])
        self.assertEqual(claimed["state"], "active")
        self.assertIsNotNone(claimed["started_at"])
        self.queue.pause(entry["id"])
        self.assertEqual(self.runner.inspect(claimed["run_id"])["run"]["error"], "Paused by operator")
        self.queue.resume(entry["id"])
        self.assertIsNone(self.runner.inspect(claimed["run_id"])["run"]["error"])
        cancelled = self.queue.cancel(entry["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertIsNotNone(cancelled["completed_at"])
        self.assertEqual(self.runner.inspect(claimed["run_id"])["run"]["state"], "cancelled")
        with self.assertRaises(QueueConflict):
            self.queue.claim(entry["id"])
        self.assertEqual(self.bb.calls, [])

    def test_concurrent_claim_and_restart_recovery(self):
        entry = self.queue.enqueue(self.config)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self._try_claim(entry["id"]), range(8)))
        claims = [x for x in results if x]
        self.assertEqual(len(claims), 1)
        run_id = claims[0]["run_id"]
        self.assertEqual(self.runner.inspect(run_id)["run"]["state"], "paused")
        self.assertEqual(TaskQueue(PipelineRunner(self.db, self.bb)).inspect(entry["id"])["run_id"], run_id)
        self.assertEqual(self.bb.calls, [])
        # A committed submission intent must not become a fresh queued claim.
        with self.runner._db() as db:
            db.execute("UPDATE stages SET state='submitting',attempt_id='attempt',send_outcome='unknown' WHERE run_id=?", (run_id,))
        with self.assertRaises(QueueConflict):
            TaskQueue(PipelineRunner(self.db, self.bb)).claim(entry["id"])
        self.assertEqual(self.bb.calls, [])

    def test_existing_runner_pause_projects_to_queue_and_survives_restart(self):
        entry = self.queue.claim(self.queue.enqueue(self.config)["id"])
        self.runner.pause(entry["run_id"])
        with self.runner._db() as db:
            state = db.execute("SELECT state FROM task_queue WHERE id=?", (entry["id"],)).fetchone()[0]
        self.assertEqual(state, "paused")
        restarted = TaskQueue(PipelineRunner(self.db, self.bb))
        self.assertEqual(restarted.inspect(entry["id"])["state"], "paused")
        self.assertEqual(restarted.resume(entry["id"])["state"], "active")
        self.assertIsNone(self.runner.inspect(entry["run_id"])["run"]["error"])
        self.assertEqual(self.bb.calls, [])

    def test_refresh_repairs_stale_operator_pause_without_touching_transient_pause(self):
        entry = self.queue.claim(self.queue.enqueue(self.config)["id"])
        with self.runner._db() as db:
            db.execute("UPDATE runs SET state='paused',error='Paused by operator' WHERE id=?", (entry["run_id"],))
        self.assertEqual(self.queue.inspect(entry["id"])["state"], "paused")
        other = self.queue.claim(self.queue.enqueue(self.config)["id"])
        self.assertEqual(self.queue.inspect(other["id"])["state"], "active")

    def _try_claim(self, entry_id):
        try:
            return TaskQueue(PipelineRunner(self.db, self.bb)).claim(entry_id)
        except QueueConflict:
            return None

    def test_completed_blocked_failed_and_runner_compatibility(self):
        old_run = self.runner.start(self.config)
        self.assertIsNone(self.runner.inspect(old_run)["run"]["error"])
        done = self.queue.claim(self.queue.enqueue(self.config)["id"])
        with patch("tools.oversee.pipeline.verify_commit"):
            self.runner.resume(done["run_id"])
        self.assertEqual(self.queue.inspect(done["id"])["state"], "completed")
        blocked = self.queue.claim(self.queue.enqueue(self.config)["id"])
        self.runner._set_state(blocked["run_id"], "blocked", "uncertain attempt")
        self.assertEqual(self.queue.inspect(blocked["id"])["state"], "blocked")
        self.assertEqual(self.queue.resume(blocked["id"])["state"], "active")
        self.runner._set_state(blocked["run_id"], "blocked", "operator investigated")
        failed = self.queue.fail(blocked["id"], "operator confirmed failure")
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(self.queue.inspect(failed["id"])["state"], "failed")
        self.assertEqual(self.runner.inspect(old_run)["run"]["state"], "paused")

    def test_existing_schema_migration_is_repeatable_and_preserves_rows(self):
        legacy = Path(self.tmp.name) / "legacy.db"
        with closing(sqlite3.connect(legacy)) as db, db:
            db.executescript("""
                CREATE TABLE runs(id TEXT PRIMARY KEY, config TEXT NOT NULL, state TEXT NOT NULL,
                    current_stage TEXT, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE stages(run_id TEXT NOT NULL, stage_id TEXT NOT NULL, state TEXT NOT NULL,
                    thread_id TEXT, prompt_hash TEXT, prompt_text TEXT, send_outcome TEXT,
                    log_seq INTEGER NOT NULL DEFAULT 0, output TEXT, PRIMARY KEY(run_id,stage_id));
                CREATE TABLE role_threads(run_id TEXT NOT NULL, role TEXT NOT NULL, thread_id TEXT NOT NULL,
                    PRIMARY KEY(run_id,role));
                CREATE TABLE stage_history(run_id TEXT NOT NULL, attempt_id TEXT NOT NULL, record TEXT NOT NULL,
                    PRIMARY KEY(run_id,attempt_id));
                CREATE TABLE templates(name TEXT PRIMARY KEY, config TEXT NOT NULL);
                INSERT INTO runs(id,config,state) VALUES('old','{}','completed');
                INSERT INTO stages(run_id,stage_id,state) VALUES('old','one','completed');
                INSERT INTO role_threads VALUES('old','worker','thr_old');
                INSERT INTO stage_history VALUES('old','attempt','{}');
                INSERT INTO templates VALUES('saved','{}');
            """)
        for _ in range(2):
            TaskQueue(PipelineRunner(legacy, self.bb)).enqueue(self.config)
        with closing(sqlite3.connect(legacy)) as db:
            for table in ("runs", "stages", "role_threads", "stage_history", "templates"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM task_queue").fetchone()[0], 2)

    def test_api_validates_and_controls_without_dispatch(self):
        app = create_app(self.db, runner=self.runner)
        client = app.test_client()
        page = client.get("/").get_data(as_text=True)
        token = re.search(r'name="oversee-token" content="([^"]+)"', page).group(1)
        headers = {"X-Oversee-Token": token}
        bad = json.loads(self.config.read_text())
        bad["stages"][0]["prompt_file"] = "secret"
        self.assertEqual(client.post("/api/queue", json=bad, headers=headers).status_code, 400)
        config = json.loads(self.config.read_text())
        first = client.post("/api/queue", json=config, headers=headers)
        self.assertEqual(first.status_code, 201)
        entry_id = first.json["id"]
        second = client.post("/api/queue", json={**config, "allow_rerun": True}, headers=headers).json["id"]
        self.assertEqual(client.post(f"/api/queue/{second}/reorder", json={"before_id": entry_id},
                                     headers=headers).status_code, 200)
        self.assertEqual(client.get("/api/queue").json["entries"][0]["id"], second)
        self.assertEqual(client.post(f"/api/queue/{entry_id}/claim", headers=headers).status_code, 200)
        self.assertEqual(client.post(f"/api/queue/{entry_id}/claim", headers=headers).status_code, 409)
        run_id = client.get(f"/api/queue/{entry_id}").json["run_id"]
        self.assertEqual(client.post(f"/api/runs/{run_id}/pause", headers=headers).status_code, 200)
        self.assertEqual(client.get(f"/api/queue/{entry_id}").json["state"], "paused")
        self.assertEqual(client.post(f"/api/runs/{run_id}/dispatch", json={"confirm": True}, headers=headers).status_code, 409)
        self.assertEqual(client.post(f"/api/queue/{entry_id}/resume", headers=headers).status_code, 200)
        self.assertEqual(client.get(f"/api/queue/{entry_id}").json["state"], "active")
        self.assertEqual(self.bb.calls, [])


if __name__ == "__main__":
    unittest.main()
