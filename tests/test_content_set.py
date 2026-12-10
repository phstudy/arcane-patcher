"""content_set.py and `build offline --content`: the player's content set built into the offline APK. A small synthetic
set stands in for the real one (no client files in the repository)."""

import hashlib
import json
import re
import struct
import subprocess
import io
import zipfile
from pathlib import Path

import pytest
from test_apksign import APKSIGNER, KEYTOOL, ZIPALIGN, _make_apk, _verify, rsa_key  # noqa: F401  (rsa_key: fixture)

from arcane_patcher import apksign, content_set, patch
from arcane_patcher.content_set import BUNDLE_ROOT, CONTENT_ROOT, INCLUDED_MANIFEST

CLIENT = "v29"
GAMEDATA = b"gamedata bytes"
# names with a space and non-ASCII letters: the APK's zip names and (below API 24) its v1 manifest must carry them
BUNDLES = {"manifest": b"UnityFS manifest " * 40, "audio_ui": b"UnityFS audio " * 300,
           "env one": b"UnityFS env " * 200, "icons_été": b"UnityFS icons " * 100}


def release() -> dict:
    return {"client": CLIENT, "gamedata_sha256": hashlib.sha256(GAMEDATA).hexdigest(),
            "metadata_sha256": hashlib.sha256(set_files()["asset_bundle_metadata.json"]).hexdigest(),
            "localization_sha256": {"English": hashlib.sha256(b"k|v\n").hexdigest(),
                                    "German": hashlib.sha256(b"k|w\n").hexdigest(), "French": "an older version"}}


def set_files(bundles: dict[str, bytes] = BUNDLES) -> dict[str, bytes]:
    meta = {"bundleInfo": [{"bundleName": n, "downloadSizeByte": len(b)} for n, b in bundles.items()]}
    files = {"asset_bundle_metadata.json": json.dumps(meta).encode(), "gamedata/gamedata-static.bin": GAMEDATA,
             "gamedata/gamedata-static.json": b"{}", "localization/Loc_English.txt": b"k|v\n",
             "localization/Loc_German.txt": b"k|w\n", "localization/Loc_French.txt": b"k|old\n",
             "assets/.crc_seed.json": json.dumps(SEED).encode()}
    files.update({f"assets/{n}": b for n, b in bundles.items()})
    return files


# the CRC seed as the server's data_zip writes it, with an entry of a bundle not in the list and one whose size is wrong
SEED = {"env one": [1, 7], "audio_ui": [len(BUNDLES["audio_ui"]), 3], "gone": [5, 9]}
SEED_IN_THE_APK = b'{"audio_ui":[4200,3]}'  # one form: listed bundles of the right size, sorted, compact
# files a folder or zip may also hold, which are not the set's: left out of the APK
STRAYS = {".DS_Store": b"x", "assets/.crc_cache.json": b"{}", "notes.txt": b"mine", "localization/readme.md": b"x"}


def make_zip(path: Path, files: dict[str, bytes] | None = None, client: str = CLIENT) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for rel, data in (files or set_files()).items():
            z.writestr(f"content/{client}/{rel}", data,
                       zipfile.ZIP_STORED if rel.startswith("assets/") else zipfile.ZIP_DEFLATED)
    return path


def make_dir(path: Path, files: dict[str, bytes] | None = None) -> Path:
    for rel, data in (files or set_files()).items():
        p = path / "content" / CLIENT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return path


@pytest.mark.parametrize("kind", ["zip", "dir"])
def test_a_zip_or_a_folder(tmp_path, kind):
    files = {**set_files(), **STRAYS}
    src = make_zip(tmp_path / "c.zip", files) if kind == "zip" else make_dir(tmp_path / "c", files)
    with content_set.open_checked(src, release()) as cs:
        got = {name: (e.stored, e.open().read()) for name, e in cs.apk_entries()}
    files = set_files()
    files["assets/.crc_seed.json"] = SEED_IN_THE_APK
    del files["localization/Loc_French.txt"]  # not the release's version: left out
    want = {BUNDLE_ROOT + rel.removeprefix("assets/"): (True, data) for rel, data in files.items()
            if rel.startswith("assets/")}
    want[BUNDLE_ROOT + INCLUDED_MANIFEST] = (True, BUNDLES["manifest"])  # the set's manifest, unchanged
    want.update({f"{CONTENT_ROOT}content/{CLIENT}/{rel}": (False, data) for rel, data in files.items()
                 if not rel.startswith("assets/")})
    assert got == want


