package app.soundripple;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.os.Build;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewTreeObserver;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import androidx.activity.OnBackPressedCallback;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;

import com.google.android.material.color.MaterialColors;

import java.util.ArrayList;
import java.util.List;

/**
 * The guided tour: dims the screen, leaves a hole over the part being explained and shows a card
 * beside it. It lies over the whole main screen, which cannot be touched or focused meanwhile.
 */
@SuppressLint("ViewConstructor") // only ever made in code
final class TourOverlay extends FrameLayout {
    private static final class Step {
        /** The view the step is about, or 0 for none. */
        final int target;
        final String title, text;

        Step(int target, String title, String text) {
            this.target = target;
            this.title = title;
            this.text = text;
        }
    }

    /** direct is "This phone (no relay)". Steps about a hidden part are left out later. */
    private static Step[] allSteps(boolean direct) {
        // The choice in Android's own prompt only exists from Android 14.
        String shareWhat = Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE
                ? " Choose the entire screen there. The app picked in SoundRipple is still the only one sent." : "";
        return new Step[]{
                new Step(0, "Welcome to SoundRipple",
                        "It sends this phone's sound to your AirPlay speakers, from the phone itself or "
                                + "through the SoundRipple relay, a program on a computer. This short tour "
                                + "shows what each part does."),
                new Step(R.id.settingsButton, "Settings",
                        "Light or dark, colours from your wallpaper where Android offers them, "
                                + "this tour again, and the debug log."),
                new Step(R.id.connectionCard, "Connection",
                        "This phone (no relay): the phone finds the speakers on your Wi-Fi and plays to "
                                + "them itself. This way is new. Relay: a computer running the SoundRipple "
                                + "relay does that part."),
                new Step(R.id.relayCard, "Relay",
                        "Paste your relay's address, with its token. It starts with ws:// or wss://. You "
                                + "can give several, one per line, and they are tried in order. The Advanced "
                                + "part is only for a relay behind Cloudflare Access."),
                new Step(R.id.appCard, "What to cast",
                        "All apps, or just one. Calls are never sent, and some apps do not allow their "
                                + "sound to be captured."),
                new Step(R.id.speakerCard, "Where it plays", direct
                        ? "Choose speakers looks for the AirPlay speakers on your Wi-Fi and shows each one "
                                + "with a picture of the device. Tick one or several, then Save. Several "
                                + "speakers may drift slightly apart. A speaker that asks for a code, such as "
                                + "an Apple TV, is paired by tapping it in the list."
                        : "Choose speakers asks the relay which AirPlay speakers it can find and shows each "
                                + "one with a picture of the device. Tick one or several, then Save. Relay "
                                + "default goes back to the speakers the relay was started with. Several "
                                + "speakers may drift slightly apart. If a speaker needs pairing, that is "
                                + "done on the relay, not in this app."),
                new Step(R.id.volumeCard, "Speaker volume",
                        "Once a cast is playing, this slider sets how loud the speakers are."),
                new Step(R.id.muteCard, "Turn this phone down",
                        "Normally the phone keeps playing the sound too. With this on, its media volume goes "
                                + "to the lowest step while casting and back when you stop. A change takes "
                                + "effect the next time you start."),
                new Step(R.id.mobileCard, "Mobile data",
                        "When this is off, sound is only sent over Wi-Fi or Ethernet that is not metered, "
                                + "and a cast waits on anything else. A hotspot or other metered Wi-Fi "
                                + "counts as mobile data. Playing uses about 640 MB an hour."),
                new Step(R.id.delayCard, "Delay",
                        "How much sound is held back before it plays. Raise it if you hear stutters, lower "
                                + "it for less lag. Changing it while casting causes a gap of a couple of "
                                + "seconds."),
                new Step(R.id.startButton, "Start casting",
                        "Android may first ask for the microphone permission, which it requires for "
                                + "capturing the phone's sound (SoundRipple does not record from the "
                                + "microphone), and for notifications. Then Android shows its own "
                                + "screen-sharing question, every time. SoundRipple cannot change it."
                                + shareWhat + " While casting the button reads Stop. The line below it says "
                                + "what is happening."),
                new Step(0, "That is all",
                        "Settings brings this tour back at any time. While casting, the notification has "
                                + "a Stop button. If you add the SoundRipple tile to Quick Settings, it "
                                + "stops a cast, or opens the app to start one."),
        };
    }

    private final ScrollView scroll;
    private final Runnable onClose;
    private final List<Step> steps = new ArrayList<>();
    private final View card;
    private final TextView title, text, count;
    private final ScrollView textScroll;
    private final Button back, next;
    private final OnBackPressedCallback backKey = new OnBackPressedCallback(true) {
        @Override
        public void handleOnBackPressed() {
            close();
        }
    };
    private final ViewTreeObserver.OnPreDrawListener follow = () -> {
        place();
        return true;
    };
    private final Paint dim = new Paint();
    private final Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path path = new Path();
    private final RectF hole = new RectF();
    /** What the screen underneath was like before, to put back. */
    private final int oldImportance, oldDescendantFocus, oldFocusable;
    private int index;
    private boolean bringIntoView;

