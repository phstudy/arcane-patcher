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

import android.util.Log;
import android.webkit.WebView;

import java.io.IOException;
import java.net.ConnectException;
import java.net.DatagramPacket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.SocketAddress;
import java.net.URL;
import java.net.URLConnection;
import java.net.URLStreamHandler;
import java.net.UnknownHostException;
import java.util.Collections;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * The app reaches its game server and nothing else (the patch file's "third_party" rules, rulesgen.py).
 *
 * The patcher inserts a call to one of the check methods below in front of every call in the game's own dex code that
 * opens a connection or looks up a host (URL.openConnection / openStream, Socket / SocketFactory / connect,
 * InetAddress.getByName / getAllByName, DatagramSocket.send) and after every WebView construction / before every
 * WebView load. A check of a host that is not allowed throws at once what the platform throws when there is no
 * network (ConnectException, UnknownHostException), so the SDK's own error handling runs without waiting for a
 * timeout. A WebView may load from the network only while its page comes from an allowed host
 * (WebSettings.setBlockNetworkLoads). At process start (NetGuardProvider) every http / https URL connection also goes
 * through the same check (URL.setURLStreamHandlerFactory), for code that is not in the APK's dex files (Google Play
 * services modules loaded into the process).
 *
 * Allowed: loopback (the offline variant's server, the multiplayer variant's proxy) and the game server the player
 * chose (setServer, the multiplayer variant). The offline launcher's own server update (openOutside) is the one
 * connection to other hosts (GitHub's, ServerUpdate.allowedHop); the game's code never gets that.
 */
public final class NetGuard {
    static final String TAG = "ArcaneNet";

    private static final Hosts HOSTS = new Hosts();
    private static final Set<String> reported = Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());

    private NetGuard() {}

    /** The game server chosen at run time (the multiplayer variant); replaces the previous one. */
    public static void setServer(String host) {
        HOSTS.setServer(host);
    }

    /** True if `host` (a name or an address literal) may be reached (Hosts). */
    public static boolean isAllowed(String host) {
        return HOSTS.isAllowed(host);
    }

    private static boolean allowedAddress(InetAddress a) {
        return a == null || a.isLoopbackAddress() || a.isAnyLocalAddress() || isAllowed(a.getHostAddress());
    }

    static void report(String host, String what) {
        if (reported.add(what + " " + host)) Log.i(TAG, "refused " + what + " " + host);
    }

    private static ConnectException refused(String host, String what) {
        report(host, what);
        return new ConnectException("refused: " + host + " is not this app's game server");
    }

    // --- the checks the patcher inserts (each throws at once for a host that is not allowed) ---

    /** Before URL.openConnection / openStream / getContent. */
    public static void url(URL u) throws IOException {
        if (u != null && Hosts.networkScheme(u.getProtocol()) && !isAllowed(u.getHost())) throw refused(u.getHost(), "url");
    }

    /** Before Socket.connect / DatagramSocket.connect / SocketChannel.connect (any SocketAddress). */
    public static void address(SocketAddress a) throws IOException {
        if (!(a instanceof InetSocketAddress)) return;
        InetSocketAddress s = (InetSocketAddress) a;
        InetAddress ip = s.getAddress();
        if (ip != null ? !(allowedAddress(ip) || isAllowed(s.getHostString())) : !isAllowed(s.getHostString())) {
            throw refused(s.getHostString(), "connect");
        }
    }

    /** Before new Socket(host, port, ...) / SocketFactory.createSocket(host, port, ...). */
    public static void host(String host) throws IOException {
        if (!isAllowed(host)) throw refused(host, "socket");
    }

    /** Before new Socket(address, port, ...) / SocketFactory.createSocket(address, port, ...) / connect(address, port). */
    public static void inet(InetAddress a) throws IOException {
        if (!allowedAddress(a)) throw refused(a.getHostAddress(), "socket");
    }

    /** Before InetAddress.getByName / getAllByName: a host that is not allowed is not looked up (no DNS query). */
    public static void lookup(String host) throws UnknownHostException {
        if (host == null || isAllowed(host) || Hosts.isLiteral(Hosts.normalize(host))) return;
        report(host, "lookup");
        throw new UnknownHostException(host + ": not this app's game server");
    }

    /** Before DatagramSocket.send (an unconnected socket names the address in each packet). */
    public static void packet(DatagramPacket p) throws IOException {
        if (p != null && !allowedAddress(p.getAddress())) throw refused(p.getAddress().getHostAddress(), "udp");
    }

    /** After a WebView is constructed: no network loads until it loads a page of an allowed host. */
    public static void webView(Object view) {
        if (view instanceof WebView) ((WebView) view).getSettings().setBlockNetworkLoads(true);
    }

    /** Before WebView.loadUrl / postUrl / loadDataWithBaseURL (`url`: the page or base URL, or null). */
    public static void web(Object view, String url) {
        if (!(view instanceof WebView)) return;
        String scheme = null;
        String host = null;
        if (url != null) {
            int colon = url.indexOf(':');
            scheme = colon > 0 ? url.substring(0, colon).toLowerCase(Locale.ROOT) : null;
            if ("javascript".equals(scheme) || "about".equals(scheme)) return;  // runs in the current page
            try {
                host = new URL(url).getHost();
            } catch (IOException e) {
                host = null;
            }
        }
        boolean allow = Hosts.networkScheme(scheme) && host != null && isAllowed(host);
        if (!allow && host != null && Hosts.networkScheme(scheme)) report(host, "webview");
        ((WebView) view).getSettings().setBlockNetworkLoads(!allow);
    }

    // --- process start ---

    /**
     * Every http / https URL connection of the process goes through url() first, then to the platform's own handler.
     * The platform handlers are taken from URLs made before the factory is set: a URL made with a context URL of the
     * same protocol uses the context's handler (java.net.URL(URL, String)).
     */
    /** The platform's handlers (URLs made before the factory was set); null until installUrlHandlers. */
    private static volatile URL platformHttp, platformHttps;

    /**
     * A connection to `u` for the offline launcher's server update only: refused unless `allowed` takes it
     * (ServerUpdate.allowedHop: https to github.com or *.githubusercontent.com), opened with the platform's handler,
     * past the process-wide check. The caller follows redirects itself, through here, so every hop is checked.
     */
    public static URLConnection openOutside(URL u, java.util.function.Predicate<URL> allowed) throws IOException {
        String scheme = u.getProtocol();
        if (!Hosts.networkScheme(scheme) || !allowed.test(u)) throw refused(u.getHost(), "update");
        URL platform = "https".equals(scheme) ? platformHttps : "http".equals(scheme) ? platformHttp : null;
        return platform != null ? new URL(platform, u.toExternalForm()).openConnection() : u.openConnection();
    }

    static void installUrlHandlers() throws IOException {
        final URL http = new URL("http://localhost/");
        final URL https = new URL("https://localhost/");
        platformHttp = http;
        platformHttps = https;
        URL.setURLStreamHandlerFactory(protocol -> {
            final URL platform = "http".equals(protocol) ? http : "https".equals(protocol) ? https : null;
            if (platform == null) return null;  // other protocols: the platform's handler
            return new URLStreamHandler() {
                @Override
                protected URLConnection openConnection(URL u) throws IOException {
                    url(u);
                    return new URL(platform, u.toExternalForm()).openConnection();
                }

                @Override
                protected URLConnection openConnection(URL u, Proxy p) throws IOException {
                    url(u);
                    return new URL(platform, u.toExternalForm()).openConnection(p);
                }

                @Override
                protected int getDefaultPort() {
                    return platform.getDefaultPort();
                }
            };
        });
    }
}
