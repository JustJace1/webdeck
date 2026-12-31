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
                this.cbcviewfinder$aimAlongBarrel(sidePos.subtract(this.anchor));
                found = true;
            }
        }
        // CBC never starts its actors because cannon blocks have none; ticking an unstarted one crashes.
        if (found) this.startMoving(level);
    }

    /** Points an unlocked viewfinder down the barrel and locks it. A locked one keeps the aim its owner chose. */
    @Unique
    private void cbcviewfinder$aimAlongBarrel(BlockPos local) {
        CompoundTag saved = this.blocks.get(local).nbt();
        if (saved == null || saved.getBoolean("locked") || this.initialOrientation.getAxis().isVertical()) return;
        BlockState state = this.blocks.get(local).state();
        Quaternionf aim = EntityAngles.fromDirection(this.initialOrientation).toQuaternion();
        ViewFinderBlockEntity.saveAimInNBT(saved, state, aim, saved.getInt("zoom"), true);
        // Clients are sent this copy instead of the saved one.
        CompoundTag synced = this.updateTags.get(local);
        if (synced != null) ViewFinderBlockEntity.saveAimInNBT(synced, state, aim, saved.getInt("zoom"), true);
    }
}
