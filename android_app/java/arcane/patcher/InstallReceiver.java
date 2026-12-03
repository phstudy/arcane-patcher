// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) the arcane-patcher contributors
package arcane.patcher;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;

/** The system installer's answer for a build (MainActivity.install): asks the player to confirm, then records it. */
public final class InstallReceiver extends BroadcastReceiver {
    static final String EXTRA_KEY = "key";

    @Override
    public void onReceive(Context context, Intent intent) {
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        String key = intent.getStringExtra(EXTRA_KEY);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm != null) {
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                context.startActivity(confirm);
            }
            return;
        }
        String message = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
        if (status == PackageInstaller.STATUS_SUCCESS) Files.apk(context, key).delete(); // the system has its copy
        Files.write(Files.install(context, key), (status == PackageInstaller.STATUS_SUCCESS ? "installed" :
            "failed " + status + " " + message) + "\n");
    }
}
