"""Readers for the game's non-Unity payload formats (raw_* YooAsset packages).

Every reader takes the bytes of one installed `.r` payload (or the byte range
the manifest gives for it) and returns plain data.  No reader writes files;
`extract.py` owns output.

Formats
-------
MMap container  (Config/VString/*.bytes, Config/NewTableMMap/table_data.bytes)
    u32 version = 1, u32 key-block length = 4112, an AES-256-CBC/PKCS7 key
    block [8, 0x1018) that decrypts to a 4096-byte seed, then the body.  Body
    byte at absolute file position p is XORed with
    ``seed[(p + seed[(p >> 12) & 0xFF]) & 0xFFF]``.  All MMap files share the
    same encrypted key block, so one seed decrypts all of them.

String pool  (Config/VString/vstring.bytes, MMap)
    hash section at 0x1018 (u32 total, start, bucket index, bucket body,
    bucket count), then the string section (u32 total, start, offsets,
    strings, count; u32[count] absolute offsets; string = i32 length, -1 for
    null, + UTF-8).  Ids start at 1.  Every table string cell is an id here.

Table data  (Config/NewTableMMap/table_data.bytes, MMap)
    index at 0x1018: language-neutral section (u32 n, n x (u32 len, name,
    u32 offset)), then u32 language count and one section per language.
    Table at offset: u32 total, ``LRGB1001``, big-endian u32 columns, rows+3,
    fingerprint length, comment/type/name header-row lengths; header rows are
    cell lists (0x16 u8 / 0x26 u16BE / 0x36 u32BE length + UTF-8); then u32
    row width, u32 key-list bytes, keys, rows.  Cells: int/bool i32,
    float f32, long i64, string u32 string-pool id.  Language tables have two
    columns stored as (i64 key, u32 string id) rows.

Raw blob  (raw_nostreaming / raw_streaming configs and Lua)
    whole file XOR 0x40.  JSON configs decode to text directly.  Lua files
    are a 128-byte RSA-1024/SHA1 signature (XLua SignatureFile) followed by
    Lua 5.3 bytecode (``\\x1bLua``).

The key material (AES key/IV of the MMap key block, XOR 0x40) comes from the
open-source readers credited in METHOD.md "Raw package formats"; the lab checks
it by decoding installed files, not by locating it in the binary.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

MMAP_HEADER = bytes.fromhex("0100000010100000")
MMAP_BODY = 0x1018
MMAP_AES_KEY = bytes.fromhex("c622794f63860f3c6e18132e2f08892aff235ae89110595c1f1e3092c81cf297")
MMAP_AES_IV = bytes.fromhex("9774562a1898c9f71b4a3a0af29edfeb")
RAW_XOR = 0x40
LUA_SIG_LEN = 128


# ---------------------------------------------------------------- MMap

def is_mmap(buf) -> bool:
    return len(buf) > MMAP_BODY and bytes(buf[:8]) == MMAP_HEADER


def mmap_seed(buf) -> np.ndarray:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad
    if not is_mmap(buf):
        raise ValueError("not an MMap container")
    seed = unpad(AES.new(MMAP_AES_KEY, AES.MODE_CBC, MMAP_AES_IV).decrypt(bytes(buf[8:MMAP_BODY])), 16)
    if len(seed) != 4096:
        raise ValueError(f"MMap seed length {len(seed)} != 4096")
    return np.frombuffer(seed, np.uint8)


def mmap_decode(buf) -> bytes:
    """Decrypted copy of a whole MMap file (header and key block kept as is)."""
    seed = mmap_seed(buf)
    out = np.frombuffer(bytes(buf), np.uint8).copy()
    step = 1 << 24
    for lo in range(MMAP_BODY, len(out), step):
        p = np.arange(lo, min(lo + step, len(out)), dtype=np.int64)
        out[lo:lo + len(p)] ^= seed[(p + seed[(p >> 12) & 0xFF]) & 0xFFF]
    return out.tobytes()


# ---------------------------------------------------------------- string pool

class StringPool:
    def __init__(self, data: bytes):
        u32 = lambda o: struct.unpack_from("<I", data, o)[0]
        h_total, h_start, h_index, h_body, n_buckets = struct.unpack_from("<5I", data, MMAP_BODY)
        if h_start != MMAP_BODY or h_index != h_start + 24 or h_body != h_index + 4 * n_buckets:
            raise ValueError("string pool hash section does not match")
        s = MMAP_BODY + h_total
        total, start, offsets, strings, count = struct.unpack_from("<5I", data, s)
        if start != s or offsets != s + 20 or strings != offsets + 4 * count or s + total != len(data):
            raise ValueError("string pool string section does not match")
        self.data, self.count = data, count
        self.offsets = np.frombuffer(data, "<u4", count, offsets)
        self._u32 = u32

    def get(self, i: int):
        if not 0 <= i < self.count:
            return None
        o = int(self.offsets[i])
        n = struct.unpack_from("<i", self.data, o)[0]
        return None if n < 0 else self.data[o + 4:o + 4 + n].decode("utf-8", "replace")

    def __len__(self):
        return self.count


# ---------------------------------------------------------------- table data

_SIZE = {"int": 4, "float": 4, "bool": 4, "string": 4, "long": 8}


@dataclass
class Table:
    name: str
    language: str
    offset: int
    columns: list = field(default_factory=list)  # [(name, type, comment)]
    rows: list = field(default_factory=list)


def _section(data, at):
    n = struct.unpack_from("<I", data, at)[0]
    if n >= 100000:
        raise ValueError(f"table index count {n} at {at:#x}")
    at += 4
    out = []
    for _ in range(n):
        ln = struct.unpack_from("<I", data, at)[0]
        name = data[at + 4:at + 4 + ln].decode("utf-8")
        off = struct.unpack_from("<I", data, at + 4 + ln)[0]
        out.append((name, off))
        at += 8 + ln
    return out, at


def table_index(data):
    """[(language or '', table name, offset)]"""
    out = []
    sec, at = _section(data, MMAP_BODY)
    out += [("", n, o) for n, o in sec]
    nl = struct.unpack_from("<I", data, at)[0]
    if nl > 32:
        raise ValueError(f"language count {nl}")
    at += 4
    for _ in range(nl):
        ln = struct.unpack_from("<I", data, at)[0]
        lang = data[at + 4:at + 4 + ln].decode("utf-8")
        sec, at = _section(data, at + 4 + ln)
        out += [(lang, n, o) for n, o in sec]
    return out


def _header_row(data, at, end):
    cells = []
    while at < end:
        mark = data[at]
        if mark == 0x16:
            n, at = data[at + 1], at + 2
        elif mark == 0x26:
            n, at = struct.unpack_from(">H", data, at + 1)[0], at + 3
        elif mark == 0x36:
            n, at = struct.unpack_from(">I", data, at + 1)[0], at + 5
        else:
            raise ValueError(f"header cell mark {mark:#x} at {at:#x}")
        cells.append(data[at:at + n].decode("utf-8"))
        at += n
    return cells


def read_table(data, lang, name, off, strings: StringPool | None = None) -> Table:
    if data[off + 4:off + 12] != b"LRGB1001":
        raise ValueError(f"{name}: no LRGB1001 at {off:#x}")
    ncol, nrow3, fp, lc, lt, ln = struct.unpack_from(">6I", data, off + 12)
    nrow = nrow3 - 3
    at = off + 40 + fp
    comments = _header_row(data, at, at + lc); at += lc
    types = _header_row(data, at, at + lt); at += lt
    names = _header_row(data, at, at + ln); at += ln
    t = Table(name, lang, off, list(zip(names, types, comments)))
    if lang:  # (i64 key, u32 string id)
        width, id_bytes = struct.unpack_from("<2I", data, at)
        if nrow == 0 and width == 0 and id_bytes == 0:
            return t
        if width != 12 or id_bytes != 8 * nrow:
            raise ValueError(f"{lang}:{name}: language table width {width} ids {id_bytes}")
        base = at + 8 + id_bytes
        for r in range(nrow):
            k, sid = struct.unpack_from("<qI", data, base + 12 * r)
            t.rows.append((k, strings.get(sid) if strings else sid))
        return t
    sizes = [_SIZE[x] for x in types]
    width, key_bytes = struct.unpack_from("<2I", data, at)
    if nrow == 0 and width == 0 and key_bytes == 0:  # empty tables store no row width
        return t
    if width != sum(sizes):
        raise ValueError(f"{name}: row width {width} != {sum(sizes)} for {types}")
    fmt = "<" + "".join({"int": "i", "bool": "i", "float": "f", "long": "q", "string": "I"}[x] for x in types)
    base = at + 8 + key_bytes
    s_cols = [i for i, x in enumerate(types) if x == "string"]
    for r in range(nrow):
        row = list(struct.unpack_from(fmt, data, base + width * r))
        if strings:
            for i in s_cols:
                row[i] = strings.get(row[i])
        t.rows.append(row)
    return t


# ---------------------------------------------------------------- raw blobs

def raw_decode(buf) -> bytes:
    return (np.frombuffer(bytes(buf), np.uint8) ^ RAW_XOR).tobytes()


# XLua SignatureFile public keys (CSP PUBLICKEYBLOB, RSA-1024): LuaManager.key
# signs Lua bytecode, SignatureUtility.KEY signs other assets.
LUA_PUBKEY_B64 = ("BgIAAACkAABSU0ExAAQAAAEAAQAlKpffOBg29Uk1yr5lngawEc2YBoPL+DyL/a7gfiKjuoTNUWBcdElhrBnc8uCXmmM4KWhTwlXrv"
                  "ROBxgD678OHOdkrFJujh3ZurxJsz7GeAhBSBPzRwsczlj6dI981KKO28iMgEFSqT6ELb4s/zHOA66XlWCEt+ljcaS1xnu4Unw==")
ASSET_PUBKEY_B64 = ("BgIAAACkAABSU0ExAAQAAAEAAQCPW2f86y+8DUfEbmgnX9j9y2spXfrbRhYC9Zg2lHlWvfuAyPSwVYp9PW2evL/EZMRvZHzrVhR+n8yp"
                    "DVoxenxqRMhxjroRJmlp7ZojwGHQ7fl6vra0tPkRMnuHW21cLqtdaDznTamKPCkavkSiPXz/egN6GZxM8X/5wGpaz8Dbng==")


def csp_public_key(b64: str):
    """(n, e) from a Microsoft PUBLICKEYBLOB (BLOBHEADER, RSAPUBKEY, LE modulus)."""
    import base64
    blob = base64.b64decode(b64)
    if blob[0] != 6 or blob[8:12] != b"RSA1":
        raise ValueError("not a PUBLICKEYBLOB")
    bits, e = struct.unpack_from("<II", blob, 12)
    return int.from_bytes(blob[20:20 + bits // 8], "little"), e


_SHA1_PREFIX = bytes.fromhex("3021300906052b0e03021a05000414")


def verify_signature(sig: bytes, body: bytes, key) -> bool:
    """RSA PKCS#1 v1.5 / SHA1, as .NET RSACryptoServiceProvider.VerifyData."""
    import hashlib
    n, e = key
    k = (n.bit_length() + 7) // 8
    em = pow(int.from_bytes(sig, "big"), e, n).to_bytes(k, "big")
    want = _SHA1_PREFIX + hashlib.sha1(body).digest()
    return em == b"\x00\x01" + b"\xff" * (k - 3 - len(want)) + b"\x00" + want


