package app.soundripple;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioPlaybackCaptureConfiguration;
import android.media.AudioRecord;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import okhttp3.HttpUrl;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import okio.ByteString;

import java.net.Proxy;
import java.net.SocketTimeoutException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.TimeUnit;

/**
 * Captures the phone's media playback audio (AudioPlaybackCapture) and sends it
 * as raw 16 bit stereo 44100 Hz PCM over a WebSocket to the SoundRipple relay, which in
 * "This phone (no relay)" mode runs inside this app (DirectEngine).
 */
public class CaptureService extends Service {
    public static final String ACTION_START = "app.soundripple.START";
    public static final String ACTION_STOP = "app.soundripple.STOP";
    public static final String EXTRA_CODE = "code";
    public static final String EXTRA_DATA = "data";
    public static final String EXTRA_URL = "url";
    public static final String EXTRA_CF_ID = "cfid";
    public static final String EXTRA_CF_SECRET = "cfsecret";
    /** Capture only this app's audio; -1 means every app. */
    public static final String EXTRA_UID = "uid";
    /** Turn the phone's media volume down to its lowest step while casting, and back afterwards. */
    public static final String EXTRA_MUTE = "mute";
    /** Speakers to play on, one name per line; empty means the relay's defaults. */
    public static final String EXTRA_TARGETS = "targets";
    /** The delay setting changed during a cast; EXTRA_DELAY holds it in ms. */
    public static final String ACTION_DELAY = "app.soundripple.DELAY";
    public static final String EXTRA_DELAY = "delay";
    /** The speaker volume slider moved; EXTRA_VOLUME holds 0 to 100. */
    public static final String ACTION_VOLUME = "app.soundripple.VOLUME";
    public static final String EXTRA_VOLUME = "volume";
    /** Another app was picked during a cast; EXTRA_UID holds it. */
    public static final String ACTION_APP = "app.soundripple.APP";
    /** The mobile data switch changed during a cast. */
    public static final String ACTION_NETWORK = "app.soundripple.NETWORK";
    /** "This phone (no relay)": no address is given, the app runs the relay itself. */
    public static final String EXTRA_DIRECT = "direct";

    /** SharedPreferences file and keys that the activity uses too. */
    public static final String PREFS = "soundripple";
    public static final String PREF_DELAY = "delay";
    /** The user allows casting on mobile data and metered Wi-Fi. Off by default. */
    public static final String PREF_MOBILE = "allowMobile";
    public static final String PREF_KEEP = "keepAfterClose";
    /** Which connection the user chose, see isDirect(). */
    public static final String PREF_DIRECT = "direct";
    public static final int DEFAULT_DELAY_MS = 200;
    /** True from the start of a cast until shutdown() runs. */
    public static final String PREF_CASTING = "casting";
    public static final String PREF_ALIVE_TIME = "aliveTime";
    public static final String PREF_STOP_REASON = "stopReason";
    public static final String PREF_STOP_TIME = "stopTime";

    private static final String TAG = "SoundRipple";
    /** What the status calls the other end in "This phone (no relay)". */
    private static final String OWN_ENGINE = "this phone's engine";
    private static final String CHANNEL = "soundripple";
    private static final int CASTING_NOTIFICATION = 1;
    private static final int STOPPED_NOTIFICATION = 2;
    private static final String SPEAKER_MISSING = "Speaker not found, retrying";
    // The relay scans several times for an unknown name, so leave a pause between rounds.
    private static final int SPEAKER_RETRY_MS = 15000;
    // The relay sends nothing when it finds the speaker. Those scans take up to about 30 s,
    // so a connection still open after this long has found it.
    private static final int SPEAKER_FOUND_MS = 45000;
    private static final long ALIVE_EVERY_MS = 60000;
    private static final int SAMPLE_RATE = 44100;
    private static final int RETRY_MS = 3000;
    // Short pause between two addresses of the list, a full round waits RETRY_MS.
    private static final int NEXT_ADDRESS_MS = 200;
    // Warn if nothing audible was captured this long after start.
    private static final long NO_AUDIO_WARN_MS = 10000;
    // Stop sending after this much digital silence; the relay plays silence meanwhile.
    private static final long SILENCE_PAUSE_MS = 3000;
    private static final int MAX_QUEUE_BYTES = 512 * 1024;
    // The network callbacks react at once. This catches what they do not report, such as
    // Data Saver being turned on.
    private static final long NETWORK_CHECK_MS = 2000;

    /** What a cast is doing, for the notification and the Quick Settings tile. */
    enum Phase { IDLE, CASTING, WAITING, BLOCKED }

