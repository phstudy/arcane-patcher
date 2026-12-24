"""Write patchdata/screens.json: how the build makes the changed game screens from the player's own files (screens.py).

    uv run --with unitypy python tools/build_screens.py CONTENT            # CONTENT: a content set's assets/ folder
    uv run --with unitypy python tools/build_screens.py CONTENT --check    # exits 1 when the committed file differs

Then write the rules again (rulesgen.py), which hold it. Each screen starts from the content set's own bundle; new
objects are copies of the game's own components with other values (its own, or borrowed from another screen), so the
game needs no new class. A new object is inactive in the bundle: the game library's patch that uses it activates it, so
without the patch the screen is the original one. What goes into the file are ranges to copy from the player's bundles
and the bytes that are in none of them (this project's values).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import UnityPy

from arcane_patcher import screens

OUT = Path(__file__).resolve().parents[1] / "patchdata" / "screens.json"


class Screen:
    """One bundle's prefab, edited through its objects' type trees."""

    def __init__(self, bundle: str, assets: Path):
        self.bundle, self.assets = bundle, assets
        self.sources = [bundle]  # the bundles it is made from
        self.env = UnityPy.load(str(assets / bundle))
        (self.file,) = self.env.assets
        self.trees: dict[int, dict] = {}  # every object read or changed, written by save()
        self.borrowed: dict[int, tuple] = {}  # another bundle's components to copy: (reader, tree)

    def tree(self, path_id: int) -> dict:
        """The object's values, to change in place."""
        if path_id in self.borrowed:
            return self.borrowed[path_id][1]
        if path_id not in self.trees:
            self.trees[path_id] = self.file.objects[path_id].read_typetree()
        return self.trees[path_id]

    def borrow(self, bundle: str, path_id: int) -> int:
        """A component of a class this bundle does not have yet, from another of the client's screens: its script and
        type come along, so copy_of / add can copy it. Its references are the other bundle's: set them all."""
        (other,) = UnityPy.load(str(self.assets / bundle)).assets
        self.sources.append(bundle)
        reader, script_of = other.objects[path_id], other.objects[path_id].read_typetree()["m_Script"]["m_PathID"]
        kind = copy.copy(reader.serialized_type)
        assert kind.script_id not in [t.script_id for t in self.file.types], "the bundle has this class: copy its own"
        script, ours = copy.copy(other.objects[script_of]), self.file.objects[self.find("MonoScript")]
        script.data = other.objects[script_of].get_raw_data()
        self.file.script_types.append(copy.copy(other.script_types[kind.script_type_index]))
        kind.script_type_index = len(self.file.script_types) - 1
        self.file.types.append(kind)
        copied = copy.copy(reader)
        for r, like_type, type_id in ((script, ours.serialized_type, ours.type_id),
                                      (copied, kind, len(self.file.types) - 1)):
            r.assets_file, r.serialized_type, r.type_id = self.file, like_type, type_id
        self.file.objects[script_of] = script
        self.preload([ref(script_of)])
        self.borrowed[path_id] = (copied, reader.read_typetree())
        return path_id

    def copy_of(self, template: int, name: str, tree: dict) -> int:
        """A new object of `template`'s type holding (a copy of) `tree`; its id follows from its name (same build, same bundle)."""
        path_id = int.from_bytes(hashlib.sha256(f"{self.bundle}/{name}".encode()).digest()[:8], "little", signed=True)
        assert path_id not in self.file.objects
        reader = copy.copy(self.borrowed[template][0] if template in self.borrowed else self.file.objects[template])
        reader.path_id = path_id
        self.file.objects[path_id] = reader
        self.trees[path_id] = copy.deepcopy(tree)
        return path_id

    def add(self, name: str, parent: int, rect: dict, components: list[tuple[str, int, dict]], active: bool = True) -> dict[str, int]:
        """A GameObject under the RectTransform `parent` (last child: drawn on top): its RectTransform with `rect`'s
        values, then `components` (label, object to copy, values to change). Returns {label: path id}, with
        "object" and "rect"."""
        parent_tree = self.tree(parent)
        like = parent_tree["m_GameObject"]["m_PathID"]
        go = self.copy_of(like, name, {**self.tree(like), "m_Name": name, "m_IsActive": active, "m_Component": []})
        ids = {"object": go}
        ids["rect"] = self.copy_of(parent, f"{name}.rect", {
            **parent_tree, "m_GameObject": ref(go), "m_Father": ref(parent), "m_Children": [],
            "m_LocalRotation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0}, "m_LocalScale": {"x": 1.0, "y": 1.0, "z": 1.0},
            "m_LocalPosition": {"x": 0.0, "y": 0.0, "z": 0.0}, **rect})
        for label, template, values in components:
            ids[label] = self.copy_of(template, f"{name}.{label}", {**self.tree(template), "m_GameObject": ref(go), **values})
        self.tree(go)["m_Component"] = [{"component": ref(i)} for k, i in ids.items() if k != "object"]
        parent_tree["m_Children"].append(ref(ids["rect"]))
        self.preload([ref(i) for i in ids.values()])
        return ids

    def preload(self, refs: list[dict]) -> None:
        """The prefab loads these with it."""
        t = self.tree(self.find("AssetBundle"))
        t["m_PreloadTable"] += [r for r in refs if r not in t["m_PreloadTable"]]
        for _, asset in t["m_Container"]:
            asset["preloadSize"] = len(t["m_PreloadTable"])

    def find(self, kind: str, name: str | None = None) -> int:
        """The first `kind` object, on the GameObject called `name` when given."""
        return next(i for i, o in self.file.objects.items() if o.type.name == kind
                    and (name is None or self.tree(self.tree(i)["m_GameObject"]["m_PathID"])["m_Name"] == name))

    def class_of(self, component: int) -> str:
        """The component's class as an event names it: "Namespace.Class, Assembly"."""
        script = self.file.objects[self.tree(component)["m_Script"]["m_PathID"]]
        t = script.read_typetree()
        return f"{t['m_Namespace']}.{t['m_ClassName']}, {t['m_AssemblyName'].removesuffix('.dll')}"

    def save(self) -> bytes:
        for path_id, tree in self.trees.items():
            self.file.objects[path_id].save_typetree(tree)
        return self.file.save()


