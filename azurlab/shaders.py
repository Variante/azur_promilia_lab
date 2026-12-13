"""Name every Shader object in the index.

    python -m azurlab.shaders [--jobs 8]

`peek_name()` cannot read a Shader's name: since Unity 5.5 it lives in
`m_ParsedForm.m_Name`, after the property and sub-shader tables, so the main
index stores Shaders nameless.  This pass parses each Shader once and fills
`shader_names(cab, path_id, name, keywords)` (cab lower-case, matching the
`cabs`/`externals` tables), which `export.shader_name()` uses to label
materials without loading the 85 MB `d_u_s` shader bundle.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from multiprocessing import Pool

from .paths import INDEX_DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS shader_names (
  cab TEXT NOT NULL, path_id INTEGER NOT NULL, name TEXT, archive_id INTEGER,
  PRIMARY KEY (cab, path_id));
"""


def _job(args):
    db, aid, pids = args
    from .export import load_env
    from .query import connect
    con = connect(db)
    env = load_env(con, {aid}, skip=())
    want = set(pids)
    out = []
    for o in env.objects:
        if o.type.name != "Shader" or o.path_id not in want:
            continue
        try:
            d = o.read_typetree()
            pf = d.get("m_ParsedForm") or {}
            name = pf.get("m_Name") or d.get("m_Name")
        except Exception as exc:  # keep going; record the failure
            name = f"<error {type(exc).__name__}>"
        out.append((o.assets_file.name.lower(), o.path_id, name, aid))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--db", default=str(INDEX_DB))
    a = ap.parse_args(argv)
    db = sqlite3.connect(a.db)
    db.executescript(SCHEMA)
    done = {r[0] for r in db.execute("SELECT DISTINCT archive_id FROM shader_names")}
    groups = {}
    for aid, pid in db.execute("SELECT o.archive_id, o.path_id FROM objects o JOIN bundle_best b "
                               "ON b.id = o.archive_id WHERE o.class = 'Shader'"):
        if aid not in done:
            groups.setdefault(aid, []).append(pid)
    jobs = [(a.db, aid, pids) for aid, pids in groups.items()]
    print(f"{len(jobs)} archives with unnamed shaders")
    n = 0
    with Pool(a.jobs) as pool:
        for rows in pool.imap_unordered(_job, jobs):
            db.executemany("INSERT OR REPLACE INTO shader_names VALUES (?,?,?,?)", rows)
            n += len(rows)
    db.commit()
    print(f"named {n} shaders;",
          db.execute("SELECT count(DISTINCT name) FROM shader_names").fetchone()[0], "distinct names")
    for name, c in db.execute("SELECT name, count(*) FROM shader_names GROUP BY 1 ORDER BY 2 DESC LIMIT 15"):
        print(f"  {c:5d}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
