"""Local WebUI over the lab's indexes and extraction outputs.

    python -m azurlab.serve [--port 8790] [--host 127.0.0.1]

Stdlib HTTP server; static pages live in `webui/`.  Everything it shows is
read from the lab's own outputs (data/*.sqlite, exports/raw, reports/,
exports/characters) or decoded on request from the installed game through
the same modules the CLI uses (`export.load_env` for bundle objects,
`azurlab.character` for character builds, vgmstream for Wwise media).
Nothing is written outside `data/cache/`, `exports/characters/` and
`reports/`.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import mimetypes
import os
import re
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections import Counter, defaultdict
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .paths import EXPORT_DIR, LAB_ROOT

WEBUI = LAB_ROOT / "webui"
RAW = EXPORT_DIR / "raw"
REPORTS = LAB_ROOT / "reports"
CACHE = LAB_ROOT / "data" / "cache"
MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"
INDEX_DB = LAB_ROOT / "data" / "index.sqlite"
from .paths import VGMSTREAM
TEXT_EXT = {".json", ".lua", ".txt", ".tsv", ".md", ".log", ".csv", ".xml", ".yaml", ".shader", ".hlsl"}
csv.field_size_limit(1 << 30)

_unity_lock = threading.Lock()
_jobs: dict[str, dict] = {}


def _db(path: Path):
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    con.execute("PRAGMA query_only = 1")
    return con


_local = threading.local()


def mdb():
    if not hasattr(_local, "m"):
        _local.m = _db(MANIFEST_DB)
    return _local.m


def idb():
    if not hasattr(_local, "i"):
        from .query import connect
        _local.i = connect(INDEX_DB)
    return _local.i


def _tsv(path: Path):
    with path.open(encoding="utf-8", newline="") as f:
        yield from csv.DictReader(f, delimiter="\t")


def _inside(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if p != root.resolve() and root.resolve() not in p.parents:
        raise PermissionError(rel)
    return p


# ----------------------------------------------------------------- overview


@lru_cache(maxsize=1)
def extract_report():
    p = RAW / "report.json"
    if not p.is_file():
        return {"counts": {}, "by_path": {}}
    d = json.loads(p.read_text(encoding="utf-8"))
    return {"counts": d.get("counts", {}), "layer": d.get("layer"),
            "by_path": {a["path"]: a for a in d.get("assets", []) if a.get("path")},
            "missing": len(d.get("missing_files") or [])}


_overview_cache = {}


def overview():
    """Overview numbers, recomputed only when one of their inputs changed
    (the manifest/naming queries take seconds on a cold cache)."""
    inputs = [MANIFEST_DB, REPORTS / "prefab_parts.tsv", AUDIO_TEXT_DB, IMAGES_DB, EXPORT_DIR / "characters",
              LAB_ROOT / ".git" / "HEAD", LAB_ROOT / ".git" / "refs" / "heads", LAB_ROOT / ".git" / "index"]
    key = tuple(f.stat().st_mtime if f.exists() else 0 for f in inputs)
    if _overview_cache.get("key") != key:
        _overview_cache.update(key=key, value=_overview())
    return _overview_cache["value"]


def _overview():
    con = mdb()
    layers = defaultdict(dict)
    for layer, pkg, n_assets, n_bundles, n_files, version in con.execute(
            "SELECT layer, package, n_assets, n_bundles, n_files, version FROM manifests"):
        layers[layer][pkg] = {"assets": n_assets, "bundles": n_bundles, "files": n_files, "version": version}
    naming = defaultdict(Counter)
    for layer, src, n in con.execute(
            "SELECT m.layer, coalesce(a.path_source,'unnamed'), count(*) FROM m_assets a "
            "JOIN manifests m ON m.id = a.manifest_id GROUP BY 1, 2"):
        naming[layer][src] = n
    unnamed = dict(con.execute("SELECT m.layer, sum(a.path IS NULL) FROM m_assets a "
                               "JOIN manifests m ON m.id = a.manifest_id GROUP BY 1"))
    rep = extract_report()
    chars = Counter(r["check"] for r in _tsv(REPORTS / "prefab_parts.tsv")) \
        if (REPORTS / "prefab_parts.tsv").is_file() else {}
    audio = audio_stats()
    if AUDIO_TEXT_DB.is_file():
        tc = _db(AUDIO_TEXT_DB)
        audio = {**audio, "with_text": tc.execute("SELECT count(*) FROM event_text WHERE coalesce(text,'') != ''").fetchone()[0],
                 "with_character": tc.execute("SELECT count(*) FROM event_text WHERE coalesce(characters,'[]') NOT IN ('', '[]')").fetchone()[0]}
    images = {}
    if IMAGES_DB.is_file():
        ic = _db(IMAGES_DB)
        total, ok = ic.execute("SELECT count(*), sum(error IS NULL) FROM images").fetchone()
        images = {"total": total, "exported": ok or 0,
                  "categories": ic.execute("SELECT category, count(*) FROM images WHERE error IS NULL "
                                           "GROUP BY 1 ORDER BY 2 DESC").fetchall()}
    git = []
    try:
        git = subprocess.run(["git", "log", "--format=%h\t%ad\t%s", "--date=short", "-12"], cwd=LAB_ROOT,
                             capture_output=True, text=True, timeout=10).stdout.splitlines()
    except Exception:  # noqa: BLE001 - git optional
        pass
    return {"layers": layers, "naming": {k: dict(v) for k, v in naming.items()}, "unnamed": unnamed,
            "extract": {"counts": rep["counts"], "assets": len(rep["by_path"]), "layer": rep.get("layer"),
                        "missing": rep.get("missing", 0)},
            "characters": dict(chars), "built_characters": len(built_characters()),
            "audio": audio, "images": images, "git": [g.split("\t", 2) for g in git],
            "vgmstream": VGMSTREAM.is_file()}


# ------------------------------------------------------------------- assets


def search_assets(q, layer="patch", package="", limit=200, offset=0):
    con = mdb()
    where, args = ["m.layer = ?"], [layer]
    if package:
        where.append("m.package = ?")
        args.append(package)
    if q:
        if q.isdigit():
            where.append("(a.asset_id = ? OR a.path LIKE ?)")
            args += [int(q), f"%{q}%"]
        else:
            for term in q.split():
                where.append("a.path LIKE ?")
                args.append(f"%{term}%")
    sql = (f"SELECT m.package, a.idx, a.asset_id, a.path, a.path_source, b.bundle_name, b.size, a.n_deps "
           f"FROM m_assets a JOIN manifests m ON m.id = a.manifest_id "
           f"LEFT JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
           f"WHERE {' AND '.join(where)} ORDER BY a.path LIMIT ? OFFSET ?")
    rows = con.execute(sql, args + [limit + 1, offset]).fetchall()
    rep = extract_report()["by_path"]
    out = []
    for pkg, idx, aid, path, src, bundle, size, ndeps in rows[:limit]:
        e = rep.get(path) if layer == (extract_report().get("layer") or "patch") else None
        out.append({"package": pkg, "idx": idx, "asset_id": aid, "path": path, "source": src,
                    "bundle": bundle, "size": size, "deps": ndeps,
                    "route": e and e["route"], "outputs": list((e or {}).get("outputs", {}))})
    return {"rows": out, "more": len(rows) > limit}


def asset_detail(layer, package, idx):
    con = mdb()
    mid = con.execute("SELECT id FROM manifests WHERE layer = ? AND package = ?", (layer, package)).fetchone()[0]
    a = con.execute("SELECT asset_id, path, path_source, bundle_idx, flags FROM m_assets "
                    "WHERE manifest_id = ? AND idx = ?", (mid, idx)).fetchone()
    b = con.execute("SELECT bundle_name, guid, size, crc, n_deps, name_source FROM m_bundles "
                    "WHERE manifest_id = ? AND idx = ?", (mid, a[3])).fetchone()
    deps = [r[0] for r in con.execute(
        "SELECT b.bundle_name FROM m_asset_deps d JOIN m_bundles b ON b.manifest_id = d.manifest_id "
        "AND b.idx = d.bundle_idx WHERE d.manifest_id = ? AND d.asset_idx = ? LIMIT 400", (mid, idx))]
    objects = []
    if a[1]:
        objects = [{"class": c, "path_id": p, "bundle": bn, "archive": ar}
                   for c, p, bn, ar in idb().execute(
                       "SELECT class, path_id, bundle_name, archive_id FROM container_best WHERE path = ?",
                       (a[1],))]
    e = extract_report()["by_path"].get(a[1])
    return {"asset_id": a[0], "path": a[1], "source": a[2], "flags": a[4],
            "bundle": b and {"name": b[0], "guid": b[1], "size": b[2], "crc": b[3], "deps": b[4],
                             "name_source": b[5]},
            "bundle_deps": deps, "objects": objects, "extract": e}


def _object(archive, path_id):
    from .export import load_env
    env = load_env(idb(), {archive})
    for o in env.objects:
        if o.path_id == path_id:
            return o
    raise KeyError(path_id)


def object_view(archive, path_id):
    with _unity_lock:
        o = _object(archive, path_id)
        cls = o.type.name
        if cls in ("Texture2D", "Sprite"):
            return {"class": cls, "image": f"/api/object.png?archive={archive}&path_id={path_id}"}
        if cls == "TextAsset":
            d = o.read()
            raw = d.m_Script if isinstance(d.m_Script, bytes) else d.m_Script.encode("utf-8", "surrogateescape")
            return {"class": cls, "name": d.m_Name, "size": len(raw),
                    "text": raw[:400_000].decode("utf-8", "replace")}
        if cls == "Mesh":
            d = o.read()
            return {"class": cls, "name": d.m_Name, "vertices": d.m_VertexCount,
                    "submeshes": len(d.m_SubMeshes), "bones": len(d.m_BoneNameHashes or [])}
        try:
            t = o.read_typetree()
        except Exception as e:  # noqa: BLE001
            return {"class": cls, "error": repr(e)}
        s = json.dumps(t, ensure_ascii=False, indent=1, default=str)
        return {"class": cls, "json": s[:600_000], "truncated": len(s) > 600_000}


def object_png(archive, path_id):
    out = CACHE / "png" / f"{archive}_{path_id & 0xFFFFFFFFFFFFFFFF:x}.png"
    if not out.is_file():
        with _unity_lock:
            o = _object(archive, path_id)
            img = o.read().image
            out.parent.mkdir(parents=True, exist_ok=True)
            img.save(out)
    return out


# -------------------------------------------------------------------- files


def list_dir(rel):
    p = _inside(RAW, rel)
    dirs, files = [], []
    with os.scandir(p) as it:
        for e in it:
            if e.is_dir():
                dirs.append(e.name)
            else:
                files.append((e.name, e.stat().st_size))
    dirs.sort()
    files.sort()
    return {"path": rel, "dirs": dirs, "files": files[:5000], "more_files": max(0, len(files) - 5000)}


def hexdump(rel, offset=0, length=4096):
    p = _inside(RAW, rel)
    with p.open("rb") as f:
        f.seek(offset)
        b = f.read(length)
        size = p.stat().st_size
    lines = []
    for i in range(0, len(b), 16):
        chunk = b[i:i + 16]
        lines.append(f"{offset + i:08x}  {chunk.hex(' '):<47}  " +
                     "".join(chr(c) if 32 <= c < 127 else "." for c in chunk))
    return {"size": size, "offset": offset, "text": "\n".join(lines)}


@lru_cache(maxsize=1)
def table_list():
    d = RAW / "tables"
    return [(p.stem, p.stat().st_size) for p in sorted(d.glob("*.json"))] if d.is_dir() else []


# --------------------------------------------------------------- characters


def built_characters():
    """Built glTFs; `<prefab>__<variant>` dirs (azurlab.character --variant)
    are attached to their prefab as `variants` rather than listed."""
    root = EXPORT_DIR / "characters"
    out, variants = [], defaultdict(dict)
    for g in sorted(root.glob("*/*.gltf")) if root.is_dir() else []:
        rep = g.parent / "character_report.json"
        b = {"name": g.parent.name, "gltf": "/exports/" + g.relative_to(EXPORT_DIR).as_posix(),
             "preview": ("/exports/" + p.relative_to(EXPORT_DIR).as_posix())
             if (p := g.with_suffix(".preview.png")).is_file() else None,
             "report": rep.is_file()}
        base, _, var = g.parent.name.partition("__")
        if var:
            variants[base][var] = b
        else:
            out.append(b)
    for b in out:
        if b["name"] in variants:
            b["variants"] = variants[b["name"]]
    return out


@lru_cache(maxsize=1)
def prefab_table():
    p = REPORTS / "prefab_parts.tsv"
    if not p.is_file():
        return {}
    pre = defaultdict(list)
    for r in _tsv(p):
        pre[r["prefab"]].append(r)
    return pre


def _table_rows(name):
    p = RAW / "tables" / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8"))["rows"] if p.is_file() else []


def _display_name(row):
    for k in ("name@chs", "characterName@chs", "name@jp", "name@kr"):
        if row.get(k):
            return row[k]
    return None


# Tables that name a unit through an int `unitId` column, with the role shown
# in the WebUI.  world_spawner rows with basicType 1 (npc) name a unit through
# `resourceId` (its column comment: "npc类型，会读unit表").
UNIT_NAMERS = (("hero", "hero"), ("hero_clothing", "outfit"), ("pet", "kibo"), ("vehicle", "vehicle"),
               ("enemy", "enemy"))


prefab_unit = {}  # prefab -> first unit id whose `model` lists it (filled by prefab_names)


@lru_cache(maxsize=1)
def prefab_names():
    """prefab -> [{name, role, table, id}], joined only through declared table columns:
    `unit.model` (prefab path list) gives unit id -> prefab; name tables give unit id -> name."""
    unit_prefabs = defaultdict(list)
    for r in _table_rows("unit"):
        for path in (r.get("model") or "").split(","):
            stem = path.strip().rsplit("/", 1)[-1].removesuffix(".prefab")
            if stem and not stem.endswith("_instance"):
                unit_prefabs[r["id"]].append(stem)
    out = defaultdict(list)
    seen = set()
    for uid, pfs in unit_prefabs.items():
        for pf in pfs:
            prefab_unit.setdefault(pf, uid)

    def add(uid, name, role, table, rid):
        for pf in unit_prefabs.get(uid, ()):
            if name and (pf, name, role) not in seen:
                seen.add((pf, name, role))
                out[pf].append({"name": name, "role": role, "table": table, "id": rid})

    for table, role in UNIT_NAMERS:
        for r in _table_rows(table):
            add(r.get("unitId"), _display_name(r), role, table, r.get("id") or r.get("clothingid"))
    for r in _table_rows("world_spawner"):
        if r.get("basicType") == 1:
            add(r.get("resourceId"), _display_name(r), "npc", "world_spawner", r.get("id"))
    return dict(out)


THUMB_DIR = EXPORT_DIR / "thumbs"
_thumb_run = {}   # set by POST /api/thumbs/done (azurlab.thumbs waits on it)
# Bump when the viewer's rendering changes (shader ports, tone, lighting): every
# thumbnail older than this counts as missing and is made again.
# 2026-12-13: day ramp rows (_DayNightValue = 1), eyelash colour, star schemes.
THUMB_EPOCH = 1797204000


def thumb_url(name):
    """`/exports/thumbs/<name>.webp?v=<mtime>` if a thumbnail exists and is
    newer than the build's glTF and `materials.json` (a rebuild or an
    `azurlab.albedo` re-bake invalidates it) and than `THUMB_EPOCH`, else None."""
    t = THUMB_DIR / f"{name}.webp"
    if not t.is_file():
        return None
    mt = t.stat().st_mtime
    if mt < THUMB_EPOCH:
        return None
    d = EXPORT_DIR / "characters" / name
    for src in [next(d.glob("*.gltf"), None), d / "materials.json"]:
        if src is not None and src.is_file() and src.stat().st_mtime > mt:
            return None
    return f"/exports/thumbs/{name}.webp?v={int(mt)}"


_auto = {"server": None, "lock": threading.Lock(), "state": "idle"}


def auto_thumbs(delay=0.0):
    """Make missing thumbnails in the background (`azurlab.thumbs` against this
    server). Started at server start and after every build job; one run at a
    time, a no-op when nothing is missing, Edge is absent or `--no-auto-thumbs`."""
    if not _auto["server"]:
        return

    def run():
        if delay:
            time.sleep(delay)
        if not _auto["lock"].acquire(blocking=False):
            return
        try:
            if not thumbs_missing():
                return
            from . import thumbs
            _auto["state"] = "running"
            thumbs.main(["--server", _auto["server"]])
        except BaseException as e:  # noqa: BLE001 - thumbs.main may sys.exit
            print(f"auto thumbnails stopped: {e!r}", flush=True)
        finally:
            _auto["state"] = "idle"
            _auto["lock"].release()

    threading.Thread(target=run, daemon=True).start()


def thumbs_missing():
    """Built prefabs and looks (`<prefab>__<look>`) without a current thumbnail."""
    out = []
    for b in built_characters():
        for n in [b["name"]] + [f'{b["name"]}__{v}' for v in b.get("variants", {})]:
            if not thumb_url(n):
                out.append(n)
    return out


def save_thumb(name, data_url, bg=None, size=256):
    """Store a viewer snapshot as a square WebP thumbnail. The snapshot is
    trimmed to the pixels that differ from the background (corner) colour,
    padded and centred, so every model fills its tile the same way."""
    import base64
    from PIL import Image, ImageChops
    if not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError("bad thumb name")
    raw = base64.b64decode(data_url.split(",", 1)[-1])
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    corner = im.getpixel((2, 2))
    diff = ImageChops.difference(im, Image.new("RGB", im.size, corner)).convert("L").point(lambda v: 255 if v > 10 else 0)
    box = diff.getbbox() or (0, 0, *im.size)
    w, h = box[2] - box[0], box[3] - box[1]
    side = int(max(w, h) * 1.08) + 4
    tile = Image.new("RGB", (side, side), corner)
    tile.paste(im.crop(box), ((side - w) // 2, (side - h) // 2))
    tile = tile.resize((size, size), Image.LANCZOS)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    tmp = THUMB_DIR / f"{name}.tmp.webp"
    tile.save(tmp, "WEBP", quality=86, method=5)
    tmp.replace(THUMB_DIR / f"{name}.webp")
    return thumb_url(name)


def characters(q="", limit=400, built_only=False, role=""):
    pre = prefab_table()
    names = prefab_names()
    built = {b["name"]: b for b in built_characters()}
    rows = []
    ql = q.lower()
    for name, parts in pre.items():
        nm = names.get(name, [])
        if built_only and name not in built:
            continue
        if role and not (any(n["role"] == role for n in nm) if role != "unnamed" else not nm):
            continue
        if q and ql not in name.lower() and not any(ql in (r["part"] or "").lower() for r in parts) \
                and not any(ql in n["name"].lower() for n in nm):
            continue
        rows.append({"prefab": name, "names": nm, "unit": prefab_unit.get(name), "parts": parts,
                     "checks": dict(Counter(r["check"] for r in parts)), "built": built.get(name)})
    # named, then built, first; stable by prefab otherwise
    rows.sort(key=lambda r: (not r["names"], not r["built"], r["prefab"]))
    extra = [b for n, b in built.items() if n not in pre and (not q or ql in n.lower())]
    roles = Counter(r for n in pre for r in {x["role"] for x in names.get(n, ())})
    roles["unnamed"] = sum(1 for n in pre if not names.get(n))
    roles["built"] = sum(1 for n in pre if n in built)
    for r in rows[:limit]:
        if r["built"]:
            r["built"] = dict(r["built"], thumb=thumb_url(r["prefab"]))
            if r["built"].get("variants"):
                r["built"]["variants"] = {v: dict(d, thumb=thumb_url(f'{r["prefab"]}__{v}'))
                                          for v, d in r["built"]["variants"].items()}
    return {"total": len(pre), "named": sum(1 for n in pre if names.get(n)), "matched": len(rows), "roles": roles,
            "rows": rows[:limit], "more": len(rows) > limit, "other_builds": extra}


def start_job(args, label):
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "label": label, "state": "running", "log": "", "started": time.time()}
    _jobs[jid] = job

    def run():
        try:
            p = subprocess.run([sys.executable, "-m", *args], cwd=LAB_ROOT, capture_output=True, text=True,
                               timeout=3600)
            job["log"] = (p.stdout + p.stderr)[-20000:]
            job["state"] = "done" if p.returncode == 0 else "failed"
            if job["state"] == "done" and args[:1] == ["azurlab.character"]:
                auto_thumbs(delay=20)  # let the viewer that asked for it capture first
        except Exception as e:  # noqa: BLE001
            job["log"] += repr(e)
            job["state"] = "failed"
        job["elapsed"] = round(time.time() - job["started"], 1)

    threading.Thread(target=run, daemon=True).start()
    return job


# -------------------------------------------------------------------- audio


@lru_cache(maxsize=1)
def audio_data():
    events = {}
    p = RAW / "audio" / "SoundbanksInfo.events.tsv"
    if p.is_file():
        for r in _tsv(p):
            events[r["event"]] = {"id": r["id"], "bank": r["bank"], "durations": r["durations"]}
    media = defaultdict(list)
    p = REPORTS / "wwise_media.tsv"
    if p.is_file():
        for r in _tsv(p):
            if r["media_id"] != "0":
                media[r["event"]].append((r["media_id"], r["stream_type"], r["pck"], r["language"]))
    streams = {}
    p = RAW / "audio" / "index.tsv"
    banks = []
    if p.is_file():
        for r in _tsv(p):
            if r["kind"] in ("stream", "external"):
                streams[(r["id"], r["language"])] = r["output"]
            elif r["kind"] == "bank":
                banks.append((r["name"], r["language"], r["output"]))
    return {"events": events, "media": media, "streams": streams, "banks": banks}


def audio_stats():
    if not (REPORTS / "wwise_media.tsv").is_file():
        return {}
    d = audio_data()
    streamed = {k[0] for k in d["streams"]}
    reached = {m[0] for rows in d["media"].values() for m in rows if m[1] != "0"}
    return {"events": len(d["events"]), "events_with_media": len(d["media"]), "banks": len(d["banks"]),
            "streamed_media": len(streamed), "streamed_reached": len(streamed & reached)}


AUDIO_TEXT_DB = LAB_ROOT / "data" / "audio_text.sqlite"


@lru_cache(maxsize=1)
def audio_text():
    """event -> {tags, characters, speaker, text, sources} from `azurlab.audiotext`."""
    if not AUDIO_TEXT_DB.is_file():
        return {}, []
    con = _db(AUDIO_TEXT_DB)
    rows = {e: {"tags": json.loads(t), "characters": json.loads(c), "speaker": sp, "text": tx,
                "sources": json.loads(src)}
            for e, t, c, sp, tx, src in con.execute("SELECT * FROM event_text")}
    counts = con.execute("SELECT tag, n FROM tag_counts ORDER BY n DESC").fetchall()
    return rows, counts


def audio_tags():
    _, counts = audio_text()
    tags = [(t, n) for t, n in counts if not t.startswith("char:")]
    chars = [(t[5:], n) for t, n in counts if t.startswith("char:")]
    return {"tags": tags[:40], "characters": chars[:80]}


def search_events(q, limit=200, tag="", char=""):
    """Name, text, speaker or character substring; optional tag and character filters."""
    d = audio_data()
    tx, _ = audio_text()
    ql = q.lower().strip()
    out, total = [], 0
    empty = {"tags": [], "characters": [], "speaker": "", "text": "", "sources": []}
    for name, e in d["events"].items():
        t = tx.get(name, empty)
        if tag and tag not in t["tags"]:
            continue
        if char and char not in t["characters"]:
            continue
        if ql and ql not in name.lower() and ql not in t["text"].lower() \
                and not any(ql in c.lower() for c in t["characters"]):
            continue
        total += 1
        if len(out) < limit:
            ms = d["media"].get(name, [])
            out.append({"event": name, **e, **t, "media": [
                {"id": m, "stream": st, "pck": pck, "language": lang} for m, st, pck, lang in ms[:60]],
                "media_count": len(ms)})
    return {"rows": out, "total": total}


# ------------------------------------------------------------------ images
IMAGES_DB = LAB_ROOT / "data" / "images.sqlite"
IMAGES_DIR = EXPORT_DIR / "images"


def image_categories():
    if not IMAGES_DB.is_file():
        return []
    con = _db(IMAGES_DB)
    return con.execute("SELECT category, count(*) FROM images WHERE error IS NULL GROUP BY 1 ORDER BY 2 DESC").fetchall()


def search_images(q="", cat="", offset=0, limit=120):
    if not IMAGES_DB.is_file():
        return {"rows": [], "total": 0}
    con = _db(IMAGES_DB)
    where, args = ["error IS NULL"], []
    if cat:
        where.append("category = ?"); args.append(cat)
    for w in q.split():
        where.append("(path LIKE ? OR sprite LIKE ?)"); args += [f"%{w}%", f"%{w}%"]
    w = " AND ".join(where)
    total = con.execute(f"SELECT count(*) FROM images WHERE {w}", args).fetchone()[0]
    rows = con.execute(f"SELECT path, sprite, class, category, file, width, height FROM images WHERE {w} "
                       f"ORDER BY path, sprite LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
    return {"total": total, "rows": [dict(zip(("path", "sprite", "class", "category", "file", "width", "height"), r))
                                     for r in rows]}


@lru_cache(maxsize=1)
def image_index() -> bytes:
    """Every exported image as one compact JSON list for the client-side browser.

    {cats: [...], rows: [[cat, file, sprite, w, h, kind, bytes, ext]]}; kind 0 =
    Texture2D, 1 = Sprite with its own texture slice, 2 = sprite cut from an atlas.
    ``file`` is the PNG under exports/images (game path minus ``Assets/``), ``ext``
    the game file's own extension.  Built once per server process (~70k stats).
    """
    if not IMAGES_DB.is_file():
        return json.dumps({"cats": [], "rows": []}).encode()
    con = _db(IMAGES_DB)
    cats, rows = [], []
    ci = {}
    for path, sprite, cls, cat, file, w, h in con.execute(
            "SELECT path, sprite, class, category, file, width, height FROM images WHERE error IS NULL ORDER BY file"):
        if cat not in ci:
            ci[cat] = len(cats); cats.append(cat)
        try:
            size = (IMAGES_DIR / file).stat().st_size
        except OSError:
            size = 0
        kind = 0 if cls == "Texture2D" else 2 if "#" in file.rsplit("/", 1)[-1] else 1
        ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
        rows.append([ci[cat], file, sprite or "", w, h, kind, size, ext])
    return json.dumps({"cats": cats, "rows": rows}, ensure_ascii=False, separators=(",", ":")).encode()


@lru_cache(maxsize=4)
def _gzip_cached(body: bytes) -> bytes:
    import gzip
    return gzip.compress(body, 6)


def image_thumb(rel: str, size=192) -> Path:
    """Cached PNG thumbnail of an exported image (longest side `size`)."""
    src = _inside(IMAGES_DIR, rel)
    dst = CACHE / "thumbs" / f"{size}" / rel
    if dst.is_file() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    from PIL import Image
    with Image.open(src) as im:
        im.thumbnail((size, size))
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst)
    return dst


_bank_index_lock = threading.Lock()


@lru_cache(maxsize=1)
def bank_media_index():
    """media id -> [(bank output, language, offset, size)] from every exported bank's DIDX."""
    cache = CACHE / "bank_media.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    idx = defaultdict(list)
    for name, lang, rel in audio_data()["banks"]:
        p = RAW / rel
        try:
            with p.open("rb") as f:
                pos, didx, data_off = 0, None, None
                while True:
                    h = f.read(8)
                    if len(h) < 8:
                        break
                    tag, size = h[:4], struct.unpack("<I", h[4:])[0]
                    if tag == b"DIDX":
                        didx = f.read(size)
                    elif tag == b"DATA":
                        data_off = pos + 8
                        f.seek(size, 1)
                    else:
                        f.seek(size, 1)
                    pos += 8 + size
        except OSError:
            continue
        if didx and data_off is not None:
            for i in range(0, len(didx) - 11, 12):
                mid, off, size = struct.unpack_from("<III", didx, i)
                idx[str(mid)].append((rel, lang, data_off + off, size))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(idx), encoding="utf-8")
    return idx