    /** Lies itself over the activity's content and shows the step at {@code first}. */
    TourOverlay(AppCompatActivity activity, ScrollView scroll, int first, Runnable onClose) {
        super(activity);
        this.scroll = scroll;
        this.onClose = onClose;
        boolean direct = CaptureService.isDirect(
                activity.getSharedPreferences(CaptureService.PREFS, Context.MODE_PRIVATE));
        for (Step step : allSteps(direct)) {
            View target = step.target == 0 ? null : scroll.findViewById(step.target);
            if (step.target == 0 || (target != null && target.isShown())) {
                steps.add(step);
            }
        }

        setWillNotDraw(false);
        setClipToPadding(false);
        dim.setColor(0x9E000000);
        ring.setStyle(Paint.Style.STROKE);
        ring.setStrokeWidth(dp(2));
        ring.setColor(MaterialColors.getColor(scroll, androidx.appcompat.R.attr.colorPrimary));

        activity.getLayoutInflater().inflate(R.layout.tour_card, this, true);
        card = getChildAt(0);
        card.setAccessibilityPaneTitle("Guided tour");
        title = findViewById(R.id.tourTitle);
        title.setAccessibilityHeading(true);
        text = findViewById(R.id.tourText);
        textScroll = findViewById(R.id.tourScroll);
        count = findViewById(R.id.tourCount);
        back = findViewById(R.id.tourBack);
        next = findViewById(R.id.tourNext);
        findViewById(R.id.tourClose).setOnClickListener(v -> close());
        back.setOnClickListener(v -> show(index - 1));
        next.setOnClickListener(v -> {
            if (index == steps.size() - 1) {
                close();
            } else {
                show(index + 1);
            }
        });

        // The overlay takes focus off the screen below. It must not look focused itself.
        setFocusableInTouchMode(true);
        setDefaultFocusHighlightEnabled(false);
        // Nor be a stop of its own for a screen reader. The card's parts still are.
        setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        oldImportance = scroll.getImportantForAccessibility();
        oldDescendantFocus = scroll.getDescendantFocusability();
        oldFocusable = scroll.getFocusable();
        View focused = activity.getCurrentFocus();
        WindowCompat.getInsetsController(activity.getWindow(), scroll).hide(WindowInsetsCompat.Type.ime());

        // Keeps TalkBack, the keyboard and the Tab key out of the screen below.
        scroll.setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
        scroll.setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS);
        scroll.setFocusable(false);

