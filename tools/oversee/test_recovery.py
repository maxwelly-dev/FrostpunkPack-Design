"""Deterministic result and identity recovery regressions; no live BB dispatch."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tools.oversee.pipeline import PipelineRunner, load_config
from tools.oversee.results import ResultError, validate_result
from tools.oversee.task_identity import declared_task, resolve
from tools.oversee.task_queue import TaskQueue
from tools.oversee.test_pipeline import FakeBB, COMMIT
from tools.oversee.web import create_app


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.check = patch("tools.oversee.pipeline.verify_commit")
        self.check.start()
        self.addCleanup(self.check.stop)
        self.bb = FakeBB()
        self.bb.thread_status = "active"
        self.bb.timeout = True
        self.runner = PipelineRunner(self.root / "state.db", self.bb)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "task_id": "TOOL-AUTO-13", "project": "project",
            "roles": {"worker": {"provider": "codex", "model": "model-a"}},
            "stages": [{"id": "redo", "role": "worker", "prompt": "Task: TOOL-AUTO-13 — correction",
                        "required_checks": ["implementation-check"], "next": None}],
            "recovery": {"result_timeout_seconds": 10}
        }), encoding="utf-8")

    def started(self):
        run = self.runner.start(self.config)
        snapshot = self.runner.resume(run, wait_seconds=.01)
        self.assertEqual(snapshot["stages"][0]["state"], "in_flight")
        return run, snapshot["stages"][0]["attempt_id"]

    def message(self, text):
        seq = max(e["seq"] for e in self.bb.events) + 1
        self.bb.events += [
            {"seq": seq, "type": "item/completed", "data": {"item": {"type": "agentMessage", "text": text}}},
            {"seq": seq + 1, "type": "turn/completed", "data": {}}]

    def result(self, run, attempt, **changes):
        value = {"task_id": "TOOL-AUTO-13", "run_id": run, "stage_id": "redo",
                 "attempt_id": attempt, "status": "PASS", "evidence_refs": ["report.md"],
                 "implementation_commit": COMMIT,
                 "verification": [{"name": "implementation-check", "status": "PASS"}]}
        value.update(changes)
        return json.dumps(value)

    def test_tool_auto_13_intermediate_then_later_final_same_attempt(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        self.message("I switched to the correct worktree and will continue next turn.")
        waiting = self.runner.resume(run)
        self.assertEqual(waiting["run"]["error"], "Waiting for final structured result")
        self.assertEqual(len(self.bb.calls), 1)
        self.message(self.result(run, attempt))
        done = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(done["run"]["state"], "completed")
        self.assertEqual(len(self.bb.calls), 1)
        self.assertEqual(done["stages"][0]["attempt_id"], attempt)
        self.assertEqual(len([e for e in done["recovery_history"] if e["kind"] == "result_reconciled"]), 1)
        self.assertEqual(self.runner.resume(run)["run"]["state"], "completed")

    def test_wrong_attempt_is_ignored_until_matching_result(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        self.message(self.result(run, "wrong"))
        self.assertEqual(self.runner.resume(run)["run"]["error"], "Waiting for final structured result")
        self.message(self.result(run, attempt))
        self.assertEqual(self.runner.resume(run)["run"]["state"], "completed")

    def test_recoverable_legacy_block_reconciles_without_resend(self):
        run, attempt = self.started()
        with self.runner._db() as db:
            db.execute("UPDATE runs SET state='blocked',error='Thread not safely idle or awaiting interaction' WHERE id=?", (run,))
        self.bb.thread_status = "idle"
        self.message(self.result(run, attempt))
        TaskQueue(self.runner)
        self.assertIn(run, self.runner.recoverable_runs())
        done = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(done["run"]["state"], "completed")
        self.assertEqual(len(self.bb.calls), 1)

    def test_invalid_json_requests_repair_and_blocker_does_not(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        self.message('{"task_id":"TOOL-AUTO-13","bad":\\q}')
        repairing = self.runner.resume(run)
        self.assertEqual(repairing["stages"][0]["repair_count"], 1)
        self.message(self.result(run, attempt, status="BLOCKED", implementation_commit=None,
                                 verification=[{"name": "implementation-check", "status": "NOT_RUN"}]))
        blocked = self.runner.resume(run)
        self.assertEqual(blocked["run"]["state"], "paused")
        self.assertIn("BLOCKED", blocked["run"]["error"])
        self.assertEqual(blocked["stages"][0]["repair_count"], 1)

    def test_format_repair_preserves_attempt_and_raw_response(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        bad = self.result(run, attempt, verification=[{"check": "implementation-check", "status": "PASS"}])
        self.message(bad)
        waiting = self.runner.resume(run)
        self.assertEqual(waiting["stages"][0]["repair_count"], 1)
        self.assertEqual(waiting["stages"][0]["raw_output"], bad)
        prompt = self.bb.calls[-1][1]
        for field in (run, attempt, "implementation-check", "Do not repeat implementation"):
            self.assertIn(field, prompt)
        self.assertEqual(self.runner.resume(run)["run"]["error"], "Waiting for final structured result")
        self.message(self.result(run, attempt))
        self.assertEqual(PipelineRunner(self.root / "state.db", self.bb).resume(run)["run"]["state"], "completed")
        self.assertEqual(len(self.bb.calls), 2)

    def test_exhausted_repairs_and_substantive_failure(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        for number in range(3):
            self.message(self.result(run, attempt, verification=[{"name": "bad-name", "status": "PASS"}], evidence_refs=[f"r{number}"]))
            result = self.runner.resume(run)
        self.assertEqual(result["run"]["state"], "blocked")
        self.assertEqual(result["stages"][0]["repair_count"], 2)
        self.assertEqual(len(self.bb.calls), 3)
        other, other_attempt = self.started()
        self.bb.thread_status = "idle"
        self.message(self.result(other, other_attempt, verification=[{"name": "implementation-check", "status": "FAIL"}]))
        failed = self.runner.resume(other)
        self.assertIn("Contradictory", failed["run"]["error"])
        self.assertEqual(len(self.bb.calls), 4)

    def test_readiness_wait_before_second_send(self):
        config = json.loads(self.config.read_text())
        config["stages"][0]["next"] = "second"
        config["stages"].append({"id": "second", "role": "worker", "prompt": "More", "required_checks": ["second-check"]})
        self.config.write_text(json.dumps(config))
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        self.message(self.result(run, attempt))
        self.runner.resume(run)
        self.bb.thread_status = "active"
        waiting = self.runner.resume(run)
        self.assertEqual(waiting["run"]["error"], "Waiting for thread readiness")
        self.assertIn(run, PipelineRunner(self.root / "state.db", self.bb).recoverable_runs())
        self.assertEqual(len(self.bb.calls), 1)
        self.bb.thread_status = "idle"
        self.runner.resume(run)
        self.assertEqual(len(self.bb.calls), 2)

    def test_operator_pause_cancel_and_recovery_claim(self):
        run, _ = self.started()
        self.runner.pause(run)
        self.assertEqual(self.runner.resume(run)["run"]["error"], "Paused by operator")
        TaskQueue(self.runner)
        self.assertNotIn(run, self.runner.recoverable_runs())
        self.assertTrue(self.runner.claim_recovery(run, "worker-1"))
        self.assertFalse(PipelineRunner(self.root / "state.db", self.bb).claim_recovery(run, "worker-2"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda owner: PipelineRunner(self.root / "state.db", self.bb).claim_recovery(run, owner),
                                   ("worker-2", "worker-3")))
        self.assertEqual(claims, [False, False])
        self.runner.release_recovery(run, "worker-1")
        self.runner.cancel(run)
        self.assertEqual(self.runner.resume(run)["run"]["state"], "cancelled")

    def test_explicit_manual_resume_unpauses_run_but_respects_queue_pause(self):
        run = self.runner.start(self.config)
        self.runner.pause(run)
        self.assertEqual(self.runner.resume(run)["run"]["error"], "Paused by operator")
        resumed = self.runner.resume(run, allow_operator_resume=True, wait_seconds=.01)
        self.assertEqual(resumed["stages"][0]["state"], "in_flight")
        queue = TaskQueue(self.runner)
        entry = queue.claim(queue.enqueue(self.config)["id"])
        queue.pause(entry["id"])
        with self.assertRaisesRegex(RuntimeError, "queue entry"):
            self.runner.resume(entry["run_id"], allow_operator_resume=True)
        self.runner.cancel(entry["run_id"])
        self.assertEqual(queue.inspect(entry["id"])["state"], "cancelled")

    def test_repair_restart_reconciles_request_and_never_resends(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        self.message(self.result(run, attempt, verification=[]))
        original = self.bb.submit
        def interrupted(thread_id, **kwargs):
            prompt = Path(kwargs["prompt_file"]).read_text()
            self.bb.calls.append(("submit", prompt))
            seq = max(e["seq"] for e in self.bb.events) + 1
            self.bb.events.append({"seq": seq, "type": "client/turn/requested",
                                   "data": {"input": [{"type": "text", "text": prompt}]}})
            raise KeyboardInterrupt
        self.bb.submit = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.runner.resume(run)
        self.bb.submit = original
        self.assertEqual(self.runner.inspect(run)["stages"][0]["repair_state"], "sending")
        resumed = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(resumed["stages"][0]["repair_state"], "sent")
        self.assertEqual(len(self.bb.calls), 2)
        self.message(self.result(run, attempt))
        self.assertEqual(self.runner.resume(run)["run"]["state"], "completed")

    def test_uncertain_repair_delivery_stops_without_redispatch(self):
        run, attempt = self.started()
        self.bb.thread_status = "idle"
        self.message(self.result(run, attempt, verification=[]))
        def failed(thread_id, **kwargs):
            self.bb.calls.append(("submit", Path(kwargs["prompt_file"]).read_text()))
            raise RuntimeError("network lost")
        self.bb.submit = failed
        self.runner.resume(run)
        again = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertIn("Delivery uncertain", again["run"]["error"])
        self.assertEqual(len(self.bb.calls), 2)
        self.message(self.result(run, attempt))
        self.assertEqual(self.runner.resume(run)["run"]["state"], "completed")

    def test_readiness_timeout_and_queue_projection(self):
        queue = TaskQueue(self.runner)
        entry = queue.enqueue(self.config)
        claimed = queue.claim(entry["id"])
        run = claimed["run_id"]
        self.runner.resume(run, wait_seconds=.01)
        attempt = self.runner.inspect(run)["stages"][0]["attempt_id"]
        self.bb.thread_status = "idle"
        self.message(self.result(run, attempt))
        self.runner.resume(run)
        self.assertEqual(queue.inspect(entry["id"])["state"], "completed")
        second, _ = self.started()
        with self.runner._db() as db:
            db.execute("UPDATE stages SET state='pending', recovery_started_at='2000-01-01T00:00:00Z' WHERE run_id=?", (second,))
            db.execute("INSERT OR REPLACE INTO role_threads VALUES(?,?,?)", (second, "worker", "thr_existing"))
        self.bb.thread_status = "active"
        timed = self.runner.resume(second)
        self.assertIn("readiness timeout", timed["run"]["error"])

    def test_technical_blocker_projects_to_queue_and_needs_resume(self):
        queue = TaskQueue(self.runner)
        entry = queue.claim(queue.enqueue(self.config)["id"])
        run = entry["run_id"]
        self.runner.resume(run, wait_seconds=.01)
        attempt = self.runner.inspect(run)["stages"][0]["attempt_id"]
        self.bb.thread_status = "idle"
        self.message(self.result(run, attempt, status="BLOCKED", implementation_commit=None,
                                 verification=[{"name": "implementation-check", "status": "NOT_RUN"}]))
        self.runner.resume(run)
        self.assertEqual(queue.inspect(entry["id"])["state"], "blocked")
        self.assertEqual(queue.resume(entry["id"])["state"], "active")

    def test_legacy_migration_preserves_rows(self):
        path = self.root / "legacy.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY,config TEXT,state TEXT,current_stage TEXT,error TEXT,created_at TEXT)")
            db.execute("CREATE TABLE stages(run_id TEXT,stage_id TEXT,state TEXT,thread_id TEXT,prompt_hash TEXT,prompt_text TEXT,send_outcome TEXT,log_seq INTEGER,output TEXT,PRIMARY KEY(run_id,stage_id))")
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", ("legacy", json.dumps({"task_id": "OLD-1"}), "paused", "one", None, "old"))
            db.execute("INSERT INTO stages VALUES(?,?,?,?,?,?,?,?,?)", ("legacy", "one", "pending", None, None, None, None, 0, None))
        migrated = PipelineRunner(path, self.bb)
        self.assertEqual(migrated.inspect("legacy")["run"]["config"], json.dumps({"task_id": "OLD-1"}))
        self.assertEqual(migrated.inspect("legacy")["stages"][0]["repair_count"], 0)
        PipelineRunner(path, self.bb)

    def test_web_auto_id_preview_batch_and_duplicate(self):
        app = create_app(self.runner.database, runner=self.runner)
        client = app.test_client()
        import re
        token = re.search(r'name="oversee-token" content="([^"]+)"', client.get("/").get_data(as_text=True)).group(1)
        headers = {"X-Oversee-Token": token}
        config = json.loads(self.config.read_text())
        config["task_id"] = "DEV-XXX"
        config["task_id_mode"] = "auto"
        preview = client.post("/api/task-identity", json=config, headers=headers)
        self.assertEqual(preview.json["task_id"], "TOOL-AUTO-13")
        checked = client.post("/api/validate", json=config, headers=headers).json["config"]
        self.assertEqual(checked["task_id"], "TOOL-AUTO-13")
        self.assertEqual(config["task_id"], "DEV-XXX")
        first = client.post("/api/queue/batch", json=[config], headers=headers)
        self.assertEqual(first.status_code, 201)
        duplicate = client.post("/api/queue/batch", json=[config], headers=headers)
        self.assertEqual(duplicate.status_code, 409)
        rerun = client.post("/api/queue/batch", json=[{**config, "allow_rerun": True}], headers=headers)
        self.assertEqual(rerun.status_code, 201)
        self.assertNotEqual(first.json["entries"][0]["id"], rerun.json["entries"][0]["id"])
        generated = {**config, "task_id": "QUICK-001", "task_id_prefix": "WG",
                     "stages": [{**config["stages"][0], "prompt": "Implement a new task"}]}
        batch = client.post("/api/queue/batch", json=[generated, generated], headers=headers)
        self.assertEqual(batch.status_code, 201)
        generated_ids = [entry["task_id"] for entry in batch.json["entries"]]
        self.assertEqual(len(set(generated_ids)), 2)
        self.assertTrue(all(value.startswith("WG-") for value in generated_ids))
        self.assertTrue(all(entry["config"]["task_id"] == entry["task_id"] for entry in batch.json["entries"]))

    def test_validation_contract_and_identities(self):
        config = json.loads(self.config.read_text())
        config["stages"][0]["required_checks"] = '["implementation-check"]'
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "structured array"):
            load_config(self.config)
        config["stages"][0]["required_checks"] = ["implementation-check"]
        config["task_id"] = "DEV-XXX"
        config["stages"][0]["prompt"] += "\nTask: DEV-XXX\n{\"task_id\": \"QUICK-001\"}\nReference RES-XXX"
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "unresolved"):
            load_config(self.config)
        resolved = resolve(config)
        self.assertEqual(resolved["task_id"], "TOOL-AUTO-13")
        self.assertNotIn("DEV-XXX", resolved["stages"][0]["prompt"])
        self.assertNotIn("QUICK-001", resolved["stages"][0]["prompt"])
        self.assertIn("Reference RES-XXX", resolved["stages"][0]["prompt"])
        self.assertEqual(declared_task("Task: WG-HYDRO-RIVER-03 — River\nDependency: WG-SOIL-01"),
                         ("WG-HYDRO-RIVER-03", "River"))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            declared_task("Task: ABC-01\nTask: XYZ-02")
        config["task_id"] = "OTHER-99"
        with self.assertRaisesRegex(ValueError, "conflicts"):
            resolve(config, manual=True)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            resolve(config)
        self.assertEqual(resolve(config, override=True)["task_id"], "TOOL-AUTO-13")
        overridden = resolve(config, manual=True, override=True)
        self.assertEqual(overridden["task_id"], "OTHER-99")
        self.assertEqual(declared_task(overridden["stages"][0]["prompt"])[0], "OTHER-99")
        no_declaration = {"task_id": "QUICK-001", "stages": [{"prompt": "Implement this task"}]}
        self.assertEqual(resolve(no_declaration, generated="WG-000031")["task_id"], "WG-000031")

    def test_transactional_generated_ids_and_rerun_snapshots(self):
        queue = TaskQueue(self.runner)
        historical = json.loads(self.config.read_text())
        historical["task_id"] = "WG-000001"
        historical["stages"][0]["prompt"] = "Legacy task without a declaration"
        self.runner.start_config(historical)
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: queue.allocate_task_id("WG"), range(30)))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("WG-000001", ids)
        config = json.loads(self.config.read_text())
        config["task_id"] = "DEV-XXX"
        first = resolve(config)
        entries = queue.enqueue_many([first, first])
        self.assertEqual(entries[0]["task_id"], entries[1]["task_id"])
        self.assertNotEqual(entries[0]["id"], entries[1]["id"])
        self.assertNotEqual(queue.claim(entries[0]["id"])["run_id"], queue.claim(entries[1]["id"])["run_id"])

    def test_result_gate_rejects_fields_names_status_and_contradiction(self):
        identity = {"task_id": "T-1", "run_id": "r", "stage_id": "s", "attempt_id": "a"}
        stage = {"required_checks": ["unit"]}
        good = {**identity, "status": "PASS", "evidence_refs": ["r"],
                "implementation_commit": COMMIT, "verification": [{"name": "unit", "status": "PASS"}]}
        for change in ({"extra": 1}, {"verification": [{"check": "unit", "status": "PASS"}]},
                       {"verification": [{"name": "unit", "status": "GREEN"}]},
                       {"verification": []},
                       {"verification": [{"name": "unit", "status": "FAIL"}]},
                       {"verification": [{"name": "unit", "status": "NOT_RUN"}, {"name": "other", "status": "PASS"}]},
                       {"verification": [{"name": "unit", "status": "PASS"}, {"name": "other", "status": "NOT_RUN"}]}):
            with self.subTest(change=change), self.assertRaises(ResultError):
                validate_result(json.dumps({**good, **change}), identity, stage, None)
        with self.assertRaises(ResultError):
            validate_result('{"bad":\\q}', identity, stage, None)


if __name__ == "__main__":
    unittest.main()
