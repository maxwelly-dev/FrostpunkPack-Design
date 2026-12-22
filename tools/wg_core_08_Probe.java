package probe;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.levelgen.Heightmap;
import net.neoforged.fml.common.Mod;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.server.ServerStartedEvent;

/** Server-thread survey of the pinned Variant B world. Output stays in the runtime. */
@Mod("wgcore01cprobe")
public class Probe {
    private record Sample(int x, int z, int y, String biome, String origin) {}
    private static final int RADIUS = 8192;
    private static final int COARSE_STEP = 512;
    private static final int FINE_STEP = 64;
    private static final int FINE_RADIUS = 512;
    private static final int REFINEMENT_WINDOWS = 12;
    private static final int PATCH_CHUNK_RADIUS = 2;

    public Probe() { NeoForge.EVENT_BUS.addListener(this::started); }

    private static String csv(List<Sample> samples) {
        StringBuilder text = new StringBuilder("x,z,base_y,biome,origin\n");
        for (Sample s : samples) text.append(s.x).append(',').append(s.z).append(',')
            .append(s.y).append(',').append(s.biome).append(',').append(s.origin).append('\n');
        return text.toString();
    }

    private static Sample sample(ServerLevel level, int x, int z, String origin) {
        var source = level.getChunkSource();
        var generator = source.getGenerator();
        var state = source.randomState();
        int y = generator.getBaseHeight(x, z, Heightmap.Types.OCEAN_FLOOR_WG, level, state);
        String biome = generator.getBiomeSource().getNoiseBiome(x >> 2, (y - 1) >> 2, z >> 2, state.sampler())
            .unwrapKey().map(key -> key.location().toString()).orElse("unkeyed");
        return new Sample(x, z, y, biome, origin);
    }

    private static boolean separated(List<Sample> selected, Sample candidate, int distance) {
        return selected.stream().allMatch(s -> Math.abs(s.x - candidate.x) >= distance || Math.abs(s.z - candidate.z) >= distance);
    }

    private static Sample first(List<Sample> sorted, List<Sample> selected, java.util.function.Predicate<Sample> filter, int distance) {
        return sorted.stream().filter(filter).filter(s -> separated(selected, s, distance)).findFirst().orElse(null);
    }

