"""Switching between the two kinds of build on one phone (they install over each other: same package and key), with
the launchers' own code on a desktop JVM (android/common/java arcane.content.Leftovers, run at every start before the
game): a build that carries the content set removes the imported copy and once the game's bundle cache; a build that
imports it keeps both and re-arms the cache clearing. Every direction and starting state, and back again."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from arcane_patcher import kit

CONTENT = kit.ANDROID_DIR / "common" / "java" / "arcane" / "content"
pytestmark = pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="no JDK")


@pytest.fixture(scope="module")
def classes(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("classes")
    subprocess.run(["javac", "-nowarn", "--release", "11", "-d", str(out), str(CONTENT / "Leftovers.java"),
                    str(CONTENT / "Files.java")], check=True)
    return out


class Phone:
    """The app's folders: external files (the imported set, the game's bundle cache) and internal files."""

    def __init__(self, root: Path):
        self.ext, self.files = root / "ext", root / "files"
        self.ext.mkdir(parents=True)
        self.files.mkdir(parents=True)

    def imported(self) -> None:  # what a build that imports the set leaves after its import
        (self.ext / "arcane_data" / "content" / "v29" / "assets").mkdir(parents=True)
        (self.ext / "arcane_data" / ".import_complete").write_text("", encoding="utf-8")

    def played(self) -> None:  # the game downloaded and cached bundles
        (self.ext / "UnityCache" / "Shared" / "bundle").mkdir(parents=True, exist_ok=True)

    def start(self, classes: Path, kind: str) -> None:
        subprocess.run(["java", "-cp", str(classes), "arcane.content.Leftovers", kind, str(self.ext), str(self.files)],
                       check=True)

    @property
    def has_import(self) -> bool:
        return (self.ext / "arcane_data").exists()

    @property
    def has_cache(self) -> bool:
        return (self.ext / "UnityCache").exists()


def test_import_build_then_bundled_build_clears_the_import_and_the_cache(classes, tmp_path):
    phone = Phone(tmp_path)
    phone.start(classes, "imported")
    phone.imported()
    phone.played()
    (phone.ext / "arcane_data.tmp").mkdir()  # an interrupted import
    phone.start(classes, "imported")  # an import build keeps what it uses
    assert phone.has_import and phone.has_cache
    phone.start(classes, "bundled")  # updated to a build that carries the set
    assert not phone.has_import and not phone.has_cache and not (phone.ext / "arcane_data.tmp").exists()


def test_bundled_build_then_import_build_needs_a_new_import(classes, tmp_path):
    """From a build with the content set to one without: nothing imported (the setup screen asks for the zip), and a
    later switch back clears the cache the import build's game made."""
    phone = Phone(tmp_path)
    phone.start(classes, "bundled")
    assert not phone.has_import
    phone.start(classes, "imported")
    assert not phone.has_import  # DataImport.isImported is false: the setup screen asks for the zip
    phone.imported()
    phone.played()
    phone.start(classes, "imported")
    assert phone.has_import and phone.has_cache
    phone.start(classes, "bundled")  # and back: the cache is cleared again (the marker was re-armed)
    assert not phone.has_import and not phone.has_cache


def test_the_cache_is_cleared_once_per_switch(classes, tmp_path):
    """A build with the content set clears the bundle cache only on its first start, not at every start."""
    phone = Phone(tmp_path)
    phone.played()
    phone.start(classes, "bundled")
    assert not phone.has_cache
    phone.played()  # (a cache made afterwards: not by this build, but it is left alone)
    phone.start(classes, "bundled")
    assert phone.has_cache


def test_the_launchers_call_it_before_the_game(tmp_path):
    """Both launchers' providers (created before any activity) run AppContent.prepare, which hands the build's kind
    to Leftovers; DataImport keeps its copy where Leftovers looks."""
    android = kit.ANDROID_DIR
    for provider in (android / "offline/java/arcane/offline/ServerProvider.java",
                     android / "multiplayer/java/arcane/multiplayer/ProxyProvider.java"):
        assert "AppContent.prepare(" in provider.read_text(encoding="utf-8"), provider.name
    app = (CONTENT / "AppContent.java").read_text(encoding="utf-8")
    assert "Leftovers.prepare(isBundled(ctx)" in app
    assert "Leftovers.IMPORTED" in (CONTENT / "DataImport.java").read_text(encoding="utf-8")


def test_an_import_build_removes_what_the_offline_server_unpacked(classes, tmp_path):
    """From a build with the content set to one without: the offline server's unpacked files of the set
    (files/arcane_offline/data, about 90 MiB, unused by an import build) are removed; its database stays."""
    phone = Phone(tmp_path)
    phone.start(classes, "bundled")
    data = phone.files / "arcane_offline" / "data" / "content" / "v29"
    data.mkdir(parents=True)
    (data / "gamedata-static.bin").write_bytes(b"x" * 1000)
    (phone.files / "arcane_offline" / "arcane.sqlite3").write_bytes(b"accounts")
    phone.start(classes, "imported")
    assert not (phone.files / "arcane_offline" / "data").exists()
    assert (phone.files / "arcane_offline" / "arcane.sqlite3").read_bytes() == b"accounts"


