"""Signing, in pure Python (apksign.py).

Standard builds are signed with the community key (COMMUNITY_KEY, community_key.pem next to this file): one key for
everyone, deliberately public, so a build made by anyone installs over another as an update. It proves nothing about
who made an APK (anyone can sign with it): the published sha256 and `arcane-patcher verify` do that. It never changes.

An advanced build may be signed with the user's own keystore (PKCS12 or JKS) instead; its password comes from an
environment variable, never a command line. Such a build and a standard one cannot update each other."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from arcane_patcher import apksign

PASSWORD_ENV = "ARCANE_KS_PASS"
DEBUG_ALIAS = "androiddebugkey"  # Android's debug keystore: password "android"


NEW_KEYSTORE_HINT = ("create one with `arcane-patcher keystore new --out my.keystore` (or the window's Create button) "
                     "and keep it: updates must be signed with the same key")


COMMUNITY_KEY = Path(__file__).resolve().parent / "community_key.pem"
# sha256 of the community key's certificate (DER): what `verify` and doctor compare an APK's or a device's signer with
COMMUNITY_CERT_SHA256 = "9cbd2b8f8e65d6b1ea27467fad33b73aa28a583c6d852865f90613ce2f6ba9d3"


def community_key() -> apksign.SigningKey:
    """The community key (COMMUNITY_KEY), checked against COMMUNITY_CERT_SHA256."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization

    try:
        pem = COMMUNITY_KEY.read_bytes()
    except OSError as e:
        raise SigningError(f"the community key {COMMUNITY_KEY} is missing ({e.strerror}): reinstall the patcher",
                           "download the patcher again") from None
    try:
        cert = x509.load_pem_x509_certificate(pem)
        if cert.fingerprint(hashes.SHA256()).hex() != COMMUNITY_CERT_SHA256:
            raise ValueError("another certificate")
        return apksign.SigningKey(serialization.load_pem_private_key(pem, None), (cert,), "ARCANE")
    except (ValueError, apksign.ApkSignError) as e:
        raise SigningError(f"{COMMUNITY_KEY} is not the community key ({e})", "download the patcher again") from None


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


class Signer:
    """Signs APKs in place with one key: the community key (the default), or the user's keystore `key`. The keystore
    is read (and its password checked) when the signer is made, so a wrong password or alias stops a build before any
    work."""

    def __init__(self, key: Key | None = None):
        self.key = key
        if key is None:
            self.signing_key = community_key()
            return
        if not key.keystore.is_file():
            raise SigningError(f"keystore {key.keystore}: not found")
        try:
            self.signing_key = apksign.load_keystore(key.keystore, key.alias, key.password)
        except apksign.ApkSignError as e:
            raise _keystore_error(e) from None

    @property
    def community(self) -> bool:
        return self.key is None

    def sign(self, apk: Path, min_sdk: int) -> None:
        """Sign `apk` in place: APK Signature Scheme v2, plus v1 when `min_sdk` < 24."""
        try:
            apksign.sign_apk(apk, self.signing_key, min_sdk)
        except apksign.ApkSignError as e:
            raise SigningError(f"signing {apk}: {e}") from None


def load_key(key: Key) -> None:
    """Read the key (checks the password and alias); SigningError when it cannot be used."""
    Signer(key)
