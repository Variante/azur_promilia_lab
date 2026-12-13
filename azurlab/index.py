"""Build the SQLite asset index over the default_package bundles.

    python -m azurlab.index [--layers patch builtin] [--jobs 12] [--limit N]

Every `.r` payload is split into its UnityFS archives (unityfs.split), each
archive is decrypted and opened with UnityPy, and the index records:

* files       one row per payload (layer, package, relative path, size)
* archives    one row per UnityFS archive (offset/size inside the payload,
              flags, AssetBundle name, object count)
* cabs        serialized files (CAB-...) inside each archive
* externals   serialized files each archive references (the real dependency
              graph; SBP leaves AssetBundle.m_Dependencies empty)
* containers  AssetBundle m_Container: original `Assets/...` path -> object
* objects     every object: class and (peeked) name

The run is resumable: payloads already indexed with the same size and mtime
are skipped.  Views `bundle_best` and `container_best` prefer the patch layer
when a bundle name exists in both layers.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
import traceback
from multiprocessing import Pool

from . import unityfs, vfs
from .crypto import setup_unitypy
from .paths import INDEX_DB

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, layer TEXT, package TEXT, relpath TEXT UNIQUE,
  size INTEGER, mtime REAL, n_archives INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS archives(
  id INTEGER PRIMARY KEY, file_id INTEGER, offset INTEGER, size INTEGER,
  flags INTEGER, bundle_name TEXT, n_objects INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS cabs(archive_id INTEGER, cab TEXT);
CREATE TABLE IF NOT EXISTS externals(archive_id INTEGER, cab TEXT);
CREATE TABLE IF NOT EXISTS containers(
  archive_id INTEGER, path TEXT, path_id INTEGER, class TEXT);
CREATE TABLE IF NOT EXISTS objects(
  archive_id INTEGER, cab TEXT, path_id INTEGER, class TEXT, name TEXT, size INTEGER);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS archives_file ON archives(file_id);
CREATE INDEX IF NOT EXISTS archives_name ON archives(bundle_name);
CREATE INDEX IF NOT EXISTS cabs_cab ON cabs(cab);
CREATE INDEX IF NOT EXISTS cabs_archive ON cabs(archive_id);
CREATE INDEX IF NOT EXISTS externals_archive ON externals(archive_id);
CREATE INDEX IF NOT EXISTS containers_path ON containers(path);
CREATE INDEX IF NOT EXISTS containers_archive ON containers(archive_id);
CREATE INDEX IF NOT EXISTS objects_archive ON objects(archive_id);
CREATE INDEX IF NOT EXISTS objects_class ON objects(class);
CREATE INDEX IF NOT EXISTS objects_name ON objects(name);
DROP VIEW IF EXISTS bundle_best;
CREATE VIEW bundle_best AS
  SELECT a.*, f.layer, f.package, f.relpath FROM archives a JOIN files f ON f.id = a.file_id
  WHERE a.bundle_name IS NOT NULL AND NOT (
    f.layer = 'builtin' AND EXISTS (
      SELECT 1 FROM archives a2 JOIN files f2 ON f2.id = a2.file_id
      WHERE a2.bundle_name = a.bundle_name AND f2.layer = 'patch'));
DROP VIEW IF EXISTS container_best;
CREATE VIEW container_best AS
  SELECT c.path, c.class, c.path_id, b.bundle_name, b.layer, b.relpath, b.offset, b.size, b.id AS archive_id
  FROM containers c JOIN bundle_best b ON b.id = c.archive_id;
"""

NAMELESS = {"Transform", "RectTransform", "MeshFilter", "MeshRenderer", "SkinnedMeshRenderer",
            "Animator", "BoxCollider", "SphereCollider", "CapsuleCollider", "MeshCollider",
            "CanvasRenderer", "LODGroup"}


