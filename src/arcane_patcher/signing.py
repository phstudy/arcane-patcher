"""Signing with the user's own keystore (PKCS12 or JKS), in pure Python (apksign.py). The password comes from an
environment variable, never a command line. No key is shipped: every build is signed with the keystore the user
passes."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from arcane_patcher import apksign

PASSWORD_ENV = "ARCANE_KS_PASS"
DEBUG_ALIAS = "androiddebugkey"  # Android's debug keystore: password "android"


NEW_KEYSTORE_HINT = ("create one with `arcane-patcher keystore new --out my.keystore` (or the window's Create button) "
                     "and keep it: updates must be signed with the same key")


class SigningError(SystemExit):
    """A signing setup problem, reported as a clear message, with what to do about it (`hint`)."""

    def __init__(self, message: str, hint: str = NEW_KEYSTORE_HINT):
        super().__init__(message)
        self.hint = hint


def _keystore_error(e: apksign.ApkSignError) -> SigningError:
    """The hint fits the problem: a wrong password or alias is fixed in the options (a new keystore could not update
    an app signed with this one)."""
    if isinstance(e, apksign.WrongPasswordError):
        return SigningError(str(e), f"check the keystore's password ({PASSWORD_ENV}; in the window: Password)")
    if isinstance(e, apksign.AliasMissingError) and e.aliases:
        return SigningError(str(e), f"use one of its keys: --ks-alias {e.aliases[0]} (in the window: Key alias)")
    return SigningError(str(e))


@dataclass(frozen=True)
class Key:
    keystore: Path
    alias: str
    password: str


def key_from_env(keystore: Path, alias: str, env: dict[str, str] | None = None) -> Key:
    """The key `alias` of `keystore`, its password from ARCANE_KS_PASS ("android" for the debug alias when unset)."""
    env = os.environ if env is None else env
    if not Path(keystore).is_file():
        raise SigningError(f"keystore {keystore}: not found")
    password = env.get(PASSWORD_ENV) or ("android" if alias == DEBUG_ALIAS else None)
    if password is None:
        raise SigningError(f"--keystore: set {PASSWORD_ENV} to the keystore's password",
                           f"set {PASSWORD_ENV} to the keystore's password (in the window: Password)")
    return Key(Path(keystore), alias, password)


class KeystoreSigner:
    """Signs APKs in place with one key. The keystore is read (and its password checked) when the signer is made, so
    a wrong password or alias stops a build before any work."""

    def __init__(self, key: Key):
        if not key.keystore.is_file():
            raise SigningError(f"keystore {key.keystore}: not found")
        self.key = key
        try:
            self.signing_key = apksign.load_keystore(key.keystore, key.alias, key.password)
        except apksign.ApkSignError as e:
            raise _keystore_error(e) from None

    def sign(self, apk: Path, min_sdk: int) -> None:
        """Sign `apk` in place: APK Signature Scheme v2, plus v1 when `min_sdk` < 24."""
        try:
            apksign.sign_apk(apk, self.signing_key, min_sdk)
        except apksign.ApkSignError as e:
            raise SigningError(f"signing {apk}: {e}") from None


def load_key(key: Key) -> None:
    """Read the key (checks the password and alias); SigningError when it cannot be used."""
    KeystoreSigner(key)
