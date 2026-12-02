"""doctor (what a build needs, with hints: the patch file first), the kit check, and the window's commands (it only
fills in options)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from conftest import APK, fake_kit, keys_for_tests, make_patch_file, needs_apk

from arcane_patcher import cli, doctor, gui, kit


def test_kit_checks(tmp_path):
    assert "the kit is missing" in kit.problems(tmp_path / "none")[0]
    k = fake_kit(tmp_path / "kit")
    assert kit.problems(k) == []
    (k / "offline.dex").write_bytes(b"other")
    assert kit.problems(k) == ["kit file damaged: offline.dex"]
    info = json.loads((k / "kit.json").read_text(encoding="utf-8"))
    info["inputs"] = "0" * 64
    (k / "kit.json").write_text(json.dumps(info), encoding="utf-8")
    assert any("other sources" in p for p in kit.problems(k))


def test_kit_inputs_follow_the_sources(tmp_path):
    src = tmp_path / "android"
    shutil.copytree(kit.ANDROID_DIR, src)
    before = kit.inputs_hash(src)
    java = next(src.rglob("*.java"))
    java.write_text(java.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    assert kit.inputs_hash(src) != before


@pytest.fixture
def no_default_patch_file(monkeypatch, tmp_path):
    from arcane_patcher import patchfile

    monkeypatch.setattr(patchfile, "search_dirs", lambda: [tmp_path / "nowhere"])


def test_doctor_lists_missing_pieces_with_hints(tmp_path, no_default_patch_file):
    found = doctor.checks("multi", apk=tmp_path / "game.apk", keystore=tmp_path / "k.keystore",
                          out=tmp_path / "out.apk", env={})
    by = {c.name: c for c in found}
    assert not by["patch file"].ok and "arcane-patch-<version>.zip" in by["patch file"].hint
    assert not by["APK"].ok and "v29.0" in by["APK"].hint
    assert not by["keystore"].ok and "keystore new" in by["keystore"].hint
    assert by["output"].ok
    text = doctor.report(found)
    assert "[missing] patch file" in text and "-> download the current arcane-patch" in text
    assert {c.name for c in doctor.blocking(found)} == {"patch file", "APK", "keystore"}
    # without a keystore: the community key, nothing to make
    by = {c.name: c for c in doctor.checks("multi", env={})}
    assert by["signing"].ok and "community key" in by["signing"].detail and "keystore" not in by


def test_doctor_patch_file_trust(tmp_path, monkeypatch):
    """Found, signature, compatible: an official file passes; an unsigned one is blocking unless allowed, then a
    warning; one for a newer patcher is blocking."""
    from arcane_patcher import patchfile

    official = make_patch_file(tmp_path / "a")
    monkeypatch.setattr(patchfile, "TRUSTED_KEYS", keys_for_tests())
    by = {c.name: c for c in doctor.checks(patch_file=official)}
    assert by["patch file"].ok and "version 1.2.3" in by["patch file"].detail and "v29.0" in by["patch file"].detail
    assert by["signature"].ok and "official" in by["signature"].detail and by["compatible"].ok
    unsigned = make_patch_file(tmp_path / "b", sign=False)
    by = {c.name: c for c in doctor.checks(patch_file=unsigned)}
    assert not by["signature"].ok and by["signature"].blocking and "--allow-unofficial" in by["signature"].hint
    by = {c.name: c for c in doctor.checks(patch_file=unsigned, allow_unofficial=True)}
    assert not by["signature"].ok and not by["signature"].blocking and "UNOFFICIAL" in by["signature"].detail
    newer = make_patch_file(tmp_path / "c", edit=lambda info, files: info.update(min_patcher="99.0"))
    by = {c.name: c for c in doctor.checks(patch_file=newer)}
    assert not by["compatible"].ok and "download the current patcher" in by["compatible"].hint
    broken = tmp_path / "arcane-patch-9.zip"
    broken.write_bytes(b"not a zip")
    by = {c.name: c for c in doctor.checks(patch_file=broken)}
    assert not by["patch file"].ok and "not a patch file" in by["patch file"].detail


def test_doctor_rules_for_the_apk(tmp_path, monkeypatch, patch_file):
    """With an APK: whether the patch file has rules for its game library's build-id."""
    from arcane_patcher import patch

    monkeypatch.setattr(patch, "read_inputs", lambda apk: patch.Inputs(Path(apk), []))
    monkeypatch.setattr(patch, "input_package", lambda inputs: "com.example.game")
    monkeypatch.setattr(patch, "read_game_lib", lambda inputs: b"\x7fELF" + bytes(0x100))  # no build-id
    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    by = {c.name: c for c in doctor.checks("multi", apk=tmp_path / "game.apk")}
    assert by["APK"].ok and not by["rules"].ok and "has no rules for build-id none" in by["rules"].detail
    assert "v29.0 build 1587910 (build-id 7dfd46f8a9ca" in by["rules"].detail


