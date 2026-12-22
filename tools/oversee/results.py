"""Parse the result protocol and choose a transition without model calls."""

import json
import re
from typing import Any


STATUSES = ("PASS", "FAIL", "BLOCKED", "NEEDS_DESIGN", "NEEDS_MANUAL_TEST")
CHECK_STATUSES = ("PASS", "FAIL", "NOT_RUN")
MAX_REWORK = 2
REVIEW_KINDS = ("review", "re-review")
STAGE_KINDS = ("task", *REVIEW_KINDS, "redo", "final-report")


class ResultError(ValueError):
    def __init__(self, message: str, *, kind: str = "format"):
        super().__init__(message)
        self.kind = kind


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ResultError(f"Malformed result: duplicate field {key}")
        fields[key] = value
    return fields


def result_prompt(prompt: str, identity: dict, required_checks: list[str], commit: str | None) -> str:
    example = dict(identity, status="PASS", evidence_refs=["path or URL"],
                   implementation_commit=commit or "<full Git commit ID, or null when unavailable for a non-PASS result>",
                   verification=[{"name": name, "status": "PASS"} for name in required_checks])
    return (
        prompt + "\n\nReturn exactly one JSON object as your final response, without Markdown. "
        "Copy the task_id, run_id, stage_id, and attempt_id exactly. "
        f"Result status must be one of {', '.join(STATUSES)}. "
        f"Verification status must be one of {', '.join(CHECK_STATUSES)}. "
        "Use real evidence references and verification outcomes. "
        "A PASS requires a full implementation commit ID, evidence, and passing checks.\n"
        + json.dumps(example, ensure_ascii=False)
    )


def validate_result(output: str, identity: dict, stage: dict, candidate: str | None) -> dict[str, Any]:
    if not output.strip():
        raise ResultError("Missing structured result")
    try:
        result = json.loads(output, object_pairs_hook=_unique_fields)
    except json.JSONDecodeError as exc:
        raise ResultError("Malformed result: expected one JSON object") from exc
    if not isinstance(result, dict):
        raise ResultError("Malformed result: expected a JSON object")
    for key, expected in identity.items():
        if key not in result:
            raise ResultError(f"Malformed result: missing {key}")
        if result[key] != expected:
            raise ResultError(f"Stale result: {key} does not match the current attempt", kind="identity")
    expected_fields = set(identity) | {"status", "evidence_refs", "implementation_commit", "verification"}
    extra = set(result) - expected_fields
    if extra:
        raise ResultError(f"Malformed result: unsupported fields: {', '.join(sorted(extra))}")

    status = result.get("status")
    refs = result.get("evidence_refs")
    checks = result.get("verification")
    if status not in STATUSES or not isinstance(refs, list) or not isinstance(checks, list):
        raise ResultError("Malformed result: invalid status, evidence_refs, or verification")
    if any(not isinstance(ref, str) or not ref.strip() for ref in refs):
        raise ResultError("Malformed result: evidence references must be nonempty strings")
    if "implementation_commit" not in result:
        raise ResultError("Malformed result: missing implementation_commit")
    commit = result["implementation_commit"]
    if commit is not None and (not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit)):
        raise ResultError("Malformed result: expected a full Git commit ID or null")

    by_name = {}
    for check in checks:
        if not isinstance(check, dict):
            raise ResultError("Malformed result: verification entry must be an object")
        extra = set(check) - {"name", "status"}
        if extra:
            raise ResultError(f"Malformed result: unsupported verification fields: {', '.join(sorted(extra))}")
        name, check_status = check.get("name"), check.get("status")
        if not isinstance(name, str) or not name.strip() or check_status not in CHECK_STATUSES:
            raise ResultError("Malformed result: invalid verification name or status")
        if name in by_name:
            raise ResultError(f"Contradictory result: duplicate verification {name}", kind="substantive")
        by_name[name] = check_status
    if status == "PASS" and any(by_name.get(name) in ("FAIL", "NOT_RUN") for name in stage.get("required_checks", ())):
        raise ResultError("Contradictory result: PASS includes a failed or unrun required check", kind="substantive")
    missing = set(stage.get("required_checks", ())) - by_name.keys()
    if missing:
        raise ResultError(f"Missing required verification: {', '.join(sorted(missing))}")
    unexpected = by_name.keys() - set(stage.get("required_checks", ()))
    if unexpected:
        raise ResultError(f"Unexpected verification: {', '.join(sorted(unexpected))}")
    if status == "PASS" and (not commit or not refs or any(s != "PASS" for s in by_name.values())):
        raise ResultError("Contradictory result: PASS requires a commit, evidence, and passing verification", kind="substantive")
    if status == "FAIL" and not refs:
        raise ResultError("Malformed result: FAIL requires evidence")
    kind = stage.get("kind", "task")
    if candidate and kind in (*REVIEW_KINDS, "final-report"):
        if (commit is not None or status in ("PASS", "FAIL")) and commit != candidate:
            raise ResultError("Stale result: implementation commit does not match the candidate", kind="identity")
    return result