    /** Read by the activity to show what is happening. */
    public static volatile boolean running = false;
    public static volatile String status = "Idle";
    /** The speakers' volume as the relay reports it, 0 to 100; -1 while it is not known. */
    static volatile int speakerVolume = -1;
    static volatile Phase phase = Phase.IDLE;
    /** Why the cast is held back from the network, ALLOWED when it is not. */
    static volatile NetPolicy.Verdict blocked = NetPolicy.Verdict.ALLOWED;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final OkHttpClient client = new OkHttpClient.Builder()
            .pingInterval(15, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            // Fail fast so the next address in the list is tried quickly.
            .connectTimeout(3, TimeUnit.SECONDS)
            .build();

    private MediaProjection projection;
    private AudioRecord record;
    private Thread captureThread;
    private volatile WebSocket socket;
    private volatile boolean connected = false;
    private volatile boolean retry = true;
    private String[] urls;
    private String[] targets = new String[0];
    private int urlIndex = 0;
    private String cfId, cfSecret;
    /** The media volume before the cast turned it down, or -1 when it did not. */
    private int volumeBefore = -1;
    /** The capture for a newly picked app, taken over by the capture thread. */
    private AudioRecord nextRecord;
    private final Object recordLock = new Object();
    private volatile String connectedTo = "";
    /** What the relay says is wrong with the speakers; empty when all is well. */
    private volatile String speakerNotice = "";
    /** Set by close code 4404 and kept over the following retries. */
    private volatile boolean speakerMissing = false;
    /** "This phone (no relay)", and whether this cast is holding the engine for it. */
    private boolean direct, engineHeld;
    /** Counts the tries, so that an engine start that comes too late is ignored. */
    private int attempt;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    // Reconnect diagnostics.
    private boolean everConnected;
    private long downSince;          // wall time the last drop was noticed, 0 if there was none
    private int tries;
    private long sleptAtDrop;
    private String lastError = "";
    private volatile String reconnectLine = "";
    // Sleep totals from the last two minute marks. The older one is the baseline for a drop,
    // because a drop during sleep may only be noticed after the phone wakes up.
    private volatile long olderSlept, newerSlept;

    // One instance each, so that a pending retry can be taken back.
    private final Runnable reconnect = this::connect;
    private final Runnable recheck = this::recheckNetwork;
    private final Runnable networkTick = new Runnable() {
        @Override
        public void run() {
            recheckNetwork();
            // The capture thread may have written its status just as the cast was put on hold.
            if (retry && blocked != NetPolicy.Verdict.ALLOWED) {
                status = blockedText(blocked);
            }
            main.postDelayed(this, NETWORK_CHECK_MS);
        }
    };
    private ConnectivityManager.NetworkCallback networkWatch, defaultNetworkWatch;
    private String shownNotification = "";

    /** "This phone (no relay)". Until the user chooses, it is that unless a relay address is saved. */
    static boolean isDirect(SharedPreferences prefs) {
        return prefs.getBoolean(PREF_DIRECT, prefs.getString("url", "").trim().isEmpty());
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || ACTION_STOP.equals(intent.getAction())) {
            shutdown("Stopped");
            // The user asked for this, so there is nothing to explain later.
            prefs().edit().remove(PREF_STOP_REASON).remove(PREF_STOP_TIME).apply();
            stopSelf();
            return START_NOT_STICKY;
        }
        if (ACTION_DELAY.equals(intent.getAction())) {
            // Only for a cast that is already going; this must never start one.
            if (!running) {
                stopSelf(startId);
                return START_NOT_STICKY;
            }
            // connect() reads the saved value, so later reconnects use it as well.
            WebSocket ws = socket;
            if (ws != null) {
                ws.send("{\"type\":\"delay\",\"ms\":"
                        + intent.getIntExtra(EXTRA_DELAY, DEFAULT_DELAY_MS) + "}");
            }
            return START_NOT_STICKY;
        }
        if (ACTION_VOLUME.equals(intent.getAction())) {
            if (!running) {
                stopSelf(startId);
                return START_NOT_STICKY;
            }
            WebSocket ws = socket;
            int level = intent.getIntExtra(EXTRA_VOLUME, -1);
            if (ws != null && level >= 0) {
                ws.send("{\"type\":\"volume\",\"level\":" + level + "}");
                speakerVolume = level;
            }
            return START_NOT_STICKY;
        }
        if (ACTION_APP.equals(intent.getAction())) {
            if (!running) {
                stopSelf(startId);
                return START_NOT_STICKY;
            }
            try {
                AudioRecord next = buildRecord(intent.getIntExtra(EXTRA_UID, -1));
                synchronized (recordLock) {
                    if (nextRecord != null) {
                        nextRecord.release();
                    }
                    nextRecord = next;
                }
            } catch (Exception | Error e) {
                Log.w(TAG, "Could not switch the captured app", e);
            }
            return START_NOT_STICKY;
        }
        if (ACTION_NETWORK.equals(intent.getAction())) {
            if (!running) {
                stopSelf(startId);
                return START_NOT_STICKY;
            }
            recheckNetwork();
            return START_NOT_STICKY;
        }
        if (running) {
            return START_NOT_STICKY;
        }

        createChannel();
        startForeground(CASTING_NOTIFICATION, buildNotification("SoundRipple: starting", "Getting ready"),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);

        direct = intent.getBooleanExtra(EXTRA_DIRECT, false);
        // One relay address per line, tried in order (LAN first, then VPN or public ones).
        String raw = intent.getStringExtra(EXTRA_URL);
        // In direct mode there is one, which connect() gets from the engine each time.
        urls = direct ? new String[]{""}
                : raw == null || raw.trim().isEmpty() ? new String[0] : raw.trim().split("\\s+");
        urlIndex = 0;
        String rawTargets = intent.getStringExtra(EXTRA_TARGETS);
        targets = rawTargets == null || rawTargets.trim().isEmpty()
                ? new String[0] : rawTargets.trim().split("\n");
        if (urls.length == 0) {
            shutdown("No relay address set");
            stopSelf();
            return START_NOT_STICKY;
        }
        // The engine in this app has no default speakers.
        if (direct && targets.length == 0) {
            shutdown("No speaker chosen");
            stopSelf();
            return START_NOT_STICKY;
        }
        cfId = direct ? null : intent.getStringExtra(EXTRA_CF_ID);
        cfSecret = direct ? null : intent.getStringExtra(EXTRA_CF_SECRET);

        MediaProjectionManager mpm = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        final MediaProjection current = mpm.getMediaProjection(intent.getIntExtra(EXTRA_CODE, 0),
                projectionData(intent));
        if (current == null) {
            shutdown("Screen capture permission was not granted");
            stopSelf();
            return START_NOT_STICKY;
        }
        projection = current;
        current.registerCallback(new MediaProjection.Callback() {
            @Override
            public void onStop() {
                // Also fires after our own stop() in shutdown(), possibly late.
                if (current != projection) {
                    return;
                }
                String reason = "Capture stopped by the system";
                shutdown(reason);
                notifyStopped(reason);
                stopSelf();
            }
        }, main);

        try {
            int uid = intent.getIntExtra(EXTRA_UID, -1);
            record = buildRecord(uid);
        } catch (Exception | Error e) {
            shutdown("Could not start audio capture: " + e.getMessage());
            stopSelf();
            return START_NOT_STICKY;
        }

        if (intent.getBooleanExtra(EXTRA_MUTE, false)) {
            // One step, never 0: some players pause or mute themselves at 0, and other apps
            // stay usable with the volume keys. The capture is not affected by this level.
            try {
                AudioManager am = getSystemService(AudioManager.class);
                int level = am.getStreamVolume(AudioManager.STREAM_MUSIC);
                if (level > 1 && volumeBefore < 0) {
                    am.setStreamVolume(AudioManager.STREAM_MUSIC, 1, 0);
                    volumeBefore = level;
                }
            } catch (RuntimeException ignored) {
            }
        }

        running = true;
        retry = true;
        status = "Connecting...";
        speakerMissing = false;
        everConnected = false;
        downSince = 0;
        reconnectLine = "";
        olderSlept = newerSlept = sleptSoFar();
        prefs().edit().putBoolean(PREF_CASTING, true)
                .putLong(PREF_ALIVE_TIME, System.currentTimeMillis())
                .remove(PREF_STOP_REASON).remove(PREF_STOP_TIME).apply();
        getSystemService(NotificationManager.class).cancel(STOPPED_NOTIFICATION);
        acquireLocks();
        if (direct) {
            DirectEngine.hold(this);
            engineHeld = true;
        }
        blocked = NetPolicy.Verdict.ALLOWED;
        shownNotification = "";
        watchNetwork();
        connect();
        captureThread = new Thread(this::captureLoop, "soundripple-capture");
        captureThread.start();
        return START_NOT_STICKY;
    }

