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

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.util.Log;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

/**
 * Created at every start of the app's process, before the other providers (the highest android:initOrder, which the
 * patcher checks: the SDKs' own init providers come after it) and before Application.onCreate: routes every http /
 * https URL connection of the process through NetGuard, and tells EmailVerification the game server's address (the
 * asset arcane_net/server, written by the patcher). It serves no data.
 */
public final class NetGuardProvider extends ContentProvider {
    @Override
    public boolean onCreate() {
        try (BufferedReader r = new BufferedReader(new InputStreamReader(
                getContext().getAssets().open(EmailVerification.SERVER_ASSET), StandardCharsets.UTF_8))) {
            EmailVerification.setServer(r.readLine());  // Settings > EMAIL goes to the game server
        } catch (IOException e) {
            Log.e(NetGuard.TAG, "asset " + EmailVerification.SERVER_ASSET + " missing: Settings > EMAIL cannot reach "
                    + "the server", e);
        }
        try {
            NetGuard.installUrlHandlers();
        } catch (IOException | Error e) {  // Error: a factory was set already
            Log.e(NetGuard.TAG, "URL connections not guarded", e);
        }
        return true;
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override
    public String getType(Uri uri) {
        return null;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        return 0;
    }
}
