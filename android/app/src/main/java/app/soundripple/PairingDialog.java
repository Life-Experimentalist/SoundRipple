package app.soundripple;

import android.content.Context;
import android.view.LayoutInflater;
import android.view.View;
import android.widget.TextView;

import androidx.appcompat.app.AlertDialog;

import com.google.android.material.dialog.MaterialAlertDialogBuilder;
import com.google.android.material.progressindicator.LinearProgressIndicator;
import com.google.android.material.textfield.TextInputEditText;
import com.google.android.material.textfield.TextInputLayout;

/**
 * Pairs this phone with a speaker that shows a code (an Apple TV), in "This phone (no relay)".
 * The speaker shows the code, the person types it here, and the engine keeps the pairing.
 * A wrong or old code ends that attempt, so the way on is a new code: "Try again".
 *
 * The code is never logged, saved or put in a message, and the field is emptied at the end.
 */
final class PairingDialog {
    private enum State { ASKING, CODE, SENDING, FAILED }

    private final String id;
    private final String name;
    private final Runnable paired;
    private final AlertDialog dialog;
    private final TextView message;
    private final LinearProgressIndicator progress;
    private final TextInputLayout codeLayout;
    private final TextInputEditText code;
    private State state = State.ASKING;
    private boolean done;

    /** paired runs on the main thread once the speaker accepted the code and it is kept. */
    PairingDialog(Context context, String id, String name, Runnable paired) {
        this.id = id;
        this.name = name;
        this.paired = paired;
        View root = LayoutInflater.from(context).inflate(R.layout.dialog_pair, null);
        message = root.findViewById(R.id.pairMessage);
        progress = root.findViewById(R.id.pairProgress);
        codeLayout = root.findViewById(R.id.pairCodeLayout);
        code = root.findViewById(R.id.pairCode);
        dialog = new MaterialAlertDialogBuilder(context)
                .setTitle("Pair with " + name)
                .setView(root)
                .setPositiveButton("Pair", null)  // set below, so a tap does not close the dialog
                .setNegativeButton("Cancel", null)
                .setOnDismissListener(d -> {
                    code.setText("");
                    if (!done) {
                        DirectEngine.cancelPairing();  // takes the code off the screen
                    }
                })
                .create();
    }

    void show() {
        dialog.show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            if (state == State.CODE) {
                send();
            } else if (state == State.FAILED) {
                begin();
            }
        });
        begin();
    }

    /** Asks the speaker to show a code. */
    private void begin() {
        set(State.ASKING, "Asking " + name + " to show a code on its screen.");
        DirectEngine.beginPairing(id, problem -> {
            if (!dialog.isShowing()) {
                return;
            }
            if (problem.isEmpty()) {
                set(State.CODE, "Type the four digit code that " + name + " shows.");
                code.requestFocus();
            } else {
                set(State.FAILED, problem);
            }
        });
    }

    private void send() {
        String typed = code.getText() == null ? "" : code.getText().toString().trim();
        if (typed.length() != 4 || !typed.chars().allMatch(c -> c >= '0' && c <= '9')) {
            codeLayout.setError("The code has four digits.");  // nothing was sent, the speaker keeps its code
            return;
        }
        codeLayout.setError(null);
        set(State.SENDING, "Checking the code with " + name + ".");
        DirectEngine.finishPairing(typed, problem -> {
            code.setText("");
            if (!dialog.isShowing()) {
                return;
            }
            if (problem.isEmpty()) {
                done = true;
                dialog.dismiss();
                paired.run();
            } else {
                set(State.FAILED, problem);
            }
        });
    }

    private void set(State next, String text) {
        state = next;
        message.setText(text);
        progress.setVisibility(next == State.ASKING || next == State.SENDING ? View.VISIBLE : View.GONE);
        codeLayout.setVisibility(next == State.CODE ? View.VISIBLE : View.GONE);
        if (next != State.CODE) {
            codeLayout.setError(null);
        }
        if (next == State.FAILED) {
            code.setText("");
        }
        android.widget.Button button = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
        button.setText(next == State.FAILED ? "Try again" : "Pair");
        button.setEnabled(next == State.CODE || next == State.FAILED);
    }
}
