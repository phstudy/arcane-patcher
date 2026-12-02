/*
 * SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
 * Copyright (C) the arcane-patcher contributors
 *
 * This file is part of arcane-patcher: free software under the GNU General Public License version 3 only, with the
 * additional permission (GPL section 7) in LICENSES/AdditionRef-arcane-client-linking.txt: this Program, or any
 * covered work, may be linked or combined with the game client it is applied to. That permission grants no rights to
 * the game client itself, which belongs to its owners; this project does not distribute it.
 */
package arcane.content;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;

/** Files of the content set by their path in it: the APK's assets on the phone (AppContent), a folder in tests. */
public interface Source {
    /** A file's bytes as a stream with its length, or null when there is no such file. */
    Opened open(String rel) throws IOException;

    final class Opened {
        public final InputStream in;
        public final long length;

        public Opened(InputStream in, long length) {
            this.in = in;
            this.length = length;
        }
    }

    /** The whole file, or null when there is no such file. */
    default byte[] read(String rel) throws IOException {
        Opened o = open(rel);
        if (o == null) return null;
        try (InputStream in = o.in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream((int) Math.max(0, Math.min(o.length, 1 << 26)));
            byte[] buf = new byte[1 << 16];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    /** The files under a folder (plain Java: tests run on a desktop JVM). */
    static Source folder(File root) {
        return rel -> {
            File f = new File(root, rel);
            return f.isFile() ? new Opened(new FileInputStream(f), f.length()) : null;
        };
    }
}
