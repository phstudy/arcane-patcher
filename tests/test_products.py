"""products.py, the one list of the products and their fields: nothing lacks a description, README.md's section is
the list's, and the multiplayer server's version and link come from emulator.lock."""

from pathlib import Path

from arcane_patcher import offline, products

README = Path(__file__).resolve().parents[1] / "README.md"


def test_every_item_has_its_descriptions():
    assert products.check() == []


def test_a_missing_description_fails(monkeypatch):
    bare = products.Field("x", "--x", "X", "file", "", tiers=(products.STANDARD,))
    monkeypatch.setattr(products, "FIELDS", (*products.FIELDS, bare))
    assert any("field x" in p for p in products.check())


def test_readme_shows_the_list():
    text = README.read_text(encoding="utf-8")
    assert products.replace_readme(text) == text, "run: uv run python -m arcane_patcher.products --readme"


def test_the_multiplayer_server_comes_from_the_lock(monkeypatch):
    monkeypatch.setattr(offline, "read_lock", lambda path=None: offline.EmulatorLock(
        "9.8.7", "https://github.com/example/arcane-server/releases/download/v9.8.7/arcane-server-android-9.8.7.zip",
        "0" * 64))
    needs = products.product("multi").needs
    assert "Arcane Server 9.8.7" in needs and "https://github.com/example/arcane-server/releases/tag/v9.8.7" in needs


def test_standard_takes_only_the_apk_and_the_content_set():
    for variant in products.VARIANTS:
        assert [f.key for f in products.fields(products.STANDARD, variant)] == ["apk", "content", "out"]
    assert {f.key for f in products.ADVANCED_ONLY} >= {"keystore", "ks_alias", "label", "package", "version_code",
                                                       "log_level", "patch", "allow_unofficial", "emulator_zip",
                                                       "server_dir", "import_on_phone",
                                                       *(k for k, _ in products.CLIENT_CHANGES)}
