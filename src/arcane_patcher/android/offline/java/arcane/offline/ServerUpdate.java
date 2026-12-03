/*
 * SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
 * Copyright (C) the arcane-patcher contributors
 *
 * This file is part of arcane-patcher: free software under the GNU General Public License version 3 only, with the
 * additional permission (GPL section 7) in LICENSES/AdditionRef-arcane-client-linking.txt: this Program, or any
 * covered work, may be linked or combined with the game client it is applied to. That permission grants no rights to
 * the game client itself, which belongs to its owners; this project does not distribute it.
 */
package arcane.offline;

import arcane.content.Files;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

/**
 * The offline build's server updates: the latest arcane-server release's update file (arcane-server-update.json:
 * version, min_app, and the server zip's name, sha256 and size, written by the server's tools/android_package.py),
 * the zip it names, and the folder the launcher runs the server from.
 *
 * Only the setup screen uses it, before it starts the server, and only from fixed addresses: it starts at the
 * releases of RELEASES on github.com, whose downloads redirect to a host of GitHub's download domain
 * (*.githubusercontent.com: GitHub has changed that host before); every hop is checked (allowedHop: https, github.com
 * or *.githubusercontent.com) and nothing else is followed. A zip whose sha256 or size is not the update file's is deleted. An update is taken only when its
 * version is above the one in use (the APK's own server or an earlier update) and the app is at least its min_app
 * (the patch file version the APK was built with); there is no going back to an older server.
 *
 * Layout (the app's files dir): arcane_offline/server/<version>/ (src/arcane_server, content, proto: the zip as
 * released) and arcane_offline/server/current (the version in use). Without them the APK's own server runs.
 *
 * Android-free (no Android classes): tests run it on a desktop JVM (main).
 */
final class ServerUpdate {
    static final String RELEASES = "https://github.com/phstudy/arcane-server/releases";
    static final String UPDATE_FILE = "arcane-server-update.json";
    static final String START_HOST = "github.com";
    /** GitHub's download hosts: release-assets.githubusercontent.com today, objects.githubusercontent.com before. */
    static final String DOWNLOAD_DOMAIN = ".githubusercontent.com";
    /** A debug property with another releases address (tests: a local server; its host is then the one allowed).
     *  Read only by builds that are not standard (base): a standard build always uses RELEASES. */
    static final String BASE_PROPERTY = "debug.arcane.update_base";
    /** The whole check (connecting, redirects, reading the update file) gives up after this. */
    static final long CHECK_MS = 3000;
    static final String CURRENT = "current";
    private static final int MAX_REDIRECTS = 5;
    private static final int MAX_UPDATE_FILE = 64 << 10;

    private ServerUpdate() {}

    /** What the update file says. */
    static final class Manifest {
        final String version, minApp, zipName, sha256;
        final long size;

        Manifest(String version, String minApp, String zipName, String sha256, long size) {
            this.version = version;
            this.minApp = minApp;
            this.zipName = zipName;
            this.sha256 = sha256;
            this.size = size;
        }

        /** Parse and check the update file (IOException: not one this launcher can use). */
        static Manifest parse(String json) throws IOException {
            Map<String, Object> doc = Json.object(json);
            Object zip = doc.get("zip");
            if (!Integer.valueOf(1).equals(doc.get("format")) || !(zip instanceof Map)) {
                throw new IOException("not a format 1 update file");
            }
            Map<?, ?> z = (Map<?, ?>) zip;
            String version = string(doc, "version"), minApp = string(doc, "min_app");
            String name = string(z, "name"), sha = string(z, "sha256");
            Object size = z.get("size");
            if (!isVersion(version) || !isVersion(minApp)) throw new IOException("bad version in the update file");
            if (!name.equals("arcane-server-android-" + version + ".zip")) throw new IOException("bad zip name " + name);
            if (!sha.matches("[0-9a-f]{64}")) throw new IOException("bad sha256 in the update file");
            if (!(size instanceof Integer || size instanceof Long) || ((Number) size).longValue() <= 0) {
                throw new IOException("bad size in the update file");
            }
            return new Manifest(version, minApp, name, sha, ((Number) size).longValue());
        }