    /** The typed getter only exists from Android 13, and is unreliable on 13 itself. */
    @SuppressWarnings("deprecation")
    private static Intent projectionData(Intent intent) {
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE
                ? intent.getParcelableExtra(EXTRA_DATA, Intent.class)
                : intent.getParcelableExtra(EXTRA_DATA);
    }

    private AudioRecord buildRecord(int uid) {
        AudioPlaybackCaptureConfiguration.Builder cfgBuilder =
                new AudioPlaybackCaptureConfiguration.Builder(projection)
                        .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                        .addMatchingUsage(AudioAttributes.USAGE_GAME)
                        .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN);
        if (uid >= 0) {
            cfgBuilder.addMatchingUid(uid);
        }
        AudioFormat fmt = new AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(SAMPLE_RATE)
                .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
                .build();
        int min = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_STEREO,
                AudioFormat.ENCODING_PCM_16BIT);
        return new AudioRecord.Builder()
                .setAudioFormat(fmt)
                .setBufferSizeInBytes(Math.max(min, 16384) * 2)
                .setAudioPlaybackCaptureConfig(cfgBuilder.build())
                .build();
    }

    private static int peakOf(byte[] buf, int n) {
        int peak = 0;
        for (int i = 0; i + 1 < n; i += 2) {
            int s = (short) ((buf[i] & 0xff) | (buf[i + 1] << 8));
            int a = s < 0 ? -s : s;
            if (a > peak) {
                peak = a;
            }
        }
        return peak;
    }

    private void connect() {
        main.removeCallbacks(reconnect);
        if (!running || !retry) {
            return;
        }
        blocked = checkNetwork();
        if (blocked != NetPolicy.Verdict.ALLOWED) {
            holdForNetwork();
            return;
        }
        // A new connection starts clean; the relay reports again if something is still wrong.
        speakerNotice = "";
        speakerVolume = -1;
        if (downSince != 0) {
            tries++;
        }
        final int mine = ++attempt;
        if (!direct) {
            open(urls[urlIndex], hostOf(urls[urlIndex]));
            return;
        }
        showStatus("Starting the engine on this phone");
        publish();
        DirectEngine.start(this, (address, evidence) -> {
            // Too late: stopped or put on hold meanwhile, or a newer try is under way.
            if (mine != attempt || !running || !retry || blocked != NetPolicy.Verdict.ALLOWED) {
                return;
            }
            if (address == null) {
                // Trying again would fail the same way, so end the cast and say why.
                shutdown(evidence);
                notifyStopped(evidence);
                stopSelf();
                return;
            }
            open(address, OWN_ENGINE);
        });
    }

    private void open(String url, final String where) {
        Log.i(TAG, "Connecting to " + where);
        showStatus("Connecting to " + where);
        publish();
        // OkHttp reads ws:// and wss:// as http:// and https://; the chosen speakers go in
        // as repeated target= parameters, none means the relay's own default speakers.
        HttpUrl parsed = HttpUrl.parse(url.replaceFirst("^ws", "http"));
        if (parsed == null) {
            status = "Bad relay address: " + where;
            nextAddress();
            return;
        }
        HttpUrl.Builder hb = parsed.newBuilder();
        for (String t : targets) {
            hb.addQueryParameter("target", t);
        }
        hb.setQueryParameter("delay", String.valueOf(prefs().getInt(PREF_DELAY, DEFAULT_DELAY_MS)));
        Request.Builder rb = new Request.Builder().url(hb.build());
        if (cfId != null && !cfId.isEmpty()) {
            rb.header("CF-Access-Client-Id", cfId);
            rb.header("CF-Access-Client-Secret", cfSecret == null ? "" : cfSecret);
        }
        // The callbacks that change state are handed to the main thread. connect() runs there
        // too, so "socket" is set by then, and a socket dropped by shutdown() is ignored.
        // The engine is on this phone: a proxy set for the Wi-Fi must not see its address.
        OkHttpClient used = direct ? client.newBuilder().proxy(Proxy.NO_PROXY).build() : client;
        socket = used.newWebSocket(rb.build(), new WebSocketListener() {
            // The relay's close code. The close can still end in onFailure, when our reply is
            // stuck behind audio that the relay is no longer reading.
            private volatile int closeCode = 0;

            @Override
            public void onOpen(WebSocket ws, Response response) {
                main.post(() -> {
                    if (ws == socket) {
                        opened(ws, where);
                    }
                });
            }

            @Override
            public void onMessage(WebSocket ws, String text) {
                if (ws != socket) {
                    return;
                }
                int level = parseVolume(text);
                if (level >= 0) {
                    speakerVolume = level;
                    return;
                }
                String notice = parseSpeakerNotice(text);
                if (notice != null) {
                    // The capture loop puts it on screen with its next status update.
                    speakerNotice = notice;
                    // The relay only reports on speakers it has found.
                    speakerMissing = false;
                    main.post(CaptureService.this::publish);
                }
            }

            @Override
            public void onClosing(WebSocket ws, int code, String reason) {
                closeCode = code;
                // Finish the close handshake so the relay is not left waiting.
                ws.close(1000, null);
            }

            @Override
            public void onClosed(WebSocket ws, int code, String reason) {
                main.post(() -> {
                    if (ws == socket) {
                        closed(code);
                    }
                });
            }

            @Override
            public void onFailure(WebSocket ws, Throwable t, Response response) {
                // Only the kind of error is kept: a message could hold the address.
                String error = response != null && response.code() != 101 ? "HTTP " + response.code()
                        : t instanceof SocketTimeoutException ? "timeout" : t.getClass().getSimpleName();
                main.post(() -> {
                    if (ws != socket) {
                        return;
                    }
                    if (closeCode == 4401 || closeCode == 4404) {
                        closed(closeCode);
                    } else {
                        // The engine's address is made by the app, so only the kind is shown.
                        failed(where, direct ? error : t.getMessage(), error);
                    }
                });
            }
        });
    }

    private void opened(WebSocket ws, String where) {
        connected = true;
        everConnected = true;
        connectedTo = where;
        if (downSince != 0) {
            reconnectLine = describeReconnect();
            Log.i(TAG, reconnectLine);
        }
        if (speakerMissing) {
            main.postDelayed(() -> {
                if (ws == socket && connected) {
                    speakerMissing = false;
                    publish();
                }
            }, SPEAKER_FOUND_MS);
        }
        showStatus("Connected to " + where + ", waiting for audio");
        publish();
    }

    private void closed(int code) {
        boolean wasConnected = connected;
        connected = false;
        if (code == 4401) {
            retry = false;
            speakerMissing = false;
            status = "Relay rejected the token";
            releaseLocks();
        } else if (code == 4404) {
            // Not a new drop: an outage already being measured stays as it is.
            speakerMissing = true;
            reconnectLine = "";
            urlIndex = 0;
            status = SPEAKER_MISSING;
            main.postDelayed(reconnect, SPEAKER_RETRY_MS);
        } else {
            noteDrop(wasConnected,
                    (direct ? "the engine" : "relay") + " closed the connection (code " + code + ")");
            speakerMissing = false;
            // Start again from the top of the list, the nearest address first.
            urlIndex = 0;
            status = "Disconnected, retrying";
            main.postDelayed(reconnect, NEXT_ADDRESS_MS);
        }
        publish();
    }

    private void failed(String where, String message, String error) {
        boolean wasConnected = connected;
        connected = false;
        noteDrop(wasConnected, error);
        // Another address may still answer, so only a whole failed round ends "not found".
        if (wasConnected || urlIndex == urls.length - 1) {
            speakerMissing = false;
        }
        if (!speakerMissing) {
            status = "Cannot reach " + where + " (" + message + ")";
        }
        publish();
        nextAddress();
    }

    /** Called for a lost connection and for every failed try. */
    private void noteDrop(boolean wasConnected, String error) {
        lastError = error;
        reconnectLine = "";
        long now = System.currentTimeMillis();
        Log.i(TAG, (wasConnected ? "Disconnected " : "Connection try failed ") + clock(now) + ": " + error);
        // A drop while the speaker is still missing belongs to the outage already measured.
        if (everConnected && (downSince == 0 || (wasConnected && !speakerMissing))) {
            downSince = now;
            tries = 0;
            sleptAtDrop = olderSlept;
        }
    }

    private String describeReconnect() {
        long now = System.currentTimeMillis();
        long down = now - downSince;
        long slept = sleptSoFar() - sleptAtDrop;
        return "Reconnected " + clock(now) + " after " + duration(down) + ", " + tries
                + (tries == 1 ? " try" : " tries") + ", phone slept " + duration(slept)
                + (slept > down ? " (partly before the drop was noticed)" : "")
                + ". Last error: " + lastError;
    }

    /** Total time the phone has spent in deep sleep since it booted. */
    private static long sleptSoFar() {
        return SystemClock.elapsedRealtime() - SystemClock.uptimeMillis();
    }

    private static String clock(long time) {
        return new SimpleDateFormat("HH:mm", Locale.getDefault()).format(new Date(time));
    }

    private static String duration(long ms) {
        return ms < 60000 ? (ms + 500) / 1000 + " s" : (ms + 30000) / 60000 + " min";
    }

    /** Try the next address; after a full round through the list, wait before starting over. */
    private void nextAddress() {
        if (!running || !retry) {
            return;
        }
        urlIndex = (urlIndex + 1) % urls.length;
        main.postDelayed(reconnect, urlIndex == 0 ? RETRY_MS : NEXT_ADDRESS_MS);
    }

    /** Host and port only, so the token in the query string is never shown. */
    private static String hostOf(String url) {
        try {
            java.net.URI u = java.net.URI.create(url);
            if (u.getHost() == null) {
                return "relay";   // never the whole line, which holds the token
            }
            String h = u.getHost();
            return u.getPort() > 0 ? h + ":" + u.getPort() : h;
        } catch (Exception e) {
            return "relay";
        }
    }

    /** The level of a "volume" message from the relay, or -1 for anything else. */
    private static int parseVolume(String text) {
        try {
            JSONObject message = new JSONObject(text);
            int level = message.optInt("level", -1);
            return "volume".equals(message.optString("type")) && level <= 100 ? level : -1;
        } catch (JSONException e) {
            return -1;
        }
    }

    /**
     * The status text for a "speakers" message from the relay (see relay.py): empty when
     * everything is back to normal, null for an unknown or malformed message.
     */
    private static String parseSpeakerNotice(String text) {
        try {
            JSONObject message = new JSONObject(text);
            if (!"speakers".equals(message.optString("type"))) {
                return null;
            }
            // Speakers that closed this cast's session themselves. The key is left out when
            // there are none, and older relays never send it. Its names are in "taken" too.
            JSONArray outside = message.optJSONArray("outside");
            if (outside == null) {
                outside = new JSONArray();
            }
            Set<String> stopped = new HashSet<>();
            for (int i = 0; i < outside.length(); i++) {
                stopped.add(outside.getString(i));
            }
            JSONArray allTaken = message.getJSONArray("taken");
            JSONArray others = new JSONArray();
            for (int i = 0; i < allTaken.length(); i++) {
                if (!stopped.contains(allTaken.getString(i))) {
                    others.put(allTaken.getString(i));
                }
            }
            String taken = joinNames(others);
            String unreachable = joinNames(message.getJSONArray("unreachable"));
            String notice = outside.length() == 0 ? "" : joinNames(outside)
                    + " stopped taking this audio, probably for another device. To take it back, "
                    + "pause for 5 seconds and play again";
            if (!taken.isEmpty()) {
                notice += (notice.isEmpty() ? "" : "\n") + "Another device is playing on " + taken;
            }
            if (!unreachable.isEmpty()) {
                notice += (notice.isEmpty() ? "" : "\n") + "Cannot reach " + unreachable + ", retrying";
            }
            return notice;
        } catch (JSONException e) {
            return null;
        }
    }

    private static String joinNames(JSONArray names) throws JSONException {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < names.length(); i++) {
            sb.append(i == 0 ? "" : ", ").append(names.getString(i));
        }
        return sb.toString();
    }

    /**
     * Status with any speaker notice kept above it and the last reconnect below. While the
     * speaker is missing that message replaces all of it, so it does not flicker.
     */
    private void showStatus(String text) {
        NetPolicy.Verdict held = blocked;
        if (held != NetPolicy.Verdict.ALLOWED) {
            status = blockedText(held);
            return;
        }
        if (speakerMissing) {
            status = SPEAKER_MISSING;
            return;
        }
        String notice = speakerNotice;
        String shown = notice.isEmpty() ? text : notice + "\n" + text;
        String line = reconnectLine;
        status = line.isEmpty() ? shown : shown + "\n" + line;
    }

    private static String blockedText(NetPolicy.Verdict why) {
        if (why == NetPolicy.Verdict.NO_LOCAL_NETWORK) {
            return "Waiting: this phone is not on Wi-Fi or Ethernet, which This phone (no relay) needs "
                    + "to reach the speakers. Casting resumes by itself once it is.";
        }
        return why == NetPolicy.Verdict.DATA_SAVER
                ? "Waiting: Data Saver restricts SoundRipple on this network, so nothing is sent. "
                        + "Casting resumes by itself on Wi-Fi that is not metered, or when Data Saver allows it."
                : "Waiting: this is mobile data or metered Wi-Fi, and casting on it is off, so nothing "
                        + "is sent. Casting resumes by itself on Wi-Fi that is not metered, or when you allow it.";
    }

    private void watchNetwork() {
        ConnectivityManager cm = getSystemService(ConnectivityManager.class);
        try {
            // A plain request leaves VPNs out, so these are the networks underneath.
            networkWatch = networkCallback();
            cm.registerNetworkCallback(new NetworkRequest.Builder()
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), networkWatch, main);
            defaultNetworkWatch = networkCallback();
            cm.registerDefaultNetworkCallback(defaultNetworkWatch, main);
        } catch (RuntimeException e) {
            // The timed check below still works.
            Log.w(TAG, "Cannot watch the network", e);
        }
        main.postDelayed(networkTick, NETWORK_CHECK_MS);
    }

    private ConnectivityManager.NetworkCallback networkCallback() {
        return new ConnectivityManager.NetworkCallback() {
            // Posted: the network state is not settled while a callback is still running.
            @Override
            public void onAvailable(Network network) {
                main.post(recheck);
            }

            @Override
            public void onLost(Network network) {
                main.post(recheck);
            }

            @Override
            public void onCapabilitiesChanged(Network network, NetworkCapabilities capabilities) {
                main.post(recheck);
            }
        };
    }

    private void unwatchNetwork() {
        ConnectivityManager cm = getSystemService(ConnectivityManager.class);
        for (ConnectivityManager.NetworkCallback watch
                : new ConnectivityManager.NetworkCallback[]{networkWatch, defaultNetworkWatch}) {
            if (watch != null) {
                try {
                    cm.unregisterNetworkCallback(watch);
                } catch (RuntimeException e) {
                    Log.w(TAG, "Network watch was not registered", e);
                }
            }
        }
        networkWatch = defaultNetworkWatch = null;
    }

    private NetPolicy.Verdict checkNetwork() {
        return direct ? NetworkCheck.checkDirect(this) : NetworkCheck.check(this);
    }

    /** On a network change or a switch change: stop sending, or carry on. */
    private void recheckNetwork() {
        if (!running || !retry) {
            return;
        }
        NetPolicy.Verdict now = checkNetwork();
        if (now == blocked) {
            return;
        }
        blocked = now;
        if (now == NetPolicy.Verdict.ALLOWED) {
            urlIndex = 0;
            connect();
        } else {
            holdForNetwork();
        }
    }

    /** Drop the connection and wait. A VPN can keep a socket alive from Wi-Fi onto mobile data. */
    private void holdForNetwork() {
        main.removeCallbacks(reconnect);
        boolean wasConnected = connected;
        connected = false;
        WebSocket ws = socket;
        socket = null;                  // first, so its callbacks are ignored
        if (ws != null) {
            ws.cancel();                // unlike close(), throws away the queued audio
        }
        if (wasConnected) {
            noteDrop(true, "network not allowed for casting");
        }
        speakerNotice = "";
        speakerVolume = -1;
        speakerMissing = false;
        reconnectLine = "";
        status = blockedText(blocked);
        publish();
    }

    /** Bring the notification and the tile up to date. Main thread only. */
    private void publish() {
        if (!running) {
            return;
        }
        String speakers = targets.length == 0
                ? "the relay's default speakers" : String.join(", ", targets);
        String title;
        String text;
        if (!retry) {
            phase = Phase.WAITING;
            title = "SoundRipple: not casting";
            text = "The relay rejected the token. Press Stop, fix the address and start again.";
        } else if (blocked == NetPolicy.Verdict.NO_LOCAL_NETWORK) {
            phase = Phase.BLOCKED;
            title = "SoundRipple: waiting for Wi-Fi";
            text = "Nothing is sent. This phone (no relay) needs Wi-Fi or Ethernet.\nSpeakers: " + speakers;
        } else if (blocked != NetPolicy.Verdict.ALLOWED) {
            phase = Phase.BLOCKED;
            boolean saver = blocked == NetPolicy.Verdict.DATA_SAVER;
            title = saver ? "SoundRipple: blocked by Data Saver" : "SoundRipple: blocked on mobile data";
            text = (saver ? "Nothing is sent. Waiting for unmetered Wi-Fi, or for Data Saver to allow it."
                    : "Nothing is sent. Waiting for unmetered Wi-Fi. Tap to open the app and allow "
                    + "mobile data and metered Wi-Fi.")
                    + "\nSpeakers: " + speakers;
        } else if (speakerMissing) {
            phase = Phase.WAITING;
            title = "SoundRipple: waiting for the speaker";
            text = SPEAKER_MISSING + "\nSpeakers: " + speakers;
        } else if (!connected) {
            phase = Phase.WAITING;
            title = direct ? "SoundRipple: starting" : "SoundRipple: waiting for the relay";
            text = "Connecting. Speakers: " + speakers;
        } else {
            phase = Phase.CASTING;
            title = "SoundRipple: casting";
            String notice = speakerNotice;
            text = "To " + speakers + (notice.isEmpty() ? "" : "\n" + notice);
        }
        CastTile.refresh();
        String next = title + "\n" + text;
        if (!next.equals(shownNotification)) {
            shownNotification = next;
            getSystemService(NotificationManager.class)
                    .notify(CASTING_NOTIFICATION, buildNotification(title, text));
        }
    }

    private void captureLoop() {
        byte[] buf = new byte[4096];
        long started = System.currentTimeMillis();
        long lastLoud = started;
        boolean everLoud = false;
        long lastAliveMark = started;
        try {
            record.startRecording();
            while (running) {
                synchronized (recordLock) {
                    if (running && nextRecord != null) {
                        record.release();
                        record = nextRecord;
                        nextRecord = null;
                        record.startRecording();
                    }
                }
                int n = record.read(buf, 0, buf.length);
                if (n <= 0) {
                    continue;
                }
                int peak = peakOf(buf, n);
                long now = System.currentTimeMillis();
                if (peak > 8) {
                    lastLoud = now;
                    everLoud = true;
                }
                if (now - lastAliveMark > ALIVE_EVERY_MS) {
                    lastAliveMark = now;
                    prefs().edit().putLong(PREF_ALIVE_TIME, now).apply();
                    olderSlept = newerSlept;
                    newerSlept = sleptSoFar();
                }
                WebSocket ws = socket;
                if (!connected || ws == null) {
                    continue;
                }
                if (now - lastLoud > SILENCE_PAUSE_MS) {
                    showStatus(!everLoud && now - started > NO_AUDIO_WARN_MS
                            ? "Connected, but no sound captured. Is the chosen app playing? "
                                    + "Some apps block capture."
                            : "Connected to " + connectedTo + ", no audio playing");
                    continue;
                }
                if (ws.queueSize() < MAX_QUEUE_BYTES) {
                    ws.send(ByteString.of(buf, 0, n));
                }
                showStatus("Streaming to " + connectedTo + ", level " + (peak * 100 / 32768) + "%");
            }
        } catch (Exception e) {
            status = "Capture error: " + e.getMessage();
        }
    }

    private void shutdown(String finalStatus) {
        retry = false;
        running = false;
        connected = false;
        unwatchNetwork();
        main.removeCallbacksAndMessages(null);
        blocked = NetPolicy.Verdict.ALLOWED;
        phase = Phase.IDLE;
        WebSocket ws = socket;
        if (ws != null) {
            ws.close(1000, "bye");
            socket = null;
        }
        if (engineHeld) {
            // After the socket is closed: the engine then ends the speaker sessions properly.
            engineHeld = false;
            DirectEngine.release();
        }
        speakerNotice = "";
        speakerVolume = -1;
        synchronized (recordLock) {
            if (nextRecord != null) {
                nextRecord.release();
                nextRecord = null;
            }
            if (record != null) {
                try {
                    record.stop();
                } catch (Exception ignored) {
                }
                record.release();
                record = null;
            }
        }
        if (projection != null) {
            // Cleared first, so the onStop callback sees that this one is no longer current.
            MediaProjection old = projection;
            projection = null;
            old.stop();
        }
        if (volumeBefore >= 0) {
            try {
                AudioManager am = getSystemService(AudioManager.class);
                // Only if it is still where the cast left it: a level set since then is wanted.
                if (am.getStreamVolume(AudioManager.STREAM_MUSIC) == 1) {
                    am.setStreamVolume(AudioManager.STREAM_MUSIC, volumeBefore, 0);
                }
            } catch (RuntimeException ignored) {
            }
            volumeBefore = -1;
        }
        releaseLocks();
        prefs().edit().putBoolean(PREF_CASTING, false)
                .putString(PREF_STOP_REASON, finalStatus)
                .putLong(PREF_STOP_TIME, System.currentTimeMillis()).apply();
        Log.i(TAG, "Stopped: " + finalStatus);
        status = finalStatus;
        CastTile.refresh();
    }

    /** The app was swiped out of recents. Casting carries on unless the user switched that off. */
    @Override
    public void onTaskRemoved(Intent rootIntent) {
        if (running && !prefs().getBoolean(PREF_KEEP, true)) {
            shutdown("Stopped");
            prefs().edit().remove(PREF_STOP_REASON).remove(PREF_STOP_TIME).apply();
            stopSelf();
        }
        super.onTaskRemoved(rootIntent);
    }

    @Override
    public void onDestroy() {
        if (running) {
            shutdown("The capture service was closed");
        }
        super.onDestroy();
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    /** Keep the CPU and Wi-Fi awake while casting: Handler timers stop in deep sleep. */
    @SuppressWarnings("deprecation")
    private void acquireLocks() {
        try {
            wakeLock = getSystemService(PowerManager.class)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "soundripple:cast");
            wakeLock.setReferenceCounted(false);
            wakeLock.acquire();
        } catch (Exception e) {
            Log.w(TAG, "No wake lock", e);
        }
        try {
            // Only counts up to Android 13. From 14 the system turns it into a low latency
            // lock, which is active only with the screen on and this app in front.
            wifiLock = getApplicationContext().getSystemService(WifiManager.class)
                    .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "soundripple:cast");
            wifiLock.setReferenceCounted(false);
            wifiLock.acquire();
        } catch (Exception e) {
            Log.w(TAG, "No Wi-Fi lock", e);
        }
    }

    private void releaseLocks() {
        try {
            if (wakeLock != null) {
                wakeLock.release();
            }
        } catch (Exception e) {
            Log.w(TAG, "Wake lock release failed", e);
        }
        wakeLock = null;
        try {
            if (wifiLock != null) {
                wifiLock.release();
            }
        } catch (Exception e) {
            Log.w(TAG, "Wi-Fi lock release failed", e);
        }
        wifiLock = null;
    }

    /** Tell the user that the cast ended without them asking. Tapping it opens the app. */
    private void notifyStopped(String reason) {
        Intent open = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        getSystemService(NotificationManager.class).notify(STOPPED_NOTIFICATION,
                new Notification.Builder(this, CHANNEL)
                        .setContentTitle("SoundRipple stopped casting")
                        .setContentText(reason)
                        .setSmallIcon(R.drawable.ic_stat_soundripple)
                        .setContentIntent(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE))
                        .setAutoCancel(true)
                        .build());
    }

    private void createChannel() {
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "SoundRipple", NotificationManager.IMPORTANCE_LOW));
    }

    private Notification buildNotification(String title, String text) {
        Intent open = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        Intent stop = new Intent(this, CaptureService.class).setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(this, 0, stop, PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setSmallIcon(R.drawable.ic_stat_soundripple)
                .setContentIntent(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE))
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .addAction(new Notification.Action.Builder(null, "Stop", stopPi).build())
                .build();
    }
}
