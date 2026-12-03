"""Zip alignment and APK signing in pure Python: no Android SDK, JDK, zipalign or apksigner needed.

- zipalign: same layout as `zipalign -f -p 4`.
- sign_apk: APK Signature Scheme v2, plus a v1 (JAR) signature when the APK still runs on Android below 7.0
  (min_sdk < 24). Output passes `apksigner verify --min-sdk-version <min_sdk>`.
- load_keystore: PKCS12 (keytool's default, Android Studio's debug keystore) and JKS keystores.
- create_keystore: a new PKCS12 keystore with an RSA-2048 self-signed key, for users who have none.

Signing is deterministic: the same APK and key give the same bytes (RSA PKCS#1 v1.5, RFC 6979 ECDSA, fixed entry
times for the files it adds).

ZipWriter writes the zips a build makes (the APK, the offline payload): entries copied raw (their compressed bytes
unchanged) or added with a fixed time, compressed with `deflate_raw`, never with the platform's zlib, so the same
inputs give the same bytes on every platform.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import deflate
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID


class ApkSignError(ValueError):
    """The APK or keystore cannot be used; the message says why."""


class WrongPasswordError(ApkSignError):
    """The keystore does not open with this password."""


class AliasMissingError(ApkSignError):
    """The keystore holds no key under this alias; `aliases` are the ones it has."""

    def __init__(self, message: str, aliases: list[str]):
        super().__init__(message)
        self.aliases = aliases


# --- zip layout ---------------------------------------------------------------------------------------------------

_LOCAL = struct.Struct("<IHHHHHIIIHH")  # local file header, 30 bytes
_CENTRAL = struct.Struct("<IHHHHHHIIIHHHHHII")  # central directory record, 46 bytes
_EOCD = struct.Struct("<IHHHHIIH")  # end of central directory, 22 bytes
_ZIP64_LOCATOR = struct.Struct("<IIQI")  # zip64 end of central directory locator, 20 bytes
_ZIP64_EOCD = struct.Struct("<IQHHIIQQQQ")  # zip64 end of central directory record, 56 bytes
_ZIP64_LOCATOR_SIG, _ZIP64_EOCD_SIG, _ZIP64_EXTRA_ID = 0x07064B50, 0x06064B50, 0x0001
# An APK's signature (v2/v3) is refused on a zip64 archive ("ZIP64 APK not supported", ApkSigningBlockUtils.findSignature
# in the Android framework): a signed APK keeps 32-bit offsets, so it stays under 4 GiB and 65535 entries.
APK_LIMIT_HINT = ("an APK must stay under 4 GiB and 65535 files: Android does not accept the signature of a larger "
                  "(zip64) APK")
_LOCAL_SIG, _CENTRAL_SIG, _EOCD_SIG, _DESCRIPTOR_SIG = 0x04034B50, 0x02014B50, 0x06054B50, 0x08074B50

ALIGNMENT = 4  # every stored entry's data
# `zipalign -p` page-aligns stored .so files to 4 KiB: build-tools 36.1.0's zipalign says "-p: 4kb page-align
# uncompressed .so files" (its separate -P option picks 16 or 64 KiB instead).
SO_PAGE_ALIGNMENT = 4096
_ALIGNMENT_EXTRA_ID = 0xD935  # the extra field apksigner pads with: id, size, u16 alignment, zero bytes
_FIXED_DOS_TIME, _FIXED_DOS_DATE = 0, (1 << 9) | (1 << 5) | 1  # 1981-01-01 00:00 for the entries signing adds


@dataclass
class _Entry:
    name: str
    local_offset: int
    central: bytes  # its raw central directory record
    method: int
    compressed_size: int


def _zip64_eocd(f: BinaryIO, eocd_pos: int) -> tuple[int, int, int]:
    """(entries, central directory size, offset) from the zip64 end of central directory the locator before the end
    of central directory at `eocd_pos` points to."""
    if eocd_pos < _ZIP64_LOCATOR.size:
        raise ApkSignError("damaged zip64 archive (no zip64 locator)")
    f.seek(eocd_pos - _ZIP64_LOCATOR.size)
    sig, disk, offset, disks = _ZIP64_LOCATOR.unpack(f.read(_ZIP64_LOCATOR.size))
    if sig != _ZIP64_LOCATOR_SIG or disk or disks != 1:
        raise ApkSignError("damaged zip64 archive (bad zip64 locator)")
    f.seek(offset)
    rec = _ZIP64_EOCD.unpack(f.read(_ZIP64_EOCD.size))
    if rec[0] != _ZIP64_EOCD_SIG:
        raise ApkSignError("damaged zip64 archive (bad zip64 end of central directory)")
    return rec[7], rec[8], rec[9]


def _classic_central(name: str, rec: tuple, raw: bytes, nlen: int, xlen: int) -> tuple[bytes, int, int]:
    """A central directory record whose sizes or offset sit in a zip64 extra field (Python's zipfile writes one for an
    entry past 2 GiB into the archive) rewritten with the 32-bit fields and without that extra field; (record,
    compressed size, local header offset). ApkSignError when a value does not fit 32 bits."""
    csize, usize, local_offset = rec[8], rec[9], rec[16]
    extra = raw[_CENTRAL.size + nlen:_CENTRAL.size + nlen + xlen]
    kept, values = b"", None
    p = 0
    while p + 4 <= len(extra):
        hid, hlen = struct.unpack_from("<HH", extra, p)
        if hid == _ZIP64_EXTRA_ID:
            values = extra[p + 4:p + 4 + hlen]
        else:
            kept += extra[p:p + 4 + hlen]
        p += 4 + hlen
    if values is None:
        raise ApkSignError(f"{name}: damaged zip64 entry (no zip64 extra field)")
    q = 0
    fields = []
    for v in (usize, csize, local_offset):  # the extra field holds only the ones set to 0xFFFFFFFF, in this order
        if v == 0xFFFFFFFF:
            v = struct.unpack_from("<Q", values, q)[0]
            q += 8
        fields.append(v)
    usize, csize, local_offset = fields
    if max(usize, csize, local_offset) >= 0xFFFFFFFF:
        raise ApkSignError(f"{name}: lies beyond 4 GiB in the archive; {APK_LIMIT_HINT}")
    head = _CENTRAL.pack(*rec[:8], csize, usize, nlen, len(kept), *rec[12:16], local_offset)
    comment = raw[_CENTRAL.size + nlen + xlen:]
    return head + raw[_CENTRAL.size:_CENTRAL.size + nlen] + kept + comment, csize, local_offset


def read_entries(f: BinaryIO) -> tuple[list[_Entry], bytes]:
    """The zip's entries in file order and its archive comment. A zip64 archive (Python's zipfile writes one past
    2 GiB) is read too; its entries come back with 32-bit records, so the copy written from them is a classic zip."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    tail_len = min(size, _EOCD.size + 0xFFFF)
    f.seek(size - tail_len)
    tail = f.read(tail_len)
    pos = len(tail) - _EOCD.size
    while pos >= 0:
        if tail[pos:pos + 4] == b"PK\x05\x06":
            comment_len = _EOCD.unpack_from(tail, pos)[7]
            if pos + _EOCD.size + comment_len == len(tail):
                break
        pos -= 1
    else:
        raise ApkSignError("not a zip file (no end of central directory)")
    _, disk, cd_disk, n_disk, n_total, cd_size, cd_offset, comment_len = _EOCD.unpack_from(tail, pos)
    if disk or cd_disk or n_disk != n_total:
        raise ApkSignError("multi-disk zip files are not supported")
    if n_total == 0xFFFF or cd_offset == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        n_total, cd_size, cd_offset = _zip64_eocd(f, size - tail_len + pos)
    if n_total >= 0xFFFF:
        raise ApkSignError(f"{n_total} files; {APK_LIMIT_HINT}")
    comment = tail[pos + _EOCD.size:]
    f.seek(cd_offset)
    cd = f.read(cd_size)
    entries: list[_Entry] = []
    p = 0
    for _ in range(n_total):
        rec = _CENTRAL.unpack_from(cd, p)
        if rec[0] != _CENTRAL_SIG:
            raise ApkSignError("damaged zip central directory")
        method, csize, usize, nlen, xlen, clen, local_offset = rec[4], rec[8], rec[9], rec[10], rec[11], rec[12], rec[16]
        end = p + _CENTRAL.size + nlen + xlen + clen
        raw_name = cd[p + _CENTRAL.size:p + _CENTRAL.size + nlen]
        name = raw_name.decode("utf-8" if rec[3] & 0x800 else "cp437")
        central = cd[p:end]
        if 0xFFFFFFFF in (csize, usize, local_offset):
            central, csize, local_offset = _classic_central(name, rec, central, nlen, xlen)
        entries.append(_Entry(name, local_offset, central, method, csize))
        p = end
    entries.sort(key=lambda e: e.local_offset)
    return entries, comment


