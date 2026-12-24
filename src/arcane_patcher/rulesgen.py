# SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
# Copyright (C) the arcane-patcher contributors
# What this module writes into a client build is covered by the additional permission (GPL section 7) in
# LICENSES/AdditionRef-arcane-client-linking.txt; it grants no rights to the game client itself.
"""The patch definitions, for maintainers: they are written as data into patchdata/rules/<build-id>.json, which the
release packs into the patch file (release.py). The patcher program only applies that data (patch.py, dexrewrite.py); it
needs none of this module.

    python -m arcane_patcher.rulesgen --apk YOUR-v29.apk     # writes patchdata/rules/<build-id>.json

The game library patches below are instruction sequences at fixed file offsets of one client build; the bytes they
replace are read from the APK when the rules are written and kept there only as their length and sha256. The consent
dialog patch is computed from the APK's dex (dexpatch.py) and written as the byte edits it makes. The third-party
connection rules are code edits of the dex files (dexrewrite.py applies them): a NetGuard check inserted at every
network call, the publisher SDK's request methods replaced by their answers; each dex file and each site is kept
only as its length and sha256. A test checks that applying the written rules gives exactly the bytes these
definitions give.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path

from arcane_patcher.dexrewrite import RETURN_TYPE
from arcane_patcher.patch import GAME_LIB, PatchError, elf_build_id

ROOT = Path(__file__).resolve().parents[2]
RULES_DIR = ROOT / "patchdata" / "rules"
SCREENS = ROOT / "patchdata" / "screens.json"  # the changed screens' recipes (tools/build_screens.py)
RULES_FORMAT = 3
RULES_LICENSE = "GPL-3.0-only WITH AdditionRef-arcane-client-linking"  # LICENSES/

# --- game library patches (v29 build 1587910 arm64): local multiplayer battles, guest login, ad rewards ---------

V29_LIB_BUILD_ID = bytes.fromhex("7dfd46f8a9cae37af48aebbf281180a7a82a5ecf")


class A64:
    """Encoder for the few AArch64 instruction forms the patches use."""

    @staticmethod
    def r(reg: str) -> int:
        return 31 if reg in ("xzr", "wzr", "sp") else int(reg[1:])

    @classmethod
    def adrp(cls, rd: str, pc: int, target: int) -> int:
        d = ((target & ~0xFFF) - (pc & ~0xFFF)) >> 12
        return 0x90000000 | ((d & 3) << 29) | (((d >> 2) & 0x7FFFF) << 5) | cls.r(rd)

    @classmethod
    def ldr(cls, rt: str, rn: str, off: int) -> int:  # unsigned offset; 64-bit for x, 32-bit for w
        if rt[0] == "x":
            return 0xF9400000 | ((off // 8) << 10) | (cls.r(rn) << 5) | cls.r(rt)
        return 0xB9400000 | ((off // 4) << 10) | (cls.r(rn) << 5) | cls.r(rt)

    @classmethod
    def ldrb(cls, rt: str, rn: str, off: int) -> int:
        return 0x39400000 | (off << 10) | (cls.r(rn) << 5) | cls.r(rt)

    @classmethod
    def mov(cls, rd: str, rm: str) -> int:
        return (0xAA0003E0 if rd[0] == "x" else 0x2A0003E0) | (cls.r(rm) << 16) | cls.r(rd)

    @classmethod
    def movz(cls, rd: str, imm: int) -> int:
        return (0xD2800000 if rd[0] == "x" else 0x52800000) | (imm << 5) | cls.r(rd)

    @classmethod
    def cmp(cls, rn: str, rm: str) -> int:  # 32-bit
        return 0x6B00001F | (cls.r(rm) << 16) | (cls.r(rn) << 5)

    @staticmethod
    def b(pc: int, target: int) -> int:
        return 0x14000000 | (((target - pc) >> 2) & 0x3FFFFFF)

    @staticmethod
    def bl(pc: int, target: int) -> int:
        return 0x94000000 | (((target - pc) >> 2) & 0x3FFFFFF)

    @staticmethod
    def b_eq(pc: int, target: int) -> int:
        return 0x54000000 | ((((target - pc) >> 2) & 0x7FFFF) << 5)

    COND = {"eq": 0, "ne": 1, "ge": 10, "lt": 11, "gt": 12, "le": 13}

    @classmethod
    def b_cond(cls, cond: str, pc: int, target: int) -> int:
        return 0x54000000 | ((((target - pc) >> 2) & 0x7FFFF) << 5) | cls.COND[cond]

    @classmethod
    def tbz(cls, rt: str, bit: int, pc: int, target: int) -> int:  # bit < 32
        return 0x36000000 | (bit << 19) | ((((target - pc) >> 2) & 0x3FFF) << 5) | cls.r(rt)

    @classmethod
    def csel(cls, rd: str, rn: str, rm: str, cond: str) -> int:  # 32-bit: rd = cond ? rn : rm
        return 0x1A800000 | (cls.r(rm) << 16) | (cls.COND[cond] << 12) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def add_w(cls, rd: str, rn: str, imm: int) -> int:  # 32-bit, unshifted imm12
        return 0x11000000 | (imm << 10) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def sub_w(cls, rd: str, rn: str, imm: int) -> int:  # 32-bit, unshifted imm12
        return 0x51000000 | (imm << 10) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def add_wreg(cls, rd: str, rn: str, rm: str) -> int:  # 32-bit, register
        return 0x0B000000 | (cls.r(rm) << 16) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def cmp_imm(cls, rn: str, imm: int) -> int:  # 32-bit
        return 0x7100001F | (imm << 10) | (cls.r(rn) << 5)

    @classmethod
    def cbnz(cls, rt: str, pc: int, target: int) -> int:
        return (0xB5000000 if rt[0] == "x" else 0x35000000) | ((((target - pc) >> 2) & 0x7FFFF) << 5) | cls.r(rt)

    @classmethod
    def cbz(cls, rt: str, pc: int, target: int) -> int:
        return (0xB4000000 if rt[0] == "x" else 0x34000000) | ((((target - pc) >> 2) & 0x7FFFF) << 5) | cls.r(rt)

    @classmethod
    def ldr_reg(cls, rt: str, rn: str, rm: str) -> int:  # ldr xt, [xn, xm]
        return 0xF8606800 | (cls.r(rm) << 16) | (cls.r(rn) << 5) | cls.r(rt)

    @classmethod
    def add(cls, rd: str, rn: str, imm: int) -> int:  # 64-bit, unshifted imm12
        return 0x91000000 | (imm << 10) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def str_w(cls, rt: str, rn: str, off: int) -> int:
        return 0xB9000000 | ((off // 4) << 10) | (cls.r(rn) << 5) | cls.r(rt)

    @classmethod
    def eor1(cls, rd: str, rn: str) -> int:  # eor wd, wn, #1
        return 0x52000000 | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def stp_pre(cls, rt: str, rt2: str, off: int) -> int:  # stp xt, xt2, [sp, #off]!
        return 0xA9800000 | (((off // 8) & 0x7F) << 15) | (cls.r(rt2) << 10) | (31 << 5) | cls.r(rt)

    @classmethod
    def stp(cls, rt: str, rt2: str, off: int) -> int:  # stp xt, xt2, [sp, #off]
        return 0xA9000000 | (((off // 8) & 0x7F) << 15) | (cls.r(rt2) << 10) | (31 << 5) | cls.r(rt)

    @classmethod
    def ldp_post(cls, rt: str, rt2: str, off: int) -> int:  # ldp xt, xt2, [sp], #off
        return 0xA8C00000 | (((off // 8) & 0x7F) << 15) | (cls.r(rt2) << 10) | (31 << 5) | cls.r(rt)

    @classmethod
    def ldp(cls, rt: str, rt2: str, off: int) -> int:  # ldp xt, xt2, [sp, #off]
        return 0xA9400000 | (((off // 8) & 0x7F) << 15) | (cls.r(rt2) << 10) | (31 << 5) | cls.r(rt)

    @classmethod
    def br(cls, rn: str) -> int:
        return 0xD61F0000 | (cls.r(rn) << 5)

    @classmethod
    def tbnz(cls, rt: str, bit: int, pc: int, target: int) -> int:  # bit < 32
        return 0x37000000 | (bit << 19) | ((((target - pc) >> 2) & 0x3FFF) << 5) | cls.r(rt)

    @classmethod
    def adr(cls, rd: str, pc: int, target: int) -> int:
        d = target - pc
        return 0x10000000 | ((d & 3) << 29) | (((d >> 2) & 0x7FFFF) << 5) | cls.r(rd)

    @classmethod
    def str_x(cls, rt: str, rn: str, off: int) -> int:
        return 0xF9000000 | ((off // 8) << 10) | (cls.r(rn) << 5) | cls.r(rt)

    @classmethod
    def smaddl(cls, rd: str, rn: str, rm: str, ra: str) -> int:  # xd = xa + wn * wm
        return 0x9B200000 | (cls.r(rm) << 16) | (cls.r(ra) << 10) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def add_lsl3(cls, rd: str, rn: str, rm: str) -> int:  # xd = xn + (xm << 3)
        return 0x8B000C00 | (cls.r(rm) << 16) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def lsr_32(cls, rd: str, rn: str) -> int:  # lsr xd, xn, #32
        return 0xD360FC00 | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def lsr_w(cls, rd: str, rn: str, shift: int) -> int:  # lsr wd, wn, #shift
        return 0x53007C00 | (shift << 16) | (cls.r(rn) << 5) | cls.r(rd)

    @classmethod
    def float_(cls, rd: str, value: float, tmp: str = "w8") -> list[int]:  # sd = value, whose low 16 bits must be 0
        bits = struct.unpack("<I", struct.pack("<f", value))[0]
        assert not bits & 0xFFFF, value
        return [0x52A00000 | (bits >> 16) << 5 | cls.r(tmp), 0x1E270000 | (cls.r(tmp) << 5) | cls.r(rd)]

    NOP = 0xD503201F
    RET = 0xD65F03C0


Patch = tuple[int, list]  # (file offset, instructions: words or callables pc -> word); the original bytes at the
# site are read from the APK when the rules are written (generate) and kept there only as their sha256

# Offsets below are file offsets in the v29 build 1587910 arm64 game library (build-id V29_LIB_BUILD_ID), which are
# also its load addresses.
LOCAL_BATTLE_CLASS_PAGE, LOCAL_BATTLE_CLASS_OFF = 0x3C51000, 0x090  # where the local battle's class is found
LOCAL_BATTLE_NEW = 0x139CE30  # creates a local battle (player id, battle data, run threaded)


def _install(init: int, alloc_page: int, alloc_slot: int, ctor: int, cache_bl: int) -> list[Patch]:
    """A mode's battle start: the battle runs locally on the phone, as a campaign battle does, instead of connecting
    to a battle server; and it is not remembered for reconnecting (a relaunch would try to reach a battle server)."""
    a = A64
    return [
        (init, [lambda pc: a.adrp("x0", pc, LOCAL_BATTLE_CLASS_PAGE), a.ldr("x0", "x0", LOCAL_BATTLE_CLASS_OFF)]),
        (alloc_page, [lambda pc: a.adrp("x9", pc, LOCAL_BATTLE_CLASS_PAGE)]),
        (alloc_slot, [a.ldr("x9", "x9", LOCAL_BATTLE_CLASS_OFF)]),
        (ctor, [a.mov("w1", "w19"), a.mov("x2", "x28"), a.movz("w3", 1), a.mov("x4", "xzr"),
                                      a.NOP, a.NOP, a.NOP, a.mov("x23", "x0"), lambda pc: a.bl(pc, LOCAL_BATTLE_NEW)]),
        (cache_bl, [a.NOP]),
    ]


def _end_handler(check: int, ok: int, load_id: int, dc: str, battle: str, ctx_off: int) -> list[Patch]:
    """A mode's battle end: the result is reported for a local battle too, with the start response's battle id when
    the player's team won and its match id when not (the server tells them apart)."""
    a = A64
    t, back = check + 4, load_id + 4
    return [
        (check, [lambda pc: a.b(pc, ok)]),
        (t, [a.ldr("x9", dc, 0x18), a.ldr("w9", "x9", 0x18), a.ldrb("w10", battle, 0x41),
                      a.ldr("x8", "x19", ctx_off), a.ldr("x8", "x8", 0x28), a.ldr("x1", "x8", 0x40),
                      a.cmp("w9", "w10"), lambda pc: a.b_eq(pc, back), a.ldr("x1", "x8", 0x50),
                      lambda pc: a.b(pc, back)]),
        (load_id, [lambda pc: a.b(pc, t)]),
    ]


def _pvp_result() -> list[Patch]:
    """Arena battles: the result is reported with the battle id when the player won and the match id when not. The
    shared result request takes the id to report from its caller (friendly battles too, see _social_pvp_result)."""
    a = A64
    check, ok, entry, load = 0x144F318, 0x144F3F0, 0x144F218, 0x144F410
    t1, t2, t3 = 0x144F34C, 0x144F358, 0x144F368  # unused space for the added code
    call_x3 = 0x14CEA54  # where the arena battle end asks for the result
    return [
        (check, [lambda pc: a.b(pc, ok)]),
        (entry, [lambda pc: a.b(pc, t1)]),
        (t1, [a.mov("x19", "x0"), a.mov("x24", "x3"), lambda pc: a.b(pc, entry + 4)]),
        (t2, [a.mov("x1", "x24"), lambda pc: a.cbnz("x24", pc, load + 4), a.ldr("x1", "x22", 0x130), lambda pc: a.b(pc, load + 4)]),
        (t3, [a.ldr("x8", "x19", 0x50), a.ldr("x8", "x8", 0x28), a.ldrb("w9", "x20", 0x18),
          a.ldr("x3", "x8", 0x30),  # the battle id if the player won
          lambda pc: a.cbnz("w9", pc, pc + 8),
          a.ldr("x3", "x8", 0x50),  # else the match id
          lambda pc: a.b(pc, call_x3 + 4)]),
        (load, [lambda pc: a.b(pc, t2)]),
        (call_x3, [lambda pc: a.b(pc, t3)]),
    ]