def signed_payload(plain: bytes):
    """('lua'|'asset'|None, body) for a decoded payload with a 128-byte signature."""
    if len(plain) <= LUA_SIG_LEN:
        return None, plain
    sig, body = plain[:LUA_SIG_LEN], plain[LUA_SIG_LEN:]
    for name, b64 in (("lua", LUA_PUBKEY_B64), ("asset", ASSET_PUBKEY_B64)):
        if verify_signature(sig, body, _key(b64)):
            return name, body
    return None, plain


_KEYS = {}


def _key(b64):
    if b64 not in _KEYS:
        _KEYS[b64] = csp_public_key(b64)
    return _KEYS[b64]


def lua_split(plain: bytes):
    """(signature, bytecode) for a decoded Lua payload, or None."""
    if plain[LUA_SIG_LEN:LUA_SIG_LEN + 4] == b"\x1bLua":
        return plain[:LUA_SIG_LEN], plain[LUA_SIG_LEN:]
    return None


def _varint(b, i):
    r = s = 0
    while True:
        if i >= len(b) or s > 63:
            raise ValueError("truncated varint")
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def pb_fields(b):
    """Protobuf wire fields [(field, wire type, value)]; ValueError unless exact."""
    i, out = 0, []
    while i < len(b):
        key, i = _varint(b, i)
        fn, wt = key >> 3, key & 7
        if fn == 0:
            raise ValueError("field 0")
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            if i + 8 > len(b):
                raise ValueError("truncated fixed64")
            v, i = bytes(b[i:i + 8]), i + 8
        elif wt == 5:
            if i + 4 > len(b):
                raise ValueError("truncated fixed32")
            v, i = bytes(b[i:i + 4]), i + 4
        elif wt == 2:
            n, i = _varint(b, i)
            if i + n > len(b):
                raise ValueError("truncated bytes")
            v, i = bytes(b[i:i + n]), i + n
        else:
            raise ValueError(f"wire type {wt}")
        out.append((fn, wt, v))
    return out


