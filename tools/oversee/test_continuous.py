"""Continuous-run regression tests. All BB operations use FakeBB."""

import json
import unittest
from unittest.mock import patch

from tools.oversee.continuous import run_continuously
from tools.oversee.pipeline import PipelineRunner
from tools.oversee.test_pipeline import PipelineTests


class ContinuousTests(unittest.TestCase):
    setUp = PipelineTests.setUp
    tearDown = PipelineTests.tearDown
    def test_runs_both_stages_and_prints_concise_progress(self):
        run = self.runner.start(self.config)
        lines = []
        result = run_continuously(self.runner, run, sleep=lambda _: None, report=lines.append)
        self.assertEqual(result["run"]["state"], "completed")
        self.assertEqual([kind for kind, _ in self.bb.calls], ["spawn", "submit"])
        self.assertTrue(any("[two]: pending" in line for line in lines))
        self.assertEqual(lines[-1], f"{run}: completed")
        self.assertFalse(any("prompt_text" in line or "config" in line for line in lines))

    def test_timeout_polls_then_reuses_in_flight_attempt_after_restart(self):
        run = self.runner.start(self.config)
        self.bb.thread_status = "active"
        self.bb.timeout = True
        def interrupt(_):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            run_continuously(self.runner, run, poll_seconds=0.25, wait_seconds=0.5,
                             sleep=interrupt, report=lambda _: None)
        checkpoint = self.runner.inspect(run)["stages"][0]
        self.assertEqual(checkpoint["state"], "in_flight")
        self.assertEqual(len(self.bb.calls), 1)
        self.bb.timeout = False
        delays = []
        result = run_continuously(PipelineRunner(self.root / "state.db", self.bb), run,
                                  poll_seconds=0.25, wait_seconds=0.5,
                                  sleep=delays.append, report=lambda _: None)
        self.assertEqual(result["run"]["state"], "completed")
        self.assertEqual(result["stages"][0]["attempt_id"], checkpoint["attempt_id"])
        self.assertEqual([kind for kind, _ in self.bb.calls], ["spawn", "submit"])
        self.assertEqual(delays, [0.25])

    def test_uncertain_spawn_stops_and_restart_does_not_resend(self):
        run = self.runner.start(self.config)
        self.bb.fail_spawn = True
        result = run_continuously(self.runner, run, report=lambda _: None)
        self.assertEqual(result["run"]["state"], "blocked")
        self.bb.fail_spawn = False
        again = run_continuously(PipelineRunner(self.root / "state.db", self.bb), run,
                                 report=lambda _: None)
        self.assertEqual(again["run"]["state"], "blocked")
        self.assertEqual(len(self.bb.calls), 1)

    def test_interrupted_existing_submission_reconciles_without_resend(self):
        run = self.runner.start(self.config)
        self.bb.interrupt_submit = True
        with self.assertRaises(KeyboardInterrupt):
            run_continuously(self.runner, run, report=lambda _: None)
        checkpoint = self.runner.inspect(run)["stages"][1]
        self.assertEqual(checkpoint["state"], "submitting")
        self.bb.interrupt_submit = False
        result = run_continuously(PipelineRunner(self.root / "state.db", self.bb), run,
                                  report=lambda _: None)
        self.assertEqual(result["run"]["state"], "completed")
        self.assertEqual(result["stages"][1]["send_outcome"], "reconciled")
        self.assertEqual(len(self.bb.calls), 2)

    def test_queued_send_polls_existing_thread(self):
        run = self.runner.start(self.config)
        self.runner.resume(run)
        original_submit = self.bb.submit
        self.bb.submit = lambda *a, **kw: {**original_submit(*a, **kw), "delivery": "queued"}
        queued = [True]
        self.bb.queue = lambda _: [{"id": "q1"}] if queued[0] else []
        delays = []
        def release(seconds):
            delays.append(seconds)
            queued[0] = False
        result = run_continuously(self.runner, run, poll_seconds=0.2, sleep=release,
                                  report=lambda _: None)
        self.assertEqual(result["run"]["state"], "completed")
        self.assertEqual(delays, [0.2])
        self.assertEqual([kind for kind, _ in self.bb.calls], ["spawn", "submit"])

    def test_cli_run_uses_poll_options_and_returns_status(self):
        from tools.oversee.__main__ import main
        with patch("sys.argv", ["oversee", "--db", "unused.db", "run", "run-1",
                                "--poll-seconds", "0.2", "--wait-seconds", "0.5"]), \
             patch("tools.oversee.__main__.PipelineRunner") as runner_type, \
             patch("tools.oversee.__main__.run_continuously") as continuous:
            continuous.return_value = {"run": {"state": "completed"}}
            self.assertEqual(main(), 0)
            continuous.assert_called_once_with(runner_type.return_value, "run-1",
                                               poll_seconds=0.2, wait_seconds=0.5)

    def test_human_statuses_and_invalid_output_stop(self):
        for status in ("BLOCKED", "NEEDS_DESIGN", "NEEDS_MANUAL_TEST"):
            with self.subTest(status=status):
                run = self.runner.start(self.config)
                self.bb.result_status = status
                result = run_continuously(self.runner, run, report=lambda _: None)
                self.assertEqual(result["run"]["state"], "paused")
                self.assertIn(status, result["run"]["error"])
                self.assertEqual(result["run"]["current_stage"], "one")
        self.bb.result_status = "PASS"
        self.bb.output_override = "malformed"
        run = self.runner.start(self.config)
        result = run_continuously(self.runner, run, report=lambda _: None)
        self.assertEqual(result["run"]["state"], "paused")
        self.assertEqual(result["stages"][0]["state"], "in_flight")

    def test_cancellation_during_poll_stops_before_another_bb_call(self):
        run = self.runner.start(self.config)
        self.bb.thread_status = "active"
        self.bb.timeout = True
        def cancel(_):
            self.runner.cancel(run)
        result = run_continuously(self.runner, run, sleep=cancel, report=lambda _: None)
        self.assertEqual(result["run"]["state"], "cancelled")
        self.assertEqual(len(self.bb.calls), 1)

    def test_operator_pause_and_rework_exhaustion_stop(self):
        run = self.runner.start(self.config)
        self.runner.pause(run)
        self.assertEqual(run_continuously(self.runner, run, report=lambda _: None)["run"]["error"],
                         "Paused by operator")
        self.assertEqual(self.bb.calls, [])

        config = json.loads(self.config.read_text())
        config["roles"]["reviewer"] = dict(config["roles"]["worker"])
        config["stages"] = [
            {"id": "implementation", "role": "worker", "prompt": "Implement"},
            {"id": "review", "role": "reviewer", "kind": "review", "prompt": "Review",
             "on": {"PASS": "report", "FAIL": "redo"}},
            {"id": "redo", "role": "worker", "kind": "redo", "prompt": "Redo",
             "next": "again"},
            {"id": "again", "role": "reviewer", "kind": "re-review", "prompt": "Review",
             "on": {"PASS": "report", "FAIL": "redo"}},
            {"id": "report", "role": "worker", "kind": "final-report", "prompt": "Report"},
        ]
        self.config.write_text(json.dumps(config))
        run = self.runner.start(self.config)
        def after_stage(line):
            if "[review]: pending" in line or "[again]: pending" in line:
                self.bb.result_status = "FAIL"
            elif "[redo]: pending" in line:
                self.bb.result_status = "PASS"
        result = run_continuously(self.runner, run, report=after_stage)
        self.assertEqual(result["run"]["state"], "paused")
        self.assertIn("limit exhausted", result["run"]["error"])
        self.assertEqual(result["run"]["rework_cycles"], 2)
        self.assertEqual(len(self.bb.calls), 6)

    def test_complete_review_rework_rereview_report_lifecycle(self):
        config = json.loads(self.config.read_text())
        config["roles"]["reviewer"] = dict(config["roles"]["worker"])
        config["stages"] = [
            {"id": "task", "role": "worker", "prompt": "Implement", "next": "review"},
            {"id": "review", "kind": "review", "role": "reviewer", "prompt": "Review {{previous_output}}",
             "on": {"PASS": "final", "FAIL": "redo"}},
            {"id": "redo", "kind": "redo", "role": "worker", "prompt": "Fix {{previous_output}}",
             "next": "re_review"},
            {"id": "re_review", "kind": "re-review", "role": "reviewer", "prompt": "Review fix",
             "on": {"PASS": "final", "FAIL": "redo"}},
            {"id": "final", "kind": "final-report", "role": "worker", "prompt": "Report {{previous_output}}"},
        ]
        self.config.write_text(json.dumps(config))
        run = self.runner.start(self.config)
        def set_mock_result(line):
            if "[review]: pending" in line:
                self.bb.result_status = "FAIL"
            elif "[redo]: pending" in line:
                self.bb.result_status = "PASS"
                self.bb.commit = "b" * 40
            elif "[re_review]: pending" in line:
                self.bb.result_status = "PASS"
            elif "[final]: pending" in line:
                self.bb.result_status = "PASS"
        result = run_continuously(self.runner, run, report=set_mock_result)
        self.assertEqual(result["run"]["state"], "completed")
        self.assertEqual(result["run"]["rework_cycles"], 1)
        self.assertEqual([s["state"] for s in result["stages"]], ["completed", "rejected", "completed", "completed", "completed"])
        self.assertEqual([kind for kind, _ in self.bb.calls], ["spawn", "spawn", "submit", "submit", "submit"])
        threads = {s["stage_id"]: s["thread_id"] for s in result["stages"]}
        self.assertEqual(threads["task"], threads["redo"])
        self.assertEqual(threads["review"], threads["re_review"])
        self.assertNotEqual(threads["task"], threads["review"])
        self.assertEqual(result["run"]["candidate_commit"], "b" * 40)


if __name__ == "__main__":
    unittest.main()
