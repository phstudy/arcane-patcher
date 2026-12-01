"""NetGuard on a desktop JVM (android/common/java/arcane/netguard: Hosts and EmailVerification use no Android
classes): loopback and the game server the player chose are allowed, every other host is not; Settings > EMAIL goes to
the game server. Needs a JDK."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import VARIANTS

from arcane_patcher import kit

JAVA_SRC = kit.ANDROID_DIR / "common" / "java" / "arcane" / "netguard" / "Hosts.java"
pytestmark = pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="no JDK")


@pytest.fixture(scope="module")
def classes(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("classes")
    subprocess.run(["javac", "-nowarn", "--release", "11", "-d", str(out), str(JAVA_SRC)], check=True)
    return out


def allowed(classes: Path, *args: str) -> dict[str, bool]:
    out = subprocess.run(["java", "-cp", str(classes), "arcane.netguard.Hosts", *args], check=True,
                         capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    return {line.rsplit(" ", 1)[0]: line.endswith(" yes") for line in out}


def test_only_loopback_without_a_server(classes):
    assert allowed(classes, "127.0.0.1", "127.8.9.10", "localhost", "LOCALHOST.", "::1", "[::1]", "::ffff:127.0.0.1",
                   "10.0.2.2", "example.com", "127.0.0.1.example.com", "128.0.0.1", "127.0.0.256") == {
        "127.0.0.1": True, "127.8.9.10": True, "localhost": True, "LOCALHOST.": True, "::1": True, "[::1]": True,
        "::ffff:127.0.0.1": True, "10.0.2.2": False, "example.com": False, "127.0.0.1.example.com": False,
        "128.0.0.1": False, "127.0.0.256": False}


def test_the_chosen_server(classes):
    assert allowed(classes, "server=Game.Example.ORG", "game.example.org", "game.example.org.", "example.org",
                   "cdn.game.example.org", "127.0.0.1") == {
        "game.example.org": True, "game.example.org.": True, "example.org": False, "cdn.game.example.org": False,
        "127.0.0.1": True}
    # a new choice replaces the old one; IPv6 in brackets as in a URL
    assert allowed(classes, "server=a.example", "server=[2001:db8::1]", "a.example", "2001:db8::1") == {
        "a.example": False, "2001:db8::1": True}


EMAIL_SRC = kit.ANDROID_DIR / "common" / "java" / "arcane" / "netguard" / "EmailVerification.java"


def test_email_verification_reads_the_asset_the_patcher_writes():
    """NetGuardProvider hands EmailVerification the asset patch.SERVER_ASSET: the server URL, one line."""
    from arcane_patcher import patch, rulesgen

    java = EMAIL_SRC.read_text(encoding="utf-8")
    assert f'SERVER_ASSET = "{patch.SERVER_ASSET.removeprefix("assets/")}";' in java
    assert f'PREFIX = "{rulesgen.EMAIL_VERIFICATION}";' in java
    assert patch.server_asset("http://127.0.0.1:28080/") == b"http://127.0.0.1:28080\n"
    assert all(patch.server_asset(v["loopback"]).startswith(b"http://127.0.0.1:") for v in VARIANTS.values())


def test_email_verification_goes_to_the_game_server(tmp_path):
    """EmailVerification on a desktop JVM against a local HTTP server: a /gevs/v1/ URL keeps its path and query on the
    game server, the request's method, headers and body arrive, an error code and its body come back; the PIN request
    goes out only once a status / verify request told it the app and player ids, with the address encoded. These are
    the paths arcane-server serves (request, verify, status)."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append((self.command, self.path, self.headers.get("Content-Type"), self.rfile.read(n).decode()))
            code, body = (401, b'{"error":"incorrect PIN"}') if "/verify/" in self.path else (200, b"[]")
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    subprocess.run(["javac", "-nowarn", "--release", "11", "-d", str(tmp_path), str(EMAIL_SRC)], check=True)
    service = "https://service.example.com/gevs/v1"
    try:
        out = subprocess.run(
            ["java", "-cp", str(tmp_path), "arcane.netguard.EmailVerification", base + "/",
             "pin", "a@b.test",
             "target", "https://other.example.com/accnt/v1/status",
             "send", "GET", f"{service}/verifications/status/APP/P1", "",
             "send", "POST", f"{service}/verifications/verify/APP/P1/email?address=a%40b.test",
             json.dumps({"verificationPin": "123456"}),
             "pin", "a+b@c.test"],
            check=True, capture_output=True, text=True, encoding="utf-8", timeout=60).stdout.splitlines()
    finally:
        httpd.shutdown()
    assert out == ["none", "null", "200 []", '401 {"error":"incorrect PIN"}',
                   f"{base}/gevs/v1/verifications/request/APP/P1/email?address=a%2Bb%40c.test", "200"]
    assert seen[:2] == [
        ("GET", "/gevs/v1/verifications/status/APP/P1", "application/json", ""),
        ("POST", "/gevs/v1/verifications/verify/APP/P1/email?address=a%40b.test", "application/json",
         '{"verificationPin": "123456"}'),
    ]
    assert seen[2][:2] == ("POST", "/gevs/v1/verifications/request/APP/P1/email?address=a%2Bb%40c.test")
    assert seen[2][3] == ""
