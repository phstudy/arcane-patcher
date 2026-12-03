# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) the arcane-patcher contributors
"""Build the Android app of the patcher: `uv run python android_app/build.py --patch FILE [--published FILE ...]`.

The app runs this repository's patcher (src/arcane_patcher, unchanged) on the phone with CPython for Android: the
same code and patch file as the desktop program, so a standard build on the phone has the published sha256. Everything
the build needs is inside the app (the patch file and the runtime's pinned downloads): no network step. It is signed
with the community key, as the standard builds (signing.py): any build of the same commit and patch file is the same
APK, byte for byte, whoever makes it.

Reproducible: every input is pinned (the tools below, the sdists of uv.lock, CPython for Android and libffi by
sha256, the Python build packages of build-requirements.txt by sha256), paths of the build folder are mapped to fixed
names in the native code, and every zip is written with fixed times and the pinned libdeflate (apksign.ZipWriter).

Needs the Android SDK with build-tools BUILD_TOOLS and platform PLATFORM, the NDK sdktools.NDK_VERSION, a JDK 17, uv,
and rustup with toolchain RUST and the Android target of the ABI (release.yml installs exactly these). The native
Python packages (deflate, cffi, cryptography) are built from the sdists pinned in uv.lock, so the phone runs the
versions the desktop program does (deflate is an exact pin: another libdeflate may compress differently). The app's
texts for the products come from products.py (assets/products.json).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from arcane_patcher import __version__, apksign, kit, offline, precompile, products, sdktools, signing  # noqa: E402

APP = Path(__file__).resolve().parent
APP_ID = "io.github.phstudy.arcanepatcher"  # the installed app's package name (its Java code: arcane.patcher)
MIN_SDK = kit.OFFLINE_MIN_SDK  # CPython's Android minimum, as the apps the patcher builds (Android 7.0)
TARGET_SDK = 34
PY_VER = kit.runtime()["python"]
# the pinned tools: another d8, aapt2, android.jar or Rust may write other bytes
BUILD_TOOLS = "35.0.0"
PLATFORM = "android-35"
# the Rust toolchain and the sha256 of its channel manifest (rustup checks every component against that manifest)
RUST = ("1.100.1", "5b7037aed7436905b9c8ebc5af92554df9e045408a294a8f08f216ff7687d273")
BUILD_REQUIREMENTS = APP / "build-requirements.txt"
# libffi for cffi's backend: the build CPython for Android uses itself (its Android/android.py unpack_deps)
LIBFFI = {
    "arm64": ("https://github.com/beeware/cpython-android-source-deps/releases/download/libffi-3.4.4-3/"
              "libffi-3.4.4-3-aarch64-linux-android.tar.gz",
              "9f2c0255ce025c177d44db16174ad5158c7560efe3c7ef0c8c0c64b2196e6a9d"),
    "x86_64": ("https://github.com/beeware/cpython-android-source-deps/releases/download/libffi-3.4.4-3/"
               "libffi-3.4.4-3-x86_64-linux-android.tar.gz",
               "4daa87ab39ca065273aca85b31e25fbb60d899eb2d8e9ef1fb13e9a8247f1bd2"),
}
# libffi's own source release, for its license text (the prebuilt libraries above carry none)
LIBFFI_SOURCE = ("https://github.com/libffi/libffi/releases/download/v3.4.4/libffi-3.4.4.tar.gz",
                 "d66c56ad259a82cf2a9dfc408b32bf5da52371500b84745f7fb8b645712df676")
# the libraries CPython for Android ships (its android.py unpack_deps pins these versions); their licenses are not in
# CPython's LICENSE.txt, so licenses/ keeps them, fetched from each project at that version
RUNTIME_LIBRARIES = (
    ("OpenSSL 3.5.9 (libcrypto_python.so, libssl_python.so)", "Apache License 2.0", "openssl-LICENSE.txt"),
    ("SQLite 3.53.4 (libsqlite3_python.so)", "public domain", "sqlite-LICENSE.md"),
    ("bzip2 1.0.8 (in _bz2)", "bzip2 license (BSD-style)", "bzip2-LICENSE"),
    ("XZ Utils 5.4.6 (in _lzma)", "public domain / 0BSD", "xz-COPYING"),
    ("Zstandard 1.5.7 (in _zstd)", "BSD License", "zstd-LICENSE"),
)
RUNTIME_ASSET = "assets/runtime.zip"  # extracted to the app's files/py on first start (BuildService)
PRODUCTS_ASSET = "assets/products.json"
NOTICES_ASSET = "assets/THIRD_PARTY_NOTICES.txt"


def run(*cmd, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def version_code(version: str = __version__) -> int:
    """android:versionCode from the patcher's version: major * 1000000 + minor * 1000 + patch (0.6.0 gives 6000)."""
    major, minor, patch = (int(x) for x in version.split("."))
    return major * 1_000_000 + minor * 1000 + patch


