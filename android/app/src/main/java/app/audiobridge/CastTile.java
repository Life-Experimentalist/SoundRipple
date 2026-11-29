package app.audiobridge;

import android.annotation.SuppressLint;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/**
 * Quick Settings tile: shows what the cast is doing, stops it, or opens the app to start one.
 * Starting always goes through the activity, because Android asks for screen capture consent
 * every time.
 */
public class CastTile extends TileService {
    /** The tile while Android is showing it. Used on the main thread only. */
    private static CastTile listening;

    /** Redraw the tile if it is on screen. Otherwise it is redrawn when next shown. */
    static void refresh() {
        if (listening != null) {
            listening.update();
        }
    }

    @Override
    public void onStartListening() {
        listening = this;
        update();
    }

    @Override
    public void onStopListening() {
        if (listening == this) {
            listening = null;
        }
    }

    @Override
    public void onDestroy() {
        onStopListening();
        super.onDestroy();
    }

    private void update() {
        Tile tile = getQsTile();
        if (tile == null) {
            return;
        }
        String state;
        switch (CaptureService.phase) {
            case CASTING:
                state = "Casting";
                break;
            case WAITING:
                state = "Waiting";
                break;
            case BLOCKED:
                state = CaptureService.blocked == NetPolicy.Verdict.DATA_SAVER
                        ? "Waiting: Data Saver"
                        : CaptureService.blocked == NetPolicy.Verdict.NO_LOCAL_NETWORK
                        ? "Waiting: no Wi-Fi" : "Waiting: mobile data";
                break;
            default:
                state = "Idle";
        }
        tile.setState(CaptureService.phase == CaptureService.Phase.IDLE
                ? Tile.STATE_INACTIVE : Tile.STATE_ACTIVE);
        tile.setLabel("AudioBridge");
        tile.setSubtitle(state);
        tile.setContentDescription("AudioBridge, " + state);
        tile.updateTile();
    }

    @Override
    public void onClick() {
        if (CaptureService.running) {
            // Works on the lock screen too, like the Stop button in the notification.
            startService(new Intent(this, CaptureService.class).setAction(CaptureService.ACTION_STOP));
        } else if (isLocked()) {
            unlockAndRun(this::openApp);
        } else {
            openApp();
        }
    }

    @SuppressLint("StartActivityAndCollapseDeprecated") // the old call is for Android 13 and older
    @SuppressWarnings("deprecation")
    private void openApp() {
        // A relay without an address leaves nothing to start, so just open the app.
        SharedPreferences prefs = getSharedPreferences(CaptureService.PREFS, Context.MODE_PRIVATE);
        boolean canStart = CaptureService.isDirect(prefs) || !prefs.getString("url", "").trim().isEmpty();
        Intent open = new Intent()
                .setClassName(this, canStart ? MainActivity.START_ALIAS : MainActivity.class.getName())
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            // For an app targeting Android 14 the Intent form throws.
            startActivityAndCollapse(PendingIntent.getActivity(this, canStart ? 1 : 2, open,
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        } else {
            startActivityAndCollapse(open);
        }
    }
}
