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

import android.content.Context;
import android.content.res.AssetFileDescriptor;
import android.content.res.AssetManager;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;

/**
 * The content set the APK carries (the patcher's --content: game data, ~1.7 GB; the player's own copy of the game's
 * files, never handed out by a server). Nothing is imported or copied out on the phone:
 *
 *   assets/BUNDLES<bundle>         every bundle of the set, stored: the game loads them straight from the APK as the
 *                                  bundles shipped with the app, listed by BUNDLES + "included_manifest" (the set's
 *                                  own manifest), so it neither downloads nor caches any
 *   assets/SET_ROOT content/<client>/...   the bundle list, gamedata and localization (OfflineServer hands the APK to
 *                                  the server, which reads them; LocalCdn serves them to the multiplayer game)
 *   assets/CONTENT_ASSET           the release: client, and the sha256 of its bundle list, gamedata and localization
 */
public final class AppContent {
    public static final String CONTENT_ASSET = "arcane_content/content.json";
    public static final String SET_ROOT = "arcane_content/";
    public static final String BUNDLES = "bundles/";
    /** Left by builds that imported the content set on the phone (external files dir): removed by prepare(). */
    static final String LEGACY_IMPORT = "arcane_data";
    /** The game's bundle cache (Unity's), in the external files dir: unused now that it loads every bundle from the APK. */
    static final String GAME_BUNDLE_CACHE = "UnityCache";
    static final String CACHE_CLEARED = "game_bundle_cache_cleared";

    private AppContent() {}

    private static JSONObject info(Context ctx) {
        try {
            return new JSONObject(Files.readAll(ctx.getAssets().open(CONTENT_ASSET)));
        } catch (IOException | JSONException e) {
            throw new IllegalStateException("missing or unreadable asset " + CONTENT_ASSET, e);
        }
    }

    /** The client release the APK carries (the server's ARCANE_CLIENT). */
    public static String client(Context ctx) {
        return info(ctx).optString("client");
    }

    /** sha256 of the release's bundle list (a server's GET /web/release "metadata_sha256" must be the same). */
    public static String metadataSha256(Context ctx) {
        return info(ctx).optString("metadata_sha256");
    }

    /** Language -> sha256 of the release's localization files (LocalCdn serves those, English otherwise). */
    public static Map<String, String> localizationSha256(Context ctx) {
        Map<String, String> out = new HashMap<>();
        JSONObject loc = info(ctx).optJSONObject("localization_sha256");
        if (loc != null) {
            for (Iterator<String> it = loc.keys(); it.hasNext(); ) {
                String k = it.next();
                out.put(k, loc.optString(k));
            }
        }
        return out;
    }

    /** The set's files other than its bundles: SET_ROOT content/<client>/... */
    public static Source set(Context ctx) {
        return assets(ctx.getAssets(), SET_ROOT + "content/" + client(ctx) + "/");
    }

    /** The set's bundles by name. */
    public static Source bundles(Context ctx) {
        return assets(ctx.getAssets(), BUNDLES);
    }

    /** APK assets under the prefix: a stored one as a stream over the APK, a compressed one read whole. */
    static Source assets(AssetManager am, String prefix) {
        return rel -> {
            String path = prefix + rel;
            try {
                AssetFileDescriptor fd = am.openFd(path);
                return new Source.Opened(fd.createInputStream(), fd.getLength());
            } catch (FileNotFoundException compressedOrMissing) {
                try {
                    byte[] data = Files.readBytes(am.open(path));
                    return new Source.Opened(new ByteArrayInputStream(data), data.length);
                } catch (FileNotFoundException missing) {
                    return null;
                }
            }
        };
    }

    /**
     * At every start, before the game runs: what builds that imported the content set or downloaded the bundles left
     * on the phone (an update from such a build) is removed, which frees up to 3 GB: the imported copy, and once the
     * game's bundle cache.
     */
    public static void prepare(Context ctx) throws IOException {
        File ext = ctx.getExternalFilesDir(null);
        for (File base : new File[] {ext, ctx.getFilesDir()}) {
            if (base == null) continue;
            Files.deleteTree(new File(base, LEGACY_IMPORT));
            Files.deleteTree(new File(base, LEGACY_IMPORT + ".tmp"));
        }
        File cleared = new File(ctx.getFilesDir(), CACHE_CLEARED);
        if (!cleared.exists()) {
            if (ext != null) Files.deleteTree(new File(ext, GAME_BUNDLE_CACHE));
            Files.deleteTree(new File(ctx.getFilesDir(), GAME_BUNDLE_CACHE));
            if (!cleared.createNewFile()) throw new IOException("cannot write " + cleared);
        }
    }
}
