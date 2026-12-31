package cbcviewfinder.mixin;

import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
import com.simibubi.create.content.contraptions.Contraption;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlock;
import net.mehvahdjukaar.vista.integration.create.CreateCompat;
import net.minecraft.core.BlockPos;
import net.minecraft.core.HolderLookup;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate.StructureBlockInfo;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import rbasamoyai.createbigcannons.cannon_control.contraption.AbstractMountedCannonContraption;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

@Mixin(AbstractMountedCannonContraption.class)
public abstract class MountedCannonMixin extends Contraption {

    /** Cannons on a block mount don't tick their actors, so keep Vista's TV feed linked from here. */
    @Inject(method = "tick", at = @At("TAIL"))
    private void cbcviewfinder$linkFeeds(Level level, PitchOrientedContraptionEntity entity, CallbackInfo ci) {
        if (level.isClientSide) return;
        for (StructureBlockInfo info : this.blocks.values()) {
            if (info.state().getBlock() instanceof ViewFinderBlock) {
                CreateCompat.linkContraptionFeed(level, entity, info.pos(), info.nbt());
            }
        }
    }

    /** CBC keeps its own copy of loaded block entities and saves it over Vista's, losing any aim change. */
    @WrapOperation(method = "readNBT", at = @At(value = "INVOKE",
        target = "Lnet/minecraft/world/level/block/entity/BlockEntity;loadStatic(Lnet/minecraft/core/BlockPos;Lnet/minecraft/world/level/block/state/BlockState;Lnet/minecraft/nbt/CompoundTag;Lnet/minecraft/core/HolderLookup$Provider;)Lnet/minecraft/world/level/block/entity/BlockEntity;"))
    private BlockEntity cbcviewfinder$skipViewfinders(BlockPos pos, BlockState state, CompoundTag tag,
                                                      HolderLookup.Provider registries, Operation<BlockEntity> original) {
        return state.getBlock() instanceof ViewFinderBlock ? null : original.call(pos, state, tag, registries);
    }
}
