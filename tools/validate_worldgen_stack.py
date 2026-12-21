"""Validate the approved WG-CORE-03 local artifacts without launching Minecraft."""

import argparse
import hashlib
import io
import json
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "compat/worldgen-stack.json"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate(manifest_path, mods_dir, datapack_path, root=ROOT):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    errors = []
    mods_dir = Path(mods_dir)
    pack = manifest["compatibility_datapack"]
    expected_names = {mod["file"] for mod in manifest["mods"]}
    for mod in manifest["mods"]:
        path = mods_dir / mod["file"]
        if not path.is_file():
            errors.append(f"missing required {mod['name']} {mod['version']}: {path}")
            continue
        if sha256(path) != mod["sha256"]:
            errors.append(f"SHA-256 mismatch: {path}")
        try:
            with zipfile.ZipFile(path) as jar:
                metadata_name = next(n for n in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml") if n in jar.namelist())
                metadata = tomllib.loads(jar.read(metadata_name).decode("utf-8"))
                if not any(m.get("modId") == mod["mod_id"] and m.get("version") == mod["version"] for m in metadata["mods"]):
                    errors.append(f"unexpected mod ID or version: {path}")
                bundled = mod.get("bundled_dependency")
                if bundled:
                    if bundled["file"] not in jar.namelist():
                        errors.append(f"missing bundled dependency: {bundled['file']} in {path}")
                    else:
                        contents = jar.read(bundled["file"])
                        if hashlib.sha256(contents).hexdigest() != bundled["sha256"]:
                            errors.append(f"bundled dependency SHA-256 mismatch: {path}")
                        with zipfile.ZipFile(io.BytesIO(contents)) as nested:
                            nested_toml = next(n for n in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml") if n in nested.namelist())
                            nested_metadata = tomllib.loads(nested.read(nested_toml).decode("utf-8"))
                            if not any(m.get("modId") == bundled["mod_id"] and m.get("version") == bundled["version"] for m in nested_metadata["mods"]):
                                errors.append(f"unexpected bundled mod ID or version: {path}")
        except (OSError, zipfile.BadZipFile, StopIteration, KeyError, ValueError, UnicodeError) as exc:
            errors.append(f"unreadable mod metadata: {path}: {exc}")
    for path in mods_dir.glob("*.jar"):
        if path.name not in expected_names:
            errors.append(f"unexpected mod JAR (possibly wrong version): {path}")
    source = next((mod for mod in manifest["mods"] if mod["file"] == pack["source_file"]), None)
    if source is None or source["sha256"] != pack["source_sha256"]:
        errors.append("incompatible compatibility datapack source pin")
    builder = root / pack["builder"]
    if not builder.is_file() or sha256(builder) != pack["builder_sha256"]:
        errors.append(f"compatibility builder missing or changed: {builder}")
    if not Path(datapack_path).is_file():
        errors.append(f"missing required compatibility datapack: {datapack_path}")
    elif sha256(Path(datapack_path)) != pack["sha256"]:
        errors.append(f"SHA-256 mismatch: {datapack_path}")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--mods-dir", type=Path, required=True)
    parser.add_argument("--datapack", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        errors = validate(args.manifest, args.mods_dir, args.datapack)
    except (OSError, ValueError, KeyError) as exc:
        errors = [f"invalid manifest: {exc}"]
    for error in errors:
        print(f"FAIL: {error}", file=sys.stderr)
    if errors:
        return 1
    print("PASS: approved WG-CORE-03 artifacts match manifest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
