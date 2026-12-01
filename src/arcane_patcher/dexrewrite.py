# SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
# Copyright (C) the arcane-patcher contributors
# What this module writes into a client build is covered by the additional permission (GPL section 7) in
# LICENSES/AdditionRef-arcane-client-linking.txt; it grants no rights to the game client itself.
"""Code edits of a dex file that change its size: instructions inserted into a method, a method's code replaced.

dexpatch.py only rewrites bytes in place. Inserting a call needs more: the called method must be in the dex's
sorted id tables (adding one renumbers every later entry, so every reference in the file is rewritten), the method's
branches, try ranges and debug line table move with its instructions, and every later item of the file moves. This
module reads a whole dex file, applies the edits and writes it again:

- ids: the strings, types, prototypes and methods the new code refers to are added in sorted order; every index
  in the file (instructions, class data, annotations, encoded values, debug info, catch handlers) is renumbered;
- inserted code (Insertion) goes before or after one instruction of a method: whatever branched to that instruction,
  started a try range there or recorded a line there now reaches the inserted code first (before), or the inserted
  code belongs to the instruction it follows (after); branches widen where an offset no longer fits (goto -> goto/16
  -> goto/32), switch / array payloads stay 4-byte aligned, const-string becomes const-string/jumbo when its string's
  new index needs 32 bits;
- a replaced method (Replacement) gets new code with no try ranges and no debug info;
- every section keeps its place and its items their order (new items go to the end of their section), so the same
  file written without edits comes out byte for byte identical (a test checks this on every dex of the client).

New code is given as instruction units with symbolic references (Code): each index operand, in instruction order,
takes the next entry of `refs` ("method:Lx;->name(I)V", "type:Lx;", "string:text", "field:Lx;->name:I",
"proto:(I)V"; in a replacement, "{return}" stands for the method's own return type). Every original site is checked (its instruction's length and sha256, or the replaced code item's)
before anything is written. Dex files with call sites, method handles or hidden-API data are refused (the client
has none). The header's checksum and signature are left to dexpatch.Dex.finish.
"""

from __future__ import annotations

import bisect
import functools
import hashlib
import struct
from array import array
from dataclasses import dataclass

NO_INDEX = 0xFFFFFFFF


class DexRewriteError(ValueError):
    pass


# --- encodings ------------------------------------------------------------------------------------------------

def uleb(d, o: int) -> tuple[int, int]:
    r = s = 0
    while True:
        b = d[o]
        o += 1
        r |= (b & 0x7F) << s
        s += 7
        if b < 0x80:
            return r, o


def sleb(d, o: int) -> tuple[int, int]:
    r = s = 0
    while True:
        b = d[o]
        o += 1
        r |= (b & 0x7F) << s
        s += 7
        if b < 0x80:
            if b & 0x40:
                r -= 1 << s
            return r, o


