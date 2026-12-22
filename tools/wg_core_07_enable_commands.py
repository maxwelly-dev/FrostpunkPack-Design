"""Enable permanent commands in an OFFLINE COPY of a Minecraft 1.21.1 world.

Usage: python tools/wg_core_07_enable_commands.py <copied-world-directory>
"""

import argparse
import gzip
import os
from pathlib import Path


def enable(world):
    level = world / "level.dat"
    if not level.is_file():
        raise ValueError("copied world has no level.dat")
    raw = gzip.decompress(level.read_bytes())
    key = b"\x01\x00\x0dallowCommands"
    if raw.count(key) != 1:
        raise ValueError("expected exactly one byte-valued allowCommands tag")
    pos = raw.index(key) + len(key)
    if raw[pos] not in (0, 1):
        raise ValueError("invalid allowCommands value")
    updated = raw[:pos] + b"\x01" + raw[pos + 1:]
    temporary = level.with_suffix(".dat.tmp")
    with temporary.open("xb") as stream:
        stream.write(gzip.compress(updated, mtime=0))
    os.replace(temporary, level)
    return raw[pos] == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", type=Path)
    changed = enable(parser.parse_args().world)
    print("enabled" if changed else "already enabled")
