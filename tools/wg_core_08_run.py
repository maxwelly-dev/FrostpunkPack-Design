"""Run the bounded WG-CORE-08 Variant B probe in fresh isolated servers.

The source is an existing, verified WG-CORE-07 B project and saved server.
No source save, JAR, or profile is changed. All output is an ignored runtime path.
"""

import argparse
import hashlib
import json
import re
import secrets
import shutil
import socket
import struct
import subprocess
import time
from pathlib import Path

from tools.validate_worldgen_stack import validate

ROOT = Path(__file__).resolve().parents[1]
OVERLAY_HASH = "9ced6d9e455dac8e136e6fae6cfab2b917d1a2647c1f94e9bd6141a351f7f6a0"
SEEDS = (314159265, 271828182)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def rcon_stop(port, password):
    def packet(request_id, kind, value):
        body = struct.pack("<ii", request_id, kind) + value.encode() + b"\0\0"
        return struct.pack("<i", len(body)) + body

    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        conn.settimeout(10)
        conn.sendall(packet(17, 3, password))
        response = conn.recv(4096)
        if len(response) < 12 or struct.unpack_from("<i", response, 4)[0] != 17:
            raise RuntimeError("RCON authentication failed")
        conn.sendall(packet(18, 2, "stop"))


def replace_property(text, key, value):
    pattern = rf"(?m)^{re.escape(key)}=.*$"
    if not re.search(pattern, text):
        raise ValueError(f"missing server property {key}")
    return re.sub(pattern, f"{key}={value}", text)


def prepare_project(source_project, destination):
    if destination.exists():
        raise FileExistsError(destination)
    destination.mkdir(parents=True)
    for name in ("build.gradle", "settings.gradle", "gradle.properties", "gradlew.bat"):
        shutil.copy2(source_project / name, destination / name)
    shutil.copytree(source_project / "gradle", destination / "gradle")
    resources = destination / "src/main/resources/META-INF"
    resources.mkdir(parents=True)
    shutil.copy2(source_project / "src/main/resources/META-INF/neoforge.mods.toml", resources)
    java = destination / "src/main/java/probe"
    java.mkdir(parents=True)
    shutil.copy2(ROOT / "tools/wg_core_08_Probe.java", java / "Probe.java")


def prepare_server(source_server, project, seed):
    server = project / "test-server"
    if server.exists():
        raise FileExistsError(server)
    server.mkdir()
    for name in ("mods", "config", "defaultconfigs"):
        shutil.copytree(source_server / name, server / name)
    datapacks = server / "world/datapacks"
    datapacks.mkdir(parents=True)
    for name in ("wg-core-3-still-life.zip", "wg-core-07-still-life-priority.zip"):
        shutil.copy2(source_server / "world/datapacks" / name, datapacks / name)
    errors = validate(ROOT / "compat/worldgen-stack.json", server / "mods", datapacks / "wg-core-3-still-life.zip")
    if errors:
        raise RuntimeError("approved stack validation: " + "; ".join(errors))
    overlay = datapacks / "wg-core-07-still-life-priority.zip"
    if hashlib.sha256(overlay.read_bytes()).hexdigest() != OVERLAY_HASH:
        raise RuntimeError("Variant B overlay hash mismatch")
    port, rcon_port = free_port(), free_port()
    if port == rcon_port:
        raise RuntimeError("port collision")
    password = secrets.token_urlsafe(24)
    props = (source_server / "server.properties").read_text(encoding="utf-8")
    for key, value in (("level-seed", seed), ("level-name", "world"),
                       ("server-ip", "127.0.0.1"), ("server-port", port),
                       ("enable-rcon", "true"), ("rcon.port", rcon_port),
                       ("rcon.password", password)):
        props = replace_property(props, key, value)
    (server / "server.properties").write_text(props, encoding="utf-8")
    (server / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    return server, rcon_port, password


def run_one(source_server, project, output, seed, timeout):
    target = output / f"seed-{seed}"
    if target.exists():
        raise FileExistsError(target)
    target.mkdir()
    server, rcon_port, password = prepare_server(source_server, project, seed)
    log_path = target / "console.log"
    start = time.monotonic()
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen([str(project / "gradlew.bat"), "runServer", "--offline", "--console=plain"],
                                   cwd=project, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, text=True)
        stopped = False
        while process.poll() is None and time.monotonic() - start < timeout:
            if (server / "wg-core-08-error.txt").exists():
                rcon_stop(rcon_port, password)
                stopped = True
                break
            if (server / "wg-core-08-done.txt").exists():
                rcon_stop(rcon_port, password)
                stopped = True
                break
            time.sleep(2)
        if not stopped and process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
            process.wait()
            raise TimeoutError(f"seed {seed} exceeded {timeout} seconds")
        code = process.wait(timeout=max(10, timeout - (time.monotonic() - start)))
    shutil.move(str(server), str(target / "test-server"))
    result = {"seed": seed, "exit_code": code, "elapsed_seconds": round(time.monotonic() - start, 1),
              "timeout_seconds": timeout, "done": (target / "test-server/wg-core-08-done.txt").exists(),
              "error": (target / "test-server/wg-core-08-error.txt").read_text() if (target / "test-server/wg-core-08-error.txt").exists() else None}
    (target / "run.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if code != 0 or not result["done"] or result["error"]:
        raise RuntimeError(f"seed {seed} survey failed: {result}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-project", type=Path, required=True)
    parser.add_argument("--source-server", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seeds", type=int, nargs="+", default=SEEDS)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if args.timeout > 900 or args.timeout < 60:
        raise ValueError("timeout must be 60..900 seconds")
    if any(seed not in SEEDS for seed in args.seeds):
        raise ValueError("only pinned WG-CORE-08 seeds are permitted")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    project = output / "project"
    prepare_project(args.source_project.resolve(), project)
    for seed in args.seeds:
        print(json.dumps(run_one(args.source_server.resolve(), project, output, seed, args.timeout)), flush=True)


if __name__ == "__main__":
    main()
