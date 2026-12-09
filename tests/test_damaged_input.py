"""A player's input that was damaged on the way (a member whose bytes no longer match its zip's CRC, or broken
compressed data) stops the build with a message naming the file and the member and saying to get the file again,
never a traceback: the content zip (the reported case: Bad CRC-32 while the set's digest read a bundle), the game APK
(also the members copied raw into the new APK, which nothing else reads), an APK bundle's base.apk, a patch file."""

import re
import struct
import zipfile
from pathlib import Path

import pytest
from test_apksign import rsa_key  # noqa: F401  (fixture)
from test_content_set import _input_apk, _Signer, make_zip, release

from arcane_patcher import content_set, infile, patch, patchfile

SRC = Path(__file__).resolve().parent.parent / "src" / "arcane_patcher"
DATA = b"UnityFS some bundle bytes " * 400


def damage(path: Path, member: str) -> Path:
    """Flip one byte in the middle of `member`'s data, leaving the zip's own records as they were."""
    with zipfile.ZipFile(path) as z:
        info = z.getinfo(member)
    raw = bytearray(path.read_bytes())
    nlen, xlen = struct.unpack("<HH", raw[info.header_offset + 26:info.header_offset + 30])
    raw[info.header_offset + 30 + nlen + xlen + info.compress_size // 2] ^= 0x5A
    path.write_bytes(bytes(raw))
    return path


def _zip(path: Path, method: int, files: dict[str, bytes] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in (files or {"a/bundle": DATA, "b.txt": b"fine"}).items():
            z.writestr(name, data, method)
    return path


def _says_damaged(e: pytest.ExceptionInfo, label: str, member: str) -> None:
    text = str(e.value)
    assert text.startswith(f"{label} is damaged: {member} ") and "get it again" in text, text


def _in_blocks(z: zipfile.ZipFile) -> None:
    with z.open("a/bundle") as f:
        while f.read(1000):
            pass


READS = {"read": lambda z: z.read("a/bundle"), "blocks": _in_blocks, "extract": lambda z: z.extractall(z.tmp)}


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED], ids=["stored", "deflated"])
@pytest.mark.parametrize("how", READS)
def test_a_damaged_member_is_named_however_it_is_read(tmp_path, method, how):
    path = damage(_zip(tmp_path / "in.zip", method), "a/bundle")
    with zipfile.ZipFile(path) as z, pytest.raises(infile.DAMAGE):  # what the player saw: a traceback
        z.read("a/bundle")
    with infile.zip_input(path) as z:
        z.tmp = tmp_path / "out"
        assert z.read("b.txt") == b"fine"  # the other members still read
        with pytest.raises(infile.DamagedInputError) as e:
            READS[how](z)
    _says_damaged(e, str(path), "a/bundle")


def test_a_damaged_member_of_a_zip_inside_the_input(tmp_path):
    """An APK bundle's base.apk: the inner zip's member is named with where the inner zip is."""
    inner = damage(_zip(tmp_path / "base.apk", zipfile.ZIP_DEFLATED), "a/bundle")
    outer = _zip(tmp_path / "game.xapk", zipfile.ZIP_STORED, {"base.apk": inner.read_bytes()})
    with infile.zip_input(outer) as z, z.member_zip("base.apk") as base, pytest.raises(infile.DamagedInputError) as e:
        base.read("a/bundle")
    _says_damaged(e, f"base.apk in {outer}", "a/bundle")


def test_the_content_zip_of_the_report(tmp_path):
    """A bundle of the content zip damaged: the set's digest (where the reported build stopped) and its copy into the
    APK both name it."""
    path = damage(make_zip(tmp_path / "arcane-content-v29.zip"), "content/v29/assets/audio_ui")
    with content_set.open_checked(path, release()) as cs:
        for read in (cs.digest, lambda: [e.open().read() for _, e in cs.apk_entries()]):
            with pytest.raises(infile.DamagedInputError) as e:
                read()
            _says_damaged(e, str(path), "content/v29/assets/audio_ui")


def test_a_damaged_member_the_build_copies_raw(tmp_path, rsa_key):  # noqa: F811
    """A game APK member the build does not change is copied as its compressed bytes: it is read through first, so a
    damaged one stops the build instead of going into the new APK."""
    apk = damage(_input_apk(tmp_path / "in.apk"), "assets/bundles/only_in_the_app")
    with pytest.raises(infile.DamagedInputError) as e:
        patch.repack(apk, tmp_path / "out.apk", _Signer(rsa_key), tmp_path, False, "", None, b"",
                     patch.Plan((), (), ()), {})
    _says_damaged(e, str(apk), "assets/bundles/only_in_the_app")


def test_a_damaged_patch_file(tmp_path):
    path = _zip(tmp_path / "arcane-patch-9.9.9.zip", zipfile.ZIP_DEFLATED,
                {"patch.json": b'{"format": %d, "files": {}}' % patchfile.FORMAT})
    damage(path, "patch.json")
    with pytest.raises(infile.DamagedInputError) as e:
        patchfile.PatchFile.open(path)
    _says_damaged(e, str(path), "patch.json")


# the modules that read a player's input (the game APK, the content zip, the patch file and the server release it
# carries or the player gives): every zip they read goes through infile
INPUT_READERS = ("content_set.py", "patch.py", "patchfile.py", "offline.py")


@pytest.mark.parametrize("module", INPUT_READERS)
def test_every_input_zip_is_read_through_infile(module):
    lines = [f"{module}:{n}: {line.strip()}" for n, line in
             enumerate((SRC / module).read_text(encoding="utf-8").splitlines(), 1)
             if re.search(r"zipfile\.ZipFile\(", line) and not re.search(r"""ZipFile\([^)]*["']w["']""", line)]
    assert not lines, (
        "read a player's input zip with infile.zip_input(path) (or infile.InputZip(file, label), "
        "zip.member_zip(name) for a zip inside it), not zipfile.ZipFile: only those turn a damaged member into a "
        "message naming the file and member instead of a traceback:\n" + "\n".join(lines))
