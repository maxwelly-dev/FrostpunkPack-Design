package com.frostpunkpack;

import net.neoforged.fml.common.Mod;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.neoforge.registries.DeferredBlock;
import net.neoforged.neoforge.registries.DeferredRegister;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockBehaviour;

@Mod(FrostpunkPack.MOD_ID)
public final class FrostpunkPack {
    public static final String MOD_ID = "frostpunkpack";

    private static final DeferredRegister.Blocks BLOCKS = DeferredRegister.createBlocks(MOD_ID);
    public static final DeferredBlock<Block> STATIC_HEAT_TEST = BLOCKS.registerSimpleBlock(
            "static_heat_test", BlockBehaviour.Properties.of().strength(1.0F));

    public FrostpunkPack(IEventBus modBus) {
        BLOCKS.register(modBus);
    }
}