def _extra_records(extra: bytes) -> list[tuple[int, bytes]]:
    """The extra field's records, without alignment padding (apksigner's record, or zipalign's bare zero bytes)."""
    out = []
    p = 0
    while p + 4 <= len(extra):
        hid, hlen = struct.unpack_from("<HH", extra, p)
        if p + 4 + hlen > len(extra):
            break
        if hid not in (_ALIGNMENT_EXTRA_ID, 0):
            out.append((hid, extra[p + 4:p + 4 + hlen]))
        p += 4 + hlen
    return out


def _alignment(name: str, method: int) -> int:
    if method != 0:
        return 1
    return SO_PAGE_ALIGNMENT if name.endswith(".so") else ALIGNMENT


def _padded_extra(extra: bytes, data_start_without_extra: int, align: int) -> bytes:
    kept = b"".join(struct.pack("<HH", hid, len(v)) + v for hid, v in _extra_records(extra))
    if align == 1:
        return kept
    start = data_start_without_extra + len(kept) + 6
    pad = -start % align
    return kept + struct.pack("<HHH", _ALIGNMENT_EXTRA_ID, 2 + pad, align) + bytes(pad)


DEFLATE_LEVEL = 6


def deflate_raw(data: bytes) -> bytes:
    """Raw deflate with libdeflate (the `deflate` package, an exact pin): the same bytes on every platform, where the
    platform's zlib differs (zlib-ng in Python 3.14 on Windows, other zlib versions elsewhere)."""
    return deflate.deflate_compress(data, DEFLATE_LEVEL)


def write_zip(files: list[tuple[str, bytes]], stored: bool = False) -> bytes:
    """A zip of `files` (name, bytes) in this order, written by ZipWriter (fixed times, deflate_raw)."""
    import io

    buf = io.BytesIO()
    w = ZipWriter(buf)
    for name, data in files:
        w.add(name, data, stored)
    w.finish()
    return buf.getvalue()


