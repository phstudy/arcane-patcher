"""The Developer ID Application identity to sign with, read from `security find-identity -v -p codesigning <keychain>`
(release.yml's macOS signing step; tests/test_developer_id.py feeds it output in that command's own format).

    found=$(security find-identity -v -p codesigning "$kc"); id=$(python packaging/developer_id.py <<< "$found")

Each identity line is `  1) <40 hex digits> "<kind>: <name> (<team>)"`. Prints the first "Developer ID Application"
identity's full name; without one, says so on stderr and exits 1. It reads all of its input (nothing upstream is cut
short).
"""

from __future__ import annotations

import re
import sys

LINE = re.compile(r'^\s*\d+\)\s+[0-9A-Fa-f]{40}\s+"(?P<name>[^"]+)"\s*$')
KIND = "Developer ID Application:"


def identity(text: str) -> str | None:
    for line in text.splitlines():
        m = LINE.match(line)
        if m and m.group("name").startswith(KIND):
            return m.group("name")
    return None


def main() -> int:
    found = identity(sys.stdin.read())
    if found is None:
        print("no Developer ID Application identity among the keychain's valid code signing identities "
              "(MACOS_SIGN_P12 must hold one)", file=sys.stderr)
        return 1
    print(found)
    return 0


if __name__ == "__main__":
    sys.exit(main())
