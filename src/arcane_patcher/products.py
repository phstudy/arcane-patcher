"""The one list of what the patcher builds: the products, the fields each asks for, and every description.

Two standard products (offline, multi) take only the game APK and the content set; everything else is fixed (the
defaults, the official patch file, the community key), so everyone with the same inputs gets the same APK and its
sha256 is published. The advanced build is the only place to change anything else; its output is a custom build with
no published sha256.

The command line (`build` / `doctor` and their --help), the window (gui.py), doctor's checks and README.md's product
table all come from here; tests check that each matches and that nothing lacks a description (check()).
"""

from __future__ import annotations

from dataclasses import dataclass

STANDARD, ADVANCED = "standard", "advanced"
VARIANTS = ("offline", "multi")


@dataclass(frozen=True)
class Field:
    """One input of a build. `key`: the command line's dest and the window's form key. `kind`: file (an existing
    file), path (a file or folder), out (where to write), text, int, flag (off by default), switch (on by default,
    with a --no- form), secret (only in the window: it reaches the command line through the environment variable
    `env`, never its arguments). `tiers`: where it appears. `variants`: the products it belongs to. `help`: one line
    (--help, the window). `detail`: for a standard field, which file, where to get it, what happens when it is wrong.
    `default_changes`: the value a standard build uses (an advanced build that sets another one is a custom build)."""

    key: str
    flag: str
    label: str
    kind: str
    help: str
    tiers: tuple[str, ...] = (ADVANCED,)
    variants: tuple[str, ...] = VARIANTS
    detail: str = ""
    required: tuple[str, ...] = ()  # the tiers that must have it
    env: str = ""
    metavar: str = ""

    @property
    def standard(self) -> bool:
        return STANDARD in self.tiers


# the client changes a standard build always has (each an advanced --no-... switch)
CLIENT_CHANGES = (
    ("guest_login", "log in as guest without the sign-in popup"),
    ("ad_rewards", "rewarded-video placements grant their reward without a video; no ad is loaded or shown"),
    ("skip_rate_prompt", "never show the store-rating popup"),
    ("store_timers", "store cards count down to their sale's end"),
    ("redeem_code", "Settings shows its REDEEM CODE row (the server takes the codes)"),
    ("squad_count", "BATTLE opens on nodes that need two categories when a squad can be made (a unit of both "
                    "categories counts for each)"),
    ("exchange_packs", "a store pack an exchange sells (a tower exchange's spells pack) is bought from its details "
                       "popup"),
    ("inbox_claim_all", "the inbox has a CLAIM ALL button: one tap claims every mail that still holds a reward"),
    ("name_filter", "the characters page's SELECT FILTER window has a search field: characters by name, or the "
                    "category list narrowed to the text"),
    ("skip_consent", "answer the first-launch consent dialog without showing it"),
)

FIELDS = (
    Field("apk", "--apk", "Game APK", "file", "your v29 game APK, or a split bundle (.apkm / .xapk / zip)",
          tiers=(STANDARD, ADVANCED), required=(STANDARD, ADVANCED), metavar="PATH",
          detail="Your own copy of the v29.0 client (build 1587910): one .apk file, or a split bundle (.apkm, .xapk, or "
                 "a zip of the base.apk and split_*.apk pulled from your phone with adb; see What you need in the "
                 "README). Another game version or a damaged file is refused before anything is written, with its "
                 "build named."),
    Field("content", "--content", "Content set", "path", "your content set (your content zip, or a folder holding "
          "content/<release>/), built into the APK", tiers=(STANDARD, ADVANCED), required=(STANDARD,), metavar="PATH",
          detail="The game's files that are not in the APK (asset bundles, gamedata, localization), about 1.7 GB: "
                 "the content zip the server repository writes from your own install, or a folder holding "
                 "content/v29/. A set of another game version, or one with missing bundles or bundles of the wrong size, is refused "
                 "before anything is written."),
    Field("out", "--out", "Output", "out", "where to write the APK (default: next to the game APK); a split bundle "
          "gives a folder of APKs", tiers=(STANDARD, ADVANCED), metavar="PATH",
          detail="Where the APK goes; by default next to the game APK, named after it (game-offline.apk). A split "
                 "bundle gives a folder with one APK per split. The name does not change the APK."),
    Field("import_on_phone", "--import-on-phone", "Import the content on the phone", "flag",
          "no content set in the APK: a small APK (about 150 MB) that imports the content zip on the phone after "
          "installing; the phone keeps it as a second copy and the game still keeps its own download cache"),
    Field("keystore", "--keystore", "Your keystore", "file", "sign with your own keystore instead of the community "
          "key (its password in ARCANE_KS_PASS); `arcane-patcher keystore new` makes one", metavar="PATH"),
    Field("ks_alias", "--ks-alias", "Key alias", "text", "your key's alias (default androiddebugkey)", metavar="ALIAS"),
    Field("password", "", "Keystore password", "secret", "your keystore's password", env="ARCANE_KS_PASS"),
    Field("patch", "--patch", "Patch file", "file", "another patch file than the newest official one found",
          metavar="FILE"),
    Field("allow_unofficial", "--allow-unofficial", "Allow unofficial patch files", "flag",
          "accept a patch file not signed by the project's release key (it adds code to your app)"),
    Field("label", "--label", "Launcher label", "text", "the launcher label (default \"Arcane Offline\" / \"Multiplayer\")",
          metavar="TEXT"),
    Field("package", "--package", "Package", "text", "install under this package name (another app next to the "
          "standard one)", metavar="NAME"),
    Field("version_code", "--version-code", "versionCode", "int", "android:versionCode (default: from the patch "
          "file's version)", metavar="N"),
    Field("log_level", "--log-level", "Log level", "text", "the client's default log level (e.g. debug)",
          metavar="LEVEL"),
    Field("emulator_zip", "--emulator-zip", "Server release zip", "file", "a server release zip instead of the patch "
          "file's (development)", variants=("offline",), metavar="PATH"),
    Field("server_dir", "--server-dir", "Server checkout", "path", "a server checkout instead of the patch file's "
          "release (development)", variants=("offline",), metavar="PATH"),
    *(Field(key, "--" + key.replace("_", "-"), what[0].upper() + what[1:], "switch", what) for key, what in CLIENT_CHANGES),
)


