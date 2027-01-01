package cbcsightcassette.mixin;

import net.minecraft.core.BlockPos;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Accessor;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

@Mixin(PitchOrientedContraptionEntity.class)
public interface ControllerPosAccessor {
    /** The mount's position; null on a carriage. */
    @Accessor("controllerPos")
    BlockPos cbcsightcassette$controllerPos();
}
