"""Local Flask control surface for the durable Oversee runner."""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .continuous import run_continuously
from .pipeline import PipelineRunner, load_config, recovery_options
from .task_queue import QueueConflict, TaskQueue
from .task_identity import declared_task, primary_prompt, resolve


def create_app(database: str | Path, *, runner: PipelineRunner | None = None) -> Flask:
    app = Flask(__name__, template_folder="web_templates", static_folder="web_static")
    app.config["JSON_SORT_KEYS"] = False
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    db_path = str(Path(database).resolve())
    owned_runner = runner is None
    runner = runner or PipelineRunner(db_path)
    queue = TaskQueue(runner)
    token = secrets.token_urlsafe(32)
    workers: dict[str, threading.Thread] = {}
    workers_lock = threading.Lock()
    app.extensions["oversee_workers"] = workers

    @contextmanager
    def database_connection():
        db = sqlite3.connect(db_path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    with database_connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS templates (name TEXT PRIMARY KEY, config TEXT NOT NULL)")

    @app.before_request
    def local_only():
        if request.host.split(":")[0].lower() not in {"localhost", "127.0.0.1", "[::1]"}:
            abort(403)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if not hmac.compare_digest(request.headers.get("X-Oversee-Token", ""), token):
                abort(403)
            origin = request.headers.get("Origin")
            if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                abort(403)

    @app.errorhandler(HTTPException)
    def client_error(error):
        return jsonify(error=error.description), error.code

    @app.errorhandler(Exception)
    def server_error(error):
        app.logger.exception("API request failed: %s", request.path, exc_info=error)
        return jsonify(error=f"{type(error).__name__}: {error}"), 500

    @app.get("/")
    def index():
        response = app.make_response(render_template("index.html", token=token))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'"
        return response

    @app.get("/api/catalog")
    def catalog():
        return jsonify(providers=runner.bb.providers())

    @app.get("/api/models/<provider>")
    def models(provider):
        environment = (request.args.get("environment") or "").strip() or None
        return jsonify(models=runner.bb.models(provider.strip(), environment=environment))

    def checked_config(value, *, preset=False):
        if not isinstance(value, dict):
            abort(400, "Configuration must be a JSON object")
        value = json.loads(json.dumps(value))
        mode = value.pop("task_id_mode", "manual")
        prefix = value.pop("task_id_prefix", "TASK")
        override = value.pop("task_id_override", False)
        reserved = value.pop("reserved_task_id", None)
        value.pop("allow_rerun", None)
        if mode not in ("auto", "manual") or not isinstance(override, bool):
            abort(400, "Invalid task ID mode or override")
        if "title" in value and not isinstance(value["title"], str):
            abort(400, "Task title must be text")
        if isinstance(value.get("project"), str):
            value["project"] = value["project"].strip()
        if isinstance(value.get("repository"), str) and value["repository"].strip():
            value["repository"] = str(Path(value["repository"]).resolve())
        roles = value.get("roles")
        if isinstance(roles, dict):
            normalized = {}
            for name, role in roles.items():
                clean_name = name.strip()
                if not clean_name or clean_name in normalized:
                    abort(400, "Role identifiers must be unique and nonempty after trimming")
                if isinstance(role, dict):
                    for key in ("provider", "model", "environment"):
                        if isinstance(role.get(key), str):
                            role[key] = role[key].strip()
                normalized[clean_name] = role
            value["roles"] = normalized
        if isinstance(value.get("stages"), list):
            for stage in value["stages"]:
                if isinstance(stage, dict) and isinstance(stage.get("role"), str):
                    stage["role"] = stage["role"].strip()
        # Web inputs cannot resolve arbitrary server-side prompt_file paths.
        stages = value.get("stages")
        if not isinstance(stages, list) or any(not isinstance(s, dict) or "prompt_file" in s for s in stages):
            abort(400, "Each stage must contain an inline prompt")
        if not preset:
            try:
                declared, _ = declared_task(primary_prompt(value))
                generated = None
                if mode == "auto" and not declared:
                    generated = reserved if reserved else queue.allocate_task_id(prefix)
                value = resolve(value, generated=generated, manual=mode == "manual", override=override,
                                prior_generated=reserved)
            except ValueError as exc:
                abort(400, str(exc))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pipeline.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            try:
                return load_config(path, preset=preset)
            except (ValueError, KeyError, TypeError) as exc:
                abort(400, str(exc))

    @app.post("/api/validate")
    def validate():
        return jsonify(config=checked_config(request.get_json(silent=True)))

    @app.post("/api/task-identity")
    def task_identity():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400, "Expected a configuration object")
        try:
            declared, title = declared_task(primary_prompt(body))
            mode = body.get("task_id_mode", "auto")
            if mode == "manual":
                result = resolve(body, manual=True, override=body.get("task_id_override", False))
                return jsonify(task_id=result["task_id"], title=title, source="manual")
            if mode != "auto":
                abort(400, "Invalid task ID mode")
            generated = None if declared else body.get("reserved_task_id") or queue.allocate_task_id(body.get("task_id_prefix", "TASK"))
            result = resolve(body, generated=generated, prior_generated=body.get("reserved_task_id"))
            return jsonify(task_id=result["task_id"], title=title, source="declared" if declared else "generated")
        except ValueError as exc:
            abort(400, str(exc))

    @app.get("/api/templates")
    def templates():
        with database_connection() as db:
            return jsonify(templates=[dict(row) for row in db.execute("SELECT name, config FROM templates ORDER BY name")])

    @app.put("/api/templates/<name>")
    def save_template(name):
        if not name or len(name) > 80 or not all(c.isalnum() or c in " _-." for c in name):
            abort(400, "Template name must be 1–80 letters, digits, spaces, _, - or .")
        config = checked_config(request.get_json(silent=True), preset=True)
        with database_connection() as db:
            db.execute("INSERT OR REPLACE INTO templates VALUES (?,?)", (name, json.dumps(config)))
            db.commit()
        return jsonify(name=name)

    @app.delete("/api/templates/<name>")
    def delete_template(name):
        with database_connection() as db:
            deleted = db.execute("DELETE FROM templates WHERE name=?", (name,)).rowcount
        if not deleted:
            abort(404, "Unknown template")
        return jsonify(name=name)

    @app.get("/api/runs")
    def runs():
        with database_connection() as db:
            rows = db.execute("SELECT id, state, current_stage, error, created_at FROM runs ORDER BY created_at DESC, rowid DESC").fetchall()
            return jsonify(runs=[dict(row) for row in rows])

    @app.get("/api/queue")
    def list_queue():
        entries = queue.list()
        with database_connection() as db:
            progress = {row["id"]: dict(row) for row in db.execute("""
                SELECT runs.id, runs.current_stage,
                    COUNT(stages.stage_id) AS stage_count,
                    SUM(CASE WHEN stages.state='completed' THEN 1 ELSE 0 END) AS completed_count
                FROM runs LEFT JOIN stages ON stages.run_id=runs.id GROUP BY runs.id
            """)}
        for entry in entries:
            run = progress.get(entry["run_id"])
            entry["current_stage"] = run["current_stage"] if run else None
            entry["stage_count"] = run["stage_count"] if run else len(entry["config"]["stages"])
            entry["completed_count"] = run["completed_count"] if run else 0
        return jsonify(entries=entries)

    @app.post("/api/queue")
    def enqueue():
        body = request.get_json(silent=True)
        config = checked_config(body)
        if queue.duplicate(config) and not body.get("allow_rerun", False):
            abort(409, "Duplicate task submission; set allow_rerun=true for an intentional rerun")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pipeline.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            try:
                entry = queue.enqueue(path, allow_rerun=body.get("allow_rerun", False))
            except QueueConflict as exc:
                abort(409, str(exc))
        return jsonify(entry), 201

    @app.post("/api/queue/batch")
    def enqueue_batch():
        body = request.get_json(silent=True)
        if not isinstance(body, list) or not 1 <= len(body) <= 100:
            abort(400, "Expected an array of 1 to 100 task configurations")
        configs = [checked_config(item) for item in body]
        if any(queue.duplicate(config) and not item.get("allow_rerun", False) for item, config in zip(body, configs)):
            abort(409, "Duplicate task submission; set allow_rerun=true for an intentional rerun")
        try:
            return jsonify(entries=queue.enqueue_many(configs, allow_rerun=[item.get("allow_rerun", False) for item in body])), 201
        except QueueConflict as exc:
            abort(409, str(exc))

    @app.get("/api/queue/<entry_id>")
    def inspect_queue(entry_id):
        try:
            entry = queue.inspect(entry_id)
            return jsonify(**entry, execution=runner.inspect(entry["run_id"]) if entry["run_id"] else None)
        except KeyError:
            abort(404, "Unknown queue entry")

    @app.post("/api/queue/<entry_id>/<action>")
    def control_queue(entry_id, action):
        try:
            if action == "reorder":
                body = request.get_json(silent=True)
                if not isinstance(body, dict) or set(body) != {"before_id"} or (
                    body["before_id"] is not None and not isinstance(body["before_id"], str)
                ):
                    abort(400, "Expected before_id string or null")
                entry = queue.reorder(entry_id, body["before_id"])
            elif action in {"claim", "pause", "resume", "cancel"}:
                entry = getattr(queue, action)(entry_id)
            elif action == "fail":
                body = request.get_json(silent=True)
                if not isinstance(body, dict):
                    abort(400, "Expected a failure reason")
                entry = queue.fail(entry_id, body.get("reason"))
            else:
                abort(404, "Unknown queue action")
            return jsonify(entry)
        except KeyError:
            abort(404, "Unknown queue entry")
        except (QueueConflict, ValueError) as exc:
            abort(409, str(exc))

    @app.get("/api/runs/<run_id>")
    def inspect(run_id):
        try:
            return jsonify(runner.inspect(run_id))
        except KeyError:
            abort(404, "Unknown run")

    @app.post("/api/runs")
    def start():
        config = checked_config(request.get_json(silent=True))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pipeline.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            run_id = runner.start(path)
        return jsonify(run_id=run_id, state="paused"), 201

    def dispatch(run_id: str, *, resume: bool):
        if request.get_json(silent=True) != {"confirm": True}:
            abort(400, "Explicit live dispatch confirmation required")
        try:
            snapshot = runner.inspect(run_id)
        except KeyError:
            abort(404, "Unknown run")
        if snapshot["run"]["state"] in {"cancelled", "completed"}:
            abort(409, "Run is terminal")
        with database_connection() as db:
            queued = db.execute("SELECT state FROM task_queue WHERE run_id=?", (run_id,)).fetchone()
            if queued and (queued["state"] != "active" or
                           (snapshot["run"]["state"] == "paused" and
                            snapshot["run"]["error"] == "Paused by operator")):
                abort(409, "Queue entry is not active")
        with workers_lock:
            if run_id in workers and workers[run_id].is_alive():
                abort(409, "Worker already active")

            def work():
                try:
                    if resume and snapshot["run"]["error"]:
                        runner.resume(run_id, wait_seconds=2, allow_operator_resume=True)
                    settings = recovery_options(json.loads(snapshot["run"]["config"]))
                    run_continuously(runner, run_id, wait_seconds=min(settings["poll_seconds"], 30),
                                     poll_seconds=settings["poll_seconds"], report=lambda _: None)
                except Exception as exc:
                    try:
                        runner._set_state(run_id, "blocked", f"Worker error: {type(exc).__name__}: {exc}")
                    except Exception:
                        pass

            thread = threading.Thread(target=work, daemon=True, name=f"oversee-{run_id[:8]}")
            workers[run_id] = thread
            thread.start()
        return jsonify(run_id=run_id, worker="started"), 202

    @app.post("/api/runs/<run_id>/dispatch")
    def launch(run_id):
        return dispatch(run_id, resume=False)

    @app.post("/api/runs/<run_id>/resume")
    def resume(run_id):
        return dispatch(run_id, resume=True)

    @app.post("/api/runs/<run_id>/<action>")
    def control(run_id, action):
        if action not in {"pause", "cancel"}:
            abort(404, "Unknown action")
        try:
            getattr(runner, action)(run_id)
            return jsonify(runner.inspect(run_id))
        except KeyError:
            abort(404, "Unknown run")
        except RuntimeError as exc:
            abort(409, str(exc))

    if owned_runner:
        # A restarted server claims only in-flight work and persisted readiness waits.
        recover_ids = runner.recoverable_runs()
        def recover_all():
            for run_id in recover_ids:
                claim_owner = secrets.token_hex(16)
                if not runner.claim_recovery(run_id, claim_owner):
                    continue
                stop = threading.Event()
                def heartbeat():
                    while not stop.wait(15):
                        runner.claim_recovery(run_id, claim_owner)
                beat = threading.Thread(target=heartbeat, daemon=True)
                beat.start()
                try:
                    with database_connection() as db:
                        db.execute("UPDATE task_queue SET state='active' WHERE run_id=? AND state='blocked'", (run_id,))
                    runner.resume(run_id, wait_seconds=2)
                    if runner.inspect(run_id)["run"]["state"] not in ("blocked", "cancelled", "completed"):
                        settings = recovery_options(json.loads(runner.inspect(run_id)["run"]["config"]))
                        run_continuously(runner, run_id, poll_seconds=settings["poll_seconds"],
                                         wait_seconds=min(settings["poll_seconds"], 30),
                                         report=lambda _: None)
                except Exception as exc:
                    runner._blocked(run_id, f"Recovery worker error: {type(exc).__name__}: {exc}")
                finally:
                    stop.set()
                    beat.join(timeout=1)
                    runner.release_recovery(run_id, claim_owner)
        worker = threading.Thread(target=recover_all, daemon=True, name="oversee-recovery")
        workers["startup-recovery"] = worker
        for recover_run_id in recover_ids:
            workers[recover_run_id] = worker
        if recover_ids:
            worker.start()
    return app
