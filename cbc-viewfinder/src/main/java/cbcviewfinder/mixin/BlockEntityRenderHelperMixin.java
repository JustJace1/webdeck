package cbcviewfinder.mixin;

import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
import com.simibubi.create.foundation.render.BlockEntityRenderHelper;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlockEntity;
import net.mehvahdjukaar.vista.integration.create.ContraptionReferenceFrame;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.entity.BlockEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;

/**
 * Once a moving viewfinder has been looked through or shown on a TV, Vista reports its position in the world, but
 * Create draws at the position inside the contraption. Without this the viewfinder's model disappears.
 */
@Mixin(BlockEntityRenderHelper.class)
public abstract class BlockEntityRenderHelperMixin {
    @WrapOperation(method = "renderBlockEntities", at = @At(value = "INVOKE",
        target = "Lnet/minecraft/world/level/block/entity/BlockEntity;getBlockPos()Lnet/minecraft/core/BlockPos;"))
    private static BlockPos cbcviewfinder$localPos(BlockEntity be, Operation<BlockPos> original) {
        return be instanceof ViewFinderBlockEntity vf && vf.getReferenceFrame() instanceof ContraptionReferenceFrame frame
            ? frame.localPos() : original.call(be);
    }
}