def test_only_the_releases_localization_goes_in(tmp_path):
    """A Loc file of another version than the pinned one is left out and named (the server and the proxy would serve
    that language in English anyway); an English file that is not the release's is refused (everything falls back
    to it)."""
    with content_set.open_checked(make_zip(tmp_path / "c.zip"), release()) as cs:
        names = [n for n, _ in cs.apk_entries() if "/localization/" in n]
        assert [n.rsplit("/", 1)[1] for n in names] == ["Loc_English.txt", "Loc_German.txt"]
        assert cs.left_out_languages() == ["Loc_French.txt"]
    files = set_files()
    files["localization/Loc_English.txt"] = b"k|edited\n"
    with pytest.raises(SystemExit, match="Loc_English.txt is not this release's"):
        content_set.open_checked(make_zip(tmp_path / "e.zip", files), release())


@pytest.mark.parametrize("change, expect", [
    (lambda f: f.pop("assets/audio_ui"), "1 of 4 bundles missing"),
    (lambda f: f.update({"assets/audio_ui": b"short"}), "1 bundles differ in size"),
    (lambda f: f.update({"gamedata/gamedata-static.bin": b"other"}), "gamedata-static.bin is not this release's"),
    (lambda f: f.update({"asset_bundle_metadata.json": b'{"bundleInfo": []}'}), "lists no bundles"),
    (lambda f: f.pop("localization/Loc_English.txt"), "missing content/v29/localization/Loc_English.txt"),
    (lambda f: f.pop("assets/manifest"), "missing content/v29/assets/manifest"),
])
def test_a_set_that_is_not_the_release_is_refused(tmp_path, change, expect):
    files = set_files()
    change(files)
    with pytest.raises(SystemExit, match=re.escape(expect)):
        content_set.open_checked(make_zip(tmp_path / "c.zip", files), release())


def test_another_release_or_no_set(tmp_path):
    with pytest.raises(SystemExit, match="holds no content set content/v29/"):
        content_set.open_checked(make_zip(tmp_path / "c.zip", client="v27"), release())
    with pytest.raises(SystemExit, match="not found"):
        content_set.open_checked(tmp_path / "nothing.zip", release())
    (tmp_path / "text.zip").write_text("no zip", encoding="utf-8")
    with pytest.raises(SystemExit, match="not a zip file"):
        content_set.open_checked(tmp_path / "text.zip", release())


def test_too_large_for_an_apk(tmp_path):
    with content_set.open_checked(make_zip(tmp_path / "c.zip"), release()) as cs:
        assert content_set.too_large(100 << 20, 3000, cs) == ""
        assert "under 4 GiB" in content_set.too_large(4 << 30, 3000, cs)
        assert "65535 files" in content_set.too_large(100 << 20, 65_500, cs)


def test_launcher_and_server_markers_follow_the_sources():
    """The kit check looks for the class both launchers read the set with, the server check for the setting the offline
    launcher passes, and the APK places the launchers name are the ones the patcher writes: one name each."""
    android = Path(patch.__file__).parent / "android"
    app_content = (android / "common/java/arcane/content/AppContent.java").read_text(encoding="utf-8")
    offline = (android / "offline/java/arcane/offline/OfflineServer.java").read_text(encoding="utf-8")
    assert content_set.LAUNCHER_MARKER == b"Larcane/content/AppContent;"
    assert f'"{content_set.SERVER_MARKER}"' in offline
    roots = dict(re.findall(r'public static final String (SET_ROOT|BUNDLES) = "([^"]+)";', app_content))
    assert "assets/" + roots["SET_ROOT"] == CONTENT_ROOT and "assets/" + roots["BUNDLES"] == BUNDLE_ROOT
    assert content_set.launcher_supports(b"..." + content_set.LAUNCHER_MARKER + b"...")
    assert not content_set.launcher_supports(b"an older launcher")
    assert content_set.IMPORT_MARKER == b"Larcane/content/DataImport;"
    assert (android / "common/java/arcane/content/DataImport.java").is_file()
    assert content_set.import_supported(b"..." + content_set.IMPORT_MARKER) and not content_set.import_supported(b"x")


