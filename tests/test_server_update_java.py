"""The offline launcher's server updates on a desktop JVM (android/offline/java ServerUpdate uses no Android classes):
which update file it takes, and how it puts a server release in place. Needs a JDK."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from arcane_patcher import kit

JAVA = [kit.ANDROID_DIR / "offline" / "java" / "arcane" / "offline" / "ServerUpdate.java",
        kit.ANDROID_DIR / "common" / "java" / "arcane" / "content" / "Files.java"]
pytestmark = pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="no JDK")


@pytest.fixture(scope="module")
def classes(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("classes")
    subprocess.run(["javac", "-nowarn", "--release", "11", "-d", str(out), *map(str, JAVA)], check=True)
    return out


def run(classes: Path, *args) -> str:
    return subprocess.run(["java", "-cp", str(classes), "arcane.offline.ServerUpdate", *map(str, args)], check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout.strip()


def release_zip(path: Path, main: str = "# server\n") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("src/arcane_server/__main__.py", main)
        z.writestr("content/clients/v29.json", "{}")
        z.writestr("proto/serverproto.proto", "")
        z.writestr("LICENSE", "x")
    return path


def update_file(path: Path, version: str = "0.3.3", min_app: str = "0.7.0", zip_path: Path | None = None,
                **zip_fields) -> Path:
    """An update file as the server's tools/android_package.py writes it (indent 1, sorted keys)."""
    data = zip_path.read_bytes() if zip_path else b"x"
    z = {"name": f"arcane-server-android-{version}.zip", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    z.update(zip_fields)
    path.write_text(json.dumps({"format": 1, "version": version, "min_app": min_app, "zip": z}, indent=1,
                               sort_keys=True) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("a, b, want", [("0.3.3", "0.3.2", "1"), ("0.3.2", "0.3.10", "-1"), ("1.2", "1.2.0", "0"),
                                        ("0.10.0", "0.9.9", "1"), ("x", "0", "0")])
def test_versions_compare_by_number(classes, a, b, want):
    assert run(classes, "compare", a, b) == want


@pytest.mark.parametrize("in_use, app, want", [
    ("0.3.2", "0.7.0", "DOWNLOAD"),  # newer, and the app is new enough
    ("0.3.2", "0.8.1", "DOWNLOAD"),
    ("0.3.2", "0.6.0", "NEEDS_NEWER_APP"),  # the server needs a newer app: tell the player to rebuild
    ("0.3.3", "0.7.0", "NONE"),  # the one in use
    ("0.3.4", "0.7.0", "NONE"),  # older than the one in use: never back
    ("0", "0.7.0", "DOWNLOAD"),  # a development build's server of no known version
])
def test_an_update_is_taken_only_when_newer_and_the_app_is_new_enough(classes, tmp_path, in_use, app, want):
    assert run(classes, "decide", update_file(tmp_path / "u.json"), in_use, app) == want


@pytest.mark.parametrize("change, reason", [
    ({"name": "../../evil.zip"}, "bad zip name"),
    ({"name": "arcane-server-android-0.3.4.zip"}, "bad zip name"),  # another version's zip
    ({"sha256": "ABC"}, "bad sha256"),
    ({"size": 0}, "bad size"),
])
def test_an_update_file_naming_another_or_no_file_is_refused(classes, tmp_path, change, reason):
    assert run(classes, "decide", update_file(tmp_path / "u.json", **change), "0.3.2", "0.7.0").startswith(
        f"refused: {reason}")


def test_a_damaged_or_unknown_update_file_is_refused(classes, tmp_path):
    for text in ("", "{", '{"format": 2, "zip": {}}', "[]", '{"format": 1, "version": "0.3.3"}'):
        (tmp_path / "u.json").write_text(text, encoding="utf-8")
        assert run(classes, "decide", tmp_path / "u.json", "0.3.2", "0.7.0").startswith("refused: ")


def test_a_release_is_put_in_place_whole_and_older_ones_go(classes, tmp_path):
    d = tmp_path / "server"
    z1 = release_zip(tmp_path / "a.zip", "# 0.3.3\n")
    assert run(classes, "install", update_file(tmp_path / "u1.json", "0.3.3", zip_path=z1), z1, d) == "installed 0.3.3"
    assert not z1.exists()  # the download is removed once unpacked
    (d / "0.3.3" / "src/arcane_server/__pycache__").mkdir()  # something left over must not survive the next one
    z2 = release_zip(tmp_path / "b.zip", "# 0.3.4\n")
    assert run(classes, "install", update_file(tmp_path / "u2.json", "0.3.4", zip_path=z2), z2, d) == "installed 0.3.4"
    assert sorted(p.name for p in d.iterdir()) == ["0.3.4", "current"]
    assert (d / "0.3.4/src/arcane_server/__main__.py").read_text(encoding="utf-8") == "# 0.3.4\n"


@pytest.mark.parametrize("field, value, reason", [("sha256", "0" * 64, "sha256"), ("size", 3, "size")])
def test_a_zip_that_does_not_match_the_update_file_is_deleted(classes, tmp_path, field, value, reason):
    d = tmp_path / "server"
    z = release_zip(tmp_path / "a.zip")
    out = run(classes, "install", update_file(tmp_path / "u.json", zip_path=z, **{field: value}), z, d)
    assert out.startswith(f"Mismatch: {reason}")
    assert not z.exists() and not (d / "current").exists()


def test_a_zip_that_is_no_server_release_is_not_used(classes, tmp_path):
    d = tmp_path / "server"
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("README.md", "x")
    assert run(classes, "install", update_file(tmp_path / "u.json", zip_path=z), z, d).startswith("Mismatch: not a server")
    assert not (d / "current").exists() and not (d / "0.3.3").exists()


def test_the_server_in_use_is_the_newer_of_the_apks_and_the_update(classes, tmp_path):
    d = tmp_path / "server"
    assert run(classes, "inuse", d, "0.3.2") == "0.3.2"  # no update yet
    z = release_zip(tmp_path / "a.zip")
    run(classes, "install", update_file(tmp_path / "u.json", "0.3.3", zip_path=z), z, d)
    assert run(classes, "inuse", d, "0.3.2") == "0.3.3"
    # a newer APK carries 0.3.4 itself: its own server runs and the older update is removed
    assert run(classes, "inuse", d, "0.3.4") == "0.3.4" and not d.exists()


RELEASES = "https://github.com/phstudy/arcane-server/releases"


def hops(classes: Path, base: str, *urls: str) -> dict[str, tuple[bool, bool]]:
    """url -> (allowed as the start, allowed as a redirect)."""
    out = run(classes, "hops", base, *urls).splitlines()
    return {line.split(" start ")[0]: (" start yes " in line, line.endswith(" hop yes")) for line in out}


def test_redirects_may_go_to_any_github_download_host_over_https(classes):
    """GitHub has moved its download host before (objects. to release-assets.githubusercontent.com): any host under
    githubusercontent.com is a redirect the update follows, so a move does not cut installed apps off."""
    got = hops(classes, RELEASES, "https://objects.githubusercontent.com/x", "https://release-assets.githubusercontent.com/x",
               "https://github.com/phstudy/arcane-server/releases/download/v0.3.3/a.zip", "https://GitHub.com./x")
    assert all(hop for _, hop in got.values())


def test_lookalike_hosts_and_plain_http_are_refused(classes):
    got = hops(classes, RELEASES, "https://evilgithubusercontent.com/x", "https://githubusercontent.com.evil.com/x",
               "https://githubusercontent.com/x", "http://release-assets.githubusercontent.com/x",
               "http://github.com/x", "https://github.com.evil.com/x")
    assert got == {u: (False, False) for u in got}


def test_the_update_starts_only_at_github_com(classes):
    got = hops(classes, RELEASES, "https://release-assets.githubusercontent.com/x", "https://example.com/x",
               RELEASES + "/latest/download/arcane-server-update.json")
    assert got["https://release-assets.githubusercontent.com/x"][0] is False  # a download host, never the start
    assert got["https://example.com/x"] == (False, False)
    assert got[RELEASES + "/latest/download/arcane-server-update.json"] == (True, True)


def test_a_debug_base_allows_its_own_origin_only(classes):
    got = hops(classes, "http://10.0.2.2:8765/rel", "http://10.0.2.2:8765/rel/latest/download/x",
               "https://release-assets.githubusercontent.com/x", "https://10.0.2.2:8765/x")
    assert got["http://10.0.2.2:8765/rel/latest/download/x"] == (True, True)
    assert got["https://release-assets.githubusercontent.com/x"] == (False, False)
    assert got["https://10.0.2.2:8765/x"] == (False, False)


def test_a_standard_build_never_takes_the_debug_base(classes):
    """The published (standard) builds always update from github.com; only another build follows the debug property."""
    assert run(classes, "base", "standard", "http://10.0.2.2:8765/rel") == RELEASES
    assert run(classes, "base", "custom", "http://10.0.2.2:8765/rel/") == "http://10.0.2.2:8765/rel"
    assert run(classes, "base", "custom", "-") == RELEASES
    assert run(classes, "base", "", "-") == RELEASES