def ref(path_id: int, file_id: int = 0) -> dict:
    return {"m_FileID": file_id, "m_PathID": path_id}


def vec(x: float, y: float) -> dict:
    return {"x": float(x), "y": float(y)}


def rect(anchor_min, anchor_max, pivot, position, size) -> dict:
    return {"m_AnchorMin": vec(*anchor_min), "m_AnchorMax": vec(*anchor_max), "m_Pivot": vec(*pivot),
            "m_AnchoredPosition": vec(*position), "m_SizeDelta": vec(*size)}


def calls(target: int, kind: str, method: str, text: str | None = None) -> dict:
    """A UnityEvent that calls `method` of `target` (of class `kind`), with `text` when given."""
    return {"m_PersistentCalls": {"m_Calls": [{
        "m_Target": ref(target), "m_TargetAssemblyTypeName": kind, "m_MethodName": method,
        "m_Mode": 1 if text is None else 5,  # PersistentListenerMode Void / String
        "m_Arguments": {"m_ObjectArgument": ref(0), "m_ObjectArgumentAssemblyTypeName": "UnityEngine.Object, UnityEngine",
                        "m_IntArgument": 0, "m_FloatArgument": 0.0, "m_StringArgument": text or "", "m_BoolArgument": 0},
        "m_CallState": 2}]}}


