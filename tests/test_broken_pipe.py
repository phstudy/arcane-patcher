"""A reader that stops early (`| head`, `| grep -q`, quitting less) ends the program quietly: status 1, no traceback,
on every platform (cli.main, as Python's note on SIGPIPE recommends; Windows reports such a write as EINVAL). The
workflows never pipe into such a reader (test_workflows)."""

from __future__ import annotations

import subprocess
import sys

WRITER = """
import sys
from arcane_patcher import cli
def lots(argv=None):
    for _ in range(200000):
        print("a line of output that the reader stops reading")
    return 0
cli._main = lots
sys.exit(cli.main(["notices"]))
"""


def test_a_reader_that_stops_early_ends_the_program_quietly():
    p = subprocess.Popen([sys.executable, "-c", WRITER], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdout.read(64)  # the reader takes a little, then goes away
    p.stdout.close()
    text = p.stderr.read().decode("utf-8", "replace")  # (not communicate(): it would read the closed stdout too)
    p.stderr.close()
    assert p.wait(timeout=60) == 1, text  # the same status on every platform (Windows reports EINVAL, not EPIPE)
    assert "Traceback" not in text and "BrokenPipeError" not in text, text


def test_both_entry_points_go_through_main():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert "from arcane_patcher.cli import main" in (root / "src/arcane_patcher/__main__.py").read_text(encoding="utf-8")
    assert "from arcane_patcher.cli import main" in (root / "packaging/entry.py").read_text(encoding="utf-8")


def test_windows_einval_on_stdout_counts_as_a_closed_reader(monkeypatch):
    """On Windows a write after the reader's close fails with EINVAL (CPython issue 79935); only there, and only for
    stdout, it becomes BrokenPipeError. Elsewhere EINVAL is a real error and passes through."""
    import errno

    import pytest

    from arcane_patcher import cli

    class Refusing:
        def write(self, text):
            raise OSError(errno.EINVAL, "Invalid argument")

        def flush(self):
            raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(cli.os, "name", "nt")
    for call in (lambda s: s.write("x"), lambda s: s.flush()):
        with pytest.raises(BrokenPipeError):
            call(cli._Stdout(Refusing()))
    monkeypatch.setattr(cli.os, "name", "posix")
    with pytest.raises(OSError) as e:
        cli._Stdout(Refusing()).write("x")
    assert not isinstance(e.value, BrokenPipeError)