class ZipWriter:
    """Writes entries (copied raw or new) with aligned data; keeps the central directory in memory."""

    def __init__(self, out: BinaryIO):
        self.out = out
        self.central: list[bytes] = []

    def copy(self, f: BinaryIO, e: _Entry, on_data: Callable[[bytes], None] | None = None) -> None:
        f.seek(e.local_offset)
        head = f.read(_LOCAL.size)
        rec = _LOCAL.unpack(head)
        if rec[0] != _LOCAL_SIG:
            raise ApkSignError(f"{e.name}: damaged local header")
        flags, nlen, xlen = rec[2], rec[9], rec[10]
        name = f.read(nlen)
        extra = f.read(xlen)
        data = f.read(e.compressed_size)
        if any(hid == _ZIP64_EXTRA_ID for hid, _ in _extra_records(extra)):
            raise ApkSignError(f"{e.name}: a single file of 2 GiB or more; {APK_LIMIT_HINT}")
        if flags & 0x08:  # a data descriptor follows the data
            sig = f.read(4)
            data += sig + f.read(12 if struct.unpack("<I", sig)[0] == _DESCRIPTOR_SIG else 8)
        if on_data is not None:
            on_data(data[:e.compressed_size])
        offset = self.out.tell()
        extra = _padded_extra(extra, offset + _LOCAL.size + nlen, _alignment(e.name, e.method))
        self.out.write(_LOCAL.pack(*rec[:10], len(extra)) + name + extra + data)
        self.central.append(e.central[:42] + struct.pack("<I", offset) + e.central[46:])

    def add(self, name: str, data: bytes, stored: bool = False) -> None:
        """A new entry with a fixed time: deflated (deflate_raw), or `stored` (its data aligned like zipalign)."""
        method = 0 if stored else 8
        packed = data if stored else deflate_raw(data)
        self._header(name, method, zlib.crc32(data), len(packed), len(data))
        self.out.write(packed)

    def add_stream(self, name: str, size: int, src: BinaryIO) -> None:
        """A new stored entry of `size` bytes read from `src` in blocks (a file too large to hold in memory); its CRC
        is written into the header afterwards."""
        crc_at = self._header(name, 0, 0, size, size)
        crc, left = 0, size
        while left:
            block = src.read(min(left, 1 << 20))
            if not block:
                raise ApkSignError(f"{name}: shorter than its {size} bytes")
            crc = zlib.crc32(block, crc)
            self.out.write(block)
            left -= len(block)
        end = self.out.tell()
        self.out.seek(crc_at)
        self.out.write(struct.pack("<I", crc))
        self.out.seek(end)
        self.central[-1] = self.central[-1][:16] + struct.pack("<I", crc) + self.central[-1][20:]

    def _header(self, name: str, method: int, crc: int, csize: int, usize: int) -> int:
        """Write a new entry's local header (padded for its alignment) and keep its central record; returns the
        position of the header's CRC field."""
        raw_name = name.encode()
        offset = self.out.tell()
        extra = _padded_extra(b"", offset + _LOCAL.size + len(raw_name), _alignment(name, method))
        self.out.write(_LOCAL.pack(_LOCAL_SIG, 20, 0x800, method, _FIXED_DOS_TIME, _FIXED_DOS_DATE, crc, csize, usize,
                                   len(raw_name), len(extra)) + raw_name + extra)
        self.central.append(_CENTRAL.pack(_CENTRAL_SIG, 20, 20, 0x800, method, _FIXED_DOS_TIME, _FIXED_DOS_DATE, crc,
                                          csize, usize, len(raw_name), 0, 0, 0, 0, 0, offset) + raw_name)
        return offset + 14

    def finish(self, comment: bytes = b"") -> None:
        """The central directory and its end record, right after the entries."""
        cd, eocd = self.central_directory()
        self.out.write(cd + _with_comment(eocd, comment))

    def central_directory(self) -> tuple[bytes, bytes]:
        """(central directory, end of central directory without comment) for a directory written right here."""
        cd = b"".join(self.central)
        n = len(self.central)
        if n >= 0xFFFF or self.out.tell() + len(cd) >= 0xFFFFFFFF:
            raise ApkSignError(f"the APK would be {(self.out.tell() + len(cd)) / (1 << 30):.2f} GiB with {n} files; "
                               f"{APK_LIMIT_HINT}")
        return cd, _EOCD.pack(_EOCD_SIG, 0, 0, n, n, len(cd), self.out.tell(), 0)


def _with_comment(eocd: bytes, comment: bytes) -> bytes:
    return eocd[:-2] + struct.pack("<H", len(comment)) + comment


def zipalign(src: Path, dst: Path) -> None:
    """Copy `src` to `dst` like `zipalign -f -p 4`: stored entries' data 4-byte aligned, stored .so files on 4 KiB
    pages; entry data and compression are unchanged, the padding goes in the local header's extra field."""
    src, dst = Path(src), Path(dst)
    tmp = dst.with_name(dst.name + ".aligning")
    try:
        with open(src, "rb") as f, open(tmp, "wb") as out:
            entries, comment = read_entries(f)
            w = ZipWriter(out)
            for e in entries:
                w.copy(f, e)
            cd, eocd = w.central_directory()
            out.write(cd + _with_comment(eocd, comment))
        os.replace(tmp, dst)  # after both are closed: Windows cannot replace an open file
    finally:
        tmp.unlink(missing_ok=True)


# --- keys ---------------------------------------------------------------------------------------------------------

PrivateKey = rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey


@dataclass(frozen=True)
class SigningKey:
    """A private key and its certificate chain (signer's certificate first). `name`: the v1 signature's file name
    (META-INF/<name>.RSA / .EC), apksigner's rule applied to the keystore alias."""
    private_key: PrivateKey
    certificates: tuple[x509.Certificate, ...]
    name: str = field(default="CERT")

    def __post_init__(self):
        if not isinstance(self.private_key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey)):
            raise ApkSignError(f"unsupported key type {type(self.private_key).__name__} (RSA or EC keys only)")
        if not self.certificates:
            raise ApkSignError("the key has no certificate")
        pub = serialization.PublicFormat.SubjectPublicKeyInfo
        if (self.certificates[0].public_key().public_bytes(serialization.Encoding.DER, pub)
                != self.private_key.public_key().public_bytes(serialization.Encoding.DER, pub)):
            raise ApkSignError("the certificate does not belong to the private key")


def signer_name(alias: str) -> str:
    """apksigner's v1 signer name for a key alias: its first 8 characters, upper case, others than A-Z 0-9 _ - as _."""
    name = "".join(c if c.isascii() and (c.isalnum() or c in "_-") else "_" for c in alias[:8].upper())
    return name or "CERT"


