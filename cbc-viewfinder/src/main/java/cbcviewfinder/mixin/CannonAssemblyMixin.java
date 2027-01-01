package cbcviewfinder.mixin;

import cbcviewfinder.CbcViewfinder;
import java.util.HashSet;
import java.util.Set;
import net.mehvahdjukaar.moonlight.api.util.math.EntityAngles;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlockEntity;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.state.BlockState;
import org.joml.Quaternionf;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import rbasamoyai.createbigcannons.cannon_control.contraption.AbstractMountedCannonContraption;
import rbasamoyai.createbigcannons.cannon_control.contraption.MountedAutocannonContraption;
import rbasamoyai.createbigcannons.cannon_control.contraption.MountedBigCannonContraption;

/** Picks up viewfinders along with the cannon when it is assembled. */
@Mixin({MountedBigCannonContraption.class, MountedAutocannonContraption.class})
public abstract class CannonAssemblyMixin extends AbstractMountedCannonContraption {

    @Inject(method = "assemble", at = @At("RETURN"))
    private void cbcviewfinder$takeViewfinders(Level level, BlockPos pos, CallbackInfoReturnable<Boolean> cir) {
        if (!cir.getReturnValueZ()) return;

        Set<BlockPos> cannon = new HashSet<>();
        for (BlockPos local : this.blocks.keySet()) cannon.add(local.offset(this.anchor));

        boolean found = false;
        for (BlockPos cannonPos : cannon) {
            for (Direction side : Direction.values()) {
                // The ends of the barrel have to stay clear for loading and firing.
                if (side.getAxis() == this.initialOrientation.getAxis()) continue;
                BlockPos sidePos = cannonPos.relative(side);
                if (!CbcViewfinder.ridesCannon(level, sidePos, cannon)) continue;
                this.addBlock(level, sidePos, this.capture(level, sidePos));
                this.cbcviewfinder$settleAim(sidePos.subtract(this.anchor));
                found = true;
            }
        }
        // CBC never starts its actors because cannon blocks have none; ticking an unstarted one crashes.
        if (found) this.startMoving(level);
    }

    /** Locks the viewfinder so it turns with the cannon. One nobody has turned or locked is pointed down the barrel. */
    @Unique
    private void cbcviewfinder$settleAim(BlockPos local) {
        CompoundTag saved = this.blocks.get(local).nbt();
        if (saved == null) return;
        BlockState state = this.blocks.get(local).state();
        boolean alongBarrel = !saved.getBoolean("locked") && CbcViewfinder.neverTurned(saved) && !this.initialOrientation.getAxis().isVertical();
        // Clients are sent the second copy instead of the saved one.
        for (CompoundTag tag : new CompoundTag[] {saved, this.updateTags.get(local)}) {
            if (tag == null) continue;
            tag.putBoolean("locked", true);
            // Only the first assembly may re-aim it; from then on even the original direction is the player's choice.
            tag.getCompound("NeoForgeData").remove(CbcViewfinder.PLACED_AIM);
            if (!alongBarrel) continue;
            Quaternionf aim = EntityAngles.fromDirection(this.initialOrientation).toQuaternion();
            ViewFinderBlockEntity.saveAimInNBT(tag, state, aim, saved.getInt("zoom"), true);
        }
    }
}
