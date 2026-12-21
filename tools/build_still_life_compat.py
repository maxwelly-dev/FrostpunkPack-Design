"""Build the WG-CORE-3 datapack from the installed Still Life 0.1.1 JAR.

Usage: python tools/build_still_life_compat.py PATH/TO/still-life-0.1.1.jar OUTPUT.zip
The exact input hash is pinned so a changed upstream release requires a fresh audit.
"""

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

EXPECTED_SHA256 = "0838e42c151cd4118b2baadc9fe933cc5015c611d00a54846601eb1e8b66deab"
# Timestamp of the approved runtime ZIP. Fixing it makes rebuilds byte reproducible.
ZIP_TIMESTAMP = (2026, 12, 21, 15, 54, 56)
BIOMES = (
    "arctic_river", "barren_tundra", "lush_tundra",
    "snowy_boreal_alpine_tundra", "tundra_river", "wooded_tundra",
)
TAG_REMOVALS = {
    "data/still_life/tags/worldgen/biome/is_still_life.json": "still_life:arctic_tundra",
    "data/minecraft/tags/worldgen/biome/stronghold_biased_to.json": "still_life:arctic_tundra",
    "data/still_life/tags/block/kapok_placeable.json": "minecraft:pale_moss_block",
}


def build(source: Path, target: Path) -> None:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError(f"Unexpected Still Life JAR SHA-256: {digest}")
    files = {"pack.mcmeta": json.dumps({"pack": {"pack_format": 48,
             "description": "WG-CORE-3 Still Life 0.1.1 compatibility"}}, indent=2) + "\n"}
    with zipfile.ZipFile(source) as jar:
        for biome in BIOMES:
            path = f"data/still_life/worldgen/biome/{biome}.json"
            original = jar.read(path).decode("utf-8")
            fixed, count = re.subn(r',(?=\s*\])', '', original)
            if count != 1 or '"features"' not in fixed:
                raise ValueError(f"Unexpected malformed biome shape: {path} ({count} removals)")
            json.loads(fixed)
            files[path] = fixed
        for path, missing in TAG_REMOVALS.items():
            tag = json.loads(jar.read(path))
            if tag["values"].count(missing) != 1:
                raise ValueError(f"Unexpected tag membership: {path}")
            tag["values"].remove(missing)
            tag["replace"] = True
            files[path] = json.dumps(tag, indent=2) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as pack:
        for path, contents in files.items():
            entry = zipfile.ZipInfo(path, ZIP_TIMESTAMP)
            entry.compress_type = zipfile.ZIP_DEFLATED
            pack.writestr(entry, contents)
    print(f"Created {target} with {len(files) - 1} overrides from {digest}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    build(Path(sys.argv[1]), Path(sys.argv[2]))
