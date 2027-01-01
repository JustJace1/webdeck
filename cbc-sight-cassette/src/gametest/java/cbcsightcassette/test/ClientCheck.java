package cbcsightcassette.test;

import cbcsightcassette.CbcSightCassette;
import cbcsightcassette.SightLocation;
import cbcsightcassette.client.SightCamera;
import com.lememz.cbcoptics.attachment.CameraState;
import com.lememz.cbcoptics.block.SightBlock;
import com.lememz.cbcoptics.init.CBCOpticsAttachments;
import com.mojang.logging.LogUtils;
import java.util.Optional;
import java.util.function.Consumer;
import net.mehvahdjukaar.vista.VistaMod;
import net.mehvahdjukaar.vista.common.tv.PowerState;
import net.mehvahdjukaar.vista.common.tv.TVBlock;
import net.mehvahdjukaar.vista.common.tv.TVBlockEntity;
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
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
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

/** Run with -Dcbcsightcassette.clientCheck=true: links a cannon sight to a TV in a new world, compares it with CBC Optics and quits. */
@EventBusSubscriber(value = Dist.CLIENT, modid = "cbcsightcassette")
public class ClientCheck {
    private static final Logger LOG = LogUtils.getLogger();
    private static final boolean ON = Boolean.getBoolean("cbcsightcassette.clientCheck");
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
                    p.teleportTo(sl, 0.5, -60, -9.8, 180, 0);
                    SightCassetteTests.mount(sl, MOUNT);
                    SightCassetteTests.bigCannon(sl, MOUNT.above(2));
                    sl.setBlockAndUpdate(MOUNT.above(3), SightCassetteTests.sight(false));
                    tower(sl, new BlockPos(20, -60, 0), Blocks.RED_WOOL);
                    tower(sl, new BlockPos(0, -60, 20), Blocks.BLUE_WOOL);
                    BlockPos tv = new BlockPos(0, -59, -12);
                    sl.setBlockAndUpdate(tv.below(), Blocks.REDSTONE_BLOCK.defaultBlockState());
                    sl.setBlockAndUpdate(tv, VistaMod.TV.get().defaultBlockState()
                        .setValue(BlockStateProperties.HORIZONTAL_FACING, Direction.SOUTH).setValue(TVBlock.POWER_STATE, PowerState.direct(true)));
                    power(sl, true);
                });
                next(60);
            }
            case 2 -> {
                // The client only asks the server; the server links the cassette in the player's hand.
                server(mc, sl -> {
                    ServerPlayer p = sl.players().get(0);
                    p.setItemInHand(InteractionHand.MAIN_HAND, CbcSightCassette.SIGHT_CASSETTE.toStack());
                    ((CannonMountBlockEntity) sl.getBlockEntity(MOUNT)).getContraption()
                        .handlePlayerInteraction(p, LOCAL, Direction.UP, InteractionHand.MAIN_HAND);
                    TVBlockEntity be = (TVBlockEntity) sl.getBlockEntity(new BlockPos(0, -59, -12));
                    be.setItem(0, p.getMainHandItem().copy());
                    be.setChanged();
                    sl.sendBlockUpdated(be.getBlockPos(), be.getBlockState(), be.getBlockState(), 3);
                });
                next(100);
            }
            case 3 -> { shot(mc, "1-east"); sameAsOptics(mc); server(mc, sl -> aim(sl, 90, 0)); next(60); }
            case 4 -> { shot(mc, "2-south"); sameAsOptics(mc); server(mc, sl -> aim(sl, 35, 20)); next(40); }
            case 5 -> { sameAsOptics(mc); server(mc, sl -> power(sl, false)); next(60); }
            case 6 -> { shot(mc, "3-taken-apart"); server(mc, sl -> power(sl, true)); next(80); }
            case 7 -> {
                shot(mc, "4-reassembled");
                sameAsOptics(mc);
                mc.player.setData(CBCOpticsAttachments.CAMERA_STATE, Optional.of(new CameraState(cannon(mc), LOCAL)));
                next(20);
            }
            case 8 -> { shot(mc, "5-optics-own-view"); mc.player.setData(CBCOpticsAttachments.CAMERA_STATE, Optional.empty()); server(mc, ClientCheck::buildAll); next(20); }
            case 9 -> { server(mc, sl -> eachCannon((pos, muzzle, looking) -> sl.setBlockAndUpdate(pos.relative(muzzle.getOpposite()), Blocks.REDSTONE_BLOCK.defaultBlockState()))); next(40); }
            case 10 -> {
                server(mc, sl -> eachCannon((pos, muzzle, looking) -> {
                    CannonMountBlockEntity mount = (CannonMountBlockEntity) sl.getBlockEntity(pos);
                    mount.setYaw(muzzle.toYRot() + 35);
                    mount.setPitch(20);
                    mount.sendData();
                }));
                next(40);
            }
            case 11 -> {
                int[] wrong = new int[1];
                eachCannon((pos, muzzle, looking) -> {
                    PitchOrientedContraptionEntity cannon = ((CannonMountBlockEntity) mc.level.getBlockEntity(pos)).getContraption();
                    check(cannon != null, "no cannon facing " + muzzle);
                    SightCamera camera = SightCamera.find(SightLocation.of(cannon));
                    Vector3f rot = new CameraState(cannon, LOCAL).calculateRotation();
                    Vector3f want = Vec3.directionFromRotation(rot.x, rot.y).toVector3f();
                    Vector3f wantUp = Vec3.directionFromRotation(rot.x - 90, rot.y).toVector3f();
                    Vector3f up = camera.getWorldOrientation(1).transform(new Vector3f(0, 1, 0));
                    float off = (float) Math.toDegrees(camera.getGlobalFacing(1).angle(want)), roll = (float) Math.toDegrees(up.angle(wantUp));
                    LOG.info("CLIENTCHECK cannon {} sight {}: off by {} degrees, tilted {}", muzzle, looking, off, roll);
                    if (off > 0.5 || roll > 0.5) wrong[0]++;
                });
                check(wrong[0] == 0, wrong[0] + " sights are rotated");
                next(5);
            }
            default -> { LOG.info("CLIENTCHECK PASS"); mc.stop(); }
        }
    }

    private interface CannonTask { void run(BlockPos mount, Direction muzzle, Direction looking); }

    /** Every way a cannon and the sight on top of it can face. */
    private static void eachCannon(CannonTask task) {
        for (Direction muzzle : Direction.Plane.HORIZONTAL) for (Direction looking : Direction.Plane.HORIZONTAL)
            task.run(new BlockPos(-30 + 12 * muzzle.get2DDataValue(), -58, -30 - 12 * looking.get2DDataValue()), muzzle, looking);
    }

    private static void buildAll(ServerLevel sl) {
        eachCannon((pos, muzzle, looking) -> {
            SightCassetteTests.mount(sl, pos, muzzle);
            SightCassetteTests.bigCannon(sl, pos.above(2), muzzle);
            sl.setBlockAndUpdate(pos.above(3), SightCassetteTests.sight(false).setValue(SightBlock.LOOKING, looking));
        });
    }

    private static void tower(ServerLevel sl, BlockPos pos, Block block) {
        for (int i = 0; i < 5; i++) sl.setBlockAndUpdate(pos.above(i), block.defaultBlockState());
    }

    private static void power(ServerLevel sl, boolean on) {
        sl.setBlockAndUpdate(MOUNT.west(), (on ? Blocks.REDSTONE_BLOCK : Blocks.AIR).defaultBlockState());
    }

    /** The TV camera has to be where CBC Optics looks from, facing the same way. */
    private static void sameAsOptics(Minecraft mc) {
        SightCamera camera = SightCamera.find(SightLocation.of(cannon(mc)));
        check(camera != null, "no camera on the sight");
        CameraState optics = new CameraState(cannon(mc), LOCAL);
        Vector3f rot = optics.calculateRotation();
        Vector3f want = Vec3.directionFromRotation(rot.x, rot.y).toVector3f();
        LOG.info("CLIENTCHECK looks {} optics {}, at {} optics {}", camera.getGlobalFacing(1), want, camera.getCameraEyePos(1), optics.getSightInterpolatedPosition(1));
        check(camera.getGlobalFacing(1).distance(want) < 0.01, "looks another way than CBC Optics");
        check(camera.getCameraEyePos(1).distanceTo(optics.getSightInterpolatedPosition(1)) < 0.01, "not where CBC Optics looks from");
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

    private static void shot(Minecraft mc, String name) {
        Screenshot.grab(mc.gameDirectory, name + ".png", mc.getMainRenderTarget(), c -> {});
    }

    private static void check(boolean ok, String what) { if (!ok) throw new IllegalStateException(what); }
}