# ui_view_inboxview's objects
INBOX_FIELDS = -9181646601355192462  # the view's parts
INBOX_NEWS_BUTTON = -344889062048324915  # the news button
INBOX_NEWS_SQUISH = 8513637062329288047
INBOX_IMAGE = -1312533713051741712  # an image
INBOX_LABEL = 2157991149630702899  # a label
INBOX_SHARED, INBOX_FONTS = 1, 4  # external files: the shared sprites, ui_fonts
BUTTON_SPRITE = 2621904465817240521  # the mail popup's CLAIM button
BUTTON_FONT_MATERIAL = 1349185119916361756
BUTTON_TEXT_COLOR = {"r": 0.49803924560546875, "g": 0.30980393290519714, "b": 0.30980393290519714, "a": 1.0}


def inbox(s: Screen) -> None:
    """CLAIM ALL below the DAILY LOGIN tab, in the look of the mail popup's CLAIM. The patched game library finds it
    as the news button's "select on right" (the view's own list of parts has no room for it)."""
    tabs, canvas_renderer = s.find("RectTransform", "Tab Group"), s.find("CanvasRenderer")
    button = s.add("Claim All Button", tabs, rect((0, 0), (0, 0), (0.5, 0.5), (144, 130), (264, 124)), [
        ("renderer", canvas_renderer, {}),
        ("image", INBOX_IMAGE, {"m_Sprite": ref(BUTTON_SPRITE, INBOX_SHARED), "m_Type": 1, "m_RaycastTarget": 1,
                                "m_PreserveAspect": 0, "m_Color": {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0}}),
        ("button", INBOX_NEWS_BUTTON, {}),
        ("squish", INBOX_NEWS_SQUISH, {}),
    ], active=False)
    s.tree(button["button"])["m_TargetGraphic"] = ref(button["image"])
    text = s.add("Claim All Label", button["rect"], rect((0, 0), (1, 1), (0.5, 0.5), (0, 8), (-32, -56)), [  # two lines stay inside the rim
        ("renderer", canvas_renderer, {}),
        ("label", INBOX_LABEL, {"m_text": "*CLAIM ALL", "m_fontColor": BUTTON_TEXT_COLOR,
                                "m_fontColor32": {"rgba": 4283387775}, "m_sharedMaterial": ref(BUTTON_FONT_MATERIAL, INBOX_FONTS),
                                "m_fontSize": 40.0, "m_fontSizeBase": 40.0, "m_enableAutoSizing": 1, "m_fontSizeMin": 18.0,
                                "m_fontSizeMax": 40.0, "m_characterSpacing": 0.0}),
    ])
    s.tree(INBOX_NEWS_BUTTON)["m_Navigation"]["m_SelectOnRight"] = ref(button["button"])
    s.tree(INBOX_FIELDS)["_serializedFields"]["AutoLocalizedFields"].append(
        {"Label": ref(text["label"]), "LocKey": "QUEST_VIEW_CLAIM_ALL"})
    s.preload([ref(BUTTON_SPRITE, INBOX_SHARED), ref(BUTTON_FONT_MATERIAL, INBOX_FONTS)])


# ui_view_filtersortview's objects; the club list's search field
FILTER_FIELDS = -4350462238045280831  # the window's parts
FILTER_SCRIM_BUTTON = -445426369263570333  # behind the window: closes it
FILTER_PANEL = 3969744400201352740  # the category panel
FILTER_IMAGE = 3642136947523936868  # an image
FILTER_LABEL = -1861212265839629633  # a category row's label
FILTER_CLOSE_BUTTON, FILTER_CLOSE_SQUISH = 4193192357528992620, -7608055681293902374
FILTER_ALL_LABEL = 5195269578996489197  # the ALL row's label
FILTER_MASK = -1389244176076406664  # a mask
FILTER_FONTS, FILTER_SHARED = 2, 3  # external files: ui_fonts, the shared sprites
CLUB_LIST, CLUB_SEARCH_INPUT = "ui_view_clublistview", -3059998166595932826
SEARCH_SPRITE, SEARCH_SPRITE_FILE = 4792934517428595150, 3  # the club list's field
CLOSE_ICON = 3781976909545359202


