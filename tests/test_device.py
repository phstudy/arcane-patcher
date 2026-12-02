"""device.py / doctor's "installed app" check: the signing key of the app a build would update, read from the phone
over adb. A stand-in adb answers from local APKs the way the real one does (pm path, pm list packages, stat, dd over
exec-out), so the real decision runs: the signing block parsed from the last blocks of the file."""

import re
import shutil
from pathlib import Path

import pytest
from test_apksign import _make_apk, rsa_key  # noqa: F401  (rsa_key: fixture)

from arcane_patcher import apksign, device, doctor, signing

SUFFIX = ".multiplayer"


class FakeAdb:
    """`adb` with phones (`serials`; the first holds `installed`: {package: local APK file}). Like the real one through
    device.system_adb, it is wrapped in device.checked_adb by installed_check: a command without -s fails."""

    def __init__(self, installed: dict[str, Path], serial: str = "phone1", others: tuple[str, ...] = ()):
        self.installed, self.serial, self.others = installed, serial, others
        self.calls = []

    def path_of(self, package):
        return f"/data/app/~~x/{package}-1/base.apk"

    def __call__(self, args):
        self.calls.append(args)
        if args == ["devices"]:
            rows = "".join(f"{s}\tdevice\n" for s in (self.serial, *self.others))
            return f"List of devices attached\n{rows}emulator-5560\toffline\n\n".encode()
        assert args[:2] == ["-s", self.serial], args  # only the chosen phone is ever asked
        rest = args[2:]
        files = {self.path_of(p): f for p, f in self.installed.items()}
        if rest[:3] == ["shell", "pm", "path"]:
            return f"package:{self.path_of(rest[3])}\n".encode() if rest[3] in self.installed else b""
        if rest[:3] == ["shell", "pm", "list"]:
            return "".join(f"package:{p}\n" for p in [*self.installed, "com.example.other"]).encode()
        if rest[:2] == ["shell", "stat"]:
            return f"{files[rest[4]].stat().st_size}\n".encode()
        if rest[0] == "exec-out":
            m = re.fullmatch(r"dd if='([^']+)' bs=(\d+) skip=(\d+) count=(\d+) 2>/dev/null", rest[1])
            path, bs, skip, count = m.group(1), *map(int, m.groups()[1:])
            data = files[path].read_bytes()
            return data[skip * bs:(skip + count) * bs]
        raise AssertionError(args)


def _signed(tmp_path, name, key) -> Path:
    apk = _make_apk(tmp_path / name)
    apksign.sign_apk(apk, key, 24)
    return apk


def _check(pf, adb, keystore=None, env=None, serial=None, dev=False):
    return device.installed_check(pf, "multi", None, None, keystore, "me", env or {}, adb, serial, dev)


def test_installed_with_the_community_key_updates(tmp_path, patch_file):
    apk = _signed(tmp_path, "c.apk", signing.community_key())
    c = _check(patch_file, FakeAdb({"com.example.game" + SUFFIX: apk}))
    assert c.ok and "same key" in c.detail and "com.example.game.multiplayer on phone1" in c.detail


def test_installed_with_another_key_is_explained_first(tmp_path, patch_file, rsa_key):  # noqa: F811
    """An app built with the player's own key (0.4.0): a note with the steps (export, uninstall, install, import),
    for the offline and the multiplayer app."""
    apk = _signed(tmp_path, "own.apk", rsa_key)
    c = _check(patch_file, FakeAdb({"com.example.game" + SUFFIX: apk}))
    assert not c.ok and not c.blocking and "signed with another key" in c.detail
    assert c.hint == device.MIGRATE_MULTI
    off = device.installed_check(patch_file, "offline", None, None, None, "me", {},
                                 FakeAdb({"com.example.game.offline": apk}), dev=False)
    assert not off.ok and "Export" in off.hint and "uninstall" in off.hint and "Import" in off.hint


def test_the_same_own_key_updates(tmp_path, patch_file, rsa_key):  # noqa: F811
    """An advanced build with the player's keystore checks against that key."""
    ks = tmp_path / "me.keystore"
    apksign.create_keystore(ks, "me", "secret-pass")
    key = signing.Signer(signing.key_from_env(ks, "me", {signing.PASSWORD_ENV: "secret-pass"})).signing_key
    apk = _signed(tmp_path, "mine.apk", key)
    adb = FakeAdb({"com.example.game" + SUFFIX: apk})
    assert _check(patch_file, adb, ks, {signing.PASSWORD_ENV: "secret-pass"}).ok
    assert not _check(patch_file, adb).ok  # the community key would not update it


def test_not_installed_and_no_phone(tmp_path, patch_file):
    c = _check(patch_file, FakeAdb({}))
    assert c.ok and "installs as a new app" in c.detail
    none = _check(patch_file, lambda args: b"List of devices attached\n\n")
    assert not none.ok and not none.blocking and "no phone connected" in none.detail
    assert device.installed_check(patch_file, "multi", None, None, None, "me", {}, None).status == "note"  # no adb


def test_only_the_end_of_the_installed_apk_is_read(tmp_path, patch_file):
    apk = _make_apk(tmp_path / "big.apk")
    import zipfile

    with zipfile.ZipFile(apk, "a") as z:
        z.writestr("assets/big.bin", bytes(3 << 20), zipfile.ZIP_STORED)
    apksign.sign_apk(apk, signing.community_key(), 24)
    adb = FakeAdb({"com.example.game" + SUFFIX: apk})
    assert _check(patch_file, adb).ok
    read = sum(int(re.search(r"count=(\d+)", a[3]).group(1)) * 4096 for a in adb.calls if a[2:3] == ["exec-out"])
    assert read < 1 << 20


