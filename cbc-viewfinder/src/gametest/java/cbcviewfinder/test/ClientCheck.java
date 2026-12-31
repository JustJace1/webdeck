package cbcviewfinder.test;

import com.mojang.logging.LogUtils;
import java.util.function.Consumer;
import net.mehvahdjukaar.vista.client.ViewFinderController;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlockEntity;
import net.mehvahdjukaar.vista.integration.create.ContraptionReferenceFrame;
import net.minecraft.client.Minecraft;
import net.minecraft.client.Screenshot;
import net.minecraft.client.gui.screens.TitleScreen;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.Registries;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.Difficulty;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.level.GameRules;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.LevelSettings;
import net.minecraft.world.level.WorldDataConfiguration;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.levelgen.WorldOptions;
import net.minecraft.world.level.levelgen.presets.WorldPresets;
import net.minecraft.world.phys.Vec3;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import org.joml.Vector3f;
import org.slf4j.Logger;
import rbasamoyai.createbigcannons.cannon_control.cannon_mount.CannonMountBlockEntity;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** Run with -Dcbcviewfinder.clientCheck=true: builds a cannon in a new world, looks through its viewfinder and quits. */
@EventBusSubscriber(value = Dist.CLIENT, modid = "cbcviewfinder")
public class ClientCheck {
    private static final Logger LOG = LogUtils.getLogger();
    private static final boolean ON = Boolean.getBoolean("cbcviewfinder.clientCheck");
    private static final BlockPos MOUNT = new BlockPos(0, -58, 0);
    private static final BlockPos LOCAL = BlockPos.ZERO.above();
    private static int step, wait, age;

    @SubscribeEvent
    public static void tick(ClientTickEvent.Post event) {
        if (!ON) return;
        Minecraft mc = Minecraft.getInstance();
        if (++age > 6000) { LOG.error("CLIENTCHECK FAIL timeout at step {}", step); mc.stop(); return; }
        if (wait-- > 0) return;
        try {
            run(mc);
        } catch (Throwable t) {
            LOG.error("CLIENTCHECK FAIL at step " + step, t);
            mc.stop();
        }
    }

    private static void next(int ticks) { step++; wait = ticks; }

    private static void run(Minecraft mc) {
        switch (step) {
            case 0 -> {
                if (!(mc.screen instanceof TitleScreen) || mc.getOverlay() != null) return;
                next(0);
                mc.createWorldOpenFlows().createFreshLevel("check" + System.currentTimeMillis(),
                    new LevelSettings("check", GameType.CREATIVE, false, Difficulty.PEACEFUL, true, new GameRules(), WorldDataConfiguration.DEFAULT),
                    new WorldOptions(1, false, false),
                    r -> r.registryOrThrow(Registries.WORLD_PRESET).getHolderOrThrow(WorldPresets.FLAT).value().createWorldDimensions(), mc.screen);
            }
            case 1 -> {
                if (mc.level == null || mc.player == null || mc.screen != null) return;
                server(mc, sl -> {
                    ServerPlayer p = sl.players().get(0);
                    p.getAbilities().flying = true;
                    p.onUpdateAbilities();
                    p.teleportTo(sl, 5, -55, 6, 140, 20);
                    ViewfinderTests.buildAt(sl, MOUNT, Direction.EAST);
                    for (int i = 0; i < 5; i++) sl.setBlockAndUpdate(new BlockPos(20, -60 + i, 0), Blocks.RED_WOOL.defaultBlockState());
                });
                next(60);
            }
            case 2 -> { shot(mc, "1-built"); server(mc, sl -> sl.setBlockAndUpdate(MOUNT.west(), Blocks.REDSTONE_BLOCK.defaultBlockState())); next(40); }
            case 3 -> {
                check(finder(mc) != null, "client has no viewfinder on the cannon");
                near(finder(mc).getGlobalFacing(1), cannon(mc), "aim on client");
                server(mc, sl -> aim(sl, 30, 15));
                next(40);
            }
            case 4 -> {
                shot(mc, "2-turned");
                check(cannon(mc).handlePlayerInteraction(mc.player, LOCAL, Direction.UP, InteractionHand.MAIN_HAND), "click ignored");
                check(ViewFinderController.isActive(), "did not start viewing");
                server(mc, sl -> aim(sl, 0, 0));
                next(40);
            }
            case 5 -> {
                shot(mc, "3-view-level");
                viewFollows(mc);
                server(mc, sl -> aim(sl, 50, 25));
                next(40);
            }
            case 6 -> { shot(mc, "4-view-turned"); viewFollows(mc); near(finder(mc).getGlobalFacing(1), cannon(mc), "aim after viewing"); ViewFinderController.stopControlling(); next(20); }
            case 7 -> { shot(mc, "5-after-viewing"); next(5); }
            default -> { LOG.info("CLIENTCHECK PASS"); mc.stop(); }
        }
    }

    private static void aim(ServerLevel sl, float yaw, float pitch) {
        CannonMountBlockEntity mount = (CannonMountBlockEntity) sl.getBlockEntity(MOUNT);
        mount.setYaw(Direction.EAST.toYRot() + yaw);
        mount.setPitch(pitch);
        mount.sendData();
    }

    private static void server(Minecraft mc, Consumer<ServerLevel> task) {
        var s = mc.getSingleplayerServer();
        s.execute(() -> task.accept(s.overworld()));
    }

    private static PitchOrientedContraptionEntity cannon(Minecraft mc) {
        PitchOrientedContraptionEntity e = ((CannonMountBlockEntity) mc.level.getBlockEntity(MOUNT)).getContraption();
        check(e != null, "no cannon on client");
        return e;
    }

    private static ViewFinderBlockEntity finder(Minecraft mc) {
        ViewFinderBlockEntity vf = (ViewFinderBlockEntity) cannon(mc).getContraption().getBlockEntityClientSide(LOCAL);
        if (vf != null) vf.setReferenceFrame(new ContraptionReferenceFrame(cannon(mc), LOCAL));
        return vf;
    }

    private static void viewFollows(Minecraft mc) {
        near(new Vector3f(mc.gameRenderer.getMainCamera().getLookVector()), cannon(mc), "camera");
    }

    private static void near(Vector3f got, PitchOrientedContraptionEntity cannon, String what) {
        Vec3 barrel = cannon.applyRotation(new Vec3(1, 0, 0), 1);
        LOG.info("CLIENTCHECK {} {} barrel {}", what, got, barrel);
        check(got.distance(barrel.toVector3f()) < 0.02, what + " is off the barrel");
    }

    private static void shot(Minecraft mc, String name) {
        Screenshot.grab(mc.gameDirectory, name + ".png", mc.getMainRenderTarget(), c -> {});
    }

    private static void check(boolean ok, String what) { if (!ok) throw new IllegalStateException(what); }
}
