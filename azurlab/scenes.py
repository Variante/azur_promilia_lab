"""Name the PC StreamingScene raw files from their bytes.

    python -m azurlab.scenes [--layer patch] [--refresh-configs] [--dry-run]

Run after ``azurlab.manifest --db`` and ``azurlab.refpaths``.  Writes names
into ``data/manifest.sqlite`` and a problem report to ``reports/scenes.json``.
Reruns re-derive every name it wrote (``path_source scene_*``).

Why this is needed
------------------
The PC raw_streaming package holds ~24k StreamingScene payloads that the
manifest stores only as ids (``refpaths`` names the first scenes from the CN
reference, but PC adds per-tile files, so no id shift survives).  Asset ids
are allocated in ordinal path order, so one scene's files are contiguous and
scenes follow in name order.  Order alone never names a file here: every
scene is identified by a byte join against a default-package asset, and the
order is used only to choose between candidates those joins leave open.

Scene layout (CN reference order, ``<scene>`` = ``unity_*``)::

    Collider/Binary/colliderBlock.bytes        optional, `collider_block`
    ColliderConfig/sceneColliderData.bytes     optional, `collider_config`
    GI/BakePrtData/Tile_X_Z/s_a_b_c.bytes      `gi_tile`, PC only
    Plant/Binary/all.b                         `is_plant_all`
    Sound/FootStep/*.b                         `is_footstep`, 0..3 files
    Sound/sceneSoundData.bytes                 'SDNS', optional
    Visible/Brg/Binary/<17|21|24 files>        `BRG_VARIANTS`, `brg_tail_at`

Method
------
1. Units.  A unit starts at a valid colliderBlock or right after a BRG run
   and ends with its BRG run (or before the next cut).  BRG runs are found
   by size laws of their count-prefixed files.
2. Candidates per unit, from two independent joins:
   * colliderBlock ``max(index) + 1`` == ``len(colliderInfos)`` of the
     default MonoBehaviour ``Collider/ast_<scene>_collider_config.asset``;
     a unit without colliderBlock only matches scenes without that asset;
   * BRG ``tileMeshIndexer``/``tileMatIndexer`` ``max + 1`` == lengths of
     ``meshes``/``mats`` in ``Visible/Brg/Data/assetInfos.asset``.
   When several scenes remain, the CN file-kind signature (which optional
   files exist) breaks the tie; it never removes the last candidate.
3. Assignment.  Units are named when one candidate is left, then remaining
   runs between named neighbours are solved when exactly one strictly
   increasing (path order) assignment exists.  Anything else stays unnamed
   and is listed in the report.

``path_source`` values: ``scene_collider`` (the collider pair of a unit
named by its collider join), ``scene_template`` (other files of such a unit,
named by the layout), ``scene_order`` (units named without a collider
join), ``scene_tile`` (GI probe tiles, PC only: no CN counterpart, but the
header encodes the full relative name, see `gi_tile`).  FootStep files other than ``base_data.b`` take their CN name only
when the CN template lists the same count.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import struct
from collections import Counter
from pathlib import Path

from .paths import LAB_ROOT

MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"
CONFIG_CACHE = LAB_ROOT / "data" / "scene_configs.json"
PREFIX = "Assets/ResourcesAssets/Scene/Standalone/StreamingScene/"
BRG_FILES = ("hlod0Infos hlod1Infos hlodEdgeObjIds hlodInfos hlodObjIds instObjIndexer instObjList "
             "levelIndexer levelList lodDataIndexer lodDataList rangeFilterIndexer rangeFilterList "
             "shadowProxyIndexer shadowProxyList subRendererDataIndexer subRendererDataList "
             "tileCoordDict tileList tileMatIndexer tileMeshIndexer").split()
# Visible/Brg/Binary file sets seen in the CN reference, in ordinal path order
BRG_VARIANTS = {
    "legacy24": sorted(BRG_FILES + ["ObjDataIndexer", "rendererDataIndexer", "rendererDataList"]),
    "std21": BRG_FILES,
    "short17": [n for n in BRG_FILES if not n.startswith(("shadowProxy", "tileMat", "tileMesh"))],
}
CN_PATHS = LAB_ROOT / "data" / "external" / "AzurPromiliaData" / "asset-paths.json"
HEAD = 64


# ------------------------------------------------------------------ readers
def _collider_records(buf, p, nb):
    if nb <= 0 or p + nb * 20 > len(buf):
        return None
    return [struct.unpack_from("<5I", buf, p + k * 20) for k in range(nb)]


def _names(buf, p, nn):
    names = []
    for _ in range(nn):
        if p + 4 > len(buf):
            return None, p
        n, = struct.unpack_from("<I", buf, p)
        names.append(buf[p + 4:p + 4 + n].decode("utf-8", "replace"))
        p += 4 + n
    return names, p


def collider_block(buf: bytes):
    """Collider/Binary/colliderBlock.bytes -> (block keys, layer names, collider count) or None.

    (nBlocks, nEntries, nNames), nBlocks x (gridKey, start, count,
    nameCount, nameStart), nNames length-prefixed names, nEntries u32
    collider indices; exact length.
    """
    if len(buf) < 12:
        return None
    nb, ne, nn = struct.unpack_from("<3I", buf)
    recs = _collider_records(buf, 12, nb)
    if recs is None or nn > 1024:
        return None
    names, p = _names(buf, 12 + nb * 20, nn)
    if names is None or p + ne * 4 != len(buf) or any(r[1] + r[2] > ne for r in recs):
        return None
    idx = struct.unpack_from(f"<{ne}I", buf, p)
    return [r[0] for r in recs], names, (max(idx) + 1 if idx else 0)


def collider_config(buf: bytes):
    """ColliderConfig/sceneColliderData.bytes -> (block keys, names, values) or None.

    (1, blockSize 64, nBlocks), nBlocks x 5 u32 records like the
    colliderBlock, nLayers x (u32 layer tag, u32 index, u32 count) -- one per
    layer name of the colliderBlock, so nLayers equals its name count --
    then nValues + u32 values; exact length.  An empty scene stores
    (1, 64, 0, 0, 0).  Returns layers as (tag, index, count) tuples.
    """
    if len(buf) < 20 or struct.unpack_from("<2I", buf) != (1, 64):
        return None
    nb, = struct.unpack_from("<I", buf, 8)
    if nb == 0:
        return ([], [], ()) if len(buf) == 20 and struct.unpack_from("<2I", buf, 12) == (0, 0) else None
    recs = _collider_records(buf, 12, nb)
    if recs is None:
        return None
    p = 12 + nb * 20
    if p + 4 > len(buf):
        return None
    nn, = struct.unpack_from("<I", buf, p)
    p += 4 + nn * 12
    if p + 4 > len(buf):
        return None
    layers = [struct.unpack_from("<3I", buf, p - nn * 12 + k * 12) for k in range(nn)]
    ne, = struct.unpack_from("<I", buf, p)
    if p + 4 + ne * 4 != len(buf):
        return None
    return [r[0] for r in recs], layers, struct.unpack_from(f"<{ne}I", buf, p + 4)


def is_footstep(head: bytes) -> bool:
    """Sound/FootStep/*.b: 'FTSA', version 2, minX, minZ, nx, nz, 64, 64, ...

    The older layout (one scene, gianttreedungeon) has no magic:
    -1, minX, minZ, nx, nz, 64, 64, ...
    """
    if head[:4] == b"FTSA":
        return True
    if len(head) < 28:
        return False
    w = struct.unpack_from("<7i", head)
    return w[0] == -1 and w[3] > 0 and w[4] > 0 and w[5] == w[6] == 64


def _sm6(v):
    """6-bit sign-magnitude (bit 5 = sign) -> int."""
    return -(v & 31) if v & 32 else v


def gi_tile(head: bytes, size: int):
    """GI/BakePrtData/Tile_X_Z/s_a_b_c.bytes -> relative name, or None.

    Header: f32 originX, originY, originZ (sector corner, 64 m cells),
    i32 a, b, c (sector indices, == the file name), u32 key =
    tileX << 24 | tileZ << 18 | a << 12 | b << 6 | c with c stored 6-bit
    sign-magnitude, then 4 and two counts.  Origins are whole numbers.
    """
    if size < 32 or len(head) < 32:
        return None
    x, y, z = struct.unpack_from("<3f", head)
    if not all(abs(v) < 1e6 and v == int(v) for v in (x, y, z)):
        return None
    a, b, c, key = struct.unpack_from("<3iI", head, 12)
    if (key >> 12) & 63 != a or (key >> 6) & 63 != b or _sm6(key & 63) != c:
        return None
    return f"GI/BakePrtData/Tile_{key >> 24}_{(key >> 18) & 63}/s_{a}_{b}_{c}.bytes"


def is_plant_all(head, size):
    """Plant/Binary/all.b: starts (version 2, cellSize 8)."""
    return size >= 8 and struct.unpack_from("<2I", head) == (2, 8)


# record sizes of the count-prefixed BRG lists; short17 is the older layout
# (no shadow proxies, no tile mesh/material indexers, smaller records)
BRG_RECORDS = {"instObjList": 136, "lodDataList": 8, "levelList": 44, "tileCoordDict": 16, "tileList": 68}
BRG_RECORDS_BY_VARIANT = {"short17": dict(BRG_RECORDS, instObjList=120, levelList=56, tileCoordDict=20, tileList=52)}
BRG_SAME_COUNT = (("instObjList", "instObjIndexer"), ("lodDataList", "lodDataIndexer"), ("tileList", "tileCoordDict"))


def _brg_ok(variant, names, f):
    c = {n: struct.unpack_from("<I", x[0])[0] for n, x in zip(names, f)}
    z = {n: x[1] for n, x in zip(names, f)}
    if any(n.endswith("Indexer") and z[n] != 4 + 4 * c[n] for n in names):
        return False
    for n, rec in BRG_RECORDS_BY_VARIANT.get(variant, BRG_RECORDS).items():
        if z[n] != 4 + rec * c[n]:
            return False
    return all(c[a] == c[b] for a, b in BRG_SAME_COUNT)


def brg_tail_at(H, i):
    """Name of the Visible/Brg/Binary variant starting at id i, or None.

    Every file starts with a u32 count.  Size laws: ``*Indexer`` files are
    4 + 4n; the lists are 4 + record * n with `BRG_RECORDS` sizes (older
    short17 scenes use smaller records); instObjList/lodDataList share the
    count of their indexer and tileList that of tileCoordDict.
    """
    for variant, names in BRG_VARIANTS.items():
        f = [H.get(i + k) for k in range(len(names))]
        if all(x is not None and x[1] >= 4 and len(x[0]) >= 4 for x in f) and _brg_ok(variant, names, f):
            return variant
    return None


def cn_templates(path=CN_PATHS):
    """{scene: [relative names in id order]} from the CN reference path list, or {}."""
    if not path.exists():
        return {}
    d = json.loads(path.read_text(encoding="utf-8"))
    rows = sorted((int(k), v["path"]) for k, v in d.get("raw_streaming_package", {}).items()
                  if "/StreamingScene/" in v["path"])
    out = {}
    for _, p in rows:
        scene, rel = p.split("/StreamingScene/", 1)[1].split("/", 1)
        out.setdefault(scene, []).append(rel)
    return out


# ------------------------------------------------------------- default side
def _scene_monobehaviours(regex):
    """Yield (scene, typetree) for default-package MonoBehaviours whose path matches regex."""
    from . import crypto, export, query
    crypto.setup_unitypy()
    con = query.connect()
    rows, ids = export.resolve(con, regex, closure=False)
    scene_of = {}
    for r in rows:
        scene_of.setdefault(r[2], set()).add(re.search(r"StreamingScene/([^/]+)/", r[0]).group(1))
    env = export.load_env(con, ids)
    for obj in env.objects:
        hits = scene_of.get(obj.path_id, ())
        if obj.type.name == "MonoBehaviour" and len(hits) == 1:
            yield next(iter(hits)), obj.read_typetree()


def scene_configs(db, refresh=False, cache=CONFIG_CACHE):
    """{scene: {"colliders", "meshes", "mats", "brg"}} for every default-package scene folder.

    ``colliders`` = len(colliderInfos) of Collider/ast_<scene>_collider_config;
    ``meshes``/``mats`` = list lengths of Visible/Brg/Data/assetInfos; None
    when the scene has no such asset.
    """
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    out = {}
    for (p,) in db.execute("SELECT a.path FROM m_assets a JOIN manifests m ON m.id = a.manifest_id "
                           "WHERE m.package = 'default_package' AND a.path LIKE ?",
                           (PREFIX + "%",)):
        scene, rest = p[len(PREFIX):].split("/", 1)
        d = out.setdefault(scene, {"colliders": None, "meshes": None, "mats": None, "brg": False})
        d["brg"] |= rest.startswith("Visible/Brg/")
    for scene, t in _scene_monobehaviours(r"Standalone/StreamingScene/[^/]+/Collider/ast_[^/]*collider_config\.asset$"):
        if t.get("m_Name") != f"ast_{scene}_collider_config":
            raise ValueError(f"collider config {t.get('m_Name')} is not named after {scene}")
        out[scene]["colliders"] = len(t["colliderInfos"])
    for scene, t in _scene_monobehaviours(r"Standalone/StreamingScene/[^/]+/Visible/Brg/Data/assetInfos\.asset$"):
        out[scene]["meshes"] = len(t["meshes"])
        out[scene]["mats"] = len(t["mats"])
    cache.write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    return out


# --------------------------------------------------------------------- core
def unnamed_scene_assets(db, layer):
    """[(manifest_id, asset_id, file path, offset, size)] of raw_streaming entries this module may name.

    Unnamed entries plus those an earlier run named (``path_source scene_*``),
    so a rerun re-derives every name instead of failing on a half-named block.
    """
    from .extract import locate
    rows = db.execute(
        "SELECT m.id, a.asset_id, f.name, b.offset, b.size FROM m_assets a "
        "JOIN manifests m ON m.id = a.manifest_id "
        "JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
        "JOIN m_files f ON f.manifest_id = b.manifest_id AND f.idx = b.file_idx "
        "WHERE m.layer = ? AND m.package = 'raw_streaming_package' "
        "AND (a.path IS NULL OR a.path_source LIKE 'scene_%') "
        "ORDER BY a.asset_id", (layer,)).fetchall()
    return [(mid, aid, locate("raw_streaming_package", fn), off, size) for mid, aid, fn, off, size in rows]


def read(src, off, size, n=None):
    with open(src, "rb") as f:
        f.seek(off)
        return f.read(size if n is None else min(n, size))


def _index_count(buf):
    """max(index) + 1 of a count-prefixed u32 index file."""
    n, = struct.unpack_from("<I", buf)
    return max(struct.unpack_from(f"<{n}I", buf, 4)) + 1 if n else 0


def _units(anchors, tails, end):
    """Split the id range into scene units.

    ``tails`` maps a BRG start id to its file count.  A unit starts at a
    colliderBlock or right after a BRG run, and ends with its BRG run or
    right before the next cut.
    """
    ends = {t + n: t for t, n in tails.items()}
    cuts = sorted(set(anchors) | set(ends))
    units = []
    for k, s in enumerate(cuts):
        e = cuts[k + 1] if k + 1 < len(cuts) else end
        if s >= e:
            continue
        tail = ends.get(e) if ends.get(e, -1) >= s else None
        units.append({"start": s, "end": e, "anchor": s if s in anchors else None, "tail": tail})
    return units


def _signature(rels):
    """Comparable file-kind signature of one scene's relative names (tiles excluded)."""
    brg = sorted(r.rsplit("/", 1)[1][:-6] for r in rels if r.startswith("Visible/Brg/Binary/"))
    variant = next((v for v, n in BRG_VARIANTS.items() if sorted(n) == brg), "none" if not brg else "other")
    return ("Collider/Binary/colliderBlock.bytes" in rels, "ColliderConfig/sceneColliderData.bytes" in rels,
            "Plant/Binary/all.b" in rels, sum(r.startswith("Sound/FootStep/") for r in rels),
            "Sound/sceneSoundData.bytes" in rels, variant)


def _layout(H, u, rd, tails):
    """Template-check one unit -> ({id: rel path or (rel, source)}, problems, signature).

    FootStep files beyond a single ``base_data.b`` get placeholder names
    ``Sound/FootStep/#k`` that `name_scenes` resolves from the CN template.
    """
    files, problems = {}, []
    p = u["start"]
    if u["anchor"] is not None:
        files[p] = ("Collider/Binary/colliderBlock.bytes", "scene_collider")
        p += 1
    q = u["tail"] if u["tail"] is not None else u["end"]
    if p < q and H[p][1] >= 20 and H[p][0][:8] == bytes.fromhex("0100000040000000") and collider_config(rd(p)):
        files[p] = ("ColliderConfig/sceneColliderData.bytes",
                    "scene_collider" if u["anchor"] is not None else None)
        p += 1
    variant = "none"
    if u["tail"] is not None:
        variant = tails[u["tail"]]
        for j, n in enumerate(BRG_VARIANTS[variant]):
            files[q + j] = f"Visible/Brg/Binary/{n}.bytes"
    sdns = q > p and H[q - 1][0][:4] == b"SDNS"
    if sdns:
        q -= 1
        files[q] = "Sound/sceneSoundData.bytes"
    ft = 0
    while q > p and is_footstep(H[q - 1][0]):
        q -= 1
        ft += 1
    for k in range(ft):
        files[q + k] = "Sound/FootStep/base_data.b" if ft == 1 else f"Sound/FootStep/#{k}"
    plant = q > p and is_plant_all(*H[q - 1])
    if plant:
        q -= 1
        files[q] = "Plant/Binary/all.b"
    seen = set()
    for j in range(p, q):
        name = gi_tile(*H[j])
        if name is None or name in seen:
            problems.append(f"id {j}: not a GI tile ({H[j][0][:8].hex()}, {H[j][1]} bytes)")
            continue
        seen.add(name)
        files[j] = (name, "scene_tile")
    sig = (u["anchor"] is not None, any(isinstance(v, tuple) and v[0].startswith("ColliderConfig/")
                                        for v in files.values()), plant, ft, sdns, variant)
    return files, problems, sig


def _assign(units, cands):
    """Name units so scene names strictly increase with id.

    A unit is named only when every increasing assignment consistent with
    the candidate sets gives it the same scene.
    """
    fixed = {}
    for _ in range(len(units) + 1):
        changed = False
        for i in range(len(units)):
            if i in fixed:
                continue
            lo = max((fixed[j] for j in fixed if j < i), default="")
            hi = min((fixed[j] for j in fixed if j > i), default="\uffff")
            fit = [c for c in cands[i] if lo < c < hi]
            if len(fit) == 1:
                fixed[i] = fit[0]
                changed = True
        if not changed:
            break
    i = 0
    while i < len(units):
        if i in fixed:
            i += 1
            continue
        j = i
        while j < len(units) and j not in fixed:
            j += 1
        lo, hi = fixed.get(i - 1, ""), fixed.get(j, "\uffff")
        run, sols = list(range(i, j)), []

        def walk(k, prev, acc):
            if len(sols) > 1:
                return
            if k == len(run):
                sols.append(list(acc))
                return
            for c in sorted(cands[run[k]]):
                if prev < c < hi:
                    walk(k + 1, c, acc + [c])

        if len(run) <= 12:
            walk(0, lo, [])
        if len(sols) == 1:
            fixed.update(zip(run, sols[0]))
        i = j
    return fixed


def name_scenes(assets, configs, templates=None):
    """-> ({asset_id: (path, source)}, report, problems).

    ``templates`` ({scene: CN relative names}) breaks ties between scenes
    the byte joins leave open: candidates whose CN file-kind signature
    equals the unit's are kept (scenes absent from the CN build always are).
    It never removes the last candidate.
    """
    templates = templates or {}
    H = {aid: (read(src, off, size, HEAD), size) for _, aid, src, off, size in assets}
    loc = {aid: (src, off, size) for _, aid, src, off, size in assets}

    def rd(i):
        return read(*loc[i])

    ids = sorted(H)
    report, problems = Counter(), {}
    anchors = {}
    for i in ids:
        h, size = H[i]
        if size < 32:
            continue
        nb, ne = struct.unpack_from("<2I", h)
        if not (0 < nb < size // 20 and ne * 4 < size):
            continue
        cb = collider_block(rd(i))
        if cb is not None:
            anchors[i] = cb[2]
    tails, keys = {}, {}
    for i in ids:
        v = brg_tail_at(H, i)
        if v:
            names = BRG_VARIANTS[v]
            tails[i] = len(names)
            if "tileMeshIndexer" in names:
                keys[i] = (_index_count(rd(i + names.index("tileMeshIndexer"))),
                           _index_count(rd(i + names.index("tileMatIndexer"))))
    first, end = min(anchors), max(t + n for t, n in tails.items())
    missing = [j for j in range(first, end) if j not in H]
    if missing:
        raise ValueError(f"scene block {first}..{end} has named or absent ids, e.g. {missing[:5]}")
    variant_of = {}
    for t, n in tails.items():
        variant_of[t] = brg_tail_at(H, t)
    units = _units(anchors, tails, end)
    report["scene_block"] = f"{first}..{end - 1}"

    cn_sig = {s: _signature(r) for s, r in templates.items()}
    layouts, cands = [], []
    for u in units:
        files, probs, sig = _layout(H, u, rd, variant_of)
        layouts.append((files, probs, sig))
        c = set(configs)
        if u["anchor"] is not None:
            c = {s for s in c if configs[s]["colliders"] == anchors[u["anchor"]]}
        if u["tail"] is not None and u["tail"] in keys:
            c = {s for s in c if (configs[s]["meshes"], configs[s]["mats"]) == keys[u["tail"]]}
        if len(c) > 1:
            # the CN layout is only a tie-break: PC adds/drops optional sound
            # files, so it must never overrule a byte join that is already unique
            same = {s for s in c if s not in cn_sig or cn_sig[s] == sig}
            c = same or c
        cands.append(c)
    fixed = _assign(units, cands)

    out = {}
    for k, u in enumerate(units):
        files, probs, sig = layouts[k]
        probs = list(probs)
        scene = fixed.get(k)
        kind = ("anchor" if u["anchor"] is not None else "free") + ("+tail" if u["tail"] is not None else "")
        if scene is None:
            report[("unit_unnamed", kind)] += 1
            probs.append(f"{len(cands[k])} candidates: {sorted(cands[k])[:6]}")
            problems[u["start"]] = probs
            continue
        src_t = "scene_template" if u["anchor"] is not None else "scene_order"
        cn_ft = [r for r in templates.get(scene, []) if r.startswith("Sound/FootStep/")]
        for j, v in sorted(files.items()):
            rel, why = v if isinstance(v, tuple) else (v, None)
            if rel.startswith("Sound/FootStep/#"):
                n = int(rel.rsplit("#", 1)[1])
                if len(cn_ft) != sig[3]:
                    probs.append(f"id {j}: FootStep file {n} of {sig[3]}, CN template has {len(cn_ft)}")
                    continue
                rel = cn_ft[n]
            out[j] = (f"{PREFIX}{scene}/{rel}", why or src_t)
        if probs:
            problems[u["start"]] = probs
        report[("unit_named", kind)] += 1
    for _, why in out.values():
        report[why] += 1
    report["unnamed_left_in_block"] = (end - first) - len(out)
    return out, report, problems


def apply(db, layer="patch", refresh=False, dry_run=False):
    configs = scene_configs(db, refresh)
    assets = unnamed_scene_assets(db, layer)
    named, report, problems = name_scenes(assets, configs, cn_templates())
    report["_problems"] = problems
    mid = {aid: m for m, aid, *_ in assets}
    if not dry_run:
        db.executemany("UPDATE m_assets SET path = ?, path_source = ? WHERE manifest_id = ? AND asset_id = ?",
                       ((p, why, mid[aid], aid) for aid, (p, why) in named.items()))
        db.commit()
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(MANIFEST_DB))
    ap.add_argument("--layer", default="patch", choices=("patch", "builtin"))
    ap.add_argument("--refresh-configs", action="store_true", help="re-read collider/assetInfos configs with UnityPy")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    rep = apply(sqlite3.connect(a.db), a.layer, a.refresh_configs, a.dry_run)
    problems = rep.pop("_problems")
    for k, v in sorted(rep.items(), key=str):
        print(k, v)
    out = LAB_ROOT / "reports" / "scenes.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"counts": {str(k): v for k, v in rep.items()},
                               "problems": {str(k): v for k, v in sorted(problems.items())}},
                              indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(problems)} units with problems -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
