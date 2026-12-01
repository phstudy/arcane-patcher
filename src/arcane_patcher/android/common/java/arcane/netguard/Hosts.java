/*
 * SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
 * Copyright (C) the arcane-patcher contributors
 *
 * This file is part of arcane-patcher: free software under the GNU General Public License version 3 only, with the
 * additional permission (GPL section 7) in LICENSES/AdditionRef-arcane-client-linking.txt: this Program, or any
 * covered work, may be linked or combined with the game client it is applied to. That permission grants no rights to
 * the game client itself, which belongs to its owners; this project does not distribute it.
 */
package arcane.netguard;

import java.util.Locale;

/**
 * Which hosts the app may reach: loopback (the offline variant's server, the multiplayer variant's proxy) and the game
 * server chosen at run time (setServer, the multiplayer variant). Plain Java (no Android classes), so it is tested on
 * a desktop JVM.
 */
public final class Hosts {
    private volatile String server;

    public void setServer(String host) {
        server = host == null || host.trim().isEmpty() ? null : normalize(host);
    }

    /** True if `host` (a name or an address literal) may be reached; no host = not a network address. */
    public boolean isAllowed(String host) {
        if (host == null || host.isEmpty()) return true;
        String h = normalize(host);
        return isLoopback(h) || h.equals(server);
    }

    static String normalize(String host) {
        String h = host.trim().toLowerCase(Locale.ROOT);
        if (h.startsWith("[") && h.endsWith("]")) h = h.substring(1, h.length() - 1);
        if (h.endsWith(".")) h = h.substring(0, h.length() - 1);
        return h;
    }

    static boolean isLoopback(String h) {
        if (h.equals("localhost") || h.equals("::1") || h.equals("0:0:0:0:0:0:0:1")) return true;
        if (h.startsWith("::ffff:")) h = h.substring(7);
        return h.startsWith("127.") && isIpv4(h);
    }

    static boolean isIpv4(String h) {
        String[] parts = h.split("\\.", -1);
        if (parts.length != 4) return false;
        for (String p : parts) {
            if (p.isEmpty() || p.length() > 3) return false;
            for (int i = 0; i < p.length(); i++) if (p.charAt(i) < '0' || p.charAt(i) > '9') return false;
            if (Integer.parseInt(p) > 255) return false;
        }
        return true;
    }

    /** An address literal: looking it up asks no DNS server. */
    static boolean isLiteral(String h) {
        return isIpv4(h) || h.indexOf(':') >= 0;
    }

    static boolean networkScheme(String scheme) {
        if (scheme == null) return false;
        String s = scheme.toLowerCase(Locale.ROOT);
        return s.equals("http") || s.equals("https") || s.equals("ws") || s.equals("wss") || s.equals("ftp");
    }

    /** For tests on a desktop JVM: the arg "server=H" sets the server, every other arg prints "H yes|no". */
    public static void main(String[] args) {
        Hosts hosts = new Hosts();
        for (String a : args) {
            if (a.startsWith("server=")) hosts.setServer(a.substring(7));
            else System.out.println(a + " " + (hosts.isAllowed(a) ? "yes" : "no"));
        }
    }
}
