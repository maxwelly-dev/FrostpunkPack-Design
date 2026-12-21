import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.oversee import BBCLI, BBCLIError, BBProtocolError, BBTimeout, ProviderUnavailable


class FakeRunner:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        code, stdout, stderr = reply
        return subprocess.CompletedProcess(args, code, stdout, stderr)


def ok(value):
    return (0, json.dumps(value), "")


PROVIDERS = [{"id": "codex", "available": True}]
MODELS = [{"id": "model-a", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}]


class BBCLITests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"BB_CLI": ""}))

    def test_bb_cli_path_is_used_directly_for_each_command(self):
        executable = r"C:\BB Install\bin\bb.cmd"
        fake = FakeRunner([(0, "0.49.0\n", ""), ok(PROVIDERS), ok(MODELS)])
        with patch.dict(os.environ, {"BB_CLI": executable}):
            cli = BBCLI(runner=fake)
            self.assertEqual(cli.version(), "0.49.0")
            cli.validate_selection("codex", "model-a", "high")
        self.assertEqual([args for args, _ in fake.calls], [
            [executable, "--version"],
            [executable, "provider", "list", "--json"],
            [executable, "provider", "models", "codex", "--json"],
        ])

    def test_version_discovery_and_selection(self):
        fake = FakeRunner([(0, "0.49.0\n", ""), ok(PROVIDERS), ok(MODELS)])
        cli = BBCLI(runner=fake)
        self.assertEqual(cli.version(), "0.49.0")
        cli.validate_selection("codex", "model-a", "high")
        self.assertEqual(fake.calls[0][0], ["bb", "--version"])

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_extensionless_node_entrypoint_uses_node_on_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            entrypoint = Path(directory) / "bb"
            entrypoint.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            fake = FakeRunner([(0, "0.49.0\n", "")])
            with patch.dict(os.environ, {"BB_CLI": str(entrypoint)}):
                self.assertEqual(BBCLI(runner=fake).version(), "0.49.0")
            self.assertEqual(fake.calls[0][0], ["node", str(entrypoint), "--version"])

    def test_unavailable_provider_and_invalid_model_reasoning(self):
        with self.assertRaises(ProviderUnavailable):
            BBCLI(runner=FakeRunner([ok([{"id": "codex", "available": False}])])).validate_selection("codex", "model-a")
        with self.assertRaises(ValueError):
            BBCLI(runner=FakeRunner([ok(PROVIDERS), ok(MODELS)])).validate_selection("codex", "missing")
        with self.assertRaises(ValueError):
            BBCLI(runner=FakeRunner([ok(PROVIDERS), ok(MODELS)])).validate_selection("codex", "model-a", "low")

    def test_spawn_uses_prompt_file_and_argument_array(self):
        with tempfile.TemporaryDirectory() as directory:
            prompt = Path(directory) / "prompt.txt"
            prompt.write_text("hello $() `literal`", encoding="utf-8")
            fake = FakeRunner([ok(PROVIDERS), ok(MODELS), ok({"id": "thr_1", "status": "active"})])
            result = BBCLI(runner=fake).spawn(project="proj_1", prompt_file=prompt, provider="codex", model="model-a", reasoning="high")
            self.assertEqual(result["id"], "thr_1")
            args = fake.calls[-1][0]
            self.assertEqual(args[0:3], ["bb", "thread", "spawn"])
            self.assertEqual(args[args.index("--prompt-file") + 1], str(prompt.resolve()))
            self.assertNotIn(prompt.read_text(), args)

    def test_submit_requires_idle_and_matching_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            prompt = Path(directory) / "prompt.txt"
            prompt.write_text("next")
            idle = {"thread": {"status": "idle", "providerId": "codex", "environmentId": "env_1"}}
            fake = FakeRunner([ok(idle), ok(PROVIDERS), ok(MODELS), ok({"threadId": "thr_1", "delivery": "sent"})])
            result = BBCLI(runner=fake).submit("thr_1", prompt_file=prompt, provider="codex", model="model-a")
            self.assertEqual(result["delivery"], "sent")
            self.assertIn("--mode", fake.calls[-1][0])
            with self.assertRaises(BBCLIError):
                BBCLI(runner=FakeRunner([ok({"thread": {"status": "active", "providerId": "codex"}})])).submit("thr_1", prompt_file=prompt, provider="codex", model="model-a")

    def test_status_wait_output_and_incremental_log(self):
        fake = FakeRunner([ok({"thread": {"id": "thr_1", "status": "active"}}),
                           ok({"threadId": "thr_1", "matched": True, "target": "idle"}),
                           ok({"output": "done"}), ok([{"seq": 12, "type": "message"}])])
        cli = BBCLI(runner=fake)
        self.assertEqual(cli.status("thr_1")["thread"]["status"], "active")
        self.assertTrue(cli.wait("thr_1", timeout_seconds=2)["matched"])
        self.assertEqual(cli.output("thr_1"), "done")
        self.assertEqual(cli.log("thr_1", after_seq=11)[0]["seq"], 12)
        self.assertEqual(fake.calls[-1][0][-2:], ["--after-seq", "11"])

    def test_errors_json_and_timeout(self):
        failure = (1, json.dumps({"ok": False, "error": {"code": "provider_unavailable", "message": "offline"}}), "diagnostic")
        with self.assertRaises(BBCLIError) as context:
            BBCLI(runner=FakeRunner([failure])).providers()
        self.assertEqual(context.exception.code, "provider_unavailable")
        with self.assertRaises(BBProtocolError):
            BBCLI(runner=FakeRunner([(0, "not-json", "")])).providers()
        with self.assertRaises(BBTimeout):
            BBCLI(runner=FakeRunner([(2, "", "timed out")])).wait("thr_1", timeout_seconds=1)
        with self.assertRaises(BBTimeout):
            BBCLI(runner=FakeRunner([subprocess.TimeoutExpired(["bb"], 1)])).providers()


if __name__ == "__main__":
    unittest.main()
