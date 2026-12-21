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
   for (String id : new String[]{"minecraft:worldgen/noise_settings/overworld.json", "minecraft:dimension/overworld.json"}) {
    stacks.append(id).append('\n');
    for (var resource : server.getResourceManager().getResourceStack(ResourceLocation.parse(id))) stacks.append(resource.sourcePackId()).append('\n');
   }
   Files.writeString(Path.of("resource-stacks.txt"), stacks.toString());
   System.out.println("WG_CORE_01C_PROBE_WRITTEN");
  } catch (Exception e) { e.printStackTrace(); }
 }
}

