"""Precompile a tree of Python files for the phone: python precompile.py STAGE DEVICE_ROOT DIR...

Each .py under the DIRs gets its unchecked-hash .pyc (valid whatever the extracted files' times) holding the path the
phone sees, DEVICE_ROOT/<path under STAGE>, joined with / whatever the build platform (compileall's stripdir /
prependdir join with the platform's separator). Only the standard library: offline.compile_tree runs this file with
the runtime's CPython when the patcher runs on another version.

The bytes do not depend on the compiling process: marshal writes a back-reference for an object only when something
else holds it (its reference count) or when it is an interned string, so a string constant that the process had
already interned (a module it imported has the same string: the patcher imports typing, truststore imports ctypes
on macOS, Windows loads ntpath) came out as a reference and elsewhere as a copy. Every string constant is interned
before writing (pyc_bytes), so each is written the same way in every process, on every platform.
"""

from __future__ import annotations

import importlib.util
import marshal
import sys
from pathlib import Path


def tree_files(root: Path, pattern: str = "*") -> list[Path]:
    """The files under `root`, ordered by their path's characters (as on Linux and macOS: Windows orders paths
    without regard to case), so what is built from them is the same on every platform."""
    return sorted((f for f in root.rglob(pattern) if f.is_file()), key=lambda f: f.relative_to(root).as_posix())


def _interned(value):
    """`value` with every string in it interned: a code object's constants (and nested code objects, tuples and
    frozensets)."""
    kind = type(value)
    if kind is str:
        return sys.intern(value)
    if kind is tuple:
        return tuple(_interned(v) for v in value)
    if kind is frozenset:
        return frozenset(_interned(v) for v in value)
    if hasattr(value, "co_consts"):
        return value.replace(co_consts=_interned(value.co_consts))
    return value


def pyc_bytes(source: bytes, dfile: str) -> bytes:
    """The unchecked-hash .pyc of `source` (as py_compile with PycInvalidationMode.UNCHECKED_HASH), the same bytes in
    every process."""
    code = _interned(compile(source, dfile, "exec", dont_inherit=True))
    flags = 0b01  # hash-based, the source not checked
    return importlib.util.MAGIC_NUMBER + flags.to_bytes(4, "little") + importlib.util.source_hash(source) + \
        marshal.dumps(code)


def precompile(stage: Path, device_root: str, dirs: list[Path]) -> None:
    for d in dirs:
        for src in tree_files(d, "*.py"):
            out = Path(importlib.util.cache_from_source(str(src)))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(pyc_bytes(src.read_bytes(), f"{device_root}/{src.relative_to(stage).as_posix()}"))


if __name__ == "__main__":
    precompile(Path(sys.argv[1]), sys.argv[2], [Path(a) for a in sys.argv[3:]])
