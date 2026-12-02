"""`verify` (verify.py) and the published records (published.py), with small synthetic builds: each class of answer,
from the APK's bytes (the sha256, the signature, every entry's contents), not from what the APK says about itself."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from test_apksign import rsa_key  # noqa: F401  (fixture)

from arcane_patcher import __version__, apksign, cli, patch, published, signing, verify

PATCH_FILE = {"version": "1.2.3", "sha256": "ab" * 32, "official": True}


def _info(**change) -> bytes:
    info = {"format": 1, "tier": "standard", "product": "offline", "patcher": __version__, "patch_file": PATCH_FILE,
            "input_apk_sha256": "11" * 32, "content_sha256": "22" * 32, "signer": "community", "changed": []}
    info.update(change)
    return (json.dumps(info, indent=1, sort_keys=True) + "\n").encode()


def _apk(path: Path, key=None, info: bytes | None = None, dex: bytes = b"dex\n035\x00 code" * 50,
         manifest: bytes = b"\x03\x00\x08\x00manifest", stored_text: bool = False) -> Path:
    with open(path, "w+b") as f:
        w = apksign.ZipWriter(f)
        w.add("AndroidManifest.xml", manifest)
        w.add("classes.dex", dex)
        w.add("assets/bundles/audio_ui", b"UnityFS audio" * 100, stored=True)
        w.add("res/raw/text.txt", b"words " * 200, stored=stored_text)
        w.add(patch.BUILD_ASSET, info if info is not None else _info())
        w.finish()
    apksign.sign_apk(path, key or signing.community_key(), 24)
    return path


@pytest.fixture
def reference(tmp_path, monkeypatch):
    """A published standard offline build (its record in a release file next to nothing else)."""
    apk = _apk(tmp_path / "ref.apk")
    rec = published.record(apk)
    monkeypatch.setattr(published, "BUNDLED", tmp_path / "none.json")
    return apk, [rec]


def test_the_published_apk_is_standard(reference):
    apk, records = reference
    r = verify.verify(apk, records)
    assert r.ok and r.kind == verify.STANDARD and "sha256" in r.lines[0] and r.product == "offline"


def test_the_same_contents_in_another_zip_are_standard(tmp_path, reference):
    """Another compression (a stored entry instead of a deflated one): the file's sha256 differs, every entry's
    contents are the published ones."""
    _, records = reference
    r = verify.verify(_apk(tmp_path / "other.apk", stored_text=True), records)
    assert r.ok and "every entry's contents are the published build's" in r.lines[0]
    assert "the reference game APK" in r.lines[0]


def test_changed_code_is_listed(tmp_path, reference):
    _, records = reference
    r = verify.verify(_apk(tmp_path / "x.apk", dex=b"dex\n035\x00 other code" * 50), records)
    assert r.kind == verify.DIFFERS and any("code: 1 entries differ, e.g. classes.dex" in line for line in r.lines)


def test_another_input_differs_only_in_resources(tmp_path, reference):
    """A standard build from another game APK (a split bundle's base): its own manifest; the code and content are the
    published ones, and verify says so."""
    _, records = reference
    apk = _apk(tmp_path / "split.apk", manifest=b"\x03\x00\x08\x00split base manifest",
               info=_info(input_apk_sha256="33" * 32))
    r = verify.verify(apk, records)
    assert r.kind == verify.DIFFERS and "another game APK" in r.lines[0]
    assert any(line.startswith("  resources: 1 entries differ") for line in r.lines)
    assert "only resources differ" in r.lines[-1]


def test_custom_other_key_modified_other_version(tmp_path, reference, rsa_key):  # noqa: F811
    _, records = reference
    custom = _apk(tmp_path / "c.apk", info=_info(tier="custom", changed=["--label"]))
    assert verify.verify(custom, records).kind == verify.CUSTOM
    assert "--label" in verify.verify(custom, records).lines[0]
    own = _apk(tmp_path / "own.apk", key=rsa_key)
    assert verify.verify(own, records).kind == verify.SIGNATURE
    broken = _apk(tmp_path / "m.apk")
    data = bytearray(broken.read_bytes())
    at = data.index(b"UnityFS audio")
    data[at] ^= 1
    broken.write_bytes(bytes(data))
    assert verify.verify(broken, records).kind == verify.MODIFIED
    old = _apk(tmp_path / "old.apk", info=_info(patcher="0.4.9"))
    assert verify.verify(old, records).kind == verify.VERSION
    unknown = _apk(tmp_path / "u.apk", info=_info(patch_file={**PATCH_FILE, "sha256": "cd" * 32}))
    r = verify.verify(unknown, records)
    assert r.kind == verify.VERSION and "--published" in r.lines[0]
    with zipfile.ZipFile(tmp_path / "plain.apk", "w") as z:
        z.writestr("AndroidManifest.xml", b"x")
    apksign.sign_apk(tmp_path / "plain.apk", signing.community_key(), 24)
    assert verify.verify(tmp_path / "plain.apk", records).kind == verify.VERSION  # no record: not this patcher's


def test_published_add_writes_the_records_and_the_release_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(published, "BUNDLED", tmp_path / "published.json")
    off = _apk(tmp_path / "offline.apk")
    multi = _apk(tmp_path / "multi.apk", info=_info(product="multi"))
    asset = tmp_path / "dist" / "arcane-standard-1.2.3.json"
    assert published.main(["add", str(off), str(multi), "--asset", str(asset)]) == 0
    recs = published.load(tmp_path / "published.json")
    assert [r["product"] for r in recs] == ["offline", "multi"] and published.load(asset) == recs
    assert recs[0]["sha256"] == published.file_sha256(off) and "classes.dex" in recs[0]["entries"]
    assert "offline: sha256" in capsys.readouterr().out
    published.main(["add", str(off)])  # again: replaced, not added twice
    assert len(published.load(tmp_path / "published.json")) == 2
    custom = _apk(tmp_path / "c.apk", info=_info(tier="custom"))
    with pytest.raises(SystemExit, match="not a standard build"):
        published.record(custom)


def test_the_command_line_reads_a_release_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(published, "BUNDLED", tmp_path / "none.json")
    apk = _apk(tmp_path / "ref.apk")
    asset = tmp_path / "arcane-standard-1.2.3.json"
    asset.write_text(published.dump([published.record(apk)]), encoding="utf-8")
    assert cli.main(["verify", str(apk)]) == 1  # this program knows no record
    assert cli.main(["verify", str(apk), "--published", str(asset)]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("standard: the published offline build")


def test_the_programs_own_records_load():
    assert published.load(published.BUNDLED) is not None


def test_entry_categories():
    assert verify.category("classes3.dex") == verify.category("lib/arm64-v8a/libil2cpp.so") == "code"
    assert verify.category("assets/bundles/audio_ui") == verify.category(
        "assets/arcane_content/content/v29/gamedata/gamedata-static.bin") == "content"
    assert verify.category("AndroidManifest.xml") == verify.category("resources.arsc") == "resources"
    assert verify.category("assets/arcane_offline/runtimes") == "patcher"


def test_a_second_entry_of_one_name_differs(tmp_path, reference):
    """Android reads one entry of a name and a zip tool another: an APK with a name twice is never a standard build."""
    _, records = reference
    apk = tmp_path / "dup.apk"
    with open(apk, "w+b") as f:
        w = apksign.ZipWriter(f)
        w.add("AndroidManifest.xml", b"\x03\x00\x08\x00manifest")
        w.add("classes.dex", b"dex\n035\x00 code" * 50)
        w.add("classes.dex", b"dex\n035\x00 other" * 50)
        w.add("assets/bundles/audio_ui", b"UnityFS audio" * 100, stored=True)
        w.add("res/raw/text.txt", b"words " * 200)
        w.add(patch.BUILD_ASSET, _info())
        w.finish()
    apksign.sign_apk(apk, signing.community_key(), 24)
    r = verify.verify(apk, records)
    assert r.kind == verify.DIFFERS and any("classes.dex (again)" in line for line in r.lines)


def _with_languages(path: Path, langs: list[str], pinned: list[str]) -> Path:
    with open(path, "w+b") as f:
        w = apksign.ZipWriter(f)
        w.add("classes.dex", b"dex\n035\x00 code" * 50)
        w.add(patch.CONTENT_ASSET, json.dumps({"client": "v29", "localization_sha256": {k: "x" for k in pinned},
                                               "bundled": True}).encode())
        for lang in langs:
            w.add(f"assets/arcane_content/content/v29/localization/Loc_{lang}.txt", f"k|{lang}\n".encode())
        w.add(patch.BUILD_ASSET, _info())
        w.finish()
    apksign.sign_apk(path, signing.community_key(), 24)
    return path


def test_the_reference_languages_are_one_setting(tmp_path, monkeypatch):
    """published.REFERENCE_LANGUAGES says which content set the published sha256 values come from; record refuses a
    build that does not fit it, and the product description follows it."""
    from arcane_patcher import products

    full = _with_languages(tmp_path / "full.apk", ["English", "French"], ["English", "French"])
    english = _with_languages(tmp_path / "en.apk", ["English"], ["English", "French"])
    assert published.REFERENCE_LANGUAGES == "all"
    assert published.record(full)["sha256"]
    with pytest.raises(SystemExit, match="every language of the release"):
        published.record(english)
    assert "every language of the release" in products.product("offline").sha256
    monkeypatch.setattr(published, "REFERENCE_LANGUAGES", "english")
    assert published.record(english)["sha256"]
    with pytest.raises(SystemExit, match="only language is English"):
        published.record(full)


def test_other_languages_are_named_as_localization(tmp_path, monkeypatch):
    monkeypatch.setattr(published, "BUNDLED", tmp_path / "none.json")
    records = [published.record(_with_languages(tmp_path / "full.apk", ["English", "French"], ["English", "French"]))]
    r = verify.verify(_with_languages(tmp_path / "en.apk", ["English"], ["English", "French"]), records)
    assert r.kind == verify.DIFFERS and any(line.startswith("  localization: 1 entries") for line in r.lines)
    assert "only localization differs" in r.lines[-1]
