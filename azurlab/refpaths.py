"""Name unresolved manifest assets from a reference asset-id -> path table.

The PC manifests give every asset a numeric id but no path; `manifest.py`
recovers paths from the Unity containers of each bundle.  Assets without
containers -- every raw_* package entry, the `d_u_s` shader-variant bundle,
and one bundle whose file is not installed -- stay unnamed there.

A reference table from another client of the same game closes most of them:
`X-Zero-L/AzurPromiliaData` publishes `CN/asset-paths.json`
(`{package: {asset_id: {bundle_id, path}}}`) taken from the CN Android client.
Its ids are not the PC ids, but both builds allocate them the same way: one
counter, packages in the order static -> raw_streaming -> raw_nostreaming ->
raw_base -> default, ordinal path order inside a package.  So a block of ids
whose paths are identical on both platforms differs by a constant shift.

Two rules, both checked before a path is written:

* ``ref_gap`` -- inside one manifest, a run of unnamed ids bounded by named
  anchors whose reference ids have the same shift on both sides and span the
  same number of ids takes the reference paths at that shift.
* ``ref_rule`` -- raw packages have no anchors, so `RAW_RULES` lists id blocks
  with their shift.  Each was established by aligning the packages' contents
  (see METHOD.md "Raw package names"); a block is written only when every entry's
  reference extension agrees with the payload kind `raw_classify` gave the
  PC file (`.pck` <-> `wwise_pck`, `.usm` <-> `cri_usm`, `.json` <-> `jj_blob`,
  `.bin` <-> `protobuf`).

Media paths keep the reference platform folder (`Video/Mobile`,
`WwiseData/.../Android`): the id proves which entry it is, not the PC folder
name.  The raw_streaming Video block has one PC-only USM; its position is
proven in `RAW_INSERTS` and the block is split into two shifts around it.
Wwise packages are not named this way: their names (``bank_N``,
``streamed_N``...) number a per-platform packing, so PC and reference
packages with the same number do not hold the same banks.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path

from .paths import LAB_ROOT

MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"
RAW_DB = LAB_ROOT / "data" / "raw_index.sqlite"
REF_JSON = LAB_ROOT / "data" / "external" / "AzurPromiliaData" / "asset-paths.json"

# (package, first PC id, last PC id, PC id - reference id).  PC builtin
# 2868078 + patch, reference CN Android 1.0.1 / resource 3292500.
RAW_RULES = [
    ("raw_streaming_package", 298, 1957, 0),         # NewTableMMap, Config/Task, NewNavData, Program/GM
    ("raw_streaming_package", 25911, 26253, 21587),  # Video/Mobile USMs before the PC-only one
    ("raw_streaming_package", 26255, 26283, 21588),  # Video/Mobile USMs after it (see RAW_INSERTS)
    ("raw_streaming_package", 27212, 27216, 21846),  # ResourcesLang/chs/Video story USMs
    ("raw_nostreaming_package", 27217, 31163, 21846),  # Lua/64 bytecode + Config/World json
    ("raw_base_package", 1, 1, 0),                    # Config/VString/vstring.bytes
    ("raw_base_package", 31164, 31176, 21846),        # VString, login video, Wwise base banks, logos
    ("raw_base_package", 1633343, 1633352, 21672),    # CodeRes/HybridCLR/HotfixDlls (cdph/cpmv pairs)
    ("raw_base_package", 1637823, 1637824, 21503),    # kr vo_titlecall banks
    ("raw_streaming_package", 1633552, 1633553, 21668),  # later build: battle_boss_6110008 USM pair
    ("raw_streaming_package", 1635811, 1635812, 21466),  # later build: usm_101591 pair (anchored by
    ("raw_nostreaming_package", 1635813, 1635813, 21466),  # default ids 1635814+ at the same shift)
]

# PC entries with no reference counterpart whose name is still proven:
# (package, PC id, path, evidence).
RAW_INSERTS = [
    # The PC video block has 373 USMs against 372 in the reference.  The PC
    # string pool holds exactly the reference usm_* names plus "usm_440343",
    # which sorts directly before usm_440343_199001 ('.' < '_').  Placing it
    # at PC 26254 makes 34 of 35 sibling pairs (_199001/_199002 and
    # X/X_tishen) frame-count equal; usm_440343_199001/2 become 4841/4841.
    ("raw_streaming_package", 26254, "Assets/ResourcesAssets/Video/Mobile/Story/usm_440343.usm",
     "string pool name + sibling frame counts"),
]

_KIND_OF_EXT = {"pck": {"wwise_pck"}, "usm": {"cri_usm"}, "json": {"jj_blob"}}
_EXT_OF_KIND = {"wwise_pck": {"pck"}, "cri_usm": {"usm"}, "jj_blob": {"json"}, "cdph": {"bytes"},
                "cpmv": {"bytes"}, "protobuf": {"bin", "bytes"}}


def load_reference(path: Path = REF_JSON):
    """package -> {ref id: path}."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return {pkg: {int(k): v["path"] for k, v in m.items()} for pkg, m in d.items()}


