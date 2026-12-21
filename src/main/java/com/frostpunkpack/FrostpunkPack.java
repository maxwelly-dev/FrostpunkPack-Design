package com.frostpunkpack;

import net.neoforged.fml.common.Mod;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.neoforge.registries.DeferredBlock;
import net.neoforged.neoforge.registries.DeferredRegister;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockBehaviour;
import net.neoforged.neoforge.common.NeoForge;
import com.momosoftworks.coldsweat.api.event.core.registry.BlockTempRegisterEvent;
import com.momosoftworks.coldsweat.api.temperature.block_temp.BlockTemp;
import com.momosoftworks.coldsweat.api.util.Temperature;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.state.BlockState;

@Mod(FrostpunkPack.MOD_ID)
public final class FrostpunkPack {
    public static final String MOD_ID = "frostpunkpack";

    private static final DeferredRegister.Blocks BLOCKS = DeferredRegister.createBlocks(MOD_ID);
    public static final DeferredBlock<Block> STATIC_HEAT_TEST = BLOCKS.registerSimpleBlock(
            "static_heat_test", BlockBehaviour.Properties.of().strength(1.0F));
    public static final DeferredBlock<Block> DYNAMIC_HEAT_TEST = BLOCKS.registerBlock(
            "dynamic_heat_test", DynamicHeatTestBlock::new, BlockBehaviour.Properties.of().strength(1.0F));

    public FrostpunkPack(IEventBus modBus) {
        BLOCKS.register(modBus);
        NeoForge.EVENT_BUS.addListener(this::registerBlockTemps);
    }

    private void registerBlockTemps(BlockTempRegisterEvent event) {
        event.register(new BlockTemp(DYNAMIC_HEAT_TEST.get()) {
            @Override
            public double getTemperature(Level level, LivingEntity entity, BlockState state, BlockPos pos, double distance) {
                return state.getValue(DynamicHeatTestBlock.ACTIVE)
                        ? Temperature.convert(10, Temperature.Units.F, Temperature.Units.MC, true)
                        : 0;
            }

            @Override
            public double getRange(LivingEntity entity, Level level, BlockPos pos, BlockState state) {
                return 5;
            }

            @Override
            public double getMaxEffect(LivingEntity entity, Level level, BlockPos pos, BlockState state) {
                return Temperature.convert(20, Temperature.Units.F, Temperature.Units.MC, true);
            }

            @Override
            public boolean fades(LivingEntity entity, Level level, BlockPos pos, BlockState state) {
                return true;
            }
        });
    }
}
