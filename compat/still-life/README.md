# Still Life 0.1.1 compatibility pack (WG-CORE-3)

Generate the datapack from the installed, hash-pinned Still Life JAR:

```powershell
python tools/build_still_life_compat.py <path-to-still-life-0.1.1.jar> <output-zip>
```

Put the ZIP in the new world's `datapacks/` directory before its first server
launch. Keep it enabled above the Still Life mod pack. Do not put the ZIP in
`mods/` or edit the JAR.

The generator removes one trailing comma from each of six biome feature arrays.
It also replaces three tags with their original member lists minus one absent
reference each. The `minecraft:has_structure/mineshaft` tag is not overridden:
its dependency on `still_life:is_still_life` loads after that tag is repaired.
The script refuses input whose SHA-256 differs from the audited 0.1.1 artifact.

This pack is specific to Minecraft 1.21.1 and the tested Still Life artifact.
Recheck tag contributions and resource priority when changing installed mods.

## Approved WG-CORE-03 artifact set

`compat/worldgen-stack.json` records the four mandatory mod JARs, their embedded
mod IDs and versions, SHA-256 hashes, dependency relationships, and the required
datapack. Streams Reflowing 2.17.5 is mandatory. Lithostitched bundles its
required ApolloLib JAR. The platform is Minecraft 1.21.1, NeoForge 21.1.268,
and Java 21. This is the verified world generation subset, **not** a validation
of the broader reference modpack.

Use the locally available approved artifacts in the WG-CORE-3 isolated runtime.
From the repository root in PowerShell, set the path to that runtime and validate:

```powershell
$wg = 'C:\Users\Maxwelly\Desktop\FrostpunkPack-WG-CORE-3\runtime\wg-core-3'
python tools/validate_worldgen_stack.py --mods-dir "$wg\test-server\mods" --datapack "$wg\test-server\world\datapacks\wg-core-3-still-life.zip"
python -m unittest tools.test_validate_worldgen_stack
```

To reproduce the datapack without changing the approved runtime, build to an
ignored, isolated path and compare its hash with the manifest:

```powershell
python tools/build_still_life_compat.py "$wg\test-server\mods\still-life-0.1.1.jar" runtime/dev-xxx/rebuilt.zip
Get-FileHash runtime/dev-xxx/rebuilt.zip -Algorithm SHA256
```

The expected generated ZIP hash is
`0267fbfa545e1da9d64459483b51c4c96be18f3420affbea039103b94ac2b584`.
The builder rejects any Still Life JAR other than the pinned input hash. Its
ZIP timestamps are fixed to reproduce the deployed artifact byte for byte.
The validator checks local files and embedded mod metadata; it does not launch
Minecraft, prove visual generation, or establish whole modpack compatibility.
