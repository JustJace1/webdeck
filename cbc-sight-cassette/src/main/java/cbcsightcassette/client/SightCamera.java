package cbcsightcassette.client;

import cbcsightcassette.CbcSightCassette;
import cbcsightcassette.SightLocation;
import com.lememz.cbcoptics.block.SightBlock;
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
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate.StructureBlockInfo;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.Nullable;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** A Vista viewfinder that isn't a block: it looks out of a CBC Optics sight, so Vista can film from there. */
public class SightCamera extends ViewFinderBlockEntity {
    private static final Map<SightLocation, SightCamera> CAMERAS = new HashMap<>();

    private final UUID feedId;
    private Entity cannon;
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
            StructureBlockInfo sight = SightLocation.sightOn((PitchOrientedContraptionEntity) entity);
            if (sight == null) return false;
            cannon = entity;
            setReferenceFrame(new ContraptionReferenceFrame(entity, sight.pos()));
            setLocalOrientation(EntityAngles.fromDirection(sight.state().getValue(SightBlock.LOOKING)).toQuaternion());
            snapToWantedRotationInstantly();
            // The same spots CBC Optics looks from.
            eye = sight.state().is(CBCOpticsBlocks.AUTOCANNON_SIGHT)
                ? Vec3.atLowerCornerOf(sight.state().getValue(SightBlock.FACING).getNormal()).scale(0.3) : Vec3.ZERO;
            return true;
        }
        return false;
    }

    @Override
    public UUID getBroadcastUUID() { return feedId; }

    @Override
    public Vec3 getCameraEyePos(float partialTicks) { return getReferenceFrame().position(eye, partialTicks); }
}