REPORTED_ID_FN = 0x144F384  # unused space after _pvp_result's added code


def _social_pvp_result() -> list[Patch]:
    """Friendly battles: the result is reported like an arena battle's, with the battle id when the player won and
    the match id when not (REPORTED_ID_FN picks it)."""
    a = A64
    call_x3 = 0x13F7CC0  # where the friendly battle end asks for the result
    return [
        (REPORTED_ID_FN, [a.ldr("x8", "x19", 0x50), a.ldr("x8", "x8", 0x28), a.ldrb("w9", "x20", 0x18),
          a.ldr("x3", "x8", 0x30),  # the battle id if the player won
          lambda pc: a.cbnz("w9", pc, pc + 8),
          a.ldr("x3", "x8", 0x50),  # else the match id
          a.RET]),
        (call_x3, [lambda pc: a.bl(pc, REPORTED_ID_FN)]),
    ]


def _lta_install() -> list[Patch]:
    """Limited-time arena battles start locally, as _install does for the other modes (laid out differently)."""
    a = A64
    return [
        (0x11F9610, [lambda pc: a.adrp("x0", pc, LOCAL_BATTLE_CLASS_PAGE), a.ldr("x0", "x0", LOCAL_BATTLE_CLASS_OFF)]),
        (0x11F9690, [lambda pc: a.adrp("x8", pc, LOCAL_BATTLE_CLASS_PAGE), a.ldr("x8", "x8", LOCAL_BATTLE_CLASS_OFF)]),
        (0x11F96A8, [a.mov("w1", "w19"), a.mov("x2", "x23"), a.movz("w3", 1), a.mov("x4", "xzr"), a.NOP, a.NOP, a.NOP,
          a.mov("x24", "x0"), lambda pc: a.bl(pc, LOCAL_BATTLE_NEW)]),
        (0x11F980C, [a.NOP]),  # not remembered for reconnecting
    ]


def _lta_result() -> list[Patch]:
    """Limited-time arena battles: the result is reported for a local battle too, with the battle id when the player
    won and the match id when not."""
    a = A64
    check, after_check, load_id = 0xFA4874, 0xFA48AC, 0xFA4E24
    t = check + 8
    return [
        (check, [a.mov("x24", "x8"), lambda pc: a.b(pc, after_check),
          a.ldr("x8", "x19", 0x10), a.ldr("x8", "x8", 0x50), a.ldr("x8", "x8", 0x38), a.ldrb("w9", "x20", 0x10),
          a.ldr("x1", "x8", 0x30),  # the battle id if the player won
          lambda pc: a.cbnz("w9", pc, pc + 8),
          a.ldr("x1", "x8", 0x50),  # else the match id
          lambda pc: a.b(pc, load_id + 4),
          a.NOP, a.NOP, a.NOP, a.NOP]),
        (load_id, [lambda pc: a.b(pc, t)]),
    ]


INIT_CLASS = 0xEC8508  # prepares a class for use
OBJECT_NEW = 0xEC85D4  # creates an object
BATTLE_ENDED_CLASS_PAGE, BATTLE_ENDED_CLASS_OFF = 0x3EBE000, 0xC08  # where the battle-ended event's class is found
BATTLE_ENDED_NEW = 0x23BC2D0  # initializes a battle-ended event
FORFEIT = 4  # the battle-ended reason "forfeit"


def _quit_as_forfeit(offset: int, end_handler: int | None) -> list[Patch]:
    """Quitting a local battle counts as a forfeit: the game ends the battle with the other team as the winner
    (reason FORFEIT) and reports the loss to the server like any other battle end (the battle server used to do
    this). `end_handler`: the mode's battle end, or None for the shared one."""
    a = A64
    body = [
        a.stp_pre("x20", "x19", -0x20), a.stp("x29", "x30", 0x10), a.mov("x19", "x0"),
        lambda pc: a.adrp("x0", pc, BATTLE_ENDED_CLASS_PAGE), a.add("x0", "x0", BATTLE_ENDED_CLASS_OFF),
        lambda pc: a.bl(pc, INIT_CLASS),
        lambda pc: a.adrp("x8", pc, BATTLE_ENDED_CLASS_PAGE), a.ldr("x0", "x8", BATTLE_ENDED_CLASS_OFF),
        lambda pc: a.bl(pc, OBJECT_NEW),
        a.mov("x20", "x0"), a.mov("x1", "xzr"), lambda pc: a.bl(pc, BATTLE_ENDED_NEW),
        a.ldr("x8", "x19", 0x10), a.ldrb("w8", "x8", 0x41),
        a.eor1("w8", "w8"), a.str_w("w8", "x20", 0x18),  # the winner: the other team
        a.movz("w8", FORFEIT), a.str_w("w8", "x20", 0x38),  # the reason: forfeit
        a.mov("x0", "x19"), a.mov("x1", "x20"),
        a.ldp("x29", "x30", 0x10), a.ldp_post("x20", "x19", 0x20),
    ]
    if end_handler is not None:
        body += [a.mov("x2", "xzr"), lambda pc: a.b(pc, end_handler)]
    else:  # the shared battle end
        body += [a.ldr("x8", "x0", 0), a.ldr("x2", "x8", 0x1B0), a.ldr("x8", "x8", 0x1A8), a.br("x8")]
    return [(offset, body)]


CLIENT_PATCHES: dict[str, list[Patch]] = {
    "KOTH battle start": _install(0x15E1134, 0x15E1194, 0x15E11A8, 0x15E11B8, 0x15E1320),
    "arena battle start": _install(0x14CF2B8, 0x14CF318, 0x14CF32C, 0x14CF33C, 0x14CF4A4),
    "friendly battle start": _install(0x13F82A4, 0x13F8310, 0x13F8324, 0x13F8334, 0x13F849C),
    "club war battle start": _install(0x173CEE8, 0x173CF48, 0x173CF5C, 0x173CF6C, 0x173D0D4),
    "limited-time arena battle start": _lta_install(),
    "limited-time arena quit": [(0x11F9540, [A64.movz("w0", 0), A64.RET])],
    "limited-time arena result": _lta_result(),
    # quitting a local battle is handled on the phone, as in a campaign battle, not by a battle server
    "KOTH quit": [(0x15E1064, [A64.movz("w0", 0), A64.RET])],
    "arena quit": [(0x14CF1E8, [A64.movz("w0", 0), A64.RET])],
    "friendly battle quit": [(0x13F81E0, [A64.movz("w0", 0), A64.RET])],
    "KOTH result": _end_handler(0x15E08DC, 0x15E09A8, 0x15E09E8, "x23", "x21", 0x40),
    "club war result": _end_handler(0x173C010, 0x173C0E8, 0x173C104, "x21", "x22", 0x50),
    "arena result": _pvp_result(),
    "friendly battle result": _social_pvp_result(),
    # forfeiting a local battle = a loss reported like any other battle end
    "KOTH forfeit": _quit_as_forfeit(0x15E0C40, 0x15E07A4),
    "arena and friendly battle forfeit": _quit_as_forfeit(0x144F160, None),
    "club war forfeit": _quit_as_forfeit(0x173C5B8, 0x173BE90),
}


# Guest login: the game logs in as a guest, with its anonymous id (what the server uses), instead of opening the
# sign-in popup of the store's game service.
GUEST_LOGIN_PATCHES: dict[str, list[Patch]] = {
    "guest login": [(0x14189A8, [A64.movz("w0", 1), A64.RET])],
}


# Rewarded videos: every "watch a video" placement (store ad chest, the ad chest after a pack opening, energy refills
# and bonus generation, club dungeon bonus attempt, daily quest, double check-in reward, KOTH cooldown). There is no
# ad network any more, so the placements' buttons are always shown (they used to depend on a remote setting), and a
# tap grants the reward at once, as when a video has finished.
SHOW_RV_FLAG_OFFSET = 0x110
AD_REWARD_PATCHES: dict[str, list[Patch]] = {
    # the placements' buttons are shown
    "rewarded placements shown": [(0x112E294, [0x39000000 | (SHOW_RV_FLAG_OFFSET << 10) | (20 << 5) | 8])],
    # the remote setting no longer hides them
    "rewarded placements stay shown": [(0x1137AA4, [A64.NOP])],
    # a tap counts as a finished video: the reward is granted
    "reward without a video": [(0x1130480, [lambda pc: A64.b(pc, 0x1130500)])],
    # A battle results screen leaves when told its interstitial ad has finished, whether or not a button was pressed,
    # and the game reports a finished interstitial for every failed ad event. Without an ad network every ad load
    # fails (retried every ~12 s, measured on the device), so the victory screen, with the tutorial's SKIP TUTORIAL
    # dialog, closed by itself. No ad is loaded or shown any more:
    # - a failed ad event no longer reports a finished interstitial
    "no finished interstitial from an ad error": [(0x11356F0, [A64.NOP])],
    # - an interstitial finishes at once (CONTINUE and the other results buttons still leave the screen)
    "interstitial finishes at once": [(0x112FF48, [lambda pc: A64.b(pc, 0x112FFC8)])],
    # - no interstitial or rewarded-video load
    "no interstitial load": [(0x11301FC, [lambda pc: A64.b(pc, 0x11302A8)])],
    "no rewarded-video load": [(0x112A23C, [lambda pc: A64.b(pc, 0x112A2E8)])],
}


# "Rate now" prompt: the store-rating popup (linking to a store listing that no longer exists) is never shown.
RATE_PROMPT_PATCHES: dict[str, list[Patch]] = {
    "rate prompt": [(0x1A2A1D4, [A64.movz("w0", 0), A64.RET])],
}


# Timed store cards: the store updates the countdown of the cards on the selected tab only, and the tab of the timed
# special-offer cards (tab kind 10) was missing from that list, so its cards showed "00h 00m" instead of counting down
# to the end of their sale. The tab lookup (one entry per tab kind 1..12 in a table) is rewritten more compactly, which
# makes room for that tab; the other tabs are found exactly as before (the tests check every tab kind).
STORE_SCROLL_RECT_SWITCH = 0x15B964C  # the rewritten tab lookup
STORE_SCROLL_RECT_TABLE = 0x2D639A0
STORE_VIEW_GET_FIELDS = 0x15B9500
STORE_SCROLL_RECT_RET, STORE_SCROLL_RECT_NRE = 0x15B9644, 0x15B96D8
STORE_SCROLL_RECT_FIELDS = ((2, 0x30), (7, 0xD0), (3, 0x38), (9, 0x68), (12, 0x80), (4, 0x40), (6, 0xB8), (10, 0x70))


