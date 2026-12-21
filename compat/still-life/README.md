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