def test_doctor_offline_needs_a_server(tmp_path, monkeypatch, patch_file):
    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    found = {c.name: c for c in doctor.checks("offline", env={})}
    assert not found["server"].ok and "--emulator-zip" in found["server"].hint
    assert found["downloads"].blocking is False
    found = {c.name: c for c in doctor.checks("offline", emulator_zip=tmp_path, env={})}
    assert not found["server"].ok  # a folder is not a zip
    assert "server" not in {c.name for c in doctor.checks("multi", env={})}


def test_build_stops_on_missing_pieces_before_building(tmp_path, monkeypatch, capsys, no_default_patch_file):
    from arcane_patcher import patch

    def no_build(*a, **k):
        raise AssertionError("the build started")

    monkeypatch.setattr(patch, "patch", no_build)
    with pytest.raises(SystemExit, match="cannot build"):
        cli.main(["build", "multi", "--apk", str(tmp_path / "game.apk"), "--out", str(tmp_path / "o.apk"),
                  "--content", str(tmp_path / "c.zip")])
    assert "-> " in capsys.readouterr().out  # the hints are printed


def test_doctor_exit_code(tmp_path, capsys, no_default_patch_file):
    assert cli.main(["doctor", "multi", "--apk", str(tmp_path / "missing.apk")]) == 1
    assert "thing(s) missing" in capsys.readouterr().out


def test_no_arguments_opens_the_window(monkeypatch):
    opened = []
    monkeypatch.setattr(gui, "run", lambda: opened.append(1) or 0)
    assert cli.main([]) == 0 and opened == [1]


def test_window_only_fills_in_command_line_options():
    from arcane_patcher import products

    std = gui.Form(variant="offline", values={"apk": "/x/game.apkm", "content": "/x/c.zip"})
    args = gui.build_command(std)[len(gui.program()):]
    path = lambda args, flag: Path(args[args.index(flag) + 1])  # noqa: E731  (the platform's separators)
    assert args[:2] == ["build", "offline"] and path(args, "--out") == Path("/x/game-offline")
    assert path(args, "--apk") == Path("/x/game.apkm") and path(args, "--content") == Path("/x/c.zip")
    assert not {f.flag for f in products.ADVANCED_ONLY} & set(args)  # a standard build: nothing else
    f = gui.Form(tier=products.ADVANCED, variant="offline",
                 values={"apk": "/x/game.apkm", "content": "/x/c.zip", "keystore": "/x/k.keystore", "ks_alias": "me",
                         "password": "secret", "label": "Mine", "emulator_zip": "/x/server.zip",
                         "patch": "/x/arcane-patch-1.0.0.zip", "allow_unofficial": True, "ad_rewards": False})
    cmd = gui.build_command(f)
    assert cmd[:len(gui.program())] == gui.program()
    args = cmd[len(gui.program()):]
    assert args[:3] == ["build", "advanced", "offline"]
    assert path(args, "--patch") == Path("/x/arcane-patch-1.0.0.zip") and "--allow-unofficial" in args
    assert "--patch" not in gui.build_command(gui.Form(tier=products.ADVANCED, values={"apk": "/x/a.apk"}))
    assert "--no-ad-rewards" in args and "--guest-login" in args and args[args.index("--label") + 1] == "Mine"
    assert "secret" not in cmd  # the password goes through the environment only
    assert gui.child_env(f)["ARCANE_KS_PASS"] == "secret"
    # every option the window passes is one the command line knows
    for form in (std, f):
        cli.parser().parse_args(gui.build_command(form)[len(gui.program()):])
        cli.parser().parse_args(gui.doctor_command(form)[len(gui.program()):])
    cli.parser().parse_args(gui.keystore_command("/x/new.keystore", "me")[len(gui.program()):])
    assert Path(gui.default_out("/x/game.apk", "multi")) == Path("/x/game-multiplayer.apk")


