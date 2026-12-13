"""Join character/creature prefabs to the Part assets that dress them.

    python -m azurlab.creatures [--prefix pre_2_81_] [--limit N] [--out reports/prefab_parts.tsv]

Character prefabs (`Assets/ResourcesAssets/Character/Prefab/pre_<race>_<body>_<id>.prefab`,
and the PV copies) ship their SkinnedMeshRenderers with Mesh, Materials and
AABB cleared; the runtime fills them from Part assets
(`Character/Part/ast_<partName>[_<quality>].asset`).

Source of the join - the prefab's own `BiologyAvatar` MonoBehaviour:
`data.part.avatarPartMap.m_entries[]` = {partType (bit flag), partName,
isUpdateBone, renderers[{name, shadowPassIndex, hasShadows, renderer PPtr}]}.
That is the authored part list (e.g. pre_1_13_700052: 2 cloth_001,
4 hair_007, 512 1_00_tail_015, 2048 head_012, 8192 animear_000,
16384 shadowproxy_700052; pre_2_81_500096: 4096 2_81_body_080 on
mesh_body + mesh_bodytrans).

Independent byte check per renderer: `BiologyAvatar.data.bone.boneMap`
maps bone Transforms to `nameHash`, so the renderer's `m_Bones` becomes an
ordered hash list; the declared Part's `meshDatas[i].useBoneHashes` must
equal it for some i.  `check` column:

* `binding` - the declared Part has a mesh skinned to exactly this bone list;
* `binding_differs` - Part exists but no meshData has this bone list;
* `part_missing` - no Part asset of that name in the index;
* `undeclared` - renderer not named by any avatarPartMap entry (stays empty
  at runtime unless code adds a part).

Bone binding alone cannot pick a Part: many heads/hairs/bodies share one
skeleton slice (pre_3_91 bodies 000..007 are identical bindings), which is
why the authored map, not the binding, is the source.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

from .character import connect
from .export import load_env
from .paths import LAB_ROOT

PREFAB_LIKE = "Assets/ResourcesAssets/Character/Prefab/pre_%.prefab"
PART_LIKE = "Assets/ResourcesAssets/Character/Part/ast_%.asset"
PART_RE = re.compile(r".*/ast_(.+?)(?:_(extra|extramobile|lod\d))?\.asset$")
QUALITY_ORDER = ["lod0", None, "extra", "extramobile", "lod1", "lod2", "lod3", "lod4", "lod5"]


def preferred_parts(con):
    """-> {partName: (rank, quality, archive_id, path_id)}, best quality per name."""
    best = {}
    for path, aid, pid in con.execute(
            "SELECT path, archive_id, path_id FROM container_best WHERE path LIKE ?", (PART_LIKE,)):
        m = PART_RE.match(path)
        if not m:
            continue
        rank = QUALITY_ORDER.index(m[2])
        if m[1] not in best or rank < best[m[1]][0]:
            best[m[1]] = (rank, m[2], aid, pid)
    return best


def _obj(env, pid):
    for o in env.objects:
        if o.path_id == pid:
            return o
    return None


class PartBindings:
    """Lazy {partName: [tuple(useBoneHashes) per meshData]}."""

    def __init__(self, con, parts):
        self.con, self.parts, self.cache = con, parts, {}

    def get(self, name):
        if name not in self.cache:
            entry = self.parts.get(name)
            if entry is None:
                self.cache[name] = None
            else:
                t = _obj(load_env(self.con, {entry[2]}), entry[3]).read_typetree()
                self.cache[name] = [tuple(md.get("useBoneHashes") or ()) for md in t.get("meshDatas") or []]
        return self.cache[name]


def read_prefab(env):
    """-> (avatarPartMap entries, {renderer path_id: (name, [bone hash or None])},
    (owner object, matParamAsset PPtr dict) or None)."""
    tmap, entries, recipe_ref = {}, [], None
    for o in env.objects:
        if o.type.name != "MonoBehaviour":
            continue
        try:
            t = o.read_typetree()
        except Exception:  # noqa: BLE001 - scripts without typetree
            continue
        d = t["data"] if isinstance(t.get("data"), dict) else t
        bone, part = d.get("bone"), d.get("part")
        if isinstance(bone, dict) and "boneMap" in bone:
            for e in bone["boneMap"]["m_entries"]:
                tmap[e["transform"]["m_PathID"]] = e["nameHash"]
        if isinstance(part, dict) and "avatarPartMap" in part:
            entries.extend(part["avatarPartMap"]["m_entries"])
            mat = d.get("material")
            if isinstance(mat, dict) and isinstance(mat.get("matParamAsset"), dict):
                recipe_ref = (o, mat["matParamAsset"])
    gos = {o.path_id: o for o in env.objects if o.type.name == "GameObject"}
    rends = {}
    for o in env.objects:
        if o.type.name == "SkinnedMeshRenderer":
            d = o.read_typetree()
            go = gos.get(d["m_GameObject"]["m_PathID"])
            rends[o.path_id] = (go.read().m_Name if go else "?", [tmap.get(b["m_PathID"]) for b in d["m_Bones"]])
    return entries, rends, recipe_ref


def join_prefab(env, bindings, recipes=None):
    """-> rows (renderer, partType, partName, bones, check, mesh_index) for one prefab bundle.

    With `recipes` (a RecipeAudit) also returns the prefab's recipe coverage row."""
    entries, rends, recipe_ref = read_prefab(env)
    rows, seen = [], set()
    for e in entries:
        meshes = bindings.get(e["partName"])
        for r in e["renderers"]:
            pid = r["renderer"]["m_PathID"]
            seen.add(pid)
            rname, hashes = rends.get(pid, (r["name"], []))
            if meshes is None:
                check, idx = "part_missing", ""
            else:
                hit = [i for i, m in enumerate(meshes) if m == tuple(hashes) and None not in hashes]
                check, idx = ("binding", ",".join(map(str, hit))) if hit else ("binding_differs", "")
            rows.append((rname, e["partType"], e["partName"], len(hashes), check, idx))
    for pid, (rname, hashes) in rends.items():
        if pid not in seen:
            rows.append((rname, "", "", len(hashes), "undeclared", ""))
    if recipes is None:
        return rows
    return rows, recipes.audit(entries, recipe_ref)