        ((ViewGroup) activity.findViewById(android.R.id.content)).addView(this,
                new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT));
        if (focused != null) {
            focused.clearFocus();
        }
        requestFocus();

        // The card keeps clear of the system bars and any camera cut-out.
        ViewCompat.setOnApplyWindowInsetsListener(this, (v, windowInsets) -> {
            Insets bars = windowInsets.getInsets(
                    WindowInsetsCompat.Type.systemBars() | WindowInsetsCompat.Type.displayCutout());
            v.setPadding(bars.left + dp(12), bars.top + dp(12), bars.right + dp(12), bars.bottom + dp(12));
            return windowInsets;
        });
        ViewCompat.requestApplyInsets(this);

        activity.getOnBackPressedDispatcher().addCallback(activity, backKey);
        show(Math.max(0, Math.min(first, steps.size() - 1)));
    }

    /** The step on screen, to come back to after the activity is recreated. */
    int step() {
        return index;
    }

    private void show(int i) {
        index = i;
        Step step = steps.get(i);
        title.setText(step.title);
        boolean project = i == steps.size() - 1 && !MainActivity.REPO_URL.isEmpty();
        text.setText(project ? step.text + "\n\nIf SoundRipple is useful to you, a star on GitHub helps "
                + "others find it. The setup guide and the place to report problems are there too."
                : step.text);
        View link = findViewById(R.id.tourLink);
        link.setVisibility(project ? VISIBLE : GONE);
        link.setOnClickListener(v -> MainActivity.openRepo(getContext()));
        textScroll.scrollTo(0, 0);
        count.setText((i + 1) + " of " + steps.size());
        back.setVisibility(i == 0 ? INVISIBLE : VISIBLE);
        next.setText(i == steps.size() - 1 ? "Done" : "Next");
        // Done on the next frame, when everything has its size.
        bringIntoView = true;
        invalidate();
        title.post(() -> title.performAccessibilityAction(
                AccessibilityNodeInfo.ACTION_ACCESSIBILITY_FOCUS, null));
    }

    /** Done, the close button and the back button all end up here. */
    private void close() {
        ViewGroup parent = (ViewGroup) getParent();
        if (parent == null) {
            return;
        }
        backKey.remove();
        // Removed first, so that focus does not jump into a text field underneath.
        parent.removeView(this);
        scroll.setImportantForAccessibility(oldImportance);
        scroll.setDescendantFocusability(oldDescendantFocus);
        scroll.setFocusable(oldFocusable);
        scroll.scrollTo(0, 0);
        onClose.run();
    }

    @Override
    protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        getViewTreeObserver().addOnPreDrawListener(follow);
    }

    @Override
    protected void onDetachedFromWindow() {
        getViewTreeObserver().removeOnPreDrawListener(follow);
        super.onDetachedFromWindow();
    }

    @Override
    protected void onSizeChanged(int w, int h, int oldW, int oldH) {
        super.onSizeChanged(w, h, oldW, oldH);
        bringIntoView = true;
    }

    /** Before each frame: put the hole over its view and the card where there is room. */
    private void place() {
        if (getWidth() == 0 || getHeight() == 0) {
            return;
        }
        int id = steps.get(index).target;
        View target = id == 0 ? null : scroll.findViewById(id);
        if (target != null && (!target.isShown() || target.getHeight() == 0)) {
            target = null;
        }

        if (bringIntoView && target != null) {
            Rect r = new Rect(0, 0, target.getWidth(), target.getHeight());
            scroll.offsetDescendantRectToMyCoords(target, r);
            // Near the top, which leaves the room below for the card.
            scroll.scrollTo(0, r.top - getPaddingTop() - dp(12));
        }
        bringIntoView = false;

        RectF now = new RectF();
        if (target != null) {
            int[] at = new int[2];
            int[] own = new int[2];
            target.getLocationInWindow(at);
            getLocationInWindow(own);
            now.set(at[0] - own[0], at[1] - own[1],
                    at[0] - own[0] + target.getWidth(), at[1] - own[1] + target.getHeight());
            now.inset(-dp(6), -dp(6));
            if (!now.intersect(0, 0, getWidth(), getHeight())) {
                now.setEmpty();
            }
        }
        if (!now.equals(hole)) {
            hole.set(now);
            invalidate();
        }
        placeCard();
    }

    private void placeCard() {
        int top = getPaddingTop();
        int bottom = getHeight() - getPaddingBottom();
        int room = bottom - top;
        int width = Math.min(getWidth() - getPaddingLeft() - getPaddingRight(), dp(480));
        int vertical = Gravity.CENTER_VERTICAL;
        int topMargin = 0;
        int bottomMargin = 0;
        if (!hole.isEmpty()) {
            int below = bottom - (int) hole.bottom - dp(12);
            int above = (int) hole.top - dp(12) - top;
            // Less than this is no use: the card then lies over part of the lit area.
            int need = Math.min(room, (int) (dp(200) * getResources().getConfiguration().fontScale));
            if (below >= need && below >= above) {
                vertical = Gravity.TOP;
                topMargin = room - below;
            } else if (above >= need) {
                vertical = Gravity.BOTTOM;
                bottomMargin = room - above;
            } else {
                vertical = Gravity.BOTTOM;
                topMargin = room - Math.min(room, Math.max(need, room * 6 / 10));
            }
        }
        // The margins also limit the card's height; its text scrolls when that is not enough.
        LayoutParams lp = (LayoutParams) card.getLayoutParams();
        int gravity = vertical | Gravity.CENTER_HORIZONTAL;
        if (lp.width != width || lp.gravity != gravity || lp.topMargin != topMargin
                || lp.bottomMargin != bottomMargin) {
            lp.width = width;
            lp.gravity = gravity;
            lp.topMargin = topMargin;
            lp.bottomMargin = bottomMargin;
            card.setLayoutParams(lp);
        }
    }

    @Override
    protected void onDraw(Canvas canvas) {
        path.reset();
        path.setFillType(Path.FillType.EVEN_ODD);
        path.addRect(0, 0, getWidth(), getHeight(), Path.Direction.CW);
        if (!hole.isEmpty()) {
            path.addRoundRect(hole, dp(14), dp(14), Path.Direction.CW);
        }
        canvas.drawPath(path, dim);
        if (!hole.isEmpty()) {
            canvas.drawRoundRect(hole, dp(14), dp(14), ring);
        }
    }

    // Whatever the card does not use stops here: touches, the mouse wheel and hovering.
    @SuppressLint("ClickableViewAccessibility")
    @Override
    public boolean onTouchEvent(MotionEvent event) {
        return true;
    }

    @Override
    public boolean onGenericMotionEvent(MotionEvent event) {
        return true;
    }

    @Override
    public boolean onHoverEvent(MotionEvent event) {
        return true;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density);
    }
}
