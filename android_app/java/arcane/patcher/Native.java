// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) the arcane-patcher contributors
package arcane.patcher;

/** The patcher's Python, run in this process (native/patcherjni.c): once per process. */
final class Native {
    static {
        System.loadLibrary("python3.14");
        System.loadLibrary("arcanepatcher");
    }

    private Native() {}

    /** Runs the interpreter with `argv` after setting `environ` ("NAME=value"); stdout and stderr go to `log`. */
    static native int run(String[] argv, String[] environ, String log);

    /** The process's peak resident memory in KiB. */
    static native long maxRssKb();
}