def pb_tree(b, depth=0):
    """Schemaless protobuf -> JSON-able tree keyed by field number.

    Length-delimited values become nested messages when they parse exactly,
    else UTF-8 text, else hex.  Varints that look negative (>= 2**63) are
    shown as signed int64; fixed32/fixed64 are shown as both int and float.
    This is structural only: without the schema a packed repeated scalar
    can also parse as a message, so readers must check the tree against
    the consumer before trusting a field's meaning.
    """
    node = {}
    for fn, wt, v in pb_fields(b):
        if wt == 0:
            val = v - (1 << 64) if v >= 1 << 63 else v
        elif wt == 5:
            val = {"u32": struct.unpack("<I", v)[0], "f32": struct.unpack("<f", v)[0]}
        elif wt == 1:
            val = {"u64": struct.unpack("<Q", v)[0], "f64": struct.unpack("<d", v)[0]}
        else:
            val = None
            if v and depth < 64:
                try:
                    val = pb_tree(v, depth + 1)
                except ValueError:
                    val = None
            if val is None:
                try:
                    val = v.decode("utf-8")
                except UnicodeDecodeError:
                    val = {"hex": v.hex()}
        node.setdefault(str(fn), []).append(val)
    return {k: (v[0] if len(v) == 1 else v) for k, v in node.items()}


