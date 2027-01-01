package cbcsightcassette.client;

import cbcsightcassette.CbcSightCassette;
import cbcsightcassette.SightLocation;
import com.lememz.cbcoptics.block.SightBlock;
import com.lememz.cbcoptics.compat.SableCompat;
import com.lememz.cbcoptics.init.CBCOpticsBlocks;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import net.mehvahdjukaar.moonlight.api.util.math.EntityAngles;
import net.mehvahdjukaar.vista.VistaMod;
import net.mehvahdjukaar.vista.common.view_finder.ViewFinderBlockEntity;
import net.mehvahdjukaar.vista.integration.create.ContraptionReferenceFrame;
import net.minecraft.client.Minecraft;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate.StructureBlockInfo;
import net.minecraft.world.phys.Vec3;
import net.neoforged.fml.ModList;
import org.jetbrains.annotations.Nullable;
import org.joml.Quaternionf;
import org.joml.Vector3f;
import rbasamoyai.createbigcannons.cannon_control.contraption.AbstractMountedCannonContraption;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** A Vista viewfinder that isn't a block: it looks out of a CBC Optics sight, so Vista can film from there. */
public class SightCamera extends ViewFinderBlockEntity {
    private static final Map<SightLocation, SightCamera> CAMERAS = new HashMap<>();

    private final UUID feedId;
    private PitchOrientedContraptionEntity cannon;
    private Direction looking = Direction.NORTH;
    private Vec3 eye = Vec3.ZERO;

    private SightCamera(SightLocation location, ClientLevel level) {
        super(BlockPos.ZERO, VistaMod.VIEWFINDER.get().defaultBlockState());
        this.feedId = location.feedId();
        // Marks the camera for SightLens, which draws the crosshair.
        this.setDisplayedItem(CbcSightCassette.SIGHT_CASSETTE.toStack());
        this.level = level; // not setLevel, which would register it as a block
    }

    /** The sight's camera, or null while there is no assembled cannon with a sight there. */
    @Nullable
    public static SightCamera find(SightLocation location) {
        ClientLevel level = Minecraft.getInstance().level;
        if (level == null || level.dimension() != location.dimension()) return null;
        SightCamera camera = CAMERAS.get(location);
        if (camera == null || camera.level != level) {
            CAMERAS.values().removeIf(c -> c.level != level);
            CAMERAS.put(location, camera = new SightCamera(location, level));
        }
        return camera.attach(location, level) ? camera : null;
    }

    private boolean attach(SightLocation location, ClientLevel level) {
        if (cannon != null && !cannon.isRemoved() && cannon.level() == level) return true;
        cannon = null;
        for (Entity entity : level.entitiesForRendering()) {
            if (!location.matches(entity)) continue;
            PitchOrientedContraptionEntity found = (PitchOrientedContraptionEntity) entity;
            StructureBlockInfo sight = SightLocation.sightOn(found);
            if (sight == null) return false;
            cannon = found;
            setReferenceFrame(new ContraptionReferenceFrame(entity, sight.pos()));
            looking = sight.state().getValue(SightBlock.LOOKING);
            // The same spots CBC Optics looks from.
            eye = sight.state().is(CBCOpticsBlocks.AUTOCANNON_SIGHT)
                ? Vec3.atLowerCornerOf(sight.state().getValue(SightBlock.FACING).getNormal()).scale(0.3) : Vec3.ZERO;
            return true;
        }
        return false;
    }

    @Override
    public UUID getBroadcastUUID() { return feedId; }

    /** Worked out like CBC Optics does, which keeps the picture level even when the sight looks sideways off a raised cannon. */
    @Override
    public Quaternionf getWorldOrientation(float partialTicks) {
        if (cannon == null || !(cannon.getContraption() instanceof AbstractMountedCannonContraption contraption)) return new Quaternionf();
        Direction rest = contraption.initialOrientation();
        Vector3f barrel = cannon.applyRotation(Vec3.atLowerCornerOf(rest.getNormal()), partialTicks).toVector3f();
        Vector3f view = new Quaternionf().rotateTo(rest.step(), barrel).transform(looking.step());
        float yaw = (float) Math.toDegrees(Math.atan2(-view.x, view.z));
        float pitch = (float) -Math.toDegrees(Math.asin(Mth.clamp(view.y, -1, 1)));
        Quaternionf level = EntityAngles.of(pitch, yaw).toQuaternion();
        // Cannons on Sable's moving structures turn with the structure.
        return ModList.get().isLoaded(SableCompat.SABLE_ID) ? SableCompat.getCannonOrientation(cannon).mul(level) : level;
    }

    @Override
    public Vec3 getCameraEyePos(float partialTicks) { return getReferenceFrame().position(eye, partialTicks); }
}
