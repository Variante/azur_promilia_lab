"""Disassemble a shipped Shader's D3D11 programs with every parameter named.

    python -m azurlab.shaderprog "Lens Render Pipeline/Character/Hair" --list
    python -m azurlab.shaderprog "Lens Render Pipeline/Character/Hair" \
        --pass CharacterGbuffer --keywords _MATCAP_ON --out scratch/shaders/hair

Why a lab tool: AnimeStudio's Shader Convert stops on this build's blob
("unsupported shader bytecode blob layout ... '$Glo'"), and the DXBC carries
no reflection (RDEF stripped), so a bare disassembly only says `cb1[2].xyz`
and `t0`.  The names are all in the asset, split three ways:

* `compressedBlob` holds, per platform (`offsets/compressedLengths/
  decompressedLengths`; this build ships platform 4 = D3D11 only), a list of
  LZ4 block chunks.  Chunk 0 starts with the entry table `u32 n` +
  n x `(offset, length, chunk)`; offsets are relative to the named chunk
  (single-chunk shaders keep table and entries together in chunk 0, large
  ones such as Character/Standard put the table alone in chunk 0).  An entry is
  either a program (`0x0C0A75BA` = Unity subprogram version 201806140, the
  variant's keyword names, then the `DXBC` container) or a parameter blob
  (same magic, then constant buffers `(name, size, ...)`, textures
  `(name, 0, index, sampler, dim)` and constant-buffer bindings
  `(name, 1, slot, 0)`).
* The typetree `m_ParsedForm.m_SubShaders[].m_Passes[]` lists per pass and
  stage `m_PlayerSubPrograms[platform][i] = {m_BlobIndex, m_KeywordIndices}`
  with `m_ParameterBlobIndices[platform][i]` beside it; keyword indices name
  into `m_ParsedForm.m_KeywordNames`.
* `prog*.m_CommonParameters.m_ConstantBuffers[]` gives every cbuffer member
  `(m_NameIndex, m_Index = byte offset, m_Dim, m_ArraySize)`, named through the
  pass's `m_NameIndices`.

The disassembly comes from the system `d3dcompiler_47.dll` (`D3DDisassemble`).
`cbN[k].xyz` is rewritten to the member covering bytes `16k+4c` when one
member covers the whole swizzle, and `tN` to its texture name.  Evidence tier:
`exact` for the program text and names (bytes of the installed shader);
the parameter-blob field meanings beyond name/slot are `structuralOnly`.
"""
from __future__ import annotations

import argparse
import ctypes
import re
import struct
import sys
from pathlib import Path

from .export import load_env
from .query import connect

SUBPROGRAM_MAGIC = 0x0C0A75BA          # 201806140
D3D11 = 4                              # ShaderCompilerPlatform.D3D11
STAGES = ("progVertex", "progFragment", "progGeometry", "progHull", "progDomain")
IDENT = re.compile(rb"[A-Za-z_$][A-Za-z0-9_$]*\Z")


# ------------------------------------------------------------------ loading