    private void started(ServerStartedEvent event) {
        try {
            ServerLevel level = event.getServer().getLevel(Level.OVERWORLD);
            String[] ids = {
                "minecraft:worldgen/noise_settings/overworld.json",
                "minecraft:worldgen/noise/temperature.json",
                "minecraft:worldgen/configured_carver/canyon.json",
                "minecraft:worldgen/configured_carver/cave.json",
                "minecraft:worldgen/configured_carver/cave_extra_underground.json"
            };
            StringBuilder owners = new StringBuilder();
            for (String id : ids) {
                var stack = event.getServer().getResourceManager().getResourceStack(ResourceLocation.parse(id));
                String last = stack.isEmpty() ? "missing" : stack.getLast().sourcePackId();
                owners.append(id).append(',').append(last).append('\n');
                if (!"file/wg-core-07-still-life-priority.zip".equals(last))
                    throw new IllegalStateException("Variant B priority missing at " + id + ": " + last);
            }
            Files.writeString(Path.of("wg-core-08-priority.csv"), owners.toString());

            List<Sample> coarse = new ArrayList<>();
            for (int x = -RADIUS; x <= RADIUS; x += COARSE_STEP)
                for (int z = -RADIUS; z <= RADIUS; z += COARSE_STEP)
                    coarse.add(sample(level, x, z, "coarse"));
            Files.writeString(Path.of("wg-core-08-coarse.csv"), csv(coarse));

            List<Sample> centers = new ArrayList<>();
            List<Sample> high = new ArrayList<>(coarse);
            high.sort(Comparator.comparingInt(Sample::y).reversed());
            for (Sample s : high) {
                if (centers.size() == 10) break;
                if (separated(centers, s, 1536)) centers.add(s);
            }
            List<Sample> low = new ArrayList<>(coarse);
            low.sort(Comparator.comparingInt(Sample::y));
            for (Sample s : low) {
                if (centers.size() == REFINEMENT_WINDOWS) break;
                if (separated(centers, s, 1536)) centers.add(s);
            }
            if (centers.size() != REFINEMENT_WINDOWS) throw new IllegalStateException("refinement center shortfall");
            Files.writeString(Path.of("wg-core-08-centers.csv"), csv(centers));

            List<Sample> fine = new ArrayList<>();
            Map<Long, Sample> unique = new HashMap<>();
            for (int i = 0; i < centers.size(); i++) {
                Sample center = centers.get(i);
                for (int dx = -FINE_RADIUS; dx <= FINE_RADIUS; dx += FINE_STEP)
                    for (int dz = -FINE_RADIUS; dz <= FINE_RADIUS; dz += FINE_STEP) {
                        int x = center.x + dx, z = center.z + dz;
                        if (Math.abs(x) > RADIUS || Math.abs(z) > RADIUS) continue;
                        long key = ((long)x << 32) ^ (z & 0xffffffffL);
                        Sample s = unique.get(key);
                        if (s == null) {
                            s = sample(level, x, z, "refine-" + i);
                            unique.put(key, s);
                            fine.add(s);
                        }
                    }
            }
            Files.writeString(Path.of("wg-core-08-fine.csv"), csv(fine));

            List<Sample> candidates = new ArrayList<>();
            List<Sample> descending = new ArrayList<>(fine);
            descending.sort(Comparator.comparingInt(Sample::y).reversed());
            Sample peak = first(descending, candidates, s -> true, 256);
            if (peak != null) candidates.add(peak);
            Sample forest = first(descending, candidates,
                s -> s.biome.contains("forest") || s.biome.contains("taiga") || s.biome.contains("wooded"), 256);
            if (forest != null) candidates.add(forest);
            Sample barren = first(descending, candidates,
                s -> s.biome.contains("barren") || s.biome.contains("tundra") || s.biome.contains("alpine"), 256);
            if (barren != null) candidates.add(barren);
            // Low, dry candidate within a refined highland window: valley/settlement lead.
            List<Sample> ascending = new ArrayList<>(fine);
            ascending.sort(Comparator.comparingInt(Sample::y));
            Map<String, Integer> windowMax = new HashMap<>();
            for (Sample s : fine) windowMax.merge(s.origin, s.y, Math::max);
            Sample valley = first(ascending, candidates,
                s -> s.y > 68 && windowMax.get(s.origin) - s.y >= 48, 256);
            if (valley != null) candidates.add(valley);
            for (Sample s : descending) {
                if (candidates.size() == 4) break;
                if (separated(candidates, s, 512)) candidates.add(s);
            }
            Files.writeString(Path.of("wg-core-08-candidates.csv"), csv(candidates));

            StringBuilder actual = new StringBuilder("candidate,x,z,ocean_floor_y,world_surface_y,biome,floor_block,top_block\n");
            for (int i = 0; i < candidates.size(); i++) {
                Sample s = candidates.get(i);
                int cx = Math.floorDiv(s.x, 16), cz = Math.floorDiv(s.z, 16);
                for (int dx = -PATCH_CHUNK_RADIUS; dx <= PATCH_CHUNK_RADIUS; dx++)
                    for (int dz = -PATCH_CHUNK_RADIUS; dz <= PATCH_CHUNK_RADIUS; dz++)
                        level.getChunk(cx + dx, cz + dz);
                for (int x = (cx - PATCH_CHUNK_RADIUS) * 16; x < (cx + PATCH_CHUNK_RADIUS + 1) * 16; x += 4)
                    for (int z = (cz - PATCH_CHUNK_RADIUS) * 16; z < (cz + PATCH_CHUNK_RADIUS + 1) * 16; z += 4) {
                        int ground = level.getHeight(Heightmap.Types.OCEAN_FLOOR, x, z);
                        int surface = level.getHeight(Heightmap.Types.WORLD_SURFACE, x, z);
                        String biome = level.getBiome(new BlockPos(x, ground - 1, z)).unwrapKey()
                            .map(key -> key.location().toString()).orElse("unkeyed");
                        String floorBlock = level.getBlockState(new BlockPos(x, ground - 1, z)).getBlock().toString();
                        String topBlock = level.getBlockState(new BlockPos(x, surface - 1, z)).getBlock().toString();
                        actual.append(i).append(',').append(x).append(',').append(z).append(',')
                            .append(ground).append(',').append(surface).append(',').append(biome).append(',')
                            .append(floorBlock).append(',').append(topBlock).append('\n');
                    }
            }
            Files.writeString(Path.of("wg-core-08-actual.csv"), actual.toString());
            Files.writeString(Path.of("wg-core-08-done.txt"), "coarse=" + coarse.size() + " fine=" + fine.size()
                + " requested_chunks=" + (candidates.size() * 25) + "\n");
            System.out.println("WG_CORE_08_SURVEY_WRITTEN");
        } catch (Exception e) {
            e.printStackTrace();
            try { Files.writeString(Path.of("wg-core-08-error.txt"), e.toString()); } catch (Exception ignored) {}
        }
    }
}
