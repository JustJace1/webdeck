package cbcsightcassette.mixin;

import cbcsightcassette.SightCassetteItem;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** Lets a sight cassette be linked by clicking an assembled cannon. */
@Mixin(PitchOrientedContraptionEntity.class)
public abstract class CannonClickMixin {
    @Inject(method = "handlePlayerInteraction", at = @At("HEAD"), cancellable = true)
    private void cbcsightcassette$link(Player player, BlockPos localPos, Direction side, InteractionHand hand, CallbackInfoReturnable<Boolean> cir) {
        ItemStack stack = player.getItemInHand(hand);
        if (stack.getItem() instanceof SightCassetteItem) {
            cir.setReturnValue(SightCassetteItem.clickCannon(player, stack, (PitchOrientedContraptionEntity) (Object) this));
        }
    }
}