def media_wav(media_id, lang):
    out = CACHE / "wav" / f"{media_id}_{lang or 'x'}.wav"
    if out.is_file():
        return out
    if not VGMSTREAM.is_file():
        raise FileNotFoundError(f"vgmstream-cli not found at {VGMSTREAM} (python -m azurlab.paths --vgmstream <exe>, or set AZURLAB_VGMSTREAM)")
    d = audio_data()
    src = None
    for key in ((media_id, lang), (media_id, "sfx"), *[(media_id, l) for l in ("chs", "jp", "kr")]):
        if key in d["streams"]:
            src = RAW / d["streams"][key]
            break
    tmp = None
    if src is None:
        with _bank_index_lock:
            hits = bank_media_index().get(str(media_id), [])
        if not hits:
            raise FileNotFoundError(f"media {media_id} is in no exported stream or bank")
        hits.sort(key=lambda h: (h[1] != lang, h[1] != "sfx"))
        rel, _, off, size = hits[0]
        with (RAW / rel).open("rb") as f:
            f.seek(off)
            blob = f.read(size)
        tmp = CACHE / "wav" / f"{media_id}_{uuid.uuid4().hex[:6]}.wem"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(blob)
        src = tmp
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        p = subprocess.run([str(VGMSTREAM), "-o", str(out), str(src)], capture_output=True, text=True, timeout=120)
        if p.returncode or not out.is_file():
            raise RuntimeError(f"vgmstream failed: {p.stdout[-400:]} {p.stderr[-400:]}")
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
    return out


