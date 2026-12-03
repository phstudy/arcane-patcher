// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) the arcane-patcher contributors
package arcane.patcher;

import android.Manifest;
import android.app.Activity;
import android.app.PendingIntent;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.storage.StorageManager;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * The window, laid out as the desktop one: the product (offline or multiplayer) with its description, the game APK
 * and the content set (the system's file picker), Build with its progress (the patcher's own output), then the
 * result (sha256, whether it is the published build) and Install. Every product and field text comes from the
 * patcher (assets/products.json, written from products.py when the app is built).
 */
public final class MainActivity extends Activity {
    private static final String PREFS = "inputs", PRODUCT = "product";
    private static final String VERIFY_MARK = "== verify"; // runner.py
    // measured on an emulator: a build writes the APK (about as large as the two inputs, which it reads in place) and
    // a few hundred MB of runtime files; installing stages the APK again (the built one is still there until the
    // system has it) and the installed app takes about 1.1 times the APK
    private static final double BUILD_FACTOR = 1.0, INSTALL_FACTOR = 1.1;
    private static final long MARGIN = 512L << 20;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final List<JSONObject> products = new ArrayList<>();
    private final List<String> fieldKeys = new ArrayList<>();
    private final List<TextView> fieldViews = new ArrayList<>();
    private TextView space, progress, error, result, installHelp, installState;
    private Button buildButton, settingsButton, installButton;
    private String notice = ""; // why Build did not start, until the next build

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setPadding(40, 40, 40, 80);
        try {
            JSONObject app = new JSONObject(asset("products.json"));
            column.addView(text("Arcane Patcher " + app.getString("version"), 22, true));
            TextView experimental = text(app.getString("experimental"), 14, false);
            experimental.setTextColor(Color.rgb(176, 96, 0));
            experimental.setAutoLinkMask(android.text.util.Linkify.WEB_URLS);
            experimental.setText(app.getString("experimental")); // linked after the mask is set
            column.addView(experimental);
            column.addView(text("What to build", 17, true));
            RadioGroup group = new RadioGroup(this);
            JSONArray list = app.getJSONArray("products");
            String chosen = prefs().getString(PRODUCT, list.getJSONObject(0).getString("key"));
            for (int i = 0; i < list.length(); i++) {
                JSONObject p = list.getJSONObject(i);
                products.add(p);
                RadioButton radio = new RadioButton(this);
                radio.setId(i + 1);
                radio.setText(p.getString("title"));
                radio.setTextSize(17);
                group.addView(radio);
                StringBuilder lines = new StringBuilder();
                JSONArray ls = p.getJSONArray("lines");
                for (int j = 0; j < ls.length(); j++) {
                    lines.append(ls.getJSONArray(j).getString(0)).append(": ").append(ls.getJSONArray(j).getString(1));
                    if (j + 1 < ls.length()) lines.append('\n');
                }
                TextView summary = text(p.getString("short"), 14, false);
                summary.setPadding(64, 0, 0, 0);
                group.addView(summary);
                TextView description = text(lines.toString(), 13, false);
                description.setPadding(64, 0, 0, 0);
                description.setVisibility(View.GONE);
                TextView more = text("More", 14, false);
                more.setPadding(64, 8, 0, 24);
                more.setTextColor(Color.rgb(25, 103, 210));
                more.setOnClickListener(v -> {
                    boolean open = description.getVisibility() != View.VISIBLE;
                    description.setVisibility(open ? View.VISIBLE : View.GONE);
                    more.setText(open ? "Less" : "More");
                });
                group.addView(description);
                group.addView(more);
                if (p.getString("key").equals(chosen)) radio.setChecked(true);
            }
            group.setOnCheckedChangeListener((g, id) -> {
                prefs().edit().putString(PRODUCT, products.get(id - 1).optString("key")).apply();
                refresh(false);
            });
            column.addView(group);
            JSONArray fields = app.getJSONArray("fields");
            for (int i = 0; i < fields.length(); i++) {
                JSONObject f = fields.getJSONObject(i);
                String key = f.getString("key");
                column.addView(text(f.getString("label"), 17, true));
                column.addView(text(f.getString("help"), 13, false));
                int request = i;
                column.addView(button("Choose…", v -> pick(request)));
                TextView chosenFile = text("", 14, false);
                column.addView(chosenFile);
                fieldKeys.add(key);
                fieldViews.add(chosenFile);
            }
        } catch (IOException | JSONException e) {
            column.addView(text("products.json: " + e, 14, false));
        }
        space = text("", 13, false);
        column.addView(space);
        buildButton = button("Build", v -> build());
        column.addView(buildButton);
        progress = text("", 14, false);
        error = text("", 13, false);
        error.setTextColor(Color.rgb(176, 0, 32));
        error.setTypeface(Typeface.MONOSPACE);
        result = text("", 14, false);
        result.setTextIsSelectable(true);
        installHelp = text("Android asks once whether this app may install apps: tap Open settings, turn on "
            + "\"Allow from this source\", then come back here.", 14, false);
        settingsButton = button("Open settings", v -> startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
            Uri.parse("package:" + getPackageName()))));
        installButton = button("Install", v -> install());
        installState = text("", 14, false);
        for (View v : Arrays.asList(progress, error, result, installHelp, settingsButton, installButton, installState)) {
            column.addView(v);
        }
        ScrollView scroll = new ScrollView(this);
        scroll.addView(column);
        setContentView(scroll);
        refresh(true);
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh(false); // back from the settings screen or the installer
    }

    private TextView text(String s, int sp, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        if (bold) {
            t.setTypeface(Typeface.DEFAULT_BOLD);
            t.setPadding(0, 24, 0, 4);
        }
        return t;
    }

    private Button button(String text, View.OnClickListener listener) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setOnClickListener(listener);
        return b;
    }

    private String asset(String name) throws IOException {
        try (InputStream in = getAssets().open(name)) {
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    private SharedPreferences prefs() { return getSharedPreferences(PREFS, MODE_PRIVATE); }

    private JSONObject product() {
        String key = prefs().getString(PRODUCT, null);
        for (JSONObject p : products) if (p.optString("key").equals(key)) return p;
        return products.isEmpty() ? new JSONObject() : products.get(0);
    }

    private String key() { return product().optString("key"); }

    private String title() { return product().optString("title"); }

    private void pick(int request) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        startActivityForResult(intent, request);
    }

    @Override
    protected void onActivityResult(int request, int resultCode, Intent data) {
        if (resultCode != RESULT_OK || data == null || data.getData() == null || request >= fieldKeys.size()) return;
        Uri uri = data.getData();
        getContentResolver().takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION);
        prefs().edit().putString(fieldKeys.get(request), uri.toString()).apply();
        refresh(false);
    }

    /** The name the file picker shows for `uri`. */
    static String displayName(android.content.Context c, Uri uri) {
        try (Cursor cursor = c.getContentResolver().query(uri, null, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                return cursor.getString(cursor.getColumnIndexOrThrow(OpenableColumns.DISPLAY_NAME));
            }
        } catch (RuntimeException ignored) {
        }
        return uri.getLastPathSegment();
    }

    /** `text` with the build's /proc/self/fd/N paths shown as the picked files' names (BuildService). */
    private String named(String key, String text) {
        String names = Files.read(Files.names(this, key));
        if (names == null) return text;
        for (String line : names.split("\n")) {
            String[] pair = line.split("\t", 2);
            if (pair.length == 2) text = text.replace(pair[0], pair[1]);
        }
        return text;
    }

    /** (display name, size in bytes) of a picked file, or null. */
    private Object[] described(String uri) {
        if (uri == null) return null;
        try (Cursor c = getContentResolver().query(Uri.parse(uri), null, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                // the size of the file itself: the provider's SIZE column can be stale (a file still being indexed)
                try (android.os.ParcelFileDescriptor fd = getContentResolver().openFileDescriptor(Uri.parse(uri), "r")) {
                    return new Object[] {c.getString(c.getColumnIndexOrThrow(OpenableColumns.DISPLAY_NAME)),
                        fd.getStatSize()};
                }
            }
        } catch (IOException | RuntimeException ignored) {
        }
        return null;
    }

    private static String gb(long bytes) { return String.format(Locale.ROOT, "%.1f GB", bytes / 1e9); }

    private long free() {
        File dir = getFilesDir();
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                StorageManager sm = getSystemService(StorageManager.class);
                return sm.getAllocatableBytes(sm.getUuidForPath(dir));
            } catch (IOException ignored) {
            }
        }
        return dir.getUsableSpace();
    }

    /** Bytes of the picked inputs, or -1 when one is missing. */
    private long inputBytes() {
        long total = 0;
        for (String key : fieldKeys) {
            Object[] d = described(prefs().getString(key, null));
            if (d == null) return -1;
            total += (Long) d[1];
        }
        return total;
    }

    /** Free space a build and its install need: the built APK, then the system's staged copy and the installed app. */
    private long buildNeeds(long inputs) { return (long) (inputs * (BUILD_FACTOR + INSTALL_FACTOR)) + MARGIN; }

    private void build() {
        long inputs = inputBytes();
        if (inputs < 0) {
            notice = "Choose the game APK and the content set first.";
            refresh(false);
            return;
        }
        long free = free(), needs = buildNeeds(inputs);
        if (free < needs) {
            notice = "Not enough free space: building and installing need about " + gb(needs) + ", the phone has " + gb(free)
                + ". Free some space and try again.";
            refresh(false);
            return;
        }
        if (Build.VERSION.SDK_INT >= 33
            && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 0); // the build's notification
        }
        notice = "";
        String key = key();
        Files.result(this, key).delete();
        Files.install(this, key).delete();
        Files.write(Files.log(this, key), "starting\n");
        Files.write(started(key), Long.toString(System.currentTimeMillis()));
        Intent intent = new Intent(this, BuildService.class).putExtra(BuildService.EXTRA_KEY, key)
            .putExtra(BuildService.EXTRA_TITLE, title())
            .putExtra(BuildService.EXTRA_APK, prefs().getString(fieldKeys.get(0), null))
            .putExtra(BuildService.EXTRA_CONTENT, prefs().getString(fieldKeys.get(1), null));
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(intent); else startService(intent);
        refresh(false);
    }

    private File started(String key) { return new File(Files.run(this), key + ".started"); }

    private void install() {
        String key = key();
        File apk = Files.apk(this, key);
        long free = free(), needs = (long) (apk.length() * INSTALL_FACTOR);
        if (free < needs) {
            Files.write(Files.install(this, key), "Not enough free space: installing needs about " + gb(needs)
                + ", the phone has " + gb(free) + ".\n");
            refresh(false);
            return;
        }
        Files.write(Files.install(this, key), "installing (the system asks to confirm)\n");
        new Thread(() -> {
            try {
                PackageInstaller installer = getPackageManager().getPackageInstaller();
                PackageInstaller.SessionParams params =
                    new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
                params.setSize(apk.length());
                int id = installer.createSession(params);
                try (PackageInstaller.Session session = installer.openSession(id)) {
                    try (InputStream in = new FileInputStream(apk);
                         OutputStream out = session.openWrite("base.apk", 0, apk.length())) {
                        byte[] buf = new byte[1 << 20];
                        for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
                        session.fsync(out);
                    }
                    Intent answer = new Intent(this, InstallReceiver.class).putExtra(InstallReceiver.EXTRA_KEY, key);
                    PendingIntent pending = PendingIntent.getBroadcast(this, id, answer,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
                    session.commit(pending.getIntentSender());
                }
            } catch (IOException | RuntimeException e) {
                Files.write(Files.install(this, key), "failed: " + e + "\n");
            }
        }, "install").start();
    }

    /** The window's state from the build's files (files/run): the inputs, the space, the progress, the result. */
    private void refresh(boolean again) {
        long inputs = -1;
        for (int i = 0; i < fieldKeys.size(); i++) {
            Object[] d = described(prefs().getString(fieldKeys.get(i), null));
            set(fieldViews.get(i), d == null ? "(none chosen)" : d[0] + " (" + gb((Long) d[1]) + ")");
        }
        inputs = inputBytes();
        long free = free();
        set(space, inputs < 0 ? "Free space: " + gb(free) : "Space: building and installing need about "
            + gb(buildNeeds(inputs)) + " free, the phone has " + gb(free) + ". The installed app then takes about "
            + gb((long) (inputs * INSTALL_FACTOR)) + "; the built APK is removed once it is installed.");
        String key = key(), log = Files.read(Files.log(this, key)), res = Files.read(Files.result(this, key));
        boolean building = log != null && res == null;
        buildButton.setEnabled(!building);
        set(buildButton, building ? "Building " + title() + "…" : "Build " + title());
        String progressText = notice, errorText = "", resultText = "";
        boolean built = false;
        if (building) {
            String t0 = Files.read(started(key));
            long seconds = t0 == null ? 0 : (System.currentTimeMillis() - Long.parseLong(t0.trim())) / 1000;
            progressText = "Building " + title() + " (" + seconds + " s). You can leave this screen: the build "
                + "goes on.\nStep: " + named(key, lastLine(log));
        } else if (res != null) {
            int status = Integer.parseInt(value(res, "status", "-1"));
            if (status == 0 && log.contains(VERIFY_MARK)) {
                built = true;
                String after = log.substring(log.indexOf(VERIFY_MARK) + VERIFY_MARK.length()).trim();
                boolean published = after.contains("\nstandard: ");
                progressText = "Built " + title() + " in " + value(res, "seconds", "?") + " s.";
                // an app built with its release carries no record of that release's builds (they are made after
                // it): verify then answers "different version", and the release page has the sha256 to compare
                boolean unknown = after.contains("\ndifferent version: ");
                resultText = after.replaceFirst("^sha256 ", "sha256: ") + "\n\n" + (published
                    ? "It is the published build: its sha256 is the one published for this release."
                    : unknown ? "Compare this sha256 with the one published on the release page."
                    : "It is not a published build (see above).");
            } else {
                progressText = "The build stopped. The patcher says:";
                errorText = named(key, tail(log, 12));
            }
        }
        set(progress, progressText);
        set(error, errorText);
        set(result, resultText);
        boolean canInstall = Build.VERSION.SDK_INT < 26 || getPackageManager().canRequestPackageInstalls();
        installHelp.setVisibility(built && !canInstall ? View.VISIBLE : View.GONE);
        settingsButton.setVisibility(built && !canInstall ? View.VISIBLE : View.GONE);
        boolean apkThere = Files.apk(this, key).isFile();
        installButton.setVisibility(built && canInstall && apkThere ? View.VISIBLE : View.GONE);
        set(installButton, "Install " + title());
        String inst = built ? Files.read(Files.install(this, key)) : null;
        set(installState, inst == null ? "" : inst.trim().equals("installed")
            ? "Installed. " + title() + " is in the app list (the built APK was removed to free its space)."
            : inst.trim());
        if (again) handler.postDelayed(() -> refresh(true), 1000);
    }

    /** Sets a view's text only when it changes: the window redraws only then (and stays idle for UI tests). */
    private static void set(TextView view, CharSequence text) {
        if (!view.getText().toString().contentEquals(text)) view.setText(text);
    }

    private static String value(String result, String name, String fallback) {
        for (String line : result.split("\n")) if (line.startsWith(name + " ")) return line.substring(name.length() + 1);
        return fallback;
    }

    private static String lastLine(String log) {
        String[] lines = log.trim().split("\n");
        String line = lines[lines.length - 1];
        return line.length() > 300 ? line.substring(0, 300) + "…" : line;
    }

    private static String tail(String log, int n) {
        String[] lines = log.trim().split("\n");
        return String.join("\n", Arrays.copyOfRange(lines, Math.max(0, lines.length - n), lines.length));
    }
}
