"""Changed game screens, made from the player's own content set while building.

A screen is an asset bundle of the set. The ones this project changes (a CLAIM ALL button in the inbox, a search field in
the characters page's filter window) are never shipped: the patch file holds only how to make each from the player's own
file (rules "screens", written by tools/build_screens.py), and the build puts the result into the APK in the original's
place (ContentSet.replace). Every new object is inactive in the bundle: the game library's patch of the same option shows it.

A recipe, per bundle:

  sources   the bundles it is made from, each with the sha256 of its content: the bundle itself, then others of the set
            it copies a part from
  parts     the new content in order: [start, length] copies that range of the sources' contents (one after the other),
            a hex string is the project's own bytes
  sha256    of the new content: the build stops when the result is anything else

The content is what the bundle's compressed blocks hold. The result is written uncompressed, so it depends on no
compressor's version (standard builds are the same bytes for everyone).
"""

from __future__ import annotations

import hashlib
import lzma
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass, replace

from arcane_patcher.patch import PatchError

_NONE, _LZMA, _LZ4, _LZ4HC = range(4)
_COMPRESSION = 0x3F  # of an archive's or a block's flags: the rest is layout
_INFO_AT_END, _PADDED = 0x80, 0x200


@dataclass(frozen=True)
class Bundle:
    """An asset bundle opened up: what its header says, its one file, and that file's bytes."""

    versions: bytes  # the format's number and the two engine versions, as the header has them
    flags: int
    hash: bytes  # the 16 bytes before the block list
    block_flags: int
    file_flags: int
    file_name: bytes
    content: bytes


def lz4_block(raw: bytes, size: int) -> bytes:
    """An LZ4 block decompressed (the block list of a bundle: a few dozen bytes, so no LZ4 library is needed)."""
    out, pos = bytearray(), 0

    def length(n: int) -> int:
        nonlocal pos
        if n == 15:
            while True:
                pos += 1
                n += raw[pos - 1]
                if raw[pos - 1] != 255:
                    break
        return n

    while pos < len(raw):
        token = raw[pos]
        pos += 1
        n = length(token >> 4)
        out += raw[pos:pos + n]
        pos += n
        if pos >= len(raw):  # the last sequence has no match
            break
        back = int.from_bytes(raw[pos:pos + 2], "little")
        pos += 2
        if not 0 < back <= len(out):
            raise ValueError("damaged LZ4 block")
        for _ in range(length(token & 15) + 4):
            out.append(out[-back])
    if len(out) != size:
        raise ValueError("damaged LZ4 block")
    return bytes(out)


def _decompress(kind: int, raw: bytes, size: int) -> bytes:
    if kind == _NONE:
        return raw
    if kind in (_LZ4, _LZ4HC):
        return lz4_block(raw, size)
    if kind == _LZMA:
        props = raw[0]
        filters = [{"id": lzma.FILTER_LZMA1, "dict_size": struct.unpack_from("<I", raw, 1)[0], "lc": props % 9,
                    "lp": props // 9 % 5, "pb": props // 45}]
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=filters).decompress(raw[5:], max_length=size)
    raise ValueError(f"unknown compression {kind}")


def unpack(data: bytes, name: str) -> Bundle:
    try:
        return _unpack(data)
    except (ValueError, IndexError, struct.error, lzma.LZMAError, EOFError) as e:
        raise PatchError(f"bundle {name}: not one this patcher can open ({e})") from None


def _unpack(data: bytes) -> Bundle:
    if not data.startswith(b"UnityFS\0"):
        raise ValueError("not an asset bundle")
    pos = data.index(b"\0", data.index(b"\0", 12) + 1) + 1
    versions = data[8:pos]
    if int.from_bytes(versions[:4], "big") < 7:
        raise ValueError("an older format")
    _, packed, size, flags = struct.unpack_from(">qIII", data, pos)
    pos = _aligned(pos + 20)
    if flags & _INFO_AT_END:
        info = data[len(data) - packed:]
    else:
        info = data[pos:pos + packed]
        pos += packed
    info = _decompress(flags & _COMPRESSION, info, size)
    if flags & _PADDED:
        pos = _aligned(pos)
    (blocks,) = struct.unpack_from(">i", info, 16)
    at, content, block_flags = 20, b"", 0
    for _ in range(blocks):
        size, packed, block_flags = struct.unpack_from(">IIH", info, at)
        content += _decompress(block_flags & _COMPRESSION, data[pos:pos + packed], size)
        pos, at = pos + packed, at + 10
    files, start, size, file_flags = struct.unpack_from(">iqqI", info, at)
    if files != 1 or start != 0 or size != len(content):
        raise ValueError(f"{files} files in it, expected one")
    name = info[at + 24:info.index(b"\0", at + 24)]
    return Bundle(versions, flags, info[:16], block_flags, file_flags, name, content)


def _aligned(pos: int) -> int:
    return (pos + 15) & ~15


def pack(b: Bundle) -> bytes:
    """The bundle's bytes, uncompressed, its block list in front."""
    size = len(b.content)
    info = (b.hash + struct.pack(">iIIH", 1, size, size, b.block_flags & ~_COMPRESSION)
            + struct.pack(">iqqI", 1, 0, size, b.file_flags) + b.file_name + b"\0")
    flags = b.flags & ~(_COMPRESSION | _INFO_AT_END)
    head = b"UnityFS\0" + b.versions
    start = _aligned(len(head) + 20)
    data_at = start + len(info)
    if flags & _PADDED:
        data_at = _aligned(data_at)
    out = head + struct.pack(">qIII", data_at + size, len(info), len(info), flags)
    return out.ljust(start, b"\0") + info + b"\0" * (data_at - start - len(info)) + b.content


def make(name: str, recipe: dict, read: Callable[[str], bytes]) -> bytes:
    """The changed bundle `name` from the player's own files (`read`: a bundle of the content set by name)."""
    sources = []
    for source in recipe["sources"]:
        b = unpack(read(source["bundle"]), source["bundle"])
        if hashlib.sha256(b.content).hexdigest() != source["sha256"]:
            raise PatchError(f"bundle {source['bundle']} is not this release's: the changed screen {name} cannot be "
                             "made from it")
        sources.append(b)
    contents = b"".join(b.content for b in sources)
    content = b"".join(bytes.fromhex(p) if isinstance(p, str) else contents[p[0]:p[0] + p[1]] for p in recipe["parts"])
    if hashlib.sha256(content).hexdigest() != recipe["sha256"]:
        raise PatchError(f"the changed screen {name} did not come out as expected: get the current patch file")
    return pack(replace(sources[0], content=content))


def row(name: str, bundle: bytes) -> dict:
    """The bundle's row in a bundle list."""
    return {"bundleName": name, "crc": zlib.crc32(unpack(bundle, name).content), "downloadSizeByte": len(bundle)}
