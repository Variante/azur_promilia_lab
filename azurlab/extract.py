"""Extract the raw_* YooAsset packages of the installed client to plain files.

    python -m azurlab.extract [--layer patch] [--out exports/raw]
                              [--only tables,strings,lua,json,proto,audio,video,other]
                              [--unluac unluac.jar]

The manifest DB (`python -m azurlab.manifest --db` then
`python -m azurlab.refpaths`) supplies every raw asset with its payload file,
byte range and -- where known -- its original path.  Each payload is routed by
its *content*, not by its name, through the readers in `formats.py`:

=========  =====================================  ==============================
route      detection                              output
=========  =====================================  ==============================
tables     MMap + LRGB1001 table index            tables/<name>.json (text keys
                                                  resolved through the string
                                                  pool and language tables)
strings    MMap string pool (vstring.bytes)       strings/vstring.tsv (optional)
mmap       other MMap containers                  <path>.dec (decrypted body)
lua        XOR 0x40, RSA-verified, ``\\x1bLua``    lua/<chunk path>.luac (+ .lua)
json       XOR 0x40, JSON text                    <path>
proto      XOR 0x40, protobuf descriptor set      proto/<name>.pb + .json
task       Config/Task/*.bin, plain protobuf      <path>.json schemaless tree;
           wire, parses exactly                   handler ids (field 1001) named
                                                  via the common_condition table
nav        NewNavData A* graph files: settings    <path>/<member>.json (zip),
           ZIP, 'MJ' graph meta                   <path>.json (meta); tiles raw
audio      ``AKPK``                               audio/<pck>/[<lang>/]<bank name>.bnk,
                                                  <media id>.wem; audio/index.tsv
           SoundbanksInfo (event records whose    audio/SoundbanksInfo.events.tsv
           ids are FNV-1 of their pool names)     (event, id, bank, durations)
video      ``CRID``                               <path>.usm
other      anything else (plain binary)           <path or id>.bin, undecoded
=========  =====================================  ==============================

`report.json` in the output root lists every asset with its route, payload
file, range, sha256 of the decoded output and the verification it passed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import struct
import subprocess
from collections import Counter
from pathlib import Path

from . import formats as F
from .paths import EXPORT_DIR, LAB_ROOT, LAYERS

MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"
ROUTES = ("tables", "strings", "mmap", "lua", "json", "proto", "task", "nav", "audio", "video", "other")
STRIP = "Assets/ResourcesAssets/"


def locate(package, name):
    for layer in ("patch", "builtin"):
        root = LAYERS[layer] / package
        for p in (root / "BundleFiles" / name, root / name):
            if p.is_file():
                return p
    return None


def raw_assets(db, layer):
    return db.execute(
        "SELECT m.package, a.asset_id, a.path, f.name, b.offset, b.size FROM m_assets a "
        "JOIN manifests m ON m.id = a.manifest_id "
        "JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
        "JOIN m_files f ON f.manifest_id = b.manifest_id AND f.idx = b.file_idx "
        "WHERE m.layer = ? AND m.package LIKE 'raw_%' ORDER BY a.asset_id", (layer,)).fetchall()


def rel_name(path, package, aid, ext=".bin"):
    if path:
        return path[len(STRIP):] if path.startswith(STRIP) else path
    return f"_unnamed/{package}/{aid}{ext}"


class Extractor:
    def __init__(self, out: Path, only, unluac=None):
        self.out, self.only, self.unluac = out, set(only), unluac
        self.report, self.counts = [], Counter()
        self.strings = None
        self.pending_tables = []
        self.pending_tasks = []
        self.handlers = {}
        self._wwise = None
        self.audio_index = []

    def write(self, rel, data: bytes):
        p = self.out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def note(self, route, aid, path, src, rng, outputs, check):
        self.counts[route] += 1
        self.report.append({"asset_id": aid, "path": path, "route": route, "file": src, "range": rng,
                            "outputs": outputs, "check": check})

    # ---------------------------------------------------------------- routing
    def handle(self, package, aid, path, src: Path, off, size):
        with open(src, "rb") as f:
            f.seek(off)
            buf = f.read(size)
        rng = [off, size]
        if F.is_mmap(buf):
            plain = F.mmap_decode(buf)
            try:
                sp = F.StringPool(plain)
            except ValueError:
                sp = None
            if sp is not None:
                self.strings = sp
                if "strings" in self.only:
                    rel = "strings/" + Path(rel_name(path, package, aid)).stem + ".tsv"
                    lines = (f"{i}\t{json.dumps(sp.get(i), ensure_ascii=False)}" for i in range(1, len(sp)))
                    h = self.write(rel, ("\n".join(lines) + "\n").encode("utf-8"))
                    return self.note("strings", aid, path, src.name, rng, {rel: h}, "string pool sections")
                return self.note("strings", aid, path, src.name, rng, {}, "string pool sections")
            try:
                idx = F.table_index(plain)
            except Exception:
                idx = None
            if idx:
                self.pending_tables.append((aid, path, src.name, rng, plain, idx))
                return
            if "mmap" in self.only:
                rel = rel_name(path, package, aid) + ".dec"
                return self.note("mmap", aid, path, src.name, rng, {rel: self.write(rel, plain)}, "MMap key block")
            return self.note("mmap", aid, path, src.name, rng, {}, "MMap key block")
        if buf[:4] == b"AKPK":
            return self.audio(package, aid, path, src, rng, buf)
        if F.is_soundbanks_info(buf, self.strings):
            return self.soundbanks(aid, path, package, src, rng, buf)
        if buf[:4] == b"CRID":
            rel = rel_name(path, package, aid, ".usm")
            outs = {rel: self.write(rel, buf)} if "video" in self.only else {}
            return self.note("video", aid, path, src.name, rng, outs, "CRID header")
        plain = F.raw_decode(buf)
        key, body = F.signed_payload(plain)
        if key and body[:4] == b"\x1bLua":
            return self.lua(aid, path, package, src, rng, body, key)
        text = body[3:] if body[:3] == b"\xef\xbb\xbf" else body
        if path and path.endswith(".json") or text.lstrip()[:1] in (b"{", b"["):
            try:
                json.loads(text.decode("utf-8"))
                rel = rel_name(path, package, aid, ".json")
                outs = {rel: self.write(rel, body)} if "json" in self.only else {}
                return self.note("json", aid, path, src.name, rng, outs, f"XOR 0x40, JSON parses, signature {key}")
            except (UnicodeDecodeError, ValueError):
                pass
        if path and path.endswith(".pb.bytes.bytes"):
            return self.proto(aid, path, src, rng, body)
        if path and "/Config/Task/" in path and path.endswith(".bin"):
            F.pb_fields(buf)  # must parse exactly; raises otherwise
            self.pending_tasks.append((aid, path, src.name, rng, buf))
            return
        if path and "/NewNavData/" in path and self.nav(package, aid, path, src, rng, buf):
            return
        rel = rel_name(path, package, aid)
        outs = {rel: self.write(rel, buf)} if "other" in self.only else {}
        self.note("other", aid, path, src.name, rng, outs, "undecoded, stored as installed")

    def lua(self, aid, path, package, src, rng, body, key):
        chunk = F.lua_chunk_name(body) or ""
        i = chunk.find("../Lua/")
        rel = ("lua/" + chunk[i + 7:].replace("\\", "/")) if i >= 0 else "lua/" + rel_name(path, package, aid)
        rel = rel[:-4] + ".luac" if rel.endswith(".lua") else rel + ".luac"
        outs = {}
        if "lua" in self.only:
            outs[rel] = self.write(rel, body)
            if self.unluac:
                r = subprocess.run(["java", "-jar", str(self.unluac), str(self.out / rel)], capture_output=True)
                if r.returncode == 0:
                    outs[rel[:-5] + ".lua"] = self.write(rel[:-5] + ".lua", r.stdout)
        self.note("lua", aid, path, src.name, rng, outs, f"XOR 0x40, RSA-1024/SHA1 {key} key")

    def proto(self, aid, path, src, rng, body):
        from google.protobuf import descriptor_pb2, json_format
        name = Path(path).name.split(".")[0]
        fds = descriptor_pb2.FileDescriptorSet()
        check = "XOR 0x40"
        try:
            fds.ParseFromString(body)
            if not fds.file:
                raise ValueError("empty")
            check += ", FileDescriptorSet parses"
            js = json_format.MessageToJson(fds, preserving_proto_field_name=True).encode("utf-8")
        except Exception:
            fd = descriptor_pb2.FileDescriptorProto()
            fd.ParseFromString(body)
            check += ", FileDescriptorProto parses"
            js = json_format.MessageToJson(fd, preserving_proto_field_name=True).encode("utf-8")
        outs = {}
        if "proto" in self.only:
            outs[f"proto/{name}.pb"] = self.write(f"proto/{name}.pb", body)
            outs[f"proto/{name}.json"] = self.write(f"proto/{name}.json", js)
        self.note("proto", aid, path, src.name, rng, outs, check)

    def nav(self, package, aid, path, src, rng, buf):
        """A* Pathfinding graph side files; returns False to leave a file raw."""
        rel = rel_name(path, package, aid)
        outs = {}
        if buf[:4] == b"PK\x03\x04":
            import io
            import zipfile
            with zipfile.ZipFile(io.BytesIO(buf)) as z:
                for m in z.namelist():
                    data = z.read(m)
                    if m == "meta.json":  # A* TinyJson writes the version unquoted
                        import re
                        data_check = re.sub(rb'("version": )([0-9.]+)', rb'\1"\2"', data)
                    else:
                        data_check = data
                    json.loads(data_check)
                    if "nav" in self.only:
                        outs[f"{rel}/{m}"] = self.write(f"{rel}/{m}", data)
            self.note("nav", aid, path, src.name, rng, outs, "ZIP of A* graph settings JSON (members stored as packed; meta.json has an unquoted version)")
            return True
        if buf[:2] == b"MJ" and len(buf) in (30, 34):
            # 'MJ', 16-byte graph guid, then (tiles_x, tiles_z) or one tile
            # count, then the tile width and depth in world units
            doc = {"guid": buf[2:18].hex()}
            if len(buf) == 34:
                doc["tiles_x"], doc["tiles_z"] = struct.unpack_from("<2I", buf, 18)
            else:
                doc["tiles"] = struct.unpack_from("<I", buf, 18)[0]
            doc["tile_width"], doc["tile_depth"] = struct.unpack_from("<2f", buf, len(buf) - 8)
            if "nav" in self.only:
                outs[rel + ".json"] = self.write(rel + ".json", json.dumps(doc).encode())
            self.note("nav", aid, path, src.name, rng, outs, f"'MJ' graph meta, {len(buf)} bytes")
            return True
        return False

    def finish_tasks(self):
        for aid, path, src, rng, buf in self.pending_tasks:
            tree = F.pb_tree(buf)
            if self.handlers:
                self._name_handlers(tree)
            outs = {}
            if "task" in self.only:
                rel = rel_name(path, "", aid)[:-4] + ".json"
                outs[rel] = self.write(rel, json.dumps(tree, ensure_ascii=False, indent=1).encode("utf-8"))
            self.note("task", aid, path, src, rng, outs,
                      "protobuf wire parses exactly" + (", handlers named" if self.handlers else ""))

    def _name_handlers(self, node):
        if isinstance(node, list):
            for x in node:
                self._name_handlers(x)
        elif isinstance(node, dict):
            h = node.get("1001")
            if isinstance(h, int) and "1002" in node and h in self.handlers:
                node["1001@name"] = self.handlers[h]
            for v in list(node.values()):
                self._name_handlers(v)

    def wwise_name(self, fid):
        """Bank/event name of a Wwise id via the string pool (None for media)."""
        if self._wwise is None:
            self._wwise = {}
            sp = self.strings
            if sp is not None:
                for i in range(len(sp)):
                    t = sp.get(i)
                    if t and len(t) < 160 and "/" not in t:
                        self._wwise.setdefault(F.wwise_fnv(t), t)
        return self._wwise.get(fid)

    def audio(self, package, aid, path, src, rng, buf):
        langs, entries = F.akpk_entries(buf)
        base = "audio/" + (Path(path).stem if path else f"{package}_{aid}")
        outs, named = {}, 0
        for kind, fid, lang, off, sz in entries:
            if off + sz > len(buf):
                raise ValueError(f"AKPK entry {fid} beyond package")
            name = self.wwise_name(fid) if kind == "bank" else None
            named += name is not None
            if "audio" in self.only:
                body = buf[off:off + sz]
                ext = ".bnk" if body[:4] == b"BKHD" else ".wem"
                stem = name or str(fid)
                rel = f"{base}/{lang}/{stem}{ext}" if isinstance(lang, str) and lang != "sfx" else f"{base}/{stem}{ext}"
                outs[rel] = self.write(rel, body)
                self.audio_index.append((path or f"{package}_{aid}", kind, fid, name or "",
                                         lang if isinstance(lang, str) else str(lang), sz, rel))
        self.note("audio", aid, path, src.name, rng, outs,
                  f"AKPK {len(entries)} entries in range, {named} bank names by FNV-1 of pool strings")

    def soundbanks(self, aid, path, package, src, rng, buf):
        events = F.soundbanks_events(buf, self.strings)
        outs = {}
        if "audio" in self.only:
            rows = ["event\tid\tbank\tflags\tdurations\tvia"]
            for e in events:
                rows.append(f"{e['event']}\t{e['id']}\t{e['bank'] or ''}\t{e['flags']:#x}\t"
                            f"{','.join(map(str, e['durations']))}\t{e['via'] or ''}")
            rel = "audio/SoundbanksInfo.events.tsv"
            outs[rel] = self.write(rel, ("\n".join(rows) + "\n").encode("utf-8"))
            raw_rel = rel_name(path, package, aid)
            outs[raw_rel] = self.write(raw_rel, buf)
        ok = sum(1 for e in events if e["id"] and F.wwise_fnv(e["event"] or "") == e["id"])
        self.note("audio", aid, path, src.name, rng, outs,
                  f"SoundbanksInfo {len(events)} events, {ok} ids == FNV-1(name)")

    def finish_audio(self):
        if self.audio_index:
            rows = ["package\tkind\tid\tname\tlanguage\tsize\toutput"]
            rows += ["\t".join(map(str, r)) for r in self.audio_index]
            self.write("audio/index.tsv", ("\n".join(rows) + "\n").encode("utf-8"))

    def finish_tables(self):
        for aid, path, src, rng, plain, idx in self.pending_tables:
            sp = self.strings
            if sp is None:
                raise SystemExit("table_data needs the string pool (raw_base asset 1) in the same run")
            neutral = {n: o for l, n, o in idx if not l}
            lang = {}
            for l, n, o in idx:
                if l:
                    lang.setdefault(n, {})[l] = dict(F.read_table(plain, l, n, o, sp).rows)
            outs = {}
            summary = []
            for n, o in neutral.items():
                t = F.read_table(plain, "", n, o, sp)
                texts = lang.get(n, {})
                cols = [c[0] for c in t.columns]
                rows = []
                for r in t.rows:
                    d = dict(zip(cols, r))
                    for (c, typ, _), v in zip(t.columns, r):
                        # Text keys are (row id << 32 | column << 8 | element); a list
                        # cell joins one key per element with '|'.
                        parts = v.split("|") if typ == "string" and isinstance(v, str) else ()
                        if parts and all(k.isdigit() for k in parts):
                            keys = [int(k) for k in parts]
                            for l, m in texts.items():
                                if all(k in m for k in keys):
                                    d[f"{c}@{l}"] = "|".join(m[k] for k in keys)
                    rows.append(d)
                summary.append({"table": n, "rows": len(rows), "columns": len(t.columns),
                                "languages": sorted(texts)})
                if n == "common_condition":
                    self.handlers = {d["id"]: d["name"] for d in rows}
                if "tables" in self.only:
                    doc = {"table": n, "columns": [{"name": a, "type": b, "comment": c} for a, b, c in t.columns],
                           "rows": rows}
                    rel = f"tables/{n}.json"
                    outs[rel] = self.write(rel, json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))
            if "tables" in self.only:
                # Schema-only tables (0 rows) are stored that way in the client: the
                # record ends after the header rows with width 0 and no key block.
                doc = {"tables": len(summary), "schema_only": sum(1 for x in summary if not x["rows"]),
                       "items": summary}
                outs["tables/_index.json"] = self.write("tables/_index.json",
                                                        json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))
            self.note("tables", aid, path, src, rng, outs,
                      f"{len(neutral)} tables, {sum(1 for l, _, _ in idx if l)} language tables, all rows in bounds")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--layer", default="patch", choices=("patch", "builtin"))
    ap.add_argument("--out", default=str(EXPORT_DIR / "raw"))
    ap.add_argument("--only", default=",".join(r for r in ROUTES if r != "strings"))
    ap.add_argument("--unluac", help="unluac.jar to decompile Lua 5.3 bytecode (needs java)")
    ap.add_argument("--db", default=str(MANIFEST_DB))
    a = ap.parse_args(argv)
    only = [x for x in a.only.split(",") if x]
    bad = set(only) - set(ROUTES)
    if bad:
        ap.error(f"unknown routes {sorted(bad)}")
    ex = Extractor(Path(a.out), only, a.unluac)
    db = sqlite3.connect(a.db)
    missing = Counter()
    rows = raw_assets(db, a.layer)
    # the string pool comes first so tables can resolve their cells
    rows.sort(key=lambda r: (r[2] or "").endswith("vstring.bytes") is False)
    for package, aid, path, fname, off, size in rows:
        src = locate(package, fname)
        if src is None:
            missing[package] += 1
            continue
        ex.handle(package, aid, path, src, off, size)
    ex.finish_tables()
    ex.finish_tasks()
    ex.finish_audio()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (Path(a.out) / "report.json").write_text(json.dumps(
        {"layer": a.layer, "counts": ex.counts, "missing_files": missing, "assets": ex.report},
        ensure_ascii=False, indent=1), encoding="utf-8")
    for k, v in sorted(ex.counts.items()):
        print(f"{k:8s} {v}")
    if missing:
        print("payload file not installed:", dict(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
