"""Parse Manjuu's YooAsset binary manifests (`00_<package>_<version>.bytes`).

    python -m azurlab.manifest                     # summary of every manifest, both layers
    python -m azurlab.manifest --db                # also load tables into data/manifest.sqlite

The header is stock YooAsset 2.3.1 (`OOY\\0`, u16-length UTF-8 strings). After
it, Manjuu replaced every string with integers or **packed base-38 strings**,
so the file has no readable string pool:

    header      sign, FileVersion, EnableAddressable, LocationToLower,
                IncludeAssetGUID (bools), OutputNameStyle, BuildBundleType (i32),
                BuildPipeline, PackageName, PackageVersion, PackageNote (strings)
    assets      i32 n, n x 6 i32: bundle, asset_id, dep_start, n_deps, flags, index
    asset_deps  i32 n, n x i32 bundle ids  (asset i uses dep_start[i]..dep_start[i+1])
    bundles     i32 n, n x 14 u32: size (u64), crc, index, n_deps, dep_start,
                col6, col7, file, offset (u64), flags, index2, col13
    bundle_deps i32 n, n x i32 bundle ids
    bundle_guid i32 n, n x 16 B: packed name (10 + 12 chars)
    files       i32 n, n x 48 B: file name (12 + 12 chars, e.g. `<guid>.r`),
                file guid (10 + 12 chars), size (u64), u32, crc32

Packed strings: each u64 is a base-38 number whose most significant digit
is the first character; digit 0 = empty, 1..10 = `0`..`9`, 11..36 = `a`..`z`,
37 = `.`.  A bundle is a byte range (`offset`, `size`) inside one file, which
is how several AssetBundles share one `.r` payload.

Asset and bundle *names* are not in the manifest. Assets carry a numeric
`asset_id` (contiguous per package, so IDs are global across packages), and the
game resolves locations through its own id tables.  For `default_package` the
lab's index recovers each bundle's AssetBundle name and containers by joining
(file, offset, size); see `python -m azurlab.manifest --db`.
"""
from __future__ import annotations

import argparse
import sqlite3
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .paths import LAB_ROOT, LAYERS, PACKAGES

ALPHABET = "\0" + "0123456789" + "abcdefghijklmnopqrstuvwxyz" + "."
MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"


def unpack38(v) -> str:
    v = int(v)
    out = []
    while v:
        v, d = divmod(v, 38)
        out.append(ALPHABET[d])
    return "".join(reversed(out)).replace("\0", "")


def pack38(s: str) -> int:
    v = 0
    for ch in s:
        v = v * 38 + ALPHABET.index(ch)
    return v


@dataclass
class Manifest:
    path: Path
    header: dict
    assets: np.ndarray          # (n, 6) int32
    asset_deps: np.ndarray      # int32
    bundles: np.ndarray         # (n, 14) uint32
    bundle_deps: np.ndarray     # int32
    bundle_guid: np.ndarray     # (n, 2) uint64
    files: np.ndarray           # (n, 6) uint64 (raw 48-byte rows)
    extra: dict = field(default_factory=dict)

    # --- derived views -------------------------------------------------
    def bundle_size(self, i):
        return int(self.bundles[i, 0]) | int(self.bundles[i, 1]) << 32

    def bundle_offset(self, i):
        return int(self.bundles[i, 9]) | int(self.bundles[i, 10]) << 32

    def bundle_file(self, i):
        return int(self.bundles[i, 8])

    def bundle_name(self, i):
        g = self.bundle_guid[i]
        return unpack38(g[0]) + unpack38(g[1])

    def file_name(self, i):
        return unpack38(self.files[i, 0]) + unpack38(self.files[i, 1])

    def file_guid(self, i):
        return unpack38(self.files[i, 2]) + unpack38(self.files[i, 3])

    def file_size(self, i):
        return int(self.files[i, 4])

    def file_crc(self, i):
        return int(self.files[i, 5]) >> 32

    def file_u32(self, i):
        return int(self.files[i, 5]) & 0xFFFFFFFF

    def asset_dep_ids(self, i):
        lo = int(self.assets[i, 2])
        hi = int(self.assets[i + 1, 2]) if i + 1 < len(self.assets) else len(self.asset_deps)
        return self.asset_deps[lo:hi]

    def bundle_dep_ids(self, i):
        lo, n = int(self.bundles[i, 5]), int(self.bundles[i, 4])
        return self.bundle_deps[lo:lo + n]


