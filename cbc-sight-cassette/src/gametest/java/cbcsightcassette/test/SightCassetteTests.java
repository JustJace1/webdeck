package cbcsightcassette.test;

import cbcsightcassette.CbcSightCassette;
import cbcsightcassette.SightLocation;
import com.lememz.cbcoptics.block.SightBlock;
import com.lememz.cbcoptics.init.CBCOpticsBlocks;
import java.util.UUID;
import net.mehvahdjukaar.vista.VistaMod;
import net.mehvahdjukaar.vista.api.VideoContent;
import net.mehvahdjukaar.vista.common.broadcast.BroadcastManager;
import net.mehvahdjukaar.vista.common.broadcast.IBroadcastLocation;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.gametest.framework.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.nbt.NbtOps;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.context.UseOnContext;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.BlockHitResult;
import net.neoforged.neoforge.gametest.GameTestHolder;
import net.neoforged.neoforge.gametest.PrefixGameTestTemplate;
import rbasamoyai.createbigcannons.cannon_control.cannon_mount.CannonMountBlock;
import rbasamoyai.createbigcannons.cannon_control.cannon_mount.CannonMountBlockEntity;
import rbasamoyai.createbigcannons.cannon_control.carriage.CannonCarriageBlock;
import rbasamoyai.createbigcannons.cannon_control.carriage.CannonCarriageBlockEntity;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;
import rbasamoyai.createbigcannons.cannons.autocannon.AutocannonBlock;
import rbasamoyai.createbigcannons.cannons.big_cannons.BigCannonBlock;
import rbasamoyai.createbigcannons.index.CBCBlocks;

@GameTestHolder("cbcsightcassette")
@PrefixGameTestTemplate(false)
public class SightCassetteTests {
    private static final BlockPos MOUNT = new BlockPos(5, 1, 5);
    private static final Direction MUZZLE = Direction.EAST;

    static void mount(ServerLevel level, BlockPos mount) { mount(level, mount, MUZZLE); }

    static void mount(ServerLevel level, BlockPos mount, Direction muzzle) {
        level.setBlockAndUpdate(mount, CBCBlocks.CANNON_MOUNT.getDefaultState()
            .setValue(CannonMountBlock.HORIZONTAL_FACING, muzzle).setValue(CannonMountBlock.VERTICAL_DIRECTION, Direction.DOWN));
    }

    static void bigCannon(ServerLevel level, BlockPos center) { bigCannon(level, center, MUZZLE); }

