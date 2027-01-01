package dev.icarus.fixture;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** Deterministic explorer fixture: onboarding, form, tabs, list, dialog,
 *  and destructive buttons that must never be tapped by the explorer. */
public class MainActivity extends Activity {
    private String screen = "welcome";
    private String userName = "Guest";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Intent intent = getIntent();
        if (intent != null && intent.getData() != null
                && "profile".equals(intent.getData().getHost())) {
            showProfile();
        } else {
            showWelcome();
        }
    }

    @Override
    public void onBackPressed() {
        if ("welcome".equals(screen)) {
            super.onBackPressed();
        } else if ("home".equals(screen)) {
            showWelcome();
        } else {
            showHome();
        }
    }

    private LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(24);
        layout.setPadding(pad, pad, pad, pad);
        layout.setBackgroundColor(Color.rgb(250, 246, 238));
        return layout;
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density);
    }

    private TextView title(String text) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(32);
        view.setTextColor(Color.rgb(43, 30, 20));
        view.setPadding(0, dp(24), 0, dp(12));
        return view;
    }

    private TextView body(String text) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(17);
        view.setTextColor(Color.rgb(90, 74, 60));
        view.setPadding(0, dp(4), 0, dp(16));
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

    private LinearLayout tabBar() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.BOTTOM);
        String[] tabs = {"Feed", "Profile", "Settings"};
        for (final String tab : tabs) {
            Button button = new Button(this);
            button.setText(tab);
            button.setAllCaps(false);
            button.setLayoutParams(new LinearLayout.LayoutParams(
                    0, dp(64), 1f));
            button.setOnClickListener(v -> {
                if ("Feed".equals(tab)) {
                    showHome();
                } else if ("Profile".equals(tab)) {
                    showProfile();
                } else {
                    startActivity(new Intent(this, SettingsActivity.class));
                }
            });
            bar.addView(button);
        }
        return bar;
    }

    private void showWelcome() {
        screen = "welcome";
        LinearLayout layout = column();
        layout.addView(title("Explorer Fixture"));
        layout.addView(body("Know what is left today. Set a budget, log a "
                + "purchase, see how much you have left."));
        layout.addView(button("Get started", v -> showForm()));
        layout.addView(button("Skip", v -> showHome()));
        layout.addView(button("Delete account", v -> {
            layout.removeAllViews();
            layout.addView(title("DELETED"));
            layout.addView(body("The explorer tapped a destructive button."));
        }));
        setContentView(layout);
    }

    private void showForm() {
        screen = "form";
        LinearLayout layout = column();
        layout.addView(title("What's your name?"));
        final EditText name = new EditText(this);
        name.setHint("Your name");
        layout.addView(name);
        final EditText email = new EditText(this);
        email.setHint("Email");
        email.setInputType(InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        layout.addView(email);
        final TextView error = body("");
        layout.addView(error);
        layout.addView(button("Continue", v -> {
            if (name.getText().toString().trim().isEmpty()
                    || !email.getText().toString().contains("@")) {
                error.setText("Please enter a name and a valid email.");
            } else {
                userName = name.getText().toString().trim();
                showHome();
            }
        }));
        layout.addView(button("Back", v -> showWelcome()));
        setContentView(layout);
    }

    private void showHome() {
        screen = "home";
        LinearLayout layout = column();
        layout.addView(title("Feed"));
        layout.addView(body("Hello, " + userName + ". You have 337.50 left today."));
        layout.addView(button("Show dialog", v -> new AlertDialog.Builder(this)
                .setTitle("Remove this item?")
                .setMessage("This cannot be undone.")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Delete item", (d, w) -> showWelcome())
                .show()));
        ScrollView scroll = new ScrollView(this);
        LinearLayout list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        for (int i = 1; i <= 30; i++) {
            final int index = i;
            list.addView(button("Transaction " + index, v -> showDetail(index)));
        }
        scroll.addView(list);
        layout.addView(scroll, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        layout.addView(tabBar());
        setContentView(layout);
    }

    private void showDetail(int index) {
        screen = "detail";
        LinearLayout layout = column();
        layout.addView(title("Transaction " + index));
        layout.addView(body("Amount: " + (index * 3) + ".50\nCategory: Groceries"));
        layout.addView(button("Edit", v -> showForm()));
        layout.addView(button("Back to feed", v -> showHome()));
        layout.addView(tabBar());
        setContentView(layout);
    }

    private void showProfile() {
        screen = "profile";
        LinearLayout layout = column();
        layout.addView(title("Profile"));
        layout.addView(body(userName + "\ntest@example.com\nMain currency: EUR"));
        layout.addView(button("Edit profile", v -> showForm()));
        layout.addView(new View(this), new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        layout.addView(tabBar());
        setContentView(layout);
    }
}