def _ext(p):
    name = p.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def compatible(path, kind):
    e = _ext(path)
    if kind in (None, "absent"):
        return True
    if e in _KIND_OF_EXT and kind not in _KIND_OF_EXT[e]:
        return False
    if kind in _EXT_OF_KIND and e not in _EXT_OF_KIND[kind]:
        return False
    return True


def gap_fill(assets, ref):
    """assets: sorted [(asset_id, path|None)]; ref: {ref id: path} -> {asset_id: path}."""
    inv = {p: k for k, p in ref.items()}
    used = {p for _, p in assets if p}
    out = {}
    i, n = 0, len(assets)
    while i < n:
        if assets[i][1] is not None:
            i += 1
            continue
        j = i
        while j < n and assets[j][1] is None:
            j += 1
        if i > 0 and j < n:
            (a, pa), (b, pb) = assets[i - 1], assets[j]
            ra, rb = inv.get(pa), inv.get(pb)
            if ra is not None and rb is not None and a - ra == b - rb:
                s = a - ra
                cand = [ref.get(x - s) for x, _ in assets[i:j]]
                if all(cand) and not (set(cand) & used) and len(set(cand)) == len(cand):
                    out.update({x: p for (x, _), p in zip(assets[i:j], cand)})
        i = j
    return out


def apply(db: sqlite3.Connection, ref, raw_db: sqlite3.Connection | None):
    kinds = {}
    if raw_db is not None:
        for pkg, rel, kind in raw_db.execute("SELECT package, relpath, kind FROM raw_files"):
            kinds[(pkg, rel.replace("\\", "/").rsplit("/", 1)[-1])] = kind
    report = Counter()
    for mid, layer, pkg in db.execute("SELECT id, layer, package FROM manifests").fetchall():
        rows = db.execute(
            "SELECT a.idx, a.asset_id, a.path, f.name FROM m_assets a "
            "JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
            "JOIN m_files f ON f.manifest_id = b.manifest_id AND f.idx = b.file_idx "
            "WHERE a.manifest_id = ? ORDER BY a.asset_id", (mid,)).fetchall()
        r = ref.get(pkg, {})
        new = {}
        for aid, p in gap_fill([(aid, p) for _, aid, p, _ in rows], r).items():
            new[aid] = (p, "ref_gap")
        file_of = {aid: fn for _, aid, _, fn in rows}
        unnamed = {aid for _, aid, p, _ in rows if p is None}
        for rpkg, lo, hi, s in RAW_RULES:
            if rpkg != pkg:
                continue
            block = sorted(a for a in unnamed if lo <= a <= hi)
            cand = [(a, r.get(a - s)) for a in block]
            if not block or not all(p for _, p in cand):
                report[(layer, pkg, f"{lo}..{hi}", "missing_ref")] += len(block)
                continue
            bad = [(a, p) for a, p in cand if not compatible(p, kinds.get((pkg, file_of[a])))]
            if bad:
                report[(layer, pkg, f"{lo}..{hi}", "kind_mismatch")] += len(bad)
                continue
            new.update({a: (p, "ref_rule") for a, p in cand})
        for rpkg, a, p, _ in RAW_INSERTS:
            if rpkg == pkg and a in unnamed:
                if compatible(p, kinds.get((pkg, file_of[a]))):
                    new[a] = (p, "ref_insert")
                else:
                    report[(layer, pkg, a, "kind_mismatch")] += 1
        db.executemany("UPDATE m_assets SET path = ?, path_source = ? WHERE manifest_id = ? AND asset_id = ?",
                       ((p, src, mid, aid) for aid, (p, src) in new.items()))
        for _, (_, src) in new.items():
            report[(layer, pkg, src)] += 1
    db.commit()
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(MANIFEST_DB))
    ap.add_argument("--raw-db", default=str(RAW_DB))
    ap.add_argument("--ref", default=str(REF_JSON))
    a = ap.parse_args(argv)
    db = sqlite3.connect(a.db)
    raw = sqlite3.connect(a.raw_db) if Path(a.raw_db).exists() else None
    for k, v in sorted(apply(db, load_reference(Path(a.ref)), raw).items()):
        print(" ".join(map(str, k)), v)
    for r in db.execute("SELECT m.layer, m.package, m.n_assets, (SELECT count(path) FROM m_assets a "
                        "WHERE a.manifest_id = m.id) FROM manifests m"):
        print(f"-> {r[0]:8s} {r[1]:24s} asset paths {r[3]}/{r[2]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