        private static String string(Map<?, ?> m, String key) throws IOException {
            Object v = m.get(key);
            if (!(v instanceof String)) throw new IOException("no " + key + " in the update file");
            return (String) v;
        }
    }

    // --- versions -----------------------------------------------------------------------------------------------

    static boolean isVersion(String v) {
        return v != null && v.matches("\\d{1,9}(\\.\\d{1,9})*");
    }

    /** <0, 0, >0 as `a` is below, equal to, above `b` (1.2 == 1.2.0); an invalid version counts as 0. */
    static int compare(String a, String b) {
        String[] x = isVersion(a) ? a.split("\\.") : new String[] {"0"};
        String[] y = isVersion(b) ? b.split("\\.") : new String[] {"0"};
        for (int i = 0; i < Math.max(x.length, y.length); i++) {
            long p = i < x.length ? Long.parseLong(x[i]) : 0, q = i < y.length ? Long.parseLong(y[i]) : 0;
            if (p != q) return p < q ? -1 : 1;
        }
        return 0;
    }

    enum Action { NONE, NEEDS_NEWER_APP, DOWNLOAD }

    /** What to do with update file `m`, the server version in use and the app's version. */
    static Action decide(Manifest m, String inUse, String app) {
        if (compare(m.version, inUse) <= 0) return Action.NONE;
        return compare(app, m.minApp) < 0 ? Action.NEEDS_NEWER_APP : Action.DOWNLOAD;
    }

    // --- addresses ----------------------------------------------------------------------------------------------

    /** The releases address: RELEASES, or for a build whose tier (arcane_build.json) is not "standard" the debug
     *  property's value when it is set. A standard build (the published ones) never takes another address. */
    static String base(String tier, String debugBase) {
        String b = debugBase == null ? "" : debugBase.trim();
        return b.isEmpty() || "standard".equals(tier) ? RELEASES : b.replaceAll("/+$", "");
    }

    static URL updateUrl(String base) throws IOException {
        return new URL(base + "/latest/download/" + UPDATE_FILE);
    }

    static URL zipUrl(String base, Manifest m) throws IOException {
        return new URL(base + "/download/v" + m.version + "/" + m.zipName);
    }

    private static String host(URL u) {
        String h = u.getHost() == null ? "" : u.getHost().toLowerCase(Locale.ROOT);
        return h.endsWith(".") ? h.substring(0, h.length() - 1) : h;
    }

    /** Where the update starts: RELEASES on github.com over https (a debug base: its own scheme and host). */
    static boolean allowedStart(URL u, String base) {
        if (!base.equals(RELEASES)) return sameOrigin(u, base);
        return "https".equals(u.getProtocol()) && host(u).equals(START_HOST);
    }

    /** A hop the update may go to: https to github.com or a host under GitHub's download domain (a debug base: its own
     *  scheme and host only). */
    static boolean allowedHop(URL u, String base) {
        if (!base.equals(RELEASES)) return sameOrigin(u, base);
        String h = host(u);
        return "https".equals(u.getProtocol()) && (h.equals(START_HOST)
                || h.endsWith(DOWNLOAD_DOMAIN) && h.length() > DOWNLOAD_DOMAIN.length());
    }

    private static boolean sameOrigin(URL u, String base) {
        try {
            URL b = new URL(base);
            return u.getProtocol().equals(b.getProtocol()) && host(u).equals(host(b));
        } catch (IOException e) {
            return false;
        }
    }

    private static javax.net.ssl.SSLSocketFactory tls;

