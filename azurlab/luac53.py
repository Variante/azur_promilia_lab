"""Read stock Lua 5.3 bytecode (the shipped `.luac` chunks) without a decompiler.

    python -m azurlab.luac53 exports/raw/lua/configShell/chs/fish_pond_shell.luac [--code]

The client ships Lua 5.3 chunks (`1B 4C 75 61 53 00`, int 4, size_t 8,
instruction 4, lua_Integer 8, lua_Number 8), unmodified from `ldump.c`, so
`lundump.c` is the whole spec: header, upvalue count, then a function
prototype tree of (source, line range, params, vararg, maxstack, code,
constants, upvalues, nested protos, debug info).  This module undumps the tree
and gives constants plus a register-level listing; that is enough to read data
chunks whose body is table constructors (`NEWTABLE`/`SETTABLE`/`SETLIST` over
`LOADK`) without a full decompiler.  Evidence tier: `exact` (byte layout of
the installed chunk).
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

HEADER = b"\x1bLuaS\x00\x19\x93\r\n\x1a\n\x04\x08\x04\x08\x08"

OPS = ("MOVE LOADK LOADKX LOADBOOL LOADNIL GETUPVAL GETTABUP GETTABLE SETTABUP SETUPVAL SETTABLE "
       "NEWTABLE SELF ADD SUB MUL MOD POW DIV IDIV BAND BOR BXOR SHL SHR UNM BNOT NOT LEN CONCAT JMP "
       "EQ LT LE TEST TESTSET CALL TAILCALL RETURN FORLOOP FORPREP TFORCALL TFORLOOP SETLIST CLOSURE "
       "VARARG EXTRAARG").split()


@dataclass
class Proto:
    source: str | None
    line: int
    last_line: int
    params: int
    vararg: int
    stack: int
    code: list = field(default_factory=list)
    consts: list = field(default_factory=list)
    upvals: list = field(default_factory=list)
    protos: list = field(default_factory=list)
    lineinfo: list = field(default_factory=list)
    locals: list = field(default_factory=list)
    upnames: list = field(default_factory=list)


class _R:
    def __init__(self, b):
        self.b, self.i = b, 0

    def u8(self):
        self.i += 1
        return self.b[self.i - 1]

    def int(self):
        self.i += 4
        return struct.unpack_from("<i", self.b, self.i - 4)[0]

    def size(self):
        self.i += 8
        return struct.unpack_from("<Q", self.b, self.i - 8)[0]

    def str(self):
        n = self.u8()
        if n == 0xFF:
            n = self.size()
        if n == 0:
            return None
        s = self.b[self.i:self.i + n - 1]
        self.i += n - 1
        try:
            return s.decode("utf-8")
        except UnicodeDecodeError:
            return s

    def proto(self, parent_source):
        src = self.str() or parent_source
        p = Proto(src, self.int(), self.int(), self.u8(), self.u8(), self.u8())
        n = self.int()
        p.code = list(struct.unpack_from(f"<{n}I", self.b, self.i)); self.i += 4 * n
        for _ in range(self.int()):
            t = self.u8()
            if t == 0:
                p.consts.append(None)
            elif t == 1:
                p.consts.append(bool(self.u8()))
            elif t == 3:
                p.consts.append(struct.unpack_from("<d", self.b, self.i)[0]); self.i += 8
            elif t == 0x13:
                p.consts.append(struct.unpack_from("<q", self.b, self.i)[0]); self.i += 8
            elif t in (4, 0x14):
                p.consts.append(self.str())
            else:
                raise ValueError(f"constant tag {t:#x} at {self.i:#x}")
        p.upvals = [(self.u8(), self.u8()) for _ in range(self.int())]
        p.protos = [self.proto(src) for _ in range(self.int())]
        n = self.int()
        p.lineinfo = list(struct.unpack_from(f"<{n}i", self.b, self.i)); self.i += 4 * n
        p.locals = [(self.str(), self.int(), self.int()) for _ in range(self.int())]
        p.upnames = [self.str() for _ in range(self.int())]
        return p


def undump(data: bytes) -> Proto:
    if not data.startswith(HEADER):
        raise ValueError("not a stock Lua 5.3 chunk")
    r = _R(data)
    r.i = len(HEADER)
    if struct.unpack_from("<q", data, r.i)[0] != 0x5678 or struct.unpack_from("<d", data, r.i + 8)[0] != 370.5:
        raise ValueError("Lua 5.3 integer/number check failed")
    r.i += 16
    r.u8()  # main upvalue count
    p = r.proto(None)
    if r.i != len(data):
        raise ValueError(f"{len(data) - r.i} trailing bytes")
    return p


def decode(ins):
    op = ins & 0x3F
    a = (ins >> 6) & 0xFF
    c = (ins >> 14) & 0x1FF
    b = (ins >> 23) & 0x1FF
    bx = ins >> 14
    return OPS[op] if op < len(OPS) else f"OP{op}", a, b, c, bx, bx - 131071


def rk(p, x):
    return repr(p.consts[x & 0xFF]) if x & 0x100 else f"r{x}"


def listing(p: Proto, depth=0):
    pad = "  " * depth
    yield f"{pad}function <{p.source}:{p.line}-{p.last_line}> params {p.params} consts {len(p.consts)} " \
          f"protos {len(p.protos)} upvals {p.upnames}"
    for pc, ins in enumerate(p.code):
        op, a, b, c, bx, sbx = decode(ins)
        if op in ("LOADK",):
            arg = f"r{a} = {p.consts[bx]!r}"
        elif op in ("GETTABUP",):
            arg = f"r{a} = up{b}[{rk(p, c)}]"
        elif op in ("SETTABUP",):
            arg = f"up{a}[{rk(p, b)}] = {rk(p, c)}"
        elif op in ("GETTABLE", "SELF"):
            arg = f"r{a} = r{b}[{rk(p, c)}]"
        elif op == "SETTABLE":
            arg = f"r{a}[{rk(p, b)}] = {rk(p, c)}"
        elif op in ("JMP", "FORLOOP", "FORPREP", "TFORLOOP"):
            arg = f"a{a} -> {pc + 1 + sbx}"
        elif op == "CLOSURE":
            arg = f"r{a} = proto{bx}"
        else:
            arg = f"a{a} b{b} c{c}"
        yield f"{pad}  {pc:4d} {op:9s} {arg}"
    for i, q in enumerate(p.protos):
        yield f"{pad}proto{i}:"
        yield from listing(q, depth + 1)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chunk", type=Path)
    ap.add_argument("--code", action="store_true", help="full listing (default: constants only)")
    a = ap.parse_args(argv)
    p = undump(a.chunk.read_bytes())
    if a.code:
        print("\n".join(listing(p)))
    else:
        def walk(q, path="main"):
            print(f"{path}: {q.consts}")
            for i, s in enumerate(q.protos):
                walk(s, f"{path}.{i}")
        walk(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
