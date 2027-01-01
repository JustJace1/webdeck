package cbcviewfinder;

import java.util.Set;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlock;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.NbtOps;
import net.minecraft.nbt.Tag;
import net.minecraft.util.ExtraCodecs;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.state.BlockState;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.neoforge.common.ModConfigSpec;
import rbasamoyai.createbigcannons.cannon_control.cannon_mount.CannonMountBlock;

@Mod("cbcviewfinder")
public class CbcViewfinder {
    private static final ModConfigSpec.Builder CONFIG = new ModConfigSpec.Builder();
    public static final ModConfigSpec.BooleanValue RETICLE = CONFIG
        .comment("Show a reticle where the barrel points, in viewfinders on cannons and on TVs showing them.")
        .define("reticle", true);

    public CbcViewfinder(ModContainer container) {
        container.registerConfig(ModConfig.Type.CLIENT, CONFIG.build());
    }

    public static final String PLACED_AIM = "cbcviewfinder:placed_aim";

    /** True if a viewfinder with this saved data still looks the way it did when it was placed. */
    public static boolean neverTurned(CompoundTag saved) {
        Tag placed = saved.getCompound("NeoForgeData").get(PLACED_AIM);
        if (placed == null) return false;
        var before = ExtraCodecs.QUATERNIONF.parse(NbtOps.INSTANCE, placed).result();
        var now = ExtraCodecs.QUATERNIONF.parse(NbtOps.INSTANCE, saved.get("orientation")).result();
        // Merely looking through it changes the numbers a little; this allows for about half a degree.
        return before.isPresent() && now.isPresent() && Math.abs(before.get().dot(now.get())) > 0.99999f;
    }

    /** True for a viewfinder stuck to one of the cannon's blocks, or sitting on the cannon mount itself. */
    public static boolean ridesCannon(Level level, BlockPos pos, Set<BlockPos> cannonBlocks) {
        BlockState state = level.getBlockState(pos);
        if (!(state.getBlock() instanceof ViewFinderBlock)) return false;
        Direction facing = state.getValue(ViewFinderBlock.FACING);
        BlockPos support = pos.relative(facing.getOpposite());
        return cannonBlocks.contains(support) || level.getBlockState(support).getBlock() instanceof CannonMountBlock;
    }
}
