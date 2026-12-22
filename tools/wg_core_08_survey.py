"""Read a bounded, already generated Overworld Anvil region without changing it.

Usage: python tools/wg_core_08_survey.py WORLD --seed SEED --output SUMMARY.json
The JSON is runtime evidence; keep it outside Git. Only full chunks in the
7-by-7 spawn window are accepted, so incomplete coverage fails loudly.
"""

import argparse
import collections
import gzip
import json
import math
import struct
import zlib
from pathlib import Path


class NBT:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = 0

    def take(self, size):
        value = self.data[self.offset:self.offset + size]
        if len(value) != size:
            raise ValueError("truncated NBT")
        self.offset += size
        return value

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
                raise ValueError("negative NBT array")
            if kind == 7:
                return bytes(self.take(size))
            fmt = "i" if kind == 11 else "q"
            return list(struct.unpack(">" + str(size) + fmt, self.take(size * struct.calcsize(fmt))))
        if kind == 9:
            item_kind, size = self.number("b"), self.number("i")
            if size < 0:
                raise ValueError("negative NBT list")
            return [self.value(item_kind) for _ in range(size)]
        if kind == 10:
            result = {}
            while (child := self.number("b")) != 0:
                name = self.string()
                result[name] = self.value(child)
            return result
        raise ValueError(f"unsupported NBT kind {kind}")

    def root(self):
        if self.number("b") != 10:
            raise ValueError("NBT root must be a compound")
        self.string()
        return self.value(10)


