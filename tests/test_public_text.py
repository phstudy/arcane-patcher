"""Every tracked file is public text: tools/public_text.py finds nothing in the tree, finds each generic rule's
sample, and applies the private list's words and rules (key-ok rules only outside content/ JSON and proto/)."""

from __future__ import annotations

import os

import pytest
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import public_text  # noqa: E402


def _denylist() -> Path | None:
    p = os.environ.get(public_text.DENYLIST_ENV)
    return Path(p) if p and Path(p).is_file() else None


def test_clean_tree_has_no_problems():
    assert public_text.problems(ROOT, _denylist()) == []


GENERIC = {
    "analysis": "offset read from the il2cpp dump",
    "analysis_lib": "the libil2cpp dump",
    "rva": "RVA 0x10",
    "capture": "see the packet capture",
    "ref_path": "ref/x/y.bin",
    "video": "youtube.com/watch?v=abc",
    "address": "http://100.64.0.1:8080/",
    "home": "/Users/someone/code",
}
PRIVATE_LIST = "zzprivatezz\nre key-ok made-up name: (?i)zzofficialzz\nre made-up source: zzsourcezz\n"


def _git_tree(tmp: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp)], check=True)
    for name, text in files.items():
        p = tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp), "add", "-A"], check=True)
    return tmp


def _flagged(tmp: Path, files: dict[str, str], private: str | None) -> set[str]:
    tree = _git_tree(tmp / "t", files)
    deny = None
    if private is not None:
        deny = tmp / "private.txt"
        deny.write_text(private, encoding="utf-8")
    return {line.split(":", 1)[0] for line in public_text.problems(tree, deny)}


def test_generic_rules_need_no_private_list(tmp_path):
    files = {f"src/{k}.py": f"# {v}\n" for k, v in GENERIC.items()}
    files["src/lib_name.py"] = 'LIB = "lib/arm64-v8a/libil2cpp.so"\n'
    assert _flagged(tmp_path, files, None) == {f"src/{k}.py" for k in GENERIC}


def test_private_words_and_rules(tmp_path):
    files = {
        "src/word.py": "# player zzprivatezz joined\n",
        "src/key_in_code.py": 'K = "UNIT_ZZOFFICIALZZ_NAME"\n',
        "content/store.json": '{"product": "zzofficialzz.gems_1"}\n',
        "proto/x.proto": "// zzofficialzz\n",
        "content/notes.json": '{"from": "zzsourcezz"}\n',
        "src/clean.py": "# nothing here\n",
    }
    assert _flagged(tmp_path, files, PRIVATE_LIST) == {"src/word.py", "src/key_in_code.py", "content/notes.json"}
    assert _flagged(tmp_path / "none", files, None) == set()


def test_commit_message_check(tmp_path):
    p = tmp_path / "p.txt"
    p.write_text(PRIVATE_LIST, encoding="utf-8")
    private = public_text.load_private(p)
    assert public_text.check_text("msg", "Fix zzofficialzz login\n", private)
    assert not public_text.check_text("msg", "Fix login\n", private)


def test_community_guideline_is_not_a_private_source():
    # the Contributor Covenant's own wording passes; the private-source phrase (plural too) still does not
    private = public_text.load_private(None)
    assert public_text.check_text("x", "community guideline resources\n", private) == []
    assert public_text.check_text("x", "the community " + "guides say\n", private)


def test_the_community_discord_may_be_named_and_linked_other_servers_not():
    """The community Discord is where players report: its name, invite and post links pass (issues link the post they
    came from); another server's invite or link is still a private source."""
    url = public_text.COMMUNITY_URL
    post = f"https://discord.com/channels/{public_text.COMMUNITY_GUILD}/1578252068009803887"

    def check(text):
        return public_text.check_text("x.md", text + "\n", public_text.Private())

    assert check(f"Ask on [the community chat]({url}) first.") == []
    assert check("A player on the community Discord reported it.") == []
    assert check(f"Reported by a player on the community Discord ({post}).") == []
    assert check("Ask on https://discord.gg/SomethingElse first.") == ["x.md:1: private source (a Discord server other than the community's)"]
    assert check("see https://discord.com/channels/1446452094616993857/1") != []
    assert check(f"{url} and https://discord.gg/SomethingElse") != []


def test_commit_checks_need_the_private_list(tmp_path, monkeypatch):
    """The hooks pass --require-private: without the private list they refuse (private names live only in it)."""
    import subprocess as sp
    env = {k: v for k, v in os.environ.items() if k != public_text.DENYLIST_ENV}
    env["GIT_CONFIG_GLOBAL"] = str(tmp_path / "none")
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    repo = tmp_path / "r"
    sp.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "tools").mkdir()
    (repo / "tools" / "public_text.py").write_bytes(Path(public_text.__file__).read_bytes())
    r = sp.run([sys.executable, str(repo / "tools" / "public_text.py"), "--require-private"], capture_output=True,
               text=True, encoding="utf-8", env=env, cwd=repo)
    assert r.returncode == 2 and public_text.DENYLIST_GIT_CONFIG in r.stderr
    for hook in ("pre-commit", "commit-msg"):
        assert "--require-private" in (ROOT / ".githooks" / hook).read_text(encoding="utf-8")


def test_every_word_of_the_private_list_is_caught():
    """Each plain word of the private list (when this checkout has one) is found in a line that names it."""
    path = public_text.private_list(None, ROOT)
    if not (path and path.is_file()):
        pytest.skip("no private list on this checkout")
    private = public_text.load_private(path)
    words = [w for w in (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
             if w and not w.startswith(("#", "re "))]
    missed = [w for w in words if not public_text.check_text("x.md", f"see {w} here", private)]
    assert not missed, f"{len(missed)} words of the private list are not caught"