    /**
     * TLS trusting the device's system certificate authorities (not ones a user added). Not the app's default: the
     * build's network security config trusts none (patch.py NSC_XML), so no third-party SDK reaches a host; the
     * update is reached only here. A desktop JVM (no AndroidCAStore) uses its default.
     */
    static synchronized javax.net.ssl.SSLSocketFactory tls() {
        if (tls == null) {
            try {
                java.security.KeyStore device = java.security.KeyStore.getInstance("AndroidCAStore");
                device.load(null, null);
                java.security.KeyStore system = java.security.KeyStore.getInstance(java.security.KeyStore.getDefaultType());
                system.load(null, null);
                for (String alias : java.util.Collections.list(device.aliases())) {
                    if (alias.startsWith("system:")) system.setCertificateEntry(alias, device.getCertificate(alias));
                }
                javax.net.ssl.TrustManagerFactory tmf = javax.net.ssl.TrustManagerFactory.getInstance(
                        javax.net.ssl.TrustManagerFactory.getDefaultAlgorithm());
                tmf.init(system);
                javax.net.ssl.SSLContext ctx = javax.net.ssl.SSLContext.getInstance("TLS");
                ctx.init(null, tmf.getTrustManagers(), null);
                tls = ctx.getSocketFactory();
            } catch (java.security.GeneralSecurityException | IOException e) {
                tls = (javax.net.ssl.SSLSocketFactory) javax.net.ssl.SSLSocketFactory.getDefault();
            }
        }
        return tls;
    }

    interface Opener {
        /** A connection to `u`, refused unless allowedHop (NetGuard.openOutside). */
        HttpURLConnection open(URL u) throws IOException;
    }

    /**
     * GET `u` through `opener`, following redirects by hand (the start checked with allowedStart, each redirect with
     * allowedHop, here and again in the opener), within `deadline`
     * (System.currentTimeMillis) and at most `maxBytes` bytes, to `out`. Returns the bytes written.
     */
    static long get(Opener opener, String base, URL u, long deadline, long maxBytes, OutputStream out,
                    Progress progress) throws IOException {
        for (int hop = 0; hop <= MAX_REDIRECTS; hop++) {
            if (hop == 0 ? !allowedStart(u, base) : !allowedHop(u, base)) {
                throw new IOException("refused " + (hop == 0 ? "start at " : "redirect to ") + u.getProtocol() + "://"
                        + u.getHost());
            }
            HttpURLConnection c = opener.open(u);
            if (c instanceof javax.net.ssl.HttpsURLConnection) ((javax.net.ssl.HttpsURLConnection) c).setSSLSocketFactory(tls());
            try {
                int left = remaining(deadline);
                c.setInstanceFollowRedirects(false);
                c.setConnectTimeout(left);
                c.setReadTimeout(left);
                int code = c.getResponseCode();
                if (code >= 300 && code < 400) {
                    String to = c.getHeaderField("Location");
                    if (to == null) throw new IOException("redirect without a location from " + u.getHost());
                    u = new URL(u, to);
                    continue;
                }
                if (code != 200) throw new IOException("HTTP " + code + " from " + u.getHost());
                long length = c.getContentLengthLong();
                if (length > maxBytes) throw new IOException("too large: " + length + " bytes");
                long n = 0;
                byte[] buf = new byte[1 << 16];
                try (InputStream in = c.getInputStream()) {
                    int r;
                    while ((r = in.read(buf)) > 0) {
                        n += r;
                        if (n > maxBytes) throw new IOException("too large: over " + maxBytes + " bytes");
                        remaining(deadline);
                        out.write(buf, 0, r);
                        if (progress != null) progress.bytes(n, length);
                    }
                }
                return n;
            } finally {
                c.disconnect();
            }
        }
        throw new IOException("too many redirects");
    }

    private static int remaining(long deadline) throws IOException {
        long left = deadline - System.currentTimeMillis();
        if (left <= 0) throw new IOException("timed out");
        return (int) Math.min(left, Integer.MAX_VALUE);
    }

    interface Progress {
        /** `done` of `total` bytes (total -1: unknown); throwing stops the download (the player cancelled it). */
        void bytes(long done, long total) throws IOException;
    }

    /** The update file of `base`, within CHECK_MS from now. */
    static Manifest check(Opener opener, String base) throws IOException {
        java.io.ByteArrayOutputStream b = new java.io.ByteArrayOutputStream();
        get(opener, base, updateUrl(base), System.currentTimeMillis() + CHECK_MS, MAX_UPDATE_FILE, b, null);
        return Manifest.parse(new String(b.toByteArray(), StandardCharsets.UTF_8));
    }

    // --- the server folder --------------------------------------------------------------------------------------

    /** The update's zip didn't match the update file: it was deleted. */
    static final class Mismatch extends IOException {
        Mismatch(String what) {
            super(what);
        }
    }