def parse(path: Path) -> Manifest:
    b = Path(path).read_bytes()
    pos = 0

    def i32():
        nonlocal pos
        v = struct.unpack_from("<i", b, pos)[0]
        pos += 4
        return v

    def s():
        nonlocal pos
        n = struct.unpack_from("<H", b, pos)[0]
        pos += 2
        v = b[pos:pos + n].decode("utf-8")
        pos += n
        return v

    def arr(n, dtype, cols=None):
        nonlocal pos
        a = np.frombuffer(b, dtype=dtype, count=n * (cols or 1), offset=pos)
        pos += a.nbytes
        return a.reshape(n, cols) if cols else a

    if b[:4] != b"OOY\0":
        raise ValueError(f"{path}: not a YooAsset manifest")
    pos = 4
    h = {"FileVersion": s()}
    h["EnableAddressable"], h["LocationToLower"], h["IncludeAssetGUID"] = (bool(x) for x in b[pos:pos + 3])
    pos += 3
    h["OutputNameStyle"], h["BuildBundleType"] = i32(), i32()
    for k in ("BuildPipeline", "PackageName", "PackageVersion", "PackageNote"):
        h[k] = s()
    assets = arr(i32(), "<i4", 6)
    asset_deps = arr(i32(), "<i4")
    bundles = arr(i32(), "<u4", 14)
    bundle_deps = arr(i32(), "<i4")
    bundle_guid = arr(i32(), "<u8", 2)
    files = arr(i32(), "<u8", 6)
    if pos != len(b):
        raise ValueError(f"{path}: {len(b) - pos} trailing bytes after files table")
    return Manifest(Path(path), h, assets, asset_deps, bundles, bundle_deps, bundle_guid, files)


def find_manifests():
    for layer, root in LAYERS.items():
        for pkg in PACKAGES:
            d = root / pkg
            for sub in (d / "ManifestFiles", d):
                if sub.is_dir():
                    for p in sorted(sub.glob(f"00_{pkg}_*.bytes")):
                        yield layer, pkg, p


def check(m: Manifest, root: Path | None):
    """Cheap consistency checks; with `root`, compare file sizes on disk."""
    out = {}
    nb, nf = len(m.bundles), len(m.files)
    out["bundle_index_ok"] = bool((m.bundles[:, 3] == np.arange(nb)).all())
    out["asset_bundle_in_range"] = bool((m.assets[:, 0] < nb).all())
    out["file_in_range"] = bool((m.bundles[:, 8] < nf).all())
    ends = {}
    for i in range(nb):
        f = m.bundle_file(i)
        ends[f] = max(ends.get(f, 0), m.bundle_offset(i) + m.bundle_size(i))
    out["files_fully_covered"] = sum(1 for f, e in ends.items() if e == m.file_size(f))
    if root is not None:
        present = mismatched = 0
        for f in range(nf):
            p = root / m.file_name(f)
            if p.exists():
                present += 1
                mismatched += p.stat().st_size != m.file_size(f)
        out["files_on_disk"] = present
        out["size_mismatch"] = mismatched
    return out


