package app.soundripple;

import android.content.Context;
import android.graphics.Color;
import android.graphics.ColorFilter;
import android.graphics.ColorMatrix;
import android.graphics.ColorMatrixColorFilter;
import android.graphics.drawable.Drawable;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.CompoundButton;
import android.widget.ImageView;
import android.widget.ListView;
import android.widget.TextView;

import androidx.annotation.NonNull;
import androidx.appcompat.app.AlertDialog;
import androidx.core.view.AccessibilityDelegateCompat;
import androidx.core.view.ViewCompat;
import androidx.core.view.accessibility.AccessibilityNodeInfoCompat;

import com.google.android.material.color.MaterialColors;
import com.google.android.material.dialog.MaterialAlertDialogBuilder;

import java.util.ArrayList;
import java.util.List;
import java.util.function.Consumer;

/** A Material dialog holding a list to choose from, with loading and message states. */
final class PickerDialog {
    /** The colours of a status pill. */
    enum Tone {
        NEUTRAL(R.drawable.bg_chip_neutral, com.google.android.material.R.attr.colorOnSurfaceVariant),
        OK(R.drawable.bg_chip_ok, com.google.android.material.R.attr.colorOnPrimaryContainer),
        WARN(R.drawable.bg_chip_warn, com.google.android.material.R.attr.colorOnErrorContainer);

        final int background;
        final int textColor;

        Tone(int background, int textColor) {
            this.background = background;
            this.textColor = textColor;
        }
    }

    /** One tile of the list. Empty texts are not shown. */
    static final class Row {
        final String key;
        final String title;
        String detail = "";
        String address = "";
        private final List<String> statuses = new ArrayList<>();
        private final List<Tone> tones = new ArrayList<>();
        boolean checked;
        /** Listed, but a tap does not tick it. */
        boolean locked;
        /** When set, a tap runs this instead of ticking the row (the row then has no tick mark). */
        Runnable onTap;
        /** When set, a long press runs this. */
        Runnable onHold;
        Drawable icon;
        /** Draws the picture grey and pale, for something that is not there right now. */
        boolean faded;
        /** A speaker's model code, saved to choose its picture later. Never shown. */
        String model = "";

        Row(String key, String title) {
            this.key = key;
            this.title = title;
        }

        void status(String text, Tone tone) {
            statuses.add(text);
            tones.add(tone);
        }
    }

    private final MaterialAlertDialogBuilder builder;
    private final View root;
    private AlertDialog dialog;

    PickerDialog(Context context, String title) {
        builder = new MaterialAlertDialogBuilder(context).setTitle(title);
        root = LayoutInflater.from(builder.getContext()).inflate(R.layout.dialog_picker, null);
        builder.setView(root);
    }

    /** For adding buttons before show(). */
    MaterialAlertDialogBuilder builder() {
        return builder;
    }

    void show() {
        dialog = builder.show();
    }

    boolean isShowing() {
        return dialog != null && dialog.isShowing();
    }

    void dismiss() {
        if (isShowing()) {
            dialog.dismiss();
        }
    }

    void showLoading(String text) {
        state(R.id.pickerLoading);
        ((TextView) root.findViewById(R.id.pickerLoadingText)).setText(text);
    }

    /** For the empty and the error state. */
    void showMessage(String text, Runnable retry) {
        state(R.id.pickerMessage);
        ((TextView) root.findViewById(R.id.pickerMessageText)).setText(text);
        root.findViewById(R.id.pickerRetry).setOnClickListener(v -> retry.run());
    }

    /**
     * Show the rows. With many set, a tap ticks or unticks a row; otherwise the row is
     * handed to chosen.
     */
    void showRows(String header, List<Row> rows, boolean many, Consumer<Row> chosen) {
        state(R.id.pickerList);
        TextView headerView = root.findViewById(R.id.pickerHeader);
        headerView.setText(header);
        headerView.setVisibility(header.isEmpty() ? View.GONE : View.VISIBLE);
        ListView list = root.findViewById(R.id.pickerList);
        Adapter adapter = new Adapter(rows, many);
        list.setAdapter(adapter);
        list.setOnItemClickListener((parent, view, position, id) -> {
            Row row = rows.get(position);
            if (row.locked) {
                return;
            }
            if (row.onTap != null) {
                row.onTap.run();
            } else if (many) {
                row.checked = !row.checked;
                adapter.notifyDataSetChanged();
            } else {
                chosen.accept(row);
            }
        });
        list.setOnItemLongClickListener((parent, view, position, id) -> {
            Runnable hold = rows.get(position).onHold;
            if (hold != null) {
                hold.run();
            }
            return hold != null;
        });
        setSaveEnabled(true);
    }

