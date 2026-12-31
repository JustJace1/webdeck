package cbcviewfinder.mixin;

import com.llamalad7.mixinextras.injector.v2.WrapWithCondition;
import net.mehvahdjukaar.vista.client.ViewFinderController;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlockEntity;
import net.mehvahdjukaar.vista.integration.create.ContraptionReferenceFrame;
import net.minecraft.client.Camera;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.BlockGetter;
import org.joml.Quaternionf;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** While you look through a locked viewfinder on a cannon, the view turns with the barrel. */
@Mixin(ViewFinderController.class)
public abstract class ViewFinderControllerMixin {
    @Shadow protected static ViewFinderBlockEntity viewFinder;
    @Shadow private static boolean snapToFinderRotation;

    @Unique
    private static boolean cbcviewfinder$followsCannon() {
        return viewFinder != null && viewFinder.isLocked()
            && viewFinder.getReferenceFrame() instanceof ContraptionReferenceFrame frame
            && frame.contraption() instanceof PitchOrientedContraptionEntity;
    }

    @Inject(method = "setupCamera", at = @At("HEAD"))
    private static void cbcviewfinder$follow(Camera camera, BlockGetter level, Entity entity, boolean detached,
                                             boolean reverse, float partialTick, CallbackInfoReturnable<Boolean> cir) {
        if (cbcviewfinder$followsCannon()) snapToFinderRotation = true;
    }

    /** Vista would otherwise re-aim the viewfinder to hold the view still in the world. */
    @WrapWithCondition(method = "setupCamera", at = @At(value = "INVOKE",
        target = "Lnet/mehvahdjukaar/vista/common/view_finder/ViewFinderBlockEntity;setWorldOrientation(Lorg/joml/Quaternionf;)V"))
    private static boolean cbcviewfinder$keepAim(ViewFinderBlockEntity finder, Quaternionf rotation) {
        return !cbcviewfinder$followsCannon();
    }
}
