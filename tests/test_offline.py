"""offline.py: the server embedded in the offline variant comes from the patch file (release.py packs the release
pinned in emulator.lock, sha256-checked), or from --emulator-zip / --server-dir; without one the build stops before
anything is built. No network: downloads are local files."""

import hashlib
import io
import json
import marshal
import ssl
import sys
import zipfile
from pathlib import Path

import pytest

from arcane_patcher import content_set, kit, offline, patch


class _NoSet:
    """A checked content set that is never read (the build stops before it)."""

    def total_size(self) -> int:
        return 0

    def close(self) -> None:
        pass

    def left_out_languages(self) -> list[str]:
        return []


def _release_zip(path: Path, marker: str = "1", engine_host: bool = True) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        if engine_host:  # the x86_64 runtime's battle engine host (kit.ServerAbi.cas_jit_member)
            z.writestr("native/android-x64/cas_jit", f"cas_jit {marker}")
        z.writestr("src/arcane_server/__init__.py", "")
        z.writestr("src/arcane_server/__main__.py", f"# release {marker}\n")
        z.writestr("src/arcane_server/__pycache__/x.cpython-314.pyc", b"stale")
        z.writestr("content/clients/v29.json", "{}")
        z.writestr("content/.content_validated.json", "{}")
        z.writestr("proto/serverproto.proto", 'syntax = "proto3";\n')
    return path


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("ARCANE_CACHE", str(tmp_path / "cache"))
    return tmp_path / "cache"


def _pf_with_server(tmp_path, rel: Path):
    from conftest import make_patch_file, keys_for_tests

    from arcane_patcher import patchfile

    return patchfile.PatchFile.open(make_patch_file(tmp_path / "pf", server_zip=rel), keys=keys_for_tests())


def test_offline_uses_the_patch_files_server(tmp_path, monkeypatch):
    rel = _release_zip(tmp_path / "arcane-server-0.1.0.zip")
    pf = _pf_with_server(tmp_path, rel)
    assert pf.server == "server/arcane-server-0.1.0.zip"
    rel.unlink()  # it comes from the patch file

    def no_download(*a, **k):
        raise AssertionError("downloaded")

    monkeypatch.setattr(offline, "fetch", no_download)
    src = offline.server_source(tmp_path / "w1", pf=pf)
    assert (src / "src/arcane_server/__main__.py").read_text(encoding="utf-8") == "# release 1\n"
    assert (src / "content/clients/v29.json").is_file() and (src / "proto/serverproto.proto").is_file()
    assert not (src / "src/arcane_server/__pycache__").exists() and not (src / "content/.content_validated.json").exists()
    assert offline.embedded_version(src) == "0.1.0"  # from the release's name in the patch file
    assert offline.cas_jit_host(src, kit.SERVER_ABIS["x86_64"]) == b"cas_jit 1"


def test_a_server_without_the_engine_host_names_what_is_needed(tmp_path):
    """The x86_64 runtime's battle engine host comes from the server release (the APK's copy is the one that runs):
    a release without it, or a checkout that has not built it, stops the build saying what to use instead."""
    old = _release_zip(tmp_path / "arcane-server-android-0.12.1.zip", engine_host=False)
    with pytest.raises(SystemExit, match=r"release 0\.12\.1 has no native/android-x64/cas_jit .*release later than "
                                         + offline.LAST_SERVER_WITHOUT_ENGINE_HOSTS.replace(".", r"\.")):
        offline.server_source(tmp_path / "w1", emulator_zip=old)
    checkout = tmp_path / "server"
    with zipfile.ZipFile(old) as z:
        z.extractall(checkout)
    with pytest.raises(SystemExit, match=r"build\.py host --android x86_64"):
        offline.server_source(tmp_path / "w2", server_dir=checkout)
    _checkout_engine_host(checkout)
    assert offline.cas_jit_host(offline.server_source(tmp_path / "w3", server_dir=checkout),
                                kit.SERVER_ABIS["x86_64"]) == b"built cas_jit"


