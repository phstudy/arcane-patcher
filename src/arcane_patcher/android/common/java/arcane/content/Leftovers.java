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

import java.io.File;
import java.io.IOException;

/**
 * What one kind of build leaves on the phone for the other, handled at every start before the game runs
 * (AppContent.prepare). The two kinds install over each other (same package and key):
 *
 *   a build that carries the content set (every standard build): removes the imported copy a build that imports
 *   the set left (IMPORTED, and its unfinished IMPORTED.tmp), and once the game's bundle cache (GAME_BUNDLE_CACHE:
 *   the bundles the game downloaded; it loads every bundle from the APK now), which frees up to 3 GB;
 *   a build that imports the set (advanced --import-on-phone): keeps both; removes what the offline server unpacked
 *   from a build that carried the set (BUNDLED_SERVER_DATA, about 90 MiB: unused now); the set is imported again on
 *   the setup screen (a build that carried it left none), which then says why (SWITCHED_TO_IMPORT, until the
 *   import completes); the game downloads and caches its bundles again. It forgets that the cache was cleared
 *   (CACHE_CLEARED), so switching back to a build that carries the set clears it again.
 *
 * Removing gigabytes takes seconds, and this runs on the main thread before the game's first screen (a content
 * provider), so a folder to remove is first moved into its folder's TRASH (a rename: instant, and from then on the
 * game and the server no longer see it), and the trash is emptied afterwards on a background thread (emptyTrash; a
 * trash left by a killed process is emptied at the next start).
 *
 * Plain Java (tests run it on a desktop JVM: `java arcane.content.Leftovers bundled|imported EXT FILES`).
 */
public final class Leftovers {
    /** The imported content set (external files dir; DataImport). */
    public static final String IMPORTED = "arcane_data";
    /** The game's bundle cache (Unity's), in the external files dir. */
    public static final String GAME_BUNDLE_CACHE = "UnityCache";
    /** Marker (internal files dir): the bundle cache was cleared since the last build that imports the set. */
    public static final String CACHE_CLEARED = "game_bundle_cache_cleared";
    /** The offline server's files of a build that carries the set (internal files dir; OfflineServer). */
    public static final String BUNDLED_SERVER_DATA = "arcane_offline/data";
    /** The game's cache of the Loc files it downloaded (its LocalizationService's CACHE_DIR, in the app's cache dirs),
     *  kept per localization version id: a file cached once is never fetched again for that id. */
    public static final String LOCALIZATION_CACHE = "localization";
    /** Marker (internal files dir): the install (PackageInfo.lastUpdateTime) the caches were last checked for. */
    public static final String LAST_INSTALL = "last_install";
    /** Where removed folders wait to be deleted (in the external and in the internal files dir). */
    public static final String TRASH = ".arcane_trash";
    /** Marker (internal files dir): an import build installed over a build that carried the set, not imported yet. */
    public static final String SWITCHED_TO_IMPORT = "switched_to_import";

    private Leftovers() {}

    /** `ext`: the app's external files dir (may be null), `files`: its internal one. */
    public static void prepare(boolean bundled, File ext, File files) throws IOException {
        File cleared = new File(files, CACHE_CLEARED);
        File serverData = new File(files, BUNDLED_SERVER_DATA);
        if (!bundled) {
            if (cleared.exists() || serverData.exists()) {  // the build before this one carried the set
                File switched = new File(files, SWITCHED_TO_IMPORT);
                if (!switched.exists() && !switched.createNewFile()) throw new IOException("cannot write " + switched);
            }
            discard(serverData, files);
            if (cleared.exists() && !cleared.delete()) throw new IOException("cannot remove " + cleared);
            return;
        }
        Files.deleteTree(new File(files, SWITCHED_TO_IMPORT));
        for (File base : new File[] {ext, files}) {
            if (base == null) continue;
            discard(new File(base, IMPORTED), base);
            discard(new File(base, IMPORTED + ".tmp"), base);
        }
        if (!cleared.exists()) {
            if (ext != null) discard(new File(ext, GAME_BUNDLE_CACHE), ext);
            discard(new File(files, GAME_BUNDLE_CACHE), files);
            if (!cleared.createNewFile()) throw new IOException("cannot write " + cleared);
        }
    }

    /** Move `dir` (if it is there) into base's TRASH: gone for everyone at once, deleted later by emptyTrash. A rename
     *  that fails (another file system) deletes it right away instead. */
    static void discard(File dir, File base) throws IOException {
        if (!dir.exists()) return;
        File trash = new File(base, TRASH);
        if (!trash.isDirectory() && !trash.mkdirs()) throw new IOException("cannot make " + trash);
        File target = new File(trash, dir.getName() + "-" + System.nanoTime());
        if (!dir.renameTo(target)) Files.deleteTree(dir);
    }

    /** Delete what discard moved aside (both files dirs; may run on any thread). */
    public static void emptyTrash(File... bases) {
        for (File base : bases) {
            if (base != null) Files.deleteTree(new File(base, TRASH));
        }
    }

    /** An import build was installed over a build that carried the set and has not imported it yet (the setup screen
     *  says why it asks for the zip again). */
    public static boolean switchedToImport(File files) {
        return new File(files, SWITCHED_TO_IMPORT).exists();
    }

    /** The import finished (DataImport). */
    public static void imported(File files) {
        Files.deleteTree(new File(files, SWITCHED_TO_IMPORT));
    }

    /** Why the setup screen asks for the game data zip: a sentence that says this build differs from the one before,
     *  or "" the first time. */
    public static String reimportReason(File files) {
        return switchedToImport(files)
                ? "This version of the app does not carry the game data inside it, unlike the version it replaced, so "
                + "the game data zip has to be imported once more. Your accounts are kept. "
                : "";
    }

    /**
     * At the first start of a new install (an update included): the game's cached Loc files are removed, so it fetches
     * them again from what this build serves. The game keys that cache by the localization version id alone, which
     * does not change with the app: an earlier build that served a language in English (its pins did not match the
     * player's file) left that English text cached under the language, and the update kept showing English.
     */
    public static void forgetCachedLocalization(String install, File files, File... cacheDirs) throws IOException {
        File last = new File(files, LAST_INSTALL);
        String before = last.isFile() ? new String(java.nio.file.Files.readAllBytes(last.toPath()),
                java.nio.charset.StandardCharsets.UTF_8) : "";
        if (install.equals(before)) return;
        for (File dir : cacheDirs) {
            if (dir != null) Files.deleteTree(new File(dir, LOCALIZATION_CACHE));  // small: at once
        }
        java.nio.file.Files.write(last.toPath(), install.getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }

    /** `java arcane.content.Leftovers bundled|imported EXT FILES [INSTALL CACHE...]` (tests). */
    public static void main(String[] args) throws IOException {
        prepare("bundled".equals(args[0]), new File(args[1]), new File(args[2]));
        if (System.getenv("ARCANE_KEEP_TRASH") == null) emptyTrash(new File(args[1]), new File(args[2]));
        if (args.length > 3) {
            File[] caches = new File[args.length - 4];
            for (int i = 4; i < args.length; i++) caches[i - 4] = new File(args[i]);
            forgetCachedLocalization(args[3], new File(args[2]), caches);
        }
    }
}
