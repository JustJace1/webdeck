package cbcsightcassette.client;

import cbcsightcassette.CbcSightCassette;
import com.mojang.blaze3d.systems.RenderSystem;
import net.mehvahdjukaar.vista.api.VistaClientApi;
import net.mehvahdjukaar.vista.api.client.LensOverlayContext;
import net.mehvahdjukaar.vista.api.client.ViewFinderLens;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.renderer.RenderType;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.item.ItemStack;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.fml.event.lifecycle.FMLClientSetupEvent;

/** Draws the round sight and its crosshair over the TV picture, like CBC Optics does when you look through the sight. */
@EventBusSubscriber(value = Dist.CLIENT, modid = CbcSightCassette.ID, bus = EventBusSubscriber.Bus.MOD)
public class SightLens extends ViewFinderLens {
    private static final ResourceLocation SIGHT = ResourceLocation.fromNamespaceAndPath(CbcSightCassette.ID, "textures/gui/tv_sight.png");
    private static final int BLACK = 0xFF000000;

    @SubscribeEvent
    public static void setup(FMLClientSetupEvent event) {
        event.enqueueWork(() -> VistaClientApi.registerLens(new SightLens()));
    }

    @Override
    public boolean isFor(ItemStack stack) { return stack.is(CbcSightCassette.SIGHT_CASSETTE); }

    @Override
    public ResourceLocation getPostShader(ItemStack stack) { return null; }

    @Override
    public void renderOverlay(GuiGraphics graphics, LensOverlayContext ctx) {
        int w = ctx.width(), h = ctx.height(), size = Math.min(w, h), x = (w - size) / 2, y = (h - size) / 2;
        // Joined TVs can be wider or taller than the sight.
        graphics.fill(RenderType.guiOverlay(), 0, 0, x, h, BLACK);
        graphics.fill(RenderType.guiOverlay(), x + size, 0, w, h, BLACK);
        graphics.fill(RenderType.guiOverlay(), x, 0, x + size, y, BLACK);
        graphics.fill(RenderType.guiOverlay(), x, y + size, x + size, h, BLACK);
        graphics.flush();
        RenderSystem.disableDepthTest();
        RenderSystem.enableBlend();
        RenderSystem.defaultBlendFunc();
        graphics.blit(SIGHT, x, y, size, size, 0, 0, 96, 96, 96, 96);
        RenderSystem.disableBlend();
        RenderSystem.enableDepthTest();
    }
}