def test_the_launcher_learns_from_the_apk_whether_it_carries_the_set():
    """content.json "bundled": true exactly when the APK carries the set (AppContent.isBundled reads that key)."""
    app_content = (Path(patch.__file__).parent / "android/common/java/arcane/content/AppContent.java").read_text(
        encoding="utf-8")
    assert 'optBoolean("bundled", false)' in app_content
    assert json.loads(patch.content_json(release(), True))["bundled"] is True
    assert "bundled" not in json.loads(patch.content_json(release(), False))


def _input_apk(path: Path) -> Path:
    """An input APK that ships a few bundles in assets/bundles, one of them also in the set."""
    _make_apk(path)
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("assets/bundles/audio_ui", b"UnityFS older audio", zipfile.ZIP_STORED)
        z.writestr("assets/bundles/audio_ui.manifest", b"text", zipfile.ZIP_DEFLATED)
        z.writestr("assets/bundles/included_manifest", b"UnityFS the app's own list", zipfile.ZIP_STORED)
        z.writestr("assets/bundles/only_in_the_app", b"UnityFS kept", zipfile.ZIP_STORED)
    return path


class _Signer:
    def __init__(self, key):
        self.key = key

    def sign(self, apk, min_sdk):
        apksign.sign_apk(apk, self.key, min_sdk)


def _repack(tmp_path, key, content, min_sdk=24, name="out.apk"):
    out = tmp_path / name
    patch.repack(_input_apk(tmp_path / "in.apk"), out, _Signer(key), tmp_path, False, "", None, b"",
                 patch.Plan((), (), ()), {}, min_sdk=min_sdk, content=content)
    return out


def _data_start(f, info: zipfile.ZipInfo) -> int:
    f.seek(info.header_offset)
    nlen, xlen = struct.unpack("<HH", f.read(30)[26:30])
    return info.header_offset + 30 + nlen + xlen


@pytest.mark.parametrize("min_sdk", [21, 24])
def test_apk_with_the_set(tmp_path, rsa_key, min_sdk):  # noqa: F811
    with content_set.open_checked(make_zip(tmp_path / "c.zip"), release()) as cs:
        apk = _repack(tmp_path, rsa_key, cs, min_sdk)
        expected = {name: (e.stored, e.open().read()) for name, e in cs.apk_entries()}
    with zipfile.ZipFile(apk) as z, open(apk, "rb") as f:
        names = z.namelist()
        assert len(names) == len(set(names))  # the set's files replace the input's of the same name
        for name, (stored, data) in expected.items():
            info = z.getinfo(name)
            assert z.read(info) == data, name
            if stored:
                assert info.compress_type == zipfile.ZIP_STORED and _data_start(f, info) % 4 == 0, name
            else:
                assert info.compress_type == zipfile.ZIP_DEFLATED, name
        assert z.read(BUNDLE_ROOT + "audio_ui") == BUNDLES["audio_ui"]  # the set's version, not the app's
        assert z.read(BUNDLE_ROOT + INCLUDED_MANIFEST) == BUNDLES["manifest"]
        assert z.read(BUNDLE_ROOT + "only_in_the_app") == b"UnityFS kept"
        assert z.read(BUNDLE_ROOT + "audio_ui.manifest") == b"text"
    if APKSIGNER is not None and KEYTOOL is not None:
        _verify(apk, min_sdk)
    if ZIPALIGN is not None:
        assert subprocess.run([str(ZIPALIGN), "-c", "-p", "4", str(apk)], capture_output=True).returncode == 0


def test_apk_without_a_set_is_unchanged(tmp_path, rsa_key):  # noqa: F811
    apk = _repack(tmp_path, rsa_key, None)
    with zipfile.ZipFile(apk) as z, zipfile.ZipFile(tmp_path / "in.apk") as src:
        assert not [n for n in z.namelist() if n.startswith(CONTENT_ROOT)]
        bundles = sorted(n for n in src.namelist() if n.startswith(BUNDLE_ROOT))
        assert sorted(n for n in z.namelist() if n.startswith(BUNDLE_ROOT)) == bundles
        assert all(z.read(n) == src.read(n) for n in bundles)


