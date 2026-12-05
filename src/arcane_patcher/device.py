"""The phone connected over USB (adb), for doctor: is the app a build would update already installed, and signed with
another key? Android installs an update only when it is signed with the same key, so an app built with the player's
own key by an earlier patcher (0.4.0 and before had no community key) has to be replaced once: export the accounts,
uninstall, install the new build, import them. doctor says so before the build.

Only the end of the installed APK is read (its signing block), with `dd` over `adb exec-out`; nothing is written to
the phone and nothing is installed.

Which phone (choose): never simply the first one adb lists.
  --serial S, else ANDROID_SERIAL   that device (it must be connected)
  the released program              the one device when exactly one is connected; with several, none: doctor lists
                                    them and asks for --serial
  a source checkout (development)   none unless named: a developer's computer may have a phone of their own plugged
                                    in, and doctor must not reach it on its own
Every adb command but `adb devices` names its device (`-s SERIAL`): checked_adb refuses one that does not, so no
command can fall through to adb's own choice of device.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from arcane_patcher import apksign

# runs `adb ARGS...` and returns its standard output (bytes); raises OSError / CalledProcessError when it fails
Adb = Callable[[list[str]], bytes]

MIGRATE_OFFLINE = ("before installing: open the installed Arcane Offline app and Export… each account (setup screen), "
                   "uninstall it, install the new APK, then Import… the accounts")
MIGRATE_MULTI = ("before installing: the account is on the game server, the phone keeps only its sign-in; connect an "
                 "email in the game's Settings > EMAIL if the server offers it, then uninstall the installed "
                 "Multiplayer app and install the new APK")


def find_adb() -> str | None:
    found = shutil.which("adb")
    if found:
        return found
    from arcane_patcher import sdktools

    for name in ("adb", "adb.exe"):
        p = sdktools.android_sdk() / "platform-tools" / name
        if p.is_file():
            return str(p)
    return None


class AdbUsageError(RuntimeError):
    """An adb command that does not name its device."""


def checked_adb(run: Adb) -> Adb:
    """`run` refusing every adb command but `adb devices` that does not start with `-s SERIAL`."""

    def checked(args: list[str]) -> bytes:
        if args != ["devices"] and not (len(args) >= 3 and args[0] == "-s" and args[1]):
            raise AdbUsageError(f"adb {' '.join(args)}: no device named. Every adb command names its device: "
                                "adb -s <serial> ... (the serial from `adb devices`; doctor takes --serial)")
        return run(args)
    return checked


def system_adb() -> Adb | None:
    exe = find_adb()
    if exe is None:
        return None

    def run(args: list[str]) -> bytes:
        return subprocess.run([exe, *args], check=True, capture_output=True, timeout=60).stdout
    return checked_adb(run)


SERIAL_ENV = "ANDROID_SERIAL"


def development() -> bool:
    """Running from a source checkout, not the released program."""
    return not getattr(sys, "frozen", False)


def choose(connected: list[str], serial: str | None, env, dev: bool) -> tuple[str | None, str]:
    """(the device to check, "") or (None, why none): see the module's docstring."""
    named = serial or env.get(SERIAL_ENV) or None
    listed = ", ".join(connected) or "none"
    if named:
        if named in connected:
            return named, ""
        return None, f"{named} is not connected (connected: {listed})"
    if not connected:
        return None, "no phone connected"
    if dev:
        return None, (f"a development checkout picks no phone by itself (connected: {listed}): name one with --serial "
                      f"or {SERIAL_ENV}")
    if len(connected) > 1:
        return None, f"several phones connected ({listed}): name one with --serial or {SERIAL_ENV}"
    return connected[0], ""


def devices(adb: Adb) -> list[str]:
    rows = [line.split() for line in adb(["devices"]).decode("utf-8", "replace").splitlines()[1:]]
    return [r[0] for r in rows if len(r) >= 2 and r[1] == "device"]


def installed_apk(adb: Adb, serial: str, package: str) -> str | None:
    """The installed base APK's path of `package`, None when it is not installed."""
    out = adb(["-s", serial, "shell", "pm", "path", package]).decode("utf-8", "replace")
    paths = [line[len("package:"):].strip() for line in out.splitlines() if line.startswith("package:")]
    base = [p for p in paths if p.endswith("/base.apk")]
    return (base or paths or [None])[0]


