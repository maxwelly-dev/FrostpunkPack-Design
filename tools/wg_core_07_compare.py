"""Run WG-CORE-07 bounded A/B fresh-world generation and summarize Anvil chunks.

Run once per variant from the repository root with --source-runtime pointing to
the approved WG-CORE-3 runtime. Output stays below --output (ignored runtime).
"""

import argparse
import collections
import gzip
import json
import re
import secrets
import shutil
import socket
import struct
import subprocess
import time
import zlib
import hashlib
import zipfile
from pathlib import Path

from tools.validate_worldgen_stack import validate

ROOT = Path(__file__).resolve().parents[1]
SEEDS = (314159265, 271828182)
ERROR_PATTERNS = ("Features: Not a JSON object: null", "Couldn't load tag")
OVERLAPS = (
    "data/minecraft/worldgen/configured_carver/canyon.json",
    "data/minecraft/worldgen/configured_carver/cave.json",
    "data/minecraft/worldgen/configured_carver/cave_extra_underground.json",
    "data/minecraft/worldgen/noise/temperature.json",
    "data/minecraft/worldgen/noise_settings/overworld.json",
)


def build_priority_pack(mods, destination):
    manifest = json.loads((ROOT / "compat/worldgen-stack.json").read_text())
    pin = next(m["sha256"] for m in manifest["mods"] if m["mod_id"] == "mr_still_life")
    still_path = mods / "still-life-0.1.1.jar"
    if hashlib.sha256(still_path.read_bytes()).hexdigest() != pin:
        raise ValueError("Still Life JAR differs from approved manifest")
    with zipfile.ZipFile(still_path) as source, zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as target:
        entries = {"pack.mcmeta": json.dumps({"pack": {"pack_format": 48, "description": "WG-CORE-07 Still Life resource priority"}}).encode()}
        entries.update({name: source.read(name) for name in OVERLAPS})
        for name, payload in entries.items():
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, payload)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


class NBT:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = 0

    def take(self, n):
        result = self.data[self.offset:self.offset + n]
        if len(result) != n:
            raise ValueError("truncated NBT")
        self.offset += n
        return result

    def number(self, fmt):
        return struct.unpack(">" + fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self):
        return bytes(self.take(self.number("H"))).decode("utf-8")

    def value(self, kind):
        if kind in (1, 2, 3, 4, 5, 6):
            return self.number({1: "b", 2: "h", 3: "i", 4: "q", 5: "f", 6: "d"}[kind])
        if kind == 8:
            return self.string()
        if kind in (7, 11, 12):
            size = self.number("i")
            if size < 0:
                raise ValueError("negative NBT array length")
            if kind == 7:
                return bytes(self.take(size))
            fmt = "i" if kind == 11 else "q"
            return list(struct.unpack(">" + str(size) + fmt, self.take(size * struct.calcsize(fmt))))
        if kind == 9:
            item_kind, size = self.number("b"), self.number("i")
            if size < 0:
                raise ValueError("negative NBT list length")
            return [self.value(item_kind) for _ in range(size)]
        if kind == 10:
            result = {}
            while (child := self.number("b")) != 0:
                name = self.string()
                result[name] = self.value(child)
            return result
        raise ValueError(f"unsupported NBT tag {kind}")

    def root(self):
        if self.number("b") != 10:
            raise ValueError("NBT root is not compound")
        self.string()
        return self.value(10)


