"""Export models/textures for container paths matched in the index.

    python -m azurlab.export unitypy REGEX [--out exports/<name>]
    python -m azurlab.export stage   REGEX [--out exports/<name>/bundles]
    python -m azurlab.export fbx     REGEX [--out exports/<name>]

REGEX matches original `Assets/...` container paths (case-insensitive).  The
matched archives plus their dependency closure (serialized-file externals ->
CAB -> archive, patch layer preferred) are sliced out of their `.r` payloads.

* `unitypy` loads the closure into one UnityPy environment and writes, for
  every matched container: Mesh -> OBJ, Texture2D/Sprite -> PNG,
  Material -> JSON (shader, texture slots, floats, colours), and prefab
  GameObject -> JSON scene graph (local TRS, renderer -> mesh/material
  bindings, bone lists).  Static meshes only: skin weights are not written.
* `stage` writes the closure as one `<bundle>.bundle` per archive (still
  UnityCN-encrypted) for external tools.
* `fbx` stages then runs AnimeStudio.CLI `--game AzurPromiliaCBT2` with
  Animator/GameObject Convert export, which writes skinned FBX with bones plus
  the referenced textures.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .crypto import UNITY_VERSION, setup_unitypy
from .paths import ANIMESTUDIO_CLI, EXPORT_DIR, LAYERS
from .query import connect, dependency_closure


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120]


def resolve(con, regex, closure=True):
    rows = con.execute("SELECT path, class, path_id, archive_id FROM container_best WHERE path REGEXP ?",
                       (regex,)).fetchall()
    ids = {r[3] for r in rows}
    return rows, (dependency_closure(con, ids) if closure else ids)


def read_archive(con, aid) -> tuple[str, bytes]:
    name, layer, rel, off, size = con.execute(
        "SELECT bundle_name, layer, relpath, offset, size FROM bundle_best WHERE id=?", (aid,)).fetchone()
    with open(LAYERS[layer] / rel, "rb") as f:
        f.seek(off)
        return name, f.read(size)


SKIP_BUNDLES_STAGE = frozenset({"d_u_s"})


def stage(con, closure, out: Path, skip=SKIP_BUNDLES_STAGE) -> Path:
    """Write each archive as `<bundle>.bundle` (still UnityCN-encrypted, as shipped)."""
    out.mkdir(parents=True, exist_ok=True)
    for aid in sorted(closure):
        name, data = read_archive(con, aid)
        if name in skip:
            continue
        (out / f"{_safe(name)}.bundle").write_bytes(data)
    return out


SKIP_BUNDLES = frozenset({"d_u_s"})   # 85 MB shader bundle; shader names come from the index


def _indexed_environment_class():
    UnityPy = setup_unitypy()
    from UnityPy.environment import simplify_name

    class IndexedEnvironment(UnityPy.Environment):
        """UnityPy environment that loads a referenced CAB's archive on demand.

        Externals are recorded per serialized file, so a shared bundle lists the
        dependencies of every asset it holds; loading the whole transitive
        closure drags in hundreds of unrelated archives.  Here only archives a
        dereferenced PPtr actually reaches are read (from the index's
        CAB -> archive join, patch layer preferred).
        """

        def __init__(self, con, skip=SKIP_BUNDLES):
            super().__init__()
            self._con, self._skip, self.loaded = con, set(skip), {}

        def load_archive(self, aid):
            if aid not in self.loaded:
                name, data = read_archive(self._con, aid)
                self.loaded[aid] = name
                self.load_file(data, name=name)
            return self.loaded[aid]

        def find_file(self, name, is_dependency=True):
            cab = self.get_cab(simplify_name(name))
            if cab:
                return cab
            row = self._con.execute(
                "SELECT b.id, b.bundle_name FROM cabs c JOIN bundle_best b ON b.id = c.archive_id "
                "WHERE c.cab = ? LIMIT 1", (name.lower(),)).fetchone()
            if row is None or row[1] in self._skip or row[0] in self.loaded:
                return None
            self.load_archive(row[0])
            return self.get_cab(simplify_name(name))

    return IndexedEnvironment


def load_env(con, archive_ids, skip=SKIP_BUNDLES):
    """Environment holding `archive_ids`; their references load lazily."""
    env = _indexed_environment_class()(con, skip)
    for aid in sorted(archive_ids):
        env.load_archive(aid)
    return env


def shader_name(con, mat):
    """Shader name of a Material from the index (the shader bundle is not loaded)."""
    p = mat.m_Shader
    if p is None or p.m_PathID == 0:
        return None
    try:
        sf = mat.object_reader.assets_file
        cab = sf.name if p.m_FileID == 0 else sf.externals[p.m_FileID - 1].path
        cab = cab.replace("\\", "/").split("/")[-1].lower()
    except Exception:
        return None
    try:
        r = con.execute("SELECT name FROM shader_names WHERE cab = ? AND path_id = ?", (cab, p.m_PathID)).fetchone()
    except Exception:          # `python -m azurlab.shaders` not run yet
        r = None
    return r[0] if r else None


def _pptr_target(pptr):
    try:
        if pptr is None or (pptr.m_FileID == 0 and pptr.m_PathID == 0):
            return None
        return pptr.deref_parse_as_object()
    except Exception:
        return None


def _name(o):
    return getattr(o, "m_Name", None) or getattr(o, "name", None)


def material_json(mat, con=None, refs=None):
    texs = {}
    for key, env in mat.m_SavedProperties.m_TexEnvs:
        t = _pptr_target(env.m_Texture)
        if t is not None:
            if refs is not None and type(t).__name__ == "Texture2D":
                refs.setdefault("texture", {})[_name(t)] = t
            texs[key] = {"texture": _name(t), "class": type(t).__name__, "scale": [env.m_Scale.x, env.m_Scale.y],
                         "offset": [env.m_Offset.x, env.m_Offset.y]}
    floats = {k: v for k, v in mat.m_SavedProperties.m_Floats}
    colors = {k: [c.r, c.g, c.b, c.a] for k, c in mat.m_SavedProperties.m_Colors}
    kw = getattr(mat, "m_ValidKeywords", None) or getattr(mat, "m_ShaderKeywords", None)
    return {"name": mat.m_Name, "shader": shader_name(con, mat) if con is not None else None,
            "keywords": kw, "textures": texs, "floats": floats, "colors": colors,
            "renderQueue": getattr(mat, "m_CustomRenderQueue", None)}


def gameobject_json(go, depth=0, refs=None):
    """Prefab scene graph; meshes/materials reached are collected into `refs`."""
    refs = {} if refs is None else refs
    node = {"name": go.m_Name, "active": go.m_IsActive, "layer": go.m_Layer, "components": []}
    tr = None
    for comp in go.m_Component:
        c = _pptr_target(comp.component)
        if c is None:
            continue
        cname = type(c).__name__
        if cname in ("Transform", "RectTransform"):
            tr = c
            q, p, s = c.m_LocalRotation, c.m_LocalPosition, c.m_LocalScale
            node["trs"] = {"t": [p.x, p.y, p.z], "r": [q.x, q.y, q.z, q.w], "s": [s.x, s.y, s.z]}
            continue
        entry = {"type": cname}
        if cname == "MeshFilter":
            entry["mesh"] = _ref(refs, "mesh", _pptr_target(c.m_Mesh))
        elif cname in ("MeshRenderer", "SkinnedMeshRenderer"):
            entry["materials"] = [_ref(refs, "material", _pptr_target(m)) for m in c.m_Materials]
            if cname == "SkinnedMeshRenderer":
                entry["mesh"] = _ref(refs, "mesh", _pptr_target(c.m_Mesh))
                bones = []
                for b in c.m_Bones:
                    t = _pptr_target(b)
                    g = _pptr_target(t.m_GameObject) if t is not None else None
                    bones.append(_name(g))
                entry["bones"] = bones
                root = _pptr_target(c.m_RootBone)
                entry["rootBone"] = _name(_pptr_target(root.m_GameObject)) if root is not None else None
        elif cname == "MonoBehaviour":
            script = _pptr_target(c.m_Script)
            entry["script"] = getattr(script, "m_ClassName", None)
        elif cname == "Animator":
            entry["avatar"] = _name(_pptr_target(c.m_Avatar))
            entry["controller"] = _name(_pptr_target(c.m_Controller))
        node["components"].append(entry)
    if tr is not None and depth < 64:
        node["children"] = []
        for ch in tr.m_Children:
            t = _pptr_target(ch)
            g = _pptr_target(t.m_GameObject) if t is not None else None
            if g is not None:
                node["children"].append(gameobject_json(g, depth + 1, refs))
    return node


def _ref(refs, kind, obj):
    if obj is None:
        return None
    refs.setdefault(kind, {})[_name(obj)] = obj
    return _name(obj)


def export_unitypy(con, regex, out: Path):
    rows, _ = resolve(con, regex, closure=False)
    if not rows:
        print("no container matched", regex)
        return 1
    env = load_env(con, {r[3] for r in rows})
    # path ids are only unique within one serialized file: key by (CAB, path id)
    by_cab_pid = {(obj.assets_file.name.lower(), obj.path_id): obj for obj in env.objects}
    cabs_of = {}
    for aid in {r[3] for r in rows}:
        cabs_of[aid] = [c for (c,) in con.execute("SELECT cab FROM cabs WHERE archive_id=?", (aid,))]
    out.mkdir(parents=True, exist_ok=True)
    written = {"mesh": 0, "texture": 0, "material": 0, "prefab": 0}
    seen = set()
    manifest = []
    for path, cls, pid, aid in rows:
        obj = next((by_cab_pid[(c, pid)] for c in cabs_of[aid] if (c, pid) in by_cab_pid), None)
        if obj is None:
            manifest.append({"container": path, "class": cls, "error": "object not found in loaded closure"})
            continue
        stem = out / Path(path).with_suffix("").name
        try:
            data = obj.read()
            if cls == "Mesh":
                (stem.with_suffix(".obj")).write_text(data.export(), encoding="utf-8")
                written["mesh"] += 1
            elif cls in ("Texture2D", "Sprite"):
                data.image.save(stem.with_suffix(".png"))
                written["texture"] += 1
            elif cls == "Material":
                stem.with_suffix(".material.json").write_text(json.dumps(material_json(data, con), indent=1), encoding="utf-8")
                written["material"] += 1
            elif cls == "GameObject":
                refs = {}
                scene = gameobject_json(data, refs=refs)
                stem.with_suffix(".prefab.json").write_text(json.dumps(scene, indent=1), encoding="utf-8")
                written["prefab"] += 1
                for k, v in _export_refs(con, refs, out / (stem.name + "_parts"), seen).items():
                    written[k] += v
            manifest.append({"container": path, "class": cls, "out": stem.name})
        except Exception as exc:
            manifest.append({"container": path, "class": cls, "error": f"{type(exc).__name__}: {exc}"})
    (out / "export_manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"matched {len(rows)} containers, loaded {len(env.loaded)} archives -> {out}")
    print(written, "errors:", sum("error" in m for m in manifest))
    return 0


def _export_refs(con, refs, out: Path, seen):
    """Write the meshes, materials and textures a prefab graph dereferenced."""
    out.mkdir(parents=True, exist_ok=True)
    n = {"mesh": 0, "material": 0, "texture": 0}
    for nm, mesh in refs.get("mesh", {}).items():
        key = ("mesh", mesh.object_reader.assets_file.name, mesh.object_reader.path_id)
        if key not in seen:
            seen.add(key)
            (out / f"{_safe(nm)}.obj").write_text(mesh.export(), encoding="utf-8")
            n["mesh"] += 1
    for nm, mat in refs.get("material", {}).items():
        mj = material_json(mat, con, refs)
        (out / f"{_safe(nm)}.material.json").write_text(json.dumps(mj, indent=1), encoding="utf-8")
        n["material"] += 1
    for nm, tex in refs.get("texture", {}).items():
        p = out / f"{_safe(nm)}.png"
        if not p.exists():
            try:
                tex.image.save(p)
                n["texture"] += 1
            except Exception as exc:
                print(f"  texture {nm}: {type(exc).__name__}: {exc}")
    return n


def reached_archives(con, rows):
    """Archives a prefab/material graph actually dereferences (seeds included).

    Walks every matched GameObject's hierarchy and its materials' textures in
    the lazy environment, so only bundles holding a referenced object load.
    Returns (env, {archive_id: bundle_name}, [(seed archive_id, root name, class)]).
    """
    env = load_env(con, {r[3] for r in rows})
    by_cab_pid = {(o.assets_file.name.lower(), o.path_id): o for o in env.objects}
    seeds = []
    for path, cls, pid, aid in rows:
        cabs = [c for (c,) in con.execute("SELECT cab FROM cabs WHERE archive_id=?", (aid,))]
        obj = next((by_cab_pid[(c, pid)] for c in cabs if (c, pid) in by_cab_pid), None)
        if obj is None:
            continue
        data = obj.read()
        refs = {}
        if cls == "GameObject":
            gameobject_json(data, refs=refs)
            for mat in refs.get("material", {}).values():
                material_json(mat, con)
        elif cls == "Material":
            material_json(data, con)
        seeds.append((aid, _name(data), cls))
    return env, dict(env.loaded), seeds


def export_fbx(con, regex, out: Path):
    """AnimeStudio Convert (FBX + textures) for matched GameObjects/Meshes.

    The staged set is the archives the graph reaches (`reached_archives`),
    still encrypted.  A CAB map over that stage lets AnimeStudio resolve
    cross-bundle PPtrs; it is then run once per seed bundle, selecting the
    root objects by name.  Selection is by name rather than `--containers`
    because the CLI's container pass (Studio.BuildAssetData) indexes objects
    of dependency-only files and throws KeyNotFoundException on SBP shared
    bundles; without a container filter and with ByType grouping it is skipped.
    """
    rows, _ = resolve(con, regex, closure=False)
    rows = [r for r in rows if r[1] in ("GameObject", "Mesh", "Material", "Texture2D", "Animator")]
    if not rows:
        print("no GameObject/Mesh/Material/Texture2D container matched", regex)
        return 1
    _, loaded, seeds = reached_archives(con, rows)
    bundles = out / "_bundles"
    if bundles.exists():
        shutil.rmtree(bundles)
    stage(con, set(loaded), bundles)
    print(f"staged {len(loaded)} archives for {len(seeds)} roots")
    base = [str(ANIMESTUDIO_CLI), "--game", "AzurPromiliaCBT2", "--unity_version", UNITY_VERSION]
    rc = subprocess.call([base[0], str(bundles), str(out / "animestudio"), *base[1:],
                          "--map_op", "CABMap", "--map_name", "azurlab_stage"], cwd=out,
                         stdout=subprocess.DEVNULL)
    if rc:
        return rc
    per_seed = {}
    for aid, name, cls in seeds:
        per_seed.setdefault(aid, []).append((name, cls))
    for aid, items in per_seed.items():
        src = bundles / f"{_safe(loaded[aid])}.bundle"
        types = sorted({cls for _, cls in items})
        names = "^(" + "|".join(re.escape(n) for n, _ in items) + ")$"
        cmd = [base[0], str(src), str(out / "animestudio"), *base[1:],
               "--map_op", "CABMap,Load", "--map_name", "azurlab_stage",
               "--types", *types, "--names", names, "--group_assets", "ByType", "--export_type", "Convert"]
        print(" ".join(cmd))
        rc = subprocess.call(cmd, cwd=out) or rc
    return rc


def default_out_name(regex: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*", regex.split("/")[-1] or regex)
    return _safe("_".join(w for w in words if w.lower() not in ("assets", "fbx", "prefab")) or "export")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["unitypy", "stage", "fbx"])
    ap.add_argument("regex")
    ap.add_argument("--out")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    con = connect(a.db)
    out = Path(a.out) if a.out else EXPORT_DIR / default_out_name(a.regex)
    if a.mode == "unitypy":
        return export_unitypy(con, a.regex, out)
    if a.mode == "stage":
        rows, closure = resolve(con, a.regex)
        stage(con, closure, out)
        print(f"{len(rows)} containers, {len(closure)} archives -> {out}")
        return 0
    return export_fbx(con, a.regex, out)


if __name__ == "__main__":
    sys.exit(main())
