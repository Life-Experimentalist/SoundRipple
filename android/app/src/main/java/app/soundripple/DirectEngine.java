package app.soundripple;

import android.content.Context;
import android.net.wifi.WifiManager;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "This phone (no relay)": the relay, run by Python inside this app on 127.0.0.1 (see
 * direct_engine.py). The speaker picker and the casting service each hold it while they need
 * it, and it stops when neither does.
 *
 * Its address holds a token made fresh on every start. Never save, show or log the address.
 */
final class DirectEngine {
    interface Listener {
        /**
         * Called on the main thread. evidence says how far the start got and, when it failed,
         * why; address is null then.
         */
        void started(String address, String evidence);
    }

    private static final String TAG = "SoundRipple";
    // Starting and stopping take seconds, so one thread does both, in the order asked.
    private static final ExecutorService worker = Executors.newSingleThreadExecutor();
    private static final Handler main = new Handler(Looper.getMainLooper());
    private static int holders;                          // main thread only
    private static WifiManager.MulticastLock multicast;  // main thread only
    private static volatile PyObject module;             // set once the Python code is loaded

    private DirectEngine() {
    }

    /** Say that the engine is needed. Each call needs one release(). Main thread only. */
    static void hold(Context context) {
        if (holders++ > 0) {
            return;
        }
        try {
            // Without it Android may drop the multicast answers that finding speakers waits for.
            multicast = context.getApplicationContext().getSystemService(WifiManager.class)
                    .createMulticastLock("soundripple:direct");
            multicast.setReferenceCounted(false);
            multicast.acquire();
        } catch (RuntimeException e) {
            Log.w(TAG, "No multicast lock", e);
        }
    }

    /** The engine stops when nothing holds it any more. Main thread only. */
    static void release() {
        if (--holders > 0) {
            return;
        }
        try {
            if (multicast != null) {
                multicast.release();
            }
        } catch (RuntimeException e) {
            Log.w(TAG, "Multicast lock release failed", e);
        }
        multicast = null;
        worker.execute(() -> {
            try {
                if (module != null) {
                    module.callAttr("stop");
                }
            } catch (Throwable e) {
                Log.w(TAG, "Stopping the engine failed: " + describe(e));
            }
        });
    }

    /** Starts the engine unless it is running already. Only while holding it. */
    static void start(Context context, Listener listener) {
        Context app = context.getApplicationContext();
        worker.execute(() -> {
            String address = null;
            String evidence;
            String failed = "Python did not start";
            try {
                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(app));
                }
                failed = "Python started, but pyatv or the relay code did not load";
                PyObject loaded = Python.getInstance().getModule("direct_engine");
                String pyatv = loaded.callAttr("pyatv_version").toString();
                module = loaded;
                failed = "Python started and pyatv " + pyatv + " loaded, but the engine did not start";
                address = loaded.callAttr("start", pairingsFile(app).getPath()).toString();
                evidence = "Python started, pyatv " + pyatv + " loaded.";
            } catch (Throwable e) {
                // Errors too: a missing native library is one.
                evidence = failed + ": " + describe(e);
                Log.w(TAG, evidence);
            }
            final String result = address;
            final String shown = evidence;
            main.post(() -> listener.started(result, shown));
        });
    }

    /**
     * Where pairings with speakers that ask for a code are kept. Android does not back up this
     * folder or move it to a new phone, and no other app can read it.
     */
    private static File pairingsFile(Context app) {
        return new File(app.getNoBackupFilesDir(), "airplay_pairings.json");
    }

    /** Called on the main thread. problem is empty when the step worked, else a sentence to show. */
    interface Step {
        void done(String problem);
    }

    /** Makes the speaker with this id show its code. */
    static void beginPairing(String id, Step step) {
        pairing(step, () -> module.callAttr("begin_pairing", id));
    }

    /** Sends the code the speaker shows. The code is never logged or kept. */
    static void finishPairing(String code, Step step) {
        pairing(step, () -> module.callAttr("finish_pairing", code));
    }

    /** Takes the code off the speaker's screen. Safe to call when nothing is open. */
    static void cancelPairing() {
        pairing(problem -> { }, () -> module.callAttr("cancel_pairing"));
    }

    /** Removes the saved pairing, so the speaker needs a new code the next time. */
    static void forgetPairing(String id, Step step) {
        pairing(step, () -> module.callAttr("forget_pairing", id));
    }

    private static void pairing(Step step, java.util.function.Supplier<PyObject> call) {
        worker.execute(() -> {
            String problem;
            try {
                problem = module == null ? "The speaker engine is not running." : hideToken(call.get().toString());
            } catch (Throwable e) {
                // The type only: nothing that could repeat what was typed.
                problem = "Pairing failed (" + e.getClass().getSimpleName() + "). Try again.";
                Log.w(TAG, problem);
            }
            final String shown = problem;
            main.post(() -> step.done(shown));
        });
    }

    /** Why the latest search for speakers failed, empty if it did not. Not for the main thread. */
    static String lastScanError() {
        try {
            return module == null ? "" : hideToken(module.callAttr("last_error").toString());
        } catch (Throwable e) {
            return describe(e);
        }
    }

    private static String describe(Throwable e) {
        return hideToken(e.toString());
    }

    /** No error text should hold the token. This makes sure. */
    private static String hideToken(String text) {
        return text.replaceAll("token=[\\w-]+", "token=...");
    }
}
