/*
 * SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
 * Copyright (C) the arcane-patcher contributors
 *
 * This file is part of arcane-patcher: free software under the GNU General Public License version 3 only, with the
 * additional permission (GPL section 7) in LICENSES/AdditionRef-arcane-client-linking.txt: this Program, or any
 * covered work, may be linked or combined with the game client it is applied to. That permission grants no rights to
 * the game client itself, which belongs to its owners; this project does not distribute it.
 */
package arcane.multiplayer;

/**
 * The setup screen's status line when it opens (SetupActivity): one choice, by the build and the phone's state, so a
 * build that carries the content set never shows anything about importing it, also after an update from a build that
 * imported it. Plain Java: tests run it on a desktop JVM (`java arcane.multiplayer.StartStatus BUNDLED IMPORTED
 * SERVER`).
 */
public final class StartStatus {
    public static final String IMPORTED = "Game data imported. Enter the game server's address and tap Play.";

    private StartStatus() {}

    /** The status when the screen opens: `bundled` (the APK carries the content set), `imported` (an import build's
     *  set is there), `saved` (the last server, or null). Null: ask for the game data zip (showNeedData). */
    public static String opening(boolean bundled, boolean imported, String saved) {
        if (!bundled && !imported) return null;
        if (saved != null) return "Last server: " + saved + "\nTap Play, or enter or scan another address to change server.";
        return "Enter the address of the game server you play on, as its host gave it to you (host name or IP and "
                + "port, e.g. http://203.0.113.5:18080), or scan the QR code of its join page.";
    }

    /** After an import finished (only an import build imports). */
    public static String afterImport(boolean bundled, String saved) {
        return bundled ? opening(true, true, saved) : IMPORTED;
    }

    public static void main(String[] args) {
        String s = opening(Boolean.parseBoolean(args[0]), Boolean.parseBoolean(args[1]), args.length > 2 ? args[2] : null);
        System.out.println(s == null ? "<ask for the zip>" : s);
    }
}
