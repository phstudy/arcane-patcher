"""arcane-patcher: build the offline or multiplayer app from your own copy of the v29 game.

    arcane-patcher build offline --apk PATH --content PATH [--out PATH]          standard: published sha256
    arcane-patcher build multi   --apk PATH --content PATH [--out PATH]
    arcane-patcher build advanced {offline,multi} --apk PATH [--content PATH | --import-on-phone] [any option]
    arcane-patcher doctor [offline | multi | advanced {offline,multi}] [the same options]
    arcane-patcher verify APK [--published FILE]
    arcane-patcher keystore new --out PATH [--ks-alias A]
    arcane-patcher gui
    arcane-patcher notices

The products, their fields and every description come from products.py (one list for the command line, the window,
doctor and the README). A standard build takes only the game APK and the content set: the defaults, the official patch
file and the community signing key, so its sha256 is published; a standard command refuses any other option and
names the advanced command instead. `doctor` lists what a build needs, with a hint for each missing piece; `build` runs
the same checks first. Started without arguments (e.g. by a double-click), the program opens its window.
"""

from __future__ import annotations

import argparse
import errno
import os
import sys
from pathlib import Path

from arcane_patcher import products
from arcane_patcher.products import ADVANCED, STANDARD, VARIANTS
from arcane_patcher.signing import DEBUG_ALIAS, PASSWORD_ENV


class _AdvancedOnly(argparse.Action):
    """An advanced option given to a standard command: refused, naming the advanced command."""

    def __call__(self, parser, namespace, values, option_string=None):
        variant = parser.prog.split()[-1]
        parser.error(f"{option_string} is an advanced option: a standard build takes only the game APK and the content "
                     f"set (and --out). Use `arcane-patcher {parser.prog.split()[1]} advanced {variant} ...` instead "
                     "(a custom build: no published sha256)")


def _add_field(p: argparse.ArgumentParser, f: products.Field, tier: str, required: bool) -> None:
    kw = {"help": f.help, "dest": f.key}
    if f.kind in ("file", "path", "out"):
        p.add_argument(f.flag, type=Path, metavar=f.metavar or "PATH", required=required, **kw)
    elif f.kind == "text":
        p.add_argument(f.flag, metavar=f.metavar or None, **kw)
    elif f.kind == "int":
        p.add_argument(f.flag, type=int, metavar=f.metavar or "N", **kw)
    elif f.kind == "flag":
        p.add_argument(f.flag, action="store_true", **kw)
    elif f.kind == "switch":
        p.add_argument(f.flag, action=argparse.BooleanOptionalAction, default=True, **{**kw, "help": f"{f.help} "
                                                                                                  "(default on)"})