    static void bigCannon(ServerLevel level, BlockPos center, Direction muzzle) {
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

    static void autocannon(ServerLevel level, BlockPos center) {
        BlockState[] parts = {CBCBlocks.CAST_IRON_AUTOCANNON_BREECH.getDefaultState(),
            CBCBlocks.CAST_IRON_AUTOCANNON_BARREL.getDefaultState(), CBCBlocks.CAST_IRON_AUTOCANNON_BARREL.getDefaultState()};
        for (int i = 0; i < parts.length; i++) {
            BlockPos pos = center.relative(MUZZLE, i);
            level.setBlockAndUpdate(pos, parts[i].setValue(BlockStateProperties.FACING, MUZZLE));
            AutocannonBlock.onPlace(level, pos);
        }
    }

    static BlockState sight(boolean auto) {
        return (auto ? CBCOpticsBlocks.AUTOCANNON_SIGHT : CBCOpticsBlocks.CANNON_SIGHT).get().defaultBlockState()
            .setValue(SightBlock.FACING, Direction.DOWN).setValue(SightBlock.LOOKING, MUZZLE);
    }

    private static void power(GameTestHelper h, boolean on) {
        h.setBlock(MOUNT.relative(MUZZLE.getOpposite()), on ? Blocks.REDSTONE_BLOCK : Blocks.AIR);
    }

    private static PitchOrientedContraptionEntity cannon(GameTestHelper h) {
        PitchOrientedContraptionEntity e = ((CannonMountBlockEntity) h.getBlockEntity(MOUNT)).getContraption();
        h.assertTrue(e != null, "cannon did not assemble");
        return e;
    }

    private static ItemStack click(GameTestHelper h, PitchOrientedContraptionEntity cannon) {
        Player player = h.makeMockPlayer(GameType.SURVIVAL);
        player.setItemInHand(InteractionHand.MAIN_HAND, CbcSightCassette.SIGHT_CASSETTE.toStack());
        h.assertTrue(cannon.handlePlayerInteraction(player, BlockPos.ZERO.above(), Direction.UP, InteractionHand.MAIN_HAND), "click ignored");
        return player.getMainHandItem();
    }

    private static SightLocation linked(GameTestHelper h, ItemStack stack) {
        UUID id = stack.get(VistaMod.LINKED_FEED_COMPONENT.get());
        h.assertTrue(id != null, "cassette not linked");
        h.assertTrue(VideoContent.of(stack).equals(new VideoContent.Live(id)), "TV would not play it");
        IBroadcastLocation at = BroadcastManager.getInstance(h.getLevel()).getFeedLocationById(id);
        h.assertTrue(at instanceof SightLocation, "feed not registered: " + at);
        var saved = IBroadcastLocation.CODEC.encodeStart(NbtOps.INSTANCE, at).getOrThrow();
        h.assertTrue(at.equals(IBroadcastLocation.CODEC.parse(NbtOps.INSTANCE, saved).getOrThrow()), "link lost on save");
        return (SightLocation) at;
    }

    private static void linkAndReassemble(GameTestHelper h, boolean auto) {
        mount(h.getLevel(), h.absolutePos(MOUNT));
        if (auto) autocannon(h.getLevel(), h.absolutePos(MOUNT.above(2))); else bigCannon(h.getLevel(), h.absolutePos(MOUNT.above(2)));
        h.setBlock(MOUNT.above(3), sight(auto));
        SightLocation[] link = new SightLocation[1];
        h.startSequence()
            .thenExecuteAfter(2, () -> power(h, true))
            .thenExecuteAfter(5, () -> {
                link[0] = linked(h, click(h, cannon(h)));
                h.assertTrue(link[0].matches(cannon(h)), "link doesn't find its cannon");

                // Clicking the mount gives the same link.
                Player player = h.makeMockPlayer(GameType.SURVIVAL);
                ItemStack stack = CbcSightCassette.SIGHT_CASSETTE.toStack();
                player.setItemInHand(InteractionHand.MAIN_HAND, stack);
                BlockPos pos = h.absolutePos(MOUNT);
                stack.useOn(new UseOnContext(player, InteractionHand.MAIN_HAND, new BlockHitResult(pos.getCenter(), Direction.UP, pos, false)));
                h.assertTrue(linked(h, stack).equals(link[0]), "mount gives a different link");
            })
            .thenExecuteAfter(1, () -> power(h, false))
            .thenExecuteAfter(5, () -> { h.assertBlockPresent(sight(auto).getBlock(), MOUNT.above(3)); power(h, true); })
            .thenExecuteAfter(5, () -> h.assertTrue(link[0].matches(cannon(h)), "link lost on reassembly"))
            .thenSucceed();
    }

    @GameTest(template = "empty") public static void bigCannon(GameTestHelper h) { linkAndReassemble(h, false); }
    @GameTest(template = "empty") public static void autocannon(GameTestHelper h) { linkAndReassemble(h, true); }

    @GameTest(template = "empty")
    public static void cannonWithoutSight(GameTestHelper h) {
        mount(h.getLevel(), h.absolutePos(MOUNT));
        bigCannon(h.getLevel(), h.absolutePos(MOUNT.above(2)));
        h.startSequence()
            .thenExecuteAfter(2, () -> power(h, true))
            .thenExecuteAfter(5, () -> h.assertTrue(!click(h, cannon(h)).has(VistaMod.LINKED_FEED_COMPONENT.get()), "linked to nothing"))
            .thenSucceed();
    }

    @GameTest(template = "empty")
    public static void carriage(GameTestHelper h) {
        h.setBlock(MOUNT.below(), Blocks.STONE);
        h.setBlock(MOUNT, CBCBlocks.CANNON_CARRIAGE.getDefaultState().setValue(CannonCarriageBlock.FACING, MUZZLE));
        bigCannon(h.getLevel(), h.absolutePos(MOUNT.above()));
        h.setBlock(MOUNT.above(2), sight(false));
        h.startSequence()
            .thenExecuteAfter(2, () -> ((CannonCarriageBlockEntity) h.getBlockEntity(MOUNT)).tryAssemble())
            .thenExecuteAfter(10, () -> {
                var riding = h.getLevel().getEntitiesOfClass(PitchOrientedContraptionEntity.class, new AABB(h.absolutePos(MOUNT)).inflate(3));
                h.assertTrue(riding.size() == 1 && riding.get(0).isPassenger(), "cannon is not on the carriage");
                h.assertTrue(linked(h, click(h, riding.get(0))).matches(riding.get(0)), "link doesn't find its cannon");
                riding.get(0).getVehicle().discard();
            })
            .thenSucceed();
    }

    @GameTest(template = "empty")
    public static void recipe(GameTestHelper h) {
        h.assertTrue(h.getLevel().getRecipeManager().byKey(ResourceLocation.parse("cbcsightcassette:sight_cassette")).isPresent(), "no recipe");
        h.succeed();
    }
}