def test_doctor_counts_every_server_runtimes_download(tmp_path, monkeypatch, patch_file):
    """The downloads check covers CPython for Android of every server runtime the offline APK carries."""
    from arcane_patcher import offline

    asked = []
    monkeypatch.setattr(offline, "cached", lambda url, sha: asked.append(url) or tmp_path)
    assert doctor._downloads(patch_file).ok
    assert asked[0].endswith("aarch64-linux-android.tar.gz") and asked[1].endswith("x86_64-linux-android.tar.gz")


def test_program_runs_this_package():
    assert gui.program() == [sys.executable, "-m", "arcane_patcher"]


@needs_apk
def test_real_v29_doctor_rules_apply(patch_file, monkeypatch):
    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    for variant in ("offline", "multi"):
        by = {c.name: c for c in doctor.checks(variant, apk=APK)}
        assert by["rules"].ok and "rule sets apply" in by["rules"].detail, by["rules"].detail


def test_doctor_for_a_build_without_an_apk_is_not_ready(monkeypatch, patch_file):
    """The window's Check requirements before an APK and a content set are chosen: both missing, with how to get
    them (it said "ready to build", and Build then refused)."""
    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    by = {c.name: c for c in doctor.checks("multi", env={})}
    assert not by["APK"].ok and "v29.0 client" in by["APK"].hint
    assert not by["content set"].ok and "--content" in by["content set"].detail
    assert {c.name for c in doctor.blocking(list(by.values()))} >= {"APK", "content set"}
    assert {"APK", "signing"}.isdisjoint(c.name for c in doctor.checks(env={}))  # no variant: what is there


def test_keystore_hints_fit_the_problem(tmp_path):
    """A wrong password or alias is fixed in the options; only a missing keystore gets the hint to make one (a new
    keystore could not update an app signed with the old one)."""
    from arcane_patcher import apksign

    ks = tmp_path / "my.keystore"
    apksign.create_keystore(ks, "arcane", "right-password")
    hint = lambda alias, env: doctor._keystore(ks, alias, env).hint  # noqa: E731
    assert "password" in hint("arcane", {"ARCANE_KS_PASS": "wrong"}) and "keystore new" not in hint("arcane", {"ARCANE_KS_PASS": "wrong"})
    assert hint("androiddebugkey", {"ARCANE_KS_PASS": "right-password"}).startswith("use one of its keys: --ks-alias arcane")
    assert hint("arcane", {}).startswith("set ARCANE_KS_PASS")
    assert "keystore new" in doctor._keystore(tmp_path / "none.keystore", "arcane", {}).hint
    assert doctor._keystore(ks, "arcane", {"ARCANE_KS_PASS": "right-password"}).ok


def test_doctor_follows_the_product_list(monkeypatch, patch_file):
    """Each field a product requires (products.py) has a check that blocks when it is missing; a standard build has no
    keystore check (the community key) and needs the official patch file."""
    from arcane_patcher import products

    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    for tier in (products.STANDARD, products.ADVANCED):
        for variant in products.VARIANTS:
            blocking = {c.name for c in doctor.blocking(doctor.checks(variant, env={}, standard=tier == "standard"))}
            for f in products.fields(tier, variant):
                if tier in f.required:
                    assert doctor.FIELD_CHECKS[f.key] in blocking, (tier, variant, f.key)
            assert "keystore" not in blocking
    by = {c.name: c for c in doctor.checks("offline", env={}, standard=True)}
    assert by["signing"].ok and "community key" in by["signing"].detail


def test_build_shows_the_notes_before_building(tmp_path, monkeypatch, capsys):
    """A non-blocking note (the phone's app signed with another key) is printed by `build` too, before it builds."""
    from arcane_patcher import patch

    note = doctor.Check("installed app", False, "phone1: app signed with another key", "export, uninstall",
                        blocking=False)
    monkeypatch.setattr(cli, "_doctor", lambda a: [note])
    monkeypatch.setattr(patch, "patch", lambda *a, **k: print("building"))
    cli.main(["build", "multi", "--apk", "a.apk", "--content", "c.zip"])
    out = capsys.readouterr().out
    assert out.index("signed with another key") < out.index("building") and "-> export, uninstall" in out
