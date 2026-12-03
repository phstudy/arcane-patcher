"""Every text-mode file or subprocess call names its encoding. Without it Python decodes with the platform's locale
(on Windows a legacy code page), and CI runs with PYTHONWARNDEFAULTENCODING=1, where each such call fails a test;
this finds them on any checkout, with or without that setting."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("src", "tools", "tests", "packaging", "android_app")


def _files():
    for folder in FOLDERS:
        for f in sorted((ROOT / folder).rglob("*.py")):
            if "third_party" not in f.parts:
                yield f


def _calls(f: Path):
    for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            yield node, {k.arg: k.value for k in node.keywords if k.arg}


def test_text_mode_subprocess_calls_name_their_encoding():
    bad = []
    for f in _files():
        for node, kw in _calls(f):
            mode = kw.get("text", kw.get("universal_newlines"))
            if isinstance(mode, ast.Constant) and mode.value is True and "encoding" not in kw:
                bad.append(f"{f.relative_to(ROOT)}:{node.lineno}")
    assert not bad, f"text=True without encoding= (add encoding=\"utf-8\"; the platform default differs on Windows): {bad}"


def _text_mode(node: ast.Call, kw: dict) -> bool:
    """open(path[, mode]): text unless the mode is a constant with b in it."""
    mode = kw.get("mode", node.args[1] if len(node.args) > 1 else None)
    return not (isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value)


def test_text_files_name_their_encoding():
    """Path.read_text / write_text and a text-mode open(): each names its encoding (positional or keyword)."""
    bad = []
    for f in _files():
        for node, kw in _calls(f):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in ("read_text", "write_text"):
                positional = 0 if func.attr == "read_text" else 1  # write_text(data, encoding)
                if "encoding" not in kw and len(node.args) <= positional:
                    bad.append(f"{f.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(func, ast.Name) and func.id == "open" and _text_mode(node, kw):
                if "encoding" not in kw and len(node.args) <= 3:  # open(file, mode, buffering, encoding)
                    bad.append(f"{f.relative_to(ROOT)}:{node.lineno}")
    assert not bad, (f"a text file read or written without encoding= (add encoding=\"utf-8\"; the platform default "
                     f"differs on Windows, and CI's PYTHONWARNDEFAULTENCODING=1 fails the test that runs it): {bad}")