    private void state(int visible) {
        for (int id : new int[]{R.id.pickerLoading, R.id.pickerMessage, R.id.pickerList}) {
            root.findViewById(id).setVisibility(id == visible ? View.VISIBLE : View.GONE);
        }
        if (visible != R.id.pickerList) {
            root.findViewById(R.id.pickerHeader).setVisibility(View.GONE);
            // Nothing to save without a list: saving then would wipe the saved choice.
            setSaveEnabled(false);
        }
    }

    private void setSaveEnabled(boolean enabled) {
        View save = dialog == null ? null : dialog.getButton(AlertDialog.BUTTON_POSITIVE);
        if (save != null) {
            save.setEnabled(enabled);
        }
    }

    private static final class Adapter extends BaseAdapter {
        private final List<Row> rows;
        private final boolean many;
        private final ColorFilter grey;

        Adapter(List<Row> rows, boolean many) {
            this.rows = rows;
            this.many = many;
            ColorMatrix matrix = new ColorMatrix();
            matrix.setSaturation(0);
            this.grey = new ColorMatrixColorFilter(matrix);
        }

        @Override
        public int getCount() {
            return rows.size();
        }

        @Override
        public Object getItem(int position) {
            return rows.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            View view = convertView != null ? convertView : LayoutInflater.from(parent.getContext())
                    .inflate(many ? R.layout.row_pick_many : R.layout.row_pick_one, parent, false);
            Row row = rows.get(position);
            // Views are reused between rows, so everything is set every time.
            View tile = view.findViewById(R.id.rowTile);
            float density = view.getResources().getDisplayMetrics().density;
            tile.setActivated(row.checked);
            tile.setElevation((row.checked ? 5 : 2) * density);
            tile.setOutlineSpotShadowColor(row.checked
                    ? MaterialColors.getColor(tile, androidx.appcompat.R.attr.colorPrimary)
                    : Color.BLACK);
            ImageView icon = view.findViewById(R.id.rowIcon);
            icon.setImageDrawable(row.icon);
            icon.setColorFilter(row.faded ? grey : null);
            icon.setAlpha(row.faded ? 0.45f : 1f);
            // The chosen picture stands a little forward.
            icon.setScaleX(row.checked ? 1.08f : 1f);
            icon.setScaleY(row.checked ? 1.08f : 1f);
            text(view, R.id.rowTitle, row.title);
            text(view, R.id.rowDetail, row.detail);
            text(view, R.id.rowAddress, row.address);
            chips(view.findViewById(R.id.rowChips), row);
            CompoundButton mark = view.findViewById(R.id.rowMark);
            mark.setChecked(row.checked);
            mark.setVisibility(row.onTap != null ? View.INVISIBLE : View.VISIBLE);
            // The mark is only a picture, so screen readers get the state from the row.
            ViewCompat.setAccessibilityDelegate(view, new AccessibilityDelegateCompat() {
                @Override
                public void onInitializeAccessibilityNodeInfo(@NonNull View host,
                                                              @NonNull AccessibilityNodeInfoCompat info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setCheckable(row.onTap == null);
                    info.setChecked(row.checked);
                    info.setEnabled(!row.locked);
                    info.setClassName((row.onTap != null ? android.widget.Button.class
                            : many ? android.widget.CheckBox.class
                            : android.widget.RadioButton.class).getName());
                }
            });
            return view;
        }

        private static void chips(ViewGroup group, Row row) {
            group.removeAllViews();
            group.setVisibility(row.statuses.isEmpty() ? View.GONE : View.VISIBLE);
            LayoutInflater inflater = LayoutInflater.from(group.getContext());
            for (int i = 0; i < row.statuses.size(); i++) {
                Tone tone = row.tones.get(i);
                TextView chip = (TextView) inflater.inflate(R.layout.pick_chip, group, false);
                chip.setText(row.statuses.get(i));
                chip.setBackgroundResource(tone.background);
                chip.setTextColor(MaterialColors.getColor(chip, tone.textColor));
                group.addView(chip);
            }
        }

        private static void text(View view, int id, String value) {
            TextView t = view.findViewById(id);
            t.setText(value);
            t.setVisibility(value.isEmpty() ? View.GONE : View.VISIBLE);
        }
    }
}