def uleb_bytes(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def sleb_bytes(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if (v == 0 and not b & 0x40) or (v == -1 and b & 0x40):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def mutf8_decode(b: bytes) -> str:
    """Modified UTF-8 (NUL as C0 80, supplementary characters as two 3-byte surrogates) to str (surrogates kept)."""
    if b.isascii():
        return b.decode("ascii")
    units, i = [], 0
    while i < len(b):
        c = b[i]
        if c < 0x80:
            units.append(c)
            i += 1
        elif c >> 5 == 0x6:
            units.append(((c & 0x1F) << 6) | (b[i + 1] & 0x3F))
            i += 2
        else:
            units.append(((c & 0x0F) << 12) | ((b[i + 1] & 0x3F) << 6) | (b[i + 2] & 0x3F))
            i += 3
    return struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", "surrogatepass")


def string_data_item(s: str) -> bytes:
    """A string_data_item: uleb128 UTF-16 length, modified UTF-8, NUL."""
    units = struct.unpack(f"<{len(s.encode('utf-16-le', 'surrogatepass')) // 2}H",
                          s.encode("utf-16-le", "surrogatepass"))
    out = bytearray(uleb_bytes(len(units)))
    for u in units:
        if 0 < u < 0x80:
            out.append(u)
        elif u < 0x800:
            out += bytes([0xC0 | (u >> 6), 0x80 | (u & 0x3F)])
        else:
            out += bytes([0xE0 | (u >> 12), 0x80 | ((u >> 6) & 0x3F), 0x80 | (u & 0x3F)])
    out.append(0)
    return bytes(out)


def string_key(s: str) -> bytes:
    """The dex's string order: by UTF-16 code units."""
    return s.encode("utf-16-be", "surrogatepass")


# --- instructions ---------------------------------------------------------------------------------------------

# format of every opcode; its size in 16-bit units is the format's first digit
_FORMATS = (["10x", "12x", "22x", "32x", "12x", "22x", "32x", "12x", "22x", "32x"]
            + ["11x"] * 4 + ["10x"] + ["11x"] * 3
            + ["11n", "21s", "31i", "21h", "21s", "31i", "51l", "21h"]
            + ["21c", "31c", "21c", "11x", "11x", "21c", "22c", "12x", "21c", "22c", "35c", "3rc", "31t", "11x",
               "10t", "20t", "30t", "31t", "31t"]
            + ["23x"] * 5 + ["22t"] * 6 + ["21t"] * 6 + ["10x"] * 6 + ["23x"] * 14 + ["22c"] * 14 + ["21c"] * 14
            + ["35c"] * 5 + ["10x"] + ["3rc"] * 5 + ["10x"] * 2 + ["12x"] * 21 + ["23x"] * 32 + ["12x"] * 32
            + ["22s"] * 8 + ["22b"] * 11 + ["10x"] * 23 + ["45cc", "4rcc", "35c", "3rc", "21c", "21c"])
assert len(_FORMATS) == 256
SIZES = bytes(int(f[0]) for f in _FORMATS)

# the index operands of an opcode: (kind, unit, 16 or 32 bits)
_INDEX: dict[int, tuple[tuple[str, int, int], ...]] = {0x1A: (("string", 1, 16),), 0x1B: (("string", 1, 32),)}
for _op in (0x1C, 0x1F, 0x20, 0x22, 0x23, 0x24, 0x25):
    _INDEX[_op] = (("type", 1, 16),)
for _op in [*range(0x52, 0x6E)]:
    _INDEX[_op] = (("field", 1, 16),)
for _op in [*range(0x6E, 0x73), *range(0x74, 0x79)]:
    _INDEX[_op] = (("method", 1, 16),)
_INDEX[0xFA] = _INDEX[0xFB] = (("method", 1, 16), ("proto", 3, 16))
_INDEX[0xFF] = (("proto", 1, 16),)
_UNSUPPORTED = {0xFC: "invoke-custom", 0xFD: "invoke-custom/range", 0xFE: "const-method-handle"}
INDEX_OPS = frozenset(_INDEX)

GOTO, GOTO16, GOTO32 = 0x28, 0x29, 0x2A
_SWITCH_OR_FILL = {0x26, 0x2B, 0x2C}  # 31t: fill-array-data, packed-switch, sparse-switch (target: a payload)
_IF = set(range(0x32, 0x3E))  # 22t / 21t: 16-bit branch offset
_PAYLOADS = {0x0100: "packed", 0x0200: "sparse", 0x0300: "array"}


def payload_size(w, i: int) -> int:
    """Size in units of the payload pseudo-instruction at w[i]."""
    ident = w[i]
    if ident == 0x0100:
        return w[i + 1] * 2 + 4
    if ident == 0x0200:
        return w[i + 1] * 4 + 2
    width, count = w[i + 1], w[i + 2] | (w[i + 3] << 16)
    return (width * count + 1) // 2 + 4


def insn_size(w, i: int) -> int:
    u = w[i]
    if u in _PAYLOADS:
        return payload_size(w, i)
    return SIZES[u & 0xFF]


def walk(w, start: int = 0, end: int | None = None):
    """(address, opcode) of every instruction of `w` (payloads have opcode -1)."""
    i, n = start, len(w) if end is None else end
    sizes = SIZES
    while i < n:
        u = w[i]
        if u in _PAYLOADS:
            yield i, -1
            i += payload_size(w, i)
        else:
            yield i, u & 0xFF
            i += sizes[u & 0xFF]


def _s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def _s32(v: int) -> int:
    return v - 0x100000000 if v & 0x80000000 else v


def branch_target(w, i: int, op: int) -> int:
    if op == GOTO:
        o = (w[i] >> 8) - 0x100 if w[i] & 0x8000 else w[i] >> 8
    elif op == GOTO16 or op in _IF:
        o = _s16(w[i + 1])
    else:  # goto/32, 31t
        o = _s32(w[i + 1] | (w[i + 2] << 16))
    return i + o


# --- the edits ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Code:
    """New instruction units; each index operand (in instruction order) takes the next entry of refs, its
    placeholder in `units` being 0."""
    units: tuple[int, ...]
    refs: tuple[str, ...]


@dataclass(frozen=True)
class Insertion:
    """`code` inserted before (or after) the instruction at unit address `at` of the code item at `code_off`, whose
    units are `length` units with sha256 `sha256`."""
    code_off: int
    at: int
    after: bool
    code: Code
    length: int
    sha256: str


RETURN_TYPE = "{return}"  # in a replacement's references: the return type of the method whose code it replaces


@dataclass(frozen=True)
class Replacement:
    """The code item at `code_off` (`length` bytes, sha256 `sha256`) replaced by `code` (no try ranges, no debug
    info) with these register counts. Its references may name RETURN_TYPE for the method's own return type."""
    code_off: int
    length: int
    sha256: str
    registers: int
    ins: int
    outs: int
    code: Code


def _parse_ref(ref: str) -> tuple[str, str]:
    kind, sep, value = ref.partition(":")
    if not sep or kind not in ("string", "type", "field", "method", "proto"):
        raise DexRewriteError(f"bad reference {ref!r}")
    return kind, value


def split_proto(proto: str) -> tuple[list[str], str]:
    """"(ILx;[J)V" -> (["I", "Lx;", "[J"], "V")."""
    if not proto.startswith("(") or ")" not in proto:
        raise DexRewriteError(f"bad prototype {proto!r}")
    params, ret = proto[1:].split(")", 1)
    out, i = [], 0
    while i < len(params):
        j = i
        while params[j] == "[":
            j += 1
        j = params.index(";", j) + 1 if params[j] == "L" else j + 1
        out.append(params[i:j])
        i = j
    return out, ret


def shorty(proto: str) -> str:
    params, ret = split_proto(proto)
    return "".join("L" if t[0] in "L[" else t for t in [ret, *params])


def split_member(ref: str) -> tuple[str, str, str]:
    """"Lx;->name(I)V" -> ("Lx;", "name", "(I)V"); "Lx;->name:I" -> ("Lx;", "name", "I")."""
    cls, sep, rest = ref.partition("->")
    if not sep:
        raise DexRewriteError(f"bad member reference {ref!r}")
    if "(" in rest:
        name = rest[:rest.index("(")]
        return cls, name, rest[len(name):]
    name, _, typ = rest.partition(":")
    return cls, name, typ


# --- reading --------------------------------------------------------------------------------------------------

# map item types
T_HEADER, T_STRING_ID, T_TYPE_ID, T_PROTO_ID, T_FIELD_ID, T_METHOD_ID, T_CLASS_DEF = 0, 1, 2, 3, 4, 5, 6
T_CALL_SITE, T_METHOD_HANDLE = 7, 8
T_MAP, T_TYPE_LIST, T_ANN_SET_REF, T_ANN_SET = 0x1000, 0x1001, 0x1002, 0x1003
T_CLASS_DATA, T_CODE, T_STRING_DATA, T_DEBUG, T_ANNOTATION, T_ENC_ARRAY, T_ANN_DIR = (
    0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006)
T_HIDDENAPI = 0xF000
ID_SIZES = {T_STRING_ID: 4, T_TYPE_ID: 4, T_PROTO_ID: 12, T_FIELD_ID: 8, T_METHOD_ID: 8, T_CLASS_DEF: 32}
ALIGN4 = {T_HEADER, T_STRING_ID, T_TYPE_ID, T_PROTO_ID, T_FIELD_ID, T_METHOD_ID, T_CLASS_DEF, T_MAP, T_TYPE_LIST,
          T_ANN_SET_REF, T_ANN_SET, T_CODE, T_ANN_DIR}


class DexFile:
    """A dex file's id tables and section map, with lookups by name (the reader rulesgen and rewrite share)."""

    def __init__(self, data: bytes):
        d = self.data = bytes(data)
        if d[:4] != b"dex\n" or d[7] != 0 or d[4:7] not in (b"035", b"037", b"038", b"039"):
            raise DexRewriteError("not a dex file (or an unknown dex version)")
        if struct.unpack_from("<I", d, 0x28)[0] != 0x12345678:
            raise DexRewriteError("not a little-endian dex file")
        (map_off,) = struct.unpack_from("<I", d, 0x34)
        (n,) = struct.unpack_from("<I", d, map_off)
        self.sections = [struct.unpack_from("<HHII", d, map_off + 4 + 12 * i) for i in range(n)]
        self.sections = [(t, c, o) for t, _, c, o in self.sections]
        kinds = {t for t, _, _ in self.sections}
        for t, name in ((T_CALL_SITE, "call sites"), (T_METHOD_HANDLE, "method handles"), (T_HIDDENAPI, "hidden-API data")):
            if t in kinds:
                raise DexRewriteError(f"dex files with {name} are not supported")
        self.n_strings, self.o_strings = struct.unpack_from("<II", d, 0x38)
        self.n_types, self.o_types = struct.unpack_from("<II", d, 0x40)
        self.n_protos, self.o_protos = struct.unpack_from("<II", d, 0x48)
        self.n_fields, self.o_fields = struct.unpack_from("<II", d, 0x50)
        self.n_methods, self.o_methods = struct.unpack_from("<II", d, 0x58)
        self.n_classes, self.o_classes = struct.unpack_from("<II", d, 0x60)
        self.string_offs = array("I", d[self.o_strings:self.o_strings + 4 * self.n_strings])
        self.type_ids = array("I", d[self.o_types:self.o_types + 4 * self.n_types])
        self.protos = [struct.unpack_from("<III", d, self.o_protos + 12 * i) for i in range(self.n_protos)]
        self.fields = [struct.unpack_from("<HHI", d, self.o_fields + 8 * i) for i in range(self.n_fields)]
        self.methods = [struct.unpack_from("<HHI", d, self.o_methods + 8 * i) for i in range(self.n_methods)]
        self.classes = [list(struct.unpack_from("<8I", d, self.o_classes + 32 * i)) for i in range(self.n_classes)]
        self._strings: dict[int, str] = {}
        self._type_lists: dict[int, tuple[int, ...]] = {}
        self._method_names: dict[int, str] = {}

    # --- lookups ---

    def string(self, i: int) -> str:
        s = self._strings.get(i)
        if s is None:
            o = self.string_offs[i]
            _, o = uleb(self.data, o)
            s = self._strings[i] = mutf8_decode(self.data[o:self.data.index(0, o)])
        return s

    def type_name(self, i: int) -> str:
        return self.string(self.type_ids[i])

    def type_list(self, off: int) -> tuple[int, ...]:
        if not off:
            return ()
        t = self._type_lists.get(off)
        if t is None:
            (n,) = struct.unpack_from("<I", self.data, off)
            t = self._type_lists[off] = struct.unpack_from(f"<{n}H", self.data, off + 4)
        return t

    def proto(self, i: int) -> str:
        _, ret, params = self.protos[i]
        return "(" + "".join(self.type_name(t) for t in self.type_list(params)) + ")" + self.type_name(ret)

    def method(self, i: int) -> str:
        s = self._method_names.get(i)
        if s is None:
            cls, proto, name = self.methods[i]
            s = self._method_names[i] = f"{self.type_name(cls)}->{self.string(name)}{self.proto(proto)}"
        return s

    def field(self, i: int) -> str:
        cls, typ, name = self.fields[i]
        return f"{self.type_name(cls)}->{self.string(name)}:{self.type_name(typ)}"

    def class_methods(self):
        """(class descriptor, method index, access flags, code item offset or 0) of every method a class defines."""
        d = self.data
        for c in self.classes:
            if not c[6]:
                continue
            cls = self.type_name(c[0])
            o = c[6]
            sf, o = uleb(d, o)
            inf, o = uleb(d, o)
            dm, o = uleb(d, o)
            vm, o = uleb(d, o)
            for _ in range(sf + inf):
                _, o = uleb(d, o)
                _, o = uleb(d, o)
            idx = 0
            for k in range(dm + vm):
                if k == dm:
                    idx = 0
                diff, o = uleb(d, o)
                idx += diff
                flags, o = uleb(d, o)
                code, o = uleb(d, o)
                yield cls, idx, flags, code

    def code_units(self, code_off: int) -> array:
        (size,) = struct.unpack_from("<I", self.data, code_off + 12)
        return array("H", self.data[code_off + 16:code_off + 16 + 2 * size])

    def code_header(self, code_off: int) -> tuple[int, int, int, int, int, int]:
        """(registers, ins, outs, tries, debug_info_off, insns_size) of a code item."""
        return struct.unpack_from("<HHHHII", self.data, code_off)

    def code_item_end(self, off: int) -> int:
        d = self.data
        _, _, _, tries, _, size = struct.unpack_from("<HHHHII", d, off)
        o = off + 16 + 2 * size
        if tries:
            o += (2 * size) % 4  # padding to 4 bytes
            o += 8 * tries
            n, o = uleb(d, o)
            for _ in range(n):
                k, o = sleb(d, o)
                for _ in range(abs(k)):
                    _, o = uleb(d, o)
                    _, o = uleb(d, o)
                if k <= 0:
                    _, o = uleb(d, o)
        return o


# --- items of the data sections -------------------------------------------------------------------------------

def _item_end(dx: DexFile, kind: int, o: int) -> int:
    d = dx.data
    if kind == T_STRING_DATA:
        _, o = uleb(d, o)
        return d.index(0, o) + 1
    if kind == T_TYPE_LIST:
        return o + 4 + 2 * struct.unpack_from("<I", d, o)[0]
    if kind in (T_ANN_SET_REF, T_ANN_SET):
        return o + 4 + 4 * struct.unpack_from("<I", d, o)[0]
    if kind == T_CLASS_DATA:
        sf, o = uleb(d, o)
        inf, o = uleb(d, o)
        dm, o = uleb(d, o)
        vm, o = uleb(d, o)
        for _ in range(2 * (sf + inf) + 3 * (dm + vm)):
            _, o = uleb(d, o)
        return o
    if kind == T_CODE:
        return dx.code_item_end(o)
    if kind == T_DEBUG:
        return _debug_end(d, o)
    if kind == T_ANNOTATION:
        return _skip_annotation(d, o + 1)
    if kind == T_ENC_ARRAY:
        return _skip_array(d, o)
    if kind == T_ANN_DIR:
        _, nf, nm, np_ = struct.unpack_from("<4I", d, o)
        return o + 16 + 8 * (nf + nm + np_)
    raise DexRewriteError(f"unknown dex section type {kind:#x}")


def _debug_end(d, o: int) -> int:
    _, o = uleb(d, o)
    n, o = uleb(d, o)
    for _ in range(n):
        _, o = uleb(d, o)
    while True:
        op = d[o]
        o += 1
        if op == 0:
            return o
        if op == 1 or op in (5, 6, 9):
            _, o = uleb(d, o)
        elif op == 2:
            _, o = sleb(d, o)
        elif op == 3:
            for _ in range(3):
                _, o = uleb(d, o)
        elif op == 4:
            for _ in range(4):
                _, o = uleb(d, o)


def _skip_value(d, o: int) -> int:
    b = d[o]
    o += 1
    t, arg = b & 0x1F, b >> 5
    if t == 0x1C:
        return _skip_array(d, o)
    if t == 0x1D:
        return _skip_annotation(d, o)
    if t in (0x1E, 0x1F):
        return o
    return o + arg + 1


def _skip_array(d, o: int) -> int:
    n, o = uleb(d, o)
    for _ in range(n):
        o = _skip_value(d, o)
    return o


def _skip_annotation(d, o: int) -> int:
    _, o = uleb(d, o)
    n, o = uleb(d, o)
    for _ in range(n):
        _, o = uleb(d, o)
        o = _skip_value(d, o)
    return o


# --- the rewrite ----------------------------------------------------------------------------------------------

def _merge(old_keys: list, new_keys: list) -> tuple[array, dict]:
    """(remap old index -> new index, new key -> its index) of a sorted table with `new_keys` (sorted, not in it)
    added."""
    positions = [bisect.bisect_left(old_keys, k) for k in new_keys]
    remap = array("I", bytes(4 * len(old_keys)))
    added = {}
    j = 0
    for i in range(len(old_keys)):
        while j < len(positions) and positions[j] <= i:
            added[new_keys[j]] = i + j
            j += 1
        remap[i] = i + j
    while j < len(positions):
        added[new_keys[j]] = len(old_keys) + j
        j += 1
    return remap, added


class _Rewrite:
    def __init__(self, dx: DexFile, insertions: list[Insertion], replacements: list[Replacement]):
        self.dx = dx
        self.insertions: dict[int, list[Insertion]] = {}
        for ins in insertions:
            self.insertions.setdefault(ins.code_off, []).append(ins)
        self.replacements = {r.code_off: r for r in replacements}
        if len(self.replacements) != len(replacements):
            raise DexRewriteError("a code item is replaced twice")
        if any(RETURN_TYPE in ref for r in replacements for ref in r.code.refs):
            owner = {code: m for _c, m, _f, code in dx.class_methods() if code in self.replacements}
            for off, r in list(self.replacements.items()):
                if off not in owner:
                    raise DexRewriteError(f"code item @ {off:#x}: no method has it")
                ret = dx.method(owner[off]).rsplit(")", 1)[1]
                refs = tuple(ref.replace(RETURN_TYPE, ret) for ref in r.code.refs)
                self.replacements[off] = Replacement(r.code_off, r.length, r.sha256, r.registers, r.ins, r.outs,
                                                     Code(r.code.units, refs))
            replacements = list(self.replacements.values())
        if set(self.replacements) & set(self.insertions):
            raise DexRewriteError("a replaced code item also gets insertions")
        self._ids([c for ins in insertions for c in [ins.code]] + [r.code for r in replacements])

    # --- ids ---

    def _ids(self, codes: list[Code]) -> None:
        dx = self.dx
        strings, types, protos, fields, methods = set(), set(), set(), set(), set()

        def need_type(t: str) -> None:
            types.add(t)
            strings.add(t)

        def need_proto(p: str) -> None:
            protos.add(p)
            params, ret = split_proto(p)
            for t in [*params, ret]:
                need_type(t)
            strings.add(shorty(p))

        for code in codes:
            for ref in code.refs:
                kind, value = _parse_ref(ref)
                if kind == "string":
                    strings.add(value)
                elif kind == "type":
                    need_type(value)
                elif kind == "proto":
                    need_proto(value)
                else:
                    cls, name, sig = split_member(value)
                    need_type(cls)
                    strings.add(name)
                    if kind == "method":
                        need_proto(sig)
                        methods.add(value)
                    else:
                        need_type(sig)
                        fields.add(value)
        # strings
        old_skeys = [string_key(dx.string(i)) for i in range(dx.n_strings)]
        have = set(old_skeys)
        new_s = sorted({string_key(s) for s in strings} - have)
        self.rs, added = _merge(old_skeys, new_s)
        self.new_strings = sorted((added[k], k.decode("utf-16-be", "surrogatepass")) for k in new_s)
        sidx = {k: i for k, i in zip(old_skeys, self.rs)} | added
        self.string_index = lambda s: sidx[string_key(s)]
        self.n_strings = dx.n_strings + len(new_s)
        # types: sorted by string index
        rs = self.rs
        old_tkeys = [rs[s] for s in dx.type_ids]
        tidx = {dx.type_name(i): rs[s] for i, s in enumerate(dx.type_ids)}
        new_t = sorted({self.string_index(t) for t in types if t not in tidx})
        self.rt, added_t = _merge(old_tkeys, new_t)
        self.new_types = sorted((i, s) for s, i in added_t.items())
        by_string = {k: i for k, i in zip(old_tkeys, self.rt)} | added_t
        self.type_index = lambda t: by_string[self.string_index(t)]
        self.n_types = dx.n_types + len(new_t)
        # protos: by return type, then parameter list
        rt = self.rt
        old_pkeys = [(rt[ret], tuple(rt[t] for t in dx.type_list(params))) for _, ret, params in dx.protos]
        pkey_of = {}
        for p in protos:
            params, ret = split_proto(p)
            pkey_of[p] = (self.type_index(ret), tuple(self.type_index(t) for t in params))
        have_p = set(old_pkeys)
        new_p = sorted({k for k in pkey_of.values() if k not in have_p})
        self.rp, added_p = _merge(old_pkeys, new_p)
        pidx = {k: i for k, i in zip(old_pkeys, self.rp)} | added_p
        self.proto_index = lambda p: pidx[pkey_of[p]]
        self.new_protos = sorted((added_p[pkey_of[p]], p) for p in protos if pkey_of[p] in added_p)
        self.n_protos = dx.n_protos + len(new_p)
        # fields: by class, name, type
        rp = self.rp
        old_fkeys = [(rt[c], rs[n], rt[t]) for c, t, n in dx.fields]
        fkey_of = {}
        for f in fields:
            cls, name, typ = split_member(f)
            fkey_of[f] = (self.type_index(cls), self.string_index(name), self.type_index(typ))
        have_f = set(old_fkeys)
        new_f = sorted({k for k in fkey_of.values() if k not in have_f})
        self.rf, added_f = _merge(old_fkeys, new_f)
        fidx = {k: i for k, i in zip(old_fkeys, self.rf)} | added_f
        self.field_index = lambda f: fidx[fkey_of[f]]
        self.new_fields = sorted((i, k) for k, i in added_f.items())
        self.n_fields = dx.n_fields + len(new_f)
        # methods: by class, name, prototype
        old_mkeys = [(rt[c], rs[n], rp[p]) for c, p, n in dx.methods]
        mkey_of = {}
        for m in methods:
            cls, name, proto = split_member(m)
            mkey_of[m] = (self.type_index(cls), self.string_index(name), self.proto_index(proto))
        have_m = set(old_mkeys)
        new_m = sorted({k for k in mkey_of.values() if k not in have_m})
        self.rm, added_m = _merge(old_mkeys, new_m)
        midx = {k: i for k, i in zip(old_mkeys, self.rm)} | added_m
        self.method_index = lambda m: midx[mkey_of[m]]
        self.new_methods = sorted((i, k) for k, i in added_m.items())
        self.n_methods = dx.n_methods + len(new_m)
        for what, n in (("types", self.n_types), ("prototypes", self.n_protos), ("fields", self.n_fields),
                        ("methods", self.n_methods)):
            if n > 0x10000:
                raise DexRewriteError(f"the dex would have {n} {what}, more than a dex file can hold (65536)")
        self.identity = not (new_s or new_t or new_p or new_f or new_m)

    def ref_index(self, ref: str) -> tuple[str, int]:
        kind, value = _parse_ref(ref)
        f = {"string": self.string_index, "type": self.type_index, "proto": self.proto_index,
             "field": self.field_index, "method": self.method_index}[kind]
        return kind, f(value)

    def remap(self, kind: str, i: int) -> int:
        return {"string": self.rs, "type": self.rt, "field": self.rf, "method": self.rm, "proto": self.rp}[kind][i]

    # --- code ---

    def resolve(self, code: Code) -> list[int]:
        """`code`'s units with its references filled in (checking there is one per index operand)."""
        w = list(code.units)
        refs = list(code.refs)
        for i, op in walk(w):
            if op in _UNSUPPORTED:
                raise DexRewriteError(f"new code uses {_UNSUPPORTED[op]}")
            for kind, unit, bits in _INDEX.get(op, ()):
                if not refs:
                    raise DexRewriteError("new code has more index operands than references")
                rkind, idx = self.ref_index(refs.pop(0))
                if rkind != kind:
                    raise DexRewriteError(f"new code: a {kind} operand got a {rkind} reference")
                if bits == 16 and idx > 0xFFFF:
                    raise DexRewriteError(f"new code: {kind} index {idx} needs a 32-bit operand")
                w[i + unit] = idx & 0xFFFF
                if bits == 32:
                    w[i + unit + 1] = idx >> 16
        if refs:
            raise DexRewriteError("new code has more references than index operands")
        return w

    @staticmethod
    def _outs(w: list[int]) -> int:
        outs = 0
        for i, op in walk(w):
            if op in (0x24, 0xFC, *range(0x6E, 0x73)):
                outs = max(outs, w[i] >> 12)
            elif op in (0x25, 0xFD, *range(0x74, 0x79)):
                outs = max(outs, w[i] >> 8)
            elif op in (0xFA, 0xFB):
                outs = max(outs, w[i] >> 12 if op == 0xFA else w[i] >> 8)
        return outs

    def code_item(self, off: int) -> tuple[bytearray, int, dict | None]:
        """(new code item bytes with debug_info_off still the old one, the old debug_info_off, the address map of a
        re-laid method or None)."""
        dx = self.dx
        d = dx.data
        rep = self.replacements.get(off)
        if rep is not None:
            old = d[off:dx.code_item_end(off)]
            if len(old) != rep.length or hashlib.sha256(old).hexdigest() != rep.sha256:
                raise DexRewriteError(f"code item @ {off:#x}: not the code the replacement was made for")
            w = self.resolve(rep.code)
            out = bytearray(struct.pack("<HHHHII", rep.registers, rep.ins, max(rep.outs, self._outs(w)), 0, 0, len(w)))
            out += struct.pack(f"<{len(w)}H", *w)
            return out, 0, None
        regs, ins_size, outs, tries, debug, size = struct.unpack_from("<HHHHII", d, off)
        w = array("H", d[off + 16:off + 16 + 2 * size])
        inserts = self.insertions.get(off, ())
        widen = set()
        rs, rt, rf, rm, rp = self.rs, self.rt, self.rf, self.rm, self.rp
        identity = self.identity
        index_ops = INDEX_OPS
        for i, op in walk(w):
            if op in index_ops:
                if identity:
                    continue
                if op == 0x1A:
                    n = rs[w[i + 1]]
                    if n > 0xFFFF:
                        widen.add(i)
                    else:
                        w[i + 1] = n
                elif op == 0x1B:
                    n = rs[w[i + 1] | (w[i + 2] << 16)]
                    w[i + 1], w[i + 2] = n & 0xFFFF, n >> 16
                elif op <= 0x25:
                    w[i + 1] = rt[w[i + 1]]
                elif op <= 0x6D:
                    w[i + 1] = rf[w[i + 1]]
                elif op <= 0x78:
                    w[i + 1] = rm[w[i + 1]]
                elif op == 0xFF:
                    w[i + 1] = rp[w[i + 1]]
                else:  # invoke-polymorphic
                    w[i + 1] = rm[w[i + 1]]
                    w[i + 3] = rp[w[i + 3]]
            elif op in _UNSUPPORTED:
                raise DexRewriteError(f"code item @ {off:#x} uses {_UNSUPPORTED[op]}")
        # tries and handlers
        try_items, handlers = [], b""
        if tries:
            o = off + 16 + 2 * size + (2 * size) % 4
            try_items = [struct.unpack_from("<IHH", d, o + 8 * k) for k in range(tries)]
            h0 = o + 8 * tries
            handlers = d[h0:dx.code_item_end(off)]
        amap = None
        if inserts or widen:
            for ins in inserts:
                # the hash is of the original instruction (its index operands before renumbering)
                orig = d[off + 16 + 2 * ins.at:off + 16 + 2 * (ins.at + ins.length)]
                if ins.at + ins.length > size or hashlib.sha256(orig).hexdigest() != ins.sha256:
                    raise DexRewriteError(f"code item @ {off:#x}, instruction at {ins.at}: not the instruction the "
                                          "insertion was made for")
            new_w, amap = self.relayout(w, inserts, widen, off)
            outs = max(outs, *(self._outs(list(self.resolve(ins.code))) for ins in inserts)) if inserts else outs
            w = new_w
        out = bytearray(struct.pack("<HHHHII", regs, ins_size, outs, tries, debug, len(w)))
        out += w.tobytes() if isinstance(w, array) else struct.pack(f"<{len(w)}H", *w)
        if tries:
            if len(w) % 2:
                out += b"\0\0"
            new_handlers, hmap = self._handlers(handlers, amap)
            for start, count, hoff in try_items:
                if amap is not None:
                    s, e = amap[start], amap[start + count]
                    start, count = s, e - s
                out += struct.pack("<IHH", start, count, hmap[hoff])
            out += new_handlers
        return out, debug, amap

    def _handlers(self, raw: bytes, amap: dict | None) -> tuple[bytes, dict]:
        """The encoded_catch_handler_list `raw` with type indices renumbered (and addresses moved by `amap`), and
        old -> new offsets of its handlers."""
        rt = self.rt
        n, o = uleb(raw, 0)
        out = bytearray(uleb_bytes(n))
        hmap = {}
        for _ in range(n):
            hmap[o] = len(out)
            k, o = sleb(raw, o)
            out += sleb_bytes(k)
            for _ in range(abs(k)):
                t, o = uleb(raw, o)
                a, o = uleb(raw, o)
                out += uleb_bytes(rt[t]) + uleb_bytes(amap[a] if amap is not None else a)
            if k <= 0:
                a, o = uleb(raw, o)
                out += uleb_bytes(amap[a] if amap is not None else a)
        return bytes(out), hmap

    def relayout(self, w: array, inserts, widen: set, off: int) -> tuple[list[int], dict]:
        """The method's instructions with `inserts` placed and `widen` (const-string addresses) made jumbo; returns
        (units, old address -> new address)."""
        old = list(walk(w))
        bounds = {a for a, _ in old}
        before: dict[int, list[int]] = {}
        after: dict[int, list[int]] = {}
        for ins in inserts:
            if ins.at not in bounds:
                raise DexRewriteError(f"code item @ {off:#x}: {ins.at} is not an instruction address")
            (after if ins.after else before).setdefault(ins.at, []).extend(self.resolve(ins.code))
        # items: (old address, kind, data); kinds: "raw" units, "branch" (op, target), "payload", "pad"
        items = []
        branch_item: dict[int, int] = {}  # old address of a branch -> its item
        payload_owner = {}
        for a, op in old:
            if op in _SWITCH_OR_FILL:
                payload_owner[branch_target(w, a, op)] = a
        for n, (a, op) in enumerate(old):
            if a in before:
                items.append((a, "raw", before[a]))
            size = payload_size(w, a) if op == -1 else SIZES[op]
            if op == 0 and w[a] == 0 and n + 1 < len(old) and old[n + 1][1] == -1:
                items.append((a, "pad", None))  # alignment before a payload: placed again below as needed
            elif op == -1:
                items.append((a, "payload", list(w[a:a + size])))
            elif op in (GOTO, GOTO16, GOTO32) or op in _IF or op in _SWITCH_OR_FILL:
                branch_item[a] = len(items)
                items.append((a, "branch", (op, branch_target(w, a, op), list(w[a:a + size]))))
            elif a in widen:
                n_ = self.rs[w[a + 1]]
                items.append((a, "raw", [0x1B | (w[a] & 0xFF00), n_ & 0xFFFF, n_ >> 16]))
            else:
                items.append((a, "raw", list(w[a:a + size])))
            if a in after:
                items.append((a, "after", after[a]))
        # sizes: gotos start at their size and widen until every offset fits
        goto_size = {k: SIZES[it[2][0]] for k, it in enumerate(items) if it[1] == "branch" and it[2][0] in (GOTO, GOTO16, GOTO32)}
        while True:
            pos, group, at = {}, {}, 0
            for k, (a, kind, data) in enumerate(items):
                if kind == "payload" and at % 2:
                    at += 1  # a nop: payloads start at an even address
                if a not in group:
                    group[a] = at
                if kind == "pad":
                    continue
                pos[k] = at
                if kind == "branch":
                    at += goto_size.get(k, SIZES[data[0]])
                else:
                    at += len(data)
            group[len(w)] = at
            changed = False
            for k, size in goto_size.items():
                a, _, (op, target, _) = items[k]
                o = group[target] - pos[k]
                need = 1 if -128 <= o <= 127 and o != 0 else 2 if -32768 <= o <= 32767 and o != 0 else 3
                if need > size:
                    goto_size[k] = need
                    changed = True
            if not changed:
                break
        out: list[int] = []
        for k, (a, kind, data) in enumerate(items):
            if kind == "pad":
                continue
            if kind == "payload" and len(out) % 2:
                out.append(0)  # nop: payloads start at an even address
            if kind != "branch" and kind != "payload":
                out += data
                continue
            if kind == "payload":
                ident = data[0]
                if ident == 0x0300:
                    out += data
                    continue
                owner = payload_owner.get(a)
                if owner is None:
                    raise DexRewriteError(f"code item @ {off:#x}: switch payload at {a} has no switch")
                sw_old, sw_new = owner, pos[branch_item[owner]]
                n = data[1]
                if ident == 0x0100:
                    t0 = 4
                else:
                    t0 = 2 + 2 * n
                new = list(data)
                for e in range(n):
                    rel = _s32(data[t0 + 2 * e] | (data[t0 + 2 * e + 1] << 16))
                    nrel = group[sw_old + rel] - sw_new
                    new[t0 + 2 * e], new[t0 + 2 * e + 1] = nrel & 0xFFFF, (nrel >> 16) & 0xFFFF
                out += new
                continue
            op, target, units = data
            o = group[target] - pos[k]
            if k in goto_size:
                size = goto_size[k]
                if size == 1:
                    out.append(GOTO | ((o & 0xFF) << 8))
                elif size == 2:
                    out += [GOTO16, o & 0xFFFF]
                else:
                    out += [GOTO32, o & 0xFFFF, (o >> 16) & 0xFFFF]
            elif op in _IF:
                if not -32768 <= o <= 32767:
                    raise DexRewriteError(f"code item @ {off:#x}: a conditional branch no longer reaches its target")
                out += [units[0], o & 0xFFFF]
            else:  # 31t: its payload
                out += [units[0], o & 0xFFFF, (o >> 16) & 0xFFFF]
        return out, group

    # --- debug info ---

    def debug_item(self, off: int, amap: dict | None) -> bytes:
        d = self.dx.data
        rs, rt = self.rs, self.rt

        def p1s(v: int) -> int:  # uleb128p1 string index
            return 0 if v == 0 else rs[v - 1] + 1

        def p1t(v: int) -> int:
            return 0 if v == 0 else rt[v - 1] + 1

        o = off
        line, o = uleb(d, o)
        n, o = uleb(d, o)
        out = bytearray(uleb_bytes(line) + uleb_bytes(n))
        for _ in range(n):
            v, o = uleb(d, o)
            out += uleb_bytes(p1s(v))
        addr = new_addr = 0

        def moved(a: int) -> int:
            if amap is None:
                return a
            if a in amap:
                return amap[a]
            base = max(k for k in amap if k <= a)  # inside an instruction: keep the distance
            return amap[base] + (a - base)

        def advance_to(a: int) -> None:
            nonlocal new_addr
            na = moved(a)
            if na > new_addr:
                out.append(1)
                out.extend(uleb_bytes(na - new_addr))
                new_addr = na

        while True:
            op = d[o]
            o += 1
            if op == 0:
                out.append(0)
                return bytes(out)
            if op == 1:
                v, o = uleb(d, o)
                if amap is None:
                    out.append(1)
                    out += uleb_bytes(v)
                addr += v
                continue
            if op == 2:
                v, o = sleb(d, o)
                out.append(2)
                out += sleb_bytes(v)
                continue
            if amap is not None and op >= 0x0A:
                adj = op - 0x0A
                line_adj, addr_adj = adj % 15 - 4, adj // 15
                addr += addr_adj
                na = moved(addr)
                delta = na - new_addr
                if delta > (255 - 0x0A - (line_adj + 4)) // 15:
                    out.append(1)
                    out += uleb_bytes(delta)
                    delta = 0
                out.append((line_adj + 4) + 15 * delta + 0x0A)
                new_addr = na
                continue
            if op >= 0x0A:
                out.append(op)
                continue
            if amap is not None:
                advance_to(addr)
            out.append(op)
            if op == 3:
                r, o = uleb(d, o)
                nm, o = uleb(d, o)
                ty, o = uleb(d, o)
                out += uleb_bytes(r) + uleb_bytes(p1s(nm)) + uleb_bytes(p1t(ty))
            elif op == 4:
                r, o = uleb(d, o)
                nm, o = uleb(d, o)
                ty, o = uleb(d, o)
                sg, o = uleb(d, o)
                out += uleb_bytes(r) + uleb_bytes(p1s(nm)) + uleb_bytes(p1t(ty)) + uleb_bytes(p1s(sg))
            elif op in (5, 6):
                r, o = uleb(d, o)
                out += uleb_bytes(r)
            elif op == 9:
                nm, o = uleb(d, o)
                out += uleb_bytes(p1s(nm))

    # --- encoded values ---

    def _value(self, d, o: int, out: bytearray) -> int:
        b = d[o]
        o += 1
        t, arg = b & 0x1F, b >> 5
        if t == 0x1C:
            out.append(b)
            return self._array(d, o, out)
        if t == 0x1D:
            out.append(b)
            return self._annotation(d, o, out)
        if t in (0x1E, 0x1F):
            out.append(b)
            return o
        size = arg + 1
        kind = {0x15: "proto", 0x17: "string", 0x18: "type", 0x19: "field", 0x1A: "method", 0x1B: "field"}.get(t)
        if kind is None:
            out.append(b)
            out += d[o:o + size]
            return o + size
        if t == 0x16:
            raise DexRewriteError("method handle values are not supported")
        v = self.remap(kind, int.from_bytes(d[o:o + size], "little"))
        n = max(size, (v.bit_length() + 7) // 8 or 1)
        out.append(((n - 1) << 5) | t)
        out += v.to_bytes(n, "little")
        return o + size

    def _array(self, d, o: int, out: bytearray) -> int:
        n, o = uleb(d, o)
        out += uleb_bytes(n)
        for _ in range(n):
            o = self._value(d, o, out)
        return o

    def _annotation(self, d, o: int, out: bytearray) -> int:
        t, o = uleb(d, o)
        n, o = uleb(d, o)
        out += uleb_bytes(self.rt[t]) + uleb_bytes(n)
        for _ in range(n):
            name, o = uleb(d, o)
            out += uleb_bytes(self.rs[name])
            o = self._value(d, o, out)
        return o

    # --- the file ---

    def write(self) -> bytes:
        dx = self.dx
        d = dx.data
        # every data item, per section, in file order: (old offset, kind)
        sections = []
        for kind, count, off in dx.sections:
            if kind in ID_SIZES or kind in (T_HEADER, T_MAP):
                sections.append((kind, count, off, None))
                continue
            items, o = [], off
            for _ in range(count):
                if kind in ALIGN4:
                    o += -o % 4
                items.append(o)
                o = _item_end(dx, kind, o)
            sections.append((kind, count, off, items))
        # new bytes of every data item; fixups: (position in the item, old offset it points at) for u32 offsets
        new: dict[int, bytes] = {}
        fixups: dict[int, list[tuple[int, int]]] = {}
        debug_maps: dict[int, list[tuple[int, dict | None]]] = {}  # debug item -> (code item, address map)
        rt, rf, rm = self.rt, self.rf, self.rm
        appended: dict[int, list[bytes]] = {T_STRING_DATA: [string_data_item(s) for _, s in self.new_strings]}
        for kind, _, _, items in sections:
            if items is None:
                continue
            if kind == T_CODE:
                for o in items:
                    item, dbg, amap = self.code_item(o)
                    new[o] = item
                    if dbg:
                        debug_maps.setdefault(dbg, []).append((o, amap))
                        fixups[o] = [(8, dbg)]
            elif kind == T_STRING_DATA:
                for o in items:
                    new[o] = d[o:_item_end(dx, kind, o)]
            elif kind == T_TYPE_LIST:
                for o in items:
                    lst = dx.type_list(o)
                    new[o] = struct.pack(f"<I{len(lst)}H", len(lst), *(rt[t] for t in lst))
            elif kind in (T_ANN_SET_REF, T_ANN_SET):
                for o in items:
                    (n,) = struct.unpack_from("<I", d, o)
                    new[o] = d[o:o + 4 + 4 * n]
                    fixups[o] = [(4 + 4 * k, struct.unpack_from("<I", d, o + 4 + 4 * k)[0]) for k in range(n)]
            elif kind == T_ANNOTATION:
                for o in items:
                    out = bytearray([d[o]])
                    self._annotation(d, o + 1, out)
                    new[o] = bytes(out)
            elif kind == T_ENC_ARRAY:
                for o in items:
                    out = bytearray()
                    self._array(d, o, out)
                    new[o] = bytes(out)
            elif kind == T_ANN_DIR:
                for o in items:
                    cls_ann, nf, nm, np_ = struct.unpack_from("<4I", d, o)
                    out = bytearray(d[o:o + 16 + 8 * (nf + nm + np_)])
                    fx = [(0, cls_ann)] if cls_ann else []
                    for k in range(nf + nm + np_):
                        idx, ann = struct.unpack_from("<II", d, o + 16 + 8 * k)
                        struct.pack_into("<I", out, 16 + 8 * k, rf[idx] if k < nf else rm[idx])
                        fx.append((20 + 8 * k, ann))
                    new[o] = bytes(out)
                    fixups[o] = fx
            elif kind in (T_DEBUG, T_CLASS_DATA):
                pass  # below: debug items need the code items' address maps, class data the code layout
            else:
                raise DexRewriteError(f"unknown dex section type {kind:#x}")
        debug_appended: list[tuple[int, bytes]] = []  # (code item, new debug item) for shared moved debug items
        for kind, _, _, items in sections:
            if kind != T_DEBUG:
                continue
            for o in items:
                users = debug_maps.get(o, [])
                moved = [(c, m) for c, m in users if m is not None]
                if not moved:
                    new[o] = self.debug_item(o, None)
                elif len(users) == 1:
                    new[o] = self.debug_item(o, moved[0][1])
                else:  # shared by several methods: a re-laid method gets its own copy
                    new[o] = self.debug_item(o, None)
                    for c, m in moved:
                        debug_appended.append((c, self.debug_item(o, m)))
        appended[T_DEBUG] = [b for _, b in debug_appended]
        # layout (class data sizes depend on the code items' new offsets: repeat until stable)
        code_set = self._code_items(sections)
        code_new_off: dict[int, int] = {}
        class_data: dict[int, bytes] = {}
        for _ in range(8):
            for kind, _, _, items in sections:
                if kind == T_CLASS_DATA:
                    for o in items:
                        class_data[o] = self._class_data(o, code_new_off)
            offsets, layout, at = {}, [], 0
            app_offsets: dict[int, list[int]] = {}
            for kind, count, off, items in sections:
                if kind in ALIGN4:
                    at += -at % 4
                start = at
                if kind == T_HEADER:
                    at += 0x70
                elif kind in ID_SIZES:
                    at += ID_SIZES[kind] * {T_STRING_ID: self.n_strings, T_TYPE_ID: self.n_types,
                                            T_PROTO_ID: self.n_protos, T_FIELD_ID: self.n_fields,
                                            T_METHOD_ID: self.n_methods, T_CLASS_DEF: dx.n_classes}[kind]
                elif kind == T_MAP:
                    at += 4 + 12 * len(sections)
                else:
                    for o in items:
                        if kind in ALIGN4:
                            at += -at % 4
                        offsets[o] = at
                        at += len(class_data[o] if kind == T_CLASS_DATA else new[o])
                    for b in appended.get(kind, []) + ([] if kind != T_TYPE_LIST else self._new_type_lists()):
                        if kind in ALIGN4:
                            at += -at % 4
                        app_offsets.setdefault(kind, []).append(at)
                        at += len(b)
                layout.append((kind, start))
            new_code_offs = {o: offsets[o] for o in code_set}
            if new_code_offs == code_new_off:
                break
            code_new_off = new_code_offs
        else:
            raise DexRewriteError("the layout does not settle")
        file_size = at
        out = bytearray(file_size)

        def fix(item: bytes, fx) -> bytes:
            b = bytearray(item)
            for pos, target in fx:
                struct.pack_into("<I", b, pos, offsets[target] if target else 0)
            return bytes(b)

        # data items
        moved_debug = {c: k for k, (c, _) in enumerate(debug_appended)}
        for kind, count, off, items in sections:
            if items is None:
                continue
            for o in items:
                if kind == T_CLASS_DATA:
                    b = class_data[o]
                else:
                    b = new[o]
                    if o in fixups:
                        b = fix(b, fixups[o])
                    if o in code_set and o in moved_debug:
                        b = bytearray(b)
                        struct.pack_into("<I", b, 8, app_offsets[T_DEBUG][moved_debug[o]])
                        b = bytes(b)
                out[offsets[o]:offsets[o] + len(b)] = b
            extra = appended.get(kind, []) + (self._new_type_lists() if kind == T_TYPE_LIST else [])
            for b, at_ in zip(extra, app_offsets.get(kind, [])):
                out[at_:at_ + len(b)] = b
        starts = dict(layout)
        # ids
        str_off = [0] * self.n_strings
        for i, o in enumerate(dx.string_offs):
            str_off[self.rs[i]] = offsets[o]
        for (i, _), o in zip(self.new_strings, app_offsets.get(T_STRING_DATA, [])):
            str_off[i] = o
        struct.pack_into(f"<{self.n_strings}I", out, starts.get(T_STRING_ID, 0), *str_off)
        types = [0] * self.n_types
        for i, s in enumerate(dx.type_ids):
            types[self.rt[i]] = self.rs[s]
        for i, s in self.new_types:
            types[i] = s
        if self.n_types:
            struct.pack_into(f"<{self.n_types}I", out, starts[T_TYPE_ID], *types)
        tl_new = dict(zip(self.new_type_list_keys, app_offsets.get(T_TYPE_LIST, [])))
        tl_have = self._type_list_offsets(offsets)
        protos = [None] * self.n_protos
        for i, (sh, ret, params) in enumerate(dx.protos):
            protos[self.rp[i]] = (self.rs[sh], self.rt[ret], offsets[params] if params else 0)
        for i, p in self.new_protos:
            params, ret = split_proto(p)
            key = tuple(self.type_index(t) for t in params)
            protos[i] = (self.string_index(shorty(p)), self.type_index(ret),
                         0 if not key else tl_have.get(key) or tl_new[key])
        for i, p in enumerate(protos):
            struct.pack_into("<III", out, starts.get(T_PROTO_ID, 0) + 12 * i, *p)
        fields = [None] * self.n_fields
        for i, (c, t, n) in enumerate(dx.fields):
            fields[self.rf[i]] = (self.rt[c], self.rt[t], self.rs[n])
        for i, (c, n, t) in self.new_fields:
            fields[i] = (c, t, n)
        for i, f in enumerate(fields):
            struct.pack_into("<HHI", out, starts[T_FIELD_ID] + 8 * i, *f)
        methods = [None] * self.n_methods
        for i, (c, p, n) in enumerate(dx.methods):
            methods[self.rm[i]] = (self.rt[c], self.rp[p], self.rs[n])
        for i, (c, n, p) in self.new_methods:
            methods[i] = (c, p, n)
        for i, m in enumerate(methods):
            struct.pack_into("<HHI", out, starts[T_METHOD_ID] + 8 * i, *m)
        for i, c in enumerate(dx.classes):
            cls, acc, sup, ifaces, src, ann, cdata, static = c
            struct.pack_into("<8I", out, starts[T_CLASS_DEF] + 32 * i, self.rt[cls], acc,
                             NO_INDEX if sup == NO_INDEX else self.rt[sup], offsets[ifaces] if ifaces else 0,
                             NO_INDEX if src == NO_INDEX else self.rs[src], offsets[ann] if ann else 0,
                             offsets[cdata] if cdata else 0, offsets[static] if static else 0)
        # map and header
        counts = {T_STRING_ID: self.n_strings, T_TYPE_ID: self.n_types, T_PROTO_ID: self.n_protos,
                  T_FIELD_ID: self.n_fields, T_METHOD_ID: self.n_methods, T_CLASS_DEF: dx.n_classes}
        map_at = starts[T_MAP]
        struct.pack_into("<I", out, map_at, len(sections))
        for k, (kind, count, off, items) in enumerate(sections):
            if kind in counts:
                count = counts[kind]
            elif items is not None:
                count = len(items) + len(app_offsets.get(kind, []))
            struct.pack_into("<HHII", out, map_at + 4 + 12 * k, kind, 0, count, starts[kind])
        out[0:0x70] = d[0:0x70]
        struct.pack_into("<I", out, 0x20, file_size)
        struct.pack_into("<I", out, 0x34, map_at)
        for hdr, kind in ((0x38, T_STRING_ID), (0x40, T_TYPE_ID), (0x48, T_PROTO_ID), (0x50, T_FIELD_ID),
                          (0x58, T_METHOD_ID), (0x60, T_CLASS_DEF)):
            n = counts[kind]
            struct.pack_into("<II", out, hdr, n, starts.get(kind, 0) if n else 0)
        data_off = min(s for k, s in layout if k not in ID_SIZES and k != T_HEADER)
        struct.pack_into("<II", out, 0x68, file_size - data_off, data_off)
        return bytes(out)

    @staticmethod
    def _code_items(sections) -> set[int]:
        return {o for kind, _, _, items in sections if kind == T_CODE for o in items}

    def _class_data(self, o: int, code_new_off: dict[int, int]) -> bytes:
        d = self.dx.data
        sf, o = uleb(d, o)
        inf, o = uleb(d, o)
        dm, o = uleb(d, o)
        vm, o = uleb(d, o)
        out = bytearray(uleb_bytes(sf) + uleb_bytes(inf) + uleb_bytes(dm) + uleb_bytes(vm))
        for group, remap, is_method in ((sf, self.rf, False), (inf, self.rf, False), (dm, self.rm, True),
                                        (vm, self.rm, True)):
            idx = prev = 0
            for k in range(group):
                diff, o = uleb(d, o)
                idx += diff
                new_idx = remap[idx]
                out += uleb_bytes(new_idx - prev if k else new_idx)
                prev = new_idx
                flags, o = uleb(d, o)
                out += uleb_bytes(flags)
                if is_method:
                    code, o = uleb(d, o)
                    out += uleb_bytes(code_new_off.get(code, code) if code else 0)
        return bytes(out)

    @functools.cached_property
    def new_type_list_keys(self) -> list[tuple[int, ...]]:
        """The parameter lists of new prototypes that no type_list of the dex has yet."""
        have = {tuple(self.rt[t] for t in self.dx.type_list(o)) for o in self._all_type_lists()}
        keys = []
        for _, p in self.new_protos:
            key = tuple(self.type_index(t) for t in split_proto(p)[0])
            if key and key not in have and key not in keys:
                keys.append(key)
        if keys and not any(kind == T_TYPE_LIST for kind, _, _ in self.dx.sections):
            raise DexRewriteError("new parameter lists in a dex without a type_list section are not supported")
        return keys

    def _new_type_lists(self) -> list[bytes]:
        return [struct.pack(f"<I{len(k)}H", len(k), *k) for k in self.new_type_list_keys]

    def _all_type_lists(self) -> list[int]:
        for kind, count, off in self.dx.sections:
            if kind == T_TYPE_LIST:
                items, o = [], off
                for _ in range(count):
                    o += -o % 4
                    items.append(o)
                    o = _item_end(self.dx, kind, o)
                return items
        return []

    def _type_list_offsets(self, offsets) -> dict[tuple[int, ...], int]:
        out = {}
        for o in self._all_type_lists():
            out.setdefault(tuple(self.rt[t] for t in self.dx.type_list(o)), offsets[o])
        return out


def rewrite(data: bytes, insertions: list[Insertion] = (), replacements: list[Replacement] = ()) -> bytes:
    """`data` (a dex file) with `insertions` and `replacements` applied; the header's checksum and signature are not
    recomputed (dexpatch.Dex.finish)."""
    return _Rewrite(DexFile(data), list(insertions), list(replacements)).write()
