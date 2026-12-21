"""Small isolated fixtures for the world generation artifact validator."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from tools.validate_worldgen_stack import sha256, validate


class WorldgenStackValidationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mods = self.root / "mods"
        self.mods.mkdir()
        self.jar = self.mods / "still-life-0.1.1.jar"
        with zipfile.ZipFile(self.jar, "w") as archive:
            archive.writestr("META-INF/neoforge.mods.toml", '[[mods]]\nmodId="mr_still_life"\nversion="0.1.1"\n')
        self.builder = self.root / "builder.py"
        self.builder.write_text("# fixture\n", encoding="utf-8")
        self.pack = self.root / "pack.zip"
        self.pack.write_bytes(b"fixture datapack")
        self.manifest = {
            "mods": [{"name": "Still Life", "mod_id": "mr_still_life", "version": "0.1.1",
                      "file": self.jar.name, "sha256": sha256(self.jar), "required": True}],
            "compatibility_datapack": {"file": self.pack.name, "sha256": sha256(self.pack),
                "builder": self.builder.name, "builder_sha256": sha256(self.builder),
                "source_file": self.jar.name, "source_sha256": sha256(self.jar), "required": True},
        }
        self.manifest_path = self.root / "manifest.json"
        self.save_manifest()

    def save_manifest(self):
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")

    def check(self):
        return validate(self.manifest_path, self.mods, self.pack, self.root)

    def test_valid_fixture(self):
        self.assertEqual(self.check(), [])

    def test_missing_artifact(self):
        self.jar.unlink()
        self.assertIn("missing required", " ".join(self.check()))

    def test_changed_artifact_hash(self):
        self.jar.write_bytes(b"changed")
        self.assertIn("SHA-256 mismatch", " ".join(self.check()))

    def test_wrong_version_metadata(self):
        with zipfile.ZipFile(self.jar, "w") as archive:
            archive.writestr("META-INF/neoforge.mods.toml", '[[mods]]\nmodId="mr_still_life"\nversion="0.2.0"\n')
        self.manifest["mods"][0]["sha256"] = sha256(self.jar)
        self.manifest["compatibility_datapack"]["source_sha256"] = sha256(self.jar)
        self.save_manifest()
        self.assertIn("unexpected mod ID or version", " ".join(self.check()))

    def test_incompatible_pack_source(self):
        self.manifest["compatibility_datapack"]["source_sha256"] = "0" * 64
        self.save_manifest()
        self.assertIn("incompatible compatibility datapack source pin", " ".join(self.check()))

    def test_unexpected_jar(self):
        (self.mods / "still-life-0.2.0.jar").write_bytes(b"alternate")
        self.assertIn("unexpected mod JAR", " ".join(self.check()))


if __name__ == "__main__":
    unittest.main()