def _checkout_engine_host(checkout: Path) -> None:
    """A server checkout's built x86_64 engine host (arcane-server native/cas_jit/build.py host --android x86_64)."""
    f = checkout / "native/cas_jit/out/android-x64/cas_jit"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"built cas_jit")


def test_patch_file_without_a_server_says_so(tmp_path, patch_file):
    assert patch_file.server is None
    with pytest.raises(SystemExit, match="holds no server release.*--emulator-zip PATH.*--server-dir PATH"):
        offline.server_source(tmp_path / "w", pf=patch_file)


def test_offline_build_without_a_server_stops_before_building(tmp_path, monkeypatch, patch_file):
    monkeypatch.setattr(patch, "read_inputs", lambda apk: patch.Inputs(Path(apk), []))
    monkeypatch.setattr(patch, "build_rules", lambda inputs, pf: (b"", {"client": "x", "lib": {"local_battles": {},
                                                                       "publisher_services": {}},
                                                                       "dex": {"analytics_upload": {}, "third_party": {}},
                                                                       "assets": {"unity_services": {}}}))
    monkeypatch.setattr(patch, "input_package", lambda inputs: "com.example.game")

    def no_build(*a, **k):
        raise AssertionError("the build started")

    monkeypatch.setattr(patch, "compile_nsc", no_build)
    monkeypatch.setattr(patch, "Signer", lambda key: object())  # the key is signing's test
    out = tmp_path / "out" / "offline.apk"
    monkeypatch.setattr(content_set, "launcher_supports", lambda dex: True)  # the stand-in kit
    monkeypatch.setattr(content_set, "open_checked", lambda path, release: _NoSet())
    monkeypatch.setattr(content_set, "too_large", lambda *a: "")
    with zipfile.ZipFile(tmp_path / "game.apk", "w") as z:  # read for its size and file count
        z.writestr("classes.dex", b"")
    with pytest.raises(SystemExit, match="holds no server release"):
        patch.patch(tmp_path / "game.apk", out, "offline", None, None, env={}, patch_file=patch_file,
                    content=tmp_path / "c.zip",
                    skip_consent=False, guest_login=False, ad_rewards=False, skip_rate_prompt=False,
                    store_timers=False, redeem_code=False, squad_count=False, exchange_packs=False,
                    inbox_claim_all=False, name_filter=False)
    assert not out.parent.exists()


def test_release_server_pin(tmp_path, cache):
    """release.py --pinned-server: emulator.lock's pin, sha256-checked (a mismatch is an error, nothing cached)."""
    rel = _release_zip(tmp_path / "release.zip")
    sha = hashlib.sha256(rel.read_bytes()).hexdigest()
    lock = tmp_path / "emulator.lock"
    lock.write_text(json.dumps({"version": "0.1.0", "url": rel.as_uri(), "sha256": sha}), encoding="utf-8")
    pin = offline.read_lock(lock)
    assert offline.fetch(pin.url, pin.sha256).read_bytes() == rel.read_bytes()
    other = _release_zip(tmp_path / "other.zip", "2")
    with pytest.raises(SystemExit, match="sha256 mismatch"):
        offline.fetch(other.as_uri(), sha, "other-0.2.0.zip")
    assert not any("0.2.0" in p.name for p in cache.iterdir())


def test_repository_lock_has_the_pin_fields():
    pin = offline.read_lock()
    assert set(json.loads(offline.LOCK.read_text(encoding="utf-8"))) == {"version", "url", "sha256"}
    assert (pin.url == "") == (pin.sha256 == "")


