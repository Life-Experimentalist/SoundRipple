package app.audiobridge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioPlaybackCaptureConfiguration;
import android.media.AudioRecord;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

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

    private static final String CHANNEL = "audiobridge";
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

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || ACTION_STOP.equals(intent.getAction())) {
            shutdown("Stopped");
            stopSelf();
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
        projection = mpm.getMediaProjection(intent.getIntExtra(EXTRA_CODE, 0),
                intent.getParcelableExtra(EXTRA_DATA, Intent.class));
        if (projection == null) {
            shutdown("Screen capture permission was not granted");
            stopSelf();
            return START_NOT_STICKY;
        }
        projection.registerCallback(new MediaProjection.Callback() {
            @Override
            public void onStop() {
                shutdown("Capture stopped by the system");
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
        final String url = urls[urlIndex];
        final String where = hostOf(url);
        status = "Connecting to " + where;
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
        Request.Builder rb = new Request.Builder().url(hb.build());
        if (cfId != null && !cfId.isEmpty()) {
            rb.header("CF-Access-Client-Id", cfId);
            rb.header("CF-Access-Client-Secret", cfSecret == null ? "" : cfSecret);
        }
        socket = client.newWebSocket(rb.build(), new WebSocketListener() {
            @Override
            public void onOpen(WebSocket ws, Response response) {
                connected = true;
                connectedTo = where;
                status = "Connected to " + where + ", waiting for audio";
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
                }
            }

            @Override
            public void onClosing(WebSocket ws, int code, String reason) {
                // Finish the close handshake so the relay is not left waiting.
                ws.close(1000, null);
            }

            @Override
            public void onClosed(WebSocket ws, int code, String reason) {
                connected = false;
                if (code == 4401) {
                    retry = false;
                    status = "Relay rejected the token";
                } else if (code == 4404) {
                    retry = false;
                    status = "Relay found none of the chosen speakers";
                } else {
                    // Start again from the top of the list, the nearest address first.
                    urlIndex = 0;
                    status = "Disconnected, retrying";
                    main.postDelayed(CaptureService.this::connect, NEXT_ADDRESS_MS);
                }
            }

            @Override
            public void onFailure(WebSocket ws, Throwable t, Response response) {
                connected = false;
                status = "Cannot reach " + where + " (" + t.getMessage() + ")";
                nextAddress();
            }
        });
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

    /** Status from the capture loop, with any speaker notice kept above it. */
    private void showStatus(String text) {
        String notice = speakerNotice;
        status = notice.isEmpty() ? text : notice + "\n" + text;
    }

    private void captureLoop() {
        byte[] buf = new byte[4096];
        long started = System.currentTimeMillis();
        long lastLoud = started;
        boolean everLoud = false;
        byte[] pbuf = new byte[4096];
        long probeLoud = 0;
        long lastVolumeCheck = 0;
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
            projection.stop();
            projection = null;
        }
        if (savedVolume >= 0) {
            getSystemService(AudioManager.class).setStreamVolume(AudioManager.STREAM_MUSIC, savedVolume, 0);
            savedVolume = -1;
        }
        status = finalStatus;
    }

    @Override
    public void onDestroy() {
        if (running) {
            shutdown("Stopped");
        }
        super.onDestroy();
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