def remote_reader(adb: Adb, serial: str, path: str) -> tuple[Callable[[int, int], bytes], int]:
    """(read(offset, length) of a file on the phone, its size): blocks of it with dd."""
    size = int(adb(["-s", serial, "shell", "stat", "-c", "%s", path]).decode().strip())
    bs = 4096

    def read(offset: int, length: int) -> bytes:
        first, last = offset // bs, (offset + length + bs - 1) // bs
        data = adb(["-s", serial, "exec-out", f"dd if='{path}' bs={bs} skip={first} count={last - first} 2>/dev/null"])
        return data[offset - first * bs:offset - first * bs + length]
    return read, size


def installed_signer(adb: Adb, serial: str, package: str) -> str | None:
    """sha256 of the certificate the installed `package` is signed with; None when it is not installed."""
    path = installed_apk(adb, serial, package)
    if path is None:
        return None
    read, size = remote_reader(adb, serial, path)
    return hashlib.sha256(apksign.read_signing_block(read, size).certificates[0]).hexdigest()


def build_signer(keystore: Path | None, alias: str, env) -> str | None:
    """sha256 of the certificate a build signs with (None when the keystore cannot be read: its own check says why)."""
    from cryptography.hazmat.primitives import serialization

    from arcane_patcher import signing

    if keystore is None:
        return signing.COMMUNITY_CERT_SHA256
    try:
        key = signing.Signer(signing.key_from_env(Path(keystore), alias, env)).signing_key
    except SystemExit:
        return None
    return hashlib.sha256(key.certificates[0].public_bytes(serialization.Encoding.DER)).hexdigest()


def target_packages(adb: Adb, serial: str, pf, variant: str, apk: Path | None, package: str | None) -> list[str]:
    """The packages a build would update on the phone: --package, else the input's package plus the variant's suffix;
    without an APK, every installed package with that suffix."""
    from arcane_patcher import patch

    spec = patch.variant_spec(pf, variant)
    if package:
        return [package]
    if apk is not None:
        try:
            return [patch.input_package(patch.read_inputs(Path(apk))) + spec.package_suffix]
        except SystemExit:
            pass
    out = adb(["-s", serial, "shell", "pm", "list", "packages"]).decode("utf-8", "replace")
    return sorted(line[len("package:"):].strip() for line in out.splitlines()
                  if line.startswith("package:") and line.strip().endswith(spec.package_suffix))


def installed_check(pf, variant: str, apk: Path | None, package: str | None, keystore: Path | None, alias: str,
                    env, adb: Adb | None = None, serial: str | None = None, dev: bool | None = None):
    """doctor's check of the chosen phone (choose; a note: the build itself does not need a phone)."""
    from arcane_patcher.doctor import Check

    name = "installed app"
    adb = checked_adb(adb) if adb is not None else system_adb()
    if adb is None:
        return Check(name, False, "no adb on this computer: whether the phone has this app installed with another key "
                     "is not checked", "connect the phone with USB debugging and install adb (Android "
                     "platform-tools) to check", blocking=False)
    try:
        connected = devices(adb)
    except (OSError, subprocess.SubprocessError) as e:
        return Check(name, False, f"adb did not answer ({e})", blocking=False)
    chosen, why = choose(connected, serial, env, development() if dev is None else dev)
    if chosen is None:
        return Check(name, False, f"{why}: whether it has this app installed with another key is not checked",
                     f"to check, connect the phone with USB debugging (with several, give --serial or {SERIAL_ENV})",
                     blocking=False)
    want = build_signer(keystore, alias, env)
    seen = []
    try:
        for pkg in target_packages(adb, chosen, pf, variant, apk, package):
            have = installed_signer(adb, chosen, pkg)
            if have is None:
                continue
            seen.append(pkg)
            if want is not None and have != want:
                return Check(name, False, f"{chosen}: {pkg} is installed and signed with another key (built by an "
                             "earlier patcher with your own key, or with someone else's key): this build cannot "
                             "update it", MIGRATE_OFFLINE if variant == "offline" else MIGRATE_MULTI, blocking=False)
    except (OSError, subprocess.SubprocessError, ValueError, apksign.ApkSignError) as e:
        return Check(name, False, f"{chosen}: cannot read the installed app ({e})", blocking=False)
    if not seen:
        return Check(name, True, f"not installed on {chosen}: installs as a new app")
    return Check(name, True, f"{', '.join(seen)} on {chosen}: signed with the same key (installs as an update)")
