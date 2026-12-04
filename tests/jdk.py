"""Whether the tests can run Java. shutil.which is not enough: macOS ships /usr/bin/javac and /usr/bin/java stubs that
exist without a JDK and fail when run ("Unable to locate a Java Runtime"), so a which() check ran the Java tests
and they errored instead of skipping (2026-12-04). tests/test_jdk_checks.py keeps every test on these."""

from __future__ import annotations

import functools
import subprocess


@functools.cache
def _runs(tool: str) -> bool:
    try:
        return subprocess.run([tool, "-version"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def has_java() -> bool:
    return _runs("java")


def has_jdk() -> bool:
    return _runs("javac") and _runs("java")
