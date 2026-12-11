package app.soundripple;

import android.Manifest;
import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.drawable.Drawable;
import android.media.projection.MediaProjectionConfig;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.ScrollView;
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
import org.json.JSONException;
import org.json.JSONObject;

import java.net.Proxy;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.TimeUnit;

import okhttp3.HttpUrl;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;

public class MainActivity extends AppCompatActivity {
    private static final int REQ_PERMS = 1;
    private static final int REQ_CAPTURE = 2;
    /** The manifest alias of this activity that the Quick Settings tile opens. */
    static final String START_ALIAS = "app.soundripple.StartFromTile";
    /** Speaker name to model code, kept so the main screen can draw each chosen speaker. */
    private static final String PREF_MODELS = "target_models";
    private static final String PREF_WALLPAPER = "wallpaper";
    /** The public project page. Empty until there is one: the links to it stay hidden. */
    static final String REPO_URL = "";
    private androidx.appcompat.app.AlertDialog settings;
    private static final String PREF_TOUR_SEEN = "tour_seen";
    private static final String STATE_TOUR_STEP = "tour_step";

    private EditText urlField, cfIdField, cfSecretField;
    private MaterialButtonToggleGroup modeGroup;
    /** The "Relay found" row. nearby is what it offers, null when it is hidden. */
    private View nearbyBox;
    private TextView nearbyText;
    private Button nearbyButton;
    private RelayDiscovery.Found nearby;
    private boolean searching;
    private long lastSearch;
    private boolean expanding;  // the field is being rewritten by expandLinks
    private static final long SEARCH_GAP_MS = 30_000;
    private Button startButton;
    private TextView statusView, appHelp, speakerHelp;
    /** Why the last press of Start led nowhere; empty when there is nothing to say. */
    private String problem = "";
    private MaterialSwitch muteSwitch, mobileSwitch;
    private Button networkButton;
    private PickerDialog picker;
    private boolean started;  // on screen, between onStart and onStop
    private boolean warm;     // holding the engine for the speaker list, see keepEngineWarm()
    private TourOverlay tour;
    /** The step the tour is about to open at, or -1. */
    private int tourPending = -1;
    private Slider delaySlider;
    private TextView delayLabel;
    private boolean delayTouched;
    private Slider volumeSlider;
    private boolean volumeTouched;
    private final OkHttpClient http = new OkHttpClient.Builder()
            .connectTimeout(4, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .build();
    private SharedPreferences prefs;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable poll = new Runnable() {
        @Override
        public void run() {
            if (CaptureService.running) {
                problem = "";
            }
            statusView.setText(CaptureService.running ? CaptureService.status
                    : problem.isEmpty() ? idleStatus() : problem);
            startButton.setText(CaptureService.running ? "Stop" : "Start casting");
            updateNetworkButton();
            showVolume();
            handler.postDelayed(this, 500);
        }
    };

    @Override
    protected void onCreate(Bundle state) {
        prefs = getSharedPreferences(CaptureService.PREFS, MODE_PRIVATE);
        // Colours follow the wallpaper on Android 12 and newer, the seed colours before that.
        if (prefs.getBoolean(PREF_WALLPAPER, true)) {
            DynamicColors.applyToActivityIfAvailable(this);
        }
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
        urlField.addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }

            @Override
            public void onTextChanged(CharSequence s, int start, int before, int count) {
            }

            @Override
            public void afterTextChanged(Editable text) {
                expandLinks(text);
            }
        });
        nearbyBox = findViewById(R.id.nearby);
        nearbyText = findViewById(R.id.nearbyText);
        nearbyButton = findViewById(R.id.nearbyButton);
        nearbyButton.setOnClickListener(v -> connectNearby());

        View advanced = findViewById(R.id.advanced);
        TextView advancedToggle = findViewById(R.id.advancedToggle);
        boolean hasCf = !prefs.getString("cfid", "").isEmpty();
        advanced.setVisibility(hasCf ? View.VISIBLE : View.GONE);
        advancedToggle.setOnClickListener(v -> {
            boolean show = advanced.getVisibility() != View.VISIBLE;
            advanced.setVisibility(show ? View.VISIBLE : View.GONE);
            advancedToggle.setText(show ? "Cloudflare Access  ▴" : "Cloudflare Access  ▾");
        });


        appHelp = findViewById(R.id.appHelp);
        findViewById(R.id.appButton).setOnClickListener(v -> pickApp());
        showChosenApp();

        speakerHelp = findViewById(R.id.speakerHelp);
        findViewById(R.id.speakerButton).setOnClickListener(v -> pickSpeakers());
        showChosenSpeakers();

        modeGroup = findViewById(R.id.modeGroup);
        modeGroup.check(CaptureService.isDirect(prefs) ? R.id.modeDirect : R.id.modeRelay);
        modeGroup.addOnButtonCheckedListener((group, checkedId, isChecked) -> {
            if (isChecked) {
                prefs.edit().putBoolean(CaptureService.PREF_DIRECT, checkedId == R.id.modeDirect).apply();
                problem = "";
                showConnection();
                showChosenSpeakers();
                keepEngineWarm();
                searchNearby();
            }
        });

        muteSwitch = findViewById(R.id.muteSwitch);
        muteSwitch.setChecked(prefs.getBoolean("mute", false));

        MaterialSwitch keepSwitch = findViewById(R.id.keepSwitch);
        keepSwitch.setChecked(prefs.getBoolean(CaptureService.PREF_KEEP, true));
        keepSwitch.setOnCheckedChangeListener((view, on) ->
                prefs.edit().putBoolean(CaptureService.PREF_KEEP, on).apply());
        mobileSwitch = findViewById(R.id.mobileSwitch);
        mobileSwitch.setChecked(prefs.getBoolean(CaptureService.PREF_MOBILE, false));
        mobileSwitch.setOnCheckedChangeListener((view, on) -> saveMobile(on));
        showConnection();
        findViewById(R.id.moreButton).setOnClickListener(v -> {
            prefs.edit().putBoolean("advancedOpen", !prefs.getBoolean("advancedOpen", false)).apply();
            showConnection();
        });
        networkButton = findViewById(R.id.networkButton);
        networkButton.setOnClickListener(v -> allowNetwork());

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

        volumeSlider = findViewById(R.id.volumeSlider);
        volumeSlider.addOnChangeListener((slider, value, fromUser) -> {
            if (fromUser) {
                // Posted for the same reason as the delay slider above.
                slider.post(() -> {
                    if (!volumeTouched) {
                        sendVolume();
                    }
                });
            }
        });
        volumeSlider.addOnSliderTouchListener(new Slider.OnSliderTouchListener() {
            @Override
            public void onStartTrackingTouch(Slider slider) {
                volumeTouched = true;
            }

            @Override
            public void onStopTrackingTouch(Slider slider) {
                volumeTouched = false;
                sendVolume();
            }
        });

        startButton = findViewById(R.id.startButton);
        startButton.setOnClickListener(v -> onButton());
        statusView = findViewById(R.id.statusView);

        findViewById(R.id.settingsButton).setOnClickListener(v -> showSettings());

        // On first start, unless the tile asked for a cast. After a recreation, only if it was open.
        if (state != null) {
            tourPending = state.getInt(STATE_TOUR_STEP, -1);
        } else if (!prefs.getBoolean(PREF_TOUR_SEEN, false) && !fromTile(getIntent())) {
            tourPending = 0;
        }
        if (tourPending >= 0) {
            // Posted: the views are not on screen yet.
            scroll.post(() -> startTour(tourPending));
        }

        // Not after a recreation, which would ask again.
        if (state == null) {
            startFromTile(getIntent());
            offerSetupLink(getIntent());
        }
    }

    /** Opens the share sheet with the debug report, so it reaches whoever is helping without a cable. */
    private void shareDebugLog() {
        // Building it reads the log, which is too slow for the main thread.
        new Thread(() -> {
            String report = DebugReport.build(getApplicationContext());
            runOnUiThread(() -> {
                if (isFinishing() || isDestroyed()) {
                    return;
                }
                Intent send = new Intent(Intent.ACTION_SEND)
                        .setType("text/plain")
                        .putExtra(Intent.EXTRA_SUBJECT, "SoundRipple debug log")
                        .putExtra(Intent.EXTRA_TEXT, report);
                startActivity(Intent.createChooser(send, "Share debug log"));
            });
        }, "debug-report").start();
    }

    private void startTour(int step) {
        tourPending = -1;
        if (tour != null || (picker != null && picker.isShowing())) {
            return;
        }
        tour = new TourOverlay(this, (ScrollView) findViewById(R.id.scroll), step, () -> {
            tour = null;
            prefs.edit().putBoolean(PREF_TOUR_SEEN, true).apply();
        });
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putInt(STATE_TOUR_STEP, tour != null ? tour.step() : tourPending);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        startFromTile(intent);
        offerSetupLink(intent);
    }

    /**
     * A soundripple://setup link was opened (a tap in a message, or a scan). It carries the token
     * and could point this phone's audio at a stranger's relay, so nothing is saved before the
     * person has seen where it goes and said yes. The token is never shown.
     */
    private void offerSetupLink(Intent intent) {
        Uri data = intent == null ? null : intent.getData();
        if (data == null || !Intent.ACTION_VIEW.equals(intent.getAction())
                || !"soundripple".equals(data.getScheme())) {
            return;
        }
        setIntent(new Intent(Intent.ACTION_MAIN));  // once, not again after a rotation
        List<String> lines = RelayDiscovery.parseSetupLink(data.toString());
        if (lines == null) {
            android.widget.Toast.makeText(this, "That setup link is not valid.",
                    android.widget.Toast.LENGTH_LONG).show();
            return;
        }
        StringBuilder hosts = new StringBuilder();
        for (String line : lines) {
            hosts.append("\n").append(RelayDiscovery.hostPort(line));
        }
        new MaterialAlertDialogBuilder(this)
                .setTitle("Add this relay?")
                .setMessage("Your phone's sound will be sent to a relay at:\n" + hosts
                        + "\n\nOnly add a link you made yourself or got from someone you trust.")
                .setPositiveButton("Add", (d, which) -> {
                    String merged = RelayDiscovery.mergeLines(lines, urlField.getText().toString());
                    prefs.edit().putString("url", merged).putBoolean(CaptureService.PREF_DIRECT, false).apply();
                    urlField.setText(merged);
                    modeGroup.check(R.id.modeRelay);
                    problem = "";
                    showConnection();
                    hideNearby();
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    /** Pasted setup links in the address box turn into address lines. */
    private void expandLinks(Editable text) {
        if (expanding || text.toString().indexOf(RelayDiscovery.LINK_PREFIX) < 0) {
            return;
        }
        String now = text.toString();
        String expanded = RelayDiscovery.expandSetupLinks(now);
        if (!expanded.equals(now)) {
            expanding = true;
            try {
                text.replace(0, text.length(), expanded);
            } finally {
                expanding = false;
            }
        }
    }

    private List<String> savedAddresses() {
        List<String> out = new ArrayList<>();
        for (String line : urlField.getText().toString().trim().split("\\s+")) {
            if (!line.isEmpty()) {
                out.add(line);
            }
        }
        return out;
    }

    /** Looks for a relay nearby in the background, at most every half minute, never during a cast. */
    private void searchNearby() {
        // With nothing saved, a relay on this network may let the phone in by itself. Not when
        // "This phone" was picked by hand: a fresh install only has it as the default.
        boolean mayJoin = savedAddresses().isEmpty()
                && (!CaptureService.isDirect(prefs) || !prefs.contains(CaptureService.PREF_DIRECT));
        if (searching || CaptureService.running
                || SystemClock.elapsedRealtime() - lastSearch < SEARCH_GAP_MS && lastSearch != 0) {
            return;
        }
        searching = true;
        lastSearch = SystemClock.elapsedRealtime();
        List<String> saved = savedAddresses();
        Context app = getApplicationContext();
        new Thread(() -> {
            RelayDiscovery.Joined joined = null;
            List<RelayDiscovery.Found> found = new ArrayList<>();
            try {
                if (mayJoin) {
                    joined = RelayFinder.join(app, android.os.Build.MODEL);
                }
                if (joined == null) {
                    found = RelayFinder.find(app, saved);
                    if (found.isEmpty() && !saved.isEmpty()) {
                        // No relay knows the saved token. One that lets phones in is still offered.
                        for (RelayDiscovery.Found f : RelayFinder.find(app, new ArrayList<>())) {
                            if (f.join) {
                                found.add(f);
                            }
                        }
                    }
                }
            } catch (RuntimeException failed) {
                // nothing found
            }
            RelayDiscovery.Joined in = joined;
            List<RelayDiscovery.Found> result = found;
            handler.post(() -> {
                searching = false;
                if (isFinishing() || isDestroyed()) {
                    return;
                }
                if (in != null && savedAddresses().isEmpty() && !CaptureService.running) {
                    useJoined(in);
                } else {
                    showNearby(result);
                }
            });
        }, "relay-search").start();
    }

    private void useJoined(RelayDiscovery.Joined relay) {
        // Switching to Relay below must not search again and hide what this says.
        lastSearch = SystemClock.elapsedRealtime();
        String lines = RelayDiscovery.mergeLines(java.util.Collections.singletonList(relay.line),
                urlField.getText().toString());
        prefs.edit().putString("url", lines).putBoolean(CaptureService.PREF_DIRECT, false).apply();
        urlField.setText(lines);
        modeGroup.check(R.id.modeRelay);
        problem = "";
        showConnection();
        nearby = null;
        nearbyBox.setVisibility(View.VISIBLE);
        nearbyButton.setVisibility(View.GONE);
        String who = relay.name.isEmpty() ? "SoundRipple relay" : relay.name;
        nearbyText.setText("Connected to " + who + " (" + relay.host + "). Nothing to type. "
                + "Press Start casting.");
    }

    private void hideNearby() {
        nearby = null;
        nearbyBox.setVisibility(View.GONE);
    }

    /** Offers the first relay found that is not already in the address box. */
    private void showNearby(List<RelayDiscovery.Found> found) {
        List<String> known = new ArrayList<>();
        for (String line : savedAddresses()) {
            known.add(RelayDiscovery.hostPort(line));
        }
        nearby = null;
        for (RelayDiscovery.Found f : found) {
            // A saved address that no longer takes the saved key can be joined again.
            if (f.join && !f.verified || !known.contains(f.host + ":" + f.port)) {
                nearby = f;
                break;
            }
        }
        if (nearby == null) {
            hideNearby();
            return;
        }
        String who = (nearby.name.isEmpty() ? "SoundRipple relay" : nearby.name) + " (" + nearby.host + ")";
        nearbyBox.setVisibility(View.VISIBLE);
        if (nearby.verified) {
            nearbyText.setText("Relay found: " + who + ". It knows your token.");
            nearbyButton.setVisibility(View.VISIBLE);
        } else if (nearby.join) {
            nearbyText.setText("Relay found: " + who + ".");
            nearbyButton.setVisibility(View.VISIBLE);
        } else {
            nearbyText.setText("Relay found: " + who + ". It needs an access link: ask its owner, then "
                    + "open the link or paste it in the relay address box.");
            nearbyButton.setVisibility(View.GONE);
        }
    }

    /** Asks the tapped relay for a key of this phone's own. */
    private void joinNearby(RelayDiscovery.Found relay) {
        nearbyButton.setEnabled(false);
        Context app = getApplicationContext();
        new Thread(() -> {
            RelayDiscovery.Joined joined = null;
            try {
                joined = RelayFinder.join(app, android.os.Build.MODEL, relay.host);
            } catch (RuntimeException failed) {
                // reported below
            }
            RelayDiscovery.Joined in = joined;
            handler.post(() -> {
                nearbyButton.setEnabled(true);
                if (isFinishing() || isDestroyed() || CaptureService.running) {
                    return;
                }
                if (in != null) {
                    useJoined(in);
                } else {
                    nearbyButton.setVisibility(View.GONE);
                    nearbyText.setText("That relay did not let this phone in. Check that both are on "
                            + "the same Wi-Fi, or paste its access link in the relay address box.");
                }
            });
        }, "relay-join").start();
    }

    /**
     * One tap: a verified relay is put first and started with the saved token; one that lets
     * phones in is joined.
     */
    private void connectNearby() {
        RelayDiscovery.Found relay = nearby;
        RelayDiscovery.Login login = RelayDiscovery.savedLogin(savedAddresses());
        if (relay != null && relay.join && !relay.verified) {
            joinNearby(relay);
            return;
        }
        if (relay == null || !relay.verified || login == null) {
            return;
        }
        String line = RelayDiscovery.addressLine(relay, login.token);
        String merged = RelayDiscovery.mergeLines(java.util.Collections.singletonList(line),
                urlField.getText().toString());
        urlField.setText(merged);
        prefs.edit().putString("url", merged).apply();
        modeGroup.check(R.id.modeRelay);
        hideNearby();
        onButton();
    }

    /** Opened by the tile: start with the saved choices. Android still asks for consent. */
    private void startFromTile(Intent intent) {
        if (fromTile(intent) && !CaptureService.running) {
            onButton();
        }
    }

    private static boolean fromTile(Intent intent) {
        ComponentName component = intent.getComponent();
        return component != null && START_ALIAS.equals(component.getClassName())
                && (intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) == 0;
    }

    @Override
    protected void onDestroy() {
        if (picker != null) {
            picker.dismiss();
        }
        if (settings != null) {
            settings.dismiss();
        }
        super.onDestroy();
    }

    /** Appearance, the tour and the debug log. */
    private void showSettings() {
        if (settings != null && settings.isShowing()) {
            return;
        }
        MaterialAlertDialogBuilder builder = new MaterialAlertDialogBuilder(this);
        View view = android.view.LayoutInflater.from(builder.getContext())
                .inflate(R.layout.dialog_settings, null);
        settings = builder.setTitle("Settings").setView(view).setPositiveButton("Close", null).create();

        MaterialButtonToggleGroup themeGroup = view.findViewById(R.id.themeGroup);
        int[] ids = {R.id.themeSystem, R.id.themeLight, R.id.themeDark};
        themeGroup.check(ids[prefs.getInt("theme", 0)]);
        themeGroup.addOnButtonCheckedListener((group, checkedId, isChecked) -> {
            if (!isChecked) {
                return;
            }
            int choice = checkedId == R.id.themeLight ? 1 : checkedId == R.id.themeDark ? 2 : 0;
            if (choice != prefs.getInt("theme", 0)) {
                prefs.edit().putInt("theme", choice).apply();
                // The screen is built again for the new theme, so the dialog closes first.
                settings.dismiss();
                AppCompatDelegate.setDefaultNightMode(nightMode(choice));
            }
        });

        MaterialSwitch wallpaper = view.findViewById(R.id.wallpaperSwitch);
        wallpaper.setVisibility(DynamicColors.isDynamicColorAvailable() ? View.VISIBLE : View.GONE);
        wallpaper.setChecked(prefs.getBoolean(PREF_WALLPAPER, true));
        wallpaper.setOnCheckedChangeListener((button, on) -> {
            prefs.edit().putBoolean(PREF_WALLPAPER, on).apply();
            settings.dismiss();
            recreate();
        });

        view.findViewById(R.id.tourButton).setOnClickListener(v -> {
            settings.dismiss();
            startTour(0);
        });
        view.findViewById(R.id.debugButton).setOnClickListener(v -> {
            settings.dismiss();
            shareDebugLog();
        });
        View repo = view.findViewById(R.id.repoButton);
        repo.setVisibility(REPO_URL.isEmpty() ? View.GONE : View.VISIBLE);
        repo.setOnClickListener(v -> openRepo(this));
        settings.show();
    }

    static void openRepo(android.content.Context context) {
        try {
            context.startActivity(new android.content.Intent(android.content.Intent.ACTION_VIEW,
                    android.net.Uri.parse(REPO_URL)));
        } catch (android.content.ActivityNotFoundException e) {
            android.widget.Toast.makeText(context, REPO_URL, android.widget.Toast.LENGTH_LONG).show();
        }
    }

    /** Shows what belongs to the chosen connection. A running cast keeps the one it started with. */
    private void showConnection() {
        boolean direct = CaptureService.isDirect(prefs);
        int forRelay = direct ? View.GONE : View.VISIBLE;
        boolean more = prefs.getBoolean("advancedOpen", false);
        int extra = more ? View.VISIBLE : View.GONE;
        // The address box is needed until a relay is set up; after that it is an advanced thing.
        boolean noAddress = prefs.getString("url", "").trim().isEmpty();
        findViewById(R.id.relayCard).setVisibility(more || noAddress ? forRelay : View.GONE);
        findViewById(R.id.muteCard).setVisibility(extra);
        findViewById(R.id.keepCard).setVisibility(extra);
        // This phone (no relay) only runs on Wi-Fi or Ethernet, so this switch decides nothing there.
        findViewById(R.id.mobileCard).setVisibility(more ? forRelay : View.GONE);
        findViewById(R.id.delayCard).setVisibility(extra);
        ((Button) findViewById(R.id.moreButton)).setText(more
                ? "Advanced settings  ▴" : "Advanced settings  ▾");
        ((TextView) findViewById(R.id.connectionHelp)).setText(direct
                ? "This phone finds the AirPlay speakers on your Wi-Fi and plays to them itself, so "
                        + "nothing else is needed. New and experimental. A speaker that asks for a code, "
                        + "such as an Apple TV, can be paired from the speaker list."
                : "A relay on a computer on the speakers' network does the AirPlay part. "
                        + (noAddress ? "Tap one when it is found, or paste its access link below."
                        : "Its address is under Advanced settings."));
    }

    private void saveMobile(boolean allowed) {
        prefs.edit().putBoolean(CaptureService.PREF_MOBILE, allowed).apply();
        if (CaptureService.running) {
            startService(new Intent(this, CaptureService.class).setAction(CaptureService.ACTION_NETWORK));
        }
    }

    /** The one-tap way out while the network holds the cast back. */
    private void updateNetworkButton() {
        NetPolicy.Verdict why = CaptureService.running ? CaptureService.blocked : NetPolicy.Verdict.ALLOWED;
        // Only these two can be lifted with a tap.
        boolean liftable = why == NetPolicy.Verdict.DATA_SAVER || why == NetPolicy.Verdict.MOBILE_NOT_ALLOWED;
        networkButton.setVisibility(liftable ? View.VISIBLE : View.GONE);
        if (liftable) {
            networkButton.setText(why == NetPolicy.Verdict.DATA_SAVER
                    ? "Open Data Saver settings for SoundRipple" : "Allow casting on mobile data");
        }
    }

    private void allowNetwork() {
        if (CaptureService.blocked != NetPolicy.Verdict.DATA_SAVER) {
            mobileSwitch.setChecked(true);
            return;
        }
        try {
            startActivity(new Intent(Settings.ACTION_IGNORE_BACKGROUND_DATA_RESTRICTIONS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
        } catch (ActivityNotFoundException e) {
            try {
                startActivity(new Intent(Settings.ACTION_SETTINGS));
            } catch (ActivityNotFoundException ignored) {
            }
        }
    }

    /** The slider rounded to its 50 ms steps: accessibility services can set any number. */
    private int sliderDelay() {
        return Math.round(delaySlider.getValue() / 50) * 50;
    }

    /** The slider follows the speakers, except while a finger is on it. */
    private void showVolume() {
        int level = CaptureService.running ? CaptureService.speakerVolume : -1;
        volumeSlider.setEnabled(level >= 0);
        if (level >= 0 && !volumeTouched) {
            volumeSlider.setValue(level);
        }
        ((TextView) findViewById(R.id.volumeHelp)).setText(level >= 0
                ? "Sets the volume on the speakers themselves."
                : "Works while casting.");
    }

    private void sendVolume() {
        if (CaptureService.running) {
            startService(new Intent(this, CaptureService.class)
                    .setAction(CaptureService.ACTION_VOLUME)
                    .putExtra(CaptureService.EXTRA_VOLUME, Math.round(volumeSlider.getValue())));
        }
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

    /** Says why a cast could not start. It stays until the button is pressed again or a cast runs. */
    private void showProblem(String text) {
        problem = text;
        statusView.setText(text);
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
    protected void onStart() {
        super.onStart();
        started = true;
        keepEngineWarm();
        searchNearby();
    }

    @Override
    protected void onStop() {
        started = false;
        keepEngineWarm();
        super.onStop();
    }

    /**
     * In "This phone (no relay)" the engine runs while the app is on screen, so the speaker
     * list does not wait for Python and a first search every time it opens. It stops when the
     * app leaves the screen, unless a cast needs it.
     */
    private void keepEngineWarm() {
        boolean want = started && CaptureService.isDirect(prefs)
                && NetworkCheck.checkDirect(this) == NetPolicy.Verdict.ALLOWED;
        if (want == warm) {
            return;
        }
        warm = want;
        if (want) {
            DirectEngine.hold(this);
            DirectEngine.start(this, (address, evidence) -> { });  // a failure is shown when the list is opened
        } else {
            DirectEngine.release();
        }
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

    private void showChosenApp() {
        PackageManager pm = getPackageManager();
        String pkg = prefs.getString("pkg", "");
        String label = "All apps";
        Drawable icon = null;
        if (!pkg.isEmpty()) {
            try {
                ApplicationInfo info = pm.getApplicationInfo(pkg, 0);
                label = pm.getApplicationLabel(info).toString();
                icon = pm.getApplicationIcon(info);
            } catch (PackageManager.NameNotFoundException e) {
                prefs.edit().remove("pkg").apply();
                pkg = "";
            }
        }
        ViewGroup box = findViewById(R.id.appChosen);
        box.removeAllViews();
        addChosen(box, icon != null ? icon : getDrawable(R.drawable.ic_all_apps), label);
        appHelp.setText(pkg.isEmpty()
                ? "Everything on the phone that plays music, video or games is sent. Calls are never sent."
                : "Only the sound of " + label + " is sent, the rest stays on the phone.");
    }

    private void addChosen(ViewGroup box, Drawable picture, String name) {
        View line = getLayoutInflater().inflate(R.layout.row_chosen, box, false);
        ((ImageView) line.findViewById(R.id.chosenIcon)).setImageDrawable(picture);
        ((TextView) line.findViewById(R.id.chosenName)).setText(name);
        box.addView(line);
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

    private JSONObject savedModels() {
        try {
            return new JSONObject(prefs.getString(PREF_MODELS, "{}"));
        } catch (JSONException e) {
            return new JSONObject();
        }
    }

    private void showChosenSpeakers() {
        List<String> t = savedTargets();
        boolean direct = CaptureService.isDirect(prefs);
        ViewGroup box = findViewById(R.id.speakerChosen);
        box.removeAllViews();
        JSONObject models = savedModels();
        if (t.isEmpty()) {
            addChosen(box, getDrawable(R.drawable.ic_device_speaker),
                    direct ? "No speaker chosen" : "Relay default");
        }
        for (String name : t) {
            // With no saved model this is the plain speaker picture.
            addChosen(box, getDrawable(DeviceKind.of(models.optString(name)).icon), name);
        }
        String none = direct
                ? "Tap Choose speakers: this phone looks for AirPlay speakers on your Wi-Fi."
                : "Plays on the speakers the relay was started with (its --target setting). "
                        + "Tap Choose speakers to see every AirPlay speaker the relay can find and "
                        + "pick your own.";
        String some = "Plays on exactly these. Choose several to play on all of them at once (they may drift "
                + "slightly apart, since each speaker keeps its own clock)."
                + (direct ? "" : " Pick Relay default to go back.");
        speakerHelp.setText(t.isEmpty() ? none : some);
    }

    /** Ask the relay or this phone's engine for AirPlay receivers, then let the user tick any number. */
    private void pickSpeakers() {
        if (picker != null && picker.isShowing()) {
            return;
        }
        PickerDialog dialog = new PickerDialog(this, "Choose speakers");
        List<PickerDialog.Row> rows = new ArrayList<>();
        dialog.builder()
                .setPositiveButton("Save", (d, w) -> {
                    StringBuilder sb = new StringBuilder();
                    JSONObject models = new JSONObject();
                    for (PickerDialog.Row row : rows) {
                        if (row.checked) {
                            sb.append(row.key).append('\n');
                            try {
                                models.put(row.key, row.model);
                            } catch (JSONException ignored) {
                                // Only the picture on the main screen is lost.
                            }
                        }
                    }
                    prefs.edit().putString("targets", sb.toString())
                            .putString(PREF_MODELS, models.toString()).apply();
                    showChosenSpeakers();
                })
                .setNegativeButton("Cancel", null);
        if (CaptureService.isDirect(prefs)) {
            // The engine runs while this list is open, or for as long as a cast needs it.
            DirectEngine.hold(this);
            dialog.builder().setOnDismissListener(d -> DirectEngine.release());
        } else {
            dialog.builder().setNeutralButton("Relay default", (d, w) -> {
                prefs.edit().putString("targets", "").remove(PREF_MODELS).apply();
                showChosenSpeakers();
            });
        }
        picker = dialog;
        dialog.show();
        loadSpeakers(dialog, rows);
    }

    private void loadSpeakers(PickerDialog dialog, List<PickerDialog.Row> rows) {
        if (CaptureService.isDirect(prefs)) {
            loadOwnSpeakers(dialog, rows);
            return;
        }
        dialog.showLoading("Asking the relay for speakers. This can take a while.");
        String[] addresses = urlField.getText().toString().trim().split("\\s+");
        String id = cfIdField.getText().toString().trim();
        String secret = cfSecretField.getText().toString().trim();
        new Thread(() -> {
            String body = null;
            String from = "";
            String error = "Enter a relay address first.";
            for (String address : addresses) {
                HttpUrl base = HttpUrl.parse(address.replaceFirst("^ws", "http"));
                if (base == null) {
                    continue;
                }
                try {
                    Request.Builder rb = new Request.Builder().url(
                            base.newBuilder().encodedPath("/devices").removeAllQueryParameters("target").build());
                    if (!id.isEmpty()) {
                        rb.header("CF-Access-Client-Id", id).header("CF-Access-Client-Secret", secret);
                    }
                    try (Response r = http.newCall(rb.build()).execute()) {
                        if (r.isSuccessful() && r.body() != null) {
                            body = r.body().string();
                            // Host and port only: the query holds the token.
                            String host = base.host();
                            from = (host.contains(":") ? "[" + host + "]" : host) + ":" + base.port();
                            break;
                        }
                        error = r.code() == 401 ? "The relay rejected the token."
                                : "The relay answered with error " + r.code() + ".";
                    }
                } catch (Exception e) {
                    error = "Cannot reach the relay (" + e.getMessage() + ").";
                }
            }
            final String result = body;
            final String relay = from;
            final String err = error;
            handler.post(() -> {
                if (dialog.isShowing()) {
                    showSpeakers(dialog, rows, result, relay, false, err);
                }
            });
        }, "soundripple-speakers").start();
    }

    /**
     * "This phone (no relay)": start the engine and ask it for speakers. What the dialog says
     * shows how far this got: Python, pyatv, the number of speakers, or the error.
     */
    private void loadOwnSpeakers(PickerDialog dialog, List<PickerDialog.Row> rows) {
        Runnable retry = () -> loadSpeakers(dialog, rows);
        if (NetworkCheck.checkDirect(this) != NetPolicy.Verdict.ALLOWED) {
            dialog.showMessage("This phone (no relay) needs Wi-Fi or Ethernet to find speakers. Connect "
                    + "to the same network as the speakers, then try again.", retry);
            return;
        }
        dialog.showLoading("Looking for speakers. The first start can take a while.");
        DirectEngine.start(this, (address, evidence) -> {
            if (!dialog.isShowing()) {
                return;
            }
            if (address == null) {
                dialog.showMessage(evidence, retry);
                return;
            }
            dialog.showLoading("Looking for speakers. This can take a while.");
            askOwnEngine(dialog, rows, address);
        });
    }

    private void askOwnEngine(PickerDialog dialog, List<PickerDialog.Row> rows, String address) {
        new Thread(() -> {
            String body = null;
            String error = "";
            try {
                // Waits longer than the engine allows a search to take. No proxy: the address
                // holds the engine's token.
                OkHttpClient own = http.newBuilder().readTimeout(35, TimeUnit.SECONDS)
                        .proxy(Proxy.NO_PROXY).build();
                HttpUrl url = HttpUrl.get(address.replaceFirst("^ws", "http"))
                        .newBuilder().encodedPath("/devices").build();
                try (Response r = own.newCall(new Request.Builder().url(url).build()).execute()) {
                    if (r.isSuccessful() && r.body() != null) {
                        body = r.body().string();
                    } else {
                        error = r.code() == 500 ? "The search failed: " + DirectEngine.lastScanError()
                                : "The engine answered with error " + r.code() + ".";
                    }
                }
            } catch (Exception e) {
                // Not the message, which could repeat the address.
                error = "Could not ask the engine (" + e.getClass().getSimpleName() + ").";
            }
            final String result = body;
            final String err = error;
            handler.post(() -> {
                if (dialog.isShowing()) {
                    showSpeakers(dialog, rows, result, "", true, err);
                }
            });
        }, "soundripple-speakers").start();
    }

    /** own is true when this phone's engine answered, and false when a relay did. */
    private void showSpeakers(PickerDialog dialog, List<PickerDialog.Row> rows, String json, String relay,
                              boolean own, String error) {
        Runnable retry = () -> loadSpeakers(dialog, rows);
        if (json == null) {
            dialog.showMessage(error, retry);
            return;
        }
        // Listing again after a pairing keeps what is ticked in this dialog, not only what was saved.
        List<String> saved = savedTargets();
        if (!rows.isEmpty()) {
            saved = new ArrayList<>();
            for (PickerDialog.Row row : rows) {
                if (row.checked) {
                    saved.add(row.key);
                }
            }
        }
        List<PickerDialog.Row> found = new ArrayList<>();
        try {
            JSONArray arr = new JSONArray(json);
            for (int i = 0; i < arr.length(); i++) {
                found.add(speakerRow(arr.getJSONObject(i), saved, dialog, rows));
            }
        } catch (Exception e) {
            dialog.showMessage(own ? "The speaker list could not be read."
                    : "The speaker list from the relay at " + relay + " could not be read.", retry);
            return;
        }
        if (found.isEmpty()) {
            dialog.showMessage((own
                    ? "Found 0 speakers. Check that the phone is on the same Wi-Fi as the speakers. "
                    : "The relay at " + relay + " sees no AirPlay speakers right now. ")
                    + "Discovery can miss a speaker for a moment, so trying again may help.", retry);
            return;
        }
        int count = found.size();
        // A saved speaker the relay did not list stays, ticked, or Save would drop it.
        Set<String> listed = new HashSet<>();
        JSONObject models = savedModels();
        boolean learned = false;
        for (PickerDialog.Row row : found) {
            listed.add(row.key);
            // A speaker chosen before models were saved gets its picture without another Save.
            if (row.checked && !row.model.isEmpty() && !row.model.equals(models.optString(row.key))) {
                try {
                    models.put(row.key, row.model);
                    learned = true;
                } catch (JSONException ignored) {
                    // Only the picture on the main screen is lost.
                }
            }
        }
        if (learned) {
            prefs.edit().putString(PREF_MODELS, models.toString()).apply();
            showChosenSpeakers();
        }
        for (String name : saved) {
            if (listed.add(name)) {
                PickerDialog.Row row = new PickerDialog.Row(name, name);
                row.checked = true;
                row.model = models.optString(name);
                row.icon = getDrawable(DeviceKind.of(row.model).icon);
                row.faded = true;
                row.status("Not found right now", PickerDialog.Tone.NEUTRAL);
                found.add(row);
            }
        }
        rows.clear();
        rows.addAll(found);
        dialog.showRows(own
                ? "Found " + count + (count == 1 ? " speaker" : " speakers")
                        + ". This phone plays to them itself over AirPlay. Tick any number. Tap a speaker "
                        + "that needs pairing to pair it. Press and hold a paired one to forget the pairing."
                : "Found by the relay at " + relay + ". This phone sends sound to the relay, "
                        + "and the relay plays it on these over AirPlay. Tick any number.", rows, true, null);
    }

    /** Everything beyond the name is optional: older relays send less. */
    private PickerDialog.Row speakerRow(JSONObject o, List<String> saved, PickerDialog dialog,
                                        List<PickerDialog.Row> rows) throws JSONException {
        boolean direct = CaptureService.isDirect(prefs);
        String name = o.getString("name");
        PickerDialog.Row row = new PickerDialog.Row(name, name);
        row.checked = saved.contains(name);

        row.model = o.optString("model", "");
        DeviceKind kind = DeviceKind.of(row.model);
        row.icon = getDrawable(kind.icon);
        String modelName = o.optString("model_name", "");
        row.detail = modelName.isEmpty() ? kind.name : modelName;
        row.address = o.optString("address", "");

        if (o.optBoolean("default", false)) {
            row.status("Relay default speaker", PickerDialog.Tone.NEUTRAL);
        }
        if (o.optBoolean("in_use", false)) {
            // This may well be this phone's own cast.
            row.status(direct ? "In use by this phone's cast" : "In use through this relay",
                    PickerDialog.Tone.NEUTRAL);
        }
        switch (o.optString("pairing", "")) {
            case "needed":
                if (direct && !o.optString("id", "").isEmpty()) {
                    // It cannot play until paired, so a tap pairs instead of ticking.
                    row.status("Needs pairing. Tap to pair", PickerDialog.Tone.WARN);
                    row.checked = false;
                    row.faded = true;
                    String id = o.getString("id");
                    row.onTap = () -> new PairingDialog(this, id, name, () -> {
                        row.checked = true;  // paired to be played on
                        loadSpeakers(dialog, rows);
                    }).show();
                } else if (direct) {
                    row.status("Needs pairing, which this phone cannot do for it", PickerDialog.Tone.WARN);
                    row.checked = false;
                    row.locked = true;
                    row.faded = true;
                } else {
                    row.status("Needs pairing on the relay", PickerDialog.Tone.WARN);
                    row.checked = false;
                    row.locked = true;
                    row.faded = true;
                }
                break;
            case "paired":
                if (direct && !o.optString("id", "").isEmpty()) {
                    row.status("Paired with this phone", PickerDialog.Tone.OK);
                    String id = o.getString("id");
                    row.onHold = () -> forgetPairing(id, name, row, dialog, rows);
                } else {
                    row.status("Paired with the relay", PickerDialog.Tone.OK);
                }
                break;
            case "unsupported":
                row.status("Pairing unsupported or off, may not play", PickerDialog.Tone.WARN);
                break;
            case "none":
                row.status("No pairing needed", PickerDialog.Tone.NEUTRAL);
                break;
            default:
                break;
        }
        return row;
    }

    /** Asks first: a forgotten pairing needs a new code from the speaker's screen. */
    private void forgetPairing(String id, String name, PickerDialog.Row row, PickerDialog dialog,
                               List<PickerDialog.Row> rows) {
        new MaterialAlertDialogBuilder(this)
                .setTitle("Forget the pairing with " + name + "?")
                .setMessage("This phone will not be able to play on it until you pair again with a new code.")
                .setPositiveButton("Forget", (d, w) -> DirectEngine.forgetPairing(id, problem -> {
                    if (!problem.isEmpty()) {
                        android.widget.Toast.makeText(this, problem, android.widget.Toast.LENGTH_LONG).show();
                    } else if (dialog.isShowing()) {
                        row.checked = false;
                        loadSpeakers(dialog, rows);
                    }
                }))
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void pickApp() {
        if (picker != null && picker.isShowing()) {
            return;
        }
        PickerDialog dialog = new PickerDialog(this, "Which app to cast");
        dialog.builder().setNegativeButton("Cancel", null);
        picker = dialog;
        dialog.show();
        loadApps(dialog);
    }

    /** Names and icons are read off the main thread: with many apps it takes a moment. */
    private void loadApps(PickerDialog dialog) {
        dialog.showLoading("Reading the list of apps");
        PackageManager pm = getPackageManager();
        String own = getPackageName();
        String chosen = prefs.getString("pkg", "");
        new Thread(() -> {
            List<PickerDialog.Row> apps = new ArrayList<>();
            boolean failed = false;
            try {
                Intent launcher = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
                Set<String> seen = new HashSet<>();
                for (ResolveInfo r : pm.queryIntentActivities(launcher, 0)) {
                    String pkg = r.activityInfo.packageName;
                    // An app with two launcher icons is still one thing to capture.
                    if (pkg.equals(own) || !seen.add(pkg)) {
                        continue;
                    }
                    PickerDialog.Row row = new PickerDialog.Row(pkg, r.loadLabel(pm).toString());
                    Drawable icon = r.loadIcon(pm);
                    row.icon = icon;
                    row.checked = pkg.equals(chosen);
                    apps.add(row);
                }
                apps.sort((a, b) -> a.title.compareToIgnoreCase(b.title));
            } catch (RuntimeException e) {
                failed = true;
            }
            final boolean broken = failed;
            handler.post(() -> {
                if (!dialog.isShowing()) {
                    return;
                }
                if (broken) {
                    dialog.showMessage("The list of apps could not be read.", () -> loadApps(dialog));
                    return;
                }
                PickerDialog.Row all = new PickerDialog.Row("", "All apps");
                all.detail = "Everything that plays music, video or games";
                all.icon = getDrawable(R.drawable.ic_all_apps);
                all.checked = chosen.isEmpty();
                boolean none = apps.isEmpty();
                apps.add(0, all);
                dialog.showRows(none ? "No other apps with a launcher icon were found." : "", apps, false,
                        row -> {
                            prefs.edit().putString("pkg", row.key).apply();
                            showChosenApp();
                            if (CaptureService.running) {
                                startService(new Intent(this, CaptureService.class)
                                        .setAction(CaptureService.ACTION_APP)
                                        .putExtra(CaptureService.EXTRA_UID, chosenUid()));
                            }
                            dialog.dismiss();
                        });
            });
        }, "soundripple-apps").start();
    }

    private void onButton() {
        if (CaptureService.running) {
            startService(new Intent(this, CaptureService.class).setAction(CaptureService.ACTION_STOP));
            return;
        }
        problem = "";
        String url = urlField.getText().toString().trim();
        if (CaptureService.isDirect(prefs)) {
            if (savedTargets().isEmpty()) {
                showProblem("Choose at least one speaker first");
                return;
            }
        } else {
            if (url.isEmpty()) {
                showProblem("Enter at least one relay address");
                return;
            }
            for (String line : url.split("\\s+")) {
                if (!line.startsWith("ws://") && !line.startsWith("wss://")) {
                    showProblem("Each relay address must start with ws:// or wss://");
                    return;
                }
            }
        }
        prefs.edit()
                .putString("url", url)
                .putBoolean("mute", muteSwitch.isChecked())
                .putString("cfid", cfIdField.getText().toString().trim())
                .putString("cfsecret", cfSecretField.getText().toString().trim())
                .apply();

        List<String> missing = new ArrayList<>();
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            missing.add(Manifest.permission.RECORD_AUDIO);
        }
        // Notifications only need asking from Android 13.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            missing.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        if (!missing.isEmpty()) {
            requestPermissions(missing.toArray(new String[0]), REQ_PERMS);
            return;
        }
        requestCapture();
    }

    /** The uid of the app picked in the list, or -1 for all apps. */
    private int chosenUid() {
        String pkg = prefs.getString("pkg", "");
        if (!pkg.isEmpty()) {
            try {
                return getPackageManager().getApplicationInfo(pkg, 0).uid;
            } catch (PackageManager.NameNotFoundException ignored) {
            }
        }
        return -1;
    }

    private void requestCapture() {
        MediaProjectionManager mpm = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        // From Android 14 the prompt offers "a single app", which does not choose what is sent
        // here and does not tell us the choice. Only the app's own list does, so ask for the screen.
        startActivityForResult(Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE
                ? mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
                : mpm.createScreenCaptureIntent(), REQ_CAPTURE);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        if (code == REQ_PERMS) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                requestCapture();
            } else {
                showProblem("Microphone permission is needed to capture playback audio");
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
            showProblem("Screen capture permission was declined");
            return;
        }
        int uid = chosenUid();
        Intent i = new Intent(this, CaptureService.class)
                .putExtra(CaptureService.EXTRA_UID, uid)
                .putExtra(CaptureService.EXTRA_MUTE, prefs.getBoolean("mute", false))
                .putExtra(CaptureService.EXTRA_TARGETS, prefs.getString("targets", ""))
                .setAction(CaptureService.ACTION_START)
                .putExtra(CaptureService.EXTRA_DIRECT, CaptureService.isDirect(prefs))
                .putExtra(CaptureService.EXTRA_CODE, result)
                .putExtra(CaptureService.EXTRA_DATA, data)
                .putExtra(CaptureService.EXTRA_URL, prefs.getString("url", ""))
                .putExtra(CaptureService.EXTRA_CF_ID, prefs.getString("cfid", ""))
                .putExtra(CaptureService.EXTRA_CF_SECRET, prefs.getString("cfsecret", ""));
        startForegroundService(i);
    }
}
