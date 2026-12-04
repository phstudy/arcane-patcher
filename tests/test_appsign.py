"""android_app/appsign.py, the check of the Android app's signature that release.yml runs on every run (manual or
tagged, the same steps). The fixtures are apksigner's own output (build-tools 35.0.0, `apksigner verify --print-certs
--verbose --min-sdk-version 24`, stdout then stderr) for a small APK signed with the community key, the same APK
signed with another key, and the first one with a byte changed; the live test runs apksigner when it is installed."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

from arcane_patcher import apksign, signing
from jdk import has_java

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "apksigner"
spec = importlib.util.spec_from_file_location("appsign", ROOT / "android_app" / "appsign.py")
appsign = importlib.util.module_from_spec(spec)
spec.loader.exec_module(appsign)


def _out(name: str) -> str:
    return (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")


def test_community_key_passes():
    assert appsign.problems(_out("community")) == []


def test_another_key_fails():
    found = appsign.problems(_out("another-key"))
    assert len(found) == 1 and "expected 9cbd2b8f" in found[0]


def test_a_changed_byte_fails():
    found = appsign.problems(_out("modified"))
    assert any("did not verify" in p and "digest mismatch" in p for p in found)


def test_main_exit_status(tmp_path, capsys):
    for name, status in (("community", 0), ("another-key", 1), ("modified", 1)):
        assert appsign.main([str(FIXTURES / f"{name}.txt")]) == status


def _apksigner() -> Path | None:
    sdk = Path(os.environ.get("ANDROID_HOME") or Path.home() / "Library/Android/sdk")
    tool = sdk / "build-tools" / "35.0.0" / "apksigner"
    return tool if tool.exists() and has_java() else None


@pytest.mark.skipif(_apksigner() is None, reason="apksigner (build-tools 35.0.0) or java not installed")
def test_live_apksigner(tmp_path):
    apk = tmp_path / "app.apk"
    apk.write_bytes(apksign.write_zip([("AndroidManifest.xml", b"\x03\x00\x08\x00" + bytes(200)),
                                       ("classes.dex", b"dex\n035\x00" + bytes(100))]))
    signing.Signer(None).sign(apk, 24)
    r = subprocess.run([str(_apksigner()), "verify", "--print-certs", "--verbose", "--min-sdk-version", "24", str(apk)],
                       capture_output=True, text=True, encoding="utf-8")
    assert appsign.problems(r.stdout + r.stderr) == []
