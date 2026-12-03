// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) the arcane-patcher contributors
package arcane.patcher;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * One standard build (`arcane-patcher build <key> --apk ... --content ...`) in its own process, then the process
 * ends. The player's files are read where they are, through the descriptors the file picker opened: the patcher reads
 * a /proc/self/fd/N path through the descriptor itself (infile.py), nothing is copied. files/run/<key>.names maps those
 * paths to the picked files' names for the window. The result (exit status, seconds, peak memory) goes to
 * files/run/<key>.result. A foreground service: the build goes on when the player leaves the window.
 */
public final class BuildService extends Service {
    static final String EXTRA_KEY = "key", EXTRA_TITLE = "title", EXTRA_APK = "apk", EXTRA_CONTENT = "content";
    private static final String CHANNEL = "build";

    private Notification notification(String title) {
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = getSystemService(NotificationManager.class);
            nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Build", NotificationManager.IMPORTANCE_LOW));
            b = new Notification.Builder(this, CHANNEL);
        } else {
            b = new Notification.Builder(this);
        }
        return b.setSmallIcon(android.R.drawable.stat_sys_download).setContentTitle("Building " + title)
            .setContentText("Open Arcane Patcher to see the progress").setOngoing(true)
            .setContentIntent(android.app.PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                android.app.PendingIntent.FLAG_IMMUTABLE)).build();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String key = intent.getStringExtra(EXTRA_KEY);
        Uri apk = Uri.parse(intent.getStringExtra(EXTRA_APK));
        Uri content = Uri.parse(intent.getStringExtra(EXTRA_CONTENT));
        startForeground(1, notification(intent.getStringExtra(EXTRA_TITLE)));
        new Thread(() -> {
            build(key, apk, content);
            stopSelf();
            System.exit(0); // the interpreter is not started twice in one process
        }, "build").start();
        return START_NOT_STICKY;
    }

    private void build(String key, Uri apkUri, Uri contentUri) {
        File result = Files.result(this, key);
        result.delete();
        Files.write(Files.log(this, key), "preparing\n");
        long start = SystemClock.elapsedRealtime();
        int status;
        try (ParcelFileDescriptor apk = getContentResolver().openFileDescriptor(apkUri, "r");
             ParcelFileDescriptor content = getContentResolver().openFileDescriptor(contentUri, "r")) {
            File py = prepare();
            String apkPath = "/proc/self/fd/" + apk.getFd(), contentPath = "/proc/self/fd/" + content.getFd();
            Files.write(Files.names(this, key), apkPath + "\t" + MainActivity.displayName(this, apkUri) + "\n"
                + contentPath + "\t" + MainActivity.displayName(this, contentUri) + "\n");
            File tmp = Files.tmp(this);
            Files.delete(tmp);
            tmp.mkdirs();
            File out = Files.apk(this, key);
            out.delete();
            // argv[0] a path: sys.executable is then set, and CPython for Android writes stdout and stderr to the
            // log file rather than to the system log (its _android_support does so only when it is empty)
            String[] argv = {new File(py, "python").getPath(), new File(py, "root/runner.py").getPath(), key,
                apkPath, contentPath, out.getPath()};
            String[] env = {
                "PYTHONHOME=" + py, "PYTHONPATH=" + new File(py, "site") + ":" + new File(py, "root/src"),
                "PYTHONDONTWRITEBYTECODE=1", "PYTHONUNBUFFERED=1", "HOME=" + Files.home(this), "TMPDIR=" + tmp,
                "ARCANE_CACHE=" + new File(py, "cache"), "CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1"};
            status = Native.run(argv, env, Files.log(this, key).getPath());
            Files.delete(tmp);
        } catch (IOException | RuntimeException e) {
            Files.write(Files.log(this, key), "cannot start the build: " + e + "\n");
            status = -1;
        }
        long seconds = (SystemClock.elapsedRealtime() - start) / 1000;
        Files.write(result, "status " + status + "\nseconds " + seconds + "\nmax_rss_kb " + Native.maxRssKb() + "\n");
    }

    /** files/py: the runtime (assets/runtime.zip), unpacked once per installed version of the app. */
    private File prepare() throws IOException {
        File py = Files.py(this);
        String stamp;
        try {
            stamp = Long.toString(getPackageManager().getPackageInfo(getPackageName(), 0).lastUpdateTime);
        } catch (PackageManager.NameNotFoundException e) {
            throw new IOException(e);
        }
        File stampFile = new File(py, ".stamp");
        if (stamp.equals(Files.read(stampFile))) return py;
        Files.delete(py);
        String root = py.getCanonicalPath() + File.separator;
        byte[] buf = new byte[1 << 16];
        try (InputStream in = getAssets().open("runtime.zip"); ZipInputStream zip = new ZipInputStream(in)) {
            for (ZipEntry e; (e = zip.getNextEntry()) != null; ) {
                File f = new File(py, e.getName());
                if (!f.getCanonicalPath().startsWith(root)) throw new IOException("bad entry " + e.getName());
                if (e.isDirectory()) continue;
                f.getParentFile().mkdirs();
                try (FileOutputStream out = new FileOutputStream(f)) {
                    for (int n; (n = zip.read(buf)) > 0; ) out.write(buf, 0, n);
                }
            }
        }
        Files.write(stampFile, stamp);
        return py;
    }
}
