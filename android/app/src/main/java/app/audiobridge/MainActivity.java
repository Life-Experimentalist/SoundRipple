package app.audiobridge;

import android.Manifest;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.media.projection.MediaProjectionManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;

import androidx.appcompat.app.AppCompatActivity;
import androidx.appcompat.app.AppCompatDelegate;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowInsetsCompat;

import com.google.android.material.button.MaterialButtonToggleGroup;
import com.google.android.material.color.DynamicColors;
import com.google.android.material.dialog.MaterialAlertDialogBuilder;
import com.google.android.material.materialswitch.MaterialSwitch;
import com.google.android.material.slider.Slider;

import org.json.JSONArray;
import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;

import okhttp3.HttpUrl;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;

public class MainActivity extends AppCompatActivity {
    private static final int REQ_PERMS = 1;
    private static final int REQ_CAPTURE = 2;

    private EditText urlField, cfIdField, cfSecretField;
    private Button startButton, appButton, speakerButton;
    private TextView statusView, appHelp, speakerHelp;
    private MaterialSwitch muteSwitch;
    private Slider delaySlider;
    private TextView delayLabel;
    private boolean delayTouched;
    private final OkHttpClient http = new OkHttpClient.Builder()
            .connectTimeout(4, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .build();
    private SharedPreferences prefs;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable poll = new Runnable() {
        @Override
        public void run() {
            statusView.setText(CaptureService.running ? CaptureService.status : idleStatus());
            startButton.setText(CaptureService.running ? "Stop" : "Start casting");
            handler.postDelayed(this, 500);
        }
    };

    @Override
    protected void onCreate(Bundle state) {
        prefs = getSharedPreferences(CaptureService.PREFS, MODE_PRIVATE);
        // Colours follow the wallpaper on Android 12 and newer, the seed colours before that.
        DynamicColors.applyToActivityIfAvailable(this);
        AppCompatDelegate.setDefaultNightMode(nightMode(prefs.getInt("theme", 0)));
        super.onCreate(state);
        setContentView(R.layout.activity_main);

        View scroll = findViewById(R.id.scroll);
        View content = findViewById(R.id.content);
        ViewCompat.setOnApplyWindowInsetsListener(scroll, (v, windowInsets) -> {
            Insets bars = windowInsets.getInsets(WindowInsetsCompat.Type.systemBars());
            content.setPadding(content.getPaddingLeft(), bars.top + dp(16),
                    content.getPaddingRight(), bars.bottom + dp(16));
            return windowInsets;
        });

        try {
            String version = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            ((TextView) findViewById(R.id.subtitle)).append("  ·  v" + version);
        } catch (PackageManager.NameNotFoundException ignored) {
        }

        urlField = findViewById(R.id.urlField);
        cfIdField = findViewById(R.id.cfIdField);
        cfSecretField = findViewById(R.id.cfSecretField);
        urlField.setText(prefs.getString("url", ""));
        cfIdField.setText(prefs.getString("cfid", ""));
        cfSecretField.setText(prefs.getString("cfsecret", ""));

        View advanced = findViewById(R.id.advanced);
        TextView advancedToggle = findViewById(R.id.advancedToggle);
        boolean hasCf = !prefs.getString("cfid", "").isEmpty();
        advanced.setVisibility(hasCf ? View.VISIBLE : View.GONE);
        advancedToggle.setOnClickListener(v -> {
            boolean show = advanced.getVisibility() != View.VISIBLE;
            advanced.setVisibility(show ? View.VISIBLE : View.GONE);
            advancedToggle.setText(show ? "Advanced: Cloudflare Access  ▴" : "Advanced: Cloudflare Access  ▾");
        });

        MaterialButtonToggleGroup themeGroup = findViewById(R.id.themeGroup);
        int[] ids = {R.id.themeSystem, R.id.themeLight, R.id.themeDark};
        themeGroup.check(ids[prefs.getInt("theme", 0)]);
        themeGroup.addOnButtonCheckedListener((group, checkedId, isChecked) -> {
            if (!isChecked) {
                return;
            }
            int choice = checkedId == R.id.themeLight ? 1 : checkedId == R.id.themeDark ? 2 : 0;
            if (choice != prefs.getInt("theme", 0)) {
                prefs.edit().putInt("theme", choice).apply();
                AppCompatDelegate.setDefaultNightMode(nightMode(choice));
            }
        });

        appButton = findViewById(R.id.appButton);
        appHelp = findViewById(R.id.appHelp);
        appButton.setOnClickListener(v -> pickApp());
        updateAppButton();

        speakerButton = findViewById(R.id.speakerButton);
        speakerHelp = findViewById(R.id.speakerHelp);
        speakerButton.setOnClickListener(v -> pickSpeakers());
        updateSpeakerButton();

        muteSwitch = findViewById(R.id.muteSwitch);
        muteSwitch.setChecked(prefs.getBoolean("mute", false));

        delaySlider = findViewById(R.id.delaySlider);
        delayLabel = findViewById(R.id.delayLabel);
        delaySlider.addOnChangeListener((slider, value, fromUser) -> {
            delayLabel.setText("Delay: " + sliderDelay() + " ms");
            if (fromUser) {
                // Accessibility and key changes come without touch callbacks. Posted, because
                // a touch can move the thumb just before it reports that tracking started.
                slider.post(() -> {
                    if (!delayTouched) {
                        saveDelay();
                    }
                });
            }
        });
        delaySlider.addOnSliderTouchListener(new Slider.OnSliderTouchListener() {
            @Override
            public void onStartTrackingTouch(Slider slider) {
                delayTouched = true;
            }

            @Override
            public void onStopTrackingTouch(Slider slider) {
                delayTouched = false;
                saveDelay();
            }
        });
        int delay = prefs.getInt(CaptureService.PREF_DELAY, CaptureService.DEFAULT_DELAY_MS);
        delaySlider.setValue(delay);
        delayLabel.setText("Delay: " + delay + " ms");

        startButton = findViewById(R.id.startButton);
        startButton.setOnClickListener(v -> onButton());
        statusView = findViewById(R.id.statusView);
    }

    /** The slider rounded to its 50 ms steps: accessibility services can set any number. */
    private int sliderDelay() {
        return Math.round(delaySlider.getValue() / 50) * 50;
    }

    /** Remember a changed delay and hand it to a running cast. */
    private void saveDelay() {
        int ms = sliderDelay();
        if (ms == prefs.getInt(CaptureService.PREF_DELAY, CaptureService.DEFAULT_DELAY_MS)) {
            return;
        }
        prefs.edit().putInt(CaptureService.PREF_DELAY, ms).apply();
        if (CaptureService.running) {
            startService(new Intent(this, CaptureService.class)
                    .setAction(CaptureService.ACTION_DELAY)
                    .putExtra(CaptureService.EXTRA_DELAY, ms));
        }
    }

    /** What to show while nothing is being cast: why the last cast ended, if it is known. */
    private String idleStatus() {
        // Still set although nothing runs: shutdown() never got to run.
        if (prefs.getBoolean(CaptureService.PREF_CASTING, false)) {
            return "The app was closed while casting. Last known to be running "
                    + when(prefs.getLong(CaptureService.PREF_ALIVE_TIME, 0)) + ".";
        }
        String reason = prefs.getString(CaptureService.PREF_STOP_REASON, "");
        return reason.isEmpty() ? CaptureService.status
                : "Stopped " + when(prefs.getLong(CaptureService.PREF_STOP_TIME, 0)) + ": " + reason;
    }

    private static String when(long time) {
        return new SimpleDateFormat("d MMM HH:mm", Locale.getDefault()).format(new Date(time));
    }

    private static int nightMode(int choice) {
        return choice == 1 ? AppCompatDelegate.MODE_NIGHT_NO
                : choice == 2 ? AppCompatDelegate.MODE_NIGHT_YES
                : AppCompatDelegate.MODE_NIGHT_FOLLOW_SYSTEM;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onResume() {
        super.onResume();
        handler.post(poll);
    }

    @Override
    protected void onPause() {
        handler.removeCallbacks(poll);
        super.onPause();
    }

    private void updateAppButton() {
        String pkg = prefs.getString("pkg", "");
        String label = "All apps";
        if (!pkg.isEmpty()) {
            try {
                label = getPackageManager()
                        .getApplicationLabel(getPackageManager().getApplicationInfo(pkg, 0)).toString();
            } catch (PackageManager.NameNotFoundException e) {
                prefs.edit().remove("pkg").apply();
                pkg = "";
            }
        }
        appButton.setText(label);
        appHelp.setText(pkg.isEmpty()
                ? "Everything on the phone that plays music, video or games is sent. Calls are never sent."
                : "Only the sound of " + label + " is sent, the rest stays on the phone. Android also asks "
                        + "what to share when you press Start: if you pick a different app there, "
                        + "that one is cast instead.");
    }

    private List<String> savedTargets() {
        List<String> out = new ArrayList<>();
        for (String t : prefs.getString("targets", "").split("\n")) {
            if (!t.trim().isEmpty()) {
                out.add(t.trim());
            }
        }
        return out;
    }

    private void updateSpeakerButton() {
        List<String> t = savedTargets();
        speakerButton.setText(t.isEmpty() ? "Relay default" : String.join(", ", t));
        speakerHelp.setText(t.isEmpty()
                ? "Plays on the speakers the relay was started with (its --target setting). "
                        + "Tap to see every AirPlay speaker the relay can find and choose your own."
                : "Plays on exactly these. Choose several to play on all of them at once (they may drift "
                        + "slightly apart, since each speaker keeps its own clock). Pick Relay default to go back.");
    }

    /** Ask the relay which AirPlay receivers it can see, then let the user tick any number. */
    private void pickSpeakers() {
        String[] addresses = urlField.getText().toString().trim().split("\\s+");
        String id = cfIdField.getText().toString().trim();
        String secret = cfSecretField.getText().toString().trim();
        statusView.setText("Looking for speakers...");
        new Thread(() -> {
            String body = null;
            String error = "Enter a relay address first";
            for (String address : addresses) {
                HttpUrl base = HttpUrl.parse(address.replaceFirst("^ws", "http"));
                if (base == null) {
                    continue;
                }
                Request.Builder rb = new Request.Builder().url(
                        base.newBuilder().encodedPath("/devices").removeAllQueryParameters("target").build());
                if (!id.isEmpty()) {
                    rb.header("CF-Access-Client-Id", id).header("CF-Access-Client-Secret", secret);
                }
                try (Response r = http.newCall(rb.build()).execute()) {
                    if (r.isSuccessful() && r.body() != null) {
                        body = r.body().string();
                        break;
                    }
                    error = r.code() == 401 ? "The relay rejected the token" : "Relay answered " + r.code();
                } catch (Exception e) {
                    error = "Cannot reach the relay (" + e.getMessage() + ")";
                }
            }
            final String result = body;
            final String err = error;
            handler.post(() -> showSpeakers(result, err));
        }, "audiobridge-speakers").start();
    }

    private void showSpeakers(String json, String error) {
        statusView.setText("");
        if (json == null) {
            statusView.setText(error);
            return;
        }
        List<String> names = new ArrayList<>();
        List<String> labels = new ArrayList<>();
        try {
            JSONArray arr = new JSONArray(json);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.getJSONObject(i);
                names.add(o.getString("name"));
                String model = o.optString("model", "");
                labels.add(o.getString("name") + "  (" + o.optString("address") + (model.isEmpty() ? "" : ", " + model) + ")");
            }
        } catch (Exception e) {
            statusView.setText("Unreadable speaker list from the relay");
            return;
        }
        if (names.isEmpty()) {
            statusView.setText("The relay sees no AirPlay speakers");
            return;
        }
        List<String> saved = savedTargets();
        boolean[] checked = new boolean[names.size()];
        for (int i = 0; i < names.size(); i++) {
            checked[i] = saved.contains(names.get(i));
        }
        new MaterialAlertDialogBuilder(this)
                .setTitle("Play on (tick any number)")
                .setMultiChoiceItems(labels.toArray(new String[0]), checked, (d, which, on) -> checked[which] = on)
                .setPositiveButton("Save", (d, w) -> {
                    StringBuilder sb = new StringBuilder();
                    for (int i = 0; i < names.size(); i++) {
                        if (checked[i]) {
                            sb.append(names.get(i)).append('\n');
                        }
                    }
                    prefs.edit().putString("targets", sb.toString()).apply();
                    updateSpeakerButton();
                })
                .setNeutralButton("Relay default", (d, w) -> {
                    prefs.edit().putString("targets", "").apply();
                    updateSpeakerButton();
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void pickApp() {
        PackageManager pm = getPackageManager();
        Intent launcher = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        List<ResolveInfo> found = pm.queryIntentActivities(launcher, 0);
        found.sort((a, b) -> a.loadLabel(pm).toString().compareToIgnoreCase(b.loadLabel(pm).toString()));
        List<String> names = new ArrayList<>();
        List<String> pkgs = new ArrayList<>();
        names.add("All apps");
        pkgs.add("");
        for (ResolveInfo r : found) {
            if (r.activityInfo.packageName.equals(getPackageName())) {
                continue;
            }
            names.add(r.loadLabel(pm).toString());
            pkgs.add(r.activityInfo.packageName);
        }
        // Two-line rows: the first one explains itself, the apps need no explanation.
        ArrayAdapter<String> adapter = new ArrayAdapter<String>(this,
                android.R.layout.simple_list_item_2, android.R.id.text1, names) {
            @Override
            public View getView(int position, View convertView, ViewGroup parent) {
                View row = super.getView(position, convertView, parent);
                TextView second = row.findViewById(android.R.id.text2);
                if (position == 0) {
                    second.setText("Everything that plays music, video or games");
                    second.setVisibility(View.VISIBLE);
                } else {
                    second.setVisibility(View.GONE);
                }
                return row;
            }
        };
        new MaterialAlertDialogBuilder(this)
                .setTitle("Which app to cast")
                .setAdapter(adapter, (d, which) -> {
                    prefs.edit().putString("pkg", pkgs.get(which)).apply();
                    updateAppButton();
                })
                .show();
    }

    private void onButton() {
        if (CaptureService.running) {
            startService(new Intent(this, CaptureService.class).setAction(CaptureService.ACTION_STOP));
            return;
        }
        String url = urlField.getText().toString().trim();
        if (url.isEmpty()) {
            statusView.setText("Enter at least one relay address");
            return;
        }
        for (String line : url.split("\\s+")) {
            if (!line.startsWith("ws://") && !line.startsWith("wss://")) {
                statusView.setText("Each relay address must start with ws:// or wss://");
                return;
            }
        }
        prefs.edit()
                .putString("url", url)
                .putBoolean("mute", muteSwitch.isChecked())
                .putString("cfid", cfIdField.getText().toString().trim())
                .putString("cfsecret", cfSecretField.getText().toString().trim())
                .apply();

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO,
                    Manifest.permission.POST_NOTIFICATIONS}, REQ_PERMS);
            return;
        }
        requestCapture();
    }

    private void requestCapture() {
        MediaProjectionManager mpm = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        // The system prompt is left as is, so Android's own single-app option stays available.
        startActivityForResult(mpm.createScreenCaptureIntent(), REQ_CAPTURE);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        if (code == REQ_PERMS) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                requestCapture();
            } else {
                statusView.setText("Microphone permission is needed to capture playback audio");
            }
        }
    }

    @Override
    protected void onActivityResult(int req, int result, Intent data) {
        super.onActivityResult(req, result, data);
        if (req != REQ_CAPTURE) {
            return;
        }
        if (result != RESULT_OK || data == null) {
            statusView.setText("Screen capture permission was declined");
            return;
        }
        int uid = -1;
        String pkg = prefs.getString("pkg", "");
        if (!pkg.isEmpty()) {
            try {
                uid = getPackageManager().getApplicationInfo(pkg, 0).uid;
            } catch (PackageManager.NameNotFoundException ignored) {
            }
        }
        Intent i = new Intent(this, CaptureService.class)
                .putExtra(CaptureService.EXTRA_UID, uid)
                .putExtra(CaptureService.EXTRA_MUTE, prefs.getBoolean("mute", false))
                .putExtra(CaptureService.EXTRA_TARGETS, prefs.getString("targets", ""))
                .setAction(CaptureService.ACTION_START)
                .putExtra(CaptureService.EXTRA_CODE, result)
                .putExtra(CaptureService.EXTRA_DATA, data)
                .putExtra(CaptureService.EXTRA_URL, prefs.getString("url", ""))
                .putExtra(CaptureService.EXTRA_CF_ID, prefs.getString("cfid", ""))
                .putExtra(CaptureService.EXTRA_CF_SECRET, prefs.getString("cfsecret", ""));
        startForegroundService(i);
    }
}