def field(key: str) -> Field:
    return next(f for f in FIELDS if f.key == key)


def fields(tier: str, variant: str) -> list[Field]:
    """The fields a product shows, in order."""
    return [f for f in FIELDS if tier in f.tiers and variant in f.variants]


ADVANCED_ONLY = tuple(f for f in FIELDS if not f.standard)


@dataclass(frozen=True)
class Product:
    """A top-level item of the command line and the window. A standard product says, for a player who is not
    technical: what it is, who it suits, how big the build is, what is left after installing, whether a sha256 is
    published, and what else is needed."""

    key: str
    title: str
    what: str
    short: str = ""  # one or two sentences for a small screen (the Android app), the lines below behind "More"
    who: str = ""
    size: str = ""
    after_install: str = ""
    sha256: str = ""
    needs: str = ""

    def lines(self) -> list[tuple[str, str]]:
        return [(k, v) for k, v in (("What", self.what), ("For", self.who), ("Size", self.size),
                                    ("After installing", self.after_install), ("sha256", self.sha256),
                                    ("Also needed", self.needs)) if v]


PLATFORMS = ("desktop", "android")  # the desktop program, the Android app (android_app/)
ISSUES = "https://github.com/phstudy/arcane-patcher/issues"
# the Android app's start screen, next to its version (android_app/build.py: assets/products.json)
ANDROID_EXPERIMENTAL = ("Experimental: the Android app has been checked on an emulator only, not yet on a phone. If "
                        f"something goes wrong on your phone, please report it: {ISSUES}")


def _sha256_line(platform: str) -> str:
    from arcane_patcher import published

    check = ("the app compares it after building" if platform == "android" else
             "compare it, or run `arcane-patcher verify` on the APK")
    return (f"published with each release: {check} (built from the reference game APK and "
            f"{published.REFERENCE_WORDS[published.REFERENCE_LANGUAGES]})")


def server_release() -> tuple[str, str]:
    """(the Arcane Server version a multiplayer app is made for, its release page): from emulator.lock, so a version
    bump changes the descriptions with it."""
    from arcane_patcher import offline

    lock = offline.read_lock()
    page = lock.url.split("/releases/download/")[0] + f"/releases/tag/v{lock.version}" if lock.url else ""
    return lock.version, page


