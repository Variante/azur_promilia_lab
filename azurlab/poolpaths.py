"""Name every manifest asset from the game's own string pool.

    python -m azurlab.poolpaths [--layer patch|builtin|all]

`Config/VString/vstring.bytes` (raw_base_package, asset id 1) is an MMap
container holding the client's global string pool (`formats.StringPool`).
Its index space is shared with YooAsset asset ids: string *i* is the
original asset path of asset id *i* (string 1 is the pool's own path,
2.. are ``FixedStringReserved_n``, and the ids between assets hold table
text).  The game resolves asset ids to paths through this pool, so it is an
authoritative, per-build id -> path table that needs no outside data.

The pool is found by content (first raw_base payload that parses as a
StringPool), so the method does not depend on a known name.  Each layer
uses its own pool: builtin and patch ids are different builds.

Every manifest asset is written with ``path_source = 'vstring'`` unless it
already carries exactly that path (earlier sources are kept then, as
independent confirmations).  Disagreements with earlier names are listed in
reports/poolpaths_<layer>.json:

* ``platform`` -- same path after mapping the reference build's platform
  folders (Android -> Windows, Mobile -> Standalone); expected for names
  taken from the CN Android path list;
* ``conflict`` -- anything else; the pool name wins.

A pool string is only accepted when it starts with ``Assets/``; for raw_*
payloads the raw_classify kind is checked against the extension like
refpaths (bundle packages hold the asset inside a UnityFS, so no check).

Pipeline position: run it last (``manifest --db`` -> ``refpaths`` ->
``scenes`` -> ``poolpaths``).  The earlier steps name ids by id order and
byte structure without the pool; their agreement counts in the report are
an independent check of both methods.  On the patch layer they agreed on
every asset they named except the platform folders and one wrong reference
shift (fixed in refpaths); scenes.py put all 21,548 GI tile files in the
right scene.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path

from . import formats as F
from .paths import LAB_ROOT, LAYERS

MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"
RAW_DB = LAB_ROOT / "data" / "raw_index.sqlite"
PLATFORM = (("/Android/", "/Windows/"), ("/Mobile/", "/Standalone/"))


def _payloads(db, layer, package):
    return db.execute(
        "SELECT a.asset_id, f.name, b.offset, b.size FROM m_assets a "
        "JOIN manifests m ON m.id = a.manifest_id "
        "JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
        "JOIN m_files f ON f.manifest_id = b.manifest_id AND f.idx = b.file_idx "
        "WHERE m.layer = ? AND m.package = ? ORDER BY a.asset_id", (layer, package)).fetchall()


def _file(layer, package, name):
    root = LAYERS[layer] / package
    for p in (root / "BundleFiles" / name, root / name):
        if p.is_file():
            return p
    return None


def find_pool(db, layer):
    """-> (asset id, StringPool) of the layer's vstring, found by content."""
    for aid, name, off, size in _payloads(db, layer, "raw_base_package"):
        src = _file(layer, "raw_base_package", name)
        if src is None:
            continue
        with open(src, "rb") as f:
            f.seek(off)
            buf = f.read(size)
        if not F.is_mmap(buf):
            continue
        try:
            pool = F.StringPool(F.mmap_decode(buf))
        except ValueError:
            continue
        if pool.get(aid) and pool.get(aid).startswith("Assets/"):
            return aid, pool
    raise LookupError(f"no string pool in {layer} raw_base_package")


def _platform(p):
    for a, b in PLATFORM:
        p = p.replace(a, b)
    return p


def apply(db, layer, raw_db=None):
    from .refpaths import compatible
    kinds = {}
    if raw_db is not None:
        for pkg, rel, kind in raw_db.execute("SELECT package, relpath, kind FROM raw_files"):
            kinds[(pkg, rel.replace("\\", "/").rsplit("/", 1)[-1])] = kind
    pool_id, pool = find_pool(db, layer)
    rows = db.execute(
        "SELECT m.id, m.package, a.asset_id, a.path, a.path_source, f.name FROM m_assets a "
        "JOIN manifests m ON m.id = a.manifest_id "
        "JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
        "JOIN m_files f ON f.manifest_id = b.manifest_id AND f.idx = b.file_idx "
        "WHERE m.layer = ?", (layer,)).fetchall()
    report, diffs, updates = Counter(), [], []
    for mid, pkg, aid, old, src, fname in rows:
        s = pool.get(aid)
        if not s or not s.startswith("Assets/"):
            report[(pkg, "no_pool_path")] += 1
            continue
        kind = kinds.get((pkg, fname))
        # only raw payloads are the file itself; bundle packages hold the asset
        # inside a UnityFS, and 'other' means raw_classify did not recognise it
        if pkg.startswith("raw_") and kind != "other" and not compatible(s, kind):
            report[(pkg, "kind_mismatch")] += 1
            diffs.append({"id": aid, "package": pkg, "pool": s, "kind": kinds.get((pkg, fname))})
            continue
        if old == s:
            report[(pkg, "agree", src)] += 1
            continue
        if old is None:
            report[(pkg, "new")] += 1
        else:
            how = "platform" if _platform(old) == s else "conflict"
            report[(pkg, how, src)] += 1
            diffs.append({"id": aid, "package": pkg, "pool": s, "was": old, "source": src, "diff": how})
        updates.append((s, mid, aid))
    db.executemany("UPDATE m_assets SET path = ?, path_source = 'vstring' WHERE manifest_id = ? AND asset_id = ?",
                   updates)
    db.commit()
    return pool_id, len(pool), report, diffs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(MANIFEST_DB))
    ap.add_argument("--raw-db", default=str(RAW_DB))
    ap.add_argument("--layer", default="all", choices=("patch", "builtin", "all"))
    a = ap.parse_args(argv)
    db = sqlite3.connect(a.db)
    raw = sqlite3.connect(a.raw_db) if Path(a.raw_db).exists() else None
    out_dir = LAB_ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    for layer in (("patch", "builtin") if a.layer == "all" else (a.layer,)):
        pool_id, n, rep, diffs = apply(db, layer, raw)
        print(f"[{layer}] string pool = asset {pool_id}, {n} strings")
        for k, v in sorted(rep.items(), key=str):
            print("  " + " ".join(map(str, k)), v)
        out = out_dir / f"poolpaths_{layer}.json"
        out.write_text(json.dumps({"pool_asset_id": pool_id, "strings": n,
                                   "counts": {" ".join(map(str, k)): v for k, v in rep.items()},
                                   "diffs": diffs}, indent=1, ensure_ascii=False), encoding="utf-8")
    for r in db.execute("SELECT m.layer, m.package, m.n_assets, (SELECT count(path) FROM m_assets a "
                        "WHERE a.manifest_id = m.id) FROM manifests m"):
        print(f"-> {r[0]:8s} {r[1]:24s} asset paths {r[3]}/{r[2]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