def chunks(world):
    for path in sorted((world / "region").glob("r.*.*.mca")):
        _, rx, rz, _ = path.name.split(".")
        with path.open("rb") as stream:
            header = stream.read(4096)
            for slot in range(1024):
                sector = int.from_bytes(header[slot * 4:slot * 4 + 3], "big")
                if not sector:
                    continue
                stream.seek(sector * 4096)
                length = int.from_bytes(stream.read(4), "big")
                compression = stream.read(1)[0]
                payload = stream.read(length - 1)
                if compression == 2:
                    payload = zlib.decompress(payload)
                elif compression == 1:
                    payload = gzip.decompress(payload)
                else:
                    raise ValueError(f"unsupported compression {compression}")
                yield (int(rx) * 32 + slot % 32, int(rz) * 32 + slot // 32), NBT(payload).root()


def packed(data, index, bits):
    per_long = 64 // bits
    word = data[index // per_long] & ((1 << 64) - 1)
    return (word >> ((index % per_long) * bits)) & ((1 << bits) - 1)


def percentile(values, pct):
    values = sorted(values)
    return values[round((len(values) - 1) * pct / 100)]


def describe(values):
    return {"min": min(values), "p50": percentile(values, 50),
            "p95": percentile(values, 95), "max": max(values),
            "mean": round(sum(values) / len(values), 3),
            "population_sd": round(math.sqrt(sum((v - sum(values) / len(values)) ** 2 for v in values) / len(values)), 3)}


def survey(world, seed):
    level = NBT(gzip.decompress((world / "level.dat").read_bytes())).root()["Data"]
    if level["WorldGenSettings"]["seed"] != seed:
        raise ValueError("level.dat seed differs from --seed")
    spawn = (level["SpawnX"], level["SpawnZ"])
    center = (spawn[0] // 16, spawn[1] // 16)
    cells = {}
    statuses = collections.Counter()
    for (cx, cz), chunk in chunks(world):
        if abs(cx - center[0]) > 3 or abs(cz - center[1]) > 3:
            continue
        statuses[chunk.get("Status", "missing")] += 1
        if chunk.get("Status") != "minecraft:full":
            continue
        sections = {section["Y"]: section for section in chunk["sections"]}
        min_y = min(sections) * 16
        bits = (16 * (max(sections) - min(sections) + 1)).bit_length()
        for z in range(0, 16, 4):
            for x in range(0, 16, 4):
                index = z * 16 + x
                surface = packed(chunk["Heightmaps"]["WORLD_SURFACE"], index, bits) + min_y
                floor = packed(chunk["Heightmaps"]["OCEAN_FLOOR"], index, bits) + min_y
                section = sections[(surface - 1) // 16]
                biome = section["biomes"]
                palette = biome["palette"]
                bindex = ((surface - 1) % 16 // 4) * 16 + (z // 4) * 4 + x // 4
                biome_id = palette[packed(biome["data"], bindex, max(1, (len(palette) - 1).bit_length()))] if len(palette) > 1 else palette[0]
                blocks = section["block_states"]
                block_index = ((surface - 1) % 16 * 256) + z * 16 + x
                material = blocks["palette"][packed(blocks["data"], block_index, max(4, (len(blocks["palette"]) - 1).bit_length()))]["Name"] if len(blocks["palette"]) > 1 else blocks["palette"][0]["Name"]
                cells[(cx * 16 + x, cz * 16 + z)] = (surface, floor, biome_id, material)
    if statuses != {"minecraft:full": 49} or len(cells) != 784:
        raise ValueError(f"incomplete 7x7 full-chunk window: {dict(statuses)}, {len(cells)} columns")
    heights = [v[0] for v in cells.values()]
    floors = [v[1] for v in cells.values()]
    slopes = []
    floor_slopes = []
    biome_edges = 0
    for (x, z), value in cells.items():
        for neighbor in ((x + 4, z), (x, z + 4)):
            if neighbor in cells:
                slopes.append(abs(value[0] - cells[neighbor][0]) / 4)
                floor_slopes.append(abs(value[1] - cells[neighbor][1]) / 4)
                biome_edges += value[2] != cells[neighbor][2]
    scales = {}
    for distance in (4, 16, 32, 64):
        differences = [abs(value[1] - cells[(x + distance, z)][1]) for (x, z), value in cells.items() if (x + distance, z) in cells]
        differences += [abs(value[1] - cells[(x, z + distance)][1]) for (x, z), value in cells.items() if (x, z + distance) in cells]
        scales[str(distance)] = {"pair_count": len(differences), "absolute_floor_elevation_difference": describe(differences)}
    summit_xy = min(cells, key=lambda xy: (-cells[xy][1], xy[1], xy[0]))
    summit = cells[summit_xy][1]
    transects = {}
    for axis, fixed in (("east_west", summit_xy[1]), ("north_south", summit_xy[0])):
        points = sorted(([x, z, v[1], v[0]] for (x, z), v in cells.items() if (z if axis == "east_west" else x) == fixed), key=lambda p: p[0] if axis == "east_west" else p[1])
        transects[axis] = points
    flat = 0
    for x, z in cells:
        patch = [cells.get((x + dx, z + dz)) for dx in (0, 4, 8) for dz in (0, 4, 8)]
        if all(p is not None for p in patch) and max(p[1] for p in patch) - min(p[1] for p in patch) <= 2:
            flat += 1
    return {"seed": seed, "dimension": "minecraft:overworld", "spawn_xz": spawn,
            "chunk_bounds": {"x": [center[0] - 3, center[0] + 3], "z": [center[1] - 3, center[1] + 3]},
            "grid_spacing_blocks": 4, "grid_columns": len(cells), "full_chunks": 49,
            "world_surface_y": describe(heights), "ocean_floor_y": describe(floors),
            "highest_sampled_floor": {"x": summit_xy[0], "z": summit_xy[1], "y": summit},
            "surface_window_relief_blocks": max(heights) - min(heights),
            "floor_window_relief_blocks": max(floors) - min(floors),
            "surface_adjacent_slope_y_per_block": describe(slopes),
            "floor_adjacent_slope_y_per_block": describe(floor_slopes),
            "multiscale_roughness": scales, "biome_counts": dict(sorted(collections.Counter(v[2] for v in cells.values()).items())),
            "surface_block_counts": dict(sorted(collections.Counter(v[3] for v in cells.values()).items())),
            "biome_boundary_pairs": biome_edges, "world_surface_above_ocean_floor_columns": sum(v[0] > v[1] + 1 for v in cells.values()),
            "flat_12x12_floor_patch_origins_span_le_2": flat, "high_floor_cross_transects_xz_floor_surface": transects}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", type=Path)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = survey(args.world, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps({key: result[key] for key in ("seed", "world_surface_y", "ocean_floor_y", "highest_sampled_floor", "floor_window_relief_blocks", "floor_adjacent_slope_y_per_block")}, indent=2))


if __name__ == "__main__":
    main()