def test_server_dir_override(tmp_path, monkeypatch):
    """--server-dir: a server checkout (src/arcane_server, content/, proto/) is used as is; nothing is downloaded."""
    def no_download(*a, **k):
        raise AssertionError("downloaded")

    monkeypatch.setattr(offline, "fetch", no_download)
    checkout = tmp_path / "server"
    (checkout / "src/arcane_server").mkdir(parents=True)
    (checkout / "src/arcane_server/__init__.py").write_text("", encoding="utf-8")
    (checkout / "src/arcane_server/__main__.py").write_text("# checkout\n", encoding="utf-8")
    (checkout / "content").mkdir()
    (checkout / "content/a.json").write_text("{}", encoding="utf-8")
    (checkout / "proto").mkdir()
    _checkout_engine_host(checkout)
    src = offline.server_source(tmp_path / "w", server_dir=checkout)
    assert (src / "src/arcane_server/__main__.py").read_text(encoding="utf-8") == "# checkout\n" and (src / "content/a.json").is_file()
    # a release zip given as --emulator-zip (development: not checked against the lock)
    rel = _release_zip(tmp_path / "rel.zip")
    assert (offline.server_source(tmp_path / "w3", emulator_zip=rel) / "src/arcane_server").is_dir()
    # versions: a checkout's pyproject.toml, a release zip's name; else unknown ("0": any published server is newer)
    assert offline.embedded_version(src) == offline.embedded_version(tmp_path / "w3" / "server") == "0"
    (checkout / "pyproject.toml").write_text('[project]\nname = "arcane-server"\nversion = "0.3.2"\n', encoding="utf-8")
    assert offline.embedded_version(offline.server_source(tmp_path / "w6", server_dir=checkout)) == "0.3.2"
    named = _release_zip(tmp_path / "arcane-server-android-0.3.3.zip")
    assert offline.embedded_version(offline.server_source(tmp_path / "w7", emulator_zip=named)) == "0.3.3"
    # the zip's layout without src/ is not a release
    flat = tmp_path / "flat"
    (flat / "arcane_server").mkdir(parents=True)
    (flat / "arcane_server/__main__.py").write_text("", encoding="utf-8")
    (flat / "content").mkdir()
    (flat / "proto").mkdir()
    with pytest.raises(SystemExit, match="not a server release"):
        offline.server_source(tmp_path / "w5", server_dir=flat)
    with pytest.raises(SystemExit, match="not a server release"):
        offline.server_source(tmp_path / "w4", server_dir=tmp_path / "w")


def test_payload_pins_every_download():
    """Every download of the offline runtime and the kit is pinned by sha256; the payload's Python packages are pure
    wheels."""
    from arcane_patcher import kit

    rt = kit.runtime()
    pins = [*((p["url"], p["sha256"]) for p in rt["cpython_android"].values()),
            *((w["url"], w["sha256"]) for w in rt["wheels"]), kit.LZ4_SDIST, kit.PROTOBUF_SDIST, kit.ZXING_CORE]
    for url, sha in pins:
        assert url.startswith("https://") and len(sha) == 64 and int(sha, 16) >= 0
    assert all(w["url"].endswith("-none-any.whl") for w in rt["wheels"])
    for pin in rt["cpython_android"].values():
        assert f"/python-{rt['python']}." in pin["url"]
    assert offline.device_root("com.example.game.offline") == "/data/user/0/com.example.game.offline/files/arcane_offline/root"