def locked(name: str) -> dict:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [pkg] = [p for p in lock["package"] if p["name"] == name]
    return pkg


def locked_sdist(name: str) -> Path:
    sd = locked(name)["sdist"]
    return offline.fetch(sd["url"], sd["hash"].removeprefix("sha256:"))


def locked_wheel(name: str) -> Path:
    [w] = [w for w in locked(name)["wheels"] if w["url"].endswith("-none-any.whl")]
    return offline.fetch(w["url"], w["hash"].removeprefix("sha256:"))


def unpack(archive: Path, dst: Path) -> Path:
    with tarfile.open(archive) as t:
        t.extractall(dst, filter="data")
    return next(p for p in dst.iterdir() if p.is_dir())


def sdk_tool(name: str) -> Path:
    return sdktools.tool(sdktools.android_sdk() / "build-tools" / BUILD_TOOLS, name)


def android_jar() -> Path:
    jar = sdktools.android_sdk() / "platforms" / PLATFORM / "android.jar"
    if not jar.is_file():
        raise sdktools.ToolError(f"the app is built against {PLATFORM}: sdkmanager \"platforms;{PLATFORM}\"")
    return jar


def check_tools() -> None:
    """The pinned tools are the ones found, before anything is built."""
    sdk_tool("d8"), sdk_tool("aapt2"), android_jar()
    out = run("rustc", f"+{RUST[0]}", "--version", capture_output=True, text=True, encoding="utf-8").stdout
    if not out.startswith(f"rustc {RUST[0]} "):
        raise sdktools.ToolError(f"Rust {RUST[0]} is needed (rustup toolchain install {RUST[0]}), found: {out.strip()}")


