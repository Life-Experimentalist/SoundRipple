package app.audiobridge;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The text behind "Share debug log": what the app knows about itself and its own log,
 * with the secrets taken out. An app can read only its own log lines, so nothing from
 * other apps is in it.
 */
final class DebugReport {
    // An Intent holds about 1 MB in all, and chat apps cut long text sooner.
    private static final int MAX_LOG_CHARS = 60_000;
    private static final String HIDDEN = "[hidden]";
    private static final Pattern TOKEN = Pattern.compile("(?i)(token=)[^&\\s\"']+");
    private static final Pattern ACCESS =
            Pattern.compile("(?i)(CF-Access-Client-(?:Id|Secret)[\"']?\\s*[:=,]\\s*[\"']?)[^\\s\"',)}]+");

    private DebugReport() {
    }

    /** Not for the main thread. */
    static String build(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(CaptureService.PREFS, Context.MODE_PRIVATE);
        List<String> secrets = secrets(prefs.getString("url", ""),
                prefs.getString("cfid", ""), prefs.getString("cfsecret", ""));
        boolean direct = CaptureService.isDirect(prefs);

        StringBuilder head = new StringBuilder("AudioBridge debug log\n");
        line(head, "Made", time(System.currentTimeMillis()));
        line(head, "App", version(context));
        line(head, "Android", Build.VERSION.RELEASE + " (API " + Build.VERSION.SDK_INT + ")");
        line(head, "Phone", Build.MANUFACTURER + " " + Build.MODEL);
        line(head, "Mode", direct ? "this phone (no relay)" : "relay");
        line(head, "Delay", prefs.getInt(CaptureService.PREF_DELAY, CaptureService.DEFAULT_DELAY_MS) + " ms");
        line(head, "Mobile data allowed", String.valueOf(prefs.getBoolean(CaptureService.PREF_MOBILE, false)));
        line(head, "Status now", CaptureService.status);
        String reason = prefs.getString(CaptureService.PREF_STOP_REASON, "");
        if (!reason.isEmpty()) {
            line(head, "Last stop",
                    reason + " (" + time(prefs.getLong(CaptureService.PREF_STOP_TIME, 0)) + ")");
        }
        if (direct) {
            line(head, "Last speaker scan error", DirectEngine.lastScanError());
        }
        line(head, "Phone addresses", addresses());

        // Hidden before cutting: a cut could leave part of a secret that no rule matches.
        String log = redact(ownLog(), secrets);
        if (log.length() > MAX_LOG_CHARS) {
            log = log.substring(log.length() - MAX_LOG_CHARS);
            log = log.substring(log.indexOf('\n') + 1);
        }
        return redact(head.toString(), secrets) + "\nLog, newest last:\n" + log;
    }

    /** The saved values that must never appear in a report. */
    static List<String> secrets(String addresses, String accessId, String accessSecret) {
        List<String> found = new ArrayList<>();
        Matcher matcher = Pattern.compile("token=([^&\\s]+)").matcher(addresses);
        while (matcher.find()) {
            found.add(matcher.group(1));
            found.add(Uri.decode(matcher.group(1)));
        }
        found.add(accessId.trim());
        found.add(accessSecret.trim());
        return found;
    }

    static String redact(String text, List<String> secrets) {
        for (String secret : secrets) {
            // Very short values would blank out ordinary words. token= is still covered below.
            if (secret.length() >= 4) {
                text = text.replace(secret, HIDDEN);
            }
        }
        text = TOKEN.matcher(text).replaceAll("$1" + HIDDEN);
        return ACCESS.matcher(text).replaceAll("$1" + HIDDEN);
    }

    private static void line(StringBuilder out, String name, String value) {
        out.append(name).append(": ").append(value == null || value.isEmpty() ? "none" : value).append('\n');
    }

    private static String time(long millis) {
        return new SimpleDateFormat("yyyy-MM-dd HH:mm:ss Z", Locale.US).format(new Date(millis));
    }

    private static String version(Context context) {
        try {
            return context.getPackageManager().getPackageInfo(context.getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException e) {
            return "unknown";
        }
    }

    private static String addresses() {
        List<String> found = new ArrayList<>();
        try {
            for (NetworkInterface adapter : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!adapter.isUp() || adapter.isLoopback()) {
                    continue;
                }
                for (InetAddress address : Collections.list(adapter.getInetAddresses())) {
                    if (address instanceof Inet4Address) {
                        found.add(adapter.getName() + " " + address.getHostAddress());
                    }
                }
            }
        } catch (SocketException | NullPointerException e) {
            return "could not read them (" + e + ")";
        }
        return String.join(", ", found);
    }

    private static String ownLog() {
        try {
            Process process = new ProcessBuilder("logcat", "-d", "-v", "time", "-t", "3000")
                    .redirectErrorStream(true).start();
            StringBuilder out = new StringBuilder();
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {
                String next;
                while ((next = reader.readLine()) != null) {
                    out.append(next).append('\n');
                }
            } finally {
                process.destroy();
            }
            return out.toString();
        } catch (IOException e) {
            return "Could not read the log: " + e + "\n";
        }
    }
}