def products(platform: str = "desktop") -> list[Product]:
    """The products as `platform` (PLATFORMS) describes them: only the sha256 line differs (the app has no command
    line; it checks the build itself)."""
    version, page = server_release()
    sha256 = _sha256_line(platform)
    return [
        Product("offline", "Offline",
                "the game with its server inside, on your phone: no server to run and no network needed to play",
                short="The game with its server inside, on your phone: play alone, no network or server needed.",
                who="playing alone",
                size="about 1.9 GB (the game and its content set in one APK)",
                after_install="open Arcane Offline, pick the game speed and an account (or a new player) and play; accounts "
                              "can be exported and imported on that screen, and the whole database saved and restored",
                sha256=sha256,
                needs="nothing to download: the server is already inside the APK; when its setup screen opens it "
                      "checks GitHub once for a newer server and takes it (without network it starts as it is)"),
        Product("multi", "Multiplayer",
                "the game playing on a game server you choose, yours or someone else's",
                short="The game playing on a game server you choose, yours or a friend's; the server's address is "
                      "entered on the phone.",
                who="sharing a server with friends, or joining someone's server",
                size="about 1.9 GB (the game and its content set in one APK)",
                after_install="open Multiplayer and enter the server's address (or scan the QR code of its join page); "
                              "the address is entered on the phone, so one APK works with any server",
                sha256=sha256,
                needs=f"a game server running Arcane Server {version} (or a later release for the same game version), "
                      f"with its battle server: {page}; a server of another game version is refused with a "
                      "message"),
        Product("advanced", "Advanced",
                "for people who know what they are doing: every option that changes the APK. A custom build has no "
                "published sha256; built with your own key it cannot update over a standard build."),
    ]


def product(key: str) -> Product:
    return next(p for p in products() if p.key == key)


KWARG = {"patch": "patch_file"}  # a field whose patch.patch keyword has another name


def changed_options(**values) -> list[str]:
    """The options of a build that a standard build does not take (their command-line names): any value other than
    the standard one (None / False for the rest, True for the client changes)."""
    out = []
    for f in ADVANCED_ONLY:
        name = KWARG.get(f.key, f.key)
        if name not in values or f.kind == "secret":
            continue
        value = values[name]
        if f.kind == "switch":
            if value is False:
                out.append("--no-" + f.flag[2:])
        elif f.key == "ks_alias":
            continue  # only means something with --keystore
        elif value not in (None, False, ""):
            out.append(f.flag)
    return out


def check() -> list[str]:
    """What is missing from the list: a description of each field and of each standard product (all of it)."""
    problems = []
    for f in FIELDS:
        if not f.help.strip() or not f.label.strip():
            problems.append(f"field {f.key}: no help or label")
        if f.standard and not f.detail.strip():
            problems.append(f"field {f.key}: a standard field needs its detail (which file, where, what if wrong)")
        if f.kind == "secret" and not f.env:
            problems.append(f"field {f.key}: a secret needs its environment variable")
    for p in (p for platform in PLATFORMS for p in products(platform)):
        if p.key != "advanced" and (len(p.lines()) != 6 or not p.short.strip()):
            problems.append(f"product {p.key}: a standard product says what (and in short), for whom, size, after "
                            "installing, sha256 and what else is needed")
        if not p.what.strip():
            problems.append(f"product {p.key}: no description")
    return problems


# --- README ------------------------------------------------------------------------------------------------------

README_START, README_END = "<!-- products: generated by `python -m arcane_patcher.products --readme` -->", \
    "<!-- /products -->"


def readme_block() -> str:
    """README.md's product section: the standard products, then each field."""
    out = [README_START, "", "| | " + " | ".join(p.title for p in products() if p.key != "advanced") + " |",
           "| --- | " + " | ".join("---" for p in products() if p.key != "advanced") + " |"]
    std = [p for p in products() if p.key != "advanced"]
    for i, (name, _) in enumerate(std[0].lines()):
        out.append(f"| {name} | " + " | ".join(p.lines()[i][1] for p in std) + " |")
    out += ["", "Standard fields (`build offline` / `build multi`):", ""]
    out += [f"- `{f.flag} {f.metavar}`: {f.detail}" for f in FIELDS if f.standard]
    adv = product("advanced")
    out += ["", f"Advanced (`build advanced offline|multi`): {adv.what}", ""]
    for f in ADVANCED_ONLY:
        if f.kind == "secret":
            out.append(f"- `{f.env}` (environment): {f.help}")
        elif f.kind == "switch":
            out.append(f"- `--no-{f.flag[2:]}`: keep the original behaviour (standard: {f.help})")
        else:
            only = " (offline)" if f.variants != VARIANTS else ""
            out.append(f"- `{f.flag}{' ' + f.metavar if f.metavar else ''}`{only}: {f.help}")
    out += ["", README_END]
    return "\n".join(out)


def replace_readme(text: str) -> str:
    a, b = text.index(README_START), text.index(README_END) + len(README_END)
    return text[:a] + readme_block() + text[b:]


def main(argv: list[str] | None = None) -> int:
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(description="write README.md's product section from this list")
    ap.add_argument("--readme", action="store_true", help="rewrite the section in README.md")
    a = ap.parse_args(argv)
    if problems := check():
        raise SystemExit("\n".join(problems))
    if a.readme:
        path = Path(__file__).resolve().parents[2] / "README.md"
        path.write_text(replace_readme(path.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    else:
        print(readme_block())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
