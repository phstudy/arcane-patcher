// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) the arcane-patcher contributors
package arcane.patcher;

import android.content.Context;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/** Where a build keeps its files, all in the app's own storage (one file system: the patcher moves, never copies). */
final class Files {
    private Files() {}

    static File py(Context c) { return new File(c.getFilesDir(), "py"); }
    static File run(Context c) { return mkdirs(new File(c.getFilesDir(), "run")); }
    static File out(Context c) { return mkdirs(new File(c.getFilesDir(), "out")); }
    static File tmp(Context c) { return new File(c.getFilesDir(), "tmp"); }
    static File home(Context c) { return mkdirs(new File(c.getFilesDir(), "home")); }

    static File apk(Context c, String key) { return new File(out(c), key + ".apk"); }
    static File log(Context c, String key) { return new File(run(c), key + ".log"); }
    static File result(Context c, String key) { return new File(run(c), key + ".result"); }
    static File install(Context c, String key) { return new File(run(c), key + ".install"); }
    static File names(Context c, String key) { return new File(run(c), key + ".names"); }

    static File mkdirs(File d) {
        d.mkdirs();
        return d;
    }

    static void delete(File f) {
        File[] children = f.listFiles();
        if (children != null) for (File child : children) delete(child);
        f.delete();
    }

    static String read(File f) {
        try (InputStream in = new FileInputStream(f)) {
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException e) {
            return null;
        }
    }

    static void write(File f, String text) {
        try (java.io.FileOutputStream out = new java.io.FileOutputStream(f)) {
            out.write(text.getBytes(StandardCharsets.UTF_8));
        } catch (IOException ignored) {
        }
    }
}
