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

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.logging.Level;
import java.util.logging.Logger;

/**
 * Settings > EMAIL on the game server (the patch file's "third_party" rules, rulesgen.py; arcane-server is the email
 * verification service). The publisher SDK's own service is gone, so:
 * - its requests (the SDK request method for URLs with /gevs/v1/: the PIN check and the verification status) go to
 *   the game server instead, same path and query (send);
 * - its PIN request, which the SDK hands to its marketing module as an event ({"email", "event":
 *   "gevs_email_request_pin"}) and which reached no service, is posted to the game server's
 *   /gevs/v1/verifications/request/{app}/{player}/email?address= (emailEvent). The app and player ids are those of
 *   the SDK's own requests: the game always asks for the status (Settings, the EMAIL popup) before a PIN can be
 *   requested.
 * The game server's address is the asset arcane_net/server (the variant's loopback: the offline server, the
 * multiplayer proxy), set by NetGuardProvider. Plain Java (no Android classes), so it is tested on a desktop JVM.
 */
public final class EmailVerification {
    static final String SERVER_ASSET = "arcane_net/server";
    static final String PREFIX = "/gevs/v1/";
    static final String PIN_EVENT = "gevs_email_request_pin";
    static final int TIMEOUT_MS = 20000;
    private static final Logger LOG = Logger.getLogger("ArcaneEmail");

    private static volatile String server;  // http(s)://host[:port], no trailing slash
    private static volatile String ids;  // "{app}/{player}" of the SDK's last status / verify request

    private EmailVerification() {}

    /** The game server's base URL (the asset's first line). */
    public static void setServer(String base) {
        String b = base == null ? "" : base.trim();
        while (b.endsWith("/")) b = b.substring(0, b.length() - 1);
        server = b.isEmpty() ? null : b;
    }

    /** The game server URL for a service URL with /gevs/v1/ (keeps its path and query), else null. Notes the app and
     * player ids of a status / verify request. */
    static String target(String url) {
        int i = url == null ? -1 : url.indexOf(PREFIX);
        String base = server;
        if (i < 0 || base == null) return null;
        String rest = url.substring(i);
        String[] parts = rest.split("[/?]");  // "", gevs, v1, verifications, status|verify, app, player, ...
        if (parts.length >= 7 && parts[3].equals("verifications")
                && (parts[4].equals("status") || parts[4].equals("verify"))) {
            ids = parts[5] + "/" + parts[6];
        }
        return base + rest;
    }

    /** The SDK's request method for a /gevs/v1/ URL: {Integer HTTP code (-1: no answer), byte[] body or null}. */
    public static Object[] send(String method, URL url, Map<String, String> headers, String body) {
        String to = target(url == null ? null : url.toString());
        if (to == null) return new Object[] {-1, null};
        return http(method, to, headers, body);
    }

    /** The SDK's email event: a PIN request goes to the game server (in the background). */
    public static void emailEvent(Map<String, ?> data) {
        Object email = data == null ? null : data.get("email");
        Object event = data == null ? null : data.get("event");
        if (!PIN_EVENT.equals(String.valueOf(event)) || email == null) return;
        final String url = requestUrl(String.valueOf(email));
        if (url == null) {
            LOG.warning("email PIN not requested: no game server or no status asked yet");
            return;
        }
        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                Object[] r = http("POST", url, null, "");
                LOG.info("email PIN request: HTTP " + r[0]);
            }
        }, "arcane-email");
        t.setDaemon(true);
        t.start();
    }

    static String requestUrl(String email) {
        String base = server, who = ids;
        if (base == null || who == null) return null;
        try {
            return base + PREFIX + "verifications/request/" + who + "/email?address=" + URLEncoder.encode(email, "UTF-8");
        } catch (IOException e) {
            return null;
        }
    }

    static Object[] http(String method, String to, Map<String, String> headers, String body) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(to).openConnection();
            c.setConnectTimeout(TIMEOUT_MS);
            c.setReadTimeout(TIMEOUT_MS);
            c.setRequestMethod(method == null ? "GET" : method);
            if (headers != null) for (Map.Entry<String, String> h : headers.entrySet()) {
                if (h.getKey() != null && h.getValue() != null) c.setRequestProperty(h.getKey(), h.getValue());
            }
            if (body != null && !"GET".equals(c.getRequestMethod())) {
                byte[] b = body.getBytes(StandardCharsets.UTF_8);
                c.setDoOutput(true);
                try (OutputStream o = c.getOutputStream()) {
                    o.write(b);
                }
            }
            int code = c.getResponseCode();
            InputStream in = code >= 400 ? c.getErrorStream() : c.getInputStream();
            return new Object[] {code, in == null ? new byte[0] : readAll(in)};
        } catch (IOException | RuntimeException e) {
            LOG.log(Level.INFO, "email service request failed: " + e);
            return new Object[] {-1, null};
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private static byte[] readAll(InputStream in) throws IOException {
        try (InputStream i = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            for (int n; (n = i.read(buf)) > 0; ) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    /** Desktop test: args = server, then commands: "target URL", "send METHOD URL BODY", "pin EMAIL"; prints results. */
    public static void main(String[] args) throws Exception {
        setServer(args[0]);
        for (int i = 1; i < args.length; i++) {
            switch (args[i]) {
                case "target":
                    System.out.println(target(args[++i]));
                    break;
                case "send": {
                    Map<String, String> h = new java.util.HashMap<>();
                    h.put("Content-Type", "application/json");
                    Object[] r = send(args[++i], new URL(args[++i]), h, args[++i]);
                    System.out.println(r[0] + " " + (r[1] == null ? "null" : new String((byte[]) r[1], StandardCharsets.UTF_8)));
                    break;
                }
                case "pin": {
                    String url = requestUrl(args[++i]);
                    System.out.println(url == null ? "none" : url);
                    if (url != null) System.out.println(http("POST", url, null, "")[0]);
                    break;
                }
                default:
                    throw new IllegalArgumentException(args[i]);
            }
        }
    }
}