def name_filter(s: Screen) -> None:
    """A search field between the filter panel's title and its list, in the look of the club list's. The patched
    game library finds it as the "select on right" of the button behind the window, shows it and moves the list down
    (rulesgen.NAME_FILTER_PATCHES); the window's other users (spells, talismans, clubs) never show it. No code: the
    clear button's click sets the field's text to "", and every change of the text presses "Name Filter
    Changed" (the field's own "select on right"), whose click the patched game library listens to."""
    canvas_renderer = s.find("CanvasRenderer")
    plain = {"m_enableAutoSizing": 0, "m_fontSize": 38.0, "m_fontSizeBase": 38.0, "m_RaycastTarget": 0}
    input_like = s.borrow(CLUB_LIST, CLUB_SEARCH_INPUT)
    field = s.add("Name Filter", FILTER_PANEL, rect((0, 1), (1, 1), (0.5, 0.5), (0, -121), (0, 78)), [
        ("renderer", canvas_renderer, {}),
        ("image", FILTER_IMAGE, {"m_Sprite": ref(SEARCH_SPRITE, SEARCH_SPRITE_FILE), "m_Type": 1, "m_RaycastTarget": 1,
                                 "m_Color": {"r": 0.27, "g": 0.225, "b": 0.38, "a": 1.0}}),
        ("input", input_like, {}),
    ], active=False)
    area = s.add("Name Filter Area", field["rect"], rect((0, 0), (1, 1), (0.5, 0.5), (-30, 0), (-110, 0)), [
        ("mask", FILTER_MASK, {})])
    # beside the text, not above it: the caret the field makes takes the taps, and they go to the nearest button upwards
    changed = s.add("Name Filter Changed", field["rect"], rect((0, 0), (0, 0), (0.5, 0.5), (0, 0), (0, 0)), [
        ("button", FILTER_CLOSE_BUTTON, {"m_Transition": 0, "m_TargetGraphic": ref(field["image"])})])
    fill = rect((0, 0), (1, 1), (0.5, 0.5), (0, 0), (0, 0))
    hint = s.add("Name Filter Placeholder", area["rect"], fill, [
        ("renderer", canvas_renderer, {}),
        ("label", FILTER_LABEL, {**plain, "m_text": "*Enter name...", "m_fontStyle": 2})])
    s.tree(hint["label"])["m_fontColor"] = {"r": 0.6588, "g": 0.5451, "b": 0.8157, "a": 1.0}
    s.tree(hint["label"])["m_fontColor32"] = {"rgba": 4291857320}
    text = s.add("Name Filter Text", area["rect"], fill, [
        ("renderer", canvas_renderer, {}),
        ("label", FILTER_LABEL, {**plain, "m_text": "\u200b", "m_isRichText": 0, "m_enableWordWrapping": 0})])
    s.tree(field["input"]).update({
        "m_TargetGraphic": ref(field["image"]), "m_TextViewport": ref(area["rect"]), "m_TextComponent": ref(text["label"]),
        "m_Placeholder": ref(hint["label"]), "m_Transition": 0, "m_OnFocusSelectAll": 0,
        "m_OnValueChanged": calls(changed["button"], s.class_of(changed["button"]), "Press")})
    s.tree(field["input"])["m_Navigation"]["m_SelectOnRight"] = ref(changed["button"])
    clear = s.add("Name Filter Clear", field["rect"], rect((1, 0.5), (1, 0.5), (0.5, 0.5), (-44, 0), (36, 36)), [
        ("renderer", canvas_renderer, {}),
        ("image", FILTER_IMAGE, {"m_Sprite": ref(CLOSE_ICON, FILTER_SHARED), "m_RaycastTarget": 1, "m_PreserveAspect": 1,
                                 "m_RaycastPadding": {"x": -26.0, "y": -21.0, "z": -26.0, "w": -21.0},
                                 "m_Color": {"r": 0.6588, "g": 0.5451, "b": 0.8157, "a": 1.0}}),
        ("button", FILTER_CLOSE_BUTTON, {}),
        ("squish", FILTER_CLOSE_SQUISH, {})])
    s.tree(clear["button"]).update({"m_TargetGraphic": ref(clear["image"]), "m_OnClick": calls(
        field["input"], s.class_of(field["input"]), "set_text", "")})
    s.tree(FILTER_ALL_LABEL).update({"m_enableWordWrapping": 0, "m_overflowMode": 1})  # a long text ends in "..."
    s.tree(FILTER_SCRIM_BUTTON)["m_Navigation"]["m_SelectOnRight"] = ref(field["input"])
    s.tree(FILTER_FIELDS)["_serializedFields"]["AutoLocalizedFields"].append(
        {"Label": ref(hint["label"]), "LocKey": "PLAYER_PROFILE_NAME_PLACEHOLDER"})
    s.preload([ref(SEARCH_SPRITE, SEARCH_SPRITE_FILE), ref(CLOSE_ICON, FILTER_SHARED)])


