"""What a dex file's code means, independent of its layout (for the dexrewrite tests): every method's instructions
with their references by name and their branch targets, try ranges, handlers and line positions as instruction
numbers. Instructions that call `skip_class` (inserted checks) are left out; whatever pointed at one points at the
instruction after it."""

from __future__ import annotations

import struct

from arcane_patcher.dexrewrite import _INDEX, SIZES, DexFile, branch_target, sleb, uleb, walk

_BRANCH = {0x26, 0x28, 0x29, 0x2A, 0x2B, 0x2C, *range(0x32, 0x3E)}


def _ref(dx: DexFile, kind: str, i: int) -> str:
    return {"string": dx.string, "type": dx.type_name, "field": dx.field, "method": dx.method,
            "proto": dx.proto}[kind](i)


def method_semantics(dx: DexFile, code_off: int, skip_class: str | None) -> tuple:
    regs, ins, _outs, tries, debug, size = dx.code_header(code_off)
    w = dx.code_units(code_off)
    insns = list(walk(w))
    keep = []
    for n, (a, op) in enumerate(insns):
        if skip_class and op in (0x71, 0x77) and dx.method(w[a + 1]).startswith(skip_class + "->"):
            continue
        if op == 0 and w[a] == 0 and n + 1 < len(insns) and insns[n + 1][1] == -1:
            continue  # a payload's alignment
        keep.append((a, op))
    ordinal: dict[int, int] = {}
    k = 0
    for a, op in insns:  # a skipped instruction takes the number of the next kept one
        ordinal[a] = k
        if k < len(keep) and keep[k][0] == a:
            k += 1
    ordinal[len(w)] = len(keep)
    payload_of = {branch_target(w, a, op): a for a, op in keep if op in (0x26, 0x2B, 0x2C)}
    out = []
    for a, op in keep:
        if op == -1:
            ident = w[a]
            if ident == 0x0300:
                out.append(("array", tuple(w[a:a + 4 + (w[a + 1] * (w[a + 2] | w[a + 3] << 16) + 1) // 2])))
                continue
            n = w[a + 1]
            sw = payload_of.get(a)
            if sw is None:  # no switch uses it
                out.append(("unused payload", tuple(w[a:a + 2])))
                continue
            t0 = 4 if ident == 0x0100 else 2 + 2 * n
            keys = tuple(w[a + 2:a + 4]) if ident == 0x0100 else tuple(w[a + 2:a + 2 + 2 * n])
            targets = []
            for e in range(n):
                rel = w[a + t0 + 2 * e] | (w[a + t0 + 2 * e + 1] << 16)
                rel -= 1 << 32 if rel & 0x80000000 else 0
                targets.append(ordinal[sw + rel])
            out.append(("switch", ident, keys, tuple(targets)))
            continue
        units = list(w[a:a + SIZES[op]])
        refs = []
        for kind, unit, bits in _INDEX.get(op, ()):
            idx = units[unit] | ((units[unit + 1] << 16) if bits == 32 else 0)
            refs.append(_ref(dx, kind, idx))
            units[unit] = 0
            if bits == 32:
                units[unit + 1] = 0
        if op in (0x1A, 0x1B):  # const-string and its jumbo form mean the same
            units = [units[0] & 0xFF00]
        if op in _BRANCH:
            target = ordinal[branch_target(w, a, op)]
            if op in (0x28, 0x29, 0x2A):
                out.append(("goto", target))
            else:
                out.append((units[0], target))
            continue
        out.append((tuple(units), tuple(refs)))
    tries_out = []
    if tries:
        o = code_off + 16 + 2 * size + (2 * size) % 4
        h0 = o + 8 * tries
        for t in range(tries):
            start, count, hoff = struct.unpack_from("<IHH", dx.data, o + 8 * t)
            p = h0 + hoff
            n, p = sleb(dx.data, p)
            hs = []
            for _ in range(abs(n)):
                ty, p = uleb(dx.data, p)
                addr, p = uleb(dx.data, p)
                hs.append((dx.type_name(ty), ordinal[addr]))
            if n <= 0:
                addr, p = uleb(dx.data, p)
                hs.append(("*", ordinal[addr]))
            tries_out.append((ordinal[start], ordinal[start + count], tuple(hs)))
    return regs, ins, tuple(out), tuple(tries_out), positions(dx, debug, ordinal) if debug else ()


def positions(dx: DexFile, off: int, ordinal: dict[int, int]) -> tuple:
    """(instruction number, line) of the debug info's position entries, and its other entries by number."""
    d = dx.data
    line, o = uleb(d, off)
    n, o = uleb(d, o)
    for _ in range(n):
        _, o = uleb(d, o)
    addr, out = 0, []

    def at(a: int) -> int:
        return ordinal.get(a, ordinal[max(k for k in ordinal if k <= a)])

    while True:
        op = d[o]
        o += 1
        if op == 0:
            return tuple(out)
        if op == 1:
            v, o = uleb(d, o)
            addr += v
        elif op == 2:
            v, o = sleb(d, o)
            line += v
        elif op >= 0x0A:
            adj = op - 0x0A
            line += adj % 15 - 4
            addr += adj // 15
            out.append(("pos", at(addr), line))
        else:
            args = []
            for _ in range({3: 3, 4: 4, 5: 1, 6: 1, 9: 1}.get(op, 0)):
                v, o = uleb(d, o)
                args.append(v)
            if op in (3, 4):  # register, name, type (, signature): by name
                args = [args[0]] + [dx.string(v - 1) if v else None for v in args[1:2]] + [
                    dx.type_name(v - 1) if v else None for v in args[2:3]] + [
                    dx.string(v - 1) if v else None for v in args[3:4]]
            elif op == 9:
                args = [dx.string(args[0] - 1) if args[0] else None]
            out.append((op, at(addr), tuple(args)))


def dex_semantics(data: bytes, skip_class: str | None = None) -> dict[str, tuple]:
    """{method reference: method_semantics} of every method with code."""
    dx = DexFile(data)
    return {dx.method(m): method_semantics(dx, code, skip_class) for _cls, m, _f, code in dx.class_methods() if code}