def akpk_entries(buf):
    """Wwise file package: ({language id: name}, [(kind, id, language, offset, size)]).

    Header: 'AKPK', u32 header size, u32 version 1, u32 sizes of the language
    map, sound-bank LUT, streamed-file LUT and external-file LUT.  The
    language map is (u32 count, count x (u32 name offset, u32 id)) with
    UTF-16LE names; bank and stream entries are (u32 id, u32 block size,
    u32 size, u32 start block, u32 language), externals use a u64 id.
    """
    if bytes(buf[:4]) != b"AKPK":
        raise ValueError("not an AKPK package")
    _, version, s_lang, s_bank, s_stm, s_ext = struct.unpack_from("<6I", buf, 4)
    at = 28
    n = struct.unpack_from("<I", buf, at)[0]
    langs = {}
    for i in range(n):
        off, lid = struct.unpack_from("<II", buf, at + 4 + 8 * i)
        end = off
        while buf[at + end:at + end + 2] != b"\0\0":
            end += 2
        langs[lid] = bytes(buf[at + off:at + end]).decode("utf-16le")
    at += s_lang
    out = []
    for kind, size, wide in (("bank", s_bank, False), ("stream", s_stm, False), ("external", s_ext, True)):
        if size:
            n = struct.unpack_from("<I", buf, at)[0]
            fmt, step = ("<QIIII", 24) if wide else ("<IIIII", 20)
            for i in range(n):
                fid, block, sz, start, lang = struct.unpack_from(fmt, buf, at + 4 + step * i)
                out.append((kind, fid, langs.get(lang, lang), start * block, sz))
        at += size
    return langs, out


