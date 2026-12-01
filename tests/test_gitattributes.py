"""Line endings: .gitattributes checks out every text file with LF on every platform (Git for Windows defaults to
core.autocrlf=true, which turned the shell scripts and hooks into CRLF files that sh cannot run, and changed the bytes
of tracked files that are hashed or compared). Fails on any platform when a file is not covered, not only on Windows."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(),
                                reason="needs a git checkout")


def _git(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
                          input=stdin).stdout


def _tracked() -> list[str]:
    return [p for p in _git("ls-files", "-z").split("\0") if p and (ROOT / p).is_file()]


def _is_script(path: str) -> bool:
    if path.endswith(".sh") or path.startswith(".githooks/"):
        return True
    with (ROOT / path).open("rb") as f:
        return f.read(2) == b"#!"


def test_every_tracked_text_file_is_checked_out_with_lf():
    """Each tracked file is either eol=lf or kept byte for byte (-text): a new kind of file is covered by `*`."""
    attrs: dict[str, dict[str, str]] = {}
    # the paths on stdin: as arguments they pass Windows' command line limit
    tracked = _tracked()
    out = _git("check-attr", "-z", "--stdin", "text", "eol", stdin="\0".join(tracked)).split("\0")
    for path, attr, value in zip(out[0::3], out[1::3], out[2::3], strict=False):
        attrs.setdefault(path, {})[attr] = value
    assert len(attrs) == len(tracked)
    wrong = [p for p, a in attrs.items() if not (a.get("eol") == "lf" or a.get("text") == "unset")]
    assert not wrong, (f"not checked out with LF (cover them in .gitattributes, or mark them -text to keep their "
                       f"bytes): {wrong[:20]}")


def test_shell_scripts_and_hooks_have_lf_in_the_working_tree():
    scripts = [p for p in _tracked() if _is_script(p)]
    assert scripts
    crlf = [p for p in scripts if b"\r\n" in (ROOT / p).read_bytes()]
    assert not crlf, (f"CRLF in {crlf}: sh cannot run them; check them out again under .gitattributes "
                      "(git rm --cached -r . && git reset --hard)")
