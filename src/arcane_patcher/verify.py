"""`arcane-patcher verify APK`: is this APK a standard build of this patcher, and which one?

The community key proves nothing (anyone can sign with it), so the answer comes from the published records
(published.py):

  standard             the APK's sha256 is a published one; or every entry's contents are the published build's
                       (another compression or zip layout, e.g. a later re-sign), with the input it was built from
  differs              entries differ from the published build: which ones, and whether each is code, resources,
                       content, localization or the patcher's own files (a standard build from another game APK, e.g. a split
                       bundle, differs only in resources: the manifest, resources.arsc and the per-device splits)
  custom build         built with the advanced options (the APK's own record says which)
  different signature  not signed with the community key
  different version    built by another patcher version, or with a patch file this program has no record of
  modified             the signature does not match the contents, or the APK has no signature

The APK's own record (patch.BUILD_ASSET) is read only to explain: it is inside the APK, so a changed APK can say
anything there; the entries are what is compared.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from arcane_patcher import __version__, apksign, published, signing

STANDARD, DIFFERS, CUSTOM, SIGNATURE, VERSION, MODIFIED = (
    "standard", "differs", "custom build", "different signature", "different version", "modified")


@dataclass
class Result:
    kind: str
    lines: list[str] = field(default_factory=list)
    product: str = ""

    @property
    def ok(self) -> bool:
        return self.kind == STANDARD


def category(name: str) -> str:
    """What an entry is: code, resources, content (the game's content set) or the patcher's own files."""
    if name.endswith(".dex") or name.startswith("lib/") or name == "assets/arcane_offline/payload.zip":
        return "code"
    if name.startswith("assets/arcane_content/content/") and "/localization/" in name:
        return "localization"
    if name.startswith(("assets/bundles/", "assets/arcane_content/content/")):
        return "content"
    if name.startswith(("assets/arcane_", "META-INF/")):
        return "patcher"
    return "resources"


def _apks(path: Path) -> list[Path]:
    if path.is_dir():
        apks = sorted(path.glob("*.apk"))
        if not apks:
            raise SystemExit(f"{path}: no APK in this folder")
        return apks
    if not path.is_file():
        raise SystemExit(f"{path}: not found")
    return [path]


def _signer(apk: Path) -> tuple[bytes | None, str]:
    try:
        return apksign.verify_v2(apk), ""
    except apksign.ApkSignError as e:
        return None, str(e)


def verify(path: Path, records: list[dict]) -> Result:
    apks = _apks(Path(path))
    single = len(apks) == 1
    if single:
        sha = published.file_sha256(apks[0])
        for r in records:
            if r["sha256"] == sha:
                return Result(STANDARD, [f"the published {r['product']} build of patcher {r['patcher']} (patch file "
                                         f"{r['patch_file_version']}): sha256 {sha}"], r["product"])
    for apk in apks:
        cert, problem = _signer(apk)
        if cert is None:
            return Result(MODIFIED, [f"{apk.name}: {problem}"])
        if hashlib.sha256(cert).hexdigest() != signing.COMMUNITY_CERT_SHA256:
            info = published.build_info(apks) or {}
            return Result(SIGNATURE, [f"{apk.name} is signed with another key than the community key (certificate "
                                      f"sha256 {hashlib.sha256(cert).hexdigest()})",
                                      "a custom build with its own key, or not from this patcher" + (
                                          f" (its record: {info.get('tier')} {info.get('product')}, patcher "
                                          f"{info.get('patcher')})" if info else "")])
    info = published.build_info(apks)
    if info is None:
        return Result(VERSION, ["no record of what built it: not a build of arcane-patcher 0.5.0 or later"])
    product = info.get("product", "")
    if info.get("tier") != "standard":
        changed = ", ".join(info.get("changed", [])) or "its options"
        return Result(CUSTOM, [f"a custom {product} build (advanced: {changed}); custom builds have no published "
                               "sha256"], product)
    if info.get("patcher") != __version__:
        return Result(VERSION, [f"a standard {product} build of patcher {info.get('patcher')}; this is {__version__}: "
                                "verify it with that version, or compare its sha256 with that release's"], product)
    mine = [r for r in records if r["product"] == product and r["patcher"] == __version__
            and r["patch_file_sha256"] == info.get("patch_file", {}).get("sha256")]
    if not mine:
        return Result(VERSION, [f"a standard {product} build (patch file {info.get('patch_file', {}).get('version')}) "
                                "this program has no published record of: get arcane-standard-<version>.json from "
                                "that release and pass it with --published"], product)
    ref = mine[-1]
    from arcane_patcher.patch import BUILD_ASSET

    # the APK's own record names its inputs: it differs with them and only explains (above), so it is not compared
    entries = {n: h for n, h in published.entry_hashes(apks).items() if n != BUILD_ASSET}
    want = {n: h for n, h in ref["entries"].items() if n != BUILD_ASSET}
    diff = sorted({n for n in set(entries) | set(want) if entries.get(n) != want.get(n)})
    same_input = (info.get("input_apk_sha256") == ref["input_apk_sha256"]
                  and info.get("content_sha256") == ref["content_sha256"])
    input_kind = ("the reference game APK and content set" if same_input else
                  "another game APK" + (" (a split bundle)" if not single else "")
                  + ("" if info.get("content_sha256") == ref["content_sha256"] else " and another content set"))
    if not diff:
        return Result(STANDARD, [f"a standard {product} build of patcher {__version__} built from {input_kind}: every "
                                 "entry's contents are the published build's (sha256 of the file differs: another "
                                 "compression or zip layout)"], product)
    by: dict[str, list[str]] = {}
    for n in diff:
        by.setdefault(category(n), []).append(n)
    lines = [f"a {product} build of patcher {__version__} whose contents differ from the published build "
             f"(built from {input_kind}):"]
    for cat in ("code", "content", "localization", "resources", "patcher"):
        if cat in by:
            names = by[cat]
            lines.append(f"  {cat}: {len(names)} entries differ, e.g. {', '.join(names[:5])}")
    if set(by) == {"localization"}:
        lines.append("  only localization differs: the code and the rest of the content set are the published ones "
                     "(built from a content set with other languages than the reference)")
    if set(by) == {"resources"}:
        lines.append("  only resources differ: the code and the content set are the published ones (a standard build "
                     "from another game APK, such as a phone's split bundle, has its own manifest and resource table)")
    return Result(DIFFERS, lines, product)


def main(path: Path, extra: list[Path]) -> int:
    r = verify(path, published.known(extra))
    print(f"{r.kind}: " + r.lines[0])
    for line in r.lines[1:]:
        print(line)
    return 0 if r.ok else 1
