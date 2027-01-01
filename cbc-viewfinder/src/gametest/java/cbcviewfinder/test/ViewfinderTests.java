package cbcviewfinder.test;

import com.simibubi.create.content.contraptions.Contraption;
import java.util.UUID;
import net.mehvahdjukaar.vista.VistaMod;
import net.mehvahdjukaar.vista.common.broadcast.BroadcastManager;
import net.mehvahdjukaar.vista.common.broadcast.LevelBEBroadcastLocation;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlock;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlockEntity;
import net.mehvahdjukaar.vista.integration.create.ContraptionBroadcastLocation;
import net.mehvahdjukaar.vista.integration.create.ContraptionReferenceFrame;
import net.mehvahdjukaar.vista.integration.create.CreateCompat;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.gametest.framework.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate.StructureBlockInfo;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.gametest.GameTestHolder;
import net.neoforged.neoforge.gametest.PrefixGameTestTemplate;
import org.joml.Quaternionf;
import org.joml.Vector3f;
import rbasamoyai.createbigcannons.cannon_control.cannon_mount.CannonMountBlock;
import rbasamoyai.createbigcannons.cannon_control.cannon_mount.CannonMountBlockEntity;
import rbasamoyai.createbigcannons.cannon_control.carriage.CannonCarriageBlock;
import rbasamoyai.createbigcannons.cannon_control.carriage.CannonCarriageBlockEntity;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;
import rbasamoyai.createbigcannons.cannons.autocannon.AutocannonBlock;
import rbasamoyai.createbigcannons.cannons.big_cannons.BigCannonBlock;
import rbasamoyai.createbigcannons.index.CBCBlocks;

@GameTestHolder("cbcviewfinder")
@PrefixGameTestTemplate(false)
public class ViewfinderTests {
    private static final BlockPos MOUNT = new BlockPos(5, 1, 5);
    private static final BlockPos CENTER = MOUNT.above(2);
    private static final BlockPos ON_CANNON = CENTER.above();

    /** A mount, a cannon and a viewfinder on top of it, for the client check. */
    static void buildAt(ServerLevel level, BlockPos mount, Direction muzzle) {
        level.setBlockAndUpdate(mount, mountState(muzzle));
        bigCannon(level, mount.above(2), muzzle);
        level.setBlockAndUpdate(mount.above(3), VistaMod.VIEWFINDER.get().defaultBlockState());
        placedBy(level, mount.above(3), level.players().get(0));
    }

    /** Block placement as done by a player, which also gives the viewfinder its first direction. */
    private static void placedBy(ServerLevel level, BlockPos pos, LivingEntity placer) {
        BlockState state = level.getBlockState(pos);
        state.getBlock().setPlacedBy(level, pos, state, placer, ItemStack.EMPTY);
    }

    private static void placeBigCannon(GameTestHelper h, Direction muzzle) {
        bigCannon(h.getLevel(), h.absolutePos(CENTER), muzzle);
    }

    private static void bigCannon(ServerLevel level, BlockPos center, Direction muzzle) {
        BlockState barrel = CBCBlocks.CAST_IRON_CANNON_BARREL.getDefaultState().setValue(BlockStateProperties.FACING, muzzle);
        BlockState chamber = CBCBlocks.CAST_IRON_CANNON_CHAMBER.getDefaultState().setValue(BlockStateProperties.FACING, muzzle);
        BlockState end = CBCBlocks.CAST_IRON_CANNON_END.getDefaultState().setValue(BlockStateProperties.FACING, muzzle.getOpposite());
        BlockState[] parts = {end, chamber, barrel, barrel};
        for (int i = 0; i < parts.length; i++) {
            BlockPos pos = center.relative(muzzle, i - 1);
            level.setBlockAndUpdate(pos, parts[i]);
            BigCannonBlock.onPlace(level, pos);
        }
    }

    private static void placeMount(GameTestHelper h, Direction muzzle) {
        h.setBlock(MOUNT, mountState(muzzle));
    }

