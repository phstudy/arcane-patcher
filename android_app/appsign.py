# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) the arcane-patcher contributors
"""Check the Android app's signature from apksigner's own output (release.yml runs it on every run, manual or tagged;
tests/test_appsign.py feeds it output captured from apksigner):

    apksigner verify --print-certs --verbose --min-sdk-version 24 APP.apk > verify.txt 2>&1 || true
    python android_app/appsign.py verify.txt

It passes when apksigner verified the APK, with APK Signature Scheme v2, and its one signer is the community key
(signing.COMMUNITY_CERT_SHA256, the key the app is signed with, as the standard builds); otherwise it says what is
wrong and exits 1. The app has no keystore and no key alias: the key is community_key.pem itself.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from arcane_patcher.signing import COMMUNITY_CERT_SHA256  # noqa: E402


def problems(text: str, cert_sha256: str = COMMUNITY_CERT_SHA256) -> list[str]:
    """What apksigner's output says is wrong (empty: verified, v2, signed by `cert_sha256` alone)."""
    lines = [line.strip() for line in text.splitlines()]
    found = []
    if "Verifies" not in lines:
        found.append("apksigner did not verify the APK: " + "; ".join(l for l in lines if l.startswith(("DOES NOT",
                                                                                                  "ERROR")))[:300])
    if "Verified using v2 scheme (APK Signature Scheme v2): true" not in lines:
        found.append("not verified with APK Signature Scheme v2")
    signers = [m.group(1) for line in lines if (m := re.fullmatch(r"Number of signers: (\d+)", line))]
    if signers != ["1"]:
        found.append(f"one signer expected, apksigner reports {signers or 'none'}")
    digests = [m.group(1) for line in lines
               if (m := re.fullmatch(r"Signer #1 certificate SHA-256 digest: ([0-9a-f]{64})", line))]
    if digests != [cert_sha256]:
        found.append(f"signer certificate sha256 {digests[0] if digests else 'missing'}, expected {cert_sha256} "
                     "(the community key)")
    return found


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    found = problems(Path(argv[0]).read_text(encoding="utf-8", errors="replace"))
    for p in found:
        print(f"app signature: {p}", file=sys.stderr)
    if not found:
        print(f"app signature: verified (v2), signed by the community key {COMMUNITY_CERT_SHA256}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
