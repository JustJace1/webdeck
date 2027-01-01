package cbcsightcassette;

import net.mehvahdjukaar.vista.VistaMod;
import net.mehvahdjukaar.vista.common.broadcast.BroadcastLocationType;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.ResourceKey;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.item.CreativeModeTab;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.common.Mod;
import net.neoforged.neoforge.event.BuildCreativeModeTabContentsEvent;
import net.neoforged.neoforge.registries.DeferredItem;
import net.neoforged.neoforge.registries.DeferredRegister;

@Mod(CbcSightCassette.ID)
public class CbcSightCassette {
    public static final String ID = "cbcsightcassette";

    private static final DeferredRegister.Items ITEMS = DeferredRegister.createItems(ID);
    public static final DeferredItem<SightCassetteItem> SIGHT_CASSETTE = ITEMS.registerItem("sight_cassette", SightCassetteItem::new);

    private static final DeferredRegister<BroadcastLocationType> LOCATIONS =
        DeferredRegister.create(VistaMod.BROADCAST_LOCATION_REGISTRY.key(), ID);

    private static final ResourceKey<CreativeModeTab> OPTICS_TAB =
        ResourceKey.create(Registries.CREATIVE_MODE_TAB, ResourceLocation.fromNamespaceAndPath("cbcoptics", "main_tab"));

    public CbcSightCassette(IEventBus bus) {
        ITEMS.register(bus);
        LOCATIONS.register("cannon_sight", () -> SightLocation.TYPE);
        LOCATIONS.register(bus);
        bus.addListener((BuildCreativeModeTabContentsEvent event) -> {
            if (event.getTabKey() == OPTICS_TAB) event.accept(SIGHT_CASSETTE);
        });
    }
}
