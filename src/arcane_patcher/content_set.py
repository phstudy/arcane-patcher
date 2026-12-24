"""The player's content set built into the APK (`build {offline,multi} --content PATH`): one APK with everything in it.

The set the player gives (their content zip, or a folder laid out the same way: content/<client>/...) goes into the
APK, and nothing is imported or downloaded on the phone:

  BUNDLE_ROOT <bundle>                              every bundle of the set (and its CRC seed), stored, data 4-byte
                                                    aligned (apksign.zipalign), in place of the input's files of the
                                                    same name: where the game loads the bundles shipped with the app,
                                                    straight from the APK (no download, no second copy in its cache)
  BUNDLE_ROOT INCLUDED_MANIFEST                     the set's own bundle manifest (its "manifest" bundle, unchanged):
                                                    the game's list of the bundles shipped with the app, so it counts
                                                    every bundle of the set as shipped
  CONTENT_ROOT content/<client>/<everything else>   deflated (bundle list, gamedata, localization): the server unpacks
                                                    these few files on its first start

Only the set's own files go in, so two players with the same set get the same APK whatever else their folder or zip
holds: the bundle list, the bundles it lists, gamedata/, the localization files the release pins exactly (a Loc file
of another version is left out and named: the server and the multiplayer proxy serve that language in English
anyway, so it changes nothing on the phone), and the CRC seed (CRC_SEED: the server's cache of each bundle's Unity
CRC, which spares the phone decompressing every bundle) written again in one form (sorted, only the listed bundles
whose size matches). Anything else in the folder or zip is left out.

Screens the build changes (screens.py) go in instead of the set's own bundles of the same name (ContentSet.replace), with
CHANGED_BUNDLES, their rows in the form of the bundle list: the offline app's server checks the bundles it finds in the
APK against its list, and takes these rows for them. The game itself loads the bundles shipped with the app without
comparing them with a server's list (measured on the device), so the multiplayer app shows them on any server.

The offline launcher hands the server the installed APK to read the set from (ARCANE_CONTENT_ZIP,
ARCANE_CONTENT_ZIP_ROOT = CONTENT_ROOT, ARCANE_CONTENT_ZIP_BUNDLES = BUNDLE_ROOT): the server checks the bundles in place
and keeps no copy. The multiplayer app's proxy answers the game's other downloads (localization, gamedata) from it.

The set is checked before the build: it is the release the patch file serves (content.json's client and the sha256
of its bundle list and gamedata), every bundle of its list is there with its listed size, and it has the English
localization the server falls back to. The project never ships a content set: it comes only from the player at build time.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from arcane_patcher import infile
from arcane_patcher.patch import PatchError

CONTENT_ROOT = "assets/arcane_content/"
BUNDLE_ROOT = "assets/bundles/"
INCLUDED_MANIFEST = "included_manifest"
MANIFEST_BUNDLE = "manifest"
# what the launchers need to read the set from the APK (AppContent): a kit without it would build an APK whose game
# data is never found
LAUNCHER_MARKER = b"Larcane/content/AppContent;"
# what the launchers need to import the set on the phone (an advanced build with --import-on-phone)
IMPORT_MARKER = b"Larcane/content/DataImport;"
# the server setting the offline launcher passes for where the APK holds the bundles: a server release without it
# cannot read the set from the APK
SERVER_MARKER = "ARCANE_CONTENT_ZIP_BUNDLES"
SERVER_CONFIG = "src/arcane_server/config.py"
CHANGED_BUNDLES = "changed_bundles.json"  # the rows of the bundles a build changed (ContentSet.replace)
SERVER_CONTENT = "src/arcane_server/content.py"  # names CHANGED_BUNDLES in a server release that reads it
FALLBACK_LANGUAGE = "English"
CRC_SEED = "assets/.crc_seed.json"
REQUIRED = ("asset_bundle_metadata.json", f"assets/{MANIFEST_BUNDLE}", "gamedata/gamedata-static.bin",
            "gamedata/gamedata-static.json", f"localization/Loc_{FALLBACK_LANGUAGE}.txt")


@dataclass(frozen=True)
class Entry:
    """A file of the set: its path in the set (`rel`), size, and how to read it."""

    rel: str
    size: int
    open: Callable[[], BinaryIO]

    @property
    def stored(self) -> bool:
        return self.rel.startswith("assets/")


class ContentSet:
    """content/<client>/ of a content zip or folder."""

    def __init__(self, path: Path, client: str, localization_sha256: dict[str, str] | None = None):
        self.path, self.client = Path(path), client
        self.localization_sha256 = localization_sha256  # the release's pins (None: every Loc file goes in)
        self._loc_ok: dict[str, bool] = {}
        self._changed: dict[str, bytes] = {}  # files of the build's own, instead of the set's (replace)
        self.prefix = f"content/{client}/"
        self._zip: infile.InputZip | None = None
        self._file = None
        if infile.is_file(self.path):
            self._file = infile.open_input(self.path)
            try:
                self._zip = infile.InputZip(self._file, infile.display_name(self.path))
            except zipfile.BadZipFile:
                self._file.close()
                raise PatchError(f"--content {self.path}: not a zip file") from None
            self._entries = {i.filename[len(self.prefix):]: i for i in self._zip.infolist()
                             if i.filename.startswith(self.prefix) and not i.is_dir()}
        elif self.path.is_dir():
            base = self.path / "content" / client
            self._entries = {f.relative_to(base).as_posix(): f for f in sorted(base.rglob("*")) if f.is_file()} \
                if base.is_dir() else {}
        else:
            raise PatchError(f"--content {self.path}: not found (give your content zip, or a folder holding "
                             f"content/{client}/)")
        if not self._entries:
            raise PatchError(f"--content {self.path} holds no content set {self.prefix} (this build serves the "
                             f"{client} release: give the content set of that release)")
        for rel in self._entries:
            if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
                raise PatchError(f"--content {self.path}: unsafe path {self.prefix}{rel}")

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()
        if self._file is not None:
            self._file.close()

    def __enter__(self) -> ContentSet:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _size(self, rel: str) -> int:
        e = self._entries[rel]
        return e.file_size if isinstance(e, zipfile.ZipInfo) else e.stat().st_size

    def _opener(self, rel: str) -> Callable[[], BinaryIO]:
        e = self._entries[rel]
        if isinstance(e, zipfile.ZipInfo):
            return lambda: self._zip.open(e)
        return lambda: e.open("rb")

    def read(self, rel: str) -> bytes:
        with self._opener(rel)() as f:
            return f.read()

    def replace(self, bundles: dict[str, bytes]) -> None:
        """Put these bundles into the APK instead of the set's own of the same name, and their rows (CHANGED_BUNDLES)."""
        from arcane_patcher import screens

        rows = [screens.row(name, data) for name, data in sorted(bundles.items())]
        self._changed = {f"assets/{name}": data for name, data in bundles.items()}
        self._changed[CHANGED_BUNDLES] = (json.dumps({"bundles": rows}, sort_keys=True) + "\n").encode()

    def _listed(self) -> list[str]:
        """The bundle names of the set's bundle list (empty when it is unreadable: problems() says so)."""
        try:
            meta = json.loads(self.read("asset_bundle_metadata.json").decode("utf-8"))
            return [str(b["bundleName"]) for b in meta.get("bundleInfo", [])]
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            return []

    def _own(self, rel: str, listed: set[str]) -> bool:
        """`rel` is one of the set's own files (what goes into the APK)."""
        if rel.startswith("assets/"):
            return rel == CRC_SEED or rel.removeprefix("assets/") in listed
        if rel.startswith("localization/"):
            return re.fullmatch(r"localization/Loc_[A-Za-z]+\.txt", rel) is not None and self.pinned(rel)
        return rel in ("asset_bundle_metadata.json", "gamedata/gamedata-static.bin", "gamedata/gamedata-static.json")

    def entries(self) -> Iterator[Entry]:
        """The set's own files (_own), bundles last (the small files first: the APK's central directory lists them
        early); the CRC seed in its one form (crc_seed)."""
        listed = set(self._listed())
        for rel in sorted({r for r in self._entries if self._own(r, listed)} | self._changed.keys(),
                          key=lambda r: (r.startswith("assets/"), r)):
            if (ours := self._changed.get(rel)) is not None:
                yield Entry(rel, len(ours), lambda ours=ours: io.BytesIO(ours))
                continue
            if rel == CRC_SEED:
                seed = self.crc_seed(listed)
                if seed is not None:
                    yield Entry(rel, len(seed), lambda seed=seed: io.BytesIO(seed))
                continue
            yield Entry(rel, self._size(rel), self._opener(rel))

    def pinned(self, rel: str) -> bool:
        """The Loc file `rel` is the one the release pins (always, without pins)."""
        if self.localization_sha256 is None:
            return True
        if rel not in self._loc_ok:
            lang = rel.removeprefix("localization/Loc_").removesuffix(".txt")
            want = self.localization_sha256.get(lang)
            self._loc_ok[rel] = want is not None and hashlib.sha256(self.read(rel)).hexdigest() == want
        return self._loc_ok[rel]

    def left_out_languages(self) -> list[str]:
        """The set's Loc files that are not the release's (left out of the APK: served in English)."""
        return [r.removeprefix("localization/") for r in sorted(self._entries)
                if re.fullmatch(r"localization/Loc_[A-Za-z]+\.txt", r) and not self.pinned(r)]

    def crc_seed(self, listed: set[str]) -> bytes | None:
        """The set's CRC seed ({bundle: [size, crc]}) in one form: the listed bundles whose size it records right,
        sorted, compact; None when it has none or it is unreadable (the server then computes the CRCs itself)."""
        try:
            seed = json.loads(self.read(CRC_SEED).decode("utf-8"))
        except (OSError, KeyError, ValueError):
            return None
        if not isinstance(seed, dict):
            return None
        out = {}
        for name, value in seed.items():
            rel = f"assets/{name}"
            if (name in listed and rel in self._entries and isinstance(value, list) and len(value) == 2
                    and rel not in self._changed and all(type(v) is int for v in value)
                    and value[0] == self._size(rel)):
                out[name] = value
        return json.dumps(out, sort_keys=True, separators=(",", ":")).encode() if out else None

    def digest(self) -> str:
        """sha256 over the set's own files as the APK gets them (name and sha256 of each, in order): the same for
        everyone with the same set, whatever holds it (zip or folder, compression, other files)."""
        h = hashlib.sha256()
        for e in self.entries():
            fh = hashlib.sha256()
            with e.open() as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    fh.update(block)
            h.update(f"{e.rel}\0{fh.hexdigest()}\n".encode())
        return h.hexdigest()

    def apk_names(self) -> list[str]:
        return [name for name, _ in self.apk_entries()]

    def write_to(self, w) -> None:
        """Add the set's files to the APK being written (apksign.ZipWriter): bundles stored, read in blocks; the rest
        deflated (apksign.deflate_raw)."""
        for name, e in self.apk_entries():
            with e.open() as src:
                if e.stored:
                    w.add_stream(name, e.size, src)
                else:
                    w.add(name, src.read())

    def apk_entries(self) -> Iterator[tuple[str, Entry]]:
        """(name in the APK, file) for every file the APK gets: the bundles under BUNDLE_ROOT, the set's manifest
        again as INCLUDED_MANIFEST, the rest under CONTENT_ROOT."""
        for e in self.entries():
            if e.stored:
                yield BUNDLE_ROOT + e.rel.removeprefix("assets/"), e
                if e.rel == f"assets/{MANIFEST_BUNDLE}":
                    yield BUNDLE_ROOT + INCLUDED_MANIFEST, e
            else:
                yield f"{CONTENT_ROOT}{self.prefix}{e.rel}", e

    def total_size(self) -> int:
        return sum(self._size(r) for r in self._entries)

    def problems(self, content: dict) -> list[str]:
        """What keeps this set from being the release `content` (the patch file's content.json) describes."""
        out = [f"missing {self.prefix}{r}" for r in REQUIRED if r not in self._entries]
        if out:
            return out
        try:
            meta = json.loads(self.read("asset_bundle_metadata.json").decode("utf-8"))
            listed = {b["bundleName"]: int(b.get("downloadSizeByte", -1)) for b in meta.get("bundleInfo", [])}
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return [f"{self.prefix}asset_bundle_metadata.json is not a bundle list ({e})"]
        if not listed:
            return [f"{self.prefix}asset_bundle_metadata.json lists no bundles"]
        missing = sorted(n for n in listed if f"assets/{n}" not in self._entries)
        if missing:
            out.append(f"{len(missing)} of {len(listed)} bundles missing (e.g. {', '.join(missing[:3])})")
        sized = sorted(n for n, s in listed.items() if f"assets/{n}" in self._entries and self._size(f"assets/{n}") != s)
        if sized:
            out.append(f"{len(sized)} bundles differ in size from the bundle list (e.g. {', '.join(sized[:3])})")
        english = f"localization/Loc_{FALLBACK_LANGUAGE}.txt"
        if self.localization_sha256 and FALLBACK_LANGUAGE in self.localization_sha256 and not self.pinned(english):
            out.append(f"{english} is not this release's (sha256 differs): every language falls back to it")
        want = content.get("metadata_sha256")
        if want and hashlib.sha256(self.read("asset_bundle_metadata.json")).hexdigest() != want:
            out.append("asset_bundle_metadata.json is not this release's bundle list (sha256 differs): the content set of "
                       "another game version")
        want = content.get("gamedata_sha256")
        if want and hashlib.sha256(self.read("gamedata/gamedata-static.bin")).hexdigest() != want:
            out.append("gamedata/gamedata-static.bin is not this release's (sha256 differs): the content set of "
                       "another game version")
        return out


