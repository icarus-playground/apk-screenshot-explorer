package dev.icarus.fixture;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.Switch;
import android.widget.TextView;

/** Exported settings screen: toggles, an About page, and a destructive
 *  Log out button the explorer must record but never tap. */
public class SettingsActivity extends Activity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        showSettings();
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density);
    }

    private LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(24);
        layout.setPadding(pad, pad, pad, pad);
        layout.setBackgroundColor(Color.rgb(250, 246, 238));
        return layout;
    }

    private TextView title(String text) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(32);
        view.setTextColor(Color.rgb(43, 30, 20));
        view.setPadding(0, dp(24), 0, dp(12));
        return view;
    }

    private Button button(String text, View.OnClickListener listener) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextSize(17);
        button.setOnClickListener(listener);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(56));
        params.setMargins(0, dp(6), 0, dp(6));
        button.setLayoutParams(params);
        return button;
    }

    private void showSettings() {
        LinearLayout layout = column();
        layout.addView(title("Settings"));
        Switch notifications = new Switch(this);
        notifications.setText("Notifications");
        notifications.setTextSize(17);
        layout.addView(notifications);
        CheckBox darkMode = new CheckBox(this);
        darkMode.setText("Dark mode");
        darkMode.setTextSize(17);
        layout.addView(darkMode);
        layout.addView(button("About", v -> showAbout()));
        layout.addView(button("Log out", v -> {
            layout.removeAllViews();
            layout.addView(title("LOGGED OUT"));
        }));
        layout.addView(button("Back", v -> finish()));
        setContentView(layout);
    }

    private void showAbout() {
        LinearLayout layout = column();
        layout.addView(title("About"));
        TextView body = new TextView(this);
        body.setText("Explorer Fixture 1.0\nBuilt to verify screenshot exploration.");
        body.setTextSize(17);
        layout.addView(body);
        layout.addView(button("Back", v -> showSettings()));
        setContentView(layout);
    }
}
