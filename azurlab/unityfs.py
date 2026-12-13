"""UnityFS header reading and splitting of concatenated bundles.

A YooAsset `.r` file in this game is one or more complete UnityFS archives
written back to back (small UI/shared bundles are packed together).  Each
header's 64-bit `size` field is the length of that archive only, so the file
is split by stepping `size` bytes from each `UnityFS\\0` signature.  A file
that does not end exactly on an archive boundary is reported, not guessed.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

SIGNATURE = b"UnityFS\0"

FLAG_COMPRESSION_MASK = 0x3F
FLAG_BLOCKS_AND_DIR_COMBINED = 0x40
FLAG_BLOCKINFO_AT_END = 0x80
FLAG_BLOCKINFO_PADDING = 0x200
FLAG_UNITYCN = 0x400
FLAG_UNITYCN_2 = 0x1000


@dataclass(frozen=True)
class Header:
    offset: int
    format_version: int
    player_version: str
    engine_version: str
    size: int
    compressed_blocks_info: int
    uncompressed_blocks_info: int
    flags: int
    header_end: int  # absolute offset just after the flags field

    @property
    def unitycn(self) -> bool:
        return bool(self.flags & (FLAG_UNITYCN | FLAG_UNITYCN_2))

    @property
    def compression(self) -> int:
        return self.flags & FLAG_COMPRESSION_MASK


def read_header(buf: bytes | memoryview, offset: int = 0) -> Header:
    b = bytes(buf[offset:offset + 256])
    if not b.startswith(SIGNATURE):
        raise ValueError(f"no UnityFS signature at {offset:#x}: {b[:16]!r}")
    p = len(SIGNATURE)
    (fmt,) = struct.unpack_from(">I", b, p)
    p += 4
    e = b.index(b"\0", p)
    player = b[p:e].decode("ascii", "replace")
    p = e + 1
    e = b.index(b"\0", p)
    engine = b[p:e].decode("ascii", "replace")
    p = e + 1
    size, csz, usz, flags = struct.unpack_from(">qIII", b, p)
    p += 20
    return Header(offset, fmt, player, engine, size, csz, usz, flags, offset + p)


def split(buf: bytes) -> list[Header]:
    """Return the headers of every archive in a concatenated `.r` buffer."""
    out: list[Header] = []
    p = 0
    n = len(buf)
    while p < n:
        h = read_header(buf, p)
        if h.size <= 0 or p + h.size > n:
            raise ValueError(f"archive at {p:#x} claims size {h.size} past file end {n}")
        out.append(h)
        p += h.size
    return out
