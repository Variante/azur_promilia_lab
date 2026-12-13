"""Tags and table text for every Wwise event.

    python -m azurlab.audiotext            :: writes data/audio_text.sqlite
    python -m azurlab.audiotext --report   :: coverage by tag / source

Inputs are only what the client ships: the event list
(`exports/raw/audio/SoundbanksInfo.events.tsv`) and the decoded tables
(`exports/raw/tables/*.json`).  Three joins, all exact:

1. **Table references.**  Every non-localised string cell of every table is
   compared (case-insensitive) with the event names, as written and with a
   `Play_` prefix.  A hit records `table#row.column`; the row's localised
   `@chs` cells become the event's text (speaker = `Speaker_Name@chs` when
   the row has one).  This finds story lines (`story_text.VoiceEventId`),
   character voice lines (`char_voice.audioEvent`), BGM/ambience owners
   (`world_city`, `world_enemy_group`, ...) and UI/SFX packs without a hand
   list of tables.
2. **Voice slots.**  `char_voice_words_{battle,explore,system}` rows are keyed
   by character id with one `<slot>@chs` column per line; the client plays
   `Play_VO_<Kind>_<id>_<slot>` (QVO for Kibo).  A slot whose event does not
   exist is not guessed.
3. **Names.**  A 6-digit token in an event name is a unit id; it is named
   only from tables whose id space is that unit
   (`char_data.characterName`, `hero.name`, `pet.name`, `mount.name`,
   `char_voice_hero_tab.name`).  Other tables reuse the numbers for unrelated
   rows and are not used.

Tags are the name's own tokens (kind, domain) mapped to a coarse group
(voice / sfx / music / control), plus `3P`, `has text` and character names.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict

from .paths import EXPORT_DIR, LAB_ROOT

RAW = EXPORT_DIR / "raw"
TABLES = RAW / "tables"
EVENTS_TSV = RAW / "audio" / "SoundbanksInfo.events.tsv"
DB = LAB_ROOT / "data" / "audio_text.sqlite"

NAME_TABLES = [("char_data", "characterName@chs"), ("hero", "name@chs"), ("pet", "name@chs"),
               ("mount", "name@chs"), ("char_voice_hero_tab", "name@chs")]
SLOT_TABLES = [("char_voice_words_battle", "Battle"), ("char_voice_words_explore", "Explore"),
               ("char_voice_words_system", "System")]
GROUP = {"VO": "voice", "QVO": "voice", "NCQ": "voice", "BR": "voice", "SFX": "sfx", "CREAT": "sfx",
         "CHAR": "sfx", "Motion": "sfx", "Mus": "music", "Music": "music", "ME": "music",
         "Silence": "silence", "State": "control", "Switch": "control", "Volume": "control",
         "RTPC": "control", "Pitch": "control"}
KIND_LABEL = {"VO": "character voice", "QVO": "kibo voice", "NCQ": "npc voice", "BR": "kibo breath",
              "ME": "music event", "CREAT": "creature sfx", "CHAR": "character sfx"}
# preferred text columns, in order; anything else localised follows in column order
TEXT_PREF = ["Dialog_Detail", "text", "content", "desc", "description", "title", "name"]
SKIP_TEXT = re.compile(r"^Option\d+$|^Speaker_Name$|unlockCondition", re.I)
ID6 = re.compile(r"(?<![0-9])(\d{6})(?![0-9])")


def load_events():
    with EVENTS_TSV.open(encoding="utf-8") as f:
        return [r["event"] for r in csv.DictReader(f, delimiter="\t")]


def iter_tables():
    for p in sorted(TABLES.glob("*.json")):
        if p.name.startswith("_"):
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("rows"):
            yield p.stem, d["rows"]


def row_text(row):
    loc = {k[:-4]: v for k, v in row.items() if k.endswith("@chs") and isinstance(v, str) and v.strip()}
    speaker = loc.get("Speaker_Name", "")
    order = [c for c in TEXT_PREF if c in loc] + [c for c in loc if c not in TEXT_PREF]
    texts = [loc[c] for c in order if not SKIP_TEXT.search(c)]
    return speaker, texts[:2]


def unit_names():
    names = {}
    for t, col in NAME_TABLES:
        p = TABLES / f"{t}.json"
        if not p.is_file():
            continue
        for r in json.loads(p.read_text(encoding="utf-8"))["rows"]:
            v = r.get(col)
            if isinstance(v, str) and v.strip() and str(r.get("id", "")) not in names:
                names[str(r["id"])] = v.strip()
    return names


def cell_strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from cell_strings(x)


def tags_for(event, names):
    p = event.split("_")
    tags = []
    action = p[0]
    kind = p[1] if len(p) > 1 else ""
    if action not in ("Play",):
        tags.append("control" if action not in GROUP else GROUP[action])
        tags.append(action.lower())
    else:
        g = GROUP.get(kind)
        if g is None and len(p) > 2:
            g = GROUP.get(p[2])
        if g:
            tags.append(g)
        for x in (kind, p[2] if len(p) > 2 else ""):
            if x in KIND_LABEL:
                tags.append(KIND_LABEL[x])
    dom = next((x for x in p[2:4] if x.isalpha() and x not in GROUP), "")
    if dom:
        tags.append(dom.lower())
    if "AMB" in p or "Amb" in p or "LP" in p:
        tags.append("loop/ambience")
    if "3P" in p:
        tags.append("3P")
    chars = []
    for m in ID6.findall(event):
        if m in names and names[m] not in chars:
            chars.append(names[m])
    return tags, chars


def build():
    events = load_events()
    by_lower = {e.lower(): e for e in events}
    refs = defaultdict(list)          # event -> [source]
    texts = defaultdict(list)         # event -> [(speaker, text)]
    for t, rows in iter_tables():
        for r in rows:
            hit = []
            for k, v in r.items():
                if k.endswith("@chs") or "@" in k:
                    continue
                for s in cell_strings(v):
                    if not s or len(s) < 6 or len(s) > 160:
                        continue
                    sl = s.lower()
                    e = by_lower.get(sl) or by_lower.get("play_" + sl)
                    if e:
                        hit.append((e, k))
            if not hit:
                continue
            speaker, tx = row_text(r)
            for e, k in hit:
                src = f"{t}#{r.get('id', '')}.{k}"
                if src not in refs[e]:
                    refs[e].append(src)
                for x in tx:
                    if (speaker, x) not in texts[e]:
                        texts[e].append((speaker, x))
    slot_hits = Counter()
    for t, kind in SLOT_TABLES:
        p = TABLES / f"{t}.json"
        if not p.is_file():
            continue
        for r in json.loads(p.read_text(encoding="utf-8"))["rows"]:
            for k, v in r.items():
                if not (k.endswith("@chs") and isinstance(v, str) and v.strip()):
                    continue
                slot = k[:-4]
                for pre in ("VO", "QVO"):
                    e = by_lower.get(f"play_{pre}_{kind}_{r['id']}_{slot}".lower())
                    if e:
                        refs[e].append(f"{t}#{r['id']}.{slot}")
                        texts[e].append(("", v.strip()))
                        slot_hits[t] += 1
    names = unit_names()
    DB.unlink(missing_ok=True)
    db = sqlite3.connect(DB)
    db.executescript("""
        CREATE TABLE event_text(event TEXT PRIMARY KEY, tags TEXT, characters TEXT,
                                speaker TEXT, text TEXT, sources TEXT);
        CREATE TABLE tag_counts(tag TEXT PRIMARY KEY, n INTEGER);""")
    tc = Counter()
    rows = []
    for e in events:
        tags, chars = tags_for(e, names)
        tx = texts.get(e, [])
        if tx:
            tags.append("has text")
        # story rows name the player "{playerName}"
        speaker = next((s for s, _ in tx if s), "").replace("{playerName}", "player")
        if speaker and speaker not in chars:
            chars.append(speaker)
        tc.update(tags)
        tc.update(f"char:{c}" for c in chars)
        rows.append((e, json.dumps(tags, ensure_ascii=False), json.dumps(chars, ensure_ascii=False), speaker,
                     "\n".join(x for _, x in tx[:4]), json.dumps(refs.get(e, [])[:8], ensure_ascii=False)))
    db.executemany("INSERT OR REPLACE INTO event_text VALUES (?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO tag_counts VALUES (?,?)", tc.items())
    db.commit()
    print(f"{len(events)} events, {sum(1 for r in rows if r[4])} with text, "
          f"{sum(1 for r in rows if r[2] != '[]')} with a character, slots {dict(slot_hits)}")


def report():
    db = sqlite3.connect(DB)
    for t, n in db.execute("SELECT tag, n FROM tag_counts WHERE tag NOT LIKE 'char:%' ORDER BY n DESC LIMIT 40"):
        print(n, t, sep="\t")
    src = Counter()
    for (s,) in db.execute("SELECT sources FROM event_text WHERE sources != '[]'"):
        for x in json.loads(s):
            src[x.split("#")[0] + "." + x.rsplit(".", 1)[-1]] += 1
    print("-- sources")
    for k, n in src.most_common(30):
        print(n, k, sep="\t")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args(argv)
    if a.report:
        return report()
    build()


if __name__ == "__main__":
    sys.exit(main())
