"""Classify the raw_* YooAsset packages by content signature.

    python -m azurlab.raw_classify [--db data/index.sqlite]

Raw packages are YooAsset "RawFile" bundles: each `.r` payload is the original
file bytes (no UnityFS wrapper), so they are identified by magic only.  The
manifest that names them is not decoded yet (see METHOD.md "Open questions"), so
this table records kind + size + a short head hex for later joins.

Kinds recognised (structural only; contents are not parsed here):
  wwise_pck   `AKPK` Wwise file package (banks + streamed .wem)
  cri_usm     `CRID` CRI Sofdec2 USM video
  unityfs     a UnityFS archive (static_package, one patch raw_base file)
  zip         `PK\\x03\\x04`
  lua_text    plain text starting with `return`
  mj_blob     `MJ\\0\\0` Manjuu container (unknown)
  cpmv/cdph   4CC-tagged blobs in raw_base (unknown)
  jj_blob     `J;J\\x60` frequent raw_nostreaming head (unknown, likely encrypted)
  f32_triplet first 12 bytes are three plausible float32 (world-grid cells?)
  protobuf    leading varint tag 0xc8 0x8c (field 1, wire 0)
  other
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import struct
import sys
from multiprocessing import Pool

from .paths import INDEX_DB, LAYERS
from .vfs import payload_dir

RAW_PACKAGES = ("raw_base_package", "raw_nostreaming_package", "raw_streaming_package", "static_package")


def classify(head: bytes) -> str:
    if head.startswith(b"AKPK"):
        return "wwise_pck"
    if head.startswith(b"CRID"):
        return "cri_usm"
    if head.startswith(b"UnityFS"):
        return "unityfs"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"return"):
        return "lua_text"
    if head.startswith(b"MJ\0\0"):
        return "mj_blob"
    if head[:4] in (b"CPMV", b"CDPH"):
        return head[:4].decode().lower()
    if head.startswith(b"J;J`"):
        return "jj_blob"
    if len(head) >= 4 and head[:4] == b"\0\0\0\0" and len(set(head)) == 1:
        return "zeros"
    if len(head) >= 12:
        fs = struct.unpack_from("<3f", head)
        if all(f == f and abs(f) < 1e6 and (f == 0 or abs(f) >= 1) and float(f).is_integer() for f in fs):
            return "f32_triplet"
    if head[:1] == b"\xc8":
        return "protobuf"
    return "other"


def _probe(path):
    with open(path, "rb") as f:
        head = f.read(64)
    return path, classify(head), head[:16].hex()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(INDEX_DB))
    args = ap.parse_args(argv)
    jobs = []
    for layer, base in LAYERS.items():
        for pkg in RAW_PACKAGES:
            d = payload_dir(layer, pkg)
            if not d.is_dir():
                continue
            with os.scandir(d) as it:
                for e in it:
                    if e.is_file() and e.name.endswith(".r"):
                        rel = os.path.relpath(e.path, base).replace("\\", "/")
                        jobs.append((e.path, layer, pkg, rel, e.stat().st_size))
    db = sqlite3.connect(args.db)
    db.execute("DROP TABLE IF EXISTS raw_files")
    db.execute("CREATE TABLE raw_files(layer TEXT, package TEXT, relpath TEXT, size INTEGER, kind TEXT, head TEXT)")
    meta = {j[0]: j for j in jobs}
    with Pool(8) as pool:
        rows = []
        for path, kind, head in pool.imap_unordered(_probe, list(meta), chunksize=64):
            _, layer, pkg, rel, size = meta[path]
            rows.append((layer, pkg, rel, size, kind, head))
    db.executemany("INSERT INTO raw_files VALUES(?,?,?,?,?,?)", rows)
    db.commit()
    for r in db.execute("SELECT layer, package, kind, COUNT(*), ROUND(SUM(size)/1048576.0,1) FROM raw_files "
                        "GROUP BY 1,2,3 ORDER BY 1,2,4 DESC"):
        print(*r, sep="\t")
    return 0


if __name__ == "__main__":
    sys.exit(main())