def _index_payload(job):
    path, = job
    UnityPy = setup_unitypy()
    try:
        raw = open(path, "rb").read()
        headers = unityfs.split(raw)
    except Exception as exc:  # report the framing failure for this payload
        return path, [], f"split: {exc}"
    out = []
    for h in headers:
        rec = {"offset": h.offset, "size": h.size, "flags": h.flags, "bundle_name": None,
               "cabs": [], "externals": set(), "containers": [], "objects": [], "error": None}
        try:
            env = UnityPy.load(raw[h.offset:h.offset + h.size])
            classes = {}
            seen = set()
            for obj in env.objects:
                sf = obj.assets_file
                if id(sf) in seen:
                    continue
                seen.add(id(sf))
                rec["cabs"].append(sf.name.lower())
                for ext in getattr(sf, "externals", []):
                    rec["externals"].add(ext.path.rsplit("/", 1)[-1].lower())
            for obj in env.objects:
                cls = obj.type.name
                classes[obj.path_id] = cls
                nm = None
                if cls not in NAMELESS:
                    try:
                        nm = obj.peek_name()
                    except Exception:
                        nm = None
                rec["objects"].append((obj.assets_file.name, obj.path_id, cls, nm, obj.byte_size))
                if cls == "AssetBundle":
                    ab = obj.read()
                    rec["bundle_name"] = ab.m_Name
                    for cpath, info in ab.m_Container:
                        rec["containers"].append([cpath, info.asset.m_PathID])
            for c in rec["containers"]:
                c.append(classes.get(c[1]))
        except Exception as exc:
            rec["error"] = f"{type(exc).__name__}: {exc}"[:500]
        rec["externals"] = sorted(rec["externals"])
        out.append(rec)
    return path, out, None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--layers", nargs="*", default=["patch", "builtin"])
    ap.add_argument("--packages", nargs="*", default=["default_package"])
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--limit", type=int, default=0, help="index at most N new payloads (testing)")
    ap.add_argument("--db", default=str(INDEX_DB))
    args = ap.parse_args(argv)
    from .paths import DATA_DIR, setting
    if not DATA_DIR.is_dir():
        root, src = setting("game_root")
        ap.error(f"no AzurPromilia_Data under {root} ({src}); "
                 "set it with: python -m azurlab.paths --game-root <install folder>")

    db = sqlite3.connect(args.db)
    db.executescript(SCHEMA)
    known = {r[0]: (r[1], r[2]) for r in db.execute("SELECT relpath, size, mtime FROM files")}
    todo = [pf for pf in vfs.iter_payloads(args.layers, args.packages)
            if known.get(pf.relpath) != (pf.size, pf.mtime)]
    todo.sort(key=lambda pf: -pf.size)  # big payloads first balances the pool
    if args.limit:
        todo = todo[:args.limit]
    meta = {str(pf.path): pf for pf in todo}
    total_bytes = sum(pf.size for pf in todo)
    print(f"[index] {len(todo)} payloads, {total_bytes / 2**30:.1f} GiB to index", flush=True)

    t0 = time.time()
    done_bytes = 0
    n_err = 0
    with Pool(args.jobs) as pool:
        for i, (path, recs, err) in enumerate(
                pool.imap_unordered(_index_payload, [(str(pf.path),) for pf in todo], chunksize=1), 1):
            pf = meta[path]
            old = db.execute("SELECT id FROM files WHERE relpath=?", (pf.relpath,)).fetchone()
            if old:
                _delete_file(db, old[0])
            cur = db.execute(
                "INSERT INTO files(layer,package,relpath,size,mtime,n_archives,error) VALUES(?,?,?,?,?,?,?)",
                (pf.layer, pf.package, pf.relpath, pf.size, pf.mtime, len(recs), err))
            fid = cur.lastrowid
            n_err += bool(err) + sum(bool(r["error"]) for r in recs)
            for r in recs:
                aid = db.execute(
                    "INSERT INTO archives(file_id,offset,size,flags,bundle_name,n_objects,error) VALUES(?,?,?,?,?,?,?)",
                    (fid, r["offset"], r["size"], r["flags"], r["bundle_name"], len(r["objects"]), r["error"])).lastrowid
                db.executemany("INSERT INTO cabs VALUES(?,?)", [(aid, c) for c in r["cabs"]])
                db.executemany("INSERT INTO externals VALUES(?,?)", [(aid, c) for c in r["externals"]])
                db.executemany("INSERT INTO containers VALUES(?,?,?,?)", [(aid, *c) for c in r["containers"]])
                db.executemany("INSERT INTO objects VALUES(?,?,?,?,?,?)", [(aid, *o) for o in r["objects"]])
            done_bytes += pf.size
            if i % 50 == 0 or i == len(todo):
                db.commit()
                el = time.time() - t0
                rate = done_bytes / max(el, 1e-6)
                eta = (total_bytes - done_bytes) / max(rate, 1)
                print(f"[index] {i}/{len(todo)} {done_bytes / 2**30:.1f} GiB "
                      f"{rate / 2**20:.0f} MiB/s errors={n_err} eta={eta / 60:.0f} min", flush=True)
    db.executescript(INDEXES)
    db.commit()
    db.close()
    print(f"[index] done in {(time.time() - t0) / 60:.1f} min, errors={n_err}")
    return 0


def _delete_file(db, fid):
    aids = [r[0] for r in db.execute("SELECT id FROM archives WHERE file_id=?", (fid,))]
    for t in ("cabs", "externals", "containers", "objects"):
        db.executemany(f"DELETE FROM {t} WHERE archive_id=?", [(a,) for a in aids])
    db.execute("DELETE FROM archives WHERE file_id=?", (fid,))
    db.execute("DELETE FROM files WHERE id=?", (fid,))


if __name__ == "__main__":
    sys.exit(main())
