"""Resolve one logical task identity before an executable snapshot is stored."""

import re

ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+", re.I)
DECLARATION = re.compile(r"^\s*Task:\s*([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)(?:\s*[-–—:]\s*(.*))?$", re.I | re.M)
PLACEHOLDER = re.compile(r"^(?:[A-Z][A-Z0-9]*-XXX|QUICK-001)$", re.I)
EXECUTABLE_ID = re.compile(r'(?im)(^\s*Task:\s*|["\']task_id["\']\s*:\s*["\']|\btask_id\s*=\s*)([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)')


def valid_task_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def is_placeholder(value):
    return isinstance(value, str) and PLACEHOLDER.fullmatch(value) is not None


def unresolved_placeholders(text):
    return [match.group(2) for match in EXECUTABLE_ID.finditer(text) if is_placeholder(match.group(2))]


def declared_task(prompt):
    matches = [(m.group(1).upper(), (m.group(2) or "").strip()) for m in DECLARATION.finditer(prompt)
               if not is_placeholder(m.group(1))]
    unique = {item[0] for item in matches}
    if len(unique) > 1:
        raise ValueError(f"Ambiguous primary Task declarations: {', '.join(sorted(unique))}")
    return matches[0] if matches else (None, None)


def primary_prompt(config):
    stages = config.get("stages", [])
    return stages[0].get("prompt", "") if stages and isinstance(stages[0], dict) else ""


def resolve(config, *, generated=None, manual=False, override=False, prior_generated=None):
    """Return a new executable config; never mutate a saved preset."""
    import copy
    result = copy.deepcopy(config)
    declared, title = declared_task(primary_prompt(result))
    entered = result.get("task_id")
    if manual:
        if not valid_task_id(entered) or is_placeholder(entered):
            raise ValueError("Manual task ID must be a resolved hyphenated ID")
        if declared and entered.upper() != declared and not override:
            raise ValueError(f"Manual task ID {entered} conflicts with primary Task declaration {declared}; set override=true to confirm")
        task_id = entered.upper()
    else:
        if declared and valid_task_id(entered) and not is_placeholder(entered) and entered.upper() != declared and entered != prior_generated and not override:
            raise ValueError(f"Entered task ID {entered} conflicts with primary Task declaration {declared}; switch to manual mode or update the ID")
        task_id = declared or generated
        if task_id is None:
            raise ValueError("No primary Task declaration; generated task ID required")
    if not valid_task_id(task_id) or is_placeholder(task_id):
        raise ValueError("Resolved task ID is invalid or a preset placeholder")
    result["task_id"] = task_id
    if title and not result.get("title"):
        result["title"] = title
    for stage in result.get("stages", []):
        if isinstance(stage, dict) and isinstance(stage.get("prompt"), str):
            prompt = stage["prompt"]
            prompt = prompt.replace("{{task_id}}", task_id)
            prompt = EXECUTABLE_ID.sub(lambda match: match.group(1) + task_id
                                       if is_placeholder(match.group(2)) or
                                       (manual and override and match.group(2).upper() == declared)
                                       else match.group(0), prompt)
            stage["prompt"] = prompt
    return result