_JKS_MAGIC, _JCEKS_MAGIC = 0xFEEDFEED, 0xCECECECE


def load_keystore(path: Path, alias: str, password: str) -> SigningKey:
    """The key `alias` of the PKCS12 or JKS keystore `path` (key password = keystore password, as keytool makes
    them). Aliases match without regard to case, as in keytool."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ApkSignError(f"keystore {path}: {e.strerror}") from None
    magic = struct.unpack(">I", data[:4])[0] if len(data) >= 4 else None
    if magic == _JKS_MAGIC:
        key = _load_jks(data, alias, password, path)
    elif magic == _JCEKS_MAGIC:
        raise ApkSignError(f"keystore {path}: JCEKS keystores are not supported; convert it to PKCS12 with "
                           f"keytool -importkeystore -srckeystore OLD -destkeystore NEW -deststoretype PKCS12")
    elif data[:1] == b"\x30":
        key = _load_pkcs12(data, alias, password, path)
    else:
        raise ApkSignError(f"keystore {path}: unknown format (expected a PKCS12 or JKS keystore)")
    return SigningKey(key[0], key[1], signer_name(alias))


def _alias_missing(path: Path, alias: str, aliases: list[str]) -> AliasMissingError:
    listed = ", ".join(sorted(aliases)) if aliases else "none"
    return AliasMissingError(f"keystore {path}: no key with alias {alias!r} (its key aliases: {listed})", sorted(aliases))


def _chain(leaf: x509.Certificate, certs: list[x509.Certificate]) -> tuple[x509.Certificate, ...]:
    chain = [leaf]
    while chain[-1].issuer != chain[-1].subject:
        nxt = next((c for c in certs if c.subject == chain[-1].issuer and c not in chain), None)
        if nxt is None:
            break
        chain.append(nxt)
    return tuple(chain)


def _spki(key) -> bytes:
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


# PKCS12: cryptography reads the store (and checks the password) but returns only its first key, so the key bags
# are found here and each decrypted on its own.

_OID_DATA = bytes.fromhex("2a864886f70d010701")  # 1.2.840.113549.1.7.1
_OID_SHROUDED_KEY_BAG = bytes.fromhex("2a864886f70d010c0a0102")  # 1.2.840.113549.1.12.10.1.2
_OID_FRIENDLY_NAME = bytes.fromhex("2a864886f70d010914")  # 1.2.840.113549.1.9.20


def _der(data: bytes, pos: int) -> tuple[int, int, int]:
    """(tag, content start, content end) of the DER element at `pos`."""
    tag = data[pos]
    n = data[pos + 1]
    pos += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(data[pos:pos + k], "big")
        pos += k
    if pos + n > len(data):
        raise ValueError("truncated DER")
    return tag, pos, pos + n


def _der_children(data: bytes, start: int, end: int) -> list[tuple[int, int, int, int]]:
    """(tag, content start, content end, element start) of each element in data[start:end]."""
    out = []
    while start < end:
        tag, s, e = _der(data, start)
        out.append((tag, s, e, start))
        start = e
    return out


def _pkcs12_key_bags(data: bytes) -> list[tuple[str, bytes]]:
    """(friendly name, EncryptedPrivateKeyInfo DER) of each key bag outside an encrypted content."""
    bags = []
    _, s, e = _der(data, 0)
    pfx = _der_children(data, s, e)
    _, s, e, _ = pfx[1]  # authSafe ContentInfo
    ci = _der_children(data, s, e)
    if data[ci[0][1]:ci[0][2]] != _OID_DATA:
        return []
    _, s, e = _der(data, ci[1][1])  # [0] EXPLICIT OCTET STRING
    _, s, e = _der(data, s)  # AuthenticatedSafe SEQUENCE
    for _, cs, ce, _ in _der_children(data, s, e):
        parts = _der_children(data, cs, ce)
        if data[parts[0][1]:parts[0][2]] != _OID_DATA or len(parts) < 2:
            continue  # encryptedData: certificates in keytool's stores
        _, os_s, _ = _der(data, parts[1][1])
        _, ss, se = _der(data, os_s)  # SafeContents
        for _, bs, be, _ in _der_children(data, ss, se):
            bag = _der_children(data, bs, be)
            if data[bag[0][1]:bag[0][2]] != _OID_SHROUDED_KEY_BAG:
                continue
            value = data[_value_element(data, bag[1][1])]  # [0] EXPLICIT EncryptedPrivateKeyInfo
            name = ""
            if len(bag) > 2:
                for _, as_, ae, _ in _der_children(data, bag[2][1], bag[2][2]):
                    attr = _der_children(data, as_, ae)
                    if data[attr[0][1]:attr[0][2]] == _OID_FRIENDLY_NAME:
                        _, ns, ne = _der(data, attr[1][1])
                        name = data[ns:ne].decode("utf-16-be")
            bags.append((name, value))
    return bags


def _value_element(data: bytes, start: int) -> slice:
    """The whole DER element at `start`."""
    _, _, end = _der(data, start)
    return slice(start, end)


def _load_pkcs12(data: bytes, alias: str, password: str, path: Path) -> tuple[PrivateKey, tuple]:
    try:
        store = pkcs12.load_pkcs12(data, password.encode())
    except ValueError:
        raise WrongPasswordError(f"keystore {path}: wrong password, or not a keystore") from None
    certs = [c.certificate for c in ([store.cert] if store.cert else []) + list(store.additional_certs)]
    try:
        bags = _pkcs12_key_bags(data)
    except (ValueError, IndexError):
        bags = []
    if not bags:  # keys inside an encrypted content: only the store's first key is reachable
        name = store.cert.friendly_name.decode() if store.cert and store.cert.friendly_name else ""
        if store.key is None or name.lower() != alias.lower():
            raise _alias_missing(path, alias, [name] if store.key is not None and name else [])
        return store.key, _chain(store.cert.certificate, certs)
    for name, encrypted in bags:
        if name.lower() != alias.lower():
            continue
        try:
            key = serialization.load_der_private_key(encrypted, password.encode())
        except (ValueError, TypeError):
            raise ApkSignError(f"keystore {path}: the key {alias!r} has another password than the keystore") from None
        leaf = next((c for c in certs if _spki(c.public_key()) == _spki(key.public_key())), None)
        if leaf is None:
            raise ApkSignError(f"keystore {path}: no certificate for the key {alias!r}")
        return key, _chain(leaf, certs)
    raise _alias_missing(path, alias, [n for n, _ in bags])


# JKS: the Java keystore format. Keys are protected with a SHA-1 keystream (the "JKS key protector"), and the file
# ends with SHA-1(password as UTF-16BE + "Mighty Aphrodite" + everything before it).

_OID_JKS_KEY_PROTECTOR = "1.3.6.1.4.1.42.2.17.1.1"


class _Reader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ApkSignError("truncated keystore")
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def u16(self) -> int:
        return struct.unpack(">H", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def utf(self) -> str:
        return self.take(self.u16()).decode("utf-8", "replace")


def _load_jks(data: bytes, alias: str, password: str, path: Path) -> tuple[PrivateKey, tuple]:
    pw = password.encode("utf-16-be")
    if len(data) < 32 or hashlib.sha1(pw + b"Mighty Aphrodite" + data[:-20]).digest() != data[-20:]:
        raise WrongPasswordError(f"keystore {path}: wrong password, or a damaged keystore")
    r = _Reader(data[:-20])
    r.take(4)
    if r.u32() not in (1, 2):
        raise ApkSignError(f"keystore {path}: unsupported JKS version")
    version = struct.unpack(">I", data[4:8])[0]
    keys: dict[str, tuple[bytes, list[bytes]]] = {}
    for _ in range(r.u32()):
        tag = r.u32()
        name = r.utf()
        r.take(8)  # creation time
        if tag == 1:  # private key entry
            protected = r.take(r.u32())
            chain = []
            for _ in range(r.u32()):
                if version == 2:
                    r.utf()  # certificate type
                chain.append(r.take(r.u32()))
            keys[name] = (protected, chain)
        elif tag == 2:  # trusted certificate entry
            if version == 2:
                r.utf()
            r.take(r.u32())
        else:
            raise ApkSignError(f"keystore {path}: unsupported JKS entry (tag {tag})")
    found = next((n for n in keys if n.lower() == alias.lower()), None)
    if found is None:
        raise _alias_missing(path, alias, list(keys))
    protected, chain_der = keys[found]
    # EncryptedPrivateKeyInfo { AlgorithmIdentifier { key protector OID }, OCTET STRING }
    _, s, e = _der(protected, 0)
    (_, as_, _, _), (_, os_s, os_e, _) = _der_children(protected, s, e)[:2]
    oid = x509.ObjectIdentifier(_oid_text(protected[_der(protected, as_)[1]:_der(protected, as_)[2]]))
    if oid.dotted_string != _OID_JKS_KEY_PROTECTOR:
        raise ApkSignError(f"keystore {path}: unsupported key protection {oid.dotted_string}")
    blob = protected[os_s:os_e]
    salt, encrypted, check = blob[:20], blob[20:-20], blob[-20:]
    stream = bytearray()
    digest = salt
    while len(stream) < len(encrypted):
        digest = hashlib.sha1(pw + digest).digest()
        stream += digest
    plain = bytes(a ^ b for a, b in zip(encrypted, stream))
    if hashlib.sha1(pw + plain).digest() != check:
        raise ApkSignError(f"keystore {path}: the key {found!r} has another password than the keystore")
    key = serialization.load_der_private_key(plain, None)
    certs = [x509.load_der_x509_certificate(c) for c in chain_der]
    return key, tuple(certs)


def _oid_text(content: bytes) -> str:
    first = content[0]
    parts = [min(first // 40, 2), first - 40 * min(first // 40, 2)]
    n = 0
    for b in content[1:]:
        n = (n << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(n)
            n = 0
    return ".".join(map(str, parts))


def _add_years(t: datetime, years: int) -> datetime:
    try:
        return t.replace(year=t.year + years)
    except ValueError:  # 29 February
        return t.replace(year=t.year + years, day=28)


def create_keystore(path: Path, alias: str, password: str, common_name: str = "Android", years: int = 30,
                    not_before: datetime | None = None) -> None:
    """Write a new PKCS12 keystore holding one RSA-2048 key under `alias` with a self-signed certificate valid for
    `years` from `not_before` (default: now). keytool and load_keystore read it with `password`."""
    path = Path(path)
    if path.exists():
        raise ApkSignError(f"keystore {path}: already exists")
    if len(password) < 6:
        raise ApkSignError("the keystore password must have at least 6 characters (keytool's rule)")
    start = (not_before or datetime.now(UTC)).replace(microsecond=0)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start)
            .not_valid_after(_add_years(start, years))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    encryption = (serialization.PrivateFormat.PKCS12.encryption_builder().kdf_rounds(10000)
                  .key_cert_algorithm(pkcs12.PBES.PBESv2SHA256AndAES256CBC).hmac_hash(hashes.SHA256())
                  .build(password.encode()))
    data = pkcs12.serialize_key_and_certificates(alias.encode(), key, cert, None, encryption)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb") as f:
        f.write(data)


# --- signing ------------------------------------------------------------------------------------------------------

_V2_BLOCK_ID = 0x7109871A
_SIG_RSA_PKCS1_SHA256 = 0x0103
_SIG_ECDSA_SHA256 = 0x0201
_BLOCK_MAGIC = b"APK Sig Block 42"
# Names the certificate of a source stamp in the old signing block; the stamp is gone once the APK is re-signed.
_SOURCE_STAMP_ENTRY = "stamp-cert-sha256"
_CHUNK = 1 << 20
_V1_MIN_SDK = 24  # Android 7.0 verifies v2; below it only v1
_SHA256_MIN_SDK = 18  # v1 signatures with SHA-256 digests


def _lp(b: bytes) -> bytes:
    return struct.pack("<I", len(b)) + b


def _sign(key: PrivateKey, data: bytes) -> bytes:
    if isinstance(key, rsa.RSAPrivateKey):
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    return key.sign(data, ec.ECDSA(hashes.SHA256(), deterministic_signing=True))


def _algorithm_id(key: PrivateKey) -> int:
    return _SIG_RSA_PKCS1_SHA256 if isinstance(key, rsa.RSAPrivateKey) else _SIG_ECDSA_SHA256


_V1_SIGNATURE_FILE = re.compile(r"META-INF/(MANIFEST\.MF|[^/]+\.(SF|RSA|EC|[D]SA)|SIG-[^/]*)", re.IGNORECASE)


def dropped_by_signing(name: str) -> bool:
    """An entry sign_apk leaves out (an old v1 signature, a source stamp): a writer that leaves it out as well lets
    sign_apk sign its APK in place (_unchanged_layout)."""
    return _is_v1_signature_file(name) or name == _SOURCE_STAMP_ENTRY


def _is_v1_signature_file(name: str) -> bool:
    """Files of a v1 signature (as apksigner): META-INF/MANIFEST.MF, *.SF, signature blocks, SIG-*."""
    return _V1_SIGNATURE_FILE.fullmatch(name) is not None


def _manifest_attribute(name: str, value: str) -> bytes:
    """`name: value` wrapped at 70 bytes per line, continuation lines starting with one space (as apksigner)."""
    line = f"{name}: {value}".encode()
    out = [line[:70]]
    line = line[70:]
    while line:
        out.append(b" " + line[:69])
        line = line[69:]
    return b"".join(o + b"\r\n" for o in out)


def _v1_files(key: SigningKey, digests: dict[str, bytes]) -> dict[str, bytes]:
    """META-INF/MANIFEST.MF, <name>.SF and the PKCS#7 signature block for entries' SHA-256 digests."""
    def b64(b: bytes) -> str:
        return base64.b64encode(b).decode()

    manifest = _manifest_attribute("Manifest-Version", "1.0") + _manifest_attribute("Created-By", "1.0 (Android)")
    manifest += b"\r\n"
    sections = []
    for name in sorted(digests):
        section = _manifest_attribute("Name", name) + _manifest_attribute("SHA-256-Digest", b64(digests[name])) + b"\r\n"
        sections.append((name, section))
        manifest += section
    sf = (_manifest_attribute("Signature-Version", "1.0") + _manifest_attribute("Created-By", "1.0 (Android)")
          + _manifest_attribute("SHA-256-Digest-Manifest", b64(hashlib.sha256(manifest).digest()))
          + _manifest_attribute("X-Android-APK-Signed", "2") + b"\r\n")  # a v2 signature is present too
    for name, section in sections:
        sf += _manifest_attribute("Name", name) + _manifest_attribute("SHA-256-Digest", b64(
            hashlib.sha256(section).digest())) + b"\r\n"
    ext = "RSA" if isinstance(key.private_key, rsa.RSAPrivateKey) else "EC"
    return {"META-INF/MANIFEST.MF": manifest, f"META-INF/{key.name}.SF": sf,
            f"META-INF/{key.name}.{ext}": _pkcs7(key, _sign(key.private_key, sf))}