    /** Download the zip of `m` into `dir` (arcane_offline/server), check it and make it the server in use. */
    static void download(Opener opener, String base, Manifest m, File dir, long timeoutMs, Progress progress)
            throws IOException {
        dir.mkdirs();
        File zip = new File(dir, m.zipName + ".part");
        try (OutputStream o = new FileOutputStream(zip)) {
            get(opener, base, zipUrl(base, m), System.currentTimeMillis() + timeoutMs, m.size, o, progress);
        } catch (IOException e) {
            zip.delete();
            throw e;
        }
        install(m, zip, dir);
    }

    /**
     * Check `zip` against `m` (size, sha256: Mismatch, and the zip deleted, if either differs), unpack it as
     * dir/<version> (all new: nothing of an earlier copy stays) and record it in dir/current; older versions go.
     */
    static void install(Manifest m, File zip, File dir) throws IOException {
        try {
            if (zip.length() != m.size) throw new Mismatch("size " + zip.length() + ", expected " + m.size);
            String sha = sha256(zip);
            if (!sha.equals(m.sha256)) throw new Mismatch("sha256 " + sha + ", expected " + m.sha256);
            File tmp = new File(dir, m.version + ".tmp"), out = new File(dir, m.version);
            Files.deleteTree(tmp);
            tmp.mkdirs();
            try (InputStream in = new FileInputStream(zip)) {
                Files.unzip(in, tmp, null);
            }
            if (!new File(tmp, "src/arcane_server/__main__.py").isFile() || !new File(tmp, "content").isDirectory()
                    || !new File(tmp, "proto").isDirectory()) {
                Files.deleteTree(tmp);
                throw new Mismatch("not a server release (src/arcane_server, content, proto)");
            }
            Files.deleteTree(out);
            if (!tmp.renameTo(out)) throw new IOException("rename " + tmp + " -> " + out);
            write(new File(dir, CURRENT), m.version);
            File[] old = dir.listFiles();
            if (old != null) for (File f : old) if (!f.getName().equals(CURRENT) && !f.getName().equals(m.version)) Files.deleteTree(f);
        } finally {
            zip.delete();
        }
    }

    /** The update in `dir` that is in use (its folder is there), or null. */
    static String installed(File dir) {
        try (InputStream in = new FileInputStream(new File(dir, CURRENT))) {
            String v = Files.readAll(in).trim();
            return isVersion(v) && new File(dir, v + "/src/arcane_server/__main__.py").isFile() ? v : null;
        } catch (IOException e) {
            return null;
        }
    }

    /**
     * The server version in use: the update in `dir` when it is above the APK's own `bundled`, else `bundled` (and
     * an update the APK has caught up with, e.g. after installing a newer build, is removed).
     */
    static String inUse(File dir, String bundled) {
        String v = installed(dir);
        if (v == null || compare(v, bundled) > 0) return v == null ? bundled : v;
        Files.deleteTree(dir);  // (not without an update in use: a download may be under way there)
        return bundled;
    }

    static void write(File f, String text) throws IOException {
        File tmp = new File(f.getPath() + ".tmp");
        try (OutputStream o = new FileOutputStream(tmp)) {
            o.write((text + "\n").getBytes(StandardCharsets.UTF_8));
        }
        // rename(2) replaces f in one step (Android, Linux, macOS); Windows' rename refuses an existing target, so
        // there f goes first (java.nio's REPLACE_EXISTING needs API 26; the app runs from 24)
        if (!tmp.renameTo(f) && !(f.delete() && tmp.renameTo(f))) throw new IOException("rename " + tmp + " -> " + f);
    }

