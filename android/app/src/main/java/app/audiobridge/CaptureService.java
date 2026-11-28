package app.audiobridge;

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
import android.net.wifi.WifiManager;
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

import java.net.SocketTimeoutException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.TimeUnit;

/**
 * Captures the phone's media playback audio (AudioPlaybackCapture) and sends it
 * as raw 16 bit stereo 44100 Hz PCM over a WebSocket to the AudioBridge relay.
 */
public class CaptureService extends Service {
    public static final String ACTION_START = "app.audiobridge.START";
    public static final String ACTION_STOP = "app.audiobridge.STOP";
    public static final String EXTRA_CODE = "code";
    public static final String EXTRA_DATA = "data";
    public static final String EXTRA_URL = "url";
    public static final String EXTRA_CF_ID = "cfid";
    public static final String EXTRA_CF_SECRET = "cfsecret";
    /** Capture only this app's audio; -1 means every app. */
    public static final String EXTRA_UID = "uid";
    /** Turn the phone's own media volume down to 0 while casting, restore it afterwards. */
    public static final String EXTRA_MUTE = "mute";
    /** Speakers to play on, one name per line; empty means the relay's defaults. */
    public static final String EXTRA_TARGETS = "targets";
    /** The delay setting changed during a cast; EXTRA_DELAY holds it in ms. */
    public static final String ACTION_DELAY = "app.audiobridge.DELAY";
    public static final String EXTRA_DELAY = "delay";

    /** SharedPreferences file and keys that the activity uses too. */
    public static final String PREFS = "audiobridge";
    public static final String PREF_DELAY = "delay";
    public static final int DEFAULT_DELAY_MS = 200;
    /** True from the start of a cast until shutdown() runs. */
    public static final String PREF_CASTING = "casting";
    public static final String PREF_ALIVE_TIME = "aliveTime";
    public static final String PREF_STOP_REASON = "stopReason";
    public static final String PREF_STOP_TIME = "stopTime";

    private static final String TAG = "AudioBridge";
    private static final String CHANNEL = "audiobridge";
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

    /** Read by the activity to show what is happening. */
    public static volatile boolean running = false;
    public static volatile String status = "Idle";

    private final Handler main = new Handler(Looper.getMainLooper());
    private final OkHttpClient client = new OkHttpClient.Builder()
            .pingInterval(15, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            // Fail fast so the next address in the list is tried quickly.
            .connectTimeout(3, TimeUnit.SECONDS)
            .build();

    private MediaProjection projection;
    private AudioRecord record;
    private volatile AudioRecord probe;          // unfiltered twin used to detect a scope mismatch
    private static final long WIDEN_AFTER_MS = 4000;
    private Thread captureThread;
    private volatile WebSocket socket;
    private volatile boolean connected = false;
    private volatile boolean retry = true;
    private String[] urls;
    private String[] targets = new String[0];
    private int urlIndex = 0;
    private String cfId, cfSecret;
    private int savedVolume = -1;
    private volatile String connectedTo = "";
    /** What the relay says is wrong with the speakers; empty when all is well. */
    private volatile String speakerNotice = "";
    /** Set by close code 4404 and kept over the following retries. */
    private volatile boolean speakerMissing = false;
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
        if (running) {
            return START_NOT_STICKY;
        }

        startForeground(1, buildNotification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);

        // One relay address per line, tried in order (LAN first, then VPN or public ones).
        String raw = intent.getStringExtra(EXTRA_URL);
        urls = raw == null || raw.trim().isEmpty() ? new String[0] : raw.trim().split("\\s+");
        urlIndex = 0;
        String rawTargets = intent.getStringExtra(EXTRA_TARGETS);
        targets = rawTargets == null || rawTargets.trim().isEmpty()
                ? new String[0] : rawTargets.trim().split("\n");
        if (urls.length == 0) {
            shutdown("No relay address set");
            stopSelf();
            return START_NOT_STICKY;
        }
        cfId = intent.getStringExtra(EXTRA_CF_ID);
        cfSecret = intent.getStringExtra(EXTRA_CF_SECRET);

        MediaProjectionManager mpm = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        final MediaProjection current = mpm.getMediaProjection(intent.getIntExtra(EXTRA_CODE, 0),
                intent.getParcelableExtra(EXTRA_DATA, Intent.class));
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
            if (uid >= 0) {
                // Same projection without the app filter: if the filtered one stays silent
                // while this one hears sound, the choice made in Android's own dialog wins.
                probe = buildRecord(-1);
            }
        } catch (Exception | Error e) {
            shutdown("Could not start audio capture: " + e.getMessage());
            stopSelf();
            return START_NOT_STICKY;
        }

