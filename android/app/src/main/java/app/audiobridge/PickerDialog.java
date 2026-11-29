package app.audiobridge;

import android.content.Context;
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

import java.util.List;
import java.util.function.Consumer;

/** A Material dialog holding a list to choose from, with loading and message states. */
final class PickerDialog {
    /** One line of the list. Empty texts are not shown. */
    static final class Row {
        final String key;
        final String title;
        String detail = "";
        String route = "";
        String tags = "";
        String note = "";
        boolean warning;
        boolean checked;
        Drawable icon;

        Row(String key, String title) {
            this.key = key;
            this.title = title;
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
            if (many) {
                row.checked = !row.checked;
                adapter.notifyDataSetChanged();
            } else {
                chosen.accept(row);
            }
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
        private final boolean icons;

        Adapter(List<Row> rows, boolean many) {
            this.rows = rows;
            this.many = many;
            this.icons = rows.stream().anyMatch(r -> r.icon != null);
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
            ImageView icon = view.findViewById(R.id.rowIcon);
            // Kept as space on a row without one, so the names line up.
            icon.setVisibility(!icons ? View.GONE : row.icon == null ? View.INVISIBLE : View.VISIBLE);
            icon.setImageDrawable(row.icon);
            text(view, R.id.rowTitle, row.title);
            text(view, R.id.rowDetail, row.detail);
            text(view, R.id.rowRoute, row.route);
            text(view, R.id.rowTags, row.tags);
            TextView note = view.findViewById(R.id.rowNote);
            text(view, R.id.rowNote, row.note);
            note.setTextColor(MaterialColors.getColor(note, row.warning
                    ? com.google.android.material.R.attr.colorError
                    : com.google.android.material.R.attr.colorOnSurfaceVariant));
            ((CompoundButton) view.findViewById(R.id.rowMark)).setChecked(row.checked);
            // The mark is only a picture, so screen readers get the state from the row.
            ViewCompat.setAccessibilityDelegate(view, new AccessibilityDelegateCompat() {
                @Override
                public void onInitializeAccessibilityNodeInfo(@NonNull View host,
                                                              @NonNull AccessibilityNodeInfoCompat info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setCheckable(true);
                    info.setChecked(row.checked);
                    info.setClassName((many ? android.widget.CheckBox.class
                            : android.widget.RadioButton.class).getName());
                }
            });
            return view;
        }

        private static void text(View view, int id, String value) {
            TextView t = view.findViewById(id);
            t.setText(value);
            t.setVisibility(value.isEmpty() ? View.GONE : View.VISIBLE);
        }
    }
}