class RecipeAudit:
    """Coverage of each prefab's MeshRecipe against its own avatarPartMap.

    Uses `character.Recipe.match`, the rule the builder applies: an item
    reaches a declared renderer of a Part whose `partType` shares a bit with
    the item's, narrowed to the item's (else its group's) `rendererNames`
    when that list is non-empty.
    Unreached items are classified: `part_type_zero` (item partType 0),
    `renderer_not_declared` (no avatarPartMap renderer of that name),
    `part_type_differs` (renderer declared, but under a Part of another type).
    """

    REASONS = ("part_type_zero", "renderer_not_declared", "part_type_differs")

    def __init__(self, con):
        self.con, self.cache = con, {}

    def recipe(self, owner, ref):
        from .character import Recipe, recipe_archive
        loc = recipe_archive(self.con, owner, ref)
        if loc is None:
            return None
        if loc not in self.cache:
            obj = _obj(load_env(self.con, {loc[0]}), loc[1])
            self.cache[loc] = Recipe(obj) if obj is not None else None
        return self.cache[loc]

    def audit(self, entries, recipe_ref):
        if recipe_ref is None or not recipe_ref[1].get("m_PathID"):
            return {"recipe": "", "state": "no_recipe"}
        rcp = self.recipe(*recipe_ref)
        if rcp is None:
            return {"recipe": "", "state": "recipe_unresolved"}
        reached = set()
        declared = {}
        for e in entries:
            for r in e["renderers"]:
                declared.setdefault(r["name"], set()).add(int(e["partType"] or 0))
                reached.update(rcp.match(e["partType"], r["name"]))
        row = {"recipe": rcp.name, "state": "ok", "items": len(rcp.items), "reached": len(reached)}
        for n, (_, _, it, rn, _ovl) in enumerate(rcp.items):
            if n in reached:
                continue
            if not int(it.get("partType") or 0):
                why = "part_type_zero"
            elif not any(x in declared for x in rn):
                why = "renderer_not_declared"
            else:
                why = "part_type_differs"
            row[why] = row.get(why, 0) + 1
        return row


def load_table(path: Path):
    """reports/prefab_parts.tsv -> {prefab: [partName, ...]} (declared parts, map order)."""
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        f = line.split("\t")
        if len(f) > 3 and f[3] and f[3] not in out.setdefault(f[0], []):
            out[f[0]].append(f[3])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db")
    ap.add_argument("--limit", type=int, help="only the first N prefabs (testing)")
    ap.add_argument("--prefix", default="pre_", help="prefab name prefix, e.g. pre_2_81_")
    ap.add_argument("--out", type=Path, default=LAB_ROOT / "reports" / "prefab_parts.tsv")
    ap.add_argument("--recipes-out", type=Path, default=LAB_ROOT / "reports" / "prefab_recipes.tsv")
    a = ap.parse_args(argv)
    con = connect(a.db)
    bindings = PartBindings(con, preferred_parts(con))
    audit = RecipeAudit(con)
    rcols = ["recipe", "state", "items", "reached", *RecipeAudit.REASONS]
    rout, rstats = ["prefab\t" + "\t".join(rcols)], Counter()
    prefabs = con.execute("SELECT path, archive_id FROM container_best WHERE path LIKE ? ORDER BY path",
                          (PREFAB_LIKE,)).fetchall()
    prefabs = [p for p in prefabs if Path(p[0]).stem.startswith(a.prefix)][:a.limit]
    out = ["prefab\trenderer\tpart_type\tpart\tbones\tcheck\tmesh_index"]
    stats = Counter()
    for n, (path, aid) in enumerate(prefabs):
        if n % 100 == 0:
            print(f"  prefabs {n}/{len(prefabs)}", file=sys.stderr, flush=True)
        stem = Path(path).stem
        try:
            rows, rrow = join_prefab(load_env(con, {aid}), bindings, audit)
        except Exception as e:  # noqa: BLE001 - recorded per prefab
            out.append(f"{stem}\t\t\t\t\terror {e!r}"[:300])
            stats["prefab_error"] += 1
            continue
        if not any(r[2] for r in rows):
            stats["prefab_without_map"] += 1
        for r in rows:
            stats[r[4]] += 1
            out.append("\t".join([stem, *map(str, r)]))
        rstats["prefab_" + rrow["state"]] += 1
        for k in ("items", "reached", *RecipeAudit.REASONS):
            rstats["item_" + k] += rrow.get(k, 0)
        rout.append("\t".join([stem, *(str(rrow.get(k, "")) for k in rcols)]))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text("\n".join(out) + "\n", encoding="utf-8")
    a.recipes_out.write_text("\n".join(rout) + "\n", encoding="utf-8")
    print(f"prefabs {len(prefabs)}, parts read {sum(v is not None for v in bindings.cache.values())}, "
          f"{dict(stats)}\n-> {a.out}")
    print(f"recipes read {len(audit.cache)}, {dict(rstats)}\n-> {a.recipes_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