    static String sha256(File f) throws IOException {
        try (InputStream in = new FileInputStream(f)) {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] buf = new byte[1 << 16];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
            StringBuilder s = new StringBuilder();
            for (byte b : md.digest()) s.append(String.format(Locale.ROOT, "%02x", b));
            return s.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** The JSON the update file is written in (objects, strings, integers, true / false / null): no org.json here. */
    static final class Json {
        private final String s;
        private int i;

        private Json(String s) {
            this.s = s;
        }

        @SuppressWarnings("unchecked")
        static Map<String, Object> object(String text) throws IOException {
            Json p = new Json(text);
            Object v = p.value();
            p.space();
            if (p.i != text.length() || !(v instanceof Map)) throw new IOException("not a JSON object");
            return (Map<String, Object>) v;
        }

        private void space() {
            while (i < s.length() && Character.isWhitespace(s.charAt(i))) i++;
        }

        private IOException bad() {
            return new IOException("bad JSON at " + i);
        }

        private Object value() throws IOException {
            space();
            if (i >= s.length()) throw bad();
            char c = s.charAt(i);
            if (c == '{') {
                i++;
                Map<String, Object> m = new HashMap<>();
                space();
                if (i < s.length() && s.charAt(i) == '}') {
                    i++;
                    return m;
                }
                while (true) {
                    space();
                    if (i >= s.length() || s.charAt(i) != '"') throw bad();
                    String k = string();
                    space();
                    if (i >= s.length() || s.charAt(i++) != ':') throw bad();
                    m.put(k, value());
                    space();
                    if (i >= s.length()) throw bad();
                    char d = s.charAt(i++);
                    if (d == '}') return m;
                    if (d != ',') throw bad();
                }
            }
            if (c == '"') return string();
            for (String word : new String[] {"true", "false", "null"}) {
                if (s.startsWith(word, i)) {
                    i += word.length();
                    return word.equals("null") ? null : Boolean.valueOf(word.equals("true"));
                }
            }
            int start = i;
            if (c == '-') i++;
            while (i < s.length() && Character.isDigit(s.charAt(i))) i++;
            if (i == start || i - start > 18) throw bad();
            long n = Long.parseLong(s.substring(start, i));
            return n == (int) n ? (Object) (int) n : (Object) n;
        }

        private String string() throws IOException {
            i++;  // the opening quote
            StringBuilder b = new StringBuilder();
            while (i < s.length()) {
                char c = s.charAt(i++);
                if (c == '"') return b.toString();
                if (c == '\\') {
                    if (i >= s.length()) break;
                    char e = s.charAt(i++);
                    if (e == 'u' && i + 4 <= s.length()) {
                        b.append((char) Integer.parseInt(s.substring(i, i + 4), 16));
                        i += 4;
                    } else {
                        b.append(e == 'n' ? '\n' : e == 't' ? '\t' : e);
                    }
                } else {
                    b.append(c);
                }
            }
            throw bad();
        }
    }

    /**
     * Tests (desktop JVM): `compare A B`; `decide UPDATE_FILE IN_USE APP` (the file's path); `install UPDATE_FILE ZIP
     * DIR` (prints "installed V" or the error's class and message); `inuse DIR BUNDLED`; `hops BASE URL...`.
     */
    public static void main(String[] args) throws IOException {
        switch (args[0]) {
            case "compare":
                System.out.println(compare(args[1], args[2]));
                break;
            case "decide":
                try {
                    System.out.println(decide(Manifest.parse(read(args[1])), args[2], args[3]));
                } catch (IOException e) {
                    System.out.println("refused: " + e.getMessage());
                }
                break;
            case "install":
                try {
                    install(Manifest.parse(read(args[1])), new File(args[2]), new File(args[3]));
                    System.out.println("installed " + installed(new File(args[3])));
                } catch (IOException e) {
                    System.out.println(e.getClass().getSimpleName() + ": " + e.getMessage());
                }
                break;
            case "hops":  // BASE URL...: "start yes|no hop yes|no" per URL
                for (int i = 2; i < args.length; i++) {
                    URL u = new URL(args[i]);
                    System.out.println(args[i] + " start " + (allowedStart(u, args[1]) ? "yes" : "no") + " hop "
                            + (allowedHop(u, args[1]) ? "yes" : "no"));
                }
                break;
            case "base":  // TIER DEBUG_BASE ("-": unset)
                System.out.println(base(args[1], args[2].equals("-") ? null : args[2]));
                break;
            case "inuse":
                System.out.println(inUse(new File(args[1]), args[2]));
                break;
            default:
                throw new IllegalArgumentException(args[0]);
        }
    }

    private static String read(String path) throws IOException {
        try (InputStream in = new FileInputStream(path)) {
            return Files.readAll(in);
        }
    }
}
