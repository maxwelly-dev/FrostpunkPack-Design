package probe;
import com.mojang.serialization.JsonOps;
import java.nio.file.Files;
import java.nio.file.Path;
import net.minecraft.resources.RegistryOps;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.MinecraftServer;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.levelgen.NoiseBasedChunkGenerator;
import net.minecraft.world.level.levelgen.NoiseGeneratorSettings;
import net.minecraft.world.level.levelgen.SurfaceRules;
import net.minecraft.world.level.biome.BiomeSource;
import net.neoforged.fml.common.Mod;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.server.ServerStartedEvent;
@Mod("wgcore01cprobe")
public class Probe {
 public Probe() { NeoForge.EVENT_BUS.addListener(this::started); }
 private void started(ServerStartedEvent event) {
  try {
   MinecraftServer server = event.getServer();
   var generator = server.getLevel(Level.OVERWORLD).getChunkSource().getGenerator();
   var ops = RegistryOps.create(JsonOps.INSTANCE, server.registryAccess());
   Files.writeString(Path.of("effective-generator.json"), generator.getClass().getName() + "\n" + NoiseBasedChunkGenerator.CODEC.codec().encodeStart(ops, (NoiseBasedChunkGenerator) generator).getOrThrow());
   var noise = ((NoiseBasedChunkGenerator) generator).generatorSettings();
   Files.writeString(Path.of("effective-noise.json"), noise.unwrapKey().map(Object::toString).orElse("unkeyed") + "\n" + NoiseGeneratorSettings.DIRECT_CODEC.encodeStart(ops, noise.value()).getOrThrow());
   var rule = noise.value().surfaceRule();
   var rules = (java.util.List<?>) rule.getClass().getMethod("rules").invoke(rule);
   StringBuilder active = new StringBuilder(rule.getClass().getName() + " count=" + rules.size() + "\\n");
   for (Object child : rules) active.append(SurfaceRules.RuleSource.CODEC.encodeStart(ops, (SurfaceRules.RuleSource) child).getOrThrow()).append("\\n");
   Files.writeString(Path.of("effective-surface-rules.txt"), active.toString());
   BiomeSource biome = generator.getBiomeSource();
   Files.writeString(Path.of("effective-biome.json"), biome.getClass().getName() + "\n" + BiomeSource.CODEC.encodeStart(ops, biome).getOrThrow());
   StringBuilder stacks = new StringBuilder();
   for (String id : new String[]{"minecraft:worldgen/noise_settings/overworld.json", "minecraft:worldgen/noise/temperature.json", "minecraft:worldgen/configured_carver/canyon.json", "minecraft:worldgen/configured_carver/cave.json", "minecraft:worldgen/configured_carver/cave_extra_underground.json", "minecraft:dimension/overworld.json", "still_life:worldgen/biome/arctic_river.json", "still_life:worldgen/biome/barren_tundra.json", "still_life:worldgen/biome/lush_tundra.json", "still_life:worldgen/biome/snowy_boreal_alpine_tundra.json", "still_life:worldgen/biome/tundra_river.json", "still_life:worldgen/biome/wooded_tundra.json", "still_life:tags/worldgen/biome/is_still_life.json", "minecraft:tags/worldgen/biome/stronghold_biased_to.json", "still_life:tags/block/kapok_placeable.json"}) {
    stacks.append(id).append('\n');
    for (var resource : server.getResourceManager().getResourceStack(ResourceLocation.parse(id))) stacks.append(resource.sourcePackId()).append('\n');
   }
   Files.writeString(Path.of("resource-stacks.txt"), stacks.toString());
   Files.writeString(Path.of("biome-registry.txt"), server.registryAccess().registryOrThrow(net.minecraft.core.registries.Registries.BIOME).keySet().stream().map(Object::toString).sorted().reduce("", (a,b) -> a + b + "\n"));
   System.out.println("WG_CORE_01C_PROBE_WRITTEN");
  } catch (Exception e) { e.printStackTrace(); }
 }
}
