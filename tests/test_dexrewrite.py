"""dexrewrite.py: code edits that change a dex file's size. The oracle is what the code means (dexsemantics.py: every
method's instructions with references by name, branches, try ranges, handlers and line positions as instruction
numbers): a rewrite keeps it, apart from the inserted calls and the replaced methods. Written without edits, every dex
of the client comes out byte for byte identical. A small dex is compiled from Java for the branch / switch / try /
debug-info cases (needs a JDK and the Android build-tools' d8); its result is checked by the platform's own dex file
verifier (dexdump) when the build-tools have it. Tests that need the real APK run only when ARCANE_TEST_APK names it."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import subprocess
import zipfile

import pytest
from conftest import APK, DATA, needs_apk
from dexsemantics import dex_semantics

from arcane_patcher import dexpatch, dexrewrite, patch, rulesgen, sdktools
from arcane_patcher.dexrewrite import Code, DexFile, DexRewriteError, Insertion, Replacement

GUARD = "Larcane/netguard/NetGuard;"
URL_CHECK = f"method:{GUARD}->url(Ljava/net/URL;)V"


def test_encodings():
    for v in (0, 1, 127, 128, 300, 0x3FFF, 0x4000, 0xFFFFFFFF):
        assert dexrewrite.uleb(dexrewrite.uleb_bytes(v), 0) == (v, len(dexrewrite.uleb_bytes(v)))
    for v in (0, 1, -1, 63, 64, -64, -65, 1000, -1000, 2**31 - 1, -2**31):
        assert dexrewrite.sleb(dexrewrite.sleb_bytes(v), 0)[0] == v
    for s in ("", "abc", "a\0b", "é中", "\U0001f600"):
        item = dexrewrite.string_data_item(s)
        n, o = dexrewrite.uleb(item, 0)
        assert n == len(s.encode("utf-16-le")) // 2 and item[-1] == 0
        assert dexrewrite.mutf8_decode(item[o:-1]) == s == dexpatch._mutf8(item[o:-1])
    # the dex's string order is UTF-16 code unit order: a surrogate pair sorts below U+FFFF
    assert dexrewrite.string_key("\U0001f600") < dexrewrite.string_key("￿")
    assert dexrewrite.split_proto("(I[JLa/B;[[Lc;)V") == (["I", "[J", "La/B;", "[[Lc;"], "V")
    assert dexrewrite.shorty("(I[JLa/B;)Ljava/lang/String;") == "LILL"


def test_merge_keeps_order():
    remap, added = dexrewrite._merge([10, 20, 30], [5, 25, 40])
    assert list(remap) == [1, 2, 4] and added == {5: 0, 25: 3, 40: 5}


# --- a dex compiled from Java -------------------------------------------------------------------------------------

JAVA = """
package t;

public class T {
    static int f(int x) { return x * 3 + 1; }

