"""Export every 2D image the client ships (Texture2D + Sprite) as PNG.

    python -m azurlab.images                 :: everything (resumable)
    python -m azurlab.images --like "Assets/Arts/UI/Icon/%" --jobs 12
    python -m azurlab.images --report        :: counts by category

Source of truth is the container table of `data/index.sqlite`
(`container_best`: one row per asset path the bundles declare).  Per path:

* a `Texture2D` container is exported as the full texture;
* a `Sprite` sharing its path with a `Texture2D` is that texture's own sprite
  (Unity imports `x.png` as a texture plus a sprite) and is not exported
  again unless the path holds several sprites (sliced sheets: each gets
  `<stem>#<sprite name>.png`);
* a `Sprite` without a texture container lives in a packed SpriteAtlas; its
  rect is cut out of the atlas page (UnityPy `Sprite.image`, which reads
  `m_RD` and the atlas PPtr) and exported under the sprite's own path.

Output mirrors the asset path under `exports/images/` (the leading `Assets/`
dropped, extension `.png`).  `data/images.sqlite` records each image's path,
class, category, size and error, so the WebUI gallery needs no file scan.
Texture2DArray and Cubemap containers are listed but not flattened.
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from .paths import EXPORT_DIR, LAB_ROOT

INDEX_DB = LAB_ROOT / "data" / "index.sqlite"
IMAGES_DB = LAB_ROOT / "data" / "images.sqlite"
OUT = EXPORT_DIR / "images"

# (prefix, category) - first match wins; categories drive the gallery chips
# (regex on the container path, category) -- first match wins.  The groups are
# what a person browses for (characters, kibo, items, ...), not engine folders.
_ICON = r"Assets/Arts/UI/Icon/"
CATEGORIES = [
    (_ICON + r"(Hero(M|S|L|HeadBig|PixelIcon|Group\w*|ClothingSpecIcon|FavorPlotPic)|Avatar|AvatarIcon|SituationHead|DialogIcon|ProfessionTrial)/", "character art"),
    (r"Assets/ResourcesAssets/UI/Texture/(HeroL|HeroTaskGet|PlayerDress)/", "character art"),
    (_ICON + r"(Pet(?!Elem|Skill|Talent|Star|Score|Upgrade)\w*|KiboDuelAvatar|KiboArea|VehiclePixelIcon|VehicleDynamic)/", "kibo & mounts"),
    (r"Assets/ResourcesAssets/UI/Texture/(PetPixelIcon|PetBoxIcon|PetBoxCard|PetGene)/", "kibo & mounts"),
    (_ICON + r"(Item|JourneyItem|EquipmentItem|EquipmentUI|TaskItem|Home\w*Item|Currency|DungeonItem|Fish\w*|ProductAccessory|Decoration|HomeFurnitureM|Readings)/", "item icons"),
    (r"Assets/ResourcesAssets/UI/Texture/EquipmentLarge/", "item icons"),
    (_ICON + r"(SkillIcon|BuffS|abbysbuff|HeroRune|HeroElement|HeroTalentRankNum|PetSkill|PetTalent|PetElem|ProfessionIcon|Profession\w*)/", "skill & buff icons"),
    (_ICON + r"(MapNode|MapFilter|MapExploration|WorldHudIcon|Interact|PointArea|PointDomain|HomeArea)/", "map icons"),
    (_ICON + r"GamepadIcon_", "controller prompts"),
    (_ICON + r"(SoulEssence\w*|BannerBg|GameEvents\w*|ScenarioIcon|StarJourney|PhotoIcon)/", "cards & banners"),
    (r"Assets/Arts/UI/Page/(PlayerCardPage|MonthCard|Gacha)/", "cards & banners"),
    (r"Assets/Arts/(Spine/Story/|UI/Page/Scenario)", "story art"),
    (_ICON, "icons"),
    (r"Assets/Arts/UI/IconNotDynamicAtlas/", "icons"),
    (r"Assets/(ResourcesAssets/UI/Texture|Arts/UI/Texture|ResourcesLang)/", "ui art"),
    (r"Assets/(Arts/UI/Page|ResourcesAssets/UI/StaticPages)/", "ui pages"),
    (r"Assets/ResourcesAssets/UI/Font/", "fonts"),
    (r"Assets/Arts/UI_FX/", "ui effects"),
    (r"Assets/Arts/UISceneAssetStandlone/", "ui scenes"),
    (r"Assets/ResourcesAssets/Character/Expression/", "expressions"),
    (r"Assets/ResourcesAssets/World/VATNPC", "vertex animation"),
    (r"Assets/Arts/Character/", "character textures"),
    (r"Assets/Arts/Effect/", "effects"),
    (r"Assets/(Arts|ResourcesAssets)/Scene/", "scene textures"),
    (r"Assets/Arts/FieldItem/", "field items"),
]
_CAT_RE = [(re.compile(p), c) for p, c in CATEGORIES]
SCHEMA = """
CREATE TABLE IF NOT EXISTS images(
  path TEXT, sprite TEXT, class TEXT, category TEXT, archive_id INTEGER, path_id INTEGER,
  file TEXT, width INTEGER, height INTEGER, error TEXT, PRIMARY KEY(path, sprite));