def lua_chunk_name(bytecode: bytes):
    """Source name stored in a Lua 5.3 main chunk header."""
    # header: 4 sig, ver, fmt, 6 LUAC_DATA, 5 sizes, 8 int, 8 num, 1 upvalue count = 34
    at = 34
    n = bytecode[at]
    at += 1
    if n == 0xFF:
        n = struct.unpack_from("<Q", bytecode, at)[0]
        at += 8
    return bytecode[at:at + n - 1].decode("utf-8", "replace") if n else None


# ------------------------------------------------------------------ CRI USM
_UTF_TYPES = {0: ">B", 1: ">b", 2: ">H", 3: ">h", 4: ">I", 5: ">i", 6: ">Q", 7: ">q", 8: ">f", 9: ">d"}


def cri_utf(buf: bytes, at: int = 0):
    """CRI ``@UTF`` table at ``at`` -> (table name, [row dict]).

    Big-endian: '@UTF', size, u16 version, u16 rows offset, u32 strings
    offset, u32 data offset, u32 name offset, u16 columns, u16 row width,
    u32 rows; offsets count from ``at + 8``.  Column flags: high nibble
    storage (1 zero, 3 constant, 5 per row), low nibble type (0-9 numbers,
    0xA string offset, 0xB data offset + size).
    """
    if buf[at:at + 4] != b"@UTF":
        raise ValueError("not a @UTF table")
    b = at + 8
    _, rows_off, str_off, data_off, name_off, ncol, width, nrow = struct.unpack_from(">HHIIIHHI", buf, at + 8)
    strs = b + str_off

    def cstr(o):
        e = buf.index(b"\0", strs + o)
        return buf[strs + o:e].decode("utf-8", "replace")

    def value(t, p):
        if t in _UTF_TYPES:
            f = _UTF_TYPES[t]
            return struct.unpack_from(f, buf, p)[0], p + struct.calcsize(f)
        if t == 0xA:
            return cstr(struct.unpack_from(">I", buf, p)[0]), p + 4
        if t == 0xB:
            o, n = struct.unpack_from(">II", buf, p)
            return bytes(buf[b + data_off + o:b + data_off + o + n]), p + 8
        raise ValueError(f"@UTF column type {t:#x}")

    cols, p = [], b + 24
    for _ in range(ncol):
        flags, nm = buf[p], struct.unpack_from(">I", buf, p + 1)[0]
        p += 5
        const = None
        if flags >> 4 == 3:
            const, p = value(flags & 15, p)
        cols.append((cstr(nm), flags >> 4, flags & 15, const))
    out = []
    for r in range(nrow):
        p = b + rows_off + r * width
        row = {}
        for name, storage, t, const in cols:
            if storage == 5:
                row[name], p = value(t, p)
            else:
                row[name] = const
        out.append(row)
    return cstr(name_off), out