    public static int run(java.net.URL u, int n) {
        int a = 0;
        for (int i = 0; i < n; i++) {
            try {
                u.openConnection();
                a += f(i);
            } catch (java.io.IOException e) {
                a -= 1;
            }
            switch (i) { case 0: a += 3; break; case 1: a += 5; break; case 2: a += 7; break; default: a += 11; }
            switch (i * 1000) { case 0: a++; break; case 5000: a--; break; case 90000: a += 2; break; default: }
        }
        int[] arr = {1, 2, 3, 4, 5, 6, 7};
        String s = "t" + a;
        return a + arr[n % 7] + s.length();
    }
}
"""


def _d8() -> tuple:
    try:
        bt = sdktools.find_build_tools()
        return sdktools.tool(bt, "d8"), bt
    except SystemExit:
        return None, None


@pytest.fixture(scope="module")
def small_dex(tmp_path_factory) -> bytes:
    d8, _ = _d8()
    if not shutil.which("javac") or d8 is None:
        pytest.skip("needs a JDK and the Android build-tools (d8)")
    work = tmp_path_factory.mktemp("small")
    (work / "t").mkdir()
    (work / "t" / "T.java").write_text(JAVA, encoding="utf-8")
    subprocess.run(["javac", "-g", "--release", "11", "-d", str(work / "classes"), str(work / "t" / "T.java")],
                   check=True)
    (work / "dex").mkdir()
    subprocess.run([str(d8), "--debug", "--min-api", "21", "--output", str(work / "dex"),
                    str(work / "classes" / "t" / "T.class")], check=True)
    return (work / "dex" / "classes.dex").read_bytes()


def _verify(tmp_path, dex: bytes) -> None:
    """The platform's dex file verifier (dexdump runs it) accepts `dex`, when the build-tools have dexdump."""
    _, bt = _d8()
    dump = bt / "dexdump" if bt else None
    if dump is None or not dump.exists():
        return
    f = tmp_path / "check.dex"
    f.write_bytes(dexpatch.Dex(bytearray(dex)).finish())
    r = subprocess.run([str(dump), "-c", str(f)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert r.returncode == 0 and "Checksum verified" in r.stdout + r.stderr, r.stdout + r.stderr


def _method(dx: DexFile, ref: str) -> int:
    [code] = [c for _cls, m, _f, c in dx.class_methods() if dx.method(m) == ref]
    return code


RUN = "Lt/T;->run(Ljava/net/URL;I)I"


def _invokes(dx: DexFile, code: int, target: str) -> list[tuple[int, list[int]]]:
    w = dx.code_units(code)
    return [(a, rulesgen.invoke_registers(w, a, op)) for a, op in dexrewrite.walk(w)
            if op in (0x6E, 0x74) and dx.method(w[a + 1]) == target]


def _site(dx: DexFile, code: int, at: int, size: int = 3) -> str:
    return hashlib.sha256(dx.data[code + 16 + 2 * at:code + 16 + 2 * (at + size)]).hexdigest()


def test_unedited_dex_is_identical(small_dex):
    assert dexrewrite.rewrite(small_dex) == small_dex


def test_inserted_check_keeps_what_the_method_means(small_dex, tmp_path):
    """A check before URL.openConnection inside a loop, a try range, two switches and an array payload: the branches,
    the try range, the handler, the switch tables and the line positions all still point at the same instructions;
    the check is inside the try range (it throws like the call it guards)."""
    dx = DexFile(small_dex)
    code = _method(dx, RUN)
    [(at, [url])] = _invokes(dx, code, "Ljava/net/URL;->openConnection()Ljava/net/URLConnection;")
    ins = Insertion(code, at, False, rulesgen.invoke_static([url], f"{GUARD}->url(Ljava/net/URL;)V"), 3,
                    _site(dx, code, at))
    out = dexrewrite.rewrite(small_dex, [ins])
    _verify(tmp_path, out)
    before, after = dex_semantics(small_dex), dex_semantics(out, GUARD)
    assert before == after
    new = DexFile(out)
    ncode = _method(new, RUN)
    [(nat, _)] = _invokes(new, ncode, "Ljava/net/URL;->openConnection()Ljava/net/URLConnection;")
    w = new.code_units(ncode)
    assert new.method(w[nat - 2]) == f"{GUARD}->url(Ljava/net/URL;)V" and w[nat - 3] & 0xFF == 0x77 and w[nat - 1] == url
    _, _, _, _, _, size = new.code_header(ncode)
    o = ncode + 16 + 2 * size + (2 * size) % 4
    start, count, _ = struct.unpack_from("<IHH", new.data, o)
    assert start <= nat - 3 < start + count  # the check is in the try range


def test_long_insertions_widen_branches(small_dex, tmp_path):
    """Inserted code that pushes a short goto's target out of its reach makes it a goto/16; payloads stay aligned."""
    dx = DexFile(small_dex)
    code = _method(dx, RUN)
    [(at, [url])] = _invokes(dx, code, "Ljava/net/URL;->openConnection()Ljava/net/URLConnection;")
    one = rulesgen.invoke_static([url], f"{GUARD}->url(Ljava/net/URL;)V")
    big = Code(one.units * 60, one.refs * 60)  # 180 units
    w0 = dx.code_units(code)
    short_gotos = [a for a, op in dexrewrite.walk(w0) if op == 0x28]
    assert short_gotos
    out = dexrewrite.rewrite(small_dex, [Insertion(code, at, False, big, 3, _site(dx, code, at))])
    _verify(tmp_path, out)
    assert dex_semantics(small_dex) == dex_semantics(out, GUARD)
    new = DexFile(out)
    w = new.code_units(_method(new, RUN))
    ops = [(a, op) for a, op in dexrewrite.walk(w)]
    assert any(op == 0x29 for _, op in ops)  # a goto/16 now
    assert all(a % 2 == 0 for a, op in ops if op == -1)  # payloads at even addresses


def test_insertion_after_a_call(small_dex, tmp_path):
    """A check after a call (as after a WebView's constructor): what branched past the call still lands after the
    check, the check stays in the call's try range; 3 inserted units move the payloads to odd addresses, so they get
    a nop in front again."""
    dx = DexFile(small_dex)
    code = _method(dx, RUN)
    [(at, regs)] = _invokes(dx, code, "Ljava/net/URL;->openConnection()Ljava/net/URLConnection;")
    check = rulesgen.invoke_static(regs, f"{GUARD}->url(Ljava/net/URL;)V")
    out = dexrewrite.rewrite(small_dex, [Insertion(code, at, True, check, 3, _site(dx, code, at))])
    _verify(tmp_path, out)
    new = DexFile(out)
    w = new.code_units(_method(new, RUN))
    [(nat, _)] = _invokes(new, _method(new, RUN), "Ljava/net/URL;->openConnection()Ljava/net/URLConnection;")
    assert new.method(w[nat + 4]) == f"{GUARD}->url(Ljava/net/URL;)V"
    assert all(a % 2 == 0 for a, op in dexrewrite.walk(w) if op == -1)
    assert dex_semantics(small_dex) == dex_semantics(out, GUARD)


def test_replacement_and_new_ids(small_dex, tmp_path):
    """A replaced method gets the new code (strings, a type, methods the dex did not have: every table renumbered),
    its return type by RETURN_TYPE; every other method keeps its meaning."""
    dx = DexFile(small_dex)
    code = _method(dx, "Lt/T;->f(I)I")
    old = dx.data[code:dx.code_item_end(code)]
    a = rulesgen._Asm()
    a.const_string(0, "a new string é")
    a.invoke(0x71, [0], "Lzz/New;->m(Ljava/lang/String;)I")
    a.move_result(0, False)
    a.units.append(0x0F00)  # return v0
    rep = Replacement(code, len(old), hashlib.sha256(old).hexdigest(), 2, 1, 1, a.code())
    out = dexrewrite.rewrite(small_dex, replacements=[rep])
    _verify(tmp_path, out)
    before, after = dex_semantics(small_dex), dex_semantics(out)
    assert {k: v for k, v in before.items() if k != "Lt/T;->f(I)I"} == {k: v for k, v in after.items()
                                                                        if k != "Lt/T;->f(I)I"}
    regs, ins, insns, tries, debug = after["Lt/T;->f(I)I"]
    assert (regs, ins, tries, debug) == (2, 1, (), ())
    assert [r for _, r in insns] == [("a new string é",), ("Lzz/New;->m(Ljava/lang/String;)I",), (), ()]
    new = DexFile(out)
    strings = [new.string(i) for i in range(new.n_strings)]
    assert strings == sorted(strings, key=dexrewrite.string_key)


def test_sites_are_checked(small_dex):
    dx = DexFile(small_dex)
    code = _method(dx, RUN)
    [(at, [url])] = _invokes(dx, code, "Ljava/net/URL;->openConnection()Ljava/net/URLConnection;")
    one = rulesgen.invoke_static([url], f"{GUARD}->url(Ljava/net/URL;)V")
    with pytest.raises(DexRewriteError, match="not the instruction"):
        dexrewrite.rewrite(small_dex, [Insertion(code, at, False, one, 3, "0" * 64)])
    with pytest.raises(DexRewriteError, match="not an instruction address"):
        dexrewrite.rewrite(small_dex, [Insertion(code, at + 1, False, one, 3, _site(dx, code, at + 1))])
    with pytest.raises(DexRewriteError, match="not the code"):
        dexrewrite.rewrite(small_dex, replacements=[Replacement(code, 10, "0" * 64, 1, 1, 0, Code((0x0E,), ()))])
    with pytest.raises(DexRewriteError, match="more index operands"):
        dexrewrite.rewrite(small_dex, [Insertion(code, at, False, Code(one.units, ()), 3, _site(dx, code, at))])


# --- the client's dex files ---------------------------------------------------------------------------------------


def _dexes() -> dict[str, bytes]:
    with zipfile.ZipFile(__import__("io").BytesIO(rulesgen.base_apk_bytes(APK))) as z:
        return {n: z.read(n) for n in z.namelist() if re.fullmatch(r"classes\d*\.dex", n)}


@needs_apk
def test_real_v29_dex_files_are_written_identically():
    for name, data in _dexes().items():
        assert dexrewrite.rewrite(data) == data, name


@needs_apk
def test_real_v29_third_party_rules_keep_every_method(tmp_path):
    """The committed third-party rules on the client's dex files: every method means what it meant, apart from the
    inserted checks (341, each before / after its call), the publisher SDK's request methods, which answer at once
    (the email verification one sends those requests to the game server first), and its email event method, which
    hands the event to the game server; every file passes the platform's dex verifier."""
    rules = json.loads((DATA / "rules" / f"{rulesgen.V29_LIB_BUILD_ID.hex()}.json").read_text(encoding="utf-8"))
    code = rules["dex"]["third_party"]["code"]
    dexes = _dexes()
    checks = forwarding = events = 0
    for name, spec in sorted(code.items()):
        inserts, replaces = patch.code_edits([("third_party", spec)])
        out = dexrewrite.rewrite(dexes[name], inserts, replaces)
        _verify(tmp_path, out)
        before, after = dex_semantics(dexes[name]), dex_semantics(out, GUARD)
        requests = {r for r in before if any(f"->{n}(" in r for n in rulesgen.PUBLISHER_REQUEST_NAMES)
                    and r.rsplit(")", 1)[1].endswith("/NetworkResponse;")}
        email_event = {r for r in before if r.startswith(f"L{rulesgen.PUBLISHER_ROOT}/")
                       and r.split("->")[1] == "".join(rulesgen.EMAIL_EVENT_METHOD)}
        replaced = requests | email_event
        assert len(replaced) == len(spec["replace"])
        assert {k: v for k, v in before.items() if k not in replaced} == {k: v for k, v in after.items()
                                                                          if k not in replaced}
        for r in replaced:
            refs = [x for _, refs in after[r][2] if isinstance(refs, tuple) for x in refs]
            if r in email_event:
                assert refs == [rulesgen.EMAIL_EVENT], refs
                events += 1
                continue
            assert any("DEL_REC_NOT_FOUND" in x for x in refs if isinstance(x, str)), r
            sends = rulesgen.EMAIL_SEND in refs
            assert sends == rulesgen.is_email_verification_request(r), r
            forwarding += sends
        new = DexFile(out)
        for _cls, _m, _f, c in new.class_methods():
            if c:
                w = new.code_units(c)
                checks += sum(1 for a, op in dexrewrite.walk(w) if op in (0x71, 0x77)
                              and new.method(w[a + 1]).startswith(GUARD + "->"))
    assert checks == rulesgen.GUARDED_CALLS
    assert (forwarding, events) == (1, 1)
