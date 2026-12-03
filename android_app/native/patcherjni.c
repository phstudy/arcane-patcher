/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Copyright (C) the arcane-patcher contributors
 */
/* Runs the patcher's Python in the app's build process (BuildService, its own process: an interpreter is started once
 * per process), with libpython loaded into it rather than a separate interpreter program. The process's stdout and
 * stderr go to the build's log file, which the window shows. */
#include <Python.h>
#include <fcntl.h>
#include <jni.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <unistd.h>

static char *utf(JNIEnv *env, jstring s) {
    const char *c = (*env)->GetStringUTFChars(env, s, NULL);
    char *copy = strdup(c);
    (*env)->ReleaseStringUTFChars(env, s, c);
    return copy;
}

/* argv: the interpreter's command line ("python", "-m", "arcane_patcher", ...); environ: "NAME=value" entries set
 * first; log: the file stdout and stderr are written to. Returns the interpreter's exit status. */
JNIEXPORT jint JNICALL Java_arcane_patcher_Native_run(JNIEnv *env, jclass cls, jobjectArray argv, jobjectArray environ,
                                                      jstring log) {
    (void)cls;
    char *log_path = utf(env, log);
    int fd = open(log_path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    free(log_path);
    if (fd < 0) return 126;
    dup2(fd, 1);
    dup2(fd, 2);
    close(fd);
    jsize n_env = (*env)->GetArrayLength(env, environ);
    for (jsize i = 0; i < n_env; i++) {
        char *kv = utf(env, (*env)->GetObjectArrayElement(env, environ, i));
        char *eq = strchr(kv, '=');
        if (eq) {
            *eq = 0;
            setenv(kv, eq + 1, 1);
        }
        free(kv);
    }
    jsize argc = (*env)->GetArrayLength(env, argv);
    char **args = calloc((size_t)argc + 1, sizeof *args);
    for (jsize i = 0; i < argc; i++) args[i] = utf(env, (*env)->GetObjectArrayElement(env, argv, i));
    int status = Py_BytesMain(argc, args);
    fflush(stdout);
    fflush(stderr);
    return status;
}

/* The process's peak resident memory in KiB (getrusage ru_maxrss), for the build's record. */
JNIEXPORT jlong JNICALL Java_arcane_patcher_Native_maxRssKb(JNIEnv *env, jclass cls) {
    (void)env;
    (void)cls;
    struct rusage r;
    return getrusage(RUSAGE_SELF, &r) == 0 ? (jlong)r.ru_maxrss : -1;
}
