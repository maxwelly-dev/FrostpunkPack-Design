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
        self.assertEqual(fake.calls[0][0], [cli.executable, "--version"])

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_windows_path_discovery_prefers_exe_and_accepts_cmd(self):
        with patch("tools.oversee.bb_cli.shutil.which", side_effect=lambda name: {
            "bb.exe": r"C:\Tools\bb.exe", "bb.cmd": r"C:\Tools\bb.cmd"
        }.get(name)):
            self.assertEqual(BBCLI(runner=FakeRunner([])).executable, r"C:\Tools\bb.exe")
        with patch("tools.oversee.bb_cli.shutil.which", side_effect=lambda name: {
            "bb.cmd": r"C:\Tools\bb.cmd"
        }.get(name)):
            self.assertEqual(BBCLI(runner=FakeRunner([])).executable, r"C:\Tools\bb.cmd")
        with patch("tools.oversee.bb_cli.shutil.which", side_effect=lambda name: {
            "custom.cmd": r"C:\Tools\custom.cmd"
        }.get(name)):
            self.assertEqual(BBCLI(executable="custom", runner=FakeRunner([])).executable, r"C:\Tools\custom.cmd")

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_windows_standard_install_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as directory:
            bin_dir = Path(directory) / "bin"
            bin_dir.mkdir()
            shim = bin_dir / "bb.cmd"
            shim.write_text("@echo off\n", encoding="utf-8")
            home_shim = Path(directory) / ".bb" / "bin" / "bb.cmd"
            home_shim.parent.mkdir(parents=True)
            home_shim.write_text("@echo off\n", encoding="utf-8")
            custom = Path(directory) / "custom.exe"
            custom.write_bytes(b"")
            with patch.dict(os.environ, {"BB_DATA_DIR": directory, "BB_CLI": ""}), \
                    patch("tools.oversee.bb_cli.shutil.which", return_value=None):
                self.assertEqual(BBCLI(runner=FakeRunner([])).executable, str(shim))
                self.assertEqual(BBCLI(executable=str(custom), runner=FakeRunner([])).executable, str(custom))
                with patch.dict(os.environ, {"BB_CLI": str(custom)}):
                    self.assertEqual(BBCLI(runner=FakeRunner([])).executable, str(custom))
            with patch.dict(os.environ, {"BB_DATA_DIR": "", "BB_CLI": ""}), \
                    patch("tools.oversee.bb_cli.shutil.which", return_value=None), \
                    patch("tools.oversee.bb_cli.Path.home", return_value=Path(directory)):
                self.assertEqual(BBCLI(runner=FakeRunner([])).executable, str(home_shim))
            with patch.dict(os.environ, {"BB_DATA_DIR": str(Path(directory) / "missing"), "BB_CLI": ""}), \
                    patch("tools.oversee.bb_cli.shutil.which", return_value=None), \
                    patch("tools.oversee.bb_cli.Path.home", return_value=Path(directory)):
                self.assertEqual(BBCLI(runner=FakeRunner([])).executable, str(home_shim))

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_cmd_rejects_shell_controls_before_dispatch(self):
        fake = FakeRunner([])
        cli = BBCLI(executable=r"C:\Tools\bb.cmd", runner=fake)
        with self.assertRaises(ValueError):
            cli._run(["provider", "models", "codex&whoami"])
        with self.assertRaises(ValueError):
            cli._run(["thread", "spawn", "--project", "%COMSPEC%"])
        self.assertEqual(fake.calls, [])

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_exe_keeps_argument_boundaries(self):
        fake = FakeRunner([ok([])])
        cli = BBCLI(executable=r"C:\Tools\bb.exe", runner=fake)
        cli.models("codex & literal")
        self.assertEqual(fake.calls[0][0], [r"C:\Tools\bb.exe", "provider", "models", "codex & literal", "--json"])
        self.assertNotIn("shell", fake.calls[0][1])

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
            prompt.write_text('Agent prompt: & | < > ^ % ! () " $() `literal`', encoding="utf-8")
            fake = FakeRunner([ok(PROVIDERS), ok(MODELS), ok({"id": "thr_1", "status": "active"})])
            result = BBCLI(executable=r"C:\Tools\bb.cmd", runner=fake).spawn(
                project="proj_1", prompt_file=prompt, provider="codex", model="model-a", reasoning="high")
            self.assertEqual(result["id"], "thr_1")
            args = fake.calls[-1][0]
            self.assertEqual(args[0], r"C:\Tools\bb.cmd")
            self.assertEqual(args[1:3], ["thread", "spawn"])
            self.assertEqual(args[args.index("--prompt-file") + 1], str(prompt.resolve()))
            self.assertNotIn(prompt.read_text(), args)
            self.assertNotIn("shell", fake.calls[-1][1])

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