def _product_parser(sub, product: products.Product, tier: str, variant: str, for_build: bool, prog_word: str):
    p = sub.add_parser(variant, allow_abbrev=False,
                       help=f"{product.title}: {product.what}" if tier == STANDARD else f"{variant} (advanced)",
                       description="\n".join(f"{k}: {v}" for k, v in product.lines()),
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    for f in products.fields(tier, variant):
        if f.kind == "secret":
            continue
        _add_field(p, f, tier, for_build and tier in f.required)
    # not a build input: which connected phone doctor checks for an installed app signed with another key
    p.add_argument("--serial", metavar="SERIAL", help="the phone to check for an installed app with another key (from "
                   "`adb devices`; default ANDROID_SERIAL, or the one phone connected)")
    if tier == STANDARD:  # the advanced options, refused with a pointer to the advanced command
        for f in products.ADVANCED_ONLY:
            if f.kind == "secret":
                continue
            names = [f.flag] + (["--no-" + f.flag[2:]] if f.kind == "switch" else [])
            p.add_argument(*names, action=_AdvancedOnly, nargs=0 if f.kind in ("flag", "switch") else None,
                           help=argparse.SUPPRESS, dest="_advanced")
    p.set_defaults(tier=tier, variant=variant)
    return p


def _products_parsers(cmd: argparse.ArgumentParser, for_build: bool, word: str) -> None:
    sub = cmd.add_subparsers(dest="product", required=for_build, metavar="{offline,multi,advanced}")
    for key in VARIANTS:
        _product_parser(sub, products.product(key), STANDARD, key, for_build, word)
    adv = products.product("advanced")
    a = sub.add_parser("advanced", allow_abbrev=False, help=adv.what, description=adv.what)
    asub = a.add_subparsers(dest="variant_adv", required=True, metavar="{offline,multi}")
    for key in VARIANTS:
        _product_parser(asub, adv, ADVANCED, key, for_build, word)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="arcane-patcher", description="Build the offline or multiplayer app from your own "
                                 "copy of the v29 game.", allow_abbrev=False)
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build a product", allow_abbrev=False,
                       description="\n\n".join(f"{p.title} ({p.key}):\n" + "\n".join(f"  {k}: {v}" for k, v in p.lines())
                                               for p in products.products()),
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    _products_parsers(b, True, "build")
    d = sub.add_parser("doctor", help="list what a build needs, with hints for what is missing", allow_abbrev=False)
    _products_parsers(d, False, "doctor")

    v = sub.add_parser("verify", help="is this APK a standard build of this patcher, and which", allow_abbrev=False)
    v.add_argument("apk", type=Path, help="the APK (or the folder of a split build)")
    v.add_argument("--published", type=Path, action="append", default=[], metavar="FILE",
                   help="a release's published sha256 file (arcane-standard-<version>.json), besides the ones this "
                        "program knows")

    k = sub.add_parser("keystore", help="signing keystores (advanced builds)", allow_abbrev=False)
    ksub = k.add_subparsers(dest="keystore_command", required=True)
    kn = ksub.add_parser("new", help="create a new keystore (password from the environment variable "
                                     f"{PASSWORD_ENV}, else asked)", allow_abbrev=False)
    kn.add_argument("--out", type=Path, required=True, help="the new keystore file (must not exist)")
    kn.add_argument("--ks-alias", default="arcane", help="the key's alias (default arcane)")
    kn.add_argument("--name", default="arcane-patcher user", help="the certificate's common name")

    sub.add_parser("gui", help="open the window (a helper that fills in these options)")
    sub.add_parser("notices", help="show the license and the third-party notices of this program")
    return ap


def build_kwargs(a: argparse.Namespace) -> dict:
    """patch.patch's keyword arguments from parsed options (the standard ones: their fixed values)."""
    get = lambda key, default=None: getattr(a, key, default)  # noqa: E731
    if get("emulator_zip") and get("server_dir"):
        raise SystemExit("--emulator-zip and --server-dir exclude each other")
    if get("content") and get("import_on_phone"):
        raise SystemExit("--content and --import-on-phone exclude each other: the content set goes into the APK, or "
                         "the phone imports it")
    out = {"keystore": get("keystore"), "label": get("label"), "ks_alias": get("ks_alias") or DEBUG_ALIAS,
           "package": get("package"), "version_code": get("version_code"), "emulator_zip": get("emulator_zip"),
           "server_dir": get("server_dir"), "log_level": get("log_level"), "patch_file": get("patch"),
           "allow_unofficial": bool(get("allow_unofficial")), "content": get("content"),
           "import_on_phone": bool(get("import_on_phone")), "standard": a.tier == STANDARD}
    out.update({key: get(key, True) for key, _ in products.CLIENT_CHANGES})
    return out


def default_out(apk: Path, variant: str) -> Path:
    """Next to the input: <name>-<offline|multiplayer>.apk for a single APK, a folder of that name for a split bundle."""
    stem = f"{apk.stem}-{'multiplayer' if variant == 'multi' else variant}"
    return apk.with_name(stem + (".apk" if apk.suffix.lower() == ".apk" else ""))


def _doctor(a: argparse.Namespace) -> list:
    from arcane_patcher import doctor

    if getattr(a, "product", None) is None:
        return doctor.checks()
    kw = build_kwargs(a)
    out = getattr(a, "out", None) or (default_out(a.apk, a.variant) if getattr(a, "apk", None) else None)
    return doctor.checks(a.variant, a.apk, kw["keystore"], kw["ks_alias"], out, kw["emulator_zip"], kw["server_dir"],
                         {key: kw[key] for key, _ in products.CLIENT_CHANGES}, kw["patch_file"],
                         kw["allow_unofficial"], content=kw["content"], import_on_phone=kw["import_on_phone"],
                         standard=kw["standard"], package=kw["package"], serial=getattr(a, "serial", None))


