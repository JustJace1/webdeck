package cbcsightcassette;

import com.lememz.cbcoptics.block.SightBlock;
import net.mehvahdjukaar.vista.VistaMod;
import net.mehvahdjukaar.vista.common.broadcast.BroadcastManager;
import net.mehvahdjukaar.vista.common.cassette.HollowCassetteItem;
import net.minecraft.core.BlockPos;
import net.minecraft.network.chat.Component;
import net.minecraft.sounds.SoundEvent;
import net.minecraft.sounds.SoundSource;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.context.UseOnContext;
import net.minecraft.world.level.Level;
import rbasamoyai.createbigcannons.cannon_control.ControlPitchContraption;
import rbasamoyai.createbigcannons.cannon_control.contraption.PitchOrientedContraptionEntity;

/** Shows the sight of the linked cannon on a TV. Links to the mount, so it survives the cannon being reassembled. */
public class SightCassetteItem extends HollowCassetteItem {
    public SightCassetteItem(Properties properties) {
        super(properties.stacksTo(1));
    }

    /** Clicking an assembled cannon; called from the mixin because Create handles clicks on contraptions itself. */
    public static boolean clickCannon(Player player, ItemStack stack, PitchOrientedContraptionEntity cannon) {
        if (SightLocation.sightOn(cannon) == null) {
            player.displayClientMessage(Component.translatable("message.cbcsightcassette.no_sight"), true);
        } else {
            link(player, stack, SightLocation.of(cannon));
        }
        return true;
    }

    @Override
    public InteractionResult useOn(UseOnContext context) {
        Level level = context.getLevel();
        BlockPos pos = context.getClickedPos();
        Player player = context.getPlayer();
        if (player != null && level.getBlockEntity(pos) instanceof ControlPitchContraption.Block mount) {
            link(player, context.getItemInHand(), SightLocation.ofMount(level, mount.getControllerBlockPos()));
            return InteractionResult.sidedSuccess(level.isClientSide);
        }
        if (player != null && level.getBlockState(pos).getBlock() instanceof SightBlock) {
            player.displayClientMessage(Component.translatable("message.cbcsightcassette.not_assembled"), true);
            return InteractionResult.sidedSuccess(level.isClientSide);
        }
        return super.useOn(context);
    }

    private static void link(Player player, ItemStack stack, SightLocation location) {
        Level level = player.level();
        if (!level.isClientSide) {
            BroadcastManager.getInstance(level).linkFeed(location.feedId(), location);
            stack.set(VistaMod.LINKED_FEED_COMPONENT.get(), location.feedId());
            level.playSound(null, player.blockPosition(), (SoundEvent) VistaMod.CASSETTE_LINK_SOUND.get(), SoundSource.PLAYERS, 1, 1);
        }
        player.displayClientMessage(Component.translatable("message.cbcsightcassette.linked"), true);
    }
}
