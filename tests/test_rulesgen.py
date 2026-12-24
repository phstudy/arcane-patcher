"""rulesgen.py (maintainer tool): the patch definitions (A64 code at fixed offsets, keyed by build-id), the
third-party services removed from the manifest, and the rules they are written as. The rules carry no bytes of the
game: an edit names its site's original bytes only by length and sha256. The committed rules (patchdata/rules/)
must be what rulesgen writes for the real v29 APK, and applying them must give the same bytes as the definitions.
Tests use synthetic bytes; those that need the real APK run only when ARCANE_TEST_APK names it."""

import hashlib
import json
import struct

import pytest
from conftest import APK, DATA, needs_apk

from arcane_patcher import patch, rulesgen

GUEST_AT = 0x14189A8
MOV_W0_1_RET = bytes.fromhex("20008052c0035fd6")


def _synthetic_so(size: int = 0x3000000) -> bytes:
    """Stand-in game library bytes (not the game's): a repeating pattern, so every site has some hashable content."""
    return (bytes(range(251)) * (size // 251 + 1))[:size]


def _rules(patch_sets: dict, so: bytes, key: str = "set") -> dict:
    return {"lib": {key: {"title": key, "edits": rulesgen.lib_edits(patch_sets, so)}}}


def test_edits_hold_only_a_hash_of_the_original():
    so = _synthetic_so()
    [e] = rulesgen.lib_edits(rulesgen.GUEST_LOGIN_PATCHES, so)
    assert set(e) == {"note", "offset", "length", "original_sha256", "new"}
    assert e["offset"] == GUEST_AT and e["length"] == 8 and e["new"] == MOV_W0_1_RET.hex()
    assert e["original_sha256"] == hashlib.sha256(so[GUEST_AT:GUEST_AT + 8]).hexdigest()
    out = patch.patch_game_lib(so, patch.Plan(lib=("set",)), _rules(rulesgen.GUEST_LOGIN_PATCHES, so))
    assert out[GUEST_AT:GUEST_AT + 8] == MOV_W0_1_RET
    assert out[:GUEST_AT] == so[:GUEST_AT] and out[GUEST_AT + 8:] == so[GUEST_AT + 8:]


def test_rules_refuse_other_bytes():
    so = _synthetic_so()
    rules = _rules(rulesgen.GUEST_LOGIN_PATCHES, so, "guest_login")
    other = bytearray(so)
    other[GUEST_AT] ^= 0xFF
    with pytest.raises(SystemExit, match=r"(?s)guest_login.*@ 0x14189a8: the 8 bytes there are not the expected ones"):
        patch.patch_game_lib(bytes(other), patch.Plan(lib=("guest_login",)), rules)
    with pytest.raises(SystemExit, match="beyond the end"):
        rulesgen.lib_edits(rulesgen.GUEST_LOGIN_PATCHES, so[:GUEST_AT + 4])


def test_rules_apply_like_the_definitions():
    so = _synthetic_so()
    build = rulesgen.CLIENT_BUILDS[rulesgen.V29_LIB_BUILD_ID]
    for field in rulesgen.LIB_SETS:
        sets = getattr(build, field)
        assert patch.patch_game_lib(so, patch.Plan(lib=("set",)), _rules(sets, so)) == rulesgen.apply_definitions(so, sets)


def test_unknown_builds_are_refused():
    with pytest.raises(SystemExit, match="unsupported build-id none"):
        rulesgen.client_build(b"\x7fELF" + bytes(0x100))


def test_rules_cover_every_definition_without_overlaps():
    """Every set of the definitions is a rules set; the edits of one build never overlap."""
    so = _synthetic_so()
    build = rulesgen.CLIENT_BUILDS[rulesgen.V29_LIB_BUILD_ID]
    sites = sorted((e["offset"], e["length"]) for field in rulesgen.LIB_SETS
                   for e in rulesgen.lib_edits(getattr(build, field), so))
    assert all(a + n <= b for (a, n), (b, _) in zip(sites, sites[1:]))


def test_ad_reward_and_rate_prompt_code():
    so = _synthetic_so()
    out = rulesgen.apply_definitions(so, rulesgen.AD_REWARD_PATCHES)
    assert out[0x112E294:0x112E298] == bytes.fromhex("88420439")  # _showOfferWallAndRV = w8 (1)
    assert out[0x1137AA4:0x1137AA8] == bytes.fromhex("1f2003d5")  # the A/B tag no longer sets it
    assert out[0x1130480:0x1130484] == bytes.fromhex("20000014")  # a tap counts as a finished video
    assert out[0x11356F0:0x11356F4] == bytes.fromhex("1f2003d5")  # no finished interstitial from an ad error
    assert out[0x112FF48:0x112FF4C] == bytes.fromhex("20000014")  # the interstitial finishes at once
    assert out[0x11301FC:0x1130200] == bytes.fromhex("2b000014")  # no interstitial load
    assert out[0x112A23C:0x112A240] == bytes.fromhex("2b000014")  # no rewarded-video load
    out = rulesgen.apply_definitions(so, rulesgen.RATE_PROMPT_PATCHES)
    assert out[0x1A2A1D4:0x1A2A1DC] == bytes.fromhex("00008052c0035fd6")  # never ready
    out = rulesgen.apply_definitions(so, rulesgen.REDEEM_CODE_PATCHES)
    assert out[0x1137B24:0x1137B28] == bytes.fromhex("1f2003d5")  # the remote tag no longer clears the row's flag
    assert [i for i in range(len(so)) if out[i] != so[i]] == list(range(0x1137B24, 0x1137B28))


def _scroll_rect_cases(so: bytes) -> dict[int, int]:
    """Store tab kind -> the list the store updates for that tab (a field offset; None: no list), read by following
    the tab lookup the way the game does, before or after the patch."""
    out = {}
    for size in range(1, 13):
        target = rulesgen.STORE_SCROLL_RECT_TABLE + struct.unpack_from("<i", so, rulesgen.STORE_SCROLL_RECT_TABLE + 4 * (size - 1))[0]
        if target == rulesgen.STORE_SCROLL_RECT_RET:
            out[size] = None
            continue
        words = struct.unpack_from("<4I", so, target)
        assert words[0] == rulesgen.A64.mov("x0", "x8") and words[1] == rulesgen.A64.bl(target + 4, rulesgen.STORE_VIEW_GET_FIELDS)
        w = words[2] if words[2] >> 23 == 0x1A5 else words[3]
        out[size] = (w >> 5 & 0xFFFF) if w >> 23 == 0x1A5 else (w >> 10 & 0xFFF) * 8
    return out


def test_store_timer_patch_points_every_listed_tab_at_its_code():
    """Synthetic: the tab table entries of the tabs with a list are rewritten (the others are not touched)."""
    so = _synthetic_so()
    out = rulesgen.apply_definitions(so, rulesgen.STORE_TIMER_PATCHES)
    sizes = {size for size, _ in rulesgen.STORE_SCROLL_RECT_FIELDS}
    for size in range(1, 13):
        at = rulesgen.STORE_SCROLL_RECT_TABLE + 4 * (size - 1)
        assert (out[at:at + 4] != so[at:at + 4]) == (size in sizes), size
    for size, field in rulesgen.STORE_SCROLL_RECT_FIELDS:
        at = rulesgen.STORE_SCROLL_RECT_TABLE + 4 * (size - 1)
        target = rulesgen.STORE_SCROLL_RECT_TABLE + struct.unpack_from("<i", out, at)[0]
        words = struct.unpack_from("<3I", out, target)
        assert words[:2] == (rulesgen.A64.mov("x0", "x8"), rulesgen.A64.bl(target + 4, rulesgen.STORE_VIEW_GET_FIELDS))
        assert words[2] == rulesgen.A64.movz("x9", field)


def test_manifest_section_removes_third_party_services():
    section = rulesgen.manifest_section()
    text = """<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="p.q">
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission android:name="com.google.android.gms.permission.AD_ID"/>
    <application android:name=".App">
        <activity android:name="com.applovin.adview.AppLovinFullscreenActivity" android:exported="false"/>
        <service android:name="com.google.firebase.messaging.FirebaseMessagingService" android:exported="false">
            <intent-filter>
                <action android:name="com.google.firebase.MESSAGING_EVENT"/>
            </intent-filter>
        </service>
        <provider android:name="androidx.startup.InitializationProvider" android:authorities="p.q.androidx-startup">
            <meta-data android:name="com.unity3d.services.core.configuration.AdsSdkInitializer" android:value="androidx.startup"/>
            <meta-data android:name="androidx.work.WorkManagerInitializer" android:value="androidx.startup"/>
        </provider>
        <provider android:name="com.google.firebase.provider.FirebaseInitProvider" android:authorities="p.q.fip"/>
        <meta-data android:name="firebase_crashlytics_collection_enabled" android:value="true"/>
        <activity android:name=".Main"/>
    </application>
</manifest>
"""
    out = patch.strip_manifest(text, section)
    for gone in ("AD_ID", "AppLovin", "FirebaseMessagingService", "MESSAGING_EVENT", "AdsSdkInitializer"):
        assert gone not in out, gone
    for kept in ("android.permission.INTERNET", "InitializationProvider", "WorkManagerInitializer", "FirebaseInitProvider",
                 'android:name=".Main"'):
        assert kept in out, kept
    assert out.count("firebase_crashlytics_collection_enabled") == 1
    assert '<meta-data android:name="firebase_crashlytics_collection_enabled" android:value="false"/>' in out
    assert '<meta-data android:name="google_analytics_adid_collection_enabled" android:value="false"/>' in out
    from arcane_patcher import axml

    axml.encode(out)  # still a well-formed manifest


def test_dex_edits_hold_changed_bytes_only():
    original = bytes(range(200))
    patched = bytearray(original)
    patched[8:12] = b"\1" * 4  # header (checksum): recomputed, not an edit
    patched[40:42] = b"\xaa\xaa"
    patched[60] = 0xBB  # a separate run: the unchanged bytes between are not carried
    patched[150] = 0xCC
    edits = rulesgen.dex_edits(original, bytes(patched), "n")
    assert [(e["offset"], e["new"]) for e in edits] == [(40, "aaaa"), (60, "bb"), (150, "cc")]
    assert patch.apply_edits(original, edits, "x")[32:] == bytes(patched[32:])


def test_committed_rules_are_rules_text():
    [f] = sorted((DATA / "rules").glob("*.json"))
    rules = json.loads(f.read_text(encoding="utf-8"))
    assert f.stem == rules["build_id"] == rulesgen.V29_LIB_BUILD_ID.hex() and rules["game_lib"] == patch.GAME_LIB
    assert rules["format"] == patch.RULES_FORMAT == rulesgen.RULES_FORMAT
    assert f.read_text(encoding="utf-8") == rulesgen.rules_text(rules)  # written by rulesgen (formatting)
    assert set(rules["lib"]) == set(rulesgen.LIB_SETS.values())
    assert set(rules["dex"]) == {"consent", "analytics_upload", "third_party"}
    assert set(rules["assets"]) == {"unity_services"}
    assert rules["manifest"] == rulesgen.manifest_section()
    edits = [e for section in rules["lib"].values() for e in section["edits"]]
    edits += [e for kind in ("dex", "assets") for section in rules[kind].values()
              for es in section.get("files", {}).values() for e in es]
    for e in edits:
        assert set(e) == {"note", "offset", "length", "original_sha256", "new"}  # no original bytes
    # code edits: the dex file and each site only as length and sha256; the new code is the project's own
    code = rules["dex"]["third_party"]["code"]
    assert all(set(f) == {"length", "sha256", "insert", "replace"} for f in code.values())
    for f in code.values():
        for e in f["insert"]:
            assert set(e) == {"note", "code_off", "at", "after", "length", "original_sha256", "units", "refs"}
            assert e["refs"][0].startswith(f"method:{rulesgen.NETGUARD}->")
        for e in f["replace"]:
            assert set(e) == {"note", "code_off", "length", "original_sha256", "registers", "ins", "outs", "units",
                              "refs"}
    assert sum(len(f["insert"]) for f in code.values()) == rulesgen.GUARDED_CALLS
    # the request methods, and the email event method
    assert sum(len(f["replace"]) for f in code.values()) == rulesgen.PUBLISHER_REQUEST_METHODS + 1
    refs = [r for f in code.values() for e in f["replace"] for r in e["refs"]]
    assert refs.count(f"method:{rulesgen.EMAIL_SEND}") == 1 and refs.count(f"method:{rulesgen.EMAIL_EVENT}") == 1
    # the sets the build options and variants name are all there
    assert {name for section, name in patch.OPTION_SETS.values()} <= set(rules["lib"]) | set(rules["dex"])
    variants = json.loads((DATA / "variants.json").read_text(encoding="utf-8"))
    for v in variants.values():
        assert set(v["lib_sets"]) <= set(rules["lib"]) and set(v["dex_sets"]) <= set(rules["dex"])
        assert set(v["asset_sets"]) <= set(rules["assets"])


def test_consent_answer_is_the_privacy_protective_one():
    assert rulesgen.CONSENT_STATUS == {"ads": "non_personalized"}  # no age, no terms


# --- with the real APK -------------------------------------------------------------------------------------------


def _v29_so() -> bytes:
    return patch.read_game_lib(patch.read_inputs(APK))


@needs_apk
def test_real_v29_rules_regenerate_identically():
    """rulesgen on the real APK writes exactly the committed rules."""
    rules = rulesgen.generate(APK)
    assert rulesgen.rules_text(rules) == (DATA / "rules" / f"{rules['build_id']}.json").read_text(encoding="utf-8")


@needs_apk
def test_real_v29_rules_apply_like_the_definitions(tmp_path):
    """The applier with the committed rules gives the same bytes as the definitions written in directly: the game
    library for every combination of sets a build makes, and the consent dex."""
    so = _v29_so()
    assert patch.elf_build_id(so) == rulesgen.V29_LIB_BUILD_ID
    rules = json.loads((DATA / "rules" / f"{patch.elf_build_id(so).hex()}.json").read_text(encoding="utf-8"))
    build = rulesgen.CLIENT_BUILDS[rulesgen.V29_LIB_BUILD_ID]
    for lib in (("local_battles", "guest_login", "ad_rewards", "rate_prompt", "store_timers", "redeem_code",
                 "squad_count", "exchange_packs", "inbox_claim_all", "name_filter"), (),
                ("guest_login", "rate_prompt")):
        expected = so
        for field, key in rulesgen.LIB_SETS.items():
            if key in lib:
                expected = rulesgen.apply_definitions(expected, getattr(build, field))
        assert patch.patch_game_lib(so, patch.Plan(lib=lib), rules) == expected
    base = tmp_path / "base.apk"
    base.write_bytes(rulesgen.base_apk_bytes(APK))
    assert patch.dex_entries(base, patch.Plan(dex=("consent",)), rules) == rulesgen.legacy_consent_entries(base)


@needs_apk
def test_real_v29_code(tmp_path):
    so = _v29_so()
    out = rulesgen.apply_definitions(so, {**rulesgen.CLIENT_PATCHES, **rulesgen.GUEST_LOGIN_PATCHES})
    a = rulesgen.A64
    word = lambda at: int.from_bytes(out[at:at + 4], "little")  # noqa: E731
    assert out[GUEST_AT:GUEST_AT + 8] == MOV_W0_1_RET
    assert out[0x1418820:0x1418824] == so[0x1418820:0x1418824]  # the login still asks the patched guest check
    # the battle starts locally; the result is reported with the battle id / match id
    assert word(0x11F96C8) == a.bl(0x11F96C8, rulesgen.LOCAL_BATTLE_NEW)
    assert word(0xFA4874) == a.mov("x24", "x8") and word(0xFA4E24) == a.b(0xFA4E24, 0xFA487C)
    assert word(0x11F9540) == a.movz("w0", 0)
    # Settings' redeem code row: the store of the remote tag's value (strb w8, [x19, #0x111]) becomes a nop
    out = rulesgen.apply_definitions(so, rulesgen.REDEEM_CODE_PATCHES)
    assert so[0x1137B24:0x1137B28] == bytes.fromhex("68460439") and out[0x1137B24:0x1137B28] == bytes.fromhex("1f2003d5")


def test_squad_count_patch_keeps_every_call_in_place():
    """Synthetic: the squad count patch writes no call of its own but the category check, which stays where the
    client's error handling covers it (a call moved out of that range would end the app on an error there), and its
    branches go back into the count's own loop."""
    out = rulesgen.apply_definitions(_synthetic_so(), rulesgen.SQUAD_COUNT_PATCHES)
    a = rulesgen.A64
    word = lambda at: int.from_bytes(out[at:at + 4], "little")  # noqa: E731
    calls = [(off + 4 * i) for off, items in (p for ps in rulesgen.SQUAD_COUNT_PATCHES.values() for p in ps)
             for i in range(len(items)) if word(off + 4 * i) >> 26 == 0x25]
    assert calls == [0x1875814] and word(0x1875814) == a.bl(0x1875814, rulesgen.SQUAD_COUNT_PASSES_CATEGORY)
    assert word(0x1875818) == a.tbz("w0", 0, 0x1875818, rulesgen.SQUAD_COUNT_NEXT_FILTER)
    assert word(0x18758F8) == a.b(0x18758F8, rulesgen.SQUAD_COUNT_COUNTED)
    assert word(0x1875910) == a.b(0x1875910, rulesgen.SQUAD_COUNT_NEXT_UNIT)


def test_exchange_pack_patch_skips_only_the_missing_store_item():
    """Synthetic: the buy button loads the popup's store item into the register that then holds the locked flag; a
    missing one jumps straight past the flag's read (flag 0: buy), a present one goes on to read it."""
    out = rulesgen.apply_definitions(_synthetic_so(), rulesgen.EXCHANGE_PACK_PATCHES)
    a = rulesgen.A64
    word = lambda at: int.from_bytes(out[at:at + 4], "little")  # noqa: E731
    assert [word(0x18CEF44 + 4 * i) for i in range(3)] == [
        a.ldr("x21", "x20", 0x100), a.cbz("x21", 0x18CEF48, rulesgen.EXCHANGE_PACK_PAST_FLAG), a.ldr("x8", "x21", 0x10)]


@needs_apk
def test_real_v29_exchange_pack_patch():
    """On the real library: the patched words replace the store item's load, its null check and the item's load, and
    the instruction past the flag's read (the jump target) is the original one after `ldrb w21, [x8, #0x160]`."""
    so = _v29_so()
    assert so[0x18CEF44:0x18CEF50] == bytes.fromhex("888240f9480500b4080940f9")
    assert so[0x18CEF54:0x18CEF58] == bytes.fromhex("15814539")  # ldrb w21, [x8, #0x160]
    out = rulesgen.apply_definitions(so, rulesgen.EXCHANGE_PACK_PATCHES)
    assert out[:0x18CEF44] == so[:0x18CEF44] and out[0x18CEF50:] == so[0x18CEF50:]


@pytest.mark.parametrize("patches, room", [
    (rulesgen.INBOX_CLAIM_ALL_PATCHES, {rulesgen.UNUSED_QUEST_CLAIM: 67, rulesgen.UNUSED_QUEST_CLAIM_ALL: 67}),
    (rulesgen.NAME_FILTER_PATCHES, dict.fromkeys(rulesgen._name_filter_code()[0], 63))])
def test_the_new_buttons_code_fits_where_nothing_else_is(patches, room):
    """Synthetic: the code of a changed screen takes exactly the functions nothing calls, and besides them only single
    instructions change (each a branch there); its own branches stay in that code or go to the client's."""
    sites = {off: len(items) for ps in patches.values() for off, items in ps}
    assert {off: n for off, n in sites.items() if n > 1} == room
    out = rulesgen.apply_definitions(_synthetic_so(), patches)
    word = lambda at: int.from_bytes(out[at:at + 4], "little")  # noqa: E731
    hosts = [range(off, off + 4 * n, 4) for off, n in room.items()]
    for off in set(sites) - set(room):
        assert word(off) >> 26 in (0x05, 0x25), hex(off)  # b, bl
        target = off + ((word(off) & 0x3FFFFFF ^ 0x2000000) - 0x2000000) * 4
        assert any(target in h for h in hosts) or target == 0x16DD150  # past "nothing changed", in the same function
    for host in hosts:
        for at in host:
            if word(at) & 0x7E000000 == 0x34000000 or word(at) & 0xFF000010 == 0x54000000:  # cbz / cbnz, b.cond
                assert at + (((word(at) >> 5 & 0x7FFFF) ^ 0x40000) - 0x40000) * 4 in host


@needs_apk
def test_real_v29_store_timer_patch():
    so = _v29_so()
    before = _scroll_rect_cases(so)
    assert before[10] is None  # the timed store cards' tab: no list is updated
    after = _scroll_rect_cases(rulesgen.apply_definitions(so, rulesgen.STORE_TIMER_PATCHES))
    assert after == {**before, 10: 0x70}  # now its cards' list; every other tab unchanged


def test_publisher_service_patches_finish_at_once():
    so = _synthetic_so()
    out = rulesgen.apply_definitions(so, rulesgen.PUBLISHER_SERVICE_PATCHES)
    a = rulesgen.A64
    word = lambda at: int.from_bytes(out[at:at + 4], "little")  # noqa: E731
    for entry, finished in ((rulesgen.IAP_CATALOG_REQUEST, "x1"), (rulesgen.IAP_PRODUCTS_QUERY, "x2")):
        assert word(entry) == a.cbz(finished, entry, entry + 16) and word(entry + 4) == a.mov("x0", finished)
        assert word(entry + 12) == a.b(entry + 12, rulesgen.ACTION_INVOKE) and word(entry + 16) == a.RET
    assert set(rulesgen.PUBLISHER_SERVICE_PATCHES) == {"store catalog not requested", "store products not queried"}


def test_return_at_once_makes_the_whole_method_return_void():
    """A void method's code becomes return-void and nops (the verifier decodes every unit)."""
    from arcane_patcher import dexpatch

    if APK is None or not APK.is_file():
        pytest.skip("ARCANE_TEST_APK not set")
    import io
    import zipfile

    base = rulesgen.base_apk_bytes(APK)
    with zipfile.ZipFile(io.BytesIO(base)) as z:
        dexes = {n: z.read(n) for n in z.namelist() if n.startswith("classes") and n.endswith(".dex")}
    files = rulesgen.return_at_once_edits(dexes, rulesgen.ANALYTICS_UPLOAD_METHODS)
    for name, edits in files.items():
        out = patch.apply_edits(dexes[name], edits, name)
        dx = dexpatch.Dex(bytearray(out))
        for m, code in dx.methods_with_code():
            if dx.method(m) in rulesgen.ANALYTICS_UPLOAD_METHODS:
                regs, insns, units = dx.code_units(code)
                assert units[0] == 0x000E and not any(units[1:])
    with pytest.raises(SystemExit, match="defined with code 0 times"):
        rulesgen.return_at_once_edits(dexes, ("Lno/Such;->m()V",))


# --- third-party connections ------------------------------------------------------------------------------------


@pytest.mark.parametrize("ref, check", [
    ("Ljava/net/URL;->openConnection()Ljava/net/URLConnection;", "url"),
    ("Ljava/net/URL;->openStream()Ljava/io/InputStream;", "url"),
    ("Ljava/net/Socket;->connect(Ljava/net/SocketAddress;I)V", "address"),
    ("Ljava/nio/channels/SocketChannel;->connect(Ljava/net/SocketAddress;)Z", "address"),
    ("Ljavax/net/SocketFactory;->createSocket(Ljava/lang/String;I)Ljava/net/Socket;", "host"),
    ("Ljava/net/Socket;-><init>(Ljava/net/InetAddress;I)V", "inet"),
    ("Ljava/net/InetAddress;->getAllByName(Ljava/lang/String;)[Ljava/net/InetAddress;", "lookup"),
    ("Ljava/net/DatagramSocket;->send(Ljava/net/DatagramPacket;)V", "packet"),
    ("Landroid/webkit/WebView;-><init>(Landroid/content/Context;)V", "webView"),
    ("Lsome/sdk/MyWebView;->loadUrl(Ljava/lang/String;Ljava/util/Map;)V", "web"),
    ("Landroid/webkit/WebView;->loadData(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)V", "webView"),
    ("Ljava/net/URL;->toString()Ljava/lang/String;", None),
    ("Ljava/net/InetAddress;->getByAddress([B)Ljava/net/InetAddress;", None),
])
def test_guard_rules_match_the_network_calls(ref, check):
    hit = rulesgen._GUARD_CALL.match(ref)
    rule = rulesgen.NET_GUARD_RULES[int(hit.lastgroup[1:])] if hit else None
    assert (rule.check.split("(")[0] if rule else None) == check
    if rule:
        assert rule.after == (check == "webView" and "<init>" in ref)


def test_guard_calls():
    """One register or consecutive ones: the range form (any register number); else the 35c form below v16."""
    m = f"{rulesgen.NETGUARD}->web(Ljava/lang/Object;Ljava/lang/String;)V"
    assert rulesgen.invoke_static([300], m).units == (0x0177, 0, 300)
    assert rulesgen.invoke_static([4, 5], m).units == (0x0277, 0, 4)
    assert rulesgen.invoke_static([5, 2], m).units == (0x2071, 0, 0x25)
    assert rulesgen.invoke_static([5, 2], m).refs == (f"method:{m}",)
    with pytest.raises(SystemExit, match="neither consecutive nor all below v16"):
        rulesgen.invoke_static([20, 2], m)
    # an invoke's argument registers (35c up to five, 3rc a range)
    assert rulesgen.invoke_registers([0x5271, 0, 0x4310], 0, 0x71) == [0, 1, 3, 4, 2]
    assert rulesgen.invoke_registers([0x0374, 0, 17], 0, 0x74) == [17, 18, 19]
    assert rulesgen.sdk_package("Lcom/a/b/c/D;") == "com/a/b" and rulesgen.sdk_package("Lokhttp3/internal/x/Y;") == \
        "okhttp3/internal" and rulesgen.sdk_package("Lbo/app/Z;") == "bo/app"


def test_publisher_answers():
    """The request method's answer: the URL tested part by part, its own response class (RETURN_TYPE: the rules name
    none of the SDK's classes), the deletion status the login waits for."""
    from arcane_patcher.dexrewrite import RETURN_TYPE, walk

    request = "La/b/NetworkUtils;->sendRequest(Ljava/lang/String;Ljava/net/URL;Ljava/util/Map;Ljava/lang/String;J)La/b/NetworkResponse;"
    ctor = "La/b/NetworkResponse;-><init>(I[BLjava/util/Map;Ljava/lang/Exception;)V"
    registers, ins, outs, code = rulesgen.answer_code(request, ctor)
    assert (registers, ins, outs) == (6 + 6, 6, 5)  # J takes two registers
    w = list(code.units)
    ops = [(a, op) for a, op in walk(w)]
    assert w[0] == 0x106E and w[2] == 7  # url.toString(): the URL is the second parameter, v7
    assert any(r.endswith("DEL_REC_NOT_FOUND\"}}") for r in code.refs)
    assert f"type:{RETURN_TYPE}" in code.refs and f"method:{RETURN_TYPE}-><init>(I[BLjava/util/Map;Ljava/lang/Exception;)V" in code.refs
    assert not any("La/b/" in r for r in code.refs)
    assert "method:Ljava/util/Collections;->emptyMap()Ljava/util/Map;" in code.refs
    # every branch lands on an instruction
    starts = {a for a, _ in ops}
    for a, op in ops:
        if op in (0x38, 0x29):
            off = w[a + 1] - 0x10000 if w[a + 1] & 0x8000 else w[a + 1]
            assert a + off in starts
    assert ops[-1][1] == 0x11  # return-object
    # the email verification request method: an EMAIL_VERIFICATION URL goes to the game server first, with the
    # method's method, URL, headers and body (v6..v9), and its {code, body} builds the response
    assert rulesgen.is_email_verification_request(request)
    assert code.refs[1:4] == (f"string:{rulesgen.EMAIL_VERIFICATION}",
                              "method:Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z",
                              f"method:{rulesgen.EMAIL_SEND}")
    send = next(a for a, op in ops if op == 0x71 and w[a + 2] == 0x9876)
    assert w[send] >> 12 == 4  # four arguments: v6, v7, v8, v9
    assert "type:Ljava/lang/Integer;" in code.refs and "type:[B" in code.refs
    goto = next(a for a, op in ops if op == 0x29 and a > send)
    new = next(a for a, op in ops if op == 0x22)
    assert goto + w[goto + 1] == new  # straight to building the response from the server's answer
    other = rulesgen.answer_code(request.replace("Ljava/lang/String;J)", "Ljava/lang/String;I)"), ctor)
    assert not rulesgen.is_email_verification_request(request.replace("J)", "I)"))
    assert f"method:{rulesgen.EMAIL_SEND}" not in other[3].refs and other[:3] == (6 + 5, 5, 5)
    with pytest.raises(SystemExit, match="does not construct"):
        rulesgen.answer_code(request, "La/c/NetworkResponse;-><init>(I[BLjava/lang/String;Ljava/lang/Exception;)V")
    nonce = rulesgen.answer_code(request.replace("La/b/NetworkResponse;", "La/c/NetworkResponse;"),
                                 "La/c/NetworkResponse;-><init>(I[BLjava/lang/String;Ljava/lang/Exception;)V")[3]
    assert "method:Ljava/util/Collections;->emptyMap()Ljava/util/Map;" not in nonce.refs  # null instead of a map


def test_email_event_hands_the_event_to_the_game_server():
    """The SDK's email event method (an instance method: this, the event's map) only passes the map on."""
    registers, ins, outs, code = rulesgen.email_event_code()
    assert (registers, ins, outs) == (2, 2, 1)
    assert code.units == (0x1071, 0, 1, 0x0E) and code.refs == (f"method:{rulesgen.EMAIL_EVENT}",)


def test_unity_services_off():
    original = rulesgen.unity_connect_bytes(rulesgen.UNITY_CONNECT)
    data = bytes(range(256)) * 4 + original + bytes(64)
    edits = rulesgen.unity_services_edits(data)
    assert all(e["length"] == 1 and e["new"] == "00" for e in edits) and len(edits) == 4
    out = patch.apply_edits(data, edits, "globalgamemanagers")
    assert out == data.replace(original, rulesgen.unity_connect_bytes({**rulesgen.UNITY_CONNECT,
                                                                      **rulesgen.UNITY_CONNECT_OFF}))
    for bad in (data.replace(original, b"x" * len(original)), data + original):
        with pytest.raises(SystemExit, match="is not the client's"):
            rulesgen.unity_services_edits(bad)


@needs_apk
def test_real_v29_refuses_another_set_of_sdks(monkeypatch):
    """An APK whose packages with network calls are not NET_SDKS (another SDK version) is refused."""
    dexes = {n: d for n, d in _real_dexes().items()}
    monkeypatch.setattr(rulesgen, "NET_SDKS", {k: v for k, v in rulesgen.NET_SDKS.items() if k != "okhttp3"})
    with pytest.raises(SystemExit, match=r"new \['okhttp3'\]"):
        rulesgen.third_party_section(dexes)
    monkeypatch.setattr(rulesgen, "PUBLISHER_REQUEST_METHODS", 5)
    with pytest.raises(SystemExit, match="6 request methods, expected 5"):
        rulesgen.third_party_section(dexes)
    monkeypatch.undo()
    # another SDK version: the email verification request method or the email event method is not the one checked
    monkeypatch.setattr(rulesgen, "EMAIL_VERIFICATION_REQUEST", ("sendRequest", "(Ljava/lang/String;)"))
    with pytest.raises(SystemExit, match="0 publisher SDK request methods sendRequest"):
        rulesgen.third_party_section(dexes)
    monkeypatch.undo()
    monkeypatch.setattr(rulesgen, "EMAIL_EVENT_METHOD", ("triggerEmailEvent", "(Ljava/lang/String;)V"))
    with pytest.raises(SystemExit, match="has 0 triggerEmailEvent"):
        rulesgen.third_party_section(dexes)


def _real_dexes() -> dict[str, bytes]:
    import io
    import re
    import zipfile

    with zipfile.ZipFile(io.BytesIO(rulesgen.base_apk_bytes(APK))) as z:
        return {n: z.read(n) for n in z.namelist() if re.fullmatch(r"classes\d*\.dex", n)}
