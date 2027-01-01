package cbcviewfinder.mixin;

import cbcviewfinder.CbcViewfinder;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlock;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/** Notes the direction a viewfinder gets when placed, to tell later whether a player has turned it. */
@Mixin(ViewFinderBlock.class)
public abstract class ViewFinderBlockMixin {
    @Inject(method = "setPlacedBy", at = @At("TAIL"))
    private void cbcviewfinder$notePlacedAim(Level level, BlockPos pos, BlockState state, LivingEntity placer, ItemStack stack, CallbackInfo ci) {
        BlockEntity be = level.getBlockEntity(pos);
        if (be == null || level.isClientSide) return;
        be.getPersistentData().put(CbcViewfinder.PLACED_AIM, be.saveWithoutMetadata(level.registryAccess()).get("orientation"));
        be.setChanged();
    }
}
