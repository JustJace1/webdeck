package cbcsightcassette;

import cbcsightcassette.client.SightCamera;
import cbcsightcassette.mixin.ControllerPosAccessor;
import com.lememz.cbcoptics.block.SightBlock;
import com.mojang.serialization.Codec;
import com.mojang.serialization.MapCodec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import io.netty.buffer.ByteBuf;
import java.nio.charset.StandardCharsets;
import java.util.Optional;
import java.util.UUID;
import net.mehvahdjukaar.vista.common.broadcast.BroadcastLocationType;
import net.mehvahdjukaar.vista.common.broadcast.IBroadcastLocation;
import net.mehvahdjukaar.vista.common.broadcast.TriResult;
import net.mehvahdjukaar.vista.common.cassette.IBroadcastSource;
import net.minecraft.core.BlockPos;
import net.minecraft.core.GlobalPos;
import net.minecraft.core.UUIDUtil;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.MutableComponent;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.resources.ResourceKey;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate.StructureBlockInfo;
import net.neoforged.neoforge.server.ServerLifecycleHooks;
import org.jetbrains.annotations.Nullable;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** Where a sight feed comes from: the cannon on a mount, or for cannons without one (carriages) the cannon itself. */
public record SightLocation(ResourceKey<Level> dimension, Optional<BlockPos> mount, Optional<UUID> cannon) implements IBroadcastLocation {
    private static final Codec<ResourceKey<Level>> DIMENSION = ResourceKey.codec(Registries.DIMENSION);
    private static final MapCodec<SightLocation> CODEC = RecordCodecBuilder.mapCodec(i -> i.group(
            DIMENSION.fieldOf("dimension").forGetter(SightLocation::dimension),
            BlockPos.CODEC.optionalFieldOf("mount").forGetter(SightLocation::mount),
            UUIDUtil.CODEC.optionalFieldOf("cannon").forGetter(SightLocation::cannon)
        ).apply(i, SightLocation::new));
    private static final StreamCodec<ByteBuf, SightLocation> STREAM_CODEC = StreamCodec.composite(
            ResourceKey.streamCodec(Registries.DIMENSION), SightLocation::dimension,
            ByteBufCodecs.optional(BlockPos.STREAM_CODEC), SightLocation::mount,
            ByteBufCodecs.optional(UUIDUtil.STREAM_CODEC), SightLocation::cannon, SightLocation::new);
    public static final BroadcastLocationType TYPE = new BroadcastLocationType(CODEC, STREAM_CODEC);

    public static SightLocation ofMount(Level level, BlockPos mount) {
        return new SightLocation(level.dimension(), Optional.of(mount.immutable()), Optional.empty());
    }

    public static SightLocation of(PitchOrientedContraptionEntity cannon) {
        BlockPos mount = ((ControllerPosAccessor) cannon).cbcsightcassette$controllerPos();
        return mount != null ? ofMount(cannon.level(), mount)
            : new SightLocation(cannon.level().dimension(), Optional.empty(), Optional.of(cannon.getUUID()));
    }

    /** The first sight on the cannon, which is the one CBC Optics itself looks through. */
    @Nullable
    public static StructureBlockInfo sightOn(PitchOrientedContraptionEntity cannon) {
        if (cannon.getContraption() == null) return null;
        for (StructureBlockInfo info : cannon.getContraption().getBlocks().values()) {
            if (info.state().getBlock() instanceof SightBlock) return info;
        }
        return null;
    }

    /** The same for every cassette linked to this cannon, so they share one picture. */
    public UUID feedId() {
        String key = "cbcsightcassette:" + dimension.location() + mount.map(BlockPos::asLong) + cannon;
        return UUID.nameUUIDFromBytes(key.getBytes(StandardCharsets.UTF_8));
    }

    public boolean matches(Entity entity) {
        return entity instanceof PitchOrientedContraptionEntity e && !e.isRemoved() && (mount.isPresent()
            ? mount.get().equals(((ControllerPosAccessor) e).cbcsightcassette$controllerPos())
            : cannon.isPresent() && cannon.get().equals(e.getUUID()));
    }

    @Override
    public TriResult<IBroadcastSource> get(boolean isClient) {
        IBroadcastSource camera = isClient ? SightCamera.find(this) : null;
        return camera == null ? TriResult.empty() : TriResult.valid(camera);
    }

    @Override
    public BroadcastLocationType type() { return TYPE; }

    @Override
    public MutableComponent getTooltipComponent(Level level) {
        return mount.map(p -> Component.translatable("tooltip.cbcsightcassette.linked", p.getX(), p.getY(), p.getZ()))
            .orElseGet(() -> Component.translatable("tooltip.cbcsightcassette.linked_carriage"));
    }

    /** Vista keeps the area around this loaded for people watching from far away. */
    @Override
    @Nullable
    public GlobalPos getChunkSendPosition() {
        if (mount.isPresent()) return GlobalPos.of(dimension, mount.get());
        MinecraftServer server = ServerLifecycleHooks.getCurrentServer();
        ServerLevel level = server == null ? null : server.getLevel(dimension);
        Entity entity = level == null || cannon.isEmpty() ? null : level.getEntity(cannon.get());
        return entity == null ? null : GlobalPos.of(dimension, entity.blockPosition());
    }
}
