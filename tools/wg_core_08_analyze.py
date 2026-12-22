"""Verify WG-CORE-08 probe CSV against saved chunks and summarize bare ground.

Usage: python -m tools.wg_core_08_analyze RUNTIME_SEED_DIR --output RUNTIME.json
Writes an ignored analysis artifact; does not change the world or its vegetation.
"""

import argparse
import collections
import csv
import gzip
import heapq
import json
from pathlib import Path

from tools.wg_core_08_survey import NBT, chunks, describe, packed


def rows(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def skip_ground_block(name):
    path = name.split(":", 1)[-1]
    if path in {"air", "cave_air", "void_air", "water", "lava", "light", "snow", "grass", "short_grass", "tall_grass",
                "fern", "large_fern", "dead_bush", "vine", "glow_lichen", "lily_pad", "cactus",
                "bamboo", "sugar_cane", "seagrass", "tall_seagrass", "kelp", "kelp_plant",
                "moss_carpet", "pink_petals", "hanging_roots"}:
        return True
    return any(token in path for token in ("_leaves", "_log", "_wood", "_sapling", "_flower",
                                           "_mushroom", "_bush", "_roots", "_vines", "_coral",
                                           "_azalea", "_tulip", "_orchid", "_daisy"))


def block_at(chunk, x, y, z):
    sections = {section["Y"]: section for section in chunk["sections"]}
    state = sections.get(y // 16, {}).get("block_states", {})
    palette = state.get("palette", [])
    if not palette:
        return "minecraft:air"
    if len(palette) == 1:
        return palette[0]["Name"]
    index = (y % 16) * 256 + (z % 16) * 16 + x % 16
    return palette[packed(state["data"], index, max(4, (len(palette) - 1).bit_length()))]["Name"]


def height_at(chunk, kind, x, z):
    sections = chunk["sections"]
    low, high = min(section["Y"] for section in sections), max(section["Y"] for section in sections)
    bits = (16 * (high - low + 1)).bit_length()
    return packed(chunk["Heightmaps"][kind], (z % 16) * 16 + x % 16, bits) + low * 16


def patch_summary(entries, center_xy):
    heights = [e["ground_y"] for e in entries]
    grid = {(e["x"], e["z"]): e["ground_y"] for e in entries}
    slopes = [abs(h - grid[(x + 4, z)]) / 4 for (x, z), h in grid.items() if (x + 4, z) in grid]
    slopes += [abs(h - grid[(x, z + 4)]) / 4 for (x, z), h in grid.items() if (x, z + 4) in grid]
    rough = {}
    for step in (4, 16, 32, 64):
        diffs = [abs(h - grid[(x + step, z)]) for (x, z), h in grid.items() if (x + step, z) in grid]
        diffs += [abs(h - grid[(x, z + step)]) for (x, z), h in grid.items() if (x, z + step) in grid]
        rough[str(step)] = {"pairs": len(diffs), "absolute_ground_delta": describe(diffs)}
    flat = 0
    for x, z in grid:
        patch = [grid.get((x + dx, z + dz)) for dx in (0, 4, 8) for dz in (0, 4, 8)]
        if all(y is not None for y in patch) and max(patch) - min(patch) <= 2:
            flat += 1
    center = next(e for e in entries if (e["x"], e["z"]) == center_xy)
    return {"ground_y": describe(heights), "relief": max(heights) - min(heights),
            "highest_ground_xzy": [[e["x"], e["z"], e["ground_y"]] for e in entries if e["ground_y"] == max(heights)][:8],
            "lowest_ground_xzy": [[e["x"], e["z"], e["ground_y"]] for e in entries if e["ground_y"] == min(heights)][:8],
            "ground_slope_y_per_block": describe(slopes), "ground_roughness": rough,
            "flat_12x12_patch_origins_span_le_2": flat,
            "biomes": dict(collections.Counter(e["biome"] for e in entries)),
            "ground_blocks": dict(collections.Counter(e["ground_block"] for e in entries)),
            "top_blocks": dict(collections.Counter(e["top_block"] for e in entries)),
            "vegetation_or_fluid_above_ground_columns": sum(e["surface_y"] > e["ground_y"] for e in entries),
            "center_sample": center,
            "east_west_ground_profile_x_y": [[x, grid[(x, center["z"])]] for x in sorted({p[0] for p in grid}) if (x, center["z"]) in grid],
            "north_south_ground_profile_z_y": [[z, grid[(center["x"], z)]] for z in sorted({p[1] for p in grid}) if (center["x"], z) in grid]}


def fine_window_summary(fine, candidate):
    origin = candidate["origin"]
    window = {(int(s["x"]), int(s["z"])): int(s["base_y"]) for s in fine if s["origin"] == origin}
    x, z, y = int(candidate["x"]), int(candidate["z"]), int(candidate["base_y"])
    if window.get((x, z)) != y:
        raise ValueError("candidate missing from refinement window")
    def component_at(threshold, high):
        accepted = {point for point, height in window.items() if (height >= threshold if high else height <= threshold)}
        pending = [(x, z)]
        component = {(x, z)}
        while pending:
            px, pz = pending.pop()
            for neighbor in ((px + 64, pz), (px - 64, pz), (px, pz + 64), (px, pz - 64)):
                if neighbor in accepted and neighbor not in component:
                    component.add(neighbor)
                    pending.append(neighbor)
        xs, zs = [p[0] for p in component], [p[1] for p in component]
        wx, wz = [p[0] for p in window], [p[1] for p in window]
        return {"threshold_y": threshold, "samples": len(component),
                "span_xz_blocks": [max(xs) - min(xs), max(zs) - min(zs)],
                "touches_window_edge": min(xs) == min(wx) or max(xs) == max(wx) or min(zs) == min(wz) or max(zs) == max(wz)}

    high = y >= 128
    primary = component_at(y - 64, True) if high else component_at(y + 20, False)
    wx, wz = [p[0] for p in window], [p[1] for p in window]
    return {"base_y": describe(list(window.values())), "relief": max(window.values()) - min(window.values()),
            "samples": len(window), "primary_component_kind": "high_ground" if high else "low_ground",
            "primary_component": primary,
            "broader_high_component": component_at(y - 128, True) if high else None,
            "east_west_base_profile_x_y": [[px, window[(px, z)]] for px in sorted(set(wx)) if (px, z) in window],
            "north_south_base_profile_z_y": [[pz, window[(x, pz)]] for pz in sorted(set(wz)) if (x, pz) in window]}


def ridge_path(fine, first, second):
    if first["origin"] != second["origin"] or min(int(first["base_y"]), int(second["base_y"])) < 128:
        return None
    window = {(int(s["x"]), int(s["z"])): int(s["base_y"]) for s in fine if s["origin"] == first["origin"]}
    start = int(first["x"]), int(first["z"])
    end = int(second["x"]), int(second["z"])
    queue = [(-window[start], start)]
    best = {start: window[start]}
    previous = {}
    while queue:
        negative, point = heapq.heappop(queue)
        value = -negative
        if point == end:
            break
        if value != best[point]:
            continue
        for neighbor in ((point[0] + 64, point[1]), (point[0] - 64, point[1]),
                         (point[0], point[1] + 64), (point[0], point[1] - 64)):
            next_value = min(value, window.get(neighbor, -999))
            if next_value > best.get(neighbor, -999):
                best[neighbor] = next_value
                previous[neighbor] = point
                heapq.heappush(queue, (-next_value, neighbor))
    if end not in best:
        return None
    path = [end]
    while path[-1] != start:
        path.append(previous[path[-1]])
    path.reverse()
    return {"saddle_base_y": best[end], "grid_path_length_blocks": (len(path) - 1) * 64,
            "path_xz": [list(point) for point in path], "resolution_blocks": 64}


def analyze(target):
    server = target / "test-server"
    world = server / "world"
    level = NBT(gzip.decompress((world / "level.dat").read_bytes())).root()["Data"]
    seed = int(target.name.removeprefix("seed-"))
    if level["WorldGenSettings"]["seed"] != seed:
        raise ValueError("saved seed mismatch")
    enabled = level["DataPacks"]["Enabled"]
    for required in ("mod_data", "file/wg-core-07-still-life-priority.zip", "file/wg-core-3-still-life.zip"):
        if required not in enabled:
            raise ValueError(f"saved world lacks enabled pack {required}")
    priority = (server / "wg-core-08-priority.csv").read_text().splitlines()
    if len(priority) != 5 or any(not line.endswith(",file/wg-core-07-still-life-priority.zip") for line in priority):
        raise ValueError("effective Variant B priority unverified")
    coarse, fine, candidates, recorded = (rows(server / f"wg-core-08-{name}.csv") for name in ("coarse", "fine", "candidates", "actual"))
    if len(coarse) != 1089 or len(fine) > 12 * 289 or len(candidates) != 4 or len(recorded) != 1600:
        raise ValueError("survey point budget or patch coverage violated")
    if any(max(abs(int(row["x"])), abs(int(row["z"]))) > 8192 for row in coarse + fine):
        raise ValueError("search radius exceeded")
    needed = {(int(row["x"]) // 16, int(row["z"]) // 16) for row in recorded}
    saved = {}
    status = collections.Counter()
    for coord, chunk in chunks(world):
        status[chunk.get("Status", "missing")] += 1
        if coord in needed:
            saved[coord] = chunk
    if len(saved) != len(needed) or any(c.get("Status") != "minecraft:full" for c in saved.values()):
        raise ValueError("verification patch has missing/non-full saved chunks")
    actual = collections.defaultdict(list)
    for row in recorded:
        x, z = int(row["x"]), int(row["z"])
        chunk = saved[(x // 16, z // 16)]
        surface = height_at(chunk, "WORLD_SURFACE", x, z)
        floor = height_at(chunk, "OCEAN_FLOOR", x, z)
        if surface != int(row["world_surface_y"]) or floor != int(row["ocean_floor_y"]):
            raise ValueError(f"probe/saved height mismatch at {(x, z)}")
        top = block_at(chunk, x, surface - 1, z)
        if row["top_block"] != f"Block{{{top}}}":
            raise ValueError(f"probe/saved top block mismatch at {(x, z)}")
        y = surface - 1
        while y >= max(-64, surface - 96) and skip_ground_block(block_at(chunk, x, y, z)):
            y -= 1
        if y < max(-64, surface - 96):
            raise ValueError(f"ground not found within 96 blocks at {(x, z)}")
        actual[int(row["candidate"])].append({"x": x, "z": z, "surface_y": surface,
            "ocean_floor_y": floor, "ground_y": y + 1, "biome": row["biome"],
            "ground_block": block_at(chunk, x, y, z), "top_block": top})
    regions = []
    for index, candidate in enumerate(candidates):
        entries = actual[index]
        if len(entries) != 400:
            raise ValueError(f"candidate {index} lacks 400 samples")
        summary = patch_summary(entries, (int(candidate["x"]), int(candidate["z"])))
        center = next(e for e in entries if (e["x"], e["z"]) == (int(candidate["x"]), int(candidate["z"])))
        summary.update({"index": index, "base_sample": candidate,
                        "center_sample": center,
                        "center_ground_minus_base_y": center["ground_y"] - int(candidate["base_y"]),
                        "refinement_window": fine_window_summary(fine, candidate),
                        "teleport_x_y_z": [int(candidate["x"]), max(e["surface_y"] for e in entries) + 32, int(candidate["z"])]})
        regions.append(summary)
    ridges = []
    for i, first in enumerate(candidates):
        for j in range(i + 1, len(candidates)):
            path = ridge_path(fine, first, candidates[j])
            if path:
                ridges.append({"from_candidate": i, "to_candidate": j, **path})
    coarse_y, fine_y = [int(r["base_y"]) for r in coarse], [int(r["base_y"]) for r in fine]
    return {"seed": seed, "dimension": "minecraft:overworld", "variant": "B", "enabled_packs": enabled,
            "priority_last_owners": priority, "coarse_spacing_blocks": 512, "coarse_points": len(coarse),
            "coarse_base_y": describe(coarse_y), "fine_spacing_blocks": 64, "fine_points": len(fine),
            "fine_base_y": describe(fine_y), "requested_verification_chunks": 100,
            "saved_chunks_by_status": dict(status), "verified_patch_chunks": len(saved),
            "ground_rule": "scan down from WORLD_SURFACE through air, fluid, invisible light, snow layers, listed vegetation and tree blocks; retain snow blocks and substrate",
            "regions": regions, "candidate_pair_ridges": ridges}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.target)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps({"seed": result["seed"], "coarse_base_y": result["coarse_base_y"],
                      "fine_points": result["fine_points"], "saved_chunks_by_status": result["saved_chunks_by_status"],
                      "regions": [{k: r[k] for k in ("index", "base_sample", "center_sample", "ground_y", "relief", "refinement_window", "teleport_x_y_z")} for r in result["regions"]]}, indent=2))


if __name__ == "__main__":
    main()