def _index_tables(idx, layer, pkg):
    """(file name, offset, size) -> bundle name, and bundle name -> container paths."""
    names, conts = {}, {}
    if idx is None:
        return names, conts
    for rel, off, size, name in idx.execute(
            "SELECT f.relpath, a.offset, a.size, a.bundle_name FROM archives a JOIN files f "
            "ON f.id = a.file_id WHERE f.layer = ? AND f.package = ?", (layer, pkg)):
        names[(rel.replace("\\", "/").rsplit("/", 1)[-1], off, size)] = name
    for name, path in idx.execute(
            "SELECT DISTINCT a.bundle_name, c.path FROM containers c JOIN archives a ON a.id = c.archive_id "
            "JOIN files f ON f.id = a.file_id WHERE f.layer = ? AND f.package = ?", (layer, pkg)):
        conts.setdefault(name, set()).add(path)
    return names, conts


def resolve_paths(m: Manifest, bundle_names, conts, known):
    """Asset id -> (path, source).

    Asset ids are allocated in ordinal (`str` order) path order when a build
    first sees an asset, and an id keeps its path in later builds.  So within a
    bundle: ids already `known` take their path; the remaining ids, sorted,
    take the remaining container paths, sorted, when the counts agree.  A
    bundle with exactly one asset is the trivial case ('unique').
    """
    by_bundle = {}
    for r in m.assets:
        by_bundle.setdefault(int(r[0]), []).append(int(r[1]))
    out = {}
    for b, ids in by_bundle.items():
        paths = conts.get(bundle_names[b])
        if not paths:
            continue
        free = set(paths)
        rest = []
        for i in ids:
            p = known.get(i)
            if p is not None and p in free:
                out[i] = (p, "id")
                free.discard(p)
            else:
                rest.append(i)
        if rest and len(rest) == len(free):
            src = "unique" if len(ids) == 1 else "order"
            for i, p in zip(sorted(rest), sorted(free)):
                out[i] = (p, src)
    return out