def test_downloads_trust_the_operating_systems_certificates():
    """The packaged Python carries no CA bundle: a fresh Mac refused every HTTPS download until the system's trust
    store was used."""
    import truststore

    from arcane_patcher import offline
    ctx = offline.tls_context()
    assert isinstance(ctx, truststore.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


# --- the server runtimes (kit.SERVER_ABIS) -----------------------------------------------------------------------


def test_every_server_abi_has_its_cpython_pin_and_kit_files():
    """kit.SERVER_ABIS is the one list: the runtime pins one CPython for Android per entry (python.org's build for that
    CPU, the same version for all), the kit holds the interpreter and the native modules per entry, and each entry's
    files in the APK have their own names (arm64 keeps the plain ones)."""
    from arcane_patcher import kit

    rt = kit.runtime()
    assert set(rt["cpython_android"]) == set(kit.SERVER_ABIS) and list(kit.SERVER_ABIS)[0] == "arm64"
    for name, abi in kit.SERVER_ABIS.items():
        url = rt["cpython_android"][name]["url"]
        assert url.startswith("https://www.python.org/ftp/python/") and url.endswith(f"-{abi.triple}.tar.gz")
        for f in kit.SERVER_FILES:
            assert kit.server_file(name, f) in kit.FILES
    assert len({p["url"].split("/")[-2] for p in rt["cpython_android"].values()}) == 1  # one CPython version
    names = [a.lib(so) for a in kit.SERVER_ABIS.values() for so in [offline.LAUNCHER, *offline.native_libs("3.14")]]
    assert len(set(names)) == len(names) and all(n.startswith("lib") and n.endswith(".so") for n in names)
    assert kit.SERVER_ABIS["arm64"].lib("libpython3.14.so") == "libpython3.14.so"
    assert kit.SERVER_ABIS["x86_64"].lib("libpython3.14.so") == "libpython3.14_x86_64.so"
    device_abis = [d for a in kit.SERVER_ABIS.values() for d in a.device_abis]
    assert len(set(device_abis)) == len(device_abis)


def test_the_interpreter_loads_its_own_runtimes_libraries():
    """Each interpreter executable is built with its own runtime's library names (libpython first)."""
    from arcane_patcher import kit, kitbuild

    assert kitbuild.launcher_libs(kit.SERVER_ABIS["x86_64"]) == (
        '"libpython3.14_x86_64.so","libcrypto_python_x86_64.so","libssl_python_x86_64.so","libsqlite3_python_x86_64.so"')
    assert kitbuild.launcher_libs(kit.SERVER_ABIS["arm64"]).startswith('"libpython3.14.so","libcrypto_python.so"')
    src = (kit.ANDROID_DIR / "offline" / "native" / "arcanepython.c").read_text(encoding="utf-8")
    assert "ARCANE_LIBS" in src and "Py_BytesMain" in src and "#include <Python.h>" not in src


def test_runtimes_table_lists_every_runtime_for_the_launcher():
    from arcane_patcher import kit

    lines = offline.runtimes_table().decode().splitlines()
    assert lines == ["arm64 libarcanepython.so arm64-v8a,armeabi-v7a,armeabi native:{lib}/libcas-battle.so",
                     "x86_64 libarcanepython_x86_64.so x86_64,x86 {lib}/libcas_jit_x86_64.so {lib}/libcas-battle.so"]
    assert [line.split()[0] for line in lines] == list(kit.SERVER_ABIS)
    # the runtimes that run the engine in cas_jit are the ones the server release builds it for (Android x86_64)
    assert [a.cas_jit_member for a in kit.SERVER_ABIS.values() if a.cas_jit] == ["native/android-x64/cas_jit"]


def test_server_runtimes_of_every_abi_go_into_the_games_abi_folder(tmp_path, monkeypatch, patch_file):
    """Every offline APK carries each server runtime in lib/arm64-v8a/ (the only ABI folder of the game, which the
    package manager extracts to the folder OfflineServer execs from), each under its own names; the payload is one."""
    from arcane_patcher import kit

    seen = {}

    def prefix(tmp, runtime, abi):
        d = tmp_path / f"prefix-{abi}"
        (d / "lib").mkdir(parents=True, exist_ok=True)
        for so in offline.native_libs("3.14"):
            (d / "lib" / so).write_bytes(f"{abi}:{so}".encode())
        return d

    monkeypatch.setattr(offline, "python_prefix", prefix)
    monkeypatch.setattr(offline, "build_payload", lambda prefixes, *a: seen.update(abis=list(prefixes)) or b"payload")
    (tmp_path / "native/android-x64").mkdir(parents=True)  # what server_source() carries from the server release
    (tmp_path / "native/android-x64/cas_jit").write_bytes(b"cas_jit x86_64")
    base, native = offline.build_runtime(tmp_path / "w", "com.example.game.offline", tmp_path, patch_file)
    assert seen["abis"] == list(kit.SERVER_ABIS)
    assert base[offline.RUNTIMES_ASSET] == offline.runtimes_table()
    assert base[offline.SERVER_VERSION_ASSET] == b"0"  # tmp_path is no server_source() tree: no known version
    (tmp_path / offline.SERVER_VERSION_FILE).write_text("0.3.2\n", encoding="utf-8")
    base, _ = offline.build_runtime(tmp_path / "w2", "com.example.game.offline", tmp_path, patch_file)
    assert base[offline.SERVER_VERSION_ASSET] == b"0.3.2"
    assert set(native) == {f"lib/arm64-v8a/{a.lib(so)}" for a in kit.SERVER_ABIS.values()
                           for so in [offline.LAUNCHER, *offline.native_libs("3.14")]} | {
        "lib/arm64-v8a/libcas_jit_x86_64.so"}  # the x86_64 runtime's battle engine host (its engine command)
    assert native["lib/arm64-v8a/libcas_jit_x86_64.so"] == b"cas_jit x86_64"
    assert native["lib/arm64-v8a/libarcanepython.so"] == b"kit:arm64/libarcanepython.so"
    assert native["lib/arm64-v8a/libarcanepython_x86_64.so"] == b"kit:x86_64/libarcanepython.so"
    assert native["lib/arm64-v8a/libpython3.14.so"] == b"arm64:libpython3.14.so"
    assert native["lib/arm64-v8a/libssl_python_x86_64.so"] == b"x86_64:libssl_python.so"


def test_missing_pin_is_refused():
    from arcane_patcher import kit

    assert offline.cpython_pin(kit.runtime(), "x86_64")["url"].endswith("x86_64-linux-android.tar.gz")
    with pytest.raises(SystemExit, match="no CPython for the x86_64 server; get the current patch file"):
        offline.cpython_pin({"cpython_android": {"arm64": {"url": "u", "sha256": "s"}}}, "x86_64")


def _prefix(root: Path, triple: str, extra: dict[str, bytes] | None = None) -> Path:
    """A stand-in CPython for Android prefix: shared pure Python, extension modules named for `triple`."""
    lib = root / "lib" / "python3.14"
    files = {"os.py": b"shared", "json/__init__.py": b"shared json",
             f"lib-dynload/_ssl.cpython-314-{triple}.so": triple.encode(),
             f"_sysconfigdata__android_{triple}.py": triple.encode(),
             "build-details.json": triple.encode(), f"config-3.14-{triple}/Makefile": b"x", **(extra or {})}
    for name, data in files.items():
        (lib / name).parent.mkdir(parents=True, exist_ok=True)
        (lib / name).write_bytes(data)
    return root


def _payload(tmp_path, monkeypatch, patch_file, prefixes, server: Path | None = None):
    import io

    real_kit = patch_file.kit

    def kit_file(name):
        if name.endswith("site-native.zip"):
            abi = name.split("/")[0]
            triple = {"arm64": "aarch64-linux-android", "x86_64": "x86_64-linux-android"}[abi]
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("lz4/__init__.py", "shared lz4")
                z.writestr(f"lz4/_version.cpython-314-{triple}.so", abi)
            return buf.getvalue()
        return real_kit(name)

    monkeypatch.setattr(patch_file, "kit", kit_file)
    monkeypatch.setattr(offline, "compile_tree", lambda *a, **k: None)
    server = server or tmp_path / "server"
    for d in offline.SERVER_TREE:
        (server / d).mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(patch_file.info, "runtime", {**patch_file.runtime, "wheels": []})
    payload = offline.build_payload(prefixes, tmp_path / "w", "com.example.game.offline", server, patch_file)
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_payload_is_shared_with_every_abis_native_modules(tmp_path, monkeypatch, patch_file):
    """One Python home for every runtime: the pure Python once, each ABI's extension modules and lz4 / protobuf next
    to each other (their names carry the ABI, so each interpreter imports only its own)."""
    prefixes = {"arm64": _prefix(tmp_path / "a", "aarch64-linux-android"),
                "x86_64": _prefix(tmp_path / "x", "x86_64-linux-android")}
    files = _payload(tmp_path, monkeypatch, patch_file, prefixes)
    lib = "python/lib/python3.14/"
    assert files[lib + "os.py"] == b"shared" and files[lib + "site-packages/lz4/__init__.py"] == b"shared lz4"
    for abi, triple in (("arm64", "aarch64-linux-android"), ("x86_64", "x86_64-linux-android")):
        assert files[f"{lib}lib-dynload/_ssl.cpython-314-{triple}.so"] == triple.encode()
        assert files[f"{lib}_sysconfigdata__android_{triple}.py"] == triple.encode()
        assert files[f"{lib}site-packages/lz4/_version.cpython-314-{triple}.so"] == abi.encode()
    assert not any("build-details" in n or "/config-3.14" in n for n in files)


def test_payload_refuses_runtimes_whose_shared_files_differ(tmp_path, monkeypatch, patch_file):
    prefixes = {"arm64": _prefix(tmp_path / "a", "aarch64-linux-android"),
                "x86_64": _prefix(tmp_path / "x", "x86_64-linux-android", {"os.py": b"other"})}
    with pytest.raises(SystemExit, match="os.py differs between the server ABIs' runtimes"):
        _payload(tmp_path, monkeypatch, patch_file, prefixes)


def test_payload_entries_in_the_same_order_on_every_platform(tmp_path, monkeypatch, patch_file):
    """The payload lists its files by their path's characters, as on Linux and macOS: Windows sorts paths without
    regard to case, which put a.json before B.json there and changed the payload's bytes (and its build id)."""
    prefixes = {"arm64": _prefix(tmp_path / "a", "aarch64-linux-android"),
                "x86_64": _prefix(tmp_path / "x", "x86_64-linux-android")}
    server = tmp_path / "server"
    for name in ("content/B.json", "content/a.json"):
        (server / name).parent.mkdir(parents=True, exist_ok=True)
        (server / name).write_text("{}", encoding="utf-8")
    names = list(_payload(tmp_path, monkeypatch, patch_file, prefixes, server=server))
    assert names == sorted(names)
    assert names.index("app/content/B.json") < names.index("app/content/a.json")


def test_precompiled_files_name_the_phones_paths(tmp_path):
    """Each .pyc holds its source's path on the phone, with / on every build platform: built on Windows, the path
    joined with \\ named no file on the phone, so its tracebacks had no source lines."""
    stage = tmp_path / "payload"
    for rel in ("python/lib/python3.14/os.py", "app/src/arcane_server/clock.py"):
        (stage / rel).parent.mkdir(parents=True, exist_ok=True)
        (stage / rel).write_text("def f():\n    return 1\n", encoding="utf-8")
    package = "com.example.game.offline"
    offline.compile_tree(stage, package, f"{sys.version_info[0]}.{sys.version_info[1]}")
    for rel in ("python/lib/python3.14/os.py", "app/src/arcane_server/clock.py"):
        src = stage / rel
        pyc = src.parent / "__pycache__" / f"{src.stem}.{sys.implementation.cache_tag}.pyc"
        code = marshal.loads(pyc.read_bytes()[16:])
        assert code.co_filename == f"{offline.device_root(package)}/{rel}"


def test_kit_zips_list_their_files_in_the_same_order_on_every_platform(tmp_path):
    from arcane_patcher import kitbuild

    for name in ("B.py", "a.py", "sub/c.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    with zipfile.ZipFile(io.BytesIO(kitbuild.zip_tree(tmp_path))) as z:
        assert z.namelist() == ["B.py", "a.py", "sub/c.py"]


def test_release_zip_names_give_the_server_version():
    assert offline.zip_version("server/arcane-server-0.3.2.zip") == "0.3.2"
    assert offline.zip_version("arcane-server-android-0.10.1.zip") == "0.10.1"
    assert offline.zip_version("arcane-server-1a2b3c4d5e6f.zip") == offline.zip_version("rel.zip") == "0"