def _line_buffered_output() -> None:
    """Each line goes out as it is printed, also into a pipe: the window shows a build's progress as it runs; in
    UTF-8, as the window decodes it (Windows would write the ANSI code page). The packaged program reads neither
    PYTHONUNBUFFERED nor PYTHONIOENCODING from the environment."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(line_buffering=True, encoding="utf-8")


def _reader_closed(e: OSError) -> bool:
    """Whether a failed write to stdout means its reader closed the pipe: EPIPE (BrokenPipeError) everywhere, and on
    Windows also EINVAL, which a write after the reader's close reports there (ERROR_NO_DATA, mapped to EINVAL:
    CPython issue 79935)."""
    return isinstance(e, BrokenPipeError) or (os.name == "nt" and e.errno == errno.EINVAL)


class _Stdout:
    """sys.stdout while the program runs: a write or flush its closed reader refuses becomes BrokenPipeError on every
    platform; anything else passes through unchanged."""

    def __init__(self, stream) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        try:
            return self._stream.write(text)
        except OSError as e:
            if _reader_closed(e):
                raise BrokenPipeError(errno.EPIPE, "the reader closed the pipe") from e
            raise

    def flush(self) -> None:
        try:
            self._stream.flush()
        except OSError as e:
            if _reader_closed(e):
                raise BrokenPipeError(errno.EPIPE, "the reader closed the pipe") from e
            raise

    def __getattr__(self, name: str):
        return getattr(self._stream, name)


def main(argv: list[str] | None = None) -> int:
    """The program (both entry points: python -m arcane_patcher and the packaged download). A reader that stops early
    (`| head`, `| grep -q`, quitting less) ends it quietly with status 1 on every platform, as Python's note on SIGPIPE
    recommends: no traceback, and stdout pointed at devnull so the flush at interpreter exit cannot fail again (that
    failure would change the status to 120, sys.exit's documentation)."""
    real = sys.stdout
    if real is not None:
        sys.stdout = _Stdout(real)
    try:
        code = _main(argv)
        if sys.stdout is not None:
            sys.stdout.flush()  # a closed pipe shows here, inside the try
        return code
    except BrokenPipeError:
        if real is not None:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, real.fileno())
        return 1
    finally:
        sys.stdout = real


def _main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        from arcane_patcher import gui

        return gui.run()
    _line_buffered_output()
    a = parser().parse_args(argv)
    if a.command == "gui":
        from arcane_patcher import gui

        return gui.run()
    if a.command == "doctor":
        from arcane_patcher import doctor

        found = _doctor(a)
        print(doctor.report(found))
        bad = doctor.blocking(found)
        print("ready to build" if not bad else f"{len(bad)} thing(s) missing: see the hints above")
        return 1 if bad else 0
    if a.command == "verify":
        from arcane_patcher import verify

        return verify.main(a.apk, a.published)
    if a.command == "keystore":
        return _new_keystore(a)
    if a.command == "notices":
        return _notices()
    from arcane_patcher import doctor
    from arcane_patcher.patch import patch

    found = _doctor(a)
    if bad := doctor.blocking(found):
        print(doctor.report(bad))
        raise SystemExit(f"cannot build: {len(bad)} thing(s) missing (see the hints above)")
    if notes := [c for c in found if c.status == "note"]:  # e.g. the phone's app is signed with another key
        print(doctor.report(notes))
    kw = build_kwargs(a)
    patch(a.apk, a.out or default_out(a.apk, a.variant), a.variant, **kw)
    return 0


def _notices() -> int:
    """The program's license and, in a packaged executable, the notices of what it bundles."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    print("arcane-patcher: GNU General Public License version 3 (LICENSE); Corresponding Source: "
          "https://github.com/phstudy/arcane-patcher")
    notices = base / "THIRD_PARTY_NOTICES.txt"
    if notices.is_file():
        print(notices.read_text(encoding="utf-8"))
    else:
        print("(third-party notices are written into the packaged executables: python packaging/notices.py)")
    return 0


def _new_keystore(a: argparse.Namespace) -> int:
    from arcane_patcher import apksign

    if a.out.exists():
        raise SystemExit(f"{a.out} exists; choose another name (a keystore is never overwritten)")
    password = os.environ.get(PASSWORD_ENV)
    if not password:
        import getpass

        password = getpass.getpass("New keystore password: ")
        if password != getpass.getpass("Again: "):
            raise SystemExit("the passwords differ")
    if len(password) < 6:
        raise SystemExit("the password needs at least 6 characters")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    apksign.create_keystore(a.out, a.ks_alias, password, common_name=a.name)
    print(f"created {a.out} (key {a.ks_alias!r}). Keep it and its password: updates must be signed with the same key. "
          "An app signed with it cannot update over a standard build (signed with the community key), nor the "
          "other way round.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
