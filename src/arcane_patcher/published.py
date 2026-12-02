"""The published standard builds: what `verify` compares an APK with.

A record per standard product of a release: the patcher and patch file that built it, its reference inputs (the game
APK file's sha256 and the content set's digest), the APK's sha256 and size, and the sha256 of every entry's contents
(uncompressed), so `verify` can also tell which entries of another APK differ, whatever its compression or the input
it was built from.

The records come from the maintainer, not from CI: CI has no game APK or content set. After a release's CI run, the
maintainer builds the two standard products with that release's program and patch file and runs

    python -m arcane_patcher.published add OFFLINE.apk MULTI.apk --asset dist/arcane-standard-<version>.json

which adds the records to src/arcane_patcher/published.json (committed: later programs know them) and writes the
release's file (attached to the release; `verify --published FILE` and a file of that name next to the program are
read as well). The sha256 values go into the release notes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

BUNDLED = Path(__file__).resolve().parent / "published.json"

# The content set the published sha256 values are built from: "all" = it holds every language the release pins,
# exactly as pinned (a player with that set gets every language); "english" = English only (the official file every
# player's install has). Chosen 2026-12-02 (coordinator, provisional): "all". `record` refuses a build that does not
# fit; products.py words the sha256 line from it.
REFERENCE_LANGUAGES = "all"
REFERENCE_WORDS = {"all": "a content set with every language of the release",
                   "english": "a content set whose only language is English"}
ASSET = "arcane-standard-{version}.json"
FORMAT = 1


def entry_hashes(apks: list[Path]) -> dict[str, str]:
    """sha256 of every entry's contents (uncompressed) of an APK, or of a split build's APKs (base.apk first; a name
    an earlier APK has is kept from it)."""
    out: dict[str, str] = {}
    for apk in sorted(apks, key=lambda p: (p.name != "base.apk", p.name)):
        with zipfile.ZipFile(apk) as z:
            seen: set[str] = set()
            for info in z.infolist():
                if info.is_dir():
                    continue
                if info.filename in seen:  # a second entry of one name in one APK: never in a build, always a difference
                    out[f"{info.filename} (again)"] = "duplicate"
                    continue
                seen.add(info.filename)
                if info.filename in out:
                    continue
                h = hashlib.sha256()
                with z.open(info) as f:
                    for block in iter(lambda: f.read(1 << 20), b""):
                        h.update(block)
                out[info.filename] = h.hexdigest()
    return out


def build_info(apks: list[Path]) -> dict | None:
    """The APK's own record of what built it (patch.BUILD_ASSET), None without one."""
    from arcane_patcher.patch import BUILD_ASSET

    for apk in apks:
        with zipfile.ZipFile(apk) as z:
            if BUILD_ASSET in z.namelist():
                return json.loads(z.read(BUILD_ASSET))
    return None


def languages(apks: list[Path]) -> tuple[set[str], set[str]]:
    """(the languages whose Loc file the APK carries, the languages its release pins)."""
    from arcane_patcher.patch import CONTENT_ASSET

    have: set[str] = set()
    pinned: set[str] = set()
    for apk in apks:
        with zipfile.ZipFile(apk) as z:
            for n in z.namelist():
                if n.startswith("assets/arcane_content/content/") and "/localization/Loc_" in n:
                    have.add(n.rsplit("/Loc_", 1)[1].removesuffix(".txt"))
            if CONTENT_ASSET in z.namelist():
                pinned |= set(json.loads(z.read(CONTENT_ASSET)).get("localization_sha256", {}))
    return have, pinned


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def record(apk: Path) -> dict:
    """The record of a standard build (a single APK)."""
    info = build_info([apk])
    if info is None or info.get("tier") != "standard":
        raise SystemExit(f"{apk}: not a standard build (only standard builds are published)")
    if not info["patch_file"].get("official"):
        raise SystemExit(f"{apk}: built with an unofficial patch file; build it with the release's own")
    have, pinned = languages([apk])
    want = pinned if REFERENCE_LANGUAGES == "all" else {"English"}
    if have != want:
        raise SystemExit(f"{apk}: its languages are {', '.join(sorted(have)) or 'none'}; the reference is "
                         f"{REFERENCE_WORDS[REFERENCE_LANGUAGES]} ({', '.join(sorted(want))}): build it from that set")
    return {"patcher": info["patcher"], "product": info["product"], "patch_file_version": info["patch_file"]["version"],
            "patch_file_sha256": info["patch_file"]["sha256"], "input_apk_sha256": info["input_apk_sha256"],
            "content_sha256": info["content_sha256"], "sha256": file_sha256(apk), "size": apk.stat().st_size,
            "entries": entry_hashes([apk])}


def load(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != FORMAT:
        raise SystemExit(f"{path}: format {data.get('format')!r}, this program reads format {FORMAT}")
    return list(data.get("records", []))


def dump(records: list[dict]) -> str:
    return json.dumps({"format": FORMAT, "records": records}, indent=1, sort_keys=True) + "\n"


def known(extra: list[Path] = ()) -> list[dict]:
    """The records this program knows: its own, a release's file next to it (or in the data folder), and `extra`."""
    from arcane_patcher import patchfile

    files = [BUNDLED] if BUNDLED.is_file() else []
    for d in patchfile.search_dirs():
        if d.is_dir():
            files += sorted(d.glob(ASSET.format(version="*")))
    out = []
    for f in [*files, *extra]:
        out += load(Path(f))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="add standard builds to the published records (maintainers)")
    sub = ap.add_subparsers(dest="command", required=True)
    a = sub.add_parser("add", help="record standard builds (the release's offline and multi APKs)")
    a.add_argument("apks", type=Path, nargs="+")
    a.add_argument("--asset", type=Path, help="also write this release's records to this file (attach it to the "
                                              "release as arcane-standard-<version>.json)")
    args = ap.parse_args(argv)
    new = [record(p) for p in args.apks]
    existing = load(BUNDLED) if BUNDLED.is_file() else []
    keys = {(r["patcher"], r["patch_file_sha256"], r["product"]) for r in new}
    records = [r for r in existing if (r["patcher"], r["patch_file_sha256"], r["product"]) not in keys] + new
    BUNDLED.write_text(dump(records), encoding="utf-8", newline="\n")
    if args.asset:
        args.asset.parent.mkdir(parents=True, exist_ok=True)
        args.asset.write_text(dump(new), encoding="utf-8", newline="\n")
    for r in new:
        print(f"{r['product']}: sha256 {r['sha256']}  ({r['size']} bytes; patcher {r['patcher']}, patch file "
              f"{r['patch_file_version']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