class Paths:
    """The build folder's paths mapped to fixed names in everything compiled (reproducible native code)."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
        self.rustup_home = Path(os.environ.get("RUSTUP_HOME") or Path.home() / ".rustup")

    def c_flags(self) -> list[str]:
        return ["-fno-ident", *(f"-ffile-prefix-map={p}=/build" for p in sorted({str(self.tmp), str(self.tmp.resolve())}))]

    def rust_flags(self) -> list[str]:
        maps = {str(self.tmp): "/build", str(self.tmp.resolve()): "/build", str(self.cargo_home): "/cargo",
                str(self.rustup_home): "/rustup"}
        return [f"--remap-path-prefix={k}={v}" for k, v in sorted(maps.items())]


def clang(abi: kit.ServerAbi, paths: Paths, *args) -> None:
    run(sdktools.ndk_tool(f"{abi.triple}{MIN_SDK}-clang"), "-O2", "-Wl,-z,max-page-size=16384", "-Wl,--build-id=none",
        *paths.c_flags(), *args)
    drop_comment(Path(args[list(args).index("-o") + 1]))


def drop_comment(so: Path) -> None:
    """Without the .comment section: the NDK's startup objects carry the identification of the compiler that built
    them, which differs between the NDK for Linux and for macOS (measured; the code is the same). With no build id
    either (linked with --build-id=none: it would hash that section)."""
    run(sdktools.ndk_tool("llvm-objcopy"), "--remove-section=.comment", so)


def ext_suffix(abi: kit.ServerAbi) -> str:
    return f".cpython-{PY_VER.replace('.', '')}-{abi.triple}.so"


def build_deflate(abi: kit.ServerAbi, prefix: Path, paths: Paths, tmp: Path, site: Path) -> None:
    src = unpack(locked_sdist("deflate"), tmp / "deflate")
    lib = src / "libdeflate"
    (site / "deflate").mkdir(parents=True)
    shutil.copy(src / "src" / "deflate" / "__init__.py", site / "deflate")
    clang(abi, paths, "-fPIC", "-shared", "-I", lib, "-I", prefix / "include" / f"python{PY_VER}",
          src / "src" / "_deflate.c", *sorted((lib / "lib").glob("*.c")), lib / "lib" / "x86" / "cpu_features.c",
          lib / "lib" / "arm" / "cpu_features.c", "-L", prefix / "lib", f"-lpython{PY_VER}",
          "-o", site / "deflate" / f"_deflate{ext_suffix(abi)}")


def build_cffi(abi: kit.ServerAbi, prefix: Path, paths: Paths, tmp: Path, site: Path) -> None:
    src = unpack(locked_sdist("cffi"), tmp / "cffi")
    ffi = tmp / "libffi"
    ffi.mkdir()
    with tarfile.open(offline.fetch(*LIBFFI[abi.name])) as t:
        t.extractall(ffi, filter="data")
    shutil.copytree(src / "src" / "cffi", site / "cffi")
    clang(abi, paths, "-fPIC", "-shared", "-I", ffi / "include", "-I", prefix / "include" / f"python{PY_VER}",
          src / "src" / "c" / "_cffi_backend.c", ffi / "lib" / "libffi.a", "-L", prefix / "lib", f"-lpython{PY_VER}",
          "-o", site / f"_cffi_backend{ext_suffix(abi)}")


def build_cryptography(abi: kit.ServerAbi, prefix: Path, paths: Paths, tmp: Path, site: Path) -> None:
    """maturin cross build against CPython for Android's OpenSSL (lib{crypto,ssl}_python.so, which the interpreter
    ships) and libpython (an Android extension module links it), with the pinned Rust and build packages."""
    src = unpack(locked_sdist("cryptography"), tmp / "cryptography")
    host = tmp / "hostpy"  # maturin and cffi (cryptography's build script runs cffi) at their pinned sha256
    run("uv", "venv", "--quiet", "--python", PY_VER, host)
    python = host / "bin" / "python"
    run("uv", "pip", "install", "--quiet", "--python", python, "--require-hashes", "-r", BUILD_REQUIREMENTS)
    target = abi.triple
    var = target.replace("-", "_")
    linker = sdktools.ndk_tool(f"{target}{MIN_SDK}-clang")
    env = dict(os.environ)
    env.update({
        f"CC_{var}": str(linker), f"AR_{var}": str(sdktools.ndk_tool("llvm-ar")),
        f"CFLAGS_{var}": " ".join(paths.c_flags()),
        f"CARGO_TARGET_{var.upper()}_LINKER": str(linker),
        "RUSTUP_TOOLCHAIN": RUST[0], "CARGO_TARGET_DIR": str(tmp / "target"),
        "OPENSSL_DIR": str(prefix), "OPENSSL_LIB_DIR": str(prefix / "lib"),
        "OPENSSL_INCLUDE_DIR": str(prefix / "include"), "OPENSSL_NO_VENDOR": "1",
        "PYO3_CROSS_LIB_DIR": str(prefix / "lib" / f"python{PY_VER}"), "PYO3_CROSS_PYTHON_VERSION": PY_VER,
        "PYO3_PYTHON": str(python), "PATH": f"{host / 'bin'}{os.pathsep}{env.get('PATH', '')}",
        "RUSTFLAGS": " ".join([*paths.rust_flags(), "-C", "link-arg=-Wl,-z,max-page-size=16384",
                               "-C", "link-arg=-Wl,--build-id=none", "-C", f"link-arg=-L{prefix / 'lib'}",
                               "-C", f"link-arg=-lpython{PY_VER}"]),
    })
    env.pop("VIRTUAL_ENV", None)
    wheels = tmp / "wheel"
    run(host / "bin" / "maturin", "build", "--release", "--locked", "--target", target, "-i", f"python{PY_VER}",
        "--out", wheels, cwd=src, env=env)
    [whl] = wheels.glob("*.whl")
    with zipfile.ZipFile(whl) as z:
        z.extractall(site, [n for n in z.namelist() if n.startswith("cryptography/")])
    for so in sorted((site / "cryptography").rglob("*.so")):
        drop_comment(so)


def build_jni(abi: kit.ServerAbi, prefix: Path, paths: Paths, out: Path) -> None:
    clang(abi, paths, "-fPIC", "-shared", "-I", prefix / "include" / f"python{PY_VER}", APP / "native" / "patcherjni.c",
          "-L", prefix / "lib", f"-lpython{PY_VER}", "-o", out)


def zip_bytes(entries: list[tuple[str, bytes, bool]]) -> bytes:
    """A zip of (name, data, stored) with fixed times and the pinned deflate: the same bytes on every computer."""
    buf = io.BytesIO()
    w = apksign.ZipWriter(buf)
    for name, data, stored in entries:
        w.add(name, data, stored=stored)
    w.finish()
    return buf.getvalue()


def runtime_zip(prefix: Path, site: Path, patch: Path, published: list[Path]) -> bytes:
    """files/py on the phone: lib/python3.x (the stdlib), site/ (the packages above), root/ (this repository's
    patcher as a checkout: src/arcane_patcher, emulator.lock, runner.py, dist/ with the patch file and any published
    builds' records, where patchfile.search_dirs and published.known look), cache/ (the runtime's pinned downloads:
    ARCANE_CACHE, so no build downloads anything)."""
    files: list[tuple[str, Path]] = []
    stdlib = prefix / "lib" / f"python{PY_VER}"
    for f in precompile.tree_files(stdlib):
        parts = f.relative_to(stdlib).parts
        if any(p in offline.STDLIB_DROP or p == "__pycache__" or p.startswith("config-") or offline.DYNLOAD_DROP.match(p)
               for p in parts):
            continue
        files.append((f"lib/python{PY_VER}/{'/'.join(parts)}", f))
    files += [(f"site/{f.relative_to(site).as_posix()}", f) for f in precompile.tree_files(site)]
    src = ROOT / "src" / "arcane_patcher"
    files += [(f"root/src/arcane_patcher/{f.relative_to(src).as_posix()}", f) for f in precompile.tree_files(src)
              if not {"__pycache__", "kit"} & set(f.relative_to(src).parts)]
    files += [("root/emulator.lock", ROOT / "emulator.lock"), ("root/runner.py", APP / "runner.py"),
              (f"root/dist/{patch.name}", patch), *((f"root/dist/{p.name}", p) for p in published)]
    runtime = kit.runtime()
    for abi in kit.SERVER_ABIS:  # the offline variant embeds a server runtime for each
        pin = offline.cpython_pin(runtime, abi)
        files.append((f"cache/{pin['url'].rsplit('/', 1)[1]}", offline.fetch(pin["url"], pin["sha256"])))
    for w in runtime.get("wheels", []):
        files.append((f"cache/{w['url'].rsplit('/', 1)[1]}", offline.fetch(w["url"], w["sha256"])))
    return zip_bytes([(name, f.read_bytes(), f.suffix in (".gz", ".whl", ".zip")) for name, f in files])


def products_json() -> bytes:
    """What the window shows of the patcher (products.py, as the desktop window): the standard products with their
    descriptions, and the standard build's input fields with their one-line help."""
    out = {
        "version": __version__,
        "experimental": products.ANDROID_EXPERIMENTAL,
        "products": [{"key": p.key, "title": p.title, "short": p.short, "lines": [list(line) for line in p.lines()]}
                     for p in products.products("android") if p.key in products.VARIANTS],
        "fields": [{"key": f.key, "label": f.label, "help": f.help} for f in products.FIELDS
                   if f.standard and f.kind != "out"],
    }
    return (json.dumps(out, indent=1) + "\n").encode()


