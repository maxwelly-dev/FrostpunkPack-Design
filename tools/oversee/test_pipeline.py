import json
import tempfile
import subprocess
import unittest
from unittest.mock import patch
from pathlib import Path

from tools.oversee.pipeline import PipelineError, PipelineRunner, load_config, verify_commit
from tools.oversee.bb_cli import BBCLIError, BBTimeout


COMMIT = "a" * 40


class FakeBB:
    def __init__(self):
        self.calls = []
        self.thread_status = "idle"
        self.pending = []
        self.fail_spawn = False
        self.fail_model = False
        self.fail_version = False
        self.interrupt_submit = False
        self.timeout = False
        self.output_override = None
        self.result_status = "PASS"
        self.check_status = "PASS"
        self.commit = COMMIT
        self.events = [{"seq": 1, "type": "message", "data": {"text": "first"}}]

    def validate_selection(self, *args, **kwargs):
        if self.fail_model:
            raise ValueError("Model unavailable")

    def version(self):
        if self.fail_version:
            raise BBCLIError("BB executable unavailable")
        return "0.49.0"

    def spawn(self, **kwargs):
        self.calls.append(("spawn", Path(kwargs["prompt_file"]).read_text()))
        if self.fail_spawn:
            raise RuntimeError("network lost after send")
        return {"id": f"thr_{sum(kind == 'spawn' for kind, _ in self.calls)}"}

    def submit(self, thread_id, **kwargs):
        prompt = Path(kwargs["prompt_file"]).read_text()
        self.calls.append(("submit", prompt))
        if self.interrupt_submit:
            self.events.append({"seq": 2, "type": "client/turn/requested",
                                "data": {"input": [{"type": "text", "text": prompt}]}})
            raise KeyboardInterrupt
        return {"delivery": "sent"}

    def status(self, thread_id):
        return {"thread": {"status": self.thread_status, "providerId": "codex"}}

    def interactions(self, thread_id):
        return self.pending

    def queue(self, thread_id):
        return []

    def log(self, thread_id, *, after_seq=None):
        return [e for e in self.events if e["seq"] > (after_seq or 0)]

    def wait(self, thread_id, *, timeout_seconds):
        if self.timeout:
            raise BBTimeout("Still working")
        self.thread_status = "idle"
        return {"matched": True}

    def output(self, thread_id):
        if self.output_override is not None:
            return self.output_override
        result = json.loads(self.calls[-1][1].splitlines()[-1])
        result.update(status=self.result_status, evidence_refs=["docs/report.md"], implementation_commit=self.commit)
        for check in result["verification"]:
            check["status"] = self.check_status
        return json.dumps(result)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.commit_check = patch("tools.oversee.pipeline.verify_commit")
        self.commit_check.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = self.root / "pipeline.json"
        self.config.write_text(json.dumps({
            "task_id": "TEST-1", "project": "proj_1", "verification_exemption": "Legacy fixture stages without checks",
            "recovery": {"automatic_result_repair": False},
            "roles": {"worker": {"provider": "codex", "model": "model-a", "reasoning": "high"}},
            "stages": [{"id": "one", "role": "worker", "prompt": "first", "required_checks": ["unit"]},
                       {"id": "two", "role": "worker", "prompt": "next: {{previous_output}}"}]
        }))
        self.bb = FakeBB()
        self.runner = PipelineRunner(self.root / "state.db", self.bb)

    def tearDown(self):
        self.commit_check.stop()
        self.tmp.cleanup()

    def test_sequential_stages_persist_ids_hashes_and_outputs(self):
        run = self.runner.start(self.config)
        self.assertEqual(self.bb.calls, [])
        one = self.runner.resume(run)
        self.assertEqual(one["run"]["current_stage"], "two")
        self.assertEqual(one["stages"][0]["thread_id"], "thr_1")
        self.assertEqual(one["stages"][0]["log_seq"], 1)
        self.assertEqual(len(one["stages"][0]["prompt_hash"]), 64)
        two = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(two["run"]["state"], "completed")
        self.assertEqual([call for call, _ in self.bb.calls], ["spawn", "submit"])
        self.assertTrue(self.bb.calls[0][1].startswith("first\n"))
        self.assertIn("next: " + one["stages"][0]["output"], self.bb.calls[1][1])

    def test_uncertain_spawn_never_resends(self):
        self.bb.fail_spawn = True
        run = self.runner.start(self.config)
        self.assertEqual(self.runner.resume(run)["run"]["state"], "blocked")
        self.bb.fail_spawn = False
        second = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertIn("Uncertain spawn", second["run"]["error"])
        self.assertEqual(len(self.bb.calls), 1)

    def test_failed_preflight_leaves_stage_safe_to_resume(self):
        run = self.runner.start(self.config)
        original = self.runner.inspect(run)["stages"][0]
        self.bb.fail_version = True
        failed = self.runner.resume(run)
        self.assertIn("BB executable unavailable", failed["run"]["error"])
        self.assertEqual(failed["stages"][0], original)
        self.assertEqual(self.bb.calls, [])
        self.bb.fail_version = False
        resumed = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(resumed["run"]["current_stage"], "two")
        self.assertEqual(len(self.bb.calls), 1)

    def test_interaction_and_model_failure_block(self):
        run = self.runner.start(self.config)
        self.bb.pending = [{"status": "pending"}]
        self.assertEqual(self.runner.resume(run)["run"]["state"], "blocked")
        self.assertEqual(self.runner.inspect(run)["stages"][0]["state"], "in_flight")
        other = self.runner.start(self.config)
        self.bb.fail_model = True
        self.assertEqual(self.runner.resume(other)["run"]["state"], "blocked")
        self.assertEqual(len(self.bb.calls), 1)

    def test_pause_cancel_and_config_validation(self):
        run = self.runner.start(self.config)
        self.runner.pause(run)
        self.assertEqual(self.runner.inspect(run)["run"]["state"], "paused")
        self.runner.cancel(run)
        self.assertEqual(self.runner.inspect(run)["run"]["state"], "cancelled")
        self.assertEqual(self.bb.calls, [])
        config = json.loads(self.config.read_text())
        config["stages"][1]["next"] = "one"
        self.config.write_text(json.dumps(config))
        with self.assertRaises(ValueError):
            load_config(self.config)

    def test_uncertain_existing_submission_requires_log_evidence(self):
        run = self.runner.start(self.config)
        self.runner.resume(run)
        with self.runner._db() as db:
            db.execute("""UPDATE stages SET state='submitting',thread_id='thr_1',prompt_text='unseen',
                       send_outcome='unknown',attempt_id='test-attempt' WHERE run_id=? AND stage_id='two'""", (run,))
        result = self.runner.resume(run)
        self.assertIn("Uncertain submission", result["run"]["error"])
        self.assertEqual(len(self.bb.calls), 1)

    def test_idle_without_valid_current_result_waits_or_pauses_without_resending(self):
        run = self.runner.start(self.config)
        for invalid, reason in (("", "Waiting for final structured result"),
                                ("done", "Waiting for final structured result"),
                                ("[]", "Malformed")):
            with self.subTest(invalid=invalid):
                self.bb.events.append({"seq": self.bb.events[-1]["seq"] + 1, "type": "message", "data": {}})
                self.bb.output_override = invalid
                result = self.runner.resume(run)
                self.assertEqual(result["run"]["state"], "paused")
                self.assertIn(reason, result["run"]["error"])
                self.assertEqual(result["run"]["current_stage"], "one")
                self.assertEqual(result["stages"][0]["state"], "in_flight")
        self.bb.output_override = None
        stale = json.loads(self.bb.output("thr_1"))
        stale["attempt_id"] = "previous-attempt"
        self.bb.events.append({"seq": self.bb.events[-1]["seq"] + 1, "type": "message", "data": {}})
        self.bb.output_override = json.dumps(stale)
        self.assertIn("Stale", self.runner.resume(run)["run"]["error"])
        self.assertEqual(len(self.bb.calls), 1)

    def test_pass_with_failed_or_missing_required_check_pauses(self):
        run = self.runner.start(self.config)
        self.bb.check_status = "FAIL"
        result = self.runner.resume(run)
        self.assertIn("Contradictory", result["run"]["error"])
        self.assertEqual(result["run"]["state"], "paused")
        missing = json.loads(self.bb.output("thr_1"))
        missing["verification"] = []
        self.bb.events.append({"seq": self.bb.events[-1]["seq"] + 1, "type": "message", "data": {}})
        self.bb.output_override = json.dumps(missing)
        self.assertIn("Missing required verification", self.runner.resume(run)["run"]["error"])
        self.assertEqual(len(self.bb.calls), 1)

    def test_interrupted_wait_restores_attempt_and_validates_once(self):
        run = self.runner.start(self.config)
        self.bb.thread_status = "active"
        self.bb.timeout = True
        initial = self.runner.resume(run)
        self.assertEqual(initial["run"]["error"], "Agent working")
        self.assertEqual(initial["stages"][0]["state"], "in_flight")
        self.bb.timeout = False
        resumed = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(resumed["run"]["current_stage"], "two")
        self.assertEqual(initial["stages"][0]["attempt_id"], resumed["stages"][0]["attempt_id"])
        self.assertEqual(len(self.bb.calls), 1)

    def test_interrupted_submit_reconciles_without_resending(self):
        run = self.runner.start(self.config)
        self.runner.resume(run)
        self.bb.interrupt_submit = True
        with self.assertRaises(KeyboardInterrupt):
            self.runner.resume(run)
        interrupted = self.runner.inspect(run)["stages"][1]
        self.assertEqual(interrupted["send_outcome"], "unknown")
        resumed = PipelineRunner(self.root / "state.db", self.bb).resume(run)
        self.assertEqual(resumed["run"]["state"], "completed")
        self.assertEqual(resumed["stages"][1]["attempt_id"], interrupted["attempt_id"])
        self.assertEqual(resumed["stages"][1]["send_outcome"], "reconciled")
        self.assertEqual(len(self.bb.calls), 2)

    def setup_review(self):
        config = json.loads(self.config.read_text())
        config["roles"]["reviewer"] = dict(config["roles"]["worker"])
        config["stages"] = [
            {"id": "implementation", "role": "worker", "prompt": "Implement"},
            {"id": "review", "role": "reviewer", "kind": "review", "prompt": "Review",
             "on": {"PASS": "report", "FAIL": "redo"}},
            {"id": "redo", "role": "worker", "kind": "redo", "prompt": "Redo: {{previous_output}}"},
            {"id": "again", "role": "reviewer", "kind": "re-review", "prompt": "Review again",
             "on": {"PASS": "report", "FAIL": "redo"}},
            {"id": "report", "role": "worker", "kind": "final-report", "prompt": "Report"},
        ]
        self.config.write_text(json.dumps(config))
        run = self.runner.start(self.config)
        self.runner.resume(run)
        return run

    def test_review_redo_rereview_and_report(self):
        run = self.setup_review()
        self.bb.result_status = "FAIL"
        self.assertEqual(self.runner.resume(run)["run"]["current_stage"], "redo")
        self.bb.result_status = "PASS"
        self.bb.commit = "b" * 40
        self.assertEqual(self.runner.resume(run)["run"]["current_stage"], "again")
        self.bb.commit = COMMIT
        self.assertIn("implementation commit", self.runner.resume(run)["run"]["error"])
        self.bb.commit = "b" * 40
        self.bb.events.append({"seq": self.bb.events[-1]["seq"] + 1, "type": "message", "data": {}})
        self.assertEqual(self.runner.resume(run)["run"]["current_stage"], "report")
        self.assertEqual(self.runner.resume(run)["run"]["state"], "completed")

    def test_rework_budget_persists_and_exhaustion_pauses(self):
        run = self.setup_review()
        self.bb.result_status = "FAIL"
        self.runner.resume(run)
        for cycle in (1, 2):
            restarted = PipelineRunner(self.root / "state.db", self.bb)
            self.bb.result_status = "PASS"
            self.assertEqual(restarted.resume(run)["run"]["current_stage"], "again")
            self.bb.result_status = "FAIL"
            result = restarted.resume(run)
            self.assertEqual(result["run"]["rework_cycles"], min(cycle + 1, 2))
        self.assertIn("limit exhausted", result["run"]["error"])
        self.assertEqual(result["run"]["current_stage"], "again")
        self.assertEqual(len(result["stage_history"]), 2)
        self.assertEqual(result["run"]["state"], "paused")
        self.runner.resume(run)
        self.assertEqual(len(self.bb.calls), 6)

    def test_human_statuses_pause(self):
        for status in ("BLOCKED", "NEEDS_DESIGN", "NEEDS_MANUAL_TEST"):
            with self.subTest(status=status):
                run = self.runner.start(self.config)
                self.bb.result_status = status
                snapshot = self.runner.resume(run)
                self.assertEqual(snapshot["run"]["state"], "paused")
                self.assertIn(status, snapshot["run"]["error"])

    def test_candidate_commit_is_checked_outside_bb(self):
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        verify_commit(str(Path.cwd()), head)
        with self.assertRaises(PipelineError):
            verify_commit(str(Path.cwd()), "0" * 40)
        self.commit_check.stop()
        try:
            run = self.runner.start(self.config)
            snapshot = self.runner.resume(run)
            self.assertEqual(snapshot["run"]["state"], "paused")
            self.assertIn("Candidate Git commit was not verified", snapshot["run"]["error"])
            self.assertEqual(snapshot["stages"][0]["state"], "in_flight")
            self.assertEqual(len(self.bb.calls), 1)
        finally:
            self.commit_check.start()

    def test_review_role_must_be_separate(self):
        config = json.loads(self.config.read_text())
        config["stages"].append({"id": "review", "kind": "review", "role": "worker", "prompt": "Review"})
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "separate roles"):
            load_config(self.config)


if __name__ == "__main__":
    unittest.main()