def usm_info(buf: bytes):
    """Header tables of a CRI USM (first CRID/@SFV chunks) -> {table name: rows}.

    Chunks: 4-byte tag, u32 BE size, u16 header size, u16 footer size, ...;
    the payload (after ``8 + header size``) of a header chunk is one @UTF.
    """
    if buf[:4] != b"CRID":
        raise ValueError("not a CRI USM")
    out, p = {}, 0
    while p + 16 <= len(buf):
        tag = buf[p:p + 4]
        size, hdr = struct.unpack_from(">IH", buf, p + 4)
        q = p + 8 + hdr
        if buf[q:q + 4] == b"@UTF":
            name, rows = cri_utf(buf, q)
            out.setdefault(name, rows)
        if tag == b"@SFV" and "VIDEO_HDRINFO" in out and "CRIUSF_DIR_STREAM" in out:
            break
        p += 8 + size
    return out


# ------------------------------------------------------------------ Wwise ids

def wwise_fnv(name: str) -> int:
    """Wwise short id: 32-bit FNV-1 of the lower-cased name."""
    h = 2166136261
    for c in name.lower().encode("utf-8"):
        h = (h * 16777619) & 0xFFFFFFFF
        h ^= c
    return h


def wwise_names(pool: "StringPool", ids) -> dict:
    """{id: name} for every pool string whose Wwise id is in ``ids``.

    Bank, event, bus and switch names are pool strings, so hashing the pool
    names every id the game can reference by name.  Streamed media (.wem)
    ids are not name hashes and stay numeric.
    """
    ids = set(ids)
    out = {}
    for i in range(len(pool)):
        s = pool.get(i)
        if s and len(s) < 160 and "/" not in s:
            h = wwise_fnv(s)
            if h in ids:
                out[h] = s
    return out


SOUNDBANKS_EVENT = struct.Struct("<4I5fI9s")   # 49 bytes


def soundbanks_events(buf, pool: "StringPool"):
    """SoundbanksInfo.bytes event section -> [event dict].

    u32 count, then count x 49-byte records: u32 flags (0x80000000 normal,
    0xF external VO), u32 event name (pool index), u32 0, u32 bank name
    (pool index), 5 x f32 (durations: max then per-language), u32 event id
    (== wwise_fnv(name); 0 for external VO), 9-byte tail whose u32 at +5 is
    the playing event's pool index for external VO.  A second section of
    16-byte switch records follows (not decoded).
    """
    n = struct.unpack_from("<I", buf)[0]
    if 4 + n * SOUNDBANKS_EVENT.size > len(buf):
        raise ValueError("SoundbanksInfo event count exceeds the file")
    out = []
    for i in range(n):
        flags, name, _, bank, *dur, eid, tail = SOUNDBANKS_EVENT.unpack_from(buf, 4 + i * SOUNDBANKS_EVENT.size)
        via = struct.unpack_from("<I", tail, 5)[0]
        out.append({"event": pool.get(name), "id": eid, "bank": pool.get(bank) or None, "flags": flags,
                    "durations": [round(d, 4) for d in dur],
                    "via": pool.get(via) if flags != 0x80000000 and via else None})
    return out


def is_soundbanks_info(buf, pool: "StringPool | None") -> bool:
    if pool is None or len(buf) < 4 + 8 * SOUNDBANKS_EVENT.size:
        return False
    n = struct.unpack_from("<I", buf)[0]
    if not 0 < n < len(buf) // SOUNDBANKS_EVENT.size:
        return False
    for i in range(8):
        _, name, _, _, *_, eid, _ = SOUNDBANKS_EVENT.unpack_from(buf, 4 + i * SOUNDBANKS_EVENT.size)
        s = pool.get(name)
        if not s or wwise_fnv(s) != eid:
            return False
    return True