def _license_files(names: list[str], read) -> str:
    return "\n\n".join(f"--- {n}\n{read(n).strip()}" for n in names)


def _sdist_licenses(name: str, pattern: str) -> str:
    with tarfile.open(locked_sdist(name)) as t:
        members = sorted((m for m in t.getmembers() if m.isfile() and re.fullmatch(pattern, m.name)),
                         key=lambda m: m.name)
        if not members:
            raise SystemExit(f"{name}: no license file matching {pattern} in its sdist")
        return _license_files([m.name for m in members],
                              lambda n: t.extractfile(n).read().decode("utf-8", errors="replace"))


def notices(prefix: Path) -> bytes:
    """THIRD_PARTY_NOTICES of the app: everything in it that is not arcane-patcher's own code, and the pinned tools and
    sources it is built from."""
    def section(title: str, text: str) -> list[str]:
        return ["=" * 100, title, "=" * 100, text.strip(), ""]

    out = ["Third-party software in the arcane-patcher Android app (arcane-patcher itself: GNU GPL version 3, see "
           "LICENSE). The patch file inside the app carries the notices of what a build adds to an APK "
           "(kit/NOTICES.txt).", ""]
    out += section(f"CPython {PY_VER} for Android: Python Software Foundation License",
                   (prefix / "lib" / f"python{PY_VER}" / "LICENSE.txt").read_text(encoding="utf-8"))
    for title, lic, file in RUNTIME_LIBRARIES:
        out += section(f"{title}: {lic}", (APP / "licenses" / file).read_text(encoding="utf-8"))
    with tarfile.open(offline.fetch(*LIBFFI_SOURCE)) as t:
        out += section("libffi 3.4.4 (in _ctypes and in cffi's backend): MIT License",
                       t.extractfile("libffi-3.4.4/LICENSE").read().decode("utf-8"))
    out += section(f"cryptography {locked('cryptography')['version']}: Apache License 2.0 or BSD License",
                   "Its compiled extension links OpenSSL above and statically links Rust crates (MIT and / or "
                   "Apache License 2.0, as listed in its Cargo.lock).\n\n"
                   + _sdist_licenses("cryptography", r"[^/]+/LICENSE[^/]*"))
    out += section(f"cffi {locked('cffi')['version']}: MIT License", _sdist_licenses("cffi", r"[^/]+/LICENSE"))
    out += section(f"deflate {locked('deflate')['version']}: MIT License, with libdeflate (MIT License)",
                   _sdist_licenses("deflate", r"[^/]+/(LICENSE|libdeflate/COPYING)"))
    with zipfile.ZipFile(locked_wheel("truststore")) as z:
        names = sorted(n for n in z.namelist() if "licen" in n.lower())
        out += section(f"truststore {locked('truststore')['version']}: MIT License",
                       _license_files(names, lambda n: z.read(n).decode("utf-8")))
    sd = {n: locked(n)["sdist"] for n in ("cryptography", "cffi", "deflate")}
    pins = [f"Android NDK {sdktools.NDK_VERSION}, build-tools {BUILD_TOOLS}, {PLATFORM}",
            f"Rust {RUST[0]} (channel manifest sha256 {RUST[1]})",
            *(f"{n} sdist {s['url'].rsplit('/', 1)[1]} {s['hash']}" for n, s in sd.items()),
            *(f"libffi {url.rsplit('/', 1)[1]} sha256:{sha}" for url, sha in [*LIBFFI.values(), LIBFFI_SOURCE]),
            *(f"CPython for Android {p['url'].rsplit('/', 1)[1]} sha256:{p['sha256']}"
              for p in kit.runtime()["cpython_android"].values()),
            "maturin, cffi, pycparser, setuptools: android_app/build-requirements.txt (each with its sha256)"]
    out += section("Built with (pinned)", "\n".join(pins))
    return ("\n".join(out) + "\n").encode()


