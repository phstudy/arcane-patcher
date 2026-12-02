"""The community invite (tools/public_text.COMMUNITY_URL, the one source; public_text refuses any other invite) is
where players look: the README, the draft release's text and the issue forms. arcane-server and arcane-web pin the
same one."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import public_text  # noqa: E402

WHERE = ["README.md", ".github/release-notes.md", ".github/ISSUE_TEMPLATE/config.yml",
         ".github/ISSUE_TEMPLATE/bug_report.yml"]


def test_the_community_link_is_where_players_look():
    for rel in WHERE:
        assert public_text.COMMUNITY_URL in (ROOT / rel).read_text(encoding="utf-8"), \
            f"{rel} has no community link ({public_text.COMMUNITY_URL})"


def test_the_draft_release_starts_from_the_notes_with_the_link():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "body_path: .github/release-notes.md" in workflow