def test_doctor_lists_it(tmp_path, monkeypatch, patch_file, rsa_key):  # noqa: F811
    monkeypatch.setattr(doctor, "_patch_file", lambda p, allow: ([], patch_file))
    apk = _signed(tmp_path, "own.apk", rsa_key)
    by = {c.name: c for c in doctor.checks("multi", env={}, adb=FakeAdb({"com.example.game" + SUFFIX: apk}),
                                           serial="phone1")}
    assert by["installed app"].status == "note" and "uninstall" in by["installed app"].hint


def test_the_community_key_is_the_published_one():
    from cryptography.hazmat.primitives import hashes

    key = signing.community_key()
    assert key.certificates[0].fingerprint(hashes.SHA256()).hex() == signing.COMMUNITY_CERT_SHA256
    assert key.private_key.key_size == 4096
    assert key.certificates[0].not_valid_after_utc.year == 9999
    text = signing.COMMUNITY_KEY.read_text(encoding="utf-8")
    assert "DELIBERATELY PUBLIC" in text and "verify" in text


def test_a_changed_community_key_file_is_refused(tmp_path, monkeypatch):
    other = tmp_path / "community_key.pem"
    shutil.copy(signing.COMMUNITY_KEY, other)
    text = other.read_text(encoding="utf-8")
    cert_at = text.index("-----BEGIN CERTIFICATE-----")
    other.write_text(text[:cert_at], encoding="utf-8")  # no certificate
    monkeypatch.setattr(signing, "COMMUNITY_KEY", other)
    with pytest.raises(signing.SigningError, match="not the community key"):
        signing.community_key()


# --- which phone -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("connected, serial, env, dev, chosen, why", [
    (["p1"], None, {}, False, "p1", ""),  # the released program, one phone: that one
    (["p1", "p2"], None, {}, False, None, "several phones connected (p1, p2): name one with --serial"),
    ([], None, {}, False, None, "no phone connected"),
    (["p1", "p2"], "p2", {}, False, "p2", ""),  # --serial
    (["p1", "p2"], None, {"ANDROID_SERIAL": "p1"}, False, "p1", ""),  # adb's own variable
    (["p1", "p2"], "p2", {"ANDROID_SERIAL": "p1"}, False, "p2", ""),  # --serial first
    (["p1"], "p9", {}, False, None, "p9 is not connected (connected: p1)"),
    (["p1"], None, {}, True, None, "a development checkout picks no phone by itself"),  # a developer's own phone
    (["emulator-5554"], None, {}, True, None, "a development checkout picks no phone by itself"),
    (["p1"], "p1", {}, True, "p1", ""),  # unless named
])
def test_which_phone(connected, serial, env, dev, chosen, why):
    got, reason = device.choose(connected, serial, env, dev)
    assert got == chosen and reason.startswith(why)


def test_several_phones_ask_for_one(tmp_path, patch_file):
    adb = FakeAdb({}, others=("phone2",))
    c = _check(patch_file, adb)
    assert c.status == "note" and "phone1, phone2" in c.detail and "--serial" in c.hint
    assert adb.calls == [["devices"]]  # no phone was asked anything
    assert _check(patch_file, FakeAdb({}, others=("phone2",)), serial="phone1").ok
    assert _check(patch_file, FakeAdb({}, others=("phone2",)), env={"ANDROID_SERIAL": "phone1"}).ok


def test_a_development_checkout_asks_no_phone_unless_named(tmp_path, patch_file):
    adb = FakeAdb({})
    c = _check(patch_file, adb, dev=True)
    assert c.status == "note" and "development checkout" in c.detail and adb.calls == [["devices"]]
    assert device.development()  # the tests run from a checkout


def test_every_adb_command_names_its_device():
    """checked_adb (around the real adb and every stand-in) refuses a command without -s, with how to fix it."""
    seen = []
    adb = device.checked_adb(lambda args: seen.append(args) or b"")
    adb(["devices"])
    adb(["-s", "p1", "shell", "pm", "path", "x"])
    for bad in (["shell", "pm", "path", "x"], ["exec-out", "dd"], ["-s", "", "shell"], ["install", "a.apk"]):
        with pytest.raises(device.AdbUsageError, match=r"adb -s <serial>"):
            adb(bad)
    assert seen == [["devices"], ["-s", "p1", "shell", "pm", "path", "x"]]


def test_only_device_py_runs_adb():
    """No other module, tool or test starts adb itself: every adb command goes through device.checked_adb."""
    import re

    root = Path(__file__).resolve().parents[1]
    files = [*root.glob("src/arcane_patcher/*.py"), *root.glob("tools/*.py"), *root.glob("packaging/*.py"),
             *root.glob("tests/*.py")]
    starts = re.compile(r"(subprocess\.\w+|Popen|os\.system|check_output)\([^)]*[\"']adb[\"']")
    bad = [f.name for f in files if f.name not in ("device.py", "test_device.py")
           and starts.search(f.read_text(encoding="utf-8"))]
    assert not bad, f"these start adb themselves; use arcane_patcher.device (adb -s <serial>): {bad}"
