"""A reader that stops early (`| head`, `| grep -q`, quitting less) ends the program quietly: status 1, no traceback
(cli.main, as Python's note on SIGPIPE recommends). The workflows never pipe into such a reader (test_workflows)."""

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
    _, err = p.communicate(timeout=60)
    text = err.decode("utf-8", "replace")
    assert p.returncode == 1, text
    assert "Traceback" not in text and "BrokenPipeError" not in text, text


def test_both_entry_points_go_through_main():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert "from arcane_patcher.cli import main" in (root / "src/arcane_patcher/__main__.py").read_text(encoding="utf-8")
    assert "from arcane_patcher.cli import main" in (root / "packaging/entry.py").read_text(encoding="utf-8")
