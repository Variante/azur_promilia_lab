"""Query the asset index.

    python -m azurlab.query stats
    python -m azurlab.query find  REGEX [--class Mesh] [--limit 50]
    python -m azurlab.query bundle NAME_OR_CONTAINER_REGEX     # files + dependency closure
    python -m azurlab.query tree  [--depth 4] [--prefix Assets/Arts]

`find` and `tree` read the `container_best` view (patch layer wins).
"""
from __future__ import annotations

import argparse
import collections
import re
import sqlite3
import sys

from .paths import INDEX_DB


def connect(db=None):
    con = sqlite3.connect(str(db or INDEX_DB))
    con.create_function("REGEXP", 2, lambda p, s: s is not None and re.search(p, s, re.I) is not None)
    return con


def dependency_closure(con, archive_ids):
    """Archives reachable through serialized-file externals (CAB names)."""
    todo = list(archive_ids)
    seen = set(todo)
    while todo:
        aid = todo.pop()
        for (dep,) in con.execute(
                "SELECT DISTINCT b.id FROM externals e JOIN cabs c ON c.cab = e.cab "
                "JOIN bundle_best b ON b.id = c.archive_id WHERE e.archive_id = ?", (aid,)):
            if dep not in seen:
                seen.add(dep)
                todo.append(dep)
    return seen


def cmd_stats(con, a):
    print("== payloads")
    for r in con.execute("SELECT layer, package, COUNT(*), ROUND(SUM(size)/1073741824.0,2), SUM(n_archives), "
                         "SUM(error IS NOT NULL) FROM files GROUP BY 1,2"):
        print("  layer=%s package=%s files=%d GiB=%s archives=%d errors=%d" % r)
    n_dup = con.execute("SELECT COUNT(*) FROM archives a JOIN files f ON f.id=a.file_id WHERE f.layer='builtin' "
                        "AND a.bundle_name IN (SELECT a2.bundle_name FROM archives a2 JOIN files f2 ON f2.id=a2.file_id "
                        "WHERE f2.layer='patch')").fetchone()[0]
    print(f"  built-in archives superseded by patch layer: {n_dup}")
    print(f"  archive errors: {con.execute('SELECT COUNT(*) FROM archives WHERE error IS NOT NULL').fetchone()[0]}")
    print("== objects by class (current = patch-preferred)")
    for r in con.execute("SELECT o.class, COUNT(*), ROUND(SUM(o.size)/1048576.0,1) FROM objects o "
                         "JOIN bundle_best b ON b.id=o.archive_id GROUP BY 1 ORDER BY 2 DESC LIMIT 40"):
        print("  %-28s %9d %10s MiB" % r)
    print("== container top-level folders")
    c = collections.Counter()
    for (p,) in con.execute("SELECT path FROM container_best"):
        c["/".join(p.split("/")[:3])] += 1
    for k, v in c.most_common(30):
        print(f"  {v:8d}  {k}")


def cmd_find(con, a):
    q = "SELECT path, class, bundle_name, layer, relpath FROM container_best WHERE path REGEXP ?"
    args = [a.regex]
    if a.cls:
        q += " AND class = ?"
        args.append(a.cls)
    q += " ORDER BY path LIMIT ?"
    args.append(a.limit)
    for r in con.execute(q, args):
        print("%s\t[%s]\t%s\t%s:%s" % r)


def cmd_bundle(con, a):
    ids = [r[0] for r in con.execute(
        "SELECT DISTINCT b.id FROM bundle_best b LEFT JOIN containers c ON c.archive_id=b.id "
        "WHERE b.bundle_name = ? OR c.path REGEXP ?", (a.name, a.name))]
    closure = dependency_closure(con, ids)
    print(f"{len(ids)} matched archives, {len(closure)} with dependencies")
    for aid in sorted(closure):
        r = con.execute("SELECT bundle_name, layer, relpath, offset, size FROM bundle_best WHERE id=?", (aid,)).fetchone()
        mark = "*" if aid in ids else " "
        print(f" {mark} {r[0]}  {r[1]}:{r[2]} @{r[3]} +{r[4]}")


def cmd_tree(con, a):
    c = collections.Counter()
    for (p,) in con.execute("SELECT path FROM container_best WHERE path LIKE ?", (a.prefix + "%",)):
        parts = p.split("/")
        for d in range(1, min(a.depth, len(parts) - 1) + 1):
            c["/".join(parts[:d])] += 1
    for k in sorted(c):
        print(f"{'  ' * (k.count('/'))}{k.rsplit('/', 1)[-1]}  ({c[k]})")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats")
    p = sub.add_parser("find")
    p.add_argument("regex")
    p.add_argument("--class", dest="cls")
    p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("bundle")
    p.add_argument("name")
    p = sub.add_parser("tree")
    p.add_argument("--depth", type=int, default=4)
    p.add_argument("--prefix", default="Assets/")
    a = ap.parse_args(argv)
    con = connect(a.db)
    {"stats": cmd_stats, "find": cmd_find, "bundle": cmd_bundle, "tree": cmd_tree}[a.cmd](con, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