def test_both_variants_need_the_set_and_a_launcher_that_reads_it(tmp_path, monkeypatch, patch_file):
    monkeypatch.setattr(patch, "read_inputs", lambda apk: patch.Inputs(Path(apk), []))
    monkeypatch.setattr(patch, "build_rules", lambda inputs, pf: (b"", {"client": "x", "lib": {}, "dex": {}, "assets": {}}))
    monkeypatch.setattr(patch, "check_plan", lambda plan, rules: None)
    monkeypatch.setattr(patch, "input_package", lambda inputs: "com.example.game")
    monkeypatch.setattr(patch, "Signer", lambda key: object())
    c = make_zip(tmp_path / "c.zip")
    for variant in ("offline", "multi"):
        with pytest.raises(SystemExit, match="--content is required"):
            patch.patch(tmp_path / "game.apk", tmp_path / "o.apk", variant, env={}, patch_file=patch_file)
        # the test patch file's stand-in kit has no launcher that reads the set from the APK, nor one that imports it
        with pytest.raises(SystemExit, match="cannot read the content set from the APK"):
            patch.patch(tmp_path / "game.apk", tmp_path / "o.apk", variant, env={}, patch_file=patch_file, content=c)
        with pytest.raises(SystemExit, match="cannot import the content set on the phone"):
            patch.patch(tmp_path / "game.apk", tmp_path / "o.apk", variant, env={}, patch_file=patch_file,
                        import_on_phone=True)
        with pytest.raises(SystemExit, match="exclude each other"):
            patch.patch(tmp_path / "game.apk", tmp_path / "o.apk", variant, env={}, patch_file=patch_file,
                        import_on_phone=True, content=c)
    assert not (tmp_path / "o.apk").exists()


def test_doctor_checks_the_set(tmp_path, monkeypatch, patch_file):
    from arcane_patcher import doctor

    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    monkeypatch.setattr(type(patch_file), "content", property(lambda pf: release()))
    found = {c.name: c for c in doctor.checks("offline", content=make_zip(tmp_path / "c.zip"), env={})}
    assert found["content set"].ok
    assert not found["content set: launcher"].ok  # the stand-in kit
    found = {c.name: c for c in doctor.checks("offline", content=tmp_path / "missing.zip", env={})}
    assert not found["content set"].ok and "content set of this release" in found["content set"].hint
    found = {c.name: c for c in doctor.checks("multi", content=make_zip(tmp_path / "c.zip"), env={})}
    assert found["content set"].ok and not found["content set: launcher"].ok
    for variant in ("offline", "multi"):
        found = {c.name: c for c in doctor.checks(variant, env={})}
        assert not found["content set"].ok and "--content" in found["content set"].detail


def test_server_support_is_read_from_the_release(tmp_path):
    rel = tmp_path / "server.zip"
    with zipfile.ZipFile(rel, "w") as z:
        z.writestr(content_set.SERVER_CONFIG, 'os.environ.get("ARCANE_CONTENT_ZIP_BUNDLES")')
    old = tmp_path / "old.zip"
    with zipfile.ZipFile(old, "w") as z:
        z.writestr(content_set.SERVER_CONFIG, "nothing")
    assert content_set.server_zip_supports(rel) and not content_set.server_zip_supports(old)
    # the release a patch file holds, read into memory (doctor's check of the patch file's server)
    assert content_set.server_zip_supports(io.BytesIO(rel.read_bytes()))
    assert not content_set.server_zip_supports(io.BytesIO(old.read_bytes()))
    (tmp_path / "src/arcane_server").mkdir(parents=True)
    (tmp_path / content_set.SERVER_CONFIG).write_text("ARCANE_CONTENT_ZIP_BUNDLES", encoding="utf-8")
    assert content_set.server_supports(tmp_path)


def test_cli_and_window_pass_the_set(tmp_path, monkeypatch):
    from arcane_patcher import cli, gui

    seen = {}
    monkeypatch.setattr(patch, "patch", lambda *a, **k: seen.update(kw=k))
    monkeypatch.setattr(cli, "_doctor", lambda a: [])
    cli.main(["build", "offline", "--apk", "a", "--out", "o", "--content", "c.zip"])
    assert seen["kw"]["content"] == Path("c.zip")
    with pytest.raises(SystemExit):  # required
        cli.main(["build", "offline", "--apk", "a", "--out", "o"])
    for variant in ("offline", "multi"):
        args = gui.build_command(gui.Form(variant=variant, values={"apk": "/x/a.apk", "content": "/x/c.zip"}))
        assert Path(args[args.index("--content") + 1]) == Path("/x/c.zip")
