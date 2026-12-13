"""Wwise v150 bank hierarchy: name every streamed/in-memory media by its events.

    python -m azurlab.wwise [--layer patch] [--out reports/wwise_media.tsv]

Bank and event names come from the string pool (`formats.wwise_fnv` of pool
strings), but media (``.wem``) ids are not name hashes.  The link is the
bank HIRC graph, read from every bank of every ``.pck`` (ids are global, so
an event in one bank may play a sound defined in another):

* Event (type 4): varint action count, u32 action ids;
* Action (type 3): u16 action type, u32 target id;
* Sound (type 2): AkBankSourceData (u32 plugin, u8 stream type, u32 media
  id, u32 in-memory size, u8 bits, plugin params when plugin type 2), then
  NodeBase whose DirectParentID gives the container chain;
* MusicTrack (type 11): u8 flags, u32 n sources x AkBankSourceData, playlist
  (44 B rows), subtrack count, automation, then NodeBase;
* Random/Sequence, Switch, ActorMixer, Layer (5, 6, 7, 9) and music
  Segment/Switch/RanSeq (10, 12, 13, NodeBase after a u8) -> parent id.

An action targets a node; every Sound/MusicTrack below it (by parent links)
is reachable from the event.  Layouts follow the Wwise 2023.1 v150 bank
format; this module keeps only the
fields needed for the media -> event join and fails closed per object.

Output: one row per (media id, event) with bank, object kind and language
of the package the media lives in.  Media reached by no event are listed
with an empty event (sounds driven by music playlists or game-side posts).
"""
from __future__ import annotations

import argparse
import sqlite3
import struct
from collections import defaultdict
from pathlib import Path

from . import formats as F
from .paths import LAB_ROOT, LAYERS

MANIFEST_DB = LAB_ROOT / "data" / "manifest.sqlite"
CONTAINERS = {5, 6, 7, 9}
MUSIC_NODES = {10, 12, 13}


def bank_sections(bank: bytes):
    pos, out = 0, {}
    while pos + 8 <= len(bank):
        tag, size = bank[pos:pos + 4], struct.unpack_from("<I", bank, pos + 4)[0]
        if pos + 8 + size > len(bank) or not tag.isalpha():
            break
        out[tag] = bank[pos + 8:pos + 8 + size]
        pos += 8 + size
    return out


def hirc_objects(hirc: bytes):
    if len(hirc) < 4:
        return
    n, pos = struct.unpack_from("<I", hirc)[0], 4
    for _ in range(n):
        if pos + 9 > len(hirc):
            return
        kind, size, oid = struct.unpack_from("<BII", hirc, pos)
        end = pos + 5 + size
        if size < 4 or end > len(hirc):
            return
        yield kind, oid, hirc[pos + 9:end]
        pos = end


def _varuint(d, o):
    v = 0
    for _ in range(5):
        b = d[o]
        o += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, o
    raise ValueError("varuint")


def _source(d, o):
    """AkBankSourceData -> (media id, stream type, next offset)."""
    plugin, stream, media = struct.unpack_from("<IBI", d, o)
    o += 14
    if plugin & 0x0F == 2:
        o += 4 + struct.unpack_from("<I", d, o)[0]
    return media, stream, o


def _node_parent(d, o):
    """NodeBase prefix through DirectParentID -> parent id."""
    if d[o] not in (0, 1):
        raise ValueError("fx flag")
    nfx = d[o + 1]
    o += 2
    if nfx:
        o += 1 + 6 * nfx
    if d[o] not in (0, 1):
        raise ValueError("metadata flag")
    o += 2 + 6 * d[o + 1]
    return struct.unpack_from("<I", d, o + 4)[0]


def _music_track(d):
    n = struct.unpack_from("<I", d, 1)[0]
    o, media = 5, []
    for _ in range(n):
        m, s, o = _source(d, o)
        media.append((m, s))
    pl = struct.unpack_from("<I", d, o)[0]
    o += 4 + 44 * pl
    if pl:
        o += 4
    na = struct.unpack_from("<I", d, o)[0]
    o += 4
    for _ in range(na):
        o += 12 + 12 * struct.unpack_from("<I", d, o + 8)[0]
    return media, _node_parent(d, o)