    private static BlockState mountState(Direction muzzle) {
        return CBCBlocks.CANNON_MOUNT.getDefaultState()
            .setValue(CannonMountBlock.HORIZONTAL_FACING, muzzle)
            .setValue(CannonMountBlock.VERTICAL_DIRECTION, Direction.DOWN);
    }

    private static void placeFinder(GameTestHelper h, BlockPos pos, Direction facing) {
        Block finder = VistaMod.VIEWFINDER.get();
        h.setBlock(pos, finder.defaultBlockState().setValue(ViewFinderBlock.FACING, facing));
        placedBy(h.getLevel(), h.absolutePos(pos), h.makeMockPlayer(GameType.CREATIVE));
    }

    private static void power(GameTestHelper h, Direction muzzle, boolean on) {
        h.setBlock(MOUNT.relative(muzzle.getOpposite()), on ? Blocks.REDSTONE_BLOCK : Blocks.AIR);
    }

    private static PitchOrientedContraptionEntity cannon(GameTestHelper h) {
        CannonMountBlockEntity mount = (CannonMountBlockEntity) h.getBlockEntity(MOUNT);
        PitchOrientedContraptionEntity e = mount.getContraption();
        var why = mount.getLastAssemblyException();
        h.assertTrue(e != null, "cannon did not assemble: " + (why == null ? null : why.component));
        return e;
    }

    /** Which way a viewfinder with this saved data looks while riding the cannon. */
    private static Vector3f look(GameTestHelper h, PitchOrientedContraptionEntity e, BlockPos local, CompoundTag nbt, BlockState state) {
        CompoundTag tag = nbt.copy();
        ViewFinderBlockEntity vf = new ViewFinderBlockEntity(local, state);
        vf.loadWithComponents(tag, h.getLevel().registryAccess());
        vf.setReferenceFrame(new ContraptionReferenceFrame(e, local));
        return vf.getGlobalFacing(1);
    }

    private static void near(GameTestHelper h, Vector3f got, Vec3 want, String what) {
        h.assertTrue(got.distance(want.toVector3f()) < 0.01, what + ": expected " + want + " got " + got);
    }

    private static UUID feed(CompoundTag nbt) { return nbt.getUUID("UUID"); }