SCREENS: dict[str, tuple[str, dict[str, Callable[[Screen], None]]]] = {  # the option's name: (title, its screens)
    "inbox_claim_all": ("inbox screen with a CLAIM ALL button", {"ui_view_inboxview": inbox}),
    "name_filter": ("filter window with a search field", {"ui_view_filtersortview": name_filter}),
}
SHORTEST_COPY = 12  # bytes: a shorter range is written out


def parts(new: bytes, old: bytes) -> list[list[int] | str]:
    """`new` as ranges of `old` ([start, length]) and the bytes between them (hex)."""
    key = 8
    where: dict[bytes, list[int]] = {}
    for i in range(len(old) - key + 1):
        where.setdefault(old[i:i + key], []).append(i)

    def same(a: int, b: int) -> int:
        n = 0
        while a + n < len(new) and b + n < len(old) and new[a + n] == old[b + n]:
            n += 1
        return n

    out: list[list[int] | str] = []
    own = bytearray()
    pos = follows = 0
    while pos < len(new):
        starts = [follows + len(own), *where.get(new[pos:pos + key], ())[:200]]  # first: where the last copy would go on
        length, start = max((same(pos, s), -s) for s in starts)
        if length < SHORTEST_COPY:
            own.append(new[pos])
            pos += 1
            continue
        if own:
            out.append(own.hex())
            own.clear()
        out.append([-start, length])
        pos, follows = pos + length, length - start
    return [*out, own.hex()] if own else out


def recipe(bundle: str, change: Callable[[Screen], None], assets: Path) -> dict:
    screen = Screen(bundle, assets)
    change(screen)
    new = screen.save()
    contents = [screens.unpack((assets / b).read_bytes(), b).content for b in screen.sources]
    return {"sources": [{"bundle": b, "sha256": hashlib.sha256(c).hexdigest()} for b, c in zip(screen.sources, contents, strict=True)],
            "parts": parts(new, b"".join(contents)), "sha256": hashlib.sha256(new).hexdigest()}


def text(assets: Path) -> str:
    return json.dumps({name: {"title": title, "files": {b: recipe(b, change, assets) for b, change in files.items()}}
                       for name, (title, files) in SCREENS.items()}, sort_keys=True) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("assets", type=Path, help="a content set's assets/ folder")
    ap.add_argument("--check", action="store_true", help="only compare with the committed file")
    a = ap.parse_args()
    made = text(a.assets)
    if a.check:
        if made != OUT.read_text(encoding="utf-8"):
            print(f"{OUT.name} is not what this tool writes: run it without --check, then rulesgen.py")
            return 1
        return 0
    OUT.write_text(made, encoding="utf-8")
    print(f"wrote {OUT} ({len(made)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
