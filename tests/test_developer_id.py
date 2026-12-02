"""packaging/developer_id.py: the signing identity from `security find-identity -v -p codesigning` output, in that
command's format (`  1) <40 hex> "<kind>: <name> (<team>)"`, then a count line). The release's macOS signing step runs
only on a tag, so this is where its parsing is tested."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "developer_id.py"
sys.path.insert(0, str(SCRIPT.parent))
import developer_id  # noqa: E402

H1, H2, H3 = "0123456789ABCDEF0123456789ABCDEF01234567", "89ABCDEF0123456789ABCDEF0123456789ABCDEF", "F" * 40
ONE = f'  1) {H1} "Developer ID Application: Example Person (ABCDE12345)"\n     1 valid identities found\n'
MANY = (f'  1) {H2} "Apple Development: Example Person (ZZZZZ99999)"\n'
        f'  2) {H1} "Developer ID Application: Example Person (ABCDE12345)"\n'
        f'  3) {H3} "Developer ID Application: Another Org (QQQQQ11111)"\n     3 valid identities found\n')
OTHERS = (f'  1) {H2} "Apple Development: Example Person (ZZZZZ99999)"\n'
          f'  2) {H3} "Developer ID Installer: Example Person (ABCDE12345)"\n     2 valid identities found\n')
NONE = "     0 valid identities found\n"


def run(text: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT)], input=text, capture_output=True, text=True, encoding="utf-8")


def test_the_identity_is_the_name_in_quotes():
    assert developer_id.identity(ONE) == "Developer ID Application: Example Person (ABCDE12345)"
    r = run(ONE)
    assert r.returncode == 0 and r.stdout.strip() == "Developer ID Application: Example Person (ABCDE12345)"


def test_the_first_developer_id_application_among_other_kinds():
    assert developer_id.identity(MANY) == "Developer ID Application: Example Person (ABCDE12345)"


def test_no_developer_id_application_fails_saying_why():
    for text in (OTHERS, NONE, ""):
        r = run(text)
        assert r.returncode == 1 and r.stdout == "" and "no Developer ID Application identity" in r.stderr


def test_the_release_signs_with_it():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'id=$(python packaging/developer_id.py <<< "$found")' in workflow
    assert "awk" not in workflow and "| sed" not in workflow and "| head" not in workflow
