"""Tests decide whether Java is available with tests/jdk.py, never with shutil.which (fooled by macOS's stubs)."""

from __future__ import annotations

import re
from pathlib import Path

BARE = re.compile(r"""which\(\s*["'](javac?|keytool)["']""")


def test_java_checks_go_through_jdk_py():
    here = Path(__file__).parent
    bad = [f"{p.name}:{n}" for p in sorted(here.glob("*.py")) if p.name not in ("jdk.py", Path(__file__).name)
           for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
           if BARE.search(line) and "has_java()" not in line]
    assert not bad, ("use has_jdk() / has_java() from tests/jdk.py instead of shutil.which('javac'/'java'): "
                     f"macOS's /usr/bin stubs exist without a JDK: {bad}")