        if (intent.getBooleanExtra(EXTRA_MUTE, false)) {
            AudioManager am = getSystemService(AudioManager.class);
            savedVolume = am.getStreamVolume(AudioManager.STREAM_MUSIC);
            am.setStreamVolume(AudioManager.STREAM_MUSIC, 0, 0);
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
        connect();
        captureThread = new Thread(this::captureLoop, "audiobridge-capture");
        captureThread.start();
        return START_NOT_STICKY;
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
        if (!running || !retry) {
            return;
        }
        // A new connection starts clean; the relay reports again if something is still wrong.
        speakerNotice = "";
        if (downSince != 0) {
            tries++;
        }
        final String url = urls[urlIndex];
        final String where = hostOf(url);
        showStatus("Connecting to " + where);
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
        socket = client.newWebSocket(rb.build(), new WebSocketListener() {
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
                String notice = parseSpeakerNotice(text);
                if (notice != null) {
                    // The capture loop puts it on screen with its next status update.
                    speakerNotice = notice;
                    // The relay only reports on speakers it has found.
                    speakerMissing = false;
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
                        failed(where, t.getMessage(), error);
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
                }
            }, SPEAKER_FOUND_MS);
        }
        showStatus("Connected to " + where + ", waiting for audio");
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
            main.postDelayed(this::connect, SPEAKER_RETRY_MS);
        } else {
            noteDrop(wasConnected, "relay closed the connection (code " + code + ")");
            speakerMissing = false;
            // Start again from the top of the list, the nearest address first.
            urlIndex = 0;
            status = "Disconnected, retrying";
            main.postDelayed(this::connect, NEXT_ADDRESS_MS);
        }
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
        main.postDelayed(this::connect, urlIndex == 0 ? RETRY_MS : NEXT_ADDRESS_MS);
    }

    /** Host and port only, so the token in the query string is never shown. */
    private static String hostOf(String url) {
        try {
            java.net.URI u = java.net.URI.create(url);
            String h = u.getHost() == null ? url : u.getHost();
            return u.getPort() > 0 ? h + ":" + u.getPort() : h;
        } catch (Exception e) {
            return "relay";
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
            String taken = joinNames(message.getJSONArray("taken"));
            String unreachable = joinNames(message.getJSONArray("unreachable"));
            String notice = taken.isEmpty() ? "" : "Another device is playing on " + taken;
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
        if (speakerMissing) {
            status = SPEAKER_MISSING;
            return;
        }
        String notice = speakerNotice;
        String shown = notice.isEmpty() ? text : notice + "\n" + text;
        String line = reconnectLine;
        status = line.isEmpty() ? shown : shown + "\n" + line;
    }

    private void captureLoop() {
        byte[] buf = new byte[4096];
        long started = System.currentTimeMillis();
        long lastLoud = started;
        boolean everLoud = false;
        byte[] pbuf = new byte[4096];
        long probeLoud = 0;
        long lastVolumeCheck = 0;
        long lastAliveMark = started;
        boolean widened = false;
        try {
            record.startRecording();
            if (probe != null) {
                probe.startRecording();
            }
            while (running) {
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
                // Keep the phone speaker silent: some apps and the system put the volume back.
                if (savedVolume >= 0 && now - lastVolumeCheck > 500) {
                    lastVolumeCheck = now;
                    AudioManager am = getSystemService(AudioManager.class);
                    if (am.getStreamVolume(AudioManager.STREAM_MUSIC) != 0) {
                        am.setStreamVolume(AudioManager.STREAM_MUSIC, 0, 0);
                    }
                }
                if (probe != null) {
                    int pn = probe.read(pbuf, 0, pbuf.length, AudioRecord.READ_NON_BLOCKING);
                    if (pn > 0 && peakOf(pbuf, pn) > 8) {
                        probeLoud = now;
                    }
                    if (everLoud) {
                        // The chosen app is being heard, the probe is not needed.
                        probe.release();
                        probe = null;
                    } else if (probeLoud > 0 && now - started > WIDEN_AFTER_MS) {
                        // Silent for the chosen app, but sound exists in what Android allowed.
                        record.stop();
                        record.release();
                        record = probe;
                        probe = null;
                        widened = true;
                        continue;
                    }
                }
                WebSocket ws = socket;
                if (!connected || ws == null) {
                    continue;
                }
                if (now - lastLoud > SILENCE_PAUSE_MS) {
                    showStatus(!everLoud && now - started > NO_AUDIO_WARN_MS
                            ? "Connected, but no sound captured. Is the chosen app playing? "
                                    + "Some apps block capture, or pick All apps."
                            : "Connected to " + connectedTo + ", no audio playing");
                    continue;
                }
                if (ws.queueSize() < MAX_QUEUE_BYTES) {
                    ws.send(ByteString.of(buf, 0, n));
                }
                showStatus("Streaming to " + connectedTo + ", level " + (peak * 100 / 32768) + "%"
                        + (widened ? " (using what you picked in Android's dialog)" : ""));
            }
        } catch (Exception e) {
            status = "Capture error: " + e.getMessage();
        }
    }

    private void shutdown(String finalStatus) {
        retry = false;
        running = false;
        connected = false;
        main.removeCallbacksAndMessages(null);
        WebSocket ws = socket;
        if (ws != null) {
            ws.close(1000, "bye");
            socket = null;
        }
        speakerNotice = "";
        if (record != null) {
            try {
                record.stop();
            } catch (Exception ignored) {
            }
            record.release();
            record = null;
        }
        if (probe != null) {
            try {
                probe.release();
            } catch (Exception ignored) {
            }
            probe = null;
        }
        if (projection != null) {
            // Cleared first, so the onStop callback sees that this one is no longer current.
            MediaProjection old = projection;
            projection = null;
            old.stop();
        }
        if (savedVolume >= 0) {
            getSystemService(AudioManager.class).setStreamVolume(AudioManager.STREAM_MUSIC, savedVolume, 0);
            savedVolume = -1;
        }
        releaseLocks();
        prefs().edit().putBoolean(PREF_CASTING, false)
                .putString(PREF_STOP_REASON, finalStatus)
                .putLong(PREF_STOP_TIME, System.currentTimeMillis()).apply();
        status = finalStatus;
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
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "audiobridge:cast");
            wakeLock.setReferenceCounted(false);
            wakeLock.acquire();
        } catch (Exception e) {
            Log.w(TAG, "No wake lock", e);
        }
        try {
            // Only counts up to Android 13. From 14 the system turns it into a low latency
            // lock, which is active only with the screen on and this app in front.
            wifiLock = getApplicationContext().getSystemService(WifiManager.class)
                    .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "audiobridge:cast");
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
                        .setContentTitle("AudioBridge stopped casting")
                        .setContentText(reason)
                        .setSmallIcon(R.drawable.ic_stat_audiobridge)
                        .setContentIntent(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE))
                        .setAutoCancel(true)
                        .build());
    }

    private Notification buildNotification() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "AudioBridge",
                NotificationManager.IMPORTANCE_LOW));
        Intent stop = new Intent(this, CaptureService.class).setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(this, 0, stop, PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setContentTitle("AudioBridge is sending your audio")
                .setSmallIcon(R.drawable.ic_stat_audiobridge)
                .setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "Stop", stopPi).build())
                .build();
    }
}
