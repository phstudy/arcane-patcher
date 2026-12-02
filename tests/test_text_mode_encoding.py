"""Every text-mode subprocess call names its encoding. Without it Python decodes with the platform's locale (on
Windows a legacy code page), and CI runs with PYTHONWARNDEFAULTENCODING=1, where each such call fails a test; this
finds them on any checkout, with or without that setting."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("src", "tools", "tests", "packaging")


def test_text_mode_subprocess_calls_name_their_encoding():
    bad = []
    for folder in FOLDERS:
        for f in sorted((ROOT / folder).rglob("*.py")):
            if "third_party" in f.parts:
                continue
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                kw = {k.arg: k.value for k in node.keywords if k.arg}
                mode = kw.get("text", kw.get("universal_newlines"))
                if isinstance(mode, ast.Constant) and mode.value is True and "encoding" not in kw:
                    bad.append(f"{f.relative_to(ROOT)}:{node.lineno}")
    assert not bad, f"text=True without encoding= (add encoding=\"utf-8\"; the platform default differs on Windows): {bad}"
