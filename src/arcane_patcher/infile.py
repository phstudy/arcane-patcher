"""The player's input files (the game APK, the content zip), opened for reading.

A path /proc/self/fd/N is read through that open file descriptor itself and never opened again by the path: the
Android app hands the patcher the file the system's file picker opened, and the provider of shared storage refuses to
open it again by /proc/self/fd/N (EACCES, measured on the device), so without this the app had to copy both inputs
first (about 1.9 GB). Each reader gets its own position (os.pread), so several read the file at once as separate
open() calls do. Every other path is opened as it always was.
"""

from __future__ import annotations

import contextlib
import errno
import io
import os
import re
import stat
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

FD_PATH = re.compile(r"/proc/self/fd/(\d+)")


def fd_of(path: str | os.PathLike) -> int | None:
    """The file descriptor a /proc/self/fd/N path names, else None."""
    m = FD_PATH.fullmatch(os.fspath(path))
    return int(m.group(1)) if m else None


class _PreadFile(io.RawIOBase):
    """A file descriptor read with its own position (os.pread): the descriptor's offset is never used or moved, and
    closing this leaves the descriptor open (its owner closes it)."""

    def __init__(self, fd: int):
        super().__init__()
        self.fd, self.pos = fd, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        data = os.pread(self.fd, len(b), self.pos)
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: os.fstat(self.fd).st_size}[whence]
        if base + offset < 0:
            raise OSError(errno.EINVAL, "Invalid argument")  # as a file's seek (zipfile counts on it)
        self.pos = base + offset
        return self.pos

    def tell(self) -> int:
        return self.pos


def open_input(path: str | os.PathLike) -> BinaryIO:
    """`path` opened for reading (binary, buffered)."""
    fd = fd_of(path)
    if fd is None:
        return open(path, "rb")
    return io.BufferedReader(_PreadFile(fd), 1 << 16)


@contextlib.contextmanager
def zip_input(path: str | os.PathLike) -> Iterator[zipfile.ZipFile]:
    """The zip file at `path` (zipfile.BadZipFile when it is not one)."""
    with open_input(path) as f, zipfile.ZipFile(f) as z:
        yield z


def is_file(path: str | os.PathLike) -> bool:
    fd = fd_of(path)
    if fd is None:
        return Path(path).is_file()
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        return False


def size(path: str | os.PathLike) -> int:
    fd = fd_of(path)
    return Path(path).stat().st_size if fd is None else os.fstat(fd).st_size
