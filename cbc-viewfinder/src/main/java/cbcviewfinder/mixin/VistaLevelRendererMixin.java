package cbcviewfinder.mixin;

import com.llamalad7.mixinextras.injector.ModifyExpressionValue;
import com.simibubi.create.foundation.virtualWorld.VirtualRenderWorld;
import net.mehvahdjukaar.vista.client.renderer.VistaLevelRenderer;
import net.minecraft.client.Minecraft;
import net.minecraft.world.level.Level;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;

/**
 * A moving viewfinder's block entity lives in Create's private render world. Vista only draws feeds from the player's
 * own world, so without this TVs freeze on the last picture from before the cannon was assembled.
 */
@Mixin(VistaLevelRenderer.class)
public abstract class VistaLevelRendererMixin {
    @ModifyExpressionValue(method = {"render*", "setupSceneCamera"}, require = 2, at = @At(value = "INVOKE",
        target = "getLevel()Lnet/minecraft/world/level/Level;"))
    private static Level cbcviewfinder$realLevel(Level level) {
        return level instanceof VirtualRenderWorld ? Minecraft.getInstance().level : level;
    }
}