# ---------------------------------------------------------------- handlers


class Handler(BaseHTTPRequestHandler):
    server_version = "azurlab/1"

    def log_message(self, fmt, *args):  # quieter console
        if "/api/" in (args[0] if args else ""):
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # the page's own code must never be stale after an edit; media may cache
        code_like = ctype.startswith(("application/json", "text/", "application/javascript"))
        self.send_header("Cache-Control", "no-cache" if code_like else "max-age=300")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _file(self, p: Path):
        if not p.is_file():
            return self._json({"error": "not found"}, 404)
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if p.suffix.lower() in TEXT_EXT or p.suffix in (".js", ".mjs", ".css", ".html", ".gltf"):
            ctype = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
                     ".html": "text/html", ".gltf": "model/gltf+json", ".json": "application/json"}.get(
                p.suffix, "text/plain") + "; charset=utf-8"
        self._send(200, p.read_bytes(), ctype)

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        try:
            if u.path == "/api/characters/build":
                name = body.get("prefab", "")
                if not re.fullmatch(r"[A-Za-z0-9_]+", name):
                    return self._json({"error": "bad prefab name"}, 400)
                var = body.get("variant") or ""
                if var and not re.fullmatch(r"[a-z]+", var):
                    return self._json({"error": "bad variant"}, 400)
                args = ["azurlab.character", name] + (["--shadowproxy"] if body.get("shadowproxy") else []) \
                    + (["--variant", var] if var else [])
                job = start_job(args, f"build {name}")
                prefab_table.cache_clear()
                return self._json(job)
            if u.path == "/api/thumbs":
                return self._json({"thumb": save_thumb(body.get("name", ""), body.get("data", ""))})
            if u.path == "/api/thumbs/done":
                _thumb_run["done"] = time.time()
                return self._json({"ok": True})
            return self._json({"error": "unknown"}, 404)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": repr(e), "trace": traceback.format_exc()[-2000:]}, 500)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        path = unquote(u.path)
        try:
            if path in ("/", "/index.html"):
                return self._file(WEBUI / "index.html")
            if path.startswith("/static/"):
                return self._file(_inside(WEBUI, path[len("/static/"):]))
            if path.startswith("/raw/"):
                return self._file(_inside(RAW, path[len("/raw/"):]))
            if path.startswith("/exports/"):
                return self._file(_inside(EXPORT_DIR, path[len("/exports/"):]))
            if path == "/api/overview":
                return self._json(overview())
            if path == "/api/readme":
                return self._send(200, (LAB_ROOT / "METHOD.md").read_bytes(), "text/plain; charset=utf-8")
            if path == "/api/assets":
                return self._json(search_assets(q.get("q", ""), q.get("layer", "patch"), q.get("package", ""),
                                                min(int(q.get("limit", 200)), 1000), int(q.get("offset", 0))))
            if path == "/api/asset":
                return self._json(asset_detail(q["layer"], q["package"], int(q["idx"])))
            if path == "/api/object":
                return self._json(object_view(int(q["archive"]), int(q["path_id"])))
            if path == "/api/object.png":
                return self._file(object_png(int(q["archive"]), int(q["path_id"])))
            if path == "/api/ls":
                return self._json(list_dir(q.get("path", "")))
            if path == "/api/hex":
                return self._json(hexdump(q["path"], int(q.get("offset", 0)), min(int(q.get("length", 4096)), 65536)))
            if path == "/api/tables":
                return self._json(table_list())
            if path == "/api/characters":
                return self._json(characters(q.get("q", ""), limit=min(int(q.get("limit", 400)), 5000),
                                             built_only=q.get("built") == "1", role=q.get("role", "")))
            if path == "/api/thumbs/missing":
                return self._json({"missing": thumbs_missing()})
            if path == "/api/thumbs/status":
                return self._json({"done": _thumb_run.get("done"), "auto": _auto["state"]})
            if path == "/api/anim/states":
                from .anim import states
                return self._json(states(idb(), q["prefab"]))
            if path == "/api/anim/clip":
                from .anim import state_tracks
                return self._json(state_tracks(idb(), q["prefab"], q["state"], q.get("kind") or None))
            if path == "/api/job":
                return self._json(_jobs.get(q["id"]) or {"error": "no job"})
            if path == "/api/audio/events":
                return self._json(search_events(q.get("q", ""), min(int(q.get("limit", 200)), 1000),
                                                q.get("tag", ""), q.get("char", "")))
            if path == "/api/audio/tags":
                return self._json(audio_tags())
            if path == "/api/images":
                return self._json(search_images(q.get("q", ""), q.get("cat", ""), int(q.get("offset", 0)),
                                                min(int(q.get("limit", 120)), 500)))
            if path == "/api/images/index":
                body = image_index()
                if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    return self._send(200, _gzip_cached(body), extra={"Content-Encoding": "gzip"})
                return self._send(200, body)
            if path == "/api/images/categories":
                return self._json(image_categories())
            if path == "/api/thumb":
                return self._file(image_thumb(q["file"]))
            if path == "/api/audio/media.wav":
                return self._file(media_wav(q["id"], q.get("lang", "")))
            if path == "/api/reports":
                return self._json(sorted(p.name for p in REPORTS.iterdir()) if REPORTS.is_dir() else [])
            if path.startswith("/reports/"):
                return self._file(_inside(REPORTS, path[len("/reports/"):]))
            return self._json({"error": "not found"}, 404)
        except PermissionError:
            return self._json({"error": "outside root"}, 403)
        except (FileNotFoundError, KeyError) as e:
            return self._json({"error": str(e)}, 404)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": repr(e), "trace": traceback.format_exc()[-2000:]}, 500)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--no-auto-thumbs", action="store_true",
                    help="do not make missing Characters thumbnails in the background")
    a = ap.parse_args(argv)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    # The in-bank media index walks every exported bank once (~1 min); warm it
    # in the background so the first in-bank playback does not wait for it.
    threading.Thread(target=lambda: (audio_data(), audio_text(), bank_media_index()), daemon=True).start()
    print(f"azurlab WebUI: http://{a.host}:{a.port}/", flush=True)
    if not a.no_auto_thumbs:
        _auto["server"] = f"http://127.0.0.1:{a.port}"
        auto_thumbs(delay=5)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