    private static void rideTurnAndReturn(GameTestHelper h, Direction muzzle, BlockPos finderPos) {
        placeMount(h, muzzle);
        placeBigCannon(h, muzzle);
        placeFinder(h, finderPos, Direction.UP);
        UUID id = ((ViewFinderBlockEntity) h.getBlockEntity(finderPos)).getBroadcastUUID();
        BlockPos local = finderPos.subtract(CENTER);
        BroadcastManager feeds = BroadcastManager.getInstance(h.getLevel());
        h.startSequence()
            .thenExecuteAfter(2, () -> power(h, muzzle, true))
            .thenExecuteAfter(5, () -> {
                PitchOrientedContraptionEntity e = cannon(h);
                h.assertBlockPresent(Blocks.AIR, finderPos);
                StructureBlockInfo info = e.getContraption().getBlocks().get(local);
                h.assertTrue(info != null, "viewfinder was left behind");
                h.assertTrue(e.getContraption().getInteractors().containsKey(local), "viewfinder can't be clicked");
                h.assertTrue(feed(info.nbt()).equals(id), "viewfinder lost its id");
                h.assertTrue(feeds.getFeedLocationById(id) instanceof ContraptionBroadcastLocation, "TV feed not linked: " + feeds.getFeedLocationById(id));
                near(h, look(h, e, local, info.nbt(), info.state()), Vec3.atLowerCornerOf(muzzle.getNormal()), "level aim");

                // What a client is sent has to agree.
                CompoundTag spawn = e.getContraption().writeNBT(h.getLevel().registryAccess(), true);
                h.assertTrue(spawn.toString().contains("locked:1b"), "client copy not locked");

                CannonMountBlockEntity mount = (CannonMountBlockEntity) h.getBlockEntity(MOUNT);
                mount.setYaw(muzzle.toYRot() + 40);
                mount.setPitch(20);
            })
            .thenExecuteAfter(3, () -> {
                PitchOrientedContraptionEntity e = cannon(h);
                StructureBlockInfo info = e.getContraption().getBlocks().get(local);
                Vec3 barrel = e.applyRotation(Vec3.atLowerCornerOf(muzzle.getNormal()), 1);
                h.assertTrue(barrel.y > 0.3, "cannon did not elevate: " + barrel);
                near(h, look(h, e, local, info.nbt(), info.state()), barrel, "turned aim");

                // Re-aim it as a player would, then save and load the cannon like a world restart does.
                CreateCompat.persistViewFinderAim(e, local, new Quaternionf(), 7, true);
                CompoundTag saved = e.getContraption().writeNBT(h.getLevel().registryAccess(), false);
                Contraption loaded = Contraption.fromNBT(h.getLevel(), saved, false);
                CompoundTag again = loaded.writeNBT(h.getLevel().registryAccess(), false);
                h.assertTrue(Contraption.fromNBT(h.getLevel(), again, false).getBlocks().get(local).nbt().getInt("zoom") == 7, "aim lost on reload");
                CreateCompat.persistViewFinderAim(loaded.entity == null ? e : loaded.entity, local, new Quaternionf(), 9, true);
            })
            .thenExecuteAfter(2, () -> power(h, muzzle, false))
            .thenExecuteAfter(5, () -> {
                h.assertBlockPresent(VistaMod.VIEWFINDER.get(), finderPos);
                ViewFinderBlockEntity vf = (ViewFinderBlockEntity) h.getBlockEntity(finderPos);
                h.assertTrue(vf.getBroadcastUUID().equals(id) && vf.getZoomLevel() == 9, "viewfinder data lost on disassembly");
                h.assertTrue(feeds.getFeedLocationById(id) instanceof LevelBEBroadcastLocation, "feed not returned to the block");
                h.assertItemEntityCountIs(VistaMod.VIEWFINDER.get().asItem(), finderPos, 5, 0);
            })
            .thenSucceed();
    }

    @GameTest(template = "empty") public static void north(GameTestHelper h) { rideTurnAndReturn(h, Direction.NORTH, ON_CANNON); }
    @GameTest(template = "empty") public static void south(GameTestHelper h) { rideTurnAndReturn(h, Direction.SOUTH, ON_CANNON); }
    @GameTest(template = "empty") public static void east(GameTestHelper h) { rideTurnAndReturn(h, Direction.EAST, ON_CANNON); }
    @GameTest(template = "empty") public static void west(GameTestHelper h) { rideTurnAndReturn(h, Direction.WEST, ON_CANNON); }
    @GameTest(template = "empty") public static void onTheMount(GameTestHelper h) { rideTurnAndReturn(h, Direction.EAST, MOUNT.above()); }

    @GameTest(template = "empty") public static void lockedAimIsKept(GameTestHelper h) { ownAimIsKept(h, true); }
    @GameTest(template = "empty") public static void turnedAimIsKept(GameTestHelper h) { ownAimIsKept(h, false); }

    private static void ownAimIsKept(GameTestHelper h, boolean locked) {
        placeMount(h, Direction.EAST);
        placeBigCannon(h, Direction.EAST);
        placeFinder(h, ON_CANNON, Direction.UP);
        ViewFinderBlockEntity vf = (ViewFinderBlockEntity) h.getBlockEntity(ON_CANNON);
        // 30 degrees off south, and 20 down
        Quaternionf own = new Quaternionf().rotateY((float) Math.toRadians(30)).rotateX((float) Math.toRadians(20));
        vf.setTrustedInternalAttributes(own, 3, locked);
        Vec3 want = new Vec3(own.transform(new Vector3f(0, 0, 1)));
        h.startSequence()
            .thenExecuteAfter(2, () -> power(h, Direction.EAST, true))
            .thenExecuteAfter(5, () -> {
                PitchOrientedContraptionEntity e = cannon(h);
                StructureBlockInfo info = e.getContraption().getBlocks().get(BlockPos.ZERO.above());
                near(h, look(h, e, info.pos(), info.nbt(), info.state()), want, "own aim");
                h.assertTrue(info.nbt().getBoolean("locked"), "viewfinder not locked to the cannon");
            })
            .thenSucceed();
    }

