package cbcviewfinder;

import net.mehvahdjukaar.vista.api.client.LensOverlayContext;
import net.mehvahdjukaar.vista.integration.create.ContraptionReferenceFrame;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.renderer.RenderType;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.CollisionContext;
import org.joml.Quaternionf;
import org.joml.Vector3f;
import rbasamoyai.createbigcannons.cannon_control.contraption.AbstractMountedCannonContraption;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** Marks the spot a straight line out of the barrel would hit. It does not allow for the shot dropping. */
public class CannonReticle {
    private static final double RANGE = 512;
    private static final int COLOR = 0xFFFF4040, OUTLINE = 0xA0000000;

    public static void render(GuiGraphics graphics, LensOverlayContext ctx) {
        if (!CbcViewfinder.RETICLE.get()
            || !(ctx.tile().getReferenceFrame() instanceof ContraptionReferenceFrame frame)
            || !(frame.contraption() instanceof PitchOrientedContraptionEntity cannon)
            || !(cannon.getContraption() instanceof AbstractMountedCannonContraption contraption)) return;

        float partialTick = Minecraft.getInstance().getTimer().getGameTimeDeltaPartialTick(true);
        Vec3 target = target(cannon, contraption, partialTick);
        Vector3f view = target.subtract(ctx.eye()).toVector3f().rotate(ctx.cameraRot().conjugate(new Quaternionf()));
        if (view.z >= 0) return;
        float focal = ctx.height() / 2f / (float) Math.tan(Math.toRadians(ctx.fov()) / 2);
        float x = ctx.width() / 2f - view.x / view.z * focal;
        float y = ctx.height() / 2f + view.y / view.z * focal;

        graphics.pose().pushPose();
        graphics.pose().translate(x - 0.5f, y - 0.5f, 0);
        int gap = Math.max(2, ctx.height() / 60), end = gap + Math.max(4, ctx.height() / 24);
        cross(graphics, gap - 1, end + 1, 1, OUTLINE);
        cross(graphics, gap, end, 0, COLOR);
        graphics.pose().popPose();
        graphics.flush();
    }

    private static Vec3 target(PitchOrientedContraptionEntity cannon, AbstractMountedCannonContraption contraption, float partialTick) {
        Direction forward = contraption.initialOrientation();
        BlockPos muzzle = BlockPos.ZERO;
        while (contraption.getBlocks().containsKey(muzzle.relative(forward))) muzzle = muzzle.relative(forward);
        Vec3 from = cannon.toGlobalVector(Vec3.atCenterOf(muzzle), partialTick);
        Vec3 to = from.add(cannon.applyRotation(Vec3.atLowerCornerOf(forward.getNormal()), partialTick).scale(RANGE));
        return cannon.level().clip(new ClipContext(from, to, ClipContext.Block.COLLIDER, ClipContext.Fluid.NONE,
            CollisionContext.empty())).getLocation();
    }

    /** A centre dot and four arms, each one pixel wide plus {@code grow} on both sides. */
    private static void cross(GuiGraphics g, int from, int to, int grow, int color) {
        int a = -grow, b = 1 + grow;
        g.fill(RenderType.guiOverlay(), a, a, b, b, color);
        g.fill(RenderType.guiOverlay(), from + 1, a, to + 1, b, color);
        g.fill(RenderType.guiOverlay(), -to, a, -from, b, color);
        g.fill(RenderType.guiOverlay(), a, from + 1, b, to + 1, color);
        g.fill(RenderType.guiOverlay(), a, -to, b, -from, color);
    }
}
