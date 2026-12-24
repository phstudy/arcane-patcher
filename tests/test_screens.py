"""screens.py: the changed game screens made from the player's own bundles. Synthetic bundles stand in for the real ones."""

import hashlib
import json
import lzma
import struct
import zlib
from pathlib import Path

import pytest
from test_content_set import make_dir, release, set_files

from arcane_patcher import content_set, patch, screens

HEAD = struct.pack(">I", 8) + b"5.x.x\0" + b"2020.3.41f1\0"
OLD = bytes(range(256)) * 20
OTHER = b"a part of another screen " * 30


def bundle(content: bytes, kind: int = 1) -> bytes:
    """A bundle as the game's are: an LZMA block, its block list an LZ4 block (here literals only)."""
    raw = content
    if kind == 1:
        filters = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16, "lc": 3, "lp": 0, "pb": 2}]
        c = lzma.LZMACompressor(lzma.FORMAT_RAW, filters=filters)
        raw = bytes([93]) + struct.pack("<I", 1 << 16) + c.compress(content) + c.flush()
    info = (b"\0" * 16 + struct.pack(">iIIH", 1, len(content), len(raw), 0x40 | kind)
            + struct.pack(">iqqI", 1, 0, len(content), 4) + b"CAB-1\0")
    packed = bytes([0xF0, len(info) - 15]) + info
    head = b"UnityFS\0" + HEAD
    start = (len(head) + 20 + 15) & ~15
    at = (start + len(packed) + 15) & ~15
    head += struct.pack(">qIII", at + len(raw), len(packed), len(info), 0x243)
    return (head.ljust(start, b"\0") + packed).ljust(at, b"\0") + raw


def recipe() -> tuple[dict, bytes]:
    new = OLD[:100] + b"our button" + OTHER[:50] + OLD[100:]
    return {"sources": [{"bundle": "inbox", "sha256": hashlib.sha256(OLD).hexdigest()},
                        {"bundle": "club", "sha256": hashlib.sha256(OTHER).hexdigest()}],
            "parts": [[0, 100], b"our button".hex(), [len(OLD), 50], [100, len(OLD) - 100]],
            "sha256": hashlib.sha256(new).hexdigest()}, new


FILES = {"inbox": bundle(OLD), "club": bundle(OTHER)}


def test_a_changed_screen_is_made_from_the_players_files():
    how, new = recipe()
    out = screens.make("inbox", how, FILES.__getitem__)
    made, was = screens.unpack(out, "inbox"), screens.unpack(FILES["inbox"], "inbox")
    assert made.content == new and was.content == OLD
    assert (made.versions, made.file_name, made.hash) == (was.versions, was.file_name, was.hash)
    assert screens.row("inbox", out) == {"bundleName": "inbox", "crc": zlib.crc32(new), "downloadSizeByte": len(out)}
    assert int.from_bytes(out[len(HEAD) + 8:len(HEAD) + 16], "big") == len(out)  # the size the header names


def test_other_files_than_the_releases_are_refused():
    how, _ = recipe()
    with pytest.raises(SystemExit, match="bundle club is not this release's"):
        screens.make("inbox", how, {**FILES, "club": bundle(OTHER + b"!")}.__getitem__)
    with pytest.raises(SystemExit, match="did not come out as expected"):
        screens.make("inbox", {**how, "parts": how["parts"][:-1]}, FILES.__getitem__)
    for damaged in (b"nothing", FILES["inbox"][:60], FILES["inbox"][:-40]):
        with pytest.raises(SystemExit, match="bundle inbox"):
            screens.make("inbox", how, {**FILES, "inbox": damaged}.__getitem__)


def test_lz4_block_with_matches():
    assert screens.lz4_block(bytes([0x32]) + b"abc" + b"\x03\x00" + bytes([0x10]) + b"!", 10) == b"abcabcabc!"
    assert screens.lz4_block(bytes([0x1F]) + b"x" + b"\x01\x00\x05" + bytes([0x00]), 25) == b"x" * 25
    with pytest.raises(ValueError):
        screens.lz4_block(bytes([0x10]) + b"x" + b"\x05\x00", 5)


def test_the_build_puts_changed_screens_and_their_rows_into_the_apk(tmp_path):
    bundles = {"manifest": b"m" * 9, **FILES}
    files = {**set_files(bundles), "assets/.crc_seed.json": json.dumps(
        {n: [len(b), 1] for n, b in bundles.items()}).encode()}
    want = {**release(), "metadata_sha256": hashlib.sha256(files["asset_bundle_metadata.json"]).hexdigest()}
    how, new = recipe()
    rules = {"screens": {"inbox_claim_all": {"title": "t", "files": {"inbox": how}}}}
    with content_set.open_checked(make_dir(tmp_path / "c", files), want) as cs:
        before = cs.digest()
        patch.change_screens(cs, patch.Plan(), rules)
        assert cs.digest() == before  # an option turned off changes nothing
        patch.change_screens(cs, patch.Plan(screens=("inbox_claim_all",)), rules)
        got = {}
        for name, e in cs.apk_entries():
            with e.open() as f:
                got[name] = f.read()
            assert len(got[name]) == e.size
    screen = got["assets/bundles/inbox"]
    assert screens.unpack(screen, "inbox").content == new and got["assets/bundles/club"] == FILES["club"]
    assert json.loads(got["assets/arcane_content/content/v29/changed_bundles.json"]) == {"bundles": [screens.row("inbox", screen)]}
    assert "inbox" not in json.loads(got["assets/bundles/.crc_seed.json"])  # the seed is about the set's own file
    assert got["assets/arcane_content/content/v29/asset_bundle_metadata.json"] == files["asset_bundle_metadata.json"]


def test_a_server_that_does_not_know_changed_screens_is_told_apart(tmp_path):
    content = tmp_path / "src/arcane_server/content.py"
    assert not content_set.server_takes_changed(tmp_path)
    content.parent.mkdir(parents=True)
    content.write_text("x = 1\n", encoding="utf-8")
    assert not content_set.server_takes_changed(tmp_path)
    content.write_text('CHANGED_BUNDLES = "changed_bundles.json"\n', encoding="utf-8")
    assert content_set.server_takes_changed(tmp_path)


def test_every_changed_screen_has_its_library_patch():
    """The rules hold a screen for each option that has one, with the game library's set of the same name, and the
    screens' own bytes are few: the rest is copied from the player's files."""
    data = Path(__file__).resolve().parents[1] / "patchdata"
    committed = json.loads((data / "screens.json").read_text(encoding="utf-8"))
    assert set(committed) == set(patch.SCREEN_OPTIONS)
    for f in (data / "rules").glob("*.json"):
        rules = json.loads(f.read_text(encoding="utf-8"))
        assert rules["screens"] == committed and set(committed) <= set(rules["lib"])
    for rule in committed.values():
        for how in rule["files"].values():
            assert sum(len(p) // 2 for p in how["parts"] if isinstance(p, str)) < 4096