def _store_timer_patches() -> dict[str, list[Patch]]:
    code: list = []
    starts = {}
    for i, (size, field) in enumerate(STORE_SCROLL_RECT_FIELDS):
        starts[size] = STORE_SCROLL_RECT_SWITCH + 4 * len(code)
        code += [A64.mov("x0", "x8"), lambda pc: A64.bl(pc, STORE_VIEW_GET_FIELDS), A64.movz("x9", field)]
        if i < len(STORE_SCROLL_RECT_FIELDS) - 1:
            code.append(None)  # b <tail>, placed below
    tail = STORE_SCROLL_RECT_SWITCH + 4 * len(code)
    code = [(lambda pc: A64.b(pc, tail)) if w is None else w for w in code]
    code += [lambda pc: A64.cbz("x0", pc, STORE_SCROLL_RECT_NRE), A64.ldr_reg("x0", "x0", "x9"),
             lambda pc: A64.b(pc, STORE_SCROLL_RECT_RET)]
    code += [A64.NOP] * ((STORE_SCROLL_RECT_NRE - STORE_SCROLL_RECT_SWITCH) // 4 - len(code))
    # the table holds each tab kind's code as an offset from the table: the kinds with a list point at their new code
    # (the others keep their entries)
    return {
        "timed store cards": [(STORE_SCROLL_RECT_SWITCH, code)],
        "timed store cards (tab table)": [(STORE_SCROLL_RECT_TABLE + 4 * (size - 1),
                                           [(start - STORE_SCROLL_RECT_TABLE) & 0xFFFFFFFF])
                                          for size, start in sorted(starts.items())],
    }


STORE_TIMER_PATCHES: dict[str, list[Patch]] = _store_timer_patches()


# Settings' REDEEM CODE row: the settings screen shows it only while a team-feature flag of the game's SDK controller
# (+0x111) is set. The game sets it on every player change, then asks the publisher SDK for a remote tag, whose
# callback overwrites the flag with the tag's "Enable" whenever the tag's metadata is not empty (false when it has
# none): measured on the device, the row stayed hidden. The server takes redemption codes, so the tag's value is not
# stored and the flag keeps the game's own true (as the rewarded placements' tag in AD_REWARD_PATCHES).
REDEEM_CODE_PATCHES: dict[str, list[Patch]] = {
    # strb w8, [x19, #0x111] (the tag's Enable) -> nop
    "redeem code row stays shown": [(0x1137B24, [A64.NOP])],
}


# The publisher's services: no build reaches a third-party host (see "third-party connections" below), and the game
# must not wait for them.
# - Store: the game asks the publisher's commerce service for its in-app purchase catalog and the store's products,
#   and several steps (leaving the login state, the daily rewards tab) wait until it answers. Nothing can be bought
#   any more, so both requests finish at once, with no products: they call the caller's "finished" action right away.
# - The account status the login waits for is answered on the device, as the account service answers it
#   (PUBLISHER_ANSWERS).
ACTION_INVOKE = 0x212480C  # Action.Invoke (the delegate in x0)
IAP_CATALOG_REQUEST = 0x112BA58  # (this, Action finished): requests the catalog, then calls finished
IAP_PRODUCTS_QUERY = 0x112B130  # (this, HashSet products, Action finished): queries them, then calls finished


def _finish_at_once(entry: int, finished: str) -> Patch:
    """`entry` calls its `finished` action (register `finished`) at once and returns (nothing when it is null)."""
    a = A64
    return (entry, [lambda pc: a.cbz(finished, pc, pc + 16), a.mov("x0", finished), a.mov("x1", "xzr"),
                    lambda pc: a.b(pc, ACTION_INVOKE), a.RET])


PUBLISHER_SERVICE_PATCHES: dict[str, list[Patch]] = {
    "store catalog not requested": [_finish_at_once(IAP_CATALOG_REQUEST, "x1")],
    "store products not queried": [_finish_at_once(IAP_PRODUCTS_QUERY, "x2")],
}


# Squad count: a battle that needs units of two categories adding up to the whole squad (e.g. 2 of one category and
# 3 of another) enables BATTLE when the client's count of the units that can make the squad reaches five. The count
# keeps each category's number of the five slots and counts the other allowed units only into what is left (here
# nothing), while a unit of both categories fills a slot of each but counts once: the count stopped at four, so BATTLE
# stayed grey for a roster whose squad the battle start accepts (a bug of the original game, measured on the device).
# The count now gives a slot back for each further category a unit fills, counts the other allowed units without that
# limit while it goes through the roster and adds min(others, max(free slots, 0)) at the end, at most five as before.
# Every call keeps its place (the unit check at 0x1875814 stays in the range the error handling covers).
SQUAD_COUNT_NEXT_FILTER, SQUAD_COUNT_NEXT_UNIT, SQUAD_COUNT_COUNTED = 0x18757CC, 0x1875610, 0x1875914
SQUAD_COUNT_PASSES_CATEGORY = 0x1876898  # does a unit pass one category requirement


def _squad_count_patches() -> dict[str, list[Patch]]:
    a = A64
    return {
        # [sp+8] counts the categories this unit filled (was: filled one or not); w25 holds another value until the
        # unit passed the category check, so it is loaded only then
        "squad count: categories filled": [
            (0x1875804, [a.cmp("w0", "w8"), lambda pc: a.b_cond("ge", pc, SQUAD_COUNT_NEXT_FILTER),
                         a.mov("x0", "x27"), a.mov("x1", "x28"), lambda pc: a.bl(pc, SQUAD_COUNT_PASSES_CATEGORY),
                         lambda pc: a.tbz("w0", 0, pc, SQUAD_COUNT_NEXT_FILTER), a.ldr("w25", "sp", 8)]),
            (0x1875840, [a.add_w("w25", "w25", 1)])],
        # w11: the categories this unit filled (a named unit: 1 if allowed). n >= 1: n - 1 slots back, counted; else an
        # allowed unit is another unit ([sp+0x18], no limit), not counted yet
        "squad count: per unit": [
            (0x18758E4, [lambda pc: a.cbz("w11", pc, pc + 24),
                         a.ldr("w8", "sp", 0x2C), a.add_wreg("w8", "w8", "w11"), a.sub_w("w8", "w8", 1),
                         a.str_w("w8", "sp", 0x2C), lambda pc: a.b(pc, SQUAD_COUNT_COUNTED),
                         a.ldr("w8", "sp", 0x24), lambda pc: a.tbz("w8", 0, pc, SQUAD_COUNT_NEXT_UNIT),
                         a.ldr("w8", "sp", 0x18), a.add_w("w8", "w8", 1), a.str_w("w8", "sp", 0x18),
                         lambda pc: a.b(pc, SQUAD_COUNT_NEXT_UNIT)])],
        # the result: min(count + max(0, min(others, free slots)), target)
        "squad count: result": [
            (0x18759F0, [a.ldr("w8", "sp", 0x18), a.ldr("w9", "sp", 0x2C), a.cmp("w8", "w9"),
                         a.csel("w8", "w8", "w9", "lt"), a.cmp_imm("w8", 0), a.csel("w8", "w8", "wzr", "gt"),
                         a.ldr("w0", "sp", 0x1C), a.add_wreg("w0", "w0", "w8"),
                         a.cmp("w0", "w28"), a.csel("w0", "w0", "w28", "lt"), a.NOP, a.NOP])],
    }


SQUAD_COUNT_PATCHES: dict[str, list[Patch]] = _squad_count_patches()


# Exchange packs: an exchange slot that sells a store pack opens the store's details popup for it. Its buy button reads
# the store item the popup was given to pick between buying and the item's lock message, but a popup opened from an
# exchange is given none: the tap ended the app (measured on the device). The read now skips a missing store item and
# the tap buys, which the popup's controller turns into the exchange slot's purchase (with the pack opening). A popup
# opened from the store has its item and reads it as before.
EXCHANGE_PACK_PAST_FLAG = 0x18CEF58  # past the read of the item's locked flag


def _exchange_pack_patches() -> dict[str, list[Patch]]:
    a = A64
    return {
        # ldr x8, [x20, #0x100]; cbz x8, <error>; ldr x8, [x8, #0x10] -> the store item into x21 (callee-saved, restored
        # on return; it then holds the locked flag, 0 = buy); none: straight past the flag's read
        "exchange packs: buy without a store item": [
            (0x18CEF44, [a.ldr("x21", "x20", 0x100), lambda pc: a.cbz("x21", pc, EXCHANGE_PACK_PAST_FLAG),
                         a.ldr("x8", "x21", 0x10)])],
    }


EXCHANGE_PACK_PATCHES: dict[str, list[Patch]] = _exchange_pack_patches()


# Inbox CLAIM ALL: a button of ours in the inbox that claims every mail at once. The screen has it (screens.py: hidden,
# reachable as the news button's "select on right", since the view's own list of parts cannot grow). Its code sits in
# the bodies of two quest requests nothing in the client calls.
# - wire: where the view listens to its news button, it also gives CLAIM ALL a listener and shows it. A screen without
#   the button (the content set's own): nothing happens.
# - clicked: tells the inbox's controller, as the news button does, with an action number of ours.
# - claim: the controller's handler of that action comes here with the numbers it does not know: ours asks the server to
#   claim the mail "", which the server takes as every mail.
# - claimed: the answer names a mail that is not in the list; the inbox is then fetched again instead of drawing the
#   same list.
# clicked, claim and claimed leave no frame of their own before the client's code runs on (tail calls): an error
# passes only frames the client knows.
CLAIM_ALL_ACTION = 2  # the client's own: open a mail 0, go to the news 1
UNUSED_QUEST_CLAIM, UNUSED_QUEST_CLAIM_ALL = 0xFC847C, 0xFC8688  # 67 instructions each
INBOX_ADD_NEWS_LISTENER = 0x1665578
INBOX_VIEW_FIELDS = 0x16652F8  # the view's parts
INBOX_NEWS_CLICKED_METHOD = 0x3C1A430  # what the news button's listener is made with
INBOX_DISPATCH_METHOD, STRING_CLASS = 0x3C4BC48, 0x3C0F2F0  # resolved before they are used, as the news button does
RESOLVE_METADATA, NEW_OBJECT, NULL_THROW = 0xEC8508, 0xEC85D4, 0xEC85DC
UNITY_ACTION_CTOR, UNITY_EVENT_ADD_LISTENER = 0x20583F0, 0x2058738
COMPONENT_GAME_OBJECT, GAME_OBJECT_SET_ACTIVE = 0x20037F0, 0x2009AC4
DISPATCH_INBOX_VIEW_ACTION = 0x26B1BC0
INBOX_CLAIM_ATTACHMENTS, INBOX_REFRESH = 0x1660C58, 0x1665D18


def _claim_all_code() -> tuple[list, dict[str, int]]:
    """The code for UNUSED_QUEST_CLAIM and the address of each of its parts."""
    a, code, at = A64, [], {}

    def part(name: str, items: list) -> None:
        at[name] = UNUSED_QUEST_CLAIM + 4 * len(code)
        code.extend(items)

    def global_(rd: str, slot: int) -> list:  # rd = the metadata cell behind a GOT slot
        return [lambda pc: a.adrp(rd, pc, slot), a.ldr(rd, rd, slot & 0xFFF)]

    part("clicked", [  # (this = the view)
        a.stp_pre("x19", "x30", -0x10), a.mov("x19", "x0"),
        *global_("x0", INBOX_DISPATCH_METHOD), lambda pc: a.bl(pc, RESOLVE_METADATA),
        *global_("x0", STRING_CLASS), lambda pc: a.bl(pc, RESOLVE_METADATA),
        a.ldr("x0", "x19", 0x40),  # the dispatch system
        *global_("x3", INBOX_DISPATCH_METHOD), a.ldr("x3", "x3", 0),
        *global_("x2", STRING_CLASS), a.ldr("x2", "x2", 0), a.ldr("x2", "x2", 0xB8), a.ldr("x2", "x2", 0),  # ""
        a.movz("x1", CLAIM_ALL_ACTION),
        a.ldp_post("x19", "x30", 0x10),
        lambda pc: a.b(pc, DISPATCH_INBOX_VIEW_ACTION)])
    # instead of the call that adds the news button's listener: x19 = the view, x22 = the listener's class; the code
    # after it sets x20..x22 again before it reads them
    part("wire", [
        a.stp_pre("x20", "x30", -0x10),
        lambda pc: a.bl(pc, UNITY_EVENT_ADD_LISTENER),
        a.mov("x0", "x19"), lambda pc: a.bl(pc, INBOX_VIEW_FIELDS),
        a.ldr("x8", "x0", 0x50),  # the news button
        a.ldr("x20", "x8", 0x40),  # its "select on right"
        lambda pc: a.cbz("x20", pc, at["wired"]),
        a.ldr("x0", "x22", 0), lambda pc: a.bl(pc, NEW_OBJECT), a.mov("x21", "x0"),
        *global_("x2", INBOX_NEWS_CLICKED_METHOD), a.ldr("x2", "x2", 0),
        a.mov("x1", "x19"), a.mov("x3", "xzr"), lambda pc: a.bl(pc, UNITY_ACTION_CTOR),
        lambda pc: a.adr("x8", pc, at["clicked"]), a.str_x("x8", "x21", 0x10),  # the listener's code
        a.ldr("x0", "x20", 0xF8), a.mov("x1", "x21"), a.mov("x2", "xzr"),  # its click event
        lambda pc: a.bl(pc, UNITY_EVENT_ADD_LISTENER),
        a.mov("x0", "x20"), a.mov("x1", "xzr"), lambda pc: a.bl(pc, COMPONENT_GAME_OBJECT),
        a.movz("w1", 1), a.mov("x2", "xzr"), lambda pc: a.bl(pc, GAME_OBJECT_SET_ACTIVE)])
    part("wired", [a.ldp_post("x20", "x30", 0x10), a.RET])
    return code, at


def _claim_all_handlers() -> tuple[list, dict[str, int]]:
    """The code for UNUSED_QUEST_CLAIM_ALL: it goes on from two handlers of the inbox's controller, in their
    frames. Each part replaces a conditional branch (which does not reach this far) and starts by deciding it."""
    a = A64
    claim = [  # w20 = the action (not: open a mail), x21 = the mail, x19 = the controller
        a.cmp_imm("w20", 1), lambda pc: a.b_cond("ne", pc, pc + 8), lambda pc: a.b(pc, INBOX_GO_TO_NEWS),
        a.cmp_imm("w20", CLAIM_ALL_ACTION), lambda pc: a.b_cond("eq", pc, pc + 8), lambda pc: a.b(pc, INBOX_VIEW_ACTION_RETURN),
        a.ldr("x0", "x19", 0x78),  # the inbox's requests
        lambda pc: a.cbnz("x0", pc, pc + 8), lambda pc: a.b(pc, INBOX_VIEW_ACTION_NULL),
        a.mov("x1", "x21"), a.mov("x2", "xzr"),
        a.ldp("x29", "x30", 0x70), a.ldp("x20", "x19", 0x60), a.ldp("x22", "x21", 0x50), a.ldr("x23", "sp", 0x40),
        a.add("sp", "sp", 0x80),
        lambda pc: a.b(pc, INBOX_CLAIM_ATTACHMENTS)]
    claimed = [  # a mail was claimed: w0 = the claimed mail's index in the list, -1 = none
        lambda pc: a.tbnz("w0", 31, pc, pc + 8), lambda pc: a.b(pc, INBOX_REMOVE_MAIL),
        a.mov("x0", "x19"),
        a.ldp("x29", "x30", 0x20), a.ldp("x20", "x19", 0x10), a.ldp_post("x22", "x21", 0x30),
        lambda pc: a.b(pc, INBOX_REFRESH)]
    return claim + claimed, {"claim": UNUSED_QUEST_CLAIM_ALL, "claimed": UNUSED_QUEST_CLAIM_ALL + 4 * len(claim)}


INBOX_GO_TO_NEWS, INBOX_VIEW_ACTION_RETURN, INBOX_VIEW_ACTION_NULL = 0x1666B5C, 0x1666D5C, 0x1666D74
INBOX_REMOVE_MAIL = 0x166698C


def _inbox_claim_all_patches() -> dict[str, list[Patch]]:
    a = A64
    code, at = _claim_all_code()
    handlers, h = _claim_all_handlers()
    size = 67
    return {
        "inbox CLAIM ALL: button": [(UNUSED_QUEST_CLAIM, code + [a.NOP] * (size - len(code)))],
        "inbox CLAIM ALL: handlers": [
            (UNUSED_QUEST_CLAIM_ALL, handlers + [a.NOP] * (size - len(handlers)))],
        "inbox CLAIM ALL: listener": [(INBOX_ADD_NEWS_LISTENER, [lambda pc: a.bl(pc, at["wire"])])],
        # an action that is neither of the client's own -> claim
        "inbox CLAIM ALL: action": [(0x1666B58, [lambda pc: a.b(pc, h["claim"])])],
        # a claimed mail that is not in the list -> claimed
        "inbox CLAIM ALL: answer": [(0x1666988, [lambda pc: a.b(pc, h["claimed"])])],
    }


INBOX_CLAIM_ALL_PATCHES: dict[str, list[Patch]] = _inbox_claim_all_patches()


# Name filter: the characters page's SELECT FILTER window has a search field of ours. The screen has it (screens.py:
# hidden, reachable as the "select on right" of the button behind the window). The window lives as long as the page
# (closing only hides it), so the field itself keeps the text; leaving the page releases both. The text finds a category
# or characters, not both: it narrows the category list; a category picked there empties it; closing the window with it
# keeps the characters whose name has it. The code sits in functions nothing in the client calls.
# - show: once the page's window is loaded, shows the field, moves ALL and the list below it and listens to the field:
#   every change of its text presses a hidden button of ours (the screen's own event), whose click runs `changed`.
#   Spells, talismans and clubs use the window through other code: they never show it. A screen without the field (the
#   content set's own): nothing happens.
# - changed: the ALL row reads "<text>" and is the one selected, and the list has the categories containing the text;
#   without a text, ALL and every category.
# - bind, pick: a row of the narrowed list stands for its category (`nth`), drawn and tapped.
# - names: closing the window filters again even with the same category and sort, then drops every unit whose name in
#   the game's language does not contain the text before the sort.
# The text counts without the spaces around it, in any case (`text`, ORDINAL_IGNORE_CASE).
UNUSED_QUEST_CACHE, UNUSED_QUEST_CACHE_ALL = 0xFC858C, 0xFC8798  # 63 instructions each (two functions)
UNUSED_PVE_START_CACHE, UNUSED_PVE_END_CACHE, UNUSED_PVP_MATCH_CACHE = 0xF3978C, 0xF39998, 0xF39BA4  # the same
FILTER_VIEW_FIELDS = 0x1576CE0  # the window's parts
FILTER_SELECT = 0x1576DC0  # (window, category index, scroll to it)
FILTER_ITEM_SET_DATA = 0x15768F0  # (row, text, selected)
FILTER_LIST_SET_COUNT = 0x1A48AF4  # (list, rows, back to the top)
FILTER_SORT_UNITS = 0x16DCB04  # sorts the page's characters
COMPONENT_TRANSFORM = 0x20037B0
RECT_SET_ANCHORED_POSITION, RECT_SET_OFFSET_MAX = 0x21D15AC, 0x21D1B24
INPUT_SET_TEXT = 0x2100B20  # (field, text; null: "")
STRING_TRIM, STRING_INDEX_OF, ORDINAL_IGNORE_CASE = 0x2662130, 0x2660968, 5
STRING_TO_UPPER, STRING_CONCAT_3 = 0x2661FB4, 0x26634C0
LOCALIZE = 0x13A01AC  # a text in the game's language
UNIT_NAME_KEY = 0x1C94FE4  # a unit's name
NULLABLE_UNIT_VALUE, UNIT_LIST_REMOVE_AT = 0x18066C4, 0x2A168DC
NULLABLE_UNIT_VALUE_METHOD, UNIT_LIST_REMOVE_AT_METHOD = 0x3C19FB0, 0x3C24D60  # the filter resolved both
FILTER_CLOSED_METHOD, UNITY_ACTION_CLASS = 0x3C65970, 0x3C6EDE0  # what the window's close buttons resolved
FILTER_ALL_KEY = 0x3C4D3A0  # ALL's text key (the window resolved it)
QUOTE_LITERAL = 0x3F0DB70  # the cell of the literal "\""
FILTER_ALL_POSITION, FILTER_LIST_TOP = (1.0, -217.0), (-8.0, -268.0)  # 92 below the screen's own


def _assembled(host: int, items: list) -> tuple[list, dict[str, int]]:
    """`items` for `host`: a str names the address of the next instruction. Returns (instructions, {name: address})."""
    code: list = []
    at: dict[str, int] = {}
    for item in items:
        if isinstance(item, str):
            at[item] = host + 4 * len(code)
        else:
            code.append(item)
    return code, at


def _name_filter_code() -> tuple[dict[int, list], dict[str, int]]:
    """{unused function pair: its new code}, and the address of each part."""
    a, at = A64, {}

    def call(target: int | str):
        return lambda pc: a.bl(pc, at[target] if isinstance(target, str) else target)

    def go(name: str):
        return lambda pc: a.b(pc, at[name])

    def null(reg: str, name: str):
        return lambda pc: a.cbz(reg, pc, at[name])

    def global_(rd: str, slot: int) -> list:  # rd = what the metadata cell behind a GOT slot holds
        return [lambda pc: a.adrp(rd, pc, slot), a.ldr(rd, rd, slot & 0xFFF), a.ldr(rd, rd, 0)]

    def field(rd: str, fields: str) -> list:  # rd = our field, or null
        return [a.ldr("x8", fields, 0x28), a.ldr("x8", "x8", 0x10), a.ldr("x8", "x8", 0x20), a.ldr(rd, "x8", 0x40)]

    def place(item: int, to: tuple[float, float], setter: int) -> list:
        return [a.ldr("x0", "x21", item), a.mov("x1", "xzr"), call(COMPONENT_TRANSFORM),
                *a.float_("s0", to[0]), *a.float_("s1", to[1]), a.mov("x1", "xzr"), call(setter)]

    contains = [a.movz("w2", ORDINAL_IGNORE_CASE), a.mov("x3", "xzr"), call(STRING_INDEX_OF)]  # x0 has x1: w0 >= 0
    parts = {
        # instead of the load it ends with; x20 = the view, x21 and x22 free
        UNUSED_QUEST_CACHE: [
            "show", a.stp_pre("x30", "xzr", -0x10),
            a.mov("x0", "x20"), call(FILTER_VIEW_FIELDS), a.mov("x21", "x0"), *field("x22", "x21"), null("x22", "shown"),
            *global_("x0", UNITY_ACTION_CLASS), call(NEW_OBJECT), a.str_x("x0", "sp", 8),
            a.mov("x1", "x20"), *global_("x2", FILTER_CLOSED_METHOD), a.mov("x3", "xzr"), call(UNITY_ACTION_CTOR),
            a.ldr("x1", "sp", 8), lambda pc: a.adr("x8", pc, at["changed"]), a.str_x("x8", "x1", 0x10),  # the listener's code
            a.ldr("x0", "x22", 0x40), a.ldr("x0", "x0", 0xF8),  # our hidden button's click event
            a.mov("x2", "xzr"), call(UNITY_EVENT_ADD_LISTENER),
            a.mov("x0", "x22"), a.mov("x1", "xzr"), call(COMPONENT_GAME_OBJECT),
            a.movz("w1", 1), a.mov("x2", "xzr"), call(GAME_OBJECT_SET_ACTIVE),
            *place(0x40, FILTER_ALL_POSITION, RECT_SET_ANCHORED_POSITION),  # the ALL row
            *place(0x48, FILTER_LIST_TOP, RECT_SET_OFFSET_MAX),  # the category list
            "shown", a.ldp_post("x30", "xzr", 0x10), a.ldr("x8", "x19", 0x10), a.RET],
        UNUSED_QUEST_CACHE_ALL: [
            # instead of the sort, which it ends in
            "names", a.stp_pre("x19", "x30", -0x40), a.stp("x20", "x21", 0x10), a.stp("x22", "x23", 0x20),
            a.mov("x19", "x0"), a.mov("w20", "w1"),
            a.ldr("x0", "x19", 0x48), call("text"), null("x0", "sort"), a.mov("x21", "x0"),
            a.ldr("x23", "x19", 0x58), a.ldr("w22", "x23", 0x18),  # the filtered units, from the last to the first
            "unit", a.sub_w("w22", "w22", 1), lambda pc: a.tbnz("w22", 31, pc, at["sort"]),
            a.ldr("x8", "x23", 0x10), a.movz("w9", 0x18), a.smaddl("x0", "w22", "w9", "x8"), a.add("x0", "x0", 0x20),
            *global_("x1", NULLABLE_UNIT_VALUE_METHOD), call(NULLABLE_UNIT_VALUE),
            a.stp("x0", "x1", 0x30), a.add("x0", "sp", 0x30), a.mov("x1", "xzr"), call(UNIT_NAME_KEY),
            a.mov("x1", "x0"), a.ldr("x0", "x19", 0x30), a.mov("x2", "xzr"), call(LOCALIZE), null("x0", "unit"),
            a.mov("x1", "x21"), *contains, lambda pc: a.tbz("w0", 31, pc, at["unit"]),
            a.mov("x0", "x23"), a.mov("w1", "w22"), *global_("x2", UNIT_LIST_REMOVE_AT_METHOD),
            call(UNIT_LIST_REMOVE_AT), go("unit"),
            "sort", a.mov("x0", "x19"), a.mov("w1", "w20"),
            a.ldp("x20", "x21", 0x10), a.ldp("x22", "x23", 0x20), a.ldp_post("x19", "x30", 0x40),
            lambda pc: a.b(pc, FILTER_SORT_UNITS)],
        UNUSED_PVE_START_CACHE: [
            # text(view): what is typed, without the spaces around it; null when that is nothing or there is no field
            "text", a.stp_pre("x30", "xzr", -0x10), call(FILTER_VIEW_FIELDS), null("x0", "typed"),
            *field("x0", "x0"), null("x0", "typed"),
            a.ldr("x0", "x0", 0x218), null("x0", "typed"), a.mov("x1", "xzr"), call(STRING_TRIM),  # its text
            a.ldr("w8", "x0", 0x10), lambda pc: a.cbnz("w8", pc, at["typed"]), a.mov("x0", "xzr"),  # its length
            "typed", a.ldp_post("x30", "xzr", 0x10), a.RET,
            # nth(view, row): the index among the categories of the row-th one that contains the text, or how many do
            # when there are not that many; the row itself when there is no text or it is negative (ALL)
            "nth", a.stp_pre("x19", "x30", -0x30), a.stp("x20", "x21", 0x10), a.stp("x22", "x23", 0x20),
            a.mov("x19", "x0"), a.mov("w20", "w1"), lambda pc: a.tbnz("w20", 31, pc, at["row"]),
            call("text"), null("x0", "row"), a.mov("x21", "x0"),
            a.ldr("x19", "x19", 0x68), a.movz("w22", 0), a.movz("w23", 0),  # w22 = index, w23 = found so far
            "filter", a.ldr("w8", "x19", 0x18), a.cmp("w22", "w8"), lambda pc: a.b_cond("ge", pc, at["count"]),
            a.ldr("x8", "x19", 0x10), a.add_lsl3("x8", "x8", "x22"), a.ldr("x0", "x8", 0x20),
            a.mov("x1", "x21"), *contains, lambda pc: a.tbnz("w0", 31, pc, at["skip"]),
            a.cmp("w23", "w20"), lambda pc: a.b_cond("eq", pc, at["found"]), a.add_w("w23", "w23", 1),
            "skip", a.add_w("w22", "w22", 1), go("filter"),
            "count", a.mov("w22", "w23"),
            "found", a.mov("w20", "w22"),
            "row", a.mov("w0", "w20"), a.ldp("x20", "x21", 0x10), a.ldp("x22", "x23", 0x20),
            a.ldp_post("x19", "x30", 0x30), a.RET],
        UNUSED_PVE_END_CACHE: [
            # the listener: the text is another one
            "changed", a.stp_pre("x19", "x30", -0x20), a.stp("x20", "x21", 0x10), a.mov("x19", "x0"),
            call("text"), null("x0", "all"),
            a.mov("x1", "xzr"), call(STRING_TO_UPPER), a.mov("x20", "x0"),
            a.movz("w8", 0), a.sub_w("w8", "w8", 1), a.str_w("w8", "x19", 0x80),  # the selected category, -1: ALL
            lambda pc: a.adrp("x0", pc, QUOTE_LITERAL), a.add("x0", "x0", QUOTE_LITERAL & 0xFFF), call(RESOLVE_METADATA),
            lambda pc: a.adrp("x0", pc, QUOTE_LITERAL), a.ldr("x0", "x0", QUOTE_LITERAL & 0xFFF),
            a.mov("x1", "x20"), a.mov("x2", "x0"), a.mov("x3", "xzr"), call(STRING_CONCAT_3), a.mov("x20", "x0"),
            a.mov("x0", "x19"), a.movz("w1", 0x7FFF), call("nth"), a.mov("w21", "w0"), go("draw"),
            "all", a.ldr("x0", "x19", 0x48), *global_("x1", FILTER_ALL_KEY), a.mov("x2", "xzr"), call(LOCALIZE),
            a.mov("x20", "x0"), a.ldr("x8", "x19", 0x68), a.ldr("w21", "x8", 0x18),
            "draw", a.mov("x0", "x19"), call(FILTER_VIEW_FIELDS),
            a.ldr("x0", "x0", 0x40), a.mov("x1", "x20"), a.ldr("w2", "x19", 0x80), a.lsr_w("w2", "w2", 31),
            call(FILTER_ITEM_SET_DATA),
            a.mov("x0", "x19"), call(FILTER_VIEW_FIELDS), a.ldr("x0", "x0", 0x48), a.mov("w1", "w21"), a.movz("w2", 1),
            a.mov("x3", "xzr"),
            a.ldp("x20", "x21", 0x10), a.ldp_post("x19", "x30", 0x20), lambda pc: a.b(pc, FILTER_LIST_SET_COUNT)],
        UNUSED_PVP_MATCH_CACHE: [
            # a row is drawn; ends with the load it replaces: x20 = the view, w19 = the row, then its category
            "bind", a.stp_pre("x30", "xzr", -0x10), a.mov("x0", "x20"), a.mov("w1", "w19"), call("nth"), a.mov("w19", "w0"),
            a.ldr("x22", "x20", 0x68), a.ldp_post("x30", "xzr", 0x10), a.RET,
            # a row is tapped, instead of the handler's own end: x19 = the view, x1 = row << 32; [sp, #8] is free
            "pick", a.mov("x0", "x19"), a.lsr_32("x1", "x1"), call("nth"), a.str_w("w0", "sp", 8),
            a.movz("w2", 0), lambda pc: a.tbnz("w0", 31, pc, at["select"]),  # ALL: the text stays
            a.mov("x0", "x19"), call("text"), a.movz("w2", 0), null("x0", "select"),
            a.ldr("w8", "sp", 8), a.str_w("w8", "x19", 0x80),  # selected before `changed` draws
            a.mov("x0", "x19"), call(FILTER_VIEW_FIELDS), *field("x0", "x0"), a.mov("x1", "xzr"), call(INPUT_SET_TEXT),
            a.movz("w2", 1),  # the list is whole again: go to the category
            "select", a.mov("x0", "x19"), a.ldr("w1", "sp", 8),
            a.ldp("x29", "x30", 0x10), a.ldr("x19", "sp", 0), a.add("sp", "sp", 0x20), lambda pc: a.b(pc, FILTER_SELECT)],
    }
    code = {}
    for host, items in parts.items():
        code[host], names = _assembled(host, items)
        at.update(names)
    return code, at


def _name_filter_patches() -> dict[str, list[Patch]]:
    a, size = A64, 63
    code, at = _name_filter_code()
    return {
        "name filter": [(host, items + [a.NOP] * (size - len(items)))
                        for host, items in code.items()],
        "name filter: window loaded": [(0x12BBFA0, [lambda pc: a.bl(pc, at["show"])])],
        "name filter: window closed": [
            (0x16DD12C, [lambda pc: a.b(pc, 0x16DD150)]),  # the same category and sort: filter all the same
            (0x16DD168, [lambda pc: a.bl(pc, at["names"])])],  # was the sort
        "name filter: row drawn": [(0x15776B4, [lambda pc: a.bl(pc, at["bind"])])],
        "name filter: row tapped": [(0x1576E80, [lambda pc: a.b(pc, at["pick"])])],
    }


NAME_FILTER_PATCHES: dict[str, list[Patch]] = _name_filter_patches()


@dataclass(frozen=True)
class ClientBuild:
    """The game library patch sets for one client build (keyed by its ELF build-id in CLIENT_BUILDS)."""

    name: str
    local_battles: dict[str, list[Patch]]
    guest_login: dict[str, list[Patch]]
    ad_rewards: dict[str, list[Patch]]
    rate_prompt: dict[str, list[Patch]]
    store_timers: dict[str, list[Patch]]
    redeem_code: dict[str, list[Patch]]
    publisher_services: dict[str, list[Patch]]
    squad_count: dict[str, list[Patch]]
    exchange_packs: dict[str, list[Patch]]
    inbox_claim_all: dict[str, list[Patch]]
    name_filter: dict[str, list[Patch]]


CLIENT_BUILDS: dict[bytes, ClientBuild] = {
    V29_LIB_BUILD_ID: ClientBuild("v29.0 build 1587910", CLIENT_PATCHES, GUEST_LOGIN_PATCHES, AD_REWARD_PATCHES,
                                       RATE_PROMPT_PATCHES, STORE_TIMER_PATCHES, REDEEM_CODE_PATCHES,
                                       PUBLISHER_SERVICE_PATCHES, SQUAD_COUNT_PATCHES, EXCHANGE_PACK_PATCHES,
                                       INBOX_CLAIM_ALL_PATCHES, NAME_FILTER_PATCHES),
}


def words_bytes(offset: int, items: list) -> bytes:
    """The bytes of a patch's instructions placed at `offset` (callables get their own address)."""
    words = [it(offset + 4 * i) if callable(it) else it for i, it in enumerate(items)]
    return b"".join(struct.pack("<I", w & 0xFFFFFFFF) for w in words)


def apply_definitions(so: bytes, patch_sets: dict[str, list[Patch]]) -> bytes:
    """`so` with the instructions of `patch_sets` written in (no check of what they replace: the rules carry that,
    patch.apply_edits checks it). Tests compare the rules' result with this."""
    out = bytearray(so)
    for patches in patch_sets.values():
        for offset, items in patches:
            new = words_bytes(offset, items)
            out[offset:offset + len(new)] = new
    return bytes(out)


def client_build(so: bytes) -> ClientBuild:
    """The patch sets for this game library, or PatchError naming its build-id when there are none."""
    build_id = elf_build_id(so) or b""
    build = CLIENT_BUILDS.get(build_id)
    if build is None:
        known = ", ".join(f"{b.name} (build-id {k.hex()})" for k, b in CLIENT_BUILDS.items())
        raise PatchError(f"{GAME_LIB}: unsupported build-id {build_id.hex() or 'none'}; the patches exist for {known}. "
                         "Use the supported APK.")
    return build


# --- the consent / age dialog (default on) ------------------------------------------------------------------------
#
# On first launch the publisher SDK's consent dialog (class ConsentUI) would ask for a birth month and terms / ads
# choices in a full-screen web view (its pages came from the publisher's servers) and report a status JSON to its
# listener. ConsentUI.showConsent is patched to report, right away and without showing anything, the most
# privacy-protective answer the game still proceeds with: only "no personalised ads" (CONSENT_STATUS). It asserts
# no age and accepts no terms; nothing is sent anywhere (the services it reported to are removed, see below). The
# class is found by name in the APK's dex files (CONSENT_CLASS), whatever package the SDK put it in.

CONSENT_CLASS = "/consent/ConsentUI;"
CONSENT_STATUS = {"ads": "non_personalized"}


def dex_classes(dex: bytes) -> list[str]:
    """The descriptors (e.g. "Lcom/x/Y;") of the classes a dex file defines."""
    if not dex.startswith(b"dex\n"):
        return []
    string_ids_off, type_ids_off = struct.unpack_from("<I", dex, 0x3C)[0], struct.unpack_from("<I", dex, 0x44)[0]
    class_defs_size, class_defs_off = struct.unpack_from("<II", dex, 0x60)

    def type_name(type_idx: int) -> str:
        (string_idx,) = struct.unpack_from("<I", dex, type_ids_off + 4 * type_idx)
        (off,) = struct.unpack_from("<I", dex, string_ids_off + 4 * string_idx)
        while dex[off] & 0x80:  # skip the uleb128 utf16 length
            off += 1
        return dex[off + 1:dex.index(b"\0", off + 1)].decode("utf-8", "replace")

    return [type_name(struct.unpack_from("<I", dex, class_defs_off + 32 * i)[0]) for i in range(class_defs_size)]


def dex_defines(dex: bytes, descriptor: str) -> bool:
    return descriptor in dex_classes(dex)


def find_consent_ui(apk: Path) -> tuple[str, str]:
    """(dex entry name, class descriptor) of the SDK's consent dialog class in `apk`; exactly one must exist."""
    found = []
    with zipfile.ZipFile(apk) as z:
        for n in z.namelist():
            if re.fullmatch(r"classes\d*\.dex", n):
                found += [(n, c) for c in dex_classes(z.read(n)) if c.endswith(CONSENT_CLASS)]
    if len(found) != 1:
        raise PatchError(f"the consent dialog class (*{CONSENT_CLASS}) is defined {len(found)} times in {apk.name}, "
                         "expected once (use --no-skip-consent)")
    return found[0]


def legacy_consent_entries(base_apk: Path) -> dict[str, bytes]:
    """{dex name: dex}: the dex defining the consent class, with showConsent answering at once (dexpatch)."""
    from arcane_patcher import dexpatch

    name, consent_ui = find_consent_ui(base_apk)
    with zipfile.ZipFile(base_apk) as z:
        dex = z.read(name)
    try:
        out = dexpatch.patch_consent(dex, consent_ui, json.dumps(CONSENT_STATUS, separators=(",", ":")))
    except dexpatch.DexPatchError as e:
        raise PatchError(f"consent dialog patch: {e} (use --no-skip-consent)") from None
    print(f"{name}: consent dialog not shown (recorded: no personalised ads)")
    return {name: out}




# --- third-party services in the manifest (every variant) -----------------------------------------------------
#
# The client ships analytics, crash reporting, push messaging, advertising / ad mediation and attribution SDKs. None
# of them is the project's, their services are of no use to a build, and the user does not want them: their
# manifest components (activities, services, receivers, providers), their discovery meta-data and the permissions
# only they use are removed by name prefix (patch.strip_manifest), and the collection switches the SDKs read from
# the manifest are set to off for any code path that still reaches them.
THIRD_PARTY_PREFIXES = (
    # analytics, push messaging and the event transport. Firebase itself (its init provider and component registrars)
    # stays: the game's native code needs an initialized app object and aborts without one; with the collection
    # switches below off it collects and sends nothing.
    "com.google.firebase.messaging.", "com.google.firebase.iid.", "com.google.android.gms.measurement.",
    "com.google.android.datatransport.", "backend:com.google.android.datatransport.", "com.google.android.c2dm.",
    # the publisher SDK's own components (package csdk: its push messaging and marketing links)
    "csdk.",
    # advertising, ad mediation and ad networks
    "com.google.android.gms.ads.", "com.applovin.", "com.facebook.ads.", "com.ironsource.", "com.vungle.",
    "com.mbridge.", "com.fyber.", "com.tapjoy.", "com.unity3d.services.", "io.bidmachine.", "com.explorestack.",
    # engagement messaging, attribution, marketing
    "com.appboy.", "com.braze.", "com.singular.", "com.amazonaws.mobileconnectors.pinpoint.",
    # the advertising id and install referrer permissions
    "com.google.android.gms.permission.AD_ID", "com.google.android.finsky.permission.BIND_GET_INSTALL_REFERRER_SERVICE",
    "BIND_GET_INSTALL_REFERRER_SERVICE",
)
COLLECTION_OFF = {
    "firebase_analytics_collection_enabled": "false",
    "firebase_analytics_collection_deactivated": "true",
    "firebase_crashlytics_collection_enabled": "false",
    "firebase_messaging_auto_init_enabled": "false",
    "firebase_performance_collection_enabled": "false",
    "firebase_inapp_messaging_auto_data_collection_enabled": "false",
    "google_analytics_adid_collection_enabled": "false",
    "google_analytics_ssaid_collection_enabled": "false",
    "google_analytics_default_allow_ad_personalization_signals": "false",
    "google_analytics_default_allow_ad_user_data": "false",
    "google_analytics_default_allow_analytics_storage": "false",
    "google_analytics_default_allow_ad_storage": "false",
    "google_analytics_automatic_screen_reporting_enabled": "false",
}


# Analytics upload: the publisher's analytics hands its events to an AWS Kinesis recorder, which stores them on the
# phone and uploads them with its own HTTPS client (measured on the device: it reaches its host where every other
# client of the app is refused by the network security config). The recorder's methods that store and submit records
# return at once (each method's code becomes return-void followed by nops), so nothing is stored or sent.
ANALYTICS_UPLOAD_TITLE = "analytics events neither stored nor uploaded (the Kinesis recorder returns at once)"
_KINESIS = "Lcom/amazonaws/mobileconnectors/kinesis/kinesisrecorder/"
ANALYTICS_UPLOAD_METHODS = (
    f"{_KINESIS}AbstractKinesisRecorder;->submitAllRecords()V",
    f"{_KINESIS}AbstractKinesisRecorder;->saveRecord(Ljava/lang/String;Ljava/lang/String;)V",
    f"{_KINESIS}AbstractKinesisRecorder;->saveRecord([BLjava/lang/String;)V",
    f"{_KINESIS}KinesisRecorder;->saveRecord([BLjava/lang/String;)V",
    f"{_KINESIS}KinesisFirehoseRecorder;->saveRecord([BLjava/lang/String;)V",
)


def return_at_once_edits(dexes: dict[str, bytes], methods: tuple[str, ...]) -> dict[str, list[dict]]:
    """{dex name: edits} making each void method of `methods` return at once: its code becomes return-void followed by
    nops; each method must be defined with code in exactly one dex."""
    from arcane_patcher import dexpatch

    wanted = set(methods)
    codes: dict[str, list[tuple[str, int]]] = {m: [] for m in methods}
    for name, data in sorted(dexes.items()):
        dx = dexpatch.Dex(bytearray(data))
        for m, code in dx.methods_with_code():
            ref = dx.method(m)
            if ref in wanted:
                codes[ref].append((name, code))
    out: dict[str, list[dict]] = {}
    for method in methods:
        found = codes[method]
        if len(found) != 1 or not method.endswith(")V"):
            raise PatchError(f"{method}: defined with code {len(found)} times (expected once, a void method)")
        name, code = found[0]
        original = dexes[name]
        units = struct.unpack_from("<I", original, code + 12)[0]  # insns_size of the code item
        at = code + 16  # its instructions: return-void, then nop for every other unit (the verifier decodes them all)
        patched = bytearray(original)
        patched[at:at + 2 * units] = b"\x0e\x00" + bytes(2 * units - 2)
        out.setdefault(name, []).extend(dex_edits(original, bytes(patched), method.split("->")[1].split("(")[0]
                                                  + " returns at once") or [])
    return out


def manifest_section() -> dict:
    return {"title": "third-party analytics, crash reporting, push and advertising services removed",
            "remove": list(THIRD_PARTY_PREFIXES), "meta_data": dict(COLLECTION_OFF)}


# --- third-party connections (every variant) ----------------------------------------------------------------------
#
# A build reaches its game server and nothing else: no ad network, analytics, attribution, crash reporter, push or
# publisher service (measured on the device before: about 40 remote addresses in a few minutes, from the ad mediation
# SDK and its networks, engagement messaging, analytics uploads, attribution, Firebase, Unity's analytics and the
# publisher SDK). The network security config already stops TLS to other hosts, but not the connections themselves,
# their DNS lookups or the waits for their timeouts. Four parts:
#
# 1. In every dex of the game, a NetGuard check (android/common/java/arcane/netguard) is inserted in front of each call
#    that opens a connection or looks up a host (NET_GUARD_RULES): a host that is not the game server fails at once, as
#    without network (ConnectException / UnknownHostException), so each SDK takes its own error path without a
#    timeout. WebViews load from the network only for a page of the game server. Every call site of these platform
#    APIs is covered, whichever SDK makes it; NET_SDKS names the packages that have them, and an APK with another set
#    (another SDK version) is refused when the rules are written.
# 2. NetGuardProvider, the first provider of the process (the variants' manifest fragments), routes every http / https
#    URL connection of the process through the same check: code that is not in the APK's dex files (Google Play
#    services modules loaded into the process).
# 3. Where the game waits for an answer, it gets the service's answer on the device: the publisher SDK's request
#    methods (sendRequest / downloadIntoFile returning its NetworkResponse) answer at once with what its services
#    answer today (PUBLISHER_ANSWERS; anything else 404). The login waits for the account service's deletion status
#    (DEL_REC_NOT_FOUND): a refused or 404 answer left it waiting until the game's connection expired. The in-game
#    Settings screen waited for the email service, which no longer accepts connections (up to a minute).
#    Settings > EMAIL works on the game server: the SDK's email verification requests (URLs with EMAIL_VERIFICATION,
#    all made by one request method, EMAIL_VERIFICATION_REQUEST) go there instead, same path and query, and so does its
#    PIN request, which the SDK hands to its marketing module as an event (EMAIL_EVENT_METHOD). The game server's
#    address is the asset patch.SERVER_ASSET (android/common/java/arcane/netguard/EmailVerification).
# 4. Unity's own analytics and crash reports, sent by the engine's native code, are switched off in the player
#    settings (UNITY_CONNECT, the "assets" rules). The SDKs' own switches are in the manifest section (COLLECTION_OFF).
# The game's own traffic is native (its websocket, the engine's downloads) and goes to the game server.

NETGUARD = "Larcane/netguard/NetGuard;"
THIRD_PARTY_TITLE = "third-party connections cut: only the game server is reached"


@dataclass(frozen=True)
class GuardRule:
    """Calls matching `call` (the method reference "Lclass;->name(params)") get NetGuard.`check` with the registers of
    `args` (parameter indexes; -1 = the receiver), before the call (after it, for a constructor that must run first)."""
    call: str
    args: tuple[int, ...]
    check: str
    after: bool = False


_ANY = r"L[^;]+;"
NET_GUARD_RULES = (
    GuardRule(r"Ljava/net/URL;->(?:openConnection|openStream|getContent)\(", (-1,), "url(Ljava/net/URL;)V"),
    GuardRule(_ANY + r"->connect\(Ljava/net/SocketAddress;", (0,), "address(Ljava/net/SocketAddress;)V"),
    GuardRule(_ANY + r"->connect\(Ljava/net/InetAddress;I\)", (0,), "inet(Ljava/net/InetAddress;)V"),
    GuardRule(_ANY + r"->createSocket\(Ljava/lang/String;I", (0,), "host(Ljava/lang/String;)V"),
    GuardRule(_ANY + r"->createSocket\(Ljava/net/InetAddress;I", (0,), "inet(Ljava/net/InetAddress;)V"),
    GuardRule(r"L(?:java/net/Socket|javax/net/ssl/SSLSocket);-><init>\(Ljava/lang/String;I", (0,),
              "host(Ljava/lang/String;)V"),
    GuardRule(r"L(?:java/net/Socket|javax/net/ssl/SSLSocket);-><init>\(Ljava/net/InetAddress;I", (0,),
              "inet(Ljava/net/InetAddress;)V"),
    GuardRule(r"Ljava/net/InetAddress;->(?:getByName|getAllByName)\(Ljava/lang/String;\)", (0,),
              "lookup(Ljava/lang/String;)V"),
    GuardRule(_ANY + r"->send\(Ljava/net/DatagramPacket;\)V", (0,), "packet(Ljava/net/DatagramPacket;)V"),
    GuardRule(r"Landroid/webkit/WebView;-><init>\(", (-1,), "webView(Ljava/lang/Object;)V", after=True),
    GuardRule(_ANY + r"->(?:loadUrl|postUrl|loadDataWithBaseURL)\(Ljava/lang/String;", (-1, 0),
              "web(Ljava/lang/Object;Ljava/lang/String;)V"),
    GuardRule(_ANY + r"->loadData\(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;\)V", (-1,),
              "webView(Ljava/lang/Object;)V"),
)
_GUARD_CALL = re.compile("|".join(f"(?P<r{i}>{r.call})" for i, r in enumerate(NET_GUARD_RULES)))
# The packages whose code opens connections (sdk_package of the defining class), each with its SDK: what the rules
# were checked against on a device. The publisher SDK's packages are not named here: they are the top-level package
# "csdk" and the packages of its request methods (publisher_requests).
NET_SDKS = {
    "androidx/media2": "AndroidX Media2 (media sessions)",
    "bo/app": "Braze (its core)",
    "com/amazonaws/http": "AWS SDK (Pinpoint, Kinesis)",
    "com/amazonaws/mobileconnectors": "AWS SDK (Pinpoint, Kinesis)",
    "com/amazonaws/util": "AWS SDK (Pinpoint, Kinesis)",
    "com/applovin/exoplayer2": "AppLovin MAX (ExoPlayer)",
    "com/applovin/impl": "AppLovin MAX",
    "com/applovin/mediation": "AppLovin MAX",
    "com/applovin/sdk": "AppLovin MAX",
    "com/braze/ui": "Braze",
    "com/explorestack/iab": "BidMachine (Explorestack IAB)",
    "com/facebook/ads": "Facebook Audience Network",
    "com/fyber/inneractive": "Fyber / DT Exchange",
    "com/google/android": "Google (Play services, ads, datatransport)",
    "com/google/common": "Guava",
    "com/google/firebase": "Firebase",
    "com/google/gson": "Gson",
    "com/helpshift/chat": "Helpshift",
    "com/helpshift/faq": "Helpshift",
    "com/helpshift/network": "Helpshift",
    "com/helpshift/util": "Helpshift",
    "com/helpshift/views": "Helpshift",
    "com/iab/omid": "IAB Open Measurement",
    "com/ironsource/adapters": "ironSource",
    "com/ironsource/adqualitysdk": "ironSource",
    "com/ironsource/d": "ironSource",
    "com/ironsource/environment": "ironSource",
    "com/ironsource/mediationsdk": "ironSource",
    "com/ironsource/sdk": "ironSource",
    "com/mbridge/msdk": "Mintegral",
    "com/onevcat/uniwebview": "UniWebView (the game's News page: the game server, allowed)",
    "com/safedk/android": "SafeDK (ad review)",
    "com/singular/sdk": "Singular (attribution)",
    "com/tapjoy": "Tapjoy",
    "com/tapjoy/internal": "Tapjoy",
    "com/unity/udp": "Unity Distribution Portal",
    "com/unity3d/services": "Unity Ads",
    "com/vungle/warren": "Vungle / Liftoff",
    "io/bidmachine/core": "BidMachine",
    "io/bidmachine/nativead": "BidMachine",
    "kotlin/io": "Kotlin stdlib (URL.readBytes)",
    "kotlinx/coroutines": "kotlinx.coroutines",
    "okhttp3": "OkHttp",
    "okhttp3/internal": "OkHttp",
}
PUBLISHER_ROOT = "csdk"  # the publisher SDK's top-level package (its push, ads, consent, services)
PUBLISHER_NET_PACKAGES = 4  # of the publisher SDK's packages, those with guarded calls (v29: ads, services, marketing,
# analytics)
GUARDED_CALLS = 341  # v29: guarded call sites in all dex files, after the publisher SDK's requests are answered

# (URL part, HTTP code, body): the publisher services' answers today. The login waits for the account deletion status;
# the personalization service has no tags for the game (its SDK configurations and experiments keep their defaults).
PUBLISHER_ANSWERS = (
    ("/accnt/v1/status", 200,
     '{"status":{"code":2000,"type":null,"errorMessage":null},"data":{"status":"DEL_REC_NOT_FOUND"}}'),
    ("/personalization/", 200,
     '{"status":{"code":404,"errorMessage":"No tag exists for the combination of input parameters"}}'),
)
PUBLISHER_NOT_FOUND = (404, '{"status":404,"error":"Not Found"}')
PUBLISHER_REQUEST_METHODS = 6  # v29: central services (send, download), marketing (send, download), purchases,
# analytics
PUBLISHER_REQUEST_NAMES = ("sendRequest", "downloadIntoFile")
# Settings > EMAIL: the email verification service's URLs hold EMAIL_VERIFICATION; the one request method that sends
# them (name, parameters: method, URL, headers, body, timeout) hands them to EmailVerification.send before its local
# answers, and builds its response from the game server's {HTTP code, body}.
EMAIL_VERIFICATION = "/gevs/v1/"
EMAIL_VERIFICATION_REQUEST = ("sendRequest", "(Ljava/lang/String;Ljava/net/URL;Ljava/util/Map;Ljava/lang/String;J)")
EMAIL_VERIFICATION_CLASS = "Larcane/netguard/EmailVerification;"
EMAIL_SEND = (f"{EMAIL_VERIFICATION_CLASS}->send(Ljava/lang/String;Ljava/net/URL;Ljava/util/Map;Ljava/lang/String;)"
              "[Ljava/lang/Object;")
# The SDK's PIN request is an event for its marketing module (an instance method taking the event's map), which no
# service of ours receives: the method hands the event to EmailVerification.emailEvent, which posts it to the game
# server. Exactly one such method must exist in the publisher SDK.
EMAIL_EVENT_METHOD = ("triggerEmailEvent", "(Ljava/util/Map;)V")
EMAIL_EVENT = f"{EMAIL_VERIFICATION_CLASS}->emailEvent(Ljava/util/Map;)V"
ACC_PUBLIC, ACC_STATIC = 0x1, 0x8


def sdk_package(descriptor: str) -> str:
    """NET_SDKS key of a class ("Lcom/x/y/z/C;" -> "com/x/y"): its first two package levels, three under com/ io/ org/
    net/ me/ (one for a top-level package)."""
    parts = descriptor[1:-1].split("/")[:-1]
    return "/".join(parts[:3] if parts and parts[0] in ("com", "io", "org", "net", "me") else parts[:2])


def _param_words(params: list[str]) -> list[int]:
    """Register offset of each parameter (long / double take two)."""
    out, at = [], 0
    for t in params:
        out.append(at)
        at += 2 if t in ("J", "D") else 1
    return out


def invoke_registers(w, i: int, op: int) -> list[int]:
    """The argument registers of the invoke at w[i] (35c: up to five; 3rc: a range)."""
    if op in range(0x74, 0x79):
        return list(range(w[i + 2], w[i + 2] + (w[i] >> 8)))
    n, g, u = w[i] >> 12, (w[i] >> 8) & 0xF, w[i + 2]
    return [u & 0xF, (u >> 4) & 0xF, (u >> 8) & 0xF, u >> 12, g][:n]


def invoke_static(regs: list[int], method: str):
    """invoke-static of `method` with `regs` (Code): the range form for one register or consecutive ones, else the
    35c form (every register below v16)."""
    from arcane_patcher.dexrewrite import Code

    if regs == list(range(regs[0], regs[0] + len(regs))):
        return Code((0x77 | (len(regs) << 8), 0, regs[0]), (f"method:{method}",))
    if len(regs) <= 5 and all(r < 16 for r in regs):
        r = regs + [0] * (5 - len(regs))
        return Code((0x71 | (len(regs) << 12) | (r[4] << 8), 0, r[0] | (r[1] << 4) | (r[2] << 8) | (r[3] << 12)),
                    (f"method:{method}",))
    raise PatchError(f"registers {regs} for {method}: neither consecutive nor all below v16")


def guard_sites(dx, skip: set[int] = frozenset()) -> list[tuple[str, dict]]:
    """(the defining class's sdk_package, insertion as the rules hold it) of every call of NET_GUARD_RULES in `dx`
    (a dexrewrite.DexFile), except in the code items `skip`."""
    from arcane_patcher.dexrewrite import split_member, split_proto, walk

    invokes = set(range(0x6E, 0x73)) | set(range(0x74, 0x79))
    rule_of: dict[int, GuardRule | None] = {}
    out = []
    for cls, _midx, _flags, code_off in dx.class_methods():
        if not code_off or code_off in skip:
            continue
        w = dx.code_units(code_off)
        for i, op in walk(w):
            if op not in invokes:
                continue
            m = w[i + 1]
            if m not in rule_of:
                hit = _GUARD_CALL.match(dx.method(m))
                rule_of[m] = NET_GUARD_RULES[int(hit.lastgroup[1:])] if hit else None
            rule = rule_of[m]
            if rule is None:
                continue
            static = op in (0x71, 0x77)
            if static and -1 in rule.args:
                continue  # a static helper of the same name: not the platform method
            ref = dx.method(m)
            params, _ = split_proto(split_member(ref)[2])
            offs = _param_words(params)
            regs = invoke_registers(w, i, op)
            base = 0 if static else 1
            args = [regs[0] if a == -1 else regs[base + offs[a]] for a in rule.args]
            code = invoke_static(args, f"{NETGUARD}->{rule.check}")
            size = 3
            original = struct.pack(f"<{size}H", *w[i:i + size])
            name = ref.split("->")[1].split("(")[0]
            out.append((sdk_package(cls), {
                "note": f"{rule.check.split('(')[0]} check {'after' if rule.after else 'before'} "
                        f"{split_member(ref)[0][1:-1].replace('/', '.')}.{name}",
                "code_off": code_off, "at": i, "after": rule.after, "length": size,
                "original_sha256": hashlib.sha256(original).hexdigest(),
                "units": struct.pack(f"<{len(code.units)}H", *code.units).hex(), "refs": list(code.refs)}))
    return out


def publisher_requests(dexes: dict[str, bytes]) -> list[tuple[str, str, int]]:
    """(dex name, method reference, code item offset) of the publisher SDK's request methods: public static
    sendRequest / downloadIntoFile with a java.net.URL parameter, returning a class named NetworkResponse."""
    from arcane_patcher.dexrewrite import DexFile, split_member, split_proto

    found = []
    for name, data in sorted(dexes.items()):
        dx = DexFile(data)
        for _cls, midx, flags, code_off in dx.class_methods():
            if not code_off or flags & (ACC_PUBLIC | ACC_STATIC) != ACC_PUBLIC | ACC_STATIC:
                continue
            ref = dx.method(midx)
            _, mname, proto = split_member(ref)
            params, ret = split_proto(proto)
            if mname in PUBLISHER_REQUEST_NAMES and ret.endswith("/NetworkResponse;") and "Ljava/net/URL;" in params:
                found.append((name, ref, code_off))
    if len(found) != PUBLISHER_REQUEST_METHODS:
        raise PatchError(f"the publisher SDK has {len(found)} request methods, expected {PUBLISHER_REQUEST_METHODS}: "
                         "another SDK version; check each one, then update PUBLISHER_REQUEST_METHODS")
    return found


def response_constructor(dexes: dict[str, bytes], response: str) -> str:
    """The NetworkResponse constructor the answers call: <init>(I[B<T>Ljava/lang/Exception;)V, defined once."""
    from arcane_patcher.dexrewrite import DexFile

    pattern = re.compile(re.escape(response) + r"-><init>\(I\[B(L[^;]+;)Ljava/lang/Exception;\)V")
    found = set()
    for data in dexes.values():
        dx = DexFile(data)
        for cls, midx, _flags, code_off in dx.class_methods():
            if cls == response and code_off and pattern.fullmatch(dx.method(midx)):
                found.add(dx.method(midx))
    if len(found) != 1:
        raise PatchError(f"{response}: {len(found)} constructors (int, byte[], T, Exception), expected one")
    return found.pop()


class _Asm:
    """Assembler for the few instruction forms of the answers (Code with references and labels)."""

    def __init__(self) -> None:
        self.units: list[int] = []
        self.refs: list[str] = []
        self.labels: dict[str, int] = {}
        self.jumps: list[tuple[int, str, int]] = []  # (unit of the instruction, label, its kind)

    def const_string(self, reg: int, text: str) -> None:  # const-string/jumbo: the index may need 32 bits
        self.units += [0x1B | (reg << 8), 0, 0]
        self.refs.append(f"string:{text}")

    def invoke(self, op: int, regs: list[int], method: str) -> None:  # 35c
        r = regs + [0] * (5 - len(regs))
        self.units += [op | (len(regs) << 12) | (r[4] << 8), 0, r[0] | (r[1] << 4) | (r[2] << 8) | (r[3] << 12)]
        self.refs.append(f"method:{method}")

    def move_result(self, reg: int, obj: bool) -> None:
        self.units.append((0x0C if obj else 0x0A) | (reg << 8))

    def const16(self, reg: int, value: int) -> None:
        self.units += [0x13 | (reg << 8), value & 0xFFFF]

    def const4(self, reg: int, value: int) -> None:
        self.units.append(0x12 | (reg << 8) | ((value & 0xF) << 12))

    def aget_object(self, reg: int, array: int, index: int) -> None:
        self.units += [0x46 | (reg << 8), array | (index << 8)]

    def check_cast(self, reg: int, typ: str) -> None:
        self.units += [0x1F | (reg << 8), 0]
        self.refs.append(f"type:{typ}")

    def return_void(self) -> None:
        self.units.append(0x0E)

    def new_instance(self, reg: int, typ: str) -> None:
        self.units += [0x22 | (reg << 8), 0]
        self.refs.append(f"type:{typ}")

    def if_eqz(self, reg: int, label: str) -> None:
        self.jumps.append((len(self.units), label, 0x38))
        self.units += [0x38 | (reg << 8), 0]

    def goto(self, label: str) -> None:
        self.jumps.append((len(self.units), label, 0x29))
        self.units += [0x29, 0]  # goto/16

    def label(self, name: str) -> None:
        self.labels[name] = len(self.units)

    def ret_object(self, reg: int) -> None:
        self.units.append(0x11 | (reg << 8))

    def code(self):
        from arcane_patcher.dexrewrite import Code

        for at, label, _op in self.jumps:
            self.units[at + 1] = (self.labels[label] - at) & 0xFFFF
        return Code(tuple(self.units), tuple(self.refs))


def answer_code(request: str, constructor: str) -> tuple[int, int, int, object]:
    """(registers, ins, outs, Code) of a request method that answers at once: the first PUBLISHER_ANSWERS entry whose
    URL part is in the request's URL gives the HTTP code and body, else PUBLISHER_NOT_FOUND; no headers, no exception.
    The email verification request method (EMAIL_VERIFICATION_REQUEST) first hands an EMAIL_VERIFICATION URL to the
    game server. The response class is named as the method's own return type (dexrewrite.RETURN_TYPE): the rules carry
    no class name of the SDK.

        v5 = url.toString()
        [email verification: if v5.contains(EMAIL_VERIFICATION) -> r = EmailVerification.send(method, url, headers,
         body); v2 = (Integer) r[0], v1 = (byte[]) r[1]; goto response]
        for each answer: if v5.contains(part) -> v0 = body, v2 = code
        v1 = v0.getBytes()
        response: return new NetworkResponse(v2, v1, <empty map | null>, null)
    """
    from arcane_patcher.dexrewrite import split_member, split_proto

    params, _ = split_proto(split_member(request)[2])
    response, _, ctor = split_member(constructor)
    if response != split_ret(request):
        raise PatchError(f"{constructor} does not construct what {request} returns")
    ctor_name = constructor.split("->", 1)[1]
    third = split_proto(ctor)[0][2]
    words = _param_words(params)
    ins = sum(2 if t in ("J", "D") else 1 for t in params)
    url = 6 + words[params.index("Ljava/net/URL;")]
    if url > 15:
        raise PatchError(f"{request}: its URL parameter is beyond v15")
    a = _Asm()
    a.invoke(0x6E, [url], "Ljava/net/URL;->toString()Ljava/lang/String;")
    a.move_result(5, True)
    if is_email_verification_request(request):  # p0 method, p1 URL, p2 headers, p3 body: v6..v9
        a.const_string(0, EMAIL_VERIFICATION)
        a.invoke(0x6E, [5, 0], "Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z")
        a.move_result(0, False)
        a.if_eqz(0, "not_email")
        a.invoke(0x71, [6, 7, 8, 9], EMAIL_SEND)
        a.move_result(0, True)
        a.const4(1, 0)
        a.aget_object(2, 0, 1)
        a.check_cast(2, "Ljava/lang/Integer;")
        a.invoke(0x6E, [2], "Ljava/lang/Integer;->intValue()I")
        a.move_result(2, False)
        a.const4(1, 1)
        a.aget_object(1, 0, 1)
        a.check_cast(1, "[B")
        a.goto("response")
        a.label("not_email")
    for i, (part, status, body) in enumerate(PUBLISHER_ANSWERS):
        a.const_string(0, part)
        a.invoke(0x6E, [5, 0], "Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z")
        a.move_result(0, False)
        a.if_eqz(0, f"next{i}")
        a.const_string(0, body)
        a.const16(2, status)
        a.goto("answer")
        a.label(f"next{i}")
    status, body = PUBLISHER_NOT_FOUND
    a.const_string(0, body)
    a.const16(2, status)
    a.label("answer")
    a.invoke(0x6E, [0], "Ljava/lang/String;->getBytes()[B")
    a.move_result(1, True)
    a.label("response")
    a.new_instance(0, RETURN_TYPE)
    if third == "Ljava/util/Map;":
        a.invoke(0x71, [], "Ljava/util/Collections;->emptyMap()Ljava/util/Map;")
        a.move_result(3, True)
    else:
        a.const4(3, 0)
    a.const4(4, 0)
    a.invoke(0x70, [0, 2, 1, 3, 4], f"{RETURN_TYPE}->{ctor_name}")
    a.ret_object(0)
    return 6 + ins, ins, 5, a.code()


def is_email_verification_request(ref: str) -> bool:
    """True for the request method that sends the email verification requests (EMAIL_VERIFICATION_REQUEST)."""
    from arcane_patcher.dexrewrite import split_member

    _, name, proto = split_member(ref)
    return (name, proto[:proto.rindex(")") + 1]) == EMAIL_VERIFICATION_REQUEST


def email_event_methods(dexes: dict[str, bytes]) -> list[tuple[str, str, int]]:
    """(dex name, method reference, code item offset) of the publisher SDK's EMAIL_EVENT_METHOD (an instance method of
    a class under PUBLISHER_ROOT); exactly one must exist."""
    from arcane_patcher.dexrewrite import DexFile, split_member

    found = []
    for name, data in sorted(dexes.items()):
        dx = DexFile(data)
        for cls, midx, flags, code_off in dx.class_methods():
            if not code_off or flags & ACC_STATIC or not cls.startswith(f"L{PUBLISHER_ROOT}/"):
                continue
            ref = dx.method(midx)
            if split_member(ref)[1:] == EMAIL_EVENT_METHOD:
                found.append((name, ref, code_off))
    if len(found) != 1:
        raise PatchError(f"the publisher SDK has {len(found)} {EMAIL_EVENT_METHOD[0]}{EMAIL_EVENT_METHOD[1]} methods, "
                         "expected 1: another SDK version; find where it requests the email PIN and update "
                         "EMAIL_EVENT_METHOD")
    return found


def email_event_code() -> tuple[int, int, int, object]:
    """(registers, ins, outs, Code) of EMAIL_EVENT_METHOD handing its event (p1, the map) to EmailVerification:

        EmailVerification.emailEvent(p1); return
    """
    a = _Asm()
    a.invoke(0x71, [1], EMAIL_EVENT)
    a.return_void()
    return 2, 2, 1, a.code()


def third_party_section(dexes: dict[str, bytes]) -> dict:
    """The rules' dex set "third_party": per dex file its length and sha256, the publisher SDK's request methods
    replaced by their answers, and a NetGuard check at every call of NET_GUARD_RULES."""
    from arcane_patcher.dexrewrite import DexFile

    requests = publisher_requests(dexes)
    forwarding = [ref for _, ref, _ in requests if is_email_verification_request(ref)]
    if len(forwarding) != 1:
        raise PatchError(f"{len(forwarding)} publisher SDK request methods {''.join(EMAIL_VERIFICATION_REQUEST)}, "
                         "expected 1 (it sends the email verification requests): another SDK version; find the one "
                         f"that sends {EMAIL_VERIFICATION} URLs and update EMAIL_VERIFICATION_REQUEST")
    replace: dict[str, dict[int, dict]] = {}
    publisher = {PUBLISHER_ROOT}

    def replaced(name: str, code_off: int, note: str, registers: int, ins: int, outs: int, code) -> None:
        dx = DexFile(dexes[name])
        old = dx.data[code_off:dx.code_item_end(code_off)]
        replace.setdefault(name, {})[code_off] = {
            "note": note, "code_off": code_off, "length": len(old), "original_sha256": hashlib.sha256(old).hexdigest(),
            "registers": registers, "ins": ins, "outs": outs,
            "units": struct.pack(f"<{len(code.units)}H", *code.units).hex(), "refs": list(code.refs)}

    for name, ref, code_off in requests:
        response = split_ret(ref)
        method = ref.split("->")[1].split("(")[0]
        note = (f"{method} sends the email verification requests to the game server, answers the others on the device"
                if is_email_verification_request(ref) else f"{method} answers on the device")
        replaced(name, code_off, note, *answer_code(ref, response_constructor(dexes, response)))
        publisher.add(sdk_package(ref.split("->")[0]))
    [(name, ref, code_off)] = email_event_methods(dexes)
    replaced(name, code_off, f"{EMAIL_EVENT_METHOD[0]} hands the email PIN request to the game server",
             *email_event_code())
    files, packages = {}, {}
    for name, data in sorted(dexes.items(), key=lambda kv: _dex_order(kv[0])):
        dx = DexFile(data)
        sites = guard_sites(dx, set(replace.get(name, {})))
        for package, _ in sites:
            packages[package] = packages.get(package, 0) + 1
        if not sites and name not in replace:
            continue
        files[name] = {"length": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                       "insert": [s for _, s in sites],
                       "replace": [replace[name][o] for o in sorted(replace.get(name, {}))]}
    is_publisher = [p for p in packages if p in publisher or p.split("/")[0] == PUBLISHER_ROOT]
    others = set(packages) - set(is_publisher)
    if others != set(NET_SDKS) or len(is_publisher) != PUBLISHER_NET_PACKAGES:
        raise PatchError(
            "the packages that open connections are not the ones the rules were checked with (another app version): "
            f"new {sorted(others - set(NET_SDKS))}, gone {sorted(set(NET_SDKS) - others)}, publisher SDK packages "
            f"{len(is_publisher)} (expected {PUBLISHER_NET_PACKAGES}). Find out what each new one contacts and whether "
            "the game waits for its answer (answer it on the device, as PUBLISHER_ANSWERS), verify on a device, then "
            "update NET_SDKS")
    total = sum(packages.values())
    if total != GUARDED_CALLS:
        raise PatchError(f"{total} calls to guard, expected {GUARDED_CALLS}: another app version; check them, then "
                         "update GUARDED_CALLS")
    print(f"third-party connections: {len(requests)} publisher SDK requests answered on the device (its email "
          f"verification sent to the game server), {total} network calls guarded in {len(packages)} packages")
    return {"title": THIRD_PARTY_TITLE, "code": files}


def split_ret(ref: str) -> str:
    return ref[ref.rindex(")") + 1:]


def _dex_order(name: str) -> int:
    return int(name[len("classes"):-len(".dex")] or 1)


# Unity's own services: the engine's analytics and crash reports go out from native code, past NetGuard (measured on
# the device: its configuration and event hosts stayed connected). They are switched off where the build turned them
# on: the UnityConnectSettings object of the player settings (assets/bin/Data/globalgamemanagers: Unity services,
# crash reporting, Analytics enabled and initialized on startup; Unity's scripting reference: with
# Analytics.initializeOnStartup false, Unity does not initialize Analytics). The object is matched byte for byte as the
# client has it and rewritten with the same length.
UNITY_SETTINGS_ENTRY = "assets/bin/Data/globalgamemanagers"
UNITY_CONNECT = {  # the client's UnityConnectSettings, in field order
    "enabled": True, "test_mode": False,
    "event_old_url": "https://api.uca.cloud.unity3d.com/v1/events", "event_url": "https://cdp.cloud.unity3d.com/v1/events",
    "config_url": "https://config.uca.cloud.unity3d.com", "dashboard_url": "https://dashboard.unity3d.com",
    "test_init_mode": 0, "crash_url": "https://perf-events.cloud.unity3d.com", "crash_enabled": True, "crash_log_buffer": 30,
    "purchasing_enabled": False, "purchasing_test": False,
    "analytics_enabled": True, "analytics_test": True, "analytics_on_startup": True, "analytics_core_stats": False,
    "ads_enabled": False, "ads_on_startup": True, "ads_test": False, "ads_game_id": "", "performance_enabled": False,
}
UNITY_CONNECT_OFF = {"enabled": False, "crash_enabled": False, "analytics_enabled": False, "analytics_on_startup": False}
UNITY_SERVICES_TITLE = "Unity's analytics and crash reports off (player settings)"


def unity_connect_bytes(v: dict) -> bytes:
    """UnityConnectSettings as Unity 2020.3 serializes it (bools 1 byte, strings length + UTF-8, 4-byte alignment after
    each string and each group of bools)."""
    def string(s: str) -> bytes:
        b = struct.pack("<I", len(s.encode())) + s.encode()
        return b + b"\0" * (-len(b) % 4)

    def bools(*xs: bool) -> bytes:
        b = bytes(map(int, xs))
        return b + b"\0" * (-len(b) % 4)

    return (bools(v["enabled"], v["test_mode"]) + string(v["event_old_url"]) + string(v["event_url"])
            + string(v["config_url"]) + string(v["dashboard_url"]) + struct.pack("<i", v["test_init_mode"])
            + string(v["crash_url"]) + bools(v["crash_enabled"]) + struct.pack("<i", v["crash_log_buffer"])
            + bools(v["purchasing_enabled"], v["purchasing_test"])
            + bools(v["analytics_enabled"], v["analytics_test"], v["analytics_on_startup"], v["analytics_core_stats"])
            + bools(v["ads_enabled"], v["ads_on_startup"], v["ads_test"]) + string(v["ads_game_id"])
            + bools(v["performance_enabled"]))


def unity_services_edits(data: bytes) -> list[dict]:
    """The byte edits switching Unity's services off in globalgamemanagers (the object must occur exactly once)."""
    old = unity_connect_bytes(UNITY_CONNECT)
    if data.count(old) != 1:
        raise PatchError(f"UnityConnectSettings in {UNITY_SETTINGS_ENTRY} is not the client's (found "
                         f"{data.count(old)} times): another Unity build; read its settings and update UNITY_CONNECT")
    at = data.index(old)
    patched = data[:at] + unity_connect_bytes({**UNITY_CONNECT, **UNITY_CONNECT_OFF}) + data[at + len(old):]
    return byte_edits(data, patched, "Unity services off")


# --- writing the rules --------------------------------------------------------------------------------------------

# option sets of a build (the rules' "lib" keys): ClientBuild field -> rules key
LIB_SETS = {"local_battles": "local_battles", "guest_login": "guest_login", "ad_rewards": "ad_rewards",
            "rate_prompt": "rate_prompt", "store_timers": "store_timers", "redeem_code": "redeem_code",
            "publisher_services": "publisher_services", "squad_count": "squad_count",
            "exchange_packs": "exchange_packs", "inbox_claim_all": "inbox_claim_all", "name_filter": "name_filter"}
LIB_TITLES = {"local_battles": "local multiplayer battles", "guest_login": "guest login (no sign-in popup)",
              "ad_rewards": "ad rewards (no rewarded video)", "rate_prompt": "rate-now prompt (never shown)",
              "store_timers": "store timers (store cards count down)",
              "redeem_code": "Settings' redeem code row (shown)",
              "publisher_services": "no waiting for the publisher's store services (catalog, products)",
              "squad_count": "squad count (a unit of two required categories)",
              "exchange_packs": "exchange packs (bought from the details popup)",
              "inbox_claim_all": "inbox CLAIM ALL button", "name_filter": "characters page name filter"}


def edit(note: str, offset: int, original: bytes, new: bytes) -> dict:
    """One byte edit as the rules hold it: the original bytes only as their length and sha256 (the patch file carries
    no bytes of the game), the new bytes in full (the project's own code / data)."""
    if len(original) != len(new):
        raise PatchError(f"{note} @ {offset:#x}: patch and original differ in length")
    return {"note": note, "offset": offset, "length": len(new), "original_sha256": hashlib.sha256(original).hexdigest(),
            "new": new.hex()}


def lib_edits(patch_sets: dict[str, list[Patch]], so: bytes) -> list[dict]:
    """The byte edits of `patch_sets` on the game library `so` (whose original bytes are hashed)."""
    out = []
    for name, patches in patch_sets.items():
        for offset, items in patches:
            new = words_bytes(offset, items)
            if offset + len(new) > len(so):
                raise PatchError(f"{name} @ {offset:#x}: beyond the end of {GAME_LIB}")
            out.append(edit(name, offset, so[offset:offset + len(new)], new))
    return out


def byte_edits(original: bytes, patched: bytes, note: str, start: int = 0) -> list[dict]:
    """The changed runs of `patched` from `start` on; each run holds changed bytes only, so the rules carry none of the
    file's own bytes."""
    if len(original) != len(patched):
        raise PatchError("byte edits must keep the file's length")
    runs: list[list[int]] = []
    for i in range(start, len(original)):
        if original[i] != patched[i]:
            if runs and runs[-1][1] == i:
                runs[-1][1] = i + 1
            else:
                runs.append([i, i + 1])
    return [edit(note, a, original[a:b], patched[a:b]) for a, b in runs]


def dex_edits(original: bytes, patched: bytes, note: str) -> list[dict]:
    """byte_edits after the dex header's checksum and signature (the patcher recomputes those)."""
    return byte_edits(original, patched, note, 32)


def base_apk_bytes(apk: Path) -> bytes:
    """The base APK of a single APK or a split bundle."""
    with zipfile.ZipFile(apk) as z:
        names = z.namelist()
        if "base.apk" in names:
            return z.read("base.apk")
    return Path(apk).read_bytes()


def generate(apk: Path) -> dict:
    """The rules of the client build `apk` holds (its game library's build-id must be one of CLIENT_BUILDS)."""
    import io

    from arcane_patcher import dexpatch

    base = base_apk_bytes(apk)
    so = None
    with zipfile.ZipFile(io.BytesIO(base)) as z:
        if GAME_LIB in z.namelist():
            so = z.read(GAME_LIB)
    if so is None:  # a split bundle: the arm64 split
        with zipfile.ZipFile(apk) as outer:
            for m in sorted(n for n in outer.namelist() if n.endswith(".apk")):
                with zipfile.ZipFile(io.BytesIO(outer.read(m))) as split:
                    if GAME_LIB in split.namelist():
                        so = split.read(GAME_LIB)
                        break
    if so is None:
        raise PatchError(f"{apk}: no {GAME_LIB}")
    build_id = elf_build_id(so) or b""
    build = CLIENT_BUILDS.get(build_id)
    if build is None:
        raise PatchError(f"no patch definitions for build-id {build_id.hex()}")
    rules: dict = {"format": RULES_FORMAT, "license": RULES_LICENSE, "client": build.name, "build_id": build_id.hex(),
                   "game_lib": GAME_LIB,
                   "lib": {}, "dex": {}, "manifest": manifest_section()}
    for field, key in LIB_SETS.items():
        rules["lib"][key] = {"title": LIB_TITLES[key], "edits": lib_edits(getattr(build, field), so)}
    with zipfile.ZipFile(io.BytesIO(base)) as z:
        found = [(n, c) for n in z.namelist() if re.fullmatch(r"classes\d*\.dex", n)
                 for c in dex_classes(z.read(n)) if c.endswith(CONSENT_CLASS)]
        if len(found) != 1:
            raise PatchError(f"the consent dialog class is defined {len(found)} times, expected once")
        name, consent_ui = found[0]
        dex = z.read(name)
    patched = dexpatch.patch_consent(dex, consent_ui, json.dumps(CONSENT_STATUS, separators=(",", ":")))
    rules["dex"]["consent"] = {
        "title": "consent dialog not shown (recorded: no personalised ads; no age or terms answered)",
        "files": {name: dex_edits(dex, patched, "consent dialog: showConsent reports at once")}}
    with zipfile.ZipFile(io.BytesIO(base)) as z:
        dexes = {n: z.read(n) for n in z.namelist() if re.fullmatch(r"classes\d*\.dex", n)}
    rules["dex"]["analytics_upload"] = {"title": ANALYTICS_UPLOAD_TITLE,
                                        "files": return_at_once_edits(dexes, ANALYTICS_UPLOAD_METHODS)}
    rules["dex"]["third_party"] = third_party_section(dexes)
    check_disjoint(rules["dex"])
    with zipfile.ZipFile(io.BytesIO(base)) as z:
        settings = z.read(UNITY_SETTINGS_ENTRY)
    rules["assets"] = {"unity_services": {"title": UNITY_SERVICES_TITLE,
                                          "files": {UNITY_SETTINGS_ENTRY: unity_services_edits(settings)}}}
    rules["screens"] = json.loads(SCREENS.read_text(encoding="utf-8"))
    return rules


def check_disjoint(dex_sets: dict) -> None:
    """The code edits (inserted at an instruction, replaced code items) touch no byte that a byte-edit set changes:
    the byte edits apply first, in place, and the code edits check their sites' original bytes after them."""
    changed: dict[str, list[tuple[int, int]]] = {}
    for rule in dex_sets.values():
        for entry, edits in rule.get("files", {}).items():
            changed.setdefault(entry, []).extend((e["offset"], e["offset"] + e["length"]) for e in edits)
    for rule in dex_sets.values():
        for entry, spec in rule.get("code", {}).items():
            sites = [(r["code_off"], r["code_off"] + r["length"]) for r in spec["replace"]]
            sites += [(s["code_off"] + 16 + 2 * s["at"], s["code_off"] + 16 + 2 * (s["at"] + s["length"]))
                      for s in spec["insert"]]
            for a, b in sites:
                for c, d in changed.get(entry, ()):
                    if a < d and c < b:
                        raise PatchError(f"{entry} @ {a:#x}: a code edit overlaps a byte edit")


def rules_text(rules: dict) -> str:
    return json.dumps(rules, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m arcane_patcher.rulesgen", description=__doc__.split("\n\n")[0])
    ap.add_argument("--apk", type=Path, required=True, help="the client APK (or split bundle) the rules are for")
    ap.add_argument("--out", type=Path, default=RULES_DIR, help=f"directory (default {RULES_DIR})")
    a = ap.parse_args(argv)
    rules = generate(a.apk)
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f"{rules['build_id']}.json"
    path.write_text(rules_text(rules), encoding="utf-8")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