def _tlv(tag: int, content: bytes) -> bytes:
    n = len(content)
    if n < 0x80:
        return bytes([tag, n]) + content
    nb = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(nb)]) + nb + content


def _oid(dotted: str) -> bytes:
    parts = [int(p) for p in dotted.split(".")]
    body = bytes([40 * parts[0] + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        body += bytes(reversed(chunk))
    return _tlv(0x06, body)


def _integer(n: int) -> bytes:
    return _tlv(0x02, n.to_bytes(n.bit_length() // 8 + 1, "big", signed=True))


_NULL = b"\x05\x00"


def _pkcs7(key: SigningKey, signature: bytes) -> bytes:
    """A detached PKCS#7 SignedData without signed attributes, as the v1 scheme uses."""
    def seq(*items: bytes) -> bytes:
        return _tlv(0x30, b"".join(items))

    sha256 = seq(_oid("2.16.840.1.101.3.4.2.1"), _NULL)
    if isinstance(key.private_key, rsa.RSAPrivateKey):
        sig_alg = seq(_oid("1.2.840.113549.1.1.1"), _NULL)  # rsaEncryption
    else:
        sig_alg = seq(_oid("1.2.840.10045.2.1"))  # ecPublicKey, as apksigner writes it
    leaf = key.certificates[0]
    der = serialization.Encoding.DER
    signer_info = seq(_integer(1), seq(leaf.issuer.public_bytes(), _integer(leaf.serial_number)), sha256, sig_alg,
                      _tlv(0x04, signature))
    signed_data = seq(_integer(1), _tlv(0x31, sha256), seq(_oid("1.2.840.113549.1.7.1")),
                      _tlv(0xA0, b"".join(c.public_bytes(der) for c in key.certificates)), _tlv(0x31, signer_info))
    return seq(_oid("1.2.840.113549.1.7.2"), _tlv(0xA0, signed_data))


def _chunked_digest(sections: list[Callable[[], object]]) -> bytes:
    """APK Signature Scheme v2's SHA-256 content digest: 1 MiB chunks of each section, then their digests."""
    chunk_digests = []
    for section in sections:
        for chunk in section():
            chunk_digests.append(hashlib.sha256(b"\xa5" + struct.pack("<I", len(chunk)) + chunk).digest())
    return hashlib.sha256(b"\x5a" + struct.pack("<I", len(chunk_digests)) + b"".join(chunk_digests)).digest()


def _file_chunks(f: BinaryIO, end: int):
    f.seek(0)
    pos = 0
    while pos < end:
        chunk = f.read(min(_CHUNK, end - pos))
        pos += len(chunk)
        yield chunk


def _bytes_chunks(b: bytes):
    for i in range(0, len(b), _CHUNK):
        yield b[i:i + _CHUNK]


def _v2_block(key: SigningKey, digest: bytes) -> bytes:
    der = serialization.Encoding.DER
    algorithm = _algorithm_id(key.private_key)
    signed_data = (_lp(_lp(struct.pack("<I", algorithm) + _lp(digest)))
                   + _lp(b"".join(_lp(c.public_bytes(der)) for c in key.certificates))
                   + _lp(b""))  # no additional attributes
    signatures = _lp(_lp(struct.pack("<I", algorithm) + _lp(_sign(key.private_key, signed_data))))
    signer = _lp(signed_data) + signatures + _lp(_spki(key.private_key.public_key()))
    value = _lp(_lp(signer))
    pairs = struct.pack("<Q", 4 + len(value)) + struct.pack("<I", _V2_BLOCK_ID) + value
    size = struct.pack("<Q", len(pairs) + 8 + len(_BLOCK_MAGIC))
    return size + pairs + size + _BLOCK_MAGIC


def sign_apk(apk: Path, key: SigningKey, min_sdk: int) -> None:
    """Sign `apk` in place with APK Signature Scheme v2, and a v1 (JAR) signature too when `min_sdk` < 24. An earlier
    signature (and source stamp) is replaced; stored entries are (re)aligned like zipalign. An APK ZipWriter wrote (a
    build's) is signed without a second copy of it (_unchanged_layout): about 1.9 GB less room needed."""
    apk = Path(apk)
    if min_sdk < _SHA256_MIN_SDK:
        raise ApkSignError(f"minSdkVersion {min_sdk} is not supported (SHA-256 v1 signatures need {_SHA256_MIN_SDK}+)")
    with open(apk, "r+b") as f:
        entries, comment = read_entries(f)
        layout = _unchanged_layout(f, entries, min_sdk)
        if layout is not None:  # the copy below would write the entries as they are: sign without a second copy
            w = ZipWriter(f)
            w.central, entries_end = layout
            f.seek(entries_end)
            _write_signature(f, w, entries_end, comment, key)
            f.truncate()
            return
    tmp = apk.with_name(apk.name + ".signing")
    try:
        with open(apk, "rb") as f, open(tmp, "w+b") as out:
            entries, comment = read_entries(f)
            w = ZipWriter(out)
            digests: dict[str, bytes] = {}
            for e in entries:
                if _is_v1_signature_file(e.name) or e.name == _SOURCE_STAMP_ENTRY:
                    continue
                needs_digest = min_sdk < _V1_MIN_SDK and not e.name.endswith("/")
                on_data = None
                if needs_digest:
                    def on_data(data: bytes, e: _Entry = e) -> None:
                        if e.method == 8:
                            data = zlib.decompress(data, -15)
                        elif e.method != 0:
                            raise ApkSignError(f"{e.name}: unsupported compression method {e.method}")
                        digests[e.name] = hashlib.sha256(data).digest()
                w.copy(f, e, on_data)
            if min_sdk < _V1_MIN_SDK:
                for name, data in _v1_files(key, digests).items():
                    w.add(name, data)
            _write_signature(out, w, out.tell(), comment, key)
        os.replace(tmp, apk)
    finally:
        tmp.unlink(missing_ok=True)


def _write_signature(out: BinaryIO, w: ZipWriter, entries_end: int, comment: bytes, key: SigningKey) -> None:
    """After the entries (ending at `entries_end`, where `out` stands): the v2 signing block over them, the central
    directory `w` holds and its end record."""
    cd, eocd = w.central_directory()
    eocd = _with_comment(eocd, comment)
    digest = _chunked_digest([lambda: _file_chunks(out, entries_end), lambda: _bytes_chunks(cd),
                              lambda: _bytes_chunks(eocd)])
    block = _v2_block(key, digest)
    out.seek(entries_end)
    out.write(block + cd + eocd[:16] + struct.pack("<I", entries_end + len(block)) + eocd[20:])


def _unchanged_layout(f: BinaryIO, entries: list[_Entry], min_sdk: int) -> tuple[list[bytes], int] | None:
    """(central records, end of the entries) when sign_apk's copy of `f` would write every entry exactly where and as
    it is (no v1 signature to add or old one to drop, entries back to back from the start in directory order, each
    already padded for its alignment: what ZipWriter wrote), else None. The signed APK is then the same bytes whether
    it is written as a copy or after the entries in place."""
    if min_sdk < _V1_MIN_SDK:
        return None
    central, pos = [], 0
    for e in entries:
        if dropped_by_signing(e.name) or e.local_offset != pos:
            return None
        f.seek(pos)
        rec = _LOCAL.unpack(f.read(_LOCAL.size))
        if rec[0] != _LOCAL_SIG:
            return None
        flags, nlen, xlen = rec[2], rec[9], rec[10]
        f.seek(nlen, os.SEEK_CUR)
        extra = f.read(xlen)
        if any(hid == _ZIP64_EXTRA_ID for hid, _ in _extra_records(extra)) or \
                _padded_extra(extra, pos + _LOCAL.size + nlen, _alignment(e.name, e.method)) != extra:
            return None
        size = _LOCAL.size + nlen + xlen + e.compressed_size
        if flags & 0x08:  # a data descriptor, with or without its signature (ZipWriter.copy)
            f.seek(pos + size)
            size += 16 if struct.unpack("<I", f.read(4))[0] == _DESCRIPTOR_SIG else 12
        central.append(e.central[:42] + struct.pack("<I", pos) + e.central[46:])
        pos += size
    return central, pos


# --- reading a signature -------------------------------------------------------------------------------------------

_V3_BLOCK_ID = 0xF05368C0


class SignatureError(ApkSignError):
    """The APK's signature is missing, damaged or does not match its contents."""


def _lp_items(data: bytes) -> list[bytes]:
    """The length-prefixed items of a length-prefixed sequence's contents."""
    out, p = [], 0
    while p < len(data):
        if p + 4 > len(data):
            raise SignatureError("damaged signing block")
        (n,) = struct.unpack_from("<I", data, p)
        if p + 4 + n > len(data):
            raise SignatureError("damaged signing block")
        out.append(data[p + 4:p + 4 + n])
        p += 4 + n
    return out


@dataclass(frozen=True)
class SigningBlock:
    """Where an APK's signing block is and what its v2 / v3 signer holds."""

    start: int  # offset of the block (the entries end here)
    cd_offset: int
    signed_data: bytes  # the first v2 signer's signed data
    signature: tuple[int, bytes]  # (algorithm id, signature) of it
    public_key: bytes  # SubjectPublicKeyInfo
    certificates: tuple[bytes, ...]  # DER, signer's first
    digests: dict[int, bytes]  # algorithm id -> content digest


def read_signing_block(read: Callable[[int, int], bytes], size: int) -> SigningBlock:
    """The APK Signature Scheme v2 signer of an APK of `size` bytes read through `read(offset, length)` (a file, or a
    phone's file over adb: only the end of the file is read). SignatureError when it has none."""
    tail_len = min(size, _EOCD.size + 0xFFFF)
    tail = read(size - tail_len, tail_len)
    pos = tail.rfind(b"PK\x05\x06")
    while pos >= 0 and pos + _EOCD.size + _EOCD.unpack_from(tail, pos)[7] != len(tail):
        pos = tail.rfind(b"PK\x05\x06", 0, pos)
    if pos < 0:
        raise SignatureError("not a zip file (no end of central directory)")
    cd_offset = _EOCD.unpack_from(tail, pos)[6]
    if cd_offset < 24:
        raise SignatureError("not signed (no APK signing block)")
    footer = read(cd_offset - 24, 24)
    if footer[8:] != _BLOCK_MAGIC:
        raise SignatureError("not signed with APK Signature Scheme v2 (no APK signing block)")
    (block_size,) = struct.unpack_from("<Q", footer, 0)
    start = cd_offset - block_size - 8
    if start < 0:
        raise SignatureError("damaged APK signing block")
    block = read(start, block_size + 8)
    pairs, p = {}, 8
    while p < len(block) - 24:
        (n,) = struct.unpack_from("<Q", block, p)
        (pid,) = struct.unpack_from("<I", block, p + 8)
        pairs[pid] = block[p + 12:p + 8 + n]
        p += 8 + n
    value = pairs.get(_V2_BLOCK_ID)
    if value is None:
        raise SignatureError("no APK Signature Scheme v2 signature")
    signers = _lp_items(_lp_items(value)[0])
    if not signers:
        raise SignatureError("no signer in the v2 signature")
    signed_data, signatures, public_key = _lp_items(signers[0])
    digests_seq, certs_seq, _attrs = _lp_items(signed_data)[:3]
    digests = {}
    for item in _lp_items(digests_seq):
        (alg,) = struct.unpack_from("<I", item, 0)
        digests[alg] = _lp_items(item[4:])[0]
    sig_item = _lp_items(signatures)[0]
    (alg,) = struct.unpack_from("<I", sig_item, 0)
    return SigningBlock(start, cd_offset, signed_data, (alg, _lp_items(sig_item[4:])[0]), public_key,
                        tuple(_lp_items(certs_seq)), digests)


def file_reader(f: BinaryIO) -> Callable[[int, int], bytes]:
    def read(offset: int, length: int) -> bytes:
        f.seek(offset)
        return f.read(length)
    return read


def verify_v2(apk: Path) -> bytes:
    """Check the APK's v2 signature: the signer's signature over its signed data, and the signed content digest
    against the APK's contents (every byte but the signing block). Returns the signer's certificate (DER);
    SignatureError when anything differs."""
    apk = Path(apk)
    with open(apk, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        sb = read_signing_block(file_reader(f), size)
        alg, sig = sb.signature
        if alg not in (_SIG_RSA_PKCS1_SHA256, _SIG_ECDSA_SHA256) or alg not in sb.digests:
            raise SignatureError(f"signature algorithm {alg:#x} is not one this program checks")
        cert = x509.load_der_x509_certificate(sb.certificates[0])
        key = cert.public_key()
        from cryptography.exceptions import InvalidSignature

        try:
            if alg == _SIG_RSA_PKCS1_SHA256:
                key.verify(sig, sb.signed_data, padding.PKCS1v15(), hashes.SHA256())
            else:
                key.verify(sig, sb.signed_data, ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, TypeError, AttributeError):
            raise SignatureError("the signature does not match its signer's key") from None
        f.seek(sb.cd_offset)
        cd_eocd = f.read(size - sb.cd_offset)
        eocd_at = cd_eocd.rfind(b"PK\x05\x06")
        cd, eocd = cd_eocd[:eocd_at], bytearray(cd_eocd[eocd_at:])
        struct.pack_into("<I", eocd, 16, sb.start)  # the digest covers the directory offset as if no block were there
        digest = _chunked_digest([lambda: _file_chunks(f, sb.start), lambda: _bytes_chunks(cd),
                                  lambda: _bytes_chunks(bytes(eocd))])
    if digest != sb.digests[alg]:
        raise SignatureError("the APK's contents differ from what was signed")
    return sb.certificates[0]
