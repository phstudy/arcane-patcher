/*
 * SPDX-License-Identifier: GPL-3.0-only WITH AdditionRef-arcane-client-linking
 * Copyright (C) the arcane-patcher contributors
 *
 * This file is part of arcane-patcher: free software under the GNU General Public License version 3 only, with the
 * additional permission (GPL section 7) in LICENSES/AdditionRef-arcane-client-linking.txt: this Program, or any
 * covered work, may be linked or combined with the game client it is applied to. That permission grants no rights to
 * the game client itself, which belongs to its owners; this project does not distribute it.
 */
package arcane.content;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.zip.DataFormatException;
import java.util.zip.Deflater;
import java.util.zip.Inflater;

/**
 * The server's fixes to bugs in the game's battle script, applied to the phone's own gamedata. A server that hands
 * out no client files sends its gamedata as a delta that keeps the original script (GamedataDelta), so it carries
 * none of it; the fixes come as their own list (GET /gamedata/{version}/battle-script-fixes.txt):
 *
 *   arcane-battle-script-fixes 1
 *   field N              the StaticGamedata field that holds the script (a [ubyte] vector)
 *   fix NAME
 *   find TEXT            one line each: TEXT appears once in the script and is replaced
 *   replace TEXT
 *   ...
 *
 * The script is "//$sz" + u32 LE uncompressed length + a zlib stream; the fixed one, compressed at level 9, is
 * written over the original in its own slot (smaller than the original), so nothing else in the gamedata moves: the
 * same place the server writes its own fixed script. A list that does not match (a snippet found other than once,
 * a script that does not fit, an unknown format) leaves the gamedata as it is: all fixes or none.
 * Plain Java: tests run it on a desktop JVM.
 */
public final class ScriptFixes {
    static final String HEADER = "arcane-battle-script-fixes 1";
    private static final byte[] MAGIC = {'/', '/', '$', 's', 'z'};

    private ScriptFixes() {}

    /** `gamedata` with the fixed script in its slot, or `gamedata` itself when the list does not apply. */
    public static byte[] apply(byte[] gamedata, byte[] list) {
        try {
            return applyOrThrow(gamedata, list);
        } catch (IllegalArgumentException e) {
            return gamedata;
        }
    }

    static byte[] applyOrThrow(byte[] gamedata, byte[] list) {
        String[] lines = new String(list, StandardCharsets.UTF_8).split("\n", -1);
        if (lines.length < 2 || !lines[0].equals(HEADER) || !lines[1].startsWith("field ")) {
            throw new IllegalArgumentException("not a battle script fix list");
        }
        int field = Integer.parseInt(lines[1].substring(6).trim());
        List<String[]> fixes = new ArrayList<>();
        for (int i = 2; i + 2 < lines.length; i += 3) {
            if (!lines[i].startsWith("fix ") || !lines[i + 1].startsWith("find ") || !lines[i + 2].startsWith("replace ")) {
                throw new IllegalArgumentException("malformed fix at line " + (i + 1));
            }
            fixes.add(new String[] {lines[i + 1].substring(5), lines[i + 2].substring(8)});
        }
        ByteBuffer b = ByteBuffer.wrap(gamedata).order(ByteOrder.LITTLE_ENDIAN);
        int vec = vector(b, field);
        int size = b.getInt(vec);
        byte[] raw = Arrays.copyOfRange(gamedata, vec + 4, vec + 4 + size);
        String js = decode(raw);
        for (String[] f : fixes) {
            int at = js.indexOf(f[0]);
            if (at < 0 || js.indexOf(f[0], at + 1) >= 0) throw new IllegalArgumentException("a snippet is not found once");
            js = js.substring(0, at) + f[1] + js.substring(at + f[0].length());
        }
        byte[] fixed = encode(js);
        if (fixed.length > size) throw new IllegalArgumentException("the fixed script does not fit its slot");
        byte[] out = gamedata.clone();
        ByteBuffer.wrap(out).order(ByteOrder.LITTLE_ENDIAN).putInt(vec, fixed.length);
        System.arraycopy(fixed, 0, out, vec + 4, fixed.length);
        return out;
    }

    /** The offset of the [ubyte] vector the root table's field `field` refers to (its u32 length first). */
    static int vector(ByteBuffer b, int field) {
        int table = b.getInt(0);
        int vtable = table - b.getInt(table);
        int vtableSize = b.getShort(vtable) & 0xFFFF;
        int slot = 4 + 2 * field;
        if (slot + 2 > vtableSize) throw new IllegalArgumentException("the gamedata has no field " + field);
        int fieldOffset = b.getShort(vtable + slot) & 0xFFFF;
        if (fieldOffset == 0) throw new IllegalArgumentException("the gamedata has no field " + field);
        int pos = table + fieldOffset;
        int vec = pos + b.getInt(pos);
        if (vec < 0 || vec + 4 > b.limit() || vec + 4 + (long) b.getInt(vec) > b.limit()) {
            throw new IllegalArgumentException("field " + field + " is out of range");
        }
        return vec;
    }

    static String decode(byte[] raw) {
        if (raw.length < 9 || !Arrays.equals(Arrays.copyOf(raw, 5), MAGIC)) {
            throw new IllegalArgumentException("not a battle script");
        }
        int length = ByteBuffer.wrap(raw, 5, 4).order(ByteOrder.LITTLE_ENDIAN).getInt();
        Inflater inf = new Inflater();
        try {
            inf.setInput(raw, 9, raw.length - 9);
            byte[] js = new byte[length];
            int n = 0;
            while (n < length && !inf.finished()) {
                int k = inf.inflate(js, n, length - n);
                if (k == 0 && (inf.needsInput() || inf.needsDictionary())) break;
                n += k;
            }
            if (n != length) throw new IllegalArgumentException("the battle script's length does not match");
            return new String(js, StandardCharsets.UTF_8);
        } catch (DataFormatException e) {
            throw new IllegalArgumentException("the battle script does not inflate");
        } finally {
            inf.end();
        }
    }

    static byte[] encode(String js) {
        byte[] plain = js.getBytes(StandardCharsets.UTF_8);
        ByteArrayOutputStream out = new ByteArrayOutputStream(plain.length / 4);
        out.write(MAGIC, 0, MAGIC.length);
        out.write(ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt(plain.length).array(), 0, 4);
        Deflater def = new Deflater(9);
        try {
            def.setInput(plain);
            def.finish();
            byte[] buf = new byte[64 << 10];
            while (!def.finished()) out.write(buf, 0, def.deflate(buf));
        } finally {
            def.end();
        }
        return out.toByteArray();
    }
}