def to_sqlite(items, db_path: Path, index_db: Path | None):
    """Write all manifests; builtin layers must come before patch layers in `items`."""
    db = sqlite3.connect(db_path)
    db.executescript("""
    DROP TABLE IF EXISTS manifests; DROP TABLE IF EXISTS m_files; DROP TABLE IF EXISTS m_bundles;
    DROP TABLE IF EXISTS m_assets; DROP TABLE IF EXISTS m_asset_deps;
    CREATE TABLE manifests(id INTEGER PRIMARY KEY, layer, package, version, note, path,
                           n_assets, n_bundles, n_files);
    CREATE TABLE m_files(manifest_id, idx, name, guid, size, u32, crc, PRIMARY KEY(manifest_id, idx));
    -- name_source: 'index' (this layer's file on disk) or 'guid' (same bundle guid in builtin)
    CREATE TABLE m_bundles(manifest_id, idx, guid, file_idx, offset, size, crc, flags, n_deps,
                           bundle_name, name_source, PRIMARY KEY(manifest_id, idx));
    -- path_source: 'unique' (one asset in bundle), 'order' (sorted id <-> sorted path), 'id' (carried by id)
    CREATE TABLE m_assets(manifest_id, idx, asset_id, bundle_idx, n_deps, flags, path, path_source,
                          PRIMARY KEY(manifest_id, idx));
    CREATE TABLE m_asset_deps(manifest_id, asset_idx, bundle_idx);
    """)
    idx = sqlite3.connect(f"file:{index_db}?mode=ro", uri=True) if index_db and index_db.exists() else None
    guid_names, known_paths, builtin_conts = {}, {}, {}
    for mid, (layer, pkg, m) in enumerate(items, 1):
        h = m.header
        db.execute("INSERT INTO manifests VALUES (?,?,?,?,?,?,?,?,?)",
                   (mid, layer, pkg, h["PackageVersion"], h["PackageNote"], str(m.path),
                    len(m.assets), len(m.bundles), len(m.files)))
        db.executemany("INSERT INTO m_files VALUES (?,?,?,?,?,?,?)",
                       ((mid, i, m.file_name(i), m.file_guid(i), m.file_size(i), m.file_u32(i), m.file_crc(i))
                        for i in range(len(m.files))))
        names, conts = _index_tables(idx, layer, pkg)
        if layer == "builtin":
            builtin_conts[pkg] = conts
        else:  # a patch bundle that is not downloaded has the builtin content
            conts = {**builtin_conts.get(pkg, {}), **conts}
        bnames, bsrc = [], []
        for i in range(len(m.bundles)):
            g = m.bundle_name(i)
            n = names.get((m.file_name(m.bundle_file(i)), m.bundle_offset(i), m.bundle_size(i)))
            src = "index" if n else None
            if n is None and (pkg, g) in guid_names:
                n, src = guid_names[(pkg, g)], "guid"
            if n is not None:
                guid_names.setdefault((pkg, g), n)
            bnames.append(n)
            bsrc.append(src)
        db.executemany("INSERT INTO m_bundles VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       ((mid, i, m.bundle_name(i), m.bundle_file(i), m.bundle_offset(i), m.bundle_size(i),
                         int(m.bundles[i, 2]), int(m.bundles[i, 11]), int(m.bundles[i, 4]), bnames[i], bsrc[i])
                        for i in range(len(m.bundles))))
        kp = known_paths.setdefault(pkg, {})
        paths = resolve_paths(m, bnames, conts, kp)
        for aid, (p, _) in paths.items():
            kp.setdefault(aid, p)
        db.executemany("INSERT INTO m_assets VALUES (?,?,?,?,?,?,?,?)",
                       ((mid, int(r[5]), int(r[1]), int(r[0]), int(r[3]), int(r[4]),
                         *paths.get(int(r[1]), (None, None))) for r in m.assets))
        db.executemany("INSERT INTO m_asset_deps VALUES (?,?,?)",
                       ((mid, i, int(d)) for i in range(len(m.assets)) for d in m.asset_dep_ids(i)))
    db.executescript("""
    CREATE INDEX m_assets_id ON m_assets(asset_id);
    CREATE INDEX m_assets_path ON m_assets(path);
    CREATE INDEX m_bundles_name ON m_bundles(bundle_name);
    CREATE INDEX m_bundles_guid ON m_bundles(guid);
    CREATE INDEX m_asset_deps_asset ON m_asset_deps(manifest_id, asset_idx);
    """)
    db.commit()
    return db


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", nargs="?", const=str(MANIFEST_DB), help="write tables to this SQLite file")
    ap.add_argument("--index", default=str(LAB_ROOT / "data" / "index.sqlite"))
    a = ap.parse_args(argv)
    items = []
    for layer, pkg, p in find_manifests():
        m = parse(p)
        h = m.header
        root = p.parent.parent / "BundleFiles" if p.parent.name == "ManifestFiles" else p.parent
        c = check(m, root)
        ids = m.assets[:, 1]
        print(f"{layer:8s} {pkg:24s} v{h['PackageVersion']:8s} {h['PackageNote']}  assets={len(m.assets):7d} "
              f"ids={ids.min() if len(ids) else '-'}..{ids.max() if len(ids) else '-'}  "
              f"bundles={len(m.bundles):7d} files={len(m.files):6d}  {c}")
        items.append((layer, pkg, m))
    if a.db:
        items.sort(key=lambda t: t[0] != "builtin")
        db = to_sqlite(items, Path(a.db), Path(a.index))
        for r in db.execute("SELECT m.layer, m.package, m.n_bundles, (SELECT count(bundle_name) FROM m_bundles b "
                            "WHERE b.manifest_id = m.id), m.n_assets, (SELECT count(path) FROM m_assets a "
                            "WHERE a.manifest_id = m.id) FROM manifests m"):
            print(f"-> {r[0]:8s} {r[1]:24s} bundles named {r[3]}/{r[2]}  asset paths {r[5]}/{r[4]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