"""


def category(path: str) -> str:
    for r, c in _CAT_RE:
        if r.match(path):
            return c
    return "other"


def out_file(path: str, sprite: str | None = None) -> str:
    rel = path[len("Assets/"):] if path.startswith("Assets/") else path
    stem = rel.rsplit(".", 1)[0] if "." in rel.rsplit("/", 1)[-1] else rel
    if sprite:
        stem += "#" + "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in sprite)
    return stem + ".png"


# Data textures UnityPy cannot turn into an 8-bit image.  They are not art:
# R16 = baked shadow slices, RG16 = terrain height tiles (R,G = one
# little-endian uint16 height: smooth only in that byte order), RGBAHalf = vertex
# animation (VAT) and ghost-trail tracks, RGBAFloat = spline position
# tracks, BC6H = HDR sky irradiance.  The PNG
# is a *preview*: each channel is stretched over its own value range so the
# structure is visible; it is not the stored value.
_DATA_FORMATS = {9: "R16", 62: "RG16", 17: "RGBAHalf", 20: "RGBAFloat", 24: "BC6H"}


def data_texture_preview(d):
    """PIL image for a data texture of a format in _DATA_FORMATS, else None."""
    fmt = int(d.m_TextureFormat)
    if fmt not in _DATA_FORMATS:
        return None
    import numpy as np
    from PIL import Image
    w, h = d.m_Width, d.m_Height
    raw = bytes(d.get_image_data())
    if fmt == 9:
        a = np.frombuffer(raw, "<u2", w * h).reshape(h, w, 1).astype(np.float32)
    elif fmt == 62:  # terrain tiles pack one little-endian uint16 height in R,G
        a = np.frombuffer(raw, "<u2", w * h).reshape(h, w, 1).astype(np.float32)
    elif fmt == 17:
        a = np.frombuffer(raw, "<f2", w * h * 4).reshape(h, w, 4).astype(np.float32)
        a = a[:, :, :3]
    elif fmt == 20:
        a = np.frombuffer(raw, "<f4", w * h * 4).reshape(h, w, 4)[:, :, :3].astype(np.float32)
    else:  # BC6H -> texture2ddecoder writes BGRA8 (clamped HDR)
        import texture2ddecoder
        out = texture2ddecoder.decode_bc6(raw, w, h)
        a = np.frombuffer(out, "u1", w * h * 4).reshape(h, w, 4)[:, :, [2, 1, 0]].astype(np.float32)
    a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
    lo, hi = a.min((0, 1), keepdims=True), a.max((0, 1), keepdims=True)
    a = (a - lo) / np.where(hi > lo, hi - lo, 1.0) * 255.0
    a = a.astype(np.uint8)[::-1]  # Unity rows are bottom-up
    return Image.fromarray(a[:, :, 0] if a.shape[2] == 1 else a)


def plan(con, like: str | None):
    """archive_id -> [(path, class, path_id, sprite_mode)] where sprite_mode is
    None (texture), 'atlas' (own path) or 'sliced' (suffix with its name)."""
    where = "class IN ('Texture2D','Sprite')" + (" AND path LIKE ?" if like else "")
    rows = con.execute(f"SELECT path, class, path_id, archive_id FROM container_best WHERE {where}",
                       (like,) if like else ()).fetchall()
    by_path = defaultdict(list)
    for r in rows:
        by_path[r[0]].append(r)
    jobs = defaultdict(list)
    for path, rs in by_path.items():
        tex = [r for r in rs if r[1] == "Texture2D"]
        spr = [r for r in rs if r[1] == "Sprite"]
        for r in tex[:1]:
            jobs[r[3]].append((path, "Texture2D", r[2], None))
        if len(spr) > 1:
            for r in spr:
                jobs[r[3]].append((path, "Sprite", r[2], "sliced"))
        elif spr and not tex:
            jobs[spr[0][3]].append((path, "Sprite", spr[0][2], "atlas"))
    return jobs


def _work(aid, items):
    """Runs in a worker: load one archive (deps lazily), save its images."""
    from .export import load_env
    con = sqlite3.connect(f"file:{INDEX_DB}?mode=ro", uri=True)
    res = []
    try:
        env = load_env(con, {aid})
        objs = {o.path_id: o for o in env.objects}
    except Exception as e:  # noqa: BLE001 - recorded per image, run continues
        return [(p, None, c, pid, None, 0, 0, f"load: {type(e).__name__}: {e}"[:300]) for p, c, pid, _ in items]
    for path, cls, pid, mode in items:
        sprite_name = None
        try:
            o = objs.get(pid)
            if o is None:
                raise LookupError("path_id not in archive")
            d = o.read()
            if cls == "Texture2D" and not (d.m_Width and d.m_Height):
                # dynamic font placeholders ("Font Texture" under *.otf) are 0x0
                raise ValueError("empty 0x0 texture (runtime-filled dynamic font atlas)")
            if mode == "sliced":
                sprite_name = getattr(d, "m_Name", None) or str(pid)
            rel = out_file(path, sprite_name)
            dst = OUT / rel
            if dst.is_file():
                from PIL import Image
                with Image.open(dst) as im:
                    w, h = im.size
            else:
                img = (data_texture_preview(d) if cls == "Texture2D" else None) or d.image
                w, h = img.size
                dst.parent.mkdir(parents=True, exist_ok=True)
                img.save(dst)
            res.append((path, sprite_name, cls, pid, rel, w, h, None))
        except Exception as e:  # noqa: BLE001
            res.append((path, sprite_name, cls, pid, None, 0, 0, f"{type(e).__name__}: {e}"[:300]))
    return res


def run(like=None, jobs=12, limit=None):
    con = sqlite3.connect(INDEX_DB)
    work = plan(con, like)
    db = sqlite3.connect(IMAGES_DB)
    db.executescript(SCHEMA)
    db.executemany("UPDATE images SET category = ? WHERE path = ?",
                   [(category(p), p) for (p,) in db.execute("SELECT path FROM images").fetchall()])
    done = {r[0] for r in db.execute("SELECT archive_id FROM images GROUP BY 1 HAVING sum(error IS NOT NULL) = 0")}
    todo = [(a, it) for a, it in sorted(work.items()) if a not in done]
    if limit:
        todo = todo[:limit]
    total = sum(len(it) for _, it in todo)
    print(f"{len(todo)} archives, {total} images to export ({len(set(work) & done)} archives already done)",
          flush=True)
    t0, n, errs = time.time(), 0, 0
    with ProcessPoolExecutor(jobs) as ex:
        futs = {ex.submit(_work, a, it): a for a, it in todo}
        for f in as_completed(futs):
            aid = futs[f]
            try:
                rows = f.result()
            except Exception as e:  # noqa: BLE001 - worker crash
                rows = [(p, None, c, pid, None, 0, 0, f"worker: {e}"[:300]) for p, c, pid, _ in work[aid]]
            db.execute("DELETE FROM images WHERE archive_id = ?", (aid,))
            db.executemany("INSERT OR REPLACE INTO images VALUES (?,?,?,?,?,?,?,?,?,?)",
                           [(p, s or "", c, category(p), aid, pid, fl, w, h, e) for p, s, c, pid, fl, w, h, e in rows])
            n += len(rows)
            errs += sum(1 for r in rows if r[7])
            if n % 2000 < len(rows):
                db.commit()
                rate = n / max(time.time() - t0, 1e-6)
                print(f"{n}/{total} images, {errs} errors, {rate:.0f}/s, eta {(total - n) / max(rate, 1e-6) / 60:.1f} min",
                      flush=True)
    db.commit()
    print(f"done: {n} images, {errs} errors in {(time.time() - t0) / 60:.1f} min", flush=True)


def report():
    db = sqlite3.connect(IMAGES_DB)
    for row in db.execute("SELECT category, count(*), sum(error IS NOT NULL) FROM images GROUP BY 1 ORDER BY 2 DESC"):
        print(*row, sep="\t")
    for row in db.execute("SELECT substr(error,1,60), count(*) FROM images WHERE error IS NOT NULL GROUP BY 1 "
                          "ORDER BY 2 DESC LIMIT 15"):
        print(*row, sep="\t")


def recategorize():
    db = sqlite3.connect(IMAGES_DB)
    rows = db.execute("SELECT DISTINCT path FROM images").fetchall()
    db.executemany("UPDATE images SET category=? WHERE path=?", [(category(p), p) for (p,) in rows])
    db.commit()
    for row in db.execute("SELECT category, count(*) FROM images GROUP BY 1 ORDER BY 2 DESC"):
        print(*row, sep="\t")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--like", help="SQL LIKE filter on the container path")
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--limit", type=int, help="first N archives only (smoke test)")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--recategorize", action="store_true", help="re-apply CATEGORIES to existing rows")
    a = ap.parse_args(argv)
    if a.report:
        return report()
    if a.recategorize:
        return recategorize()
    run(a.like, a.jobs, a.limit)


if __name__ == "__main__":
    sys.exit(main())