def build_dex(tmp: Path) -> bytes:
    jar = android_jar()
    classes = tmp / "classes"
    run(sdktools.javac(), "-nowarn", "--release", "11", "-cp", jar, "-d", classes,
        *sorted((APP / "java").rglob("*.java")))
    dex = tmp / "dex"
    dex.mkdir()
    run(sdk_tool("d8"), "--release", "--min-api", MIN_SDK, "--lib", jar, "--output", dex,
        *sorted(classes.rglob("*.class")))
    return (dex / "classes.dex").read_bytes()


def build(abi_name: str, patch: Path, published: list[Path], out: Path, notices_out: Path | None,
          debuggable: bool) -> Path:
    check_tools()
    abi = kit.SERVER_ABIS[abi_name]
    android_abi = abi.device_abis[0]
    with tempfile.TemporaryDirectory() as tmp_s:
        tmp = Path(tmp_s)
        paths = Paths(tmp)
        prefix = offline.python_prefix(tmp, kit.runtime(), abi.name)
        site = tmp / "site"
        site.mkdir()
        for name, step in (("deflate", build_deflate), ("cffi", build_cffi), ("cryptography", build_cryptography)):
            (tmp / name).mkdir()
            step(abi, prefix, paths, tmp / name, site)
        with zipfile.ZipFile(locked_wheel("truststore")) as z:
            z.extractall(site, [n for n in z.namelist() if n.startswith("truststore/")])
        jni = tmp / "libarcanepatcher.so"
        build_jni(abi, prefix, paths, jni)
        res = tmp / "res.zip"
        run(sdk_tool("aapt2"), "compile", "--dir", APP / "res", "-o", res)
        linked = tmp / "linked.apk"
        run(sdk_tool("aapt2"), "link", "-o", linked, "--manifest", APP / "AndroidManifest.xml", "-I", android_jar(),
            "-R", res, "--rename-manifest-package", APP_ID, "--min-sdk-version", MIN_SDK,
            "--target-sdk-version", TARGET_SDK, "--version-name", __version__,
            "--version-code", version_code(), *(["--debug-mode"] if debuggable else []))
        notice_text = notices(prefix)
        entries: list[tuple[str, bytes, bool]] = []
        with zipfile.ZipFile(linked) as z:  # written again with fixed times and the pinned deflate
            entries += [(i.filename, z.read(i), i.compress_type == zipfile.ZIP_STORED) for i in z.infolist()]
        entries += [("classes.dex", build_dex(tmp), False),
                    (RUNTIME_ASSET, runtime_zip(prefix, site, patch, published), True),
                    (PRODUCTS_ASSET, products_json(), False), (NOTICES_ASSET, notice_text, False),
                    *((f"lib/{android_abi}/{so}", (prefix / "lib" / so).read_bytes(), False)
                      for so in offline.native_libs(PY_VER)),
                    (f"lib/{android_abi}/libarcanepatcher.so", jni.read_bytes(), False)]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(zip_bytes(entries))
        signing.Signer(None).sign(out, MIN_SDK)  # the community key, as the standard builds
        if notices_out is not None:
            notices_out.parent.mkdir(parents=True, exist_ok=True)
            notices_out.write_bytes(notice_text)
    print(f"wrote {out} ({out.stat().st_size >> 20} MB, sha256 {hashlib.sha256(out.read_bytes()).hexdigest()})")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="android_app/build.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--abi", choices=list(kit.SERVER_ABIS), default="arm64",
                    help="arm64 (phones; the released app) or x86_64 (an x86_64 emulator, for tests)")
    ap.add_argument("--patch", type=Path, required=True, help="the patch file the app carries (arcane-patch-*.zip)")
    ap.add_argument("--published", type=Path, action="append", default=[],
                    help="a release's published builds (arcane-standard-<version>.json) for verify on the phone")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / f"arcane-patcher-android-{__version__}.apk")
    ap.add_argument("--notices", type=Path, help="also write the app's THIRD_PARTY_NOTICES here")
    ap.add_argument("--debuggable", action="store_true", help="a debuggable app (run-as for checks on an emulator)")
    a = ap.parse_args(argv)
    build(a.abi, a.patch, a.published, a.out, a.notices, a.debuggable)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