def test_the_setup_screen_says_why_it_asks_again(classes, tmp_path):
    """An import build installed over a build with the content set marks it (SWITCHED_TO_IMPORT), so the setup screen
    says the zip is asked for again because of the switch; a first install and a finished import do not."""
    first = Phone(tmp_path / "first")
    first.start(classes, "imported")
    assert not (first.files / "switched_to_import").exists()
    phone = Phone(tmp_path / "switch")
    phone.start(classes, "bundled")
    phone.start(classes, "imported")
    assert (phone.files / "switched_to_import").exists()
    phone.start(classes, "imported")  # still not imported: still says so
    assert (phone.files / "switched_to_import").exists()
    (phone.files / "switched_to_import").unlink()  # what DataImport does when the import completes (Leftovers.imported)
    phone.start(classes, "imported")
    assert not (phone.files / "switched_to_import").exists()
    phone.start(classes, "bundled")
    assert not (phone.files / "switched_to_import").exists()
    leftovers = (CONTENT / "Leftovers.java").read_text(encoding="utf-8")
    assert "imported once more" in leftovers and "Leftovers.imported(" in (CONTENT / "DataImport.java").read_text(
        encoding="utf-8")
    for setup in ("offline/java/arcane/offline/SetupActivity.java", "multiplayer/java/arcane/multiplayer/SetupActivity.java"):
        assert "Leftovers.reimportReason(" in (kit.ANDROID_DIR / setup).read_text(encoding="utf-8"), setup
    server = (kit.ANDROID_DIR / "offline/java/arcane/offline/OfflineServer.java").read_text(encoding="utf-8")
    assert "Leftovers.BUNDLED_SERVER_DATA" in server  # the folder the server writes is the one removed


def test_a_new_install_forgets_the_games_cached_localization(classes, tmp_path):
    """The game caches each downloaded Loc file under its localization version id (cache/localization), which an
    update does not change: what an earlier build served (English, for a language its pins did not match) stayed.
    At the first start of each install (lastUpdateTime) the launchers remove that cache, in both cache dirs; later
    starts of the same install keep it."""
    phone = Phone(tmp_path)
    caches = [tmp_path / "cache", tmp_path / "ext-cache"]
    def start(install):
        subprocess.run(["java", "-cp", str(classes), "arcane.content.Leftovers", "bundled", str(phone.ext),
                        str(phone.files), install, *map(str, caches)], check=True)
    def cache_german():
        for c in caches:
            (c / "localization").mkdir(parents=True, exist_ok=True)
            (c / "localization" / "loc_German.bin").write_bytes(b"English text kept as German")
    cache_german()  # left by the old build
    start("1000")  # the update's first start
    assert not any((c / "localization").exists() for c in caches)
    cache_german()  # the game fetched it again, right this time
    start("1000")  # the same install again: kept
    assert all((c / "localization" / "loc_German.bin").exists() for c in caches)
    start("2000")  # the next update
    assert not any((c / "localization").exists() for c in caches)
    app = (CONTENT / "AppContent.java").read_text(encoding="utf-8")
    assert "Leftovers.forgetCachedLocalization(" in app and "lastUpdateTime" in app
    assert "getCacheDir()" in app and "getExternalCacheDir()" in app


def test_what_is_removed_is_gone_at_once_and_deleted_later(classes, tmp_path):
    """The update's first start moves the folders to remove into a trash (a rename: the game and the server never
    see them again, and the first screen is not held up by deleting gigabytes); the trash is emptied on a background
    thread, and a trash a killed process left is emptied at the next start."""
    import os

    phone = Phone(tmp_path)
    phone.imported()
    phone.played()
    env = {**os.environ, "ARCANE_KEEP_TRASH": "1"}  # as if the process was killed before the background deletion
    subprocess.run(["java", "-cp", str(classes), "arcane.content.Leftovers", "bundled", str(phone.ext),
                    str(phone.files)], check=True, env=env)
    assert not phone.has_import and not phone.has_cache
    trash = phone.ext / ".arcane_trash"
    assert sorted(p.name.split("-")[0] for p in trash.iterdir()) == ["UnityCache", "arcane_data"]
    phone.start(classes, "bundled")  # the next start: emptied
    assert not trash.exists()
    app = (CONTENT / "AppContent.java").read_text(encoding="utf-8")
    assert "Leftovers.emptyTrash(" in app and "new Thread(" in app