def open_checked(path: Path, content: dict) -> ContentSet:
    """The content set at `path`, checked against the release `content` (PatchError listing every problem)."""
    client = content.get("client", "")
    cs = ContentSet(path, client, content.get("localization_sha256"))
    if problems := cs.problems(content):
        cs.close()
        raise PatchError(f"--content {path} is not the {client} content set:\n  - " + "\n  - ".join(problems))
    return cs


# the most the build adds to the input besides the content set (server runtimes, payload, dex), with room to spare
BUILD_ADDS = 256 << 20


def too_large(apk_size: int, apk_files: int, cs: ContentSet) -> str:
    """Why the APK with this content set could not be signed, "" when it fits (apksign.APK_LIMIT_HINT: under 4 GiB
    and 65535 files), checked before the build writes gigabytes."""
    from arcane_patcher.apksign import APK_LIMIT_HINT

    size = apk_size + cs.total_size() + BUILD_ADDS
    files = apk_files + len(cs._entries) + 64
    if size >= 1 << 32 or files >= 0xFFFF:
        return (f"the APK with this content set would be about {size / (1 << 30):.1f} GiB with about {files} files; "
                f"{APK_LIMIT_HINT}")
    return ""


def launcher_supports(dex: bytes) -> bool:
    """The kit's launcher (offline.dex or multiplayer.dex) reads the content set from the APK."""
    return LAUNCHER_MARKER in dex


def import_supported(dex: bytes) -> bool:
    """The kit's launcher can import the content set on the phone (DataImport)."""
    return IMPORT_MARKER in dex


def server_takes_changed(server_src: Path) -> bool:
    """The server release reads CHANGED_BUNDLES (another would refuse the changed bundles in the APK)."""
    try:
        return CHANGED_BUNDLES in (Path(server_src) / SERVER_CONTENT).read_text(encoding="utf-8")
    except OSError:
        return False


def server_supports(server_src: Path) -> bool:
    """The server release reads the content set from the APK (ARCANE_CONTENT_ZIP_BUNDLES)."""
    try:
        return SERVER_MARKER in (Path(server_src) / SERVER_CONFIG).read_text(encoding="utf-8")
    except OSError:
        return False


def server_zip_supports(release: Path | BinaryIO) -> bool:
    """server_supports for a server release zip, without unpacking it: its path, or the zip open (the release a patch
    file holds, read into memory)."""
    try:
        with (infile.zip_input(release) if isinstance(release, (str, Path))
              else infile.InputZip(release, "the patch file's server release")) as z:
            return SERVER_MARKER in z.read(SERVER_CONFIG).decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile):
        return False
