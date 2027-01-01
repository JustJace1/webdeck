package cbcviewfinder.mixin;

import cbcviewfinder.CannonReticle;
import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
import net.mehvahdjukaar.vista.api.client.LensOverlayContext;
import net.mehvahdjukaar.vista.api.client.ViewFinderLens;
import net.mehvahdjukaar.vista.client.textures.perspective.LiveFeedTexture;
import net.minecraft.client.gui.GuiGraphics;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;

/** Draws the reticle on TVs. */
@Mixin(LiveFeedTexture.class)
public abstract class LiveFeedTextureMixin {
    @WrapOperation(method = "lambda$drawLensOverlay$0", at = @At(value = "INVOKE",
        target = "Lnet/mehvahdjukaar/vista/api/client/ViewFinderLens;renderOverlay(Lnet/minecraft/client/gui/GuiGraphics;Lnet/mehvahdjukaar/vista/api/client/LensOverlayContext;)V"))
    private static void cbcviewfinder$reticle(ViewFinderLens lens, GuiGraphics graphics, LensOverlayContext ctx, Operation<Void> original) {
        original.call(lens, graphics, ctx);
        CannonReticle.render(graphics, ctx);
    }
}
