"""A standard build's bytes do not depend on the computer: the same inputs give the same APK on Linux, macOS and
Windows (the release workflow runs the tests on each). Small synthetic inputs stand in for the game (no client files
in the repository) and go through the parts of a build where a platform could make a difference: the zip writing
(entries copied raw, entries written with the pinned deflate, alignment, the content set), the signature with the
community key, and the offline payload (the precompiled server and Python home).

The expected sha256 values below were made by this code; a platform that gives other bytes fails here. When a change
of the build changes them on purpose, update them (from any platform) in the same commit."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest

from arcane_patcher import apksign, content_set, offline, patch, signing

APK_SHA256 = "978fc53330bf23b3602297e38e6210740d191eb255d75da2a9c71322d4490884"
PAYLOAD_SHA256 = {"3.14": "b71b149bee21c4e5a0664cefc4f52905a7e6c29e7df4a6b2858a3a62b24e320f"}  # per CPython minor version of the runtime (its bytecode)


def _input_apk(path: Path) -> Path:
    """An input APK written byte for byte the same everywhere (its deflated entries with the pinned deflate)."""
    with open(path, "w+b") as f:
        w = apksign.ZipWriter(f)
        w.add("AndroidManifest.xml", b"\x03\x00\x08\x00" + bytes(range(256)) * 8)
        w.add("classes.dex", b"dex\n035\x00" + bytes(range(256)) * 64)
        w.add("resources.arsc", b"\x02\x00\x0c\x00" + bytes(300), stored=True)
        w.add("assets/bin/Data/0123", b"x" * 64 + _bootstrap(), stored=True)
        w.add("assets/unchanged.txt", b"the same words again and again " * 50)
        w.add("lib/arm64-v8a/libgame.so", b"\x7fELF" + bytes(5000), stored=True)
        w.add(patch.NSC_ENTRY, b"\x03\x00\x08\x00old")
        w.add("META-INF/OLD.RSA", b"old signature")
        w.finish()
    return path


def _bootstrap() -> bytes:
    text = json.dumps({"client_version": "x", "service_url": "https://old.example.invalid/",
                       "server_maintenance_url": "https://old.example.invalid/status/maintenance.json",
                       "default_log_level": "info"}, indent=4)
    raw = text.encode()
    return len(raw).to_bytes(4, "little") + raw


def _content(path: Path) -> Path:
    bundles = {"manifest": b"UnityFS manifest " * 30, "audio_ui": b"UnityFS audio " * 200}
    meta = {"bundleInfo": [{"bundleName": n, "downloadSizeByte": len(b), "crc": 1} for n, b in bundles.items()]}
    files = {"asset_bundle_metadata.json": json.dumps(meta).encode(), "gamedata/gamedata-static.bin": b"gamedata",
             "gamedata/gamedata-static.json": b"{}" * 500, "localization/Loc_English.txt": b"k|v\n" * 300,
             "assets/.crc_seed.json": json.dumps({"audio_ui": [len(bundles["audio_ui"]), 7]}).encode(),
             **{f"assets/{n}": b for n, b in bundles.items()}}
    for rel, data in files.items():
        p = path / "content" / "v29" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return path


class _Signer:
    community = True

    def sign(self, apk, min_sdk):
        apksign.sign_apk(apk, signing.community_key(), min_sdk)


def test_the_same_apk_on_every_platform(tmp_path):
    src = _input_apk(tmp_path / "in.apk")
    cs = content_set.ContentSet(_content(tmp_path / "c"), "v29")
    out = tmp_path / "out.apk"
    extra = {"classes.dex": b"dex\n035\x00 patched " * 100, "assets/arcane_offline/payload.zip": b"PK stand-in",
             "assets/arcane_build.json": b'{"tier": "standard"}\n'}
    assert patch.repack(src, out, _Signer(), tmp_path, True, "http://127.0.0.1:28080", None, b"\x03\x00\x08\x00nsc",
                        patch.Plan(), {}, extra=extra, version_code=None, min_sdk=24, content=cs)
    cs.close()
    apksign.verify_v2(out)
    got = hashlib.sha256(out.read_bytes()).hexdigest()
    assert got == APK_SHA256, f"this platform builds other bytes: {got}"


@pytest.fixture
def runtime(tmp_path):
    """A stand-in CPython for Android (a few stdlib modules) for two ABIs, and a server release tree."""
    prefixes = {}
    for abi in ("arm64", "x86_64"):
        lib = tmp_path / f"py-{abi}" / "lib" / "python3.14"
        (lib / "json").mkdir(parents=True)
        (lib / "os.py").write_text("import sys\nSEP = '/'\n\ndef join(*p):\n    return SEP.join(p)\n", encoding="utf-8", newline="\n")
        (lib / "json" / "__init__.py").write_text("from .decoder import load\n", encoding="utf-8", newline="\n")
        (lib / "json" / "decoder.py").write_text("def load(f):\n    return {'a': [1, 2.5, None]}\n", encoding="utf-8", newline="\n")
        (lib / "lib-dynload").mkdir()
        (lib / "lib-dynload" / f"_ssl.cpython-314-{abi}-linux-android.so").write_bytes(abi.encode() * 100)
        prefixes[abi] = tmp_path / f"py-{abi}"
    server = tmp_path / "server"
    (server / "src" / "arcane_server").mkdir(parents=True)
    (server / "src" / "arcane_server" / "__main__.py").write_text(
        "import json\n\n\nasync def main(port: int = 18080) -> None:\n    print(f'serving on {port}')\n",
        encoding="utf-8", newline="\n")
    (server / "content").mkdir()
    (server / "content" / "stores.json").write_text('{"packs": [1, 2, 3]}\n', encoding="utf-8", newline="\n")
    (server / "proto").mkdir()
    (server / "proto" / "game.proto").write_text('syntax = "proto3";\n', encoding="utf-8", newline="\n")
    # the fixed sha256 below is of these bytes: write_text would turn each \n into \r\n on Windows
    written = [f for f in tmp_path.rglob("*") if f.is_file()]
    assert not [f for f in written if b"\r" in f.read_bytes()], "write the fixture's text with newline=\"\\n\""
    return prefixes, server


class _PatchFile:
    runtime = {"python": "3.14", "wheels": []}

    def kit(self, name: str) -> bytes:
        abi = name.split("/")[0]
        return apksign.write_zip([(f"lz4/_block.cpython-314-{abi}-linux-android.so", abi.encode() * 50)])


def test_the_same_payload_on_every_platform(tmp_path, runtime, monkeypatch):
    """The offline server's payload: the Python home and the server, precompiled for the runtime's CPython (here or
    with `uv python find`), zipped with the pinned deflate."""
    if not (offline.sys.version_info[:2] == (3, 14) or shutil.which("uv")):
        pytest.skip("no CPython 3.14 to precompile with")
    try:
        offline.host_python("3.14") if offline.sys.version_info[:2] != (3, 14) else None
    except SystemExit:
        pytest.skip("no CPython 3.14 to precompile with")
    prefixes, server = runtime
    payload = offline.build_payload(prefixes, tmp_path / "stage", "com.example.game.offline", server, _PatchFile())
    got = hashlib.sha256(payload).hexdigest()
    import zipfile

    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        names = z.namelist()
    assert "app/src/arcane_server/__pycache__/__main__.cpython-314.pyc" in names, names
    assert got == PAYLOAD_SHA256["3.14"], f"this platform builds another payload: {got}"


def test_no_platform_zlib_in_what_a_build_writes():
    """Every zip a build writes goes through apksign.ZipWriter (the pinned deflate): the modules that make the APK
    open no zip for writing and call no zlib compressor."""
    import inspect
    import re

    for module in (patch, offline, content_set):
        text = inspect.getsource(module)
        assert not re.search(r"ZipFile\([^)]*,\s*[\"'][wax]", text), module.__name__
        assert "zlib.compress" not in text and "compressobj" not in text, module.__name__


def test_a_pyc_does_not_depend_on_what_the_compiling_process_imported(tmp_path):
    """marshal writes a back-reference for a string the process had already interned: typing's source, compiled in a
    process that imported typing and in one that did not, gave other bytes (and so did ctypes on macOS, where
    truststore imports it). precompile interns every string constant first."""
    import subprocess
    import sys

    from arcane_patcher import precompile

    script = ("import sys, typing, ctypes, json; sys.path.insert(0, sys.argv[1]); import precompile, sysconfig, "
              "pathlib; lib = pathlib.Path(sysconfig.get_paths()['stdlib']); "
              "sys.stdout.buffer.write(b''.join(precompile.pyc_bytes((lib / n).read_bytes(), '/x/' + n) "
              "for n in ('typing.py', 'ctypes/__init__.py', 'json/decoder.py')))")
    fresh = script.replace("import sys, typing, ctypes, json;", "import sys;")
    src = str(Path(precompile.__file__).parent)
    run = lambda code: subprocess.run([sys.executable, "-I", "-c", code, src], check=True,  # noqa: E731
                                      capture_output=True).stdout
    assert run(script) == run(fresh)
