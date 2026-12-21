"""Small adapter for the documented BB 0.49.0 command-line interface.

This module does not manage a pipeline or decide whether a task succeeded.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Sequence


class BBCLIError(RuntimeError):
    def __init__(self, message: str, *, returncode: int | None = None, code: str | None = None):
        super().__init__(message)
        self.returncode = returncode
        self.code = code


class BBTimeout(BBCLIError):
    pass


class BBProtocolError(BBCLIError):
    pass


class ProviderUnavailable(BBCLIError):
    pass


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _resolve_executable(override: str | None) -> str:
    configured = override or os.environ.get("BB_CLI")
    if configured:
        path = Path(configured)
        if path.is_file():
            return configured
        if os.name == "nt" and not path.suffix:
            for suffix in (".exe", ".cmd"):
                candidate = configured + suffix
                if Path(candidate).is_file():
                    return candidate
                found = shutil.which(candidate)
                if found:
                    return found
        return shutil.which(configured) or configured

    if os.name == "nt":
        for name in ("bb.exe", "bb.cmd"):
            found = shutil.which(name)
            if found:
                return found
        data_dirs = [Path(os.environ["BB_DATA_DIR"])] if os.environ.get("BB_DATA_DIR") else []
        data_dirs.append(Path.home() / ".bb")
        for data_dir in data_dirs:
            for name in ("bb.exe", "bb.cmd"):
                candidate = data_dir / "bin" / name
                if candidate.is_file():
                    return str(candidate)
    return shutil.which("bb") or "bb"


class BBCLI:
    def __init__(self, executable: str | None = None, *, runner: Runner = subprocess.run, command_timeout: float = 30):
        if command_timeout <= 0:
            raise ValueError("command_timeout must be positive")
        self.executable = _resolve_executable(executable)
        self.command_prefix = [self.executable]
        path = Path(self.executable)
        if os.name == "nt" and path.is_file() and not path.suffix:
            # BB_CLI may point to its extensionless Node entrypoint. Windows
            # CreateProcess cannot execute its shebang, while the bb.cmd shim can.
            with path.open("rb") as entrypoint:
                if entrypoint.readline().strip() == b"#!/usr/bin/env node":
                    self.command_prefix = ["node", self.executable]
        self.runner = runner
        self.command_timeout = command_timeout

    def _run(self, args: Sequence[str], *, timeout: float | None = None, json_output: bool = True) -> Any:
        if os.name == "nt" and Path(self.executable).suffix.lower() == ".cmd":
            # Windows may route batch files through cmd.exe even with shell=False.
            # Keep control characters out of that command line; prompts use files.
            if any(re.search(r'[&|<>^%!()"\r\n]', arg) for arg in args):
                raise ValueError("BB .cmd arguments contain shell control characters")
        command = [*self.command_prefix, *args]
        try:
            result = self.runner(command, capture_output=True, text=True, encoding="utf-8",
                                 timeout=timeout or self.command_timeout)
        except subprocess.TimeoutExpired as exc:
            raise BBTimeout(f"BB command timed out: {' '.join(args[:3])}") from exc
        except OSError as exc:
            raise BBCLIError(f"BB executable unavailable ({self.executable}): {exc}") from exc
        payload = None
        if json_output:
            try:
                payload = json.loads(result.stdout)
            except (ValueError, TypeError) as exc:
                if result.returncode == 0:
                    raise BBProtocolError("BB returned malformed JSON") from exc
        if result.returncode != 0:
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = error.get("code") if isinstance(error, dict) else None
            message = error.get("message") if isinstance(error, dict) else None
            raise BBCLIError(message or result.stderr.strip() or "BB command failed", returncode=result.returncode, code=code)
        if not json_output:
            return result.stdout.strip()
        if isinstance(payload, dict) and payload.get("ok") is False:
            error = payload.get("error", {})
            raise BBCLIError(error.get("message", "BB command failed"), code=error.get("code"))
        return payload

    @staticmethod
    def _object(value: Any, context: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise BBProtocolError(f"Expected BB object for {context}")
        return value

    @staticmethod
    def _list(value: Any, context: str) -> list[Any]:
        if not isinstance(value, list):
            raise BBProtocolError(f"Expected BB list for {context}")
        return value

    def version(self) -> str:
        value = self._run(["--version"], json_output=False)
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", value):
            raise BBProtocolError("Unexpected BB version output")
        return value

    def providers(self) -> list[dict[str, Any]]:
        rows = self._list(self._run(["provider", "list", "--json"]), "providers")
        return [self._object(row, "provider") for row in rows]

    def models(self, provider: str, *, environment: str | None = None) -> list[dict[str, Any]]:
        args = ["provider", "models", provider]
        if environment:
            args += ["--environment", environment]
        rows = self._list(self._run([*args, "--json"]), "models")
        return [self._object(row, "model") for row in rows]

    def validate_selection(self, provider: str, model: str, reasoning: str | None = None, *, environment: str | None = None) -> None:
        match = next((p for p in self.providers() if p.get("id") == provider), None)
        if match is None or match.get("available") is not True:
            raise ProviderUnavailable(f"Provider unavailable: {provider}")
        entry = next((m for m in self.models(provider, environment=environment) if m.get("id") == model or m.get("model") == model), None)
        if entry is None:
            raise ValueError(f"Model not in live catalog: {provider}/{model}")
        if reasoning is not None:
            efforts = entry.get("supportedReasoningEfforts")
            if not isinstance(efforts, list) or reasoning not in [e.get("reasoningEffort") for e in efforts if isinstance(e, dict)]:
                raise ValueError(f"Reasoning level not in live catalog: {provider}/{model}/{reasoning}")

    @staticmethod
    def _prompt_file(path: str | Path) -> str:
        file = Path(path).resolve(strict=True)
        if not file.is_file():
            raise ValueError(f"Prompt path is not a file: {file}")
        return str(file)

    def spawn(self, *, project: str, prompt_file: str | Path, provider: str, model: str,
              reasoning: str | None = None, environment: str | None = None) -> dict[str, Any]:
        self.validate_selection(provider, model, reasoning, environment=environment)
        args = ["thread", "spawn", "--project", project, "--prompt-file", self._prompt_file(prompt_file),
                "--provider", provider, "--model", model]
        if reasoning:
            args += ["--reasoning-level", reasoning]
        if environment:
            args += ["--environment", environment]
        row = self._object(self._run([*args, "--json"]), "spawn")
        if not isinstance(row.get("id"), str):
            raise BBProtocolError("Spawn response lacks thread ID")
        return row

    def submit(self, thread_id: str, *, prompt_file: str | Path, provider: str, model: str,
               reasoning: str | None = None, environment: str | None = None) -> dict[str, Any]:
        status = self.status(thread_id)
        thread = self._object(status.get("thread"), "thread")
        if thread.get("status") != "idle":
            raise BBCLIError(f"Thread is not idle: {thread.get('status')}")
        if thread.get("providerId") != provider:
            raise ValueError("Provider does not match existing thread")
        self.validate_selection(provider, model, reasoning, environment=environment or thread.get("environmentId"))
        args = ["thread", "tell", thread_id, "--message-file", self._prompt_file(prompt_file),
                "--mode", "auto", "--model", model]
        if reasoning:
            args += ["--reasoning-level", reasoning]
        return self._object(self._run([*args, "--json"]), "tell")

    def status(self, thread_id: str) -> dict[str, Any]:
        row = self._object(self._run(["thread", "show", thread_id, "--json"]), "status")
        self._object(row.get("thread"), "thread")
        return row

    def interactions(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self._list(self._run(["thread", "interactions", "list", thread_id, "--json"]), "interactions")
        return [self._object(row, "interaction") for row in rows]

    def queue(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self._list(self._run(["thread", "queue", "list", thread_id, "--json"]), "queue")
        return [self._object(row, "queued message") for row in rows]

    def wait(self, thread_id: str, *, timeout_seconds: float) -> dict[str, Any]:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        try:
            return self._object(self._run(["thread", "wait", thread_id, "--status", "idle", "--timeout",
                                           f"{timeout_seconds:g}s", "--json"], timeout=timeout_seconds + 10), "wait")
        except BBCLIError as exc:
            if exc.returncode == 2:
                raise BBTimeout(str(exc), returncode=2, code=exc.code) from exc
            raise

    def output(self, thread_id: str) -> str:
        row = self._object(self._run(["thread", "output", thread_id, "--json"]), "output")
        value = row.get("output")
        if not isinstance(value, str):
            raise BBProtocolError("Output response lacks text")
        return value

    def log(self, thread_id: str, *, after_seq: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if after_seq is not None and after_seq < 0:
            raise ValueError("after_seq must be nonnegative")
        if limit <= 0:
            raise ValueError("limit must be positive")
        args = ["thread", "log", thread_id, "--json", "--limit", str(limit)]
        if after_seq is not None:
            args += ["--after-seq", str(after_seq)]
        rows = self._list(self._run(args), "log")
        return [self._object(row, "event") for row in rows]