class Graph:
    def __init__(self):
        self.parent = {}           # node -> parent node
        self.media = defaultdict(set)  # node -> {(media id, stream type)}
        self.kind = {}
        self.events = {}           # event id -> [action ids]
        self.actions = {}          # action id -> (type, target)
        self.bank_of = {}          # object id -> bank id
        self.errors = defaultdict(int)

    def add_bank(self, bank_id, bank):
        hirc = bank_sections(bank).get(b"HIRC")
        if not hirc:
            return
        for kind, oid, d in hirc_objects(hirc):
            self.kind.setdefault(oid, kind)
            self.bank_of.setdefault(oid, bank_id)
            try:
                if kind == 4:
                    n, o = _varuint(d, 0)
                    self.events[oid] = list(struct.unpack_from(f"<{n}I", d, o))
                elif kind == 3:
                    self.actions[oid] = struct.unpack_from("<HI", d, 0)
                elif kind == 2:
                    m, s, o = _source(d, 0)
                    self.media[oid].add((m, s))
                    self.parent[oid] = _node_parent(d, o)
                elif kind == 11:
                    media, self.parent[oid] = _music_track(d)
                    self.media[oid].update(media)
                elif kind in CONTAINERS:
                    self.parent[oid] = _node_parent(d, 0)
                elif kind in MUSIC_NODES:
                    self.parent[oid] = _node_parent(d, 1)
            except (struct.error, ValueError, IndexError):
                self.errors[kind] += 1

    def media_events(self):
        """-> {media id: {event id}}, plus {media id: stream type}."""
        children = defaultdict(list)
        for c, p in self.parent.items():
            if p:
                children[p].append(c)
        below = {}

        def leaves(node):
            if node in below:
                return below[node]
            below[node] = set()      # cycle guard
            out = set(self.media.get(node, ()))
            for c in children.get(node, ()):
                out |= leaves(c)
            below[node] = out
            return out

        res = defaultdict(set)
        for ev, acts in self.events.items():
            for a in acts:
                t = self.actions.get(a, (None, None))[1]
                if t:
                    for m, _ in leaves(t):
                        res[m].add(ev)
        stream = {}
        for ms in self.media.values():
            for m, s in ms:
                stream.setdefault(m, s)
        return res, stream


def pck_rows(db, layer):
    return db.execute(
        "SELECT m.package, a.path, f.name, b.offset, b.size FROM m_assets a "
        "JOIN manifests m ON m.id = a.manifest_id "
        "JOIN m_bundles b ON b.manifest_id = a.manifest_id AND b.idx = a.bundle_idx "
        "JOIN m_files f ON f.manifest_id = b.manifest_id AND f.idx = b.file_idx "
        "WHERE m.layer = ? AND a.path LIKE '%.pck' ORDER BY a.asset_id", (layer,)).fetchall()


def _src(layer, package, name):
    root = LAYERS[layer] / package
    for p in (root / "BundleFiles" / name, root / name):
        if p.is_file():
            return p
    return None


def build(db, layer):
    from .poolpaths import find_pool
    _, pool = find_pool(db, layer)
    names = {}
    for i in range(len(pool)):
        t = pool.get(i)
        if t and len(t) < 160 and "/" not in t:
            names.setdefault(F.wwise_fnv(t), t)
    g = Graph()
    where = {}  # media id -> (pck, language, kind)
    for package, path, fname, off, size in pck_rows(db, layer):
        src = _src(layer, package, fname)
        if src is None:
            continue
        with open(src, "rb") as f:
            f.seek(off)
            head = f.read(8)
            f.seek(off)
            hdr = f.read(8 + struct.unpack_from("<I", head, 4)[0])
            _, entries = F.akpk_entries(hdr)
            for kind, fid, lang, eoff, esz in entries:
                if kind == "bank":
                    f.seek(off + eoff)
                    g.add_bank(fid, f.read(esz))
                elif kind == "stream":
                    where.setdefault(fid, (path, lang, kind))
    res, stream = g.media_events()
    return g, names, res, stream, where


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(MANIFEST_DB))
    ap.add_argument("--layer", default="patch", choices=("patch", "builtin"))
    ap.add_argument("--out", default=str(LAB_ROOT / "reports" / "wwise_media.tsv"))
    a = ap.parse_args(argv)
    db = sqlite3.connect(a.db)
    g, names, res, stream, where = build(db, a.layer)
    rows = ["media_id\tevent\tevent_id\tevent_bank\tstream_type\tpck\tlanguage"]
    every = set(stream) | set(where)
    named_streams = 0
    for m in sorted(every):
        pck, lang, _ = where.get(m, ("", "", ""))
        evs = sorted(res.get(m, ()), key=lambda e: names.get(e, ""))
        if m in where and evs:
            named_streams += 1
        for e in evs or [None]:
            rows.append(f"{m}\t{names.get(e, '') if e else ''}\t{e or ''}\t"
                        f"{names.get(g.bank_of.get(e), '') if e else ''}\t{stream.get(m, '')}\t{pck}\t{lang}")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("\n".join(rows) + "\n", encoding="utf-8")
    ev_named = sum(1 for e in g.events if e in names)
    print(f"objects {len(g.kind)}, events {len(g.events)} ({ev_named} named), actions {len(g.actions)}, "
          f"sound/track nodes {len(g.media)}, parse errors {dict(g.errors)}")
    print(f"media referenced by HIRC {len(stream)}, streamed wem {len(where)}, "
          f"streamed wem reached by an event {named_streams}, media with events {len(res)}")
    print(f"-> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