def chunks(world):
    for path in sorted((world / "region").glob("r.*.*.mca")):
        _, rx, rz, _ = path.name.split(".")
        with path.open("rb") as stream:
            header = stream.read(4096)
            for slot in range(1024):
                location = int.from_bytes(header[slot * 4:slot * 4 + 3], "big")
                if not location:
                    continue
                stream.seek(location * 4096)
                length = int.from_bytes(stream.read(4), "big")
                compression = stream.read(1)[0]
                payload = stream.read(length - 1)
                if compression == 2:
                    payload = zlib.decompress(payload)
                elif compression == 1:
                    payload = gzip.decompress(payload)
                else:
                    raise ValueError(f"unsupported region compression {compression}")
                yield (int(rx) * 32 + slot % 32, int(rz) * 32 + slot // 32), NBT(payload).root()


def packed_value(data, index, bits):
    per_long = 64 // bits
    word = data[index // per_long] & ((1 << 64) - 1)
    return (word >> ((index % per_long) * bits)) & ((1 << bits) - 1)


def percentile(values, pct):
    values = sorted(values)
    return values[round((len(values) - 1) * pct / 100)] if values else None


def rcon_stop(port, password):
    def packet(request_id, kind, value):
        body = struct.pack("<ii", request_id, kind) + value.encode("utf-8") + b"\0\0"
        return struct.pack("<i", len(body)) + body

    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.settimeout(5)
        conn.sendall(packet(17, 3, password))
        response = conn.recv(4096)
        if len(response) < 12 or struct.unpack_from("<i", response, 4)[0] != 17:
            raise RuntimeError("RCON authentication failed")
        conn.sendall(packet(18, 2, "stop"))


def analyze(world, log_path, seed, radius=3):
    # One sample per 4x4 block column in a 7x7 chunk square around world spawn.
    level = NBT(gzip.decompress((world / "level.dat").read_bytes())).root()["Data"]
    spawn_x, spawn_z = level["SpawnX"], level["SpawnZ"]
    center_cx, center_cz = spawn_x // 16, spawn_z // 16
    cells = {}
    floors = {}
    raw_surfaces = {}
    top_blocks = collections.Counter()
    floor_blocks = collections.Counter()
    status = collections.Counter()
    structures = collections.Counter()
    structure_examples = []
    for (cx, cz), chunk in chunks(world):
        if abs(cx - center_cx) > radius or abs(cz - center_cz) > radius:
            continue
        status[chunk.get("Status", "missing")] += 1
        for key, start in chunk.get("structures", {}).get("starts", {}).items():
            structures[key] += 1
            if len(structure_examples) < 12:
                pieces = start.get("Children", [])
                structure_examples.append({"id": key, "chunk": [cx, cz], "pieces": len(pieces),
                                           "first_piece_box": pieces[0].get("BB") if pieces else None})
        heightmap = chunk.get("Heightmaps", {}).get("WORLD_SURFACE")
        floor_map = chunk.get("Heightmaps", {}).get("OCEAN_FLOOR")
        raw_map = chunk.get("Heightmaps", {}).get("WORLD_SURFACE_WG")
        if not heightmap or not floor_map:
            continue
        sections = {s["Y"]: s for s in chunk.get("sections", [])}
        def block_at(x, y, z):
            state = sections.get(y // 16, {}).get("block_states", {})
            palette = state.get("palette", [])
            if not palette:
                return "unknown"
            if len(palette) == 1:
                return palette[0]["Name"]
            index = (y % 16) * 256 + z * 16 + x
            bits = max(4, (len(palette) - 1).bit_length())
            return palette[packed_value(state["data"], index, bits)]["Name"]
        min_y = min(sections) * 16
        height_bits = (16 * (max(sections) - min(sections) + 1)).bit_length()
        for z in range(0, 16, 4):
            for x in range(0, 16, 4):
                height = packed_value(heightmap, z * 16 + x, height_bits) + min_y
                floor = packed_value(floor_map, z * 16 + x, height_bits) + min_y
                floors[(cx * 16 + x, cz * 16 + z)] = floor
                if raw_map:
                    raw_surfaces[(cx * 16 + x, cz * 16 + z)] = packed_value(raw_map, z * 16 + x, height_bits) + min_y
                top_blocks[block_at(x, height - 1, z)] += 1
                floor_blocks[block_at(x, floor - 1, z)] += 1
                section = sections.get((height - 1) // 16, {})
                biome = section.get("biomes", {})
                palette = biome.get("palette", [])
                if not palette:
                    name = "unknown"
                elif len(palette) == 1:
                    name = palette[0]
                else:
                    index = ((height - 1) % 16 // 4) * 16 + (z // 4) * 4 + x // 4
                    name = palette[packed_value(biome["data"], index, max(1, (len(palette) - 1).bit_length()))]
                cells[(cx * 16 + x, cz * 16 + z)] = (height, name, height - floor > 1)
    heights = [h for h, _, _ in cells.values()]
    floor_heights = list(floors.values())
    raw_heights = list(raw_surfaces.values())
    biomes = collections.Counter(b for _, b, _ in cells.values())
    slopes = []
    biome_edges = 0
    biome_edge_examples = []
    abrupt_edges = []
    abrupt_biome_edges = []
    for (x, z), (h, b, _) in cells.items():
        for neighbor in ((x + 4, z), (x, z + 4)):
            if neighbor in cells:
                other_h, other_b, _ = cells[neighbor]
                delta = abs(h - other_h)
                slopes.append(delta)
                biome_edges += b != other_b
                if b != other_b and len(biome_edge_examples) < 8:
                    biome_edge_examples.append({"from": [x, z, h, b], "to": [*neighbor, other_h, other_b]})
                if delta >= 16:
                    edge = {"from": [x, z, h, b], "to": [*neighbor, other_h, other_b], "delta_y": delta}
                    abrupt_edges.append(edge)
                    if b != other_b:
                        abrupt_biome_edges.append(edge)
    # A descriptive terrain proxy: all nine sampled columns in a 12x12 block
    # patch exist and span at most two blocks vertically.
    buildable = 0
    buildable_examples = []
    for x, z in cells:
        patch = [cells.get((x + dx, z + dz)) for dx in (0, 4, 8) for dz in (0, 4, 8)]
        if all(p is not None and not p[2] for p in patch) and max(p[0] for p in patch) - min(p[0] for p in patch) <= 2:
            buildable += 1
            if len(buildable_examples) < 8:
                buildable_examples.append([x, z, min(p[0] for p in patch), max(p[0] for p in patch)])
    log = log_path.read_text(encoding="utf-8", errors="replace")
    far = [line for line in log.splitlines() if "Detected setBlock in a far chunk" in line]
    far_chunks = {match.group(1) for line in far if (match := re.search(r"far chunk (\[[^]]+\])", line))}
    far_positions = {match.group(1) for line in far if (match := re.search(r"pos: (?:Mutable)?BlockPos\{([^}]+)\}", line))}
    far_features = collections.Counter(match.group(1) for line in far if (match := re.search(r"placed_feature / ([^]]+)\]", line)))
    done_match = re.search(r"Done \(([\d.]+)s\)!", log)
    other_errors = [line for line in log.splitlines() if "/ERROR]" in line and "Detected setBlock in a far chunk" not in line]
    return {
        "seed": seed, "area": {"spawn_block_xz": [spawn_x, spawn_z],
                               "chunk_x": [center_cx - radius, center_cx + radius],
                               "chunk_z": [center_cz - radius, center_cz + radius],
                               "sample_spacing_blocks": 4},
        "chunks_by_status": dict(status), "sampled_columns": len(cells),
        "biomes": dict(sorted(biomes.items())), "biome_diversity": len(biomes),
        "top_blocks": dict(sorted(top_blocks.items())),
        "ocean_floor_blocks": dict(sorted(floor_blocks.items())),
        "elevation_y": {"min": min(heights) if heights else None, "p50": percentile(heights, 50), "p95": percentile(heights, 95), "max": max(heights) if heights else None},
        "ocean_floor_elevation_y": {"min": min(floor_heights) if floor_heights else None, "p50": percentile(floor_heights, 50), "p95": percentile(floor_heights, 95), "max": max(floor_heights) if floor_heights else None},
        "raw_world_surface_wg_y": {"min": min(raw_heights) if raw_heights else None, "p50": percentile(raw_heights, 50), "p95": percentile(raw_heights, 95), "max": max(raw_heights) if raw_heights else None},
        "column_samples": [[x, z, h, floors[(x, z)], b, raw_surfaces.get((x, z))] for (x, z), (h, b, _) in sorted(cells.items())],
        "slope_delta_per_4_blocks": {"pairs": len(slopes), "p50": percentile(slopes, 50), "p95": percentile(slopes, 95), "max": max(slopes) if slopes else None},
        "surface_above_ocean_floor_columns": sum(wet for _, _, wet in cells.values()),
        "biome_boundary_pairs": biome_edges, "biome_boundary_examples": biome_edge_examples,
        "abrupt_elevation_pairs_ge_16": len(abrupt_edges),
        "abrupt_biome_boundary_pairs_ge_16": len(abrupt_biome_edges),
        "abrupt_examples": sorted(abrupt_edges, key=lambda e: e["delta_y"], reverse=True)[:12],
        "buildable_12x12_patches_span_le_2": buildable, "buildable_examples": buildable_examples,
        "structure_starts": dict(structures), "structure_start_examples": structure_examples,
        "log": {"done": bool(done_match), "done_seconds": float(done_match.group(1)) if done_match else None,
                "targeted_errors": {p: log.count(p) for p in ERROR_PATTERNS},
                "far_chunk_warning_count": len(far), "far_chunk_unique_chunks": len(far_chunks),
                "far_chunk_unique_positions": len(far_positions), "far_chunk_features": dict(far_features),
                "far_chunk_examples": far[:8], "other_error_lines": other_errors[:20]},
    }


def run(source, output, seeds, timeout, variant):
    source = source.resolve()
    output = output.resolve()
    errors = validate(ROOT / "compat/worldgen-stack.json", source / "test-server/mods", source / "test-server/world/datapacks/wg-core-3-still-life.zip")
    if errors:
        raise RuntimeError("approved stack validation failed: " + "; ".join(errors))
    output.mkdir(parents=True, exist_ok=True)
    project = output / "project"
    if not project.exists():
        project.mkdir()
        for name in ("build.gradle", "settings.gradle", "gradle.properties", "gradlew.bat"):
            shutil.copy2(source / name, project / name)
        shutil.copytree(source / "gradle", project / "gradle")
        shutil.copytree(source / "src", project / "src")
        shutil.copy2(ROOT / "tools/wg_core_07_Probe.java", project / "src/main/java/probe/Probe.java")
    results = []
    for seed in seeds:
        target = output / f"seed-{seed}"
        if target.exists():
            raise FileExistsError(f"fresh world required; existing output: {target}")
        target.mkdir()
        server = project / "test-server"
        if server.exists():
            raise FileExistsError(f"existing live server directory: {server}")
        server.mkdir()
        for name in ("mods", "config", "defaultconfigs"):
            if (source / "test-server" / name).exists():
                shutil.copytree(source / "test-server" / name, server / name)
        properties = (source / "test-server/server.properties").read_text(encoding="utf-8")
        properties = re.sub(r"(?m)^level-seed=.*$", f"level-seed={seed}", properties)
        properties = re.sub(r"(?m)^level-name=.*$", "level-name=world", properties)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            rcon_port = sock.getsockname()[1]
        rcon_password = secrets.token_urlsafe(24)
        properties = re.sub(r"(?m)^enable-rcon=.*$", "enable-rcon=true", properties)
        properties = re.sub(r"(?m)^rcon\.port=.*$", f"rcon.port={rcon_port}", properties)
        properties = re.sub(r"(?m)^rcon\.password=.*$", f"rcon.password={rcon_password}", properties)
        properties = re.sub(r"(?m)^server-ip=.*$", "server-ip=127.0.0.1", properties)
        (server / "server.properties").write_text(properties, encoding="utf-8")
        (server / "eula.txt").write_text("eula=true\n", encoding="utf-8")
        datapacks = server / "world/datapacks"
        datapacks.mkdir(parents=True)
        shutil.copy2(source / "test-server/world/datapacks/wg-core-3-still-life.zip", datapacks)
        overlay_hash = None
        if variant == "B":
            overlay_hash = build_priority_pack(server / "mods", datapacks / "wg-core-07-still-life-priority.zip")
        copied_errors = validate(ROOT / "compat/worldgen-stack.json", server / "mods", datapacks / "wg-core-3-still-life.zip")
        if copied_errors:
            raise RuntimeError("isolated stack validation failed: " + "; ".join(copied_errors))
        log_path = target / "console.log"
        start = time.monotonic()
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen([str(project / "gradlew.bat"), "runServer", "--console=plain"], cwd=project, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, text=True)
            done_at = None
            while process.poll() is None and time.monotonic() - start < timeout:
                text = log_path.read_text(encoding="utf-8", errors="replace")
                if "Done (" in text and done_at is None:
                    done_at = time.monotonic()
                if done_at and time.monotonic() - done_at >= 10:
                    rcon_stop(rcon_port, rcon_password)
                    break
                time.sleep(2)
            try:
                code = process.wait(timeout=max(1, timeout - (time.monotonic() - start)))
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
                code = process.wait()
                raise TimeoutError(f"seed {seed} exceeded {timeout}s; exit {code}")
        shutil.move(str(server), str(target / "test-server"))
        result = analyze(target / "test-server/world", log_path, seed)
        result["variant"] = variant
        result["priority_pack_sha256"] = overlay_hash
        result["run"] = {"exit_code": code, "elapsed_seconds": round(time.monotonic() - start, 1), "timeout_seconds": timeout}
        (target / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        results.append(result)
        if code != 0 or not result["log"]["done"] or result["sampled_columns"] != 784 or result["chunks_by_status"] != {"minecraft:full": 49}:
            raise RuntimeError(f"seed {seed} failed or spawn sample incomplete; see {log_path} and summary.json")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seeds", type=int, nargs="+", default=SEEDS)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--variant", choices=("A", "B"), required=True)
    parser.add_argument("--analyze-only", action="store_true", help="resummarize already generated isolated worlds")
    args = parser.parse_args()
    if args.analyze_only:
        result = []
        for seed in args.seeds:
            target = args.output / f"seed-{seed}"
            summary_path = target / "summary.json"
            old = json.loads(summary_path.read_text(encoding="utf-8"))
            item = analyze(target / "test-server/world", target / "console.log", seed)
            item["run"] = old["run"]
            item["variant"] = old.get("variant", args.variant)
            item["priority_pack_sha256"] = old.get("priority_pack_sha256")
            summary_path.write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
            result.append(item)
    else:
        result = run(args.source_runtime, args.output, args.seeds, args.timeout, args.variant)
    print(json.dumps([{k: r[k] for k in ("seed", "run", "chunks_by_status", "sampled_columns", "log")} for r in result], indent=2))


if __name__ == "__main__":
    main()