def shader_object(con, name):
    """The Shader object named `name` (from `shader_names`, `azurlab.shaders`)."""
    row = con.execute("SELECT archive_id, path_id FROM shader_names WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise SystemExit(f"no shader named {name!r} in shader_names (run python -m azurlab.shaders)")
    env = load_env(con, {row[0]}, frozenset())
    for o in env.objects:
        if o.path_id == row[1]:
            return o
    raise SystemExit(f"shader object {row} not in its archive")


# ShaderPropertyFlags (UnityEngine.Rendering): HDR = 16, MainColor = 256.
PROP_HDR = 16
_FLAG_CACHE: dict[str, dict[str, int]] = {}


def colour_flags(con, name) -> dict[str, int]:
    """{colour property: ShaderPropertyFlags} from `m_ParsedForm.m_PropInfo`.

    Unity uploads a material colour gamma->linear in a linear-space project
    unless the property is declared `[HDR]` (flag 16): HDR colours are
    serialized as linear values since Unity 2018.  Cached in
    data/shader_props.json because reading a Shader typetree costs ~1 s.
    """
    import json
    from .paths import LAB_ROOT
    cache = LAB_ROOT / "data" / "shader_props.json"
    if not _FLAG_CACHE and cache.exists():
        _FLAG_CACHE.update(json.loads(cache.read_text(encoding="utf-8")))
    if name not in _FLAG_CACHE:
        try:
            tt = shader_object(con, name).read_typetree()
            props = tt["m_ParsedForm"]["m_PropInfo"]["m_Props"]
            _FLAG_CACHE[name] = {q["m_Name"]: int(q["m_Flags"]) for q in props if q["m_Type"] == 0}
        except (SystemExit, KeyError, TypeError):
            _FLAG_CACHE[name] = {}
        cache.parent.mkdir(exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(_FLAG_CACHE, sort_keys=True), encoding="utf-8")
        tmp.replace(cache)
    return _FLAG_CACHE[name]


def platform_blob(tt, platform=D3D11) -> list[bytes]:
    """The platform's LZ4 chunks, decompressed (chunk 0 starts with the entry table)."""
    import lz4.block
    plats = list(tt["platforms"])
    if platform not in plats:
        raise SystemExit(f"platform {platform} not shipped (platforms {plats})")
    p = plats.index(platform)
    blob = bytes(tt["compressedBlob"])
    return [lz4.block.decompress(blob[off:off + cl], uncompressed_size=dl)
            for off, cl, dl in zip(tt["offsets"][p], tt["compressedLengths"][p], tt["decompressedLengths"][p])]


def entries(chunks: list[bytes]):
    """Entry table `u32 n` + n x (offset, length, chunk index); offsets are chunk-relative."""
    t = chunks[0]
    n = struct.unpack_from("<I", t, 0)[0]
    out = []
    for i in range(n):
        o, ln, seg = struct.unpack_from("<III", t, 4 + 12 * i)
        out.append(chunks[seg][o:o + ln])
    return out


def tokens(seg: bytes, start: int = 4):
    """Walk an entry as u32s, folding length-prefixed identifiers into strings."""
    out, i = [], start
    while i + 4 <= len(seg):
        n = struct.unpack_from("<I", seg, i)[0]
        if 1 <= n <= 128 and i + 4 + n <= len(seg) and IDENT.match(seg[i + 4:i + 4 + n]):
            out.append(seg[i + 4:i + 4 + n].decode())
            i += 4 + ((n + 3) & ~3)
        else:
            out.append(n)
            i += 4
    return out


def parameter_blob(seg: bytes, cb_names):
    """-> ({cbuffer: slot}, {texture slot: name}, {cbuffer: [(offset, bytes, member)]}).

    Layout of a parameter entry, after the magic: constant buffers as
    `name, size, member count` followed by that many members
    `name, 0, rows, columns, 0, arraySize, byte offset`; textures as
    `name, 0, index, sampler, dimension`; bindings `name, 1, slot, 0`.
    The member list is per variant and complete, whereas
    `m_CommonParameters` keeps only the members every variant shares.
    """
    toks = tokens(seg)
    cb_slot, tex, layout, seen_cb, cur = {}, {}, {}, set(), None
    for k, t in enumerate(toks):
        if not isinstance(t, str):
            continue
        ints = []
        for x in toks[k + 1:]:
            if isinstance(x, str):
                break
            ints.append(x)
        if t in cb_names or t.startswith("$"):
            if t in seen_cb and len(ints) >= 2:
                cb_slot[t] = ints[1]               # binding record (name, 1, slot, 0)
            else:
                cur = t
                layout.setdefault(t, [])
            seen_cb.add(t)
        elif len(ints) >= 6 and cur is not None and 1 <= ints[1] <= 4 and 1 <= ints[2] <= 4:
            rows, cols, arr, off = ints[1], ints[2], ints[4], ints[5]
            size = (16 * rows if rows > 1 else 4 * cols) * max(1, arr)
            layout[cur].append((off, size, t))
        elif len(ints) >= 4:
            tex[ints[1]] = t                       # (name, 0, index, sampler, dim)
    cb_slot.setdefault("$Globals", 0)
    return cb_slot, tex, {k: sorted(v) for k, v in layout.items()}


def keywords_of(seg: bytes):
    toks = tokens(seg)
    return [t for t in toks[:64] if isinstance(t, str)]


# --------------------------------------------------------------- disassembly

def disassemble(dxbc: bytes) -> str:
    d3d = ctypes.WinDLL("d3dcompiler_47.dll")
    out = ctypes.c_void_p()
    hr = d3d.D3DDisassemble(dxbc, len(dxbc), 0, None, ctypes.byref(out))
    if hr != 0:
        raise RuntimeError(f"D3DDisassemble failed 0x{hr & 0xffffffff:08x}")
    vt = ctypes.cast(out, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
    get_ptr = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(vt[3])
    get_size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(vt[4])
    try:
        return ctypes.string_at(get_ptr(out), get_size(out)).decode("latin1")
    finally:
        release(out)


def dxbc_of(seg: bytes):
    j = seg.find(b"DXBC")
    if j < 0:
        return None
    return seg[j:j + struct.unpack_from("<I", seg, j + 24)[0]]


def cb_layout(stage, names):
    """{cbuffer name: [(byte offset, byte size, member name)]}."""
    out = {}
    for cb in stage["m_CommonParameters"]["m_ConstantBuffers"]:
        mem = []
        for v in cb["m_VectorParams"]:
            mem.append((v["m_Index"], 4 * v["m_Dim"] * max(1, v.get("m_ArraySize") or 0), names.get(v["m_NameIndex"], "?")))
        for m in cb["m_MatrixParams"]:
            mem.append((m["m_Index"], 64 * max(1, m.get("m_ArraySize") or 0), names.get(m["m_NameIndex"], "?")))
        out[names.get(cb["m_NameIndex"], "?")] = sorted(mem)
    return out


def annotate(asm: str, layout, cb_slot, tex):
    slot_cb = {v: k for k, v in cb_slot.items()}
    comps = "xyzw"

    def member(cb, byte):
        for off, size, name in layout.get(cb, ()):
            if off <= byte < off + size:
                return off, name
        return None

    def cb_ref(m):
        slot, reg, swz = int(m.group(1)), int(m.group(2)), m.group(3)
        cb = slot_cb.get(slot)
        if cb is None:
            return m.group(0)
        per = [member(cb, 16 * reg + 4 * comps.index(c)) for c in swz]
        hits = set(per)
        if None in hits:
            return m.group(0)
        if len(hits) != 1:
            # a packed register read across several scalar properties: keep
            # the register and name each component in order
            return m.group(0) + "/*" + ",".join(h[1] for h in per) + "*/"
        off, name = hits.pop()
        rel = "".join(comps[(16 * reg + 4 * comps.index(c) - off) // 4 % 4] for c in swz)
        return f"{name}.{rel}"

    asm = re.sub(r"\bcb(\d+)\[(\d+)\]\.([xyzw]+)", cb_ref, asm)
    return re.sub(r"\bt(\d+)\b(?=\.)", lambda m: tex.get(int(m.group(1)), m.group(0)), asm)


# ---------------------------------------------------------------------- CLI

def passes(tt):
    for si, ss in enumerate(tt["m_ParsedForm"]["m_SubShaders"]):
        for pi, p in enumerate(ss["m_Passes"]):
            yield si, pi, p, p["m_State"]["m_Name"] or p["m_Name"] or f"pass{pi}"


def variants(tt, p, stage, platform_index):
    kw = tt["m_ParsedForm"]["m_KeywordNames"]
    st = p[stage]
    # m_PlayerSubPrograms is not indexed by platform position: this build
    # fills only slot 3 of 4 (one D3D11 platform).  Take the filled slot.
    slots = [i for i, x in enumerate(st["m_PlayerSubPrograms"] or []) if x]
    if len(slots) > 1:
        raise SystemExit(f"{stage}: several filled player-subprogram slots {slots}; choose explicitly")
    k = slots[0] if slots else None
    subs = st["m_PlayerSubPrograms"][k] if k is not None else []
    pbi = st["m_ParameterBlobIndices"][k] if k is not None else []
    for i, sp in enumerate(subs):
        yield sp["m_BlobIndex"], (pbi[i] if i < len(pbi) else None), [kw[k] for k in sp["m_KeywordIndices"]]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("shader")
    ap.add_argument("--list", action="store_true", help="passes and variant counts")
    ap.add_argument("--pass", dest="pass_name", help="pass name (m_State.m_Name), e.g. ForwardLit")
    ap.add_argument("--stage", default="progFragment", choices=STAGES)
    ap.add_argument("--keywords", nargs="*", default=[], help="material keywords; picks the variant whose "
                    "keyword set is the largest subset of these")
    ap.add_argument("--all", action="store_true", help="every variant of the pass")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    tt = shader_object(connect(a.db), a.shader).read_typetree()
    plat = list(tt["platforms"]).index(D3D11)
    if a.list:
        for si, pi, p, name in passes(tt):
            counts = {s: len(list(variants(tt, p, s, plat))) for s in STAGES}
            print(f"subshader {si} pass {pi:2d} {name:24s}",
                  " ".join(f"{s[4:]}={n}" for s, n in counts.items() if n))
        return 0
    ents = entries(platform_blob(tt))
    want = set(a.keywords)
    chosen = []
    for si, pi, p, name in passes(tt):
        if a.pass_name and name != a.pass_name:
            continue
        vs = [v for v in variants(tt, p, a.stage, plat) if set(v[2]) <= want or a.all]
        if not a.all and vs:
            vs = [max(vs, key=lambda v: len(v[2]))]
        names = {v: k for k, v in p["m_NameIndices"]}
        layout = cb_layout(p[a.stage], names)
        for bi, pbi, kws in vs:
            cb_slot, tex, var_layout = (parameter_blob(ents[pbi], set(layout)) if pbi is not None
                                        else ({"$Globals": 0}, {}, {}))
            merged = {cb: sorted(set(layout.get(cb, [])) | set(var_layout.get(cb, [])))
                      for cb in set(layout) | set(var_layout)}
            dx = dxbc_of(ents[bi])
            text = annotate(disassemble(dx), merged, cb_slot, tex) if dx else "// no DXBC"
            head = (f"// {a.shader} | subshader {si} pass {pi} {name} | {a.stage} | blob {bi} params {pbi}\n"
                    f"// keywords: {' '.join(kws) or '(none)'}\n// cbuffers: {cb_slot}  textures: {tex}\n")
            chosen.append((f"s{si}_p{pi}_{name}_{bi}", head + text))
    if not chosen:
        print("no variant matched", file=sys.stderr)
        return 1
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        for stem, text in chosen:
            (a.out / (re.sub(r"[^\w.-]+", "_", stem) + ".asm")).write_text(text, encoding="utf-8")
        print(f"{len(chosen)} programs -> {a.out}")
    else:
        sys.stdout.write("\n".join(t for _, t in chosen))
    return 0


if __name__ == "__main__":
    sys.exit(main())