    /** A viewfinder that merely stands next to the cannon belongs to something else. */
    @GameTest(template = "empty")
    public static void neighbourIsLeftAlone(GameTestHelper h) {
        placeMount(h, Direction.EAST);
        placeBigCannon(h, Direction.EAST);
        BlockPos beside = CENTER.north();
        h.setBlock(beside.north(), Blocks.STONE);
        placeFinder(h, beside, Direction.SOUTH);
        h.startSequence()
            .thenExecuteAfter(2, () -> power(h, Direction.EAST, true))
            .thenExecuteAfter(5, () -> {
                cannon(h);
                h.assertBlockPresent(VistaMod.VIEWFINDER.get(), beside);
            })
            .thenSucceed();
    }

    /** Carriages tick the blocks they carry, unlike mounts. */
    @GameTest(template = "empty")
    public static void carriage(GameTestHelper h) {
        BlockPos pos = CENTER.below();
        h.setBlock(pos.below(), Blocks.STONE);
        h.setBlock(pos, CBCBlocks.CANNON_CARRIAGE.getDefaultState().setValue(CannonCarriageBlock.FACING, Direction.EAST));
        placeBigCannon(h, Direction.EAST);
        placeFinder(h, ON_CANNON, Direction.UP);
        UUID id = ((ViewFinderBlockEntity) h.getBlockEntity(ON_CANNON)).getBroadcastUUID();
        h.startSequence()
            .thenExecuteAfter(2, () -> ((CannonCarriageBlockEntity) h.getBlockEntity(pos)).tryAssemble())
            .thenExecuteAfter(10, () -> {
                var riding = h.getLevel().getEntitiesOfClass(PitchOrientedContraptionEntity.class, new AABB(h.absolutePos(CENTER)).inflate(3));
                h.assertTrue(riding.size() == 1 && riding.get(0).isPassenger(), "cannon is not on the carriage");
                h.assertTrue(riding.get(0).getContraption().getBlocks().containsKey(BlockPos.ZERO.above()), "viewfinder was left behind");
                h.assertTrue(BroadcastManager.getInstance(h.getLevel()).getFeedLocationById(id) instanceof ContraptionBroadcastLocation, "TV feed not linked");
                riding.get(0).getVehicle().discard();
            })
            .thenSucceed();
    }

    @GameTest(template = "empty")
    public static void autocannon(GameTestHelper h) {
        Direction muzzle = Direction.NORTH;
        placeMount(h, muzzle);
        BlockState[] parts = {CBCBlocks.CAST_IRON_AUTOCANNON_BREECH.getDefaultState(),
            CBCBlocks.CAST_IRON_AUTOCANNON_BARREL.getDefaultState(), CBCBlocks.CAST_IRON_AUTOCANNON_BARREL.getDefaultState()};
        for (int i = 0; i < parts.length; i++) {
            BlockPos pos = CENTER.relative(muzzle, i);
            h.setBlock(pos, parts[i].setValue(BlockStateProperties.FACING, muzzle));
            AutocannonBlock.onPlace(h.getLevel(), h.absolutePos(pos));
        }
        placeFinder(h, ON_CANNON, Direction.UP);
        h.startSequence()
            .thenExecuteAfter(2, () -> power(h, muzzle, true))
            .thenExecuteAfter(5, () -> h.assertTrue(
                cannon(h).getContraption().getBlocks().containsKey(BlockPos.ZERO.above()), "viewfinder was left behind"))
            .thenSucceed();
    }
}
