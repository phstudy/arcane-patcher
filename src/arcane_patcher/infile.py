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
import zlib
from collections.abc import Callable, Iterator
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


class DamagedInputError(SystemExit):
    """A file of a player's input (the game APK, the content zip, a patch file or server release) reads back other
    than its zip says (a CRC that does not match, compressed data cut short or broken): reported as a clear message,
    as patch.PatchError is, naming the file and the member, instead of a traceback."""


# what reading a member raises when its bytes are damaged (zipfile: CRC, header magic, cut short; zlib: broken
# deflate data)
DAMAGE = (zipfile.BadZipFile, zlib.error, EOFError)


def display_name(path: str | os.PathLike) -> str:
    """`path` as the player knows it: a /proc/self/fd/N path (the Android app's picked file) by the name of the file
    it is open on when the system tells it, else the path itself."""
    fd = fd_of(path)
    if fd is not None:
        with contextlib.suppress(OSError):
            target = os.readlink(os.fspath(path))
            if target.startswith("/"):
                return Path(target).name
    return os.fspath(path)


def damaged(label: str, member: str, err: BaseException) -> DamagedInputError:
    return DamagedInputError(
        f"{label} is damaged: {member} does not read back as the zip records it ({err}). It was most likely damaged "
        f"while it was downloaded or copied: get it again (compare its size or checksum with the original's if one "
        f"is published) and choose the new file.")


class _Member(io.RawIOBase):
    """A member of an InputZip being read: its reads raise DamagedInputError instead of zipfile / zlib errors."""

    def __init__(self, f: BinaryIO, fail: Callable[[BaseException], DamagedInputError]):
        super().__init__()
        self._f, self._fail = f, fail

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return self._f.seekable()

    def readinto(self, b) -> int:
        try:
            data = self._f.read(len(b))
        except DAMAGE as e:
            raise self._fail(e) from None
        b[:len(data)] = data
        return len(data)

    def read(self, size: int = -1) -> bytes:
        try:
            return self._f.read(size)
        except DAMAGE as e:
            raise self._fail(e) from None

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        try:
            return self._f.seek(offset, whence)
        except DAMAGE as e:  # a seek in a compressed member reads up to the target
            raise self._fail(e) from None

    def tell(self) -> int:
        return self._f.tell()

    def close(self) -> None:
        self._f.close()
        super().close()


class InputZip(zipfile.ZipFile):
    """A zip the player gave (or one inside it, e.g. an APK bundle's base.apk), read so that a damaged member is a
    DamagedInputError naming `label` and the member, whichever way it is read (read, open, a zip inside it). Every
    zip read from a player's input goes through this (tests/test_damaged_input.py checks the modules that read
    them)."""

    def __init__(self, file, label: str):
        super().__init__(file)
        self.label = label

    def open(self, name, mode="r", pwd=None, *, force_zip64=False):
        if mode != "r":
            return super().open(name, mode, pwd, force_zip64=force_zip64)
        member = name.filename if isinstance(name, zipfile.ZipInfo) else name

        def fail(e: BaseException) -> DamagedInputError:
            return damaged(self.label, member, e)

        try:
            f = super().open(name, mode, pwd)
        except DAMAGE as e:
            raise fail(e) from None
        return _Member(f, fail)

    def member_zip(self, name: str) -> InputZip:
        """The zip stored as member `name` (an APK bundle's split), read the same way."""
        return InputZip(self.open(name), f"{name} in {self.label}")

    def verify(self, name: str | zipfile.ZipInfo) -> None:
        """Read member `name` through, checking its CRC (DamagedInputError when it does not match)."""
        with self.open(name) as f:
            while f.read(1 << 20):
                pass


@contextlib.contextmanager
def zip_input(path: str | os.PathLike, label: str | None = None) -> Iterator[InputZip]:
    """The zip file at `path` (zipfile.BadZipFile when it is not one), its members read as InputZip reads them;
    `label`: how a message names it (display_name(path) by default)."""
    with open_input(path) as f, InputZip(f, label or display_name(path)) as z:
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
