"""The arcane-patcher command line: the standard products take only the game APK and the content set and refuse any
other option with a pointer to the advanced command; the advanced command's options reach patch(); a patch file
without a server is reported clearly. The parsers are made from products.py."""

import inspect
import sys
from pathlib import Path

import pytest

from arcane_patcher import cli, patch, products

STD = ["--apk", "in.apk", "--content", "c.zip"]


def _build(monkeypatch, argv):
    seen = {}
    monkeypatch.setattr(patch, "patch", lambda *a, **k: seen.update(args=a, kw=k))
    monkeypatch.setattr(cli, "_doctor", lambda a: [])  # the requirements are doctor's tests
    assert cli.main(argv) == 0
    return seen


@pytest.mark.parametrize("variant", ["offline", "multi"])
def test_a_standard_build_takes_the_apk_and_the_content_set_only(monkeypatch, variant):
    seen = _build(monkeypatch, ["build", variant, *STD])
    out = Path("in-multiplayer.apk" if variant == "multi" else "in-offline.apk")
    assert seen["args"] == (Path("in.apk"), out, variant)
    kw = seen["kw"]
    assert kw["standard"] is True and kw["keystore"] is None and kw["patch_file"] is None
    assert products.changed_options(**kw) == []  # every value the standard one
    assert _build(monkeypatch, ["build", variant, *STD, "--out", "o.apk"])["args"][1] == Path("o.apk")


@pytest.mark.parametrize("option", [f for f in products.ADVANCED_ONLY if f.kind != "secret"], ids=lambda f: f.key)
def test_a_standard_build_refuses_every_advanced_option(monkeypatch, capsys, option):
    """Each option only the advanced build takes (from the one list) is refused by both standard commands, and the
    message names the advanced command."""
    forms = [[option.flag]] if option.kind in ("flag",) else [[option.flag, "x"]]
    if option.kind == "switch":
        forms = [["--no-" + option.flag[2:]], [option.flag]]
    for variant in ("offline", "multi"):
        if variant not in option.variants:
            continue
        for form in forms:
            with pytest.raises(SystemExit) as e:
                cli.main(["build", variant, *STD, *form])
            assert e.value.code == 2
            err = capsys.readouterr().err
            assert "is an advanced option" in err and f"arcane-patcher build advanced {variant}" in err, form


def test_advanced_options_reach_the_build(monkeypatch):
    seen = _build(monkeypatch, ["build", "advanced", "multi", *STD, "--out", "o.apk", "--keystore", "k", "--label",
                                "Mine", "--no-ad-rewards", "--version-code", "2026112001", "--patch", "p.zip",
                                "--allow-unofficial"])
    kw = seen["kw"]
    assert seen["args"] == (Path("in.apk"), Path("o.apk"), "multi")
    assert kw["standard"] is False and kw["keystore"] == Path("k") and kw["label"] == "Mine"
    assert kw["ad_rewards"] is False and kw["guest_login"] is True
    assert kw["version_code"] == 2026112001 and kw["ks_alias"] == "androiddebugkey"
    assert kw["patch_file"] == Path("p.zip") and kw["allow_unofficial"] is True
    assert set(products.changed_options(**kw)) == {"--keystore", "--label", "--no-ad-rewards", "--version-code",
                                                   "--patch", "--allow-unofficial"}
    imp = _build(monkeypatch, ["build", "advanced", "offline", "--apk", "a.apk", "--import-on-phone"])["kw"]
    assert imp["import_on_phone"] is True and imp["content"] is None and imp["keystore"] is None
    with pytest.raises(SystemExit):
        cli.main(["build", "advanced", "offline", *STD, "--emulator-zip", "z", "--server-dir", "d"])


def test_every_field_of_the_list_reaches_the_build_and_the_window():
    """The one list's fields are patch()'s keywords (or how they reach it), the client changes are the rules' option
    sets, and the window shows each field of each product."""
    from arcane_patcher import gui

    params = set(inspect.signature(patch.patch).parameters)
    renamed = {"patch": "patch_file", "password": None, "out": None, "apk": None}
    for f in products.FIELDS:
        name = renamed.get(f.key, f.key)
        assert name is None or name in params, f.key
    assert {k for k, _ in products.CLIENT_CHANGES} == set(patch.OPTION_SETS)
    assert {k for k, _ in products.CLIENT_CHANGES} == set(inspect.signature(patch.options_plan).parameters) - {"spec"}
    for tier in (products.STANDARD, products.ADVANCED):
        for variant in products.VARIANTS:
            assert [f.key for f in gui.visible_fields(tier, variant)] == [f.key for f in products.fields(tier, variant)]


def test_help_carries_the_descriptions(capsys):
    for argv in (["build", "--help"], ["build", "offline", "--help"], ["build", "multi", "--help"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
        out = capsys.readouterr().out
        assert "Size:" in out or "about 1.9 GB" in out
    with pytest.raises(SystemExit):
        cli.main(["build", "multi", "--help"])
    out = capsys.readouterr().out
    version, page = products.server_release()
    assert f"Arcane Server {version}" in out and page in out.replace("\n", "")
    assert "--keystore" not in out  # advanced options are not shown on a standard command


def test_only_two_products_and_no_server_option():
    for argv in (["build", "single", *STD], ["build", "multi", *STD, "--server", "http://x"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 2  # argparse usage error


def test_offline_without_a_server(tmp_path, monkeypatch, capsys):
    """A patch file without a server release: the offline build is refused before anything is built, with the
    options that give one."""
    from conftest import make_patch_file

    pf = make_patch_file(tmp_path / "pf", sign=False)
    out = tmp_path / "out" / "offline.apk"
    with pytest.raises(SystemExit, match="cannot build"):
        cli.main(["build", "advanced", "offline", "--apk", str(tmp_path / "a.apk"), "--out", str(out), "--content",
                  str(tmp_path / "c.zip"), "--patch", str(pf), "--allow-unofficial"])
    printed = capsys.readouterr().out
    assert "holds no server release" in printed and "--emulator-zip PATH" in printed
    assert not out.parent.exists()


def test_output_goes_out_line_by_line_into_a_pipe(monkeypatch):
    """The window reads a build's output from a pipe as it comes; the packaged program ignores PYTHONUNBUFFERED, so
    the command line makes its own output line-buffered (else the window showed nothing until the build ended)."""
    import io

    piped = {name: io.TextIOWrapper(io.BytesIO(), encoding="cp1252") for name in ("stdout", "stderr")}
    for name, stream in piped.items():
        monkeypatch.setattr(sys, name, stream)
    cli.main(["notices"])
    assert all(stream.line_buffering and stream.encoding == "utf-8" for stream in piped.values())


def test_window_output_name_follows_the_product_and_apk():
    """The Output name the window filled in follows a switch of product or APK; one the user chose stays."""
    from arcane_patcher import gui

    apk = "/games/game.apk"
    filled = gui.default_out(apk, "offline")
    assert filled.endswith("game-offline.apk")
    assert gui.follow_out(filled, apk, "offline", apk, "multi").endswith("game-multiplayer.apk")
    assert gui.follow_out("", apk, "offline", apk, "multi").endswith("game-multiplayer.apk")
    assert gui.follow_out(filled, apk, "offline", "/games/other.apk", "offline").endswith("other-offline.apk")
    assert gui.follow_out("/mine/app.apk", apk, "offline", apk, "multi") == "/mine/app.apk"
