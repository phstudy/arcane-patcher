"""Precompile a tree of Python files for the phone: python precompile.py STAGE DEVICE_ROOT DIR...

Each .py under the DIRs gets its unchecked-hash .pyc (valid whatever the extracted files' times) holding the path the
phone sees, DEVICE_ROOT/<path under STAGE>, joined with / whatever the build platform (compileall's stripdir /
prependdir join with the platform's separator). Only the standard library: offline.compile_tree runs this file with
the runtime's CPython when the patcher runs on another version.
"""

from __future__ import annotations

import py_compile
import sys
from pathlib import Path


def tree_files(root: Path, pattern: str = "*") -> list[Path]:
    """The files under `root`, ordered by their path's characters (as on Linux and macOS: Windows orders paths
    without regard to case), so what is built from them is the same on every platform."""
    return sorted((f for f in root.rglob(pattern) if f.is_file()), key=lambda f: f.relative_to(root).as_posix())


def precompile(stage: Path, device_root: str, dirs: list[Path]) -> None:
    for d in dirs:
        for src in tree_files(d, "*.py"):
            py_compile.compile(str(src), dfile=f"{device_root}/{src.relative_to(stage).as_posix()}", doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)


if __name__ == "__main__":
    precompile(Path(sys.argv[1]), sys.argv[2], [Path(a) for a in sys.argv[3:]])
