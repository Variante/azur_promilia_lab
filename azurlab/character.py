"""Assemble modular character Parts into one skinned glTF 2.0 model.

    python -m azurlab.character pre_1_06_199001              # player prefab JSON
    python -m azurlab.character --parts 1_05_hair_039 1_06_cloth_004
    python -m azurlab.character pre_1_06_199001 --quality lod0 --out exports/chars

How characters are stored (see METHOD.md "Characters"):

* `Assets/ResourcesAssets/Character/Part/ast_<partName>_<quality>.asset` is a
  MonoBehaviour per body part (hair, cloth, head, ...).  Its typetree gives
  `partType` (bit flag), `partName`, `lodLv`, and `meshDatas[]`, each with a
  Mesh, Material list and the part's **own bone list**:
  `{boneName, boneHash, parentHash, localPosition, localEulerAngles, localScale}`.
  `meshDatas[].useBoneHashes[i]` names the bone that bind pose `i` of the Mesh
  belongs to (the Mesh's own `m_BoneNameHashes` use a different hash).
* Parts are skinned against one shared skeleton keyed by `boneHash`; a part
  only lists the bones it needs plus their ancestors it adds (hair starts at
  `Hair_All`, whose parent lives in another part).  The runtime unions them.
* `Assets/ResourcesAssets/Character/Prefab/Player/pre_*.json` TextAssets list
  `{"partType", "partName"}` for a complete outfit.

This tool unions the bone lists by `boneHash` in part order, builds one node
hierarchy, and writes every mesh as a skinned primitive.  Unity's left-handed
space is mirrored on X for glTF (positions/normals (-x,y,z), tangents
(-x,y,z,-w), rotations (x,-y,-z,w), bind poses S*M*S, reversed winding, V
flipped).  Bones whose parent is in no loaded part hang off the root; a bind-
pose bone present in no part is synthesized from its inverse bind pose.

Material fidelity is limited: the game uses custom "Lens" toon shaders (ILM,
ramp, matcap, dye masks).  glTF gets `_DiffuseMap` as base colour only; the
complete property set of every material (shader name, all textures, floats,
colours, keywords) goes to `materials.json` beside the model.

Skin recipes (MeshRecipe).  A `.prefab`'s BiologyAvatar points at
`data.material.matParamAsset`, a MonoBehaviour
`Assets/Arts/Character/Avatar/<race>/MeshRecipe/<body>/<id>/ast_*.asset`
whose `data[]` groups hold `customMaterials/Colors/Floats/Keywords/Textures/
Enums` items `{partType, key, rendererNames, isBlock, value}`.  An item
reaches the renderer named in its `rendererNames` (the group's list when its
own is empty) of a Part whose `partType` shares a bit; `Material` swaps the
renderer's material, the rest override one property (`isBlock` 1 = a
MaterialPropertyBlock, 0 = the material instance; same visible result).  The
builder applies them as per-renderer material instances, recorded under
`recipe` in materials.json, and lists items that reach no built renderer in
the report.  Null texture values are treated as "keep the material's own"
(an assumption, counted in the report).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from pathlib import Path

import numpy as np

from .export import SKIP_BUNDLES, _name, _pptr_target, _safe, load_env, shader_name
from .paths import LAB_ROOT, EXPORT_DIR
from .query import connect

PART_DIR = "Assets/ResourcesAssets/Character/Part/"
PREFAB_RE = "^Assets/ResourcesAssets/Character/Prefab/.*/{}\\.json$"
QUALITIES = ["extra", "lod0", "lod1", "lod2", "extramobile", ""]
PART_ORDER = ["body", "cloth", "head", "hair", "headdress", "animear", "ear", "tail",
              "eye", "eyebrow", "eyelash", "mouth"]
BASE_COLOR_KEYS = ("_DiffuseMap", "_BaseMap", "_MainTex", "_BaseColorMap")


# --------------------------------------------------------------------------- math

def euler_to_quat(ex, ey, ez):
    """Unity Quaternion.Euler (degrees): q = qy * qx * qz.  Returns (x, y, z, w)."""
    def axis(ax, deg):
        h = math.radians(deg) / 2
        s, c = math.sin(h), math.cos(h)
        return {"x": (s, 0, 0, c), "y": (0, s, 0, c), "z": (0, 0, s, c)}[ax]
    return qmul(qmul(axis("y", ey), axis("x", ex)), axis("z", ez))


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def trs_matrix(t, q, s):
    x, y, z, w = q
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r * np.asarray(s)
    m[:3, 3] = t
    return m


MIRROR = np.diag([-1.0, 1.0, 1.0, 1.0])


def unity_matrix(m4) -> np.ndarray:
    return np.array([[getattr(m4, f"e{r}{c}") for c in range(4)] for r in range(4)], dtype=np.float64)


def decompose(m):
    t = m[:3, 3].copy()
    sx, sy, sz = (np.linalg.norm(m[:3, i]) for i in range(3))
    r = m[:3, :3] / [sx, sy, sz]
    if np.linalg.det(r) < 0:
        sx, r = -sx, r * [-1, 1, 1]
    tr = r[0, 0] + r[1, 1] + r[2, 2]
    if tr > 0:
        s = math.sqrt(tr + 1) * 2
        q = ((r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s, s / 4)
    elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        s = math.sqrt(1 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
        q = (s / 4, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s, (r[2, 1] - r[1, 2]) / s)
    elif r[1, 1] > r[2, 2]:
        s = math.sqrt(1 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
        q = ((r[0, 1] + r[1, 0]) / s, s / 4, (r[1, 2] + r[2, 1]) / s, (r[0, 2] - r[2, 0]) / s)
    else:
        s = math.sqrt(1 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
        q = ((r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, s / 4, (r[1, 0] - r[0, 1]) / s)
    return t, q, (sx, sy, sz)


# --------------------------------------------------------------------------- glTF buffer

class Gltf:
    def __init__(self):
        self.doc = {"asset": {"version": "2.0", "generator": "azurlab.character"},
                    "scenes": [{"nodes": []}], "scene": 0, "nodes": [], "meshes": [], "skins": [],
                    "materials": [], "textures": [], "images": [], "samplers": [{}],
                    "accessors": [], "bufferViews": [], "buffers": []}
        self.bin = bytearray()

    def view(self, data: bytes, target=None) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        bv = {"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data)}
        if target:
            bv["target"] = target
        self.bin += data
        self.doc["bufferViews"].append(bv)
        return len(self.doc["bufferViews"]) - 1

    def accessor(self, arr: np.ndarray, kind: str, ctype: int, target=None, minmax=False, normalized=False):
        acc = {"bufferView": self.view(arr.tobytes(), target), "componentType": ctype,
               "count": int(arr.shape[0]), "type": kind}
        if minmax:
            acc["min"] = arr.min(axis=0).tolist()
            acc["max"] = arr.max(axis=0).tolist()
        if normalized:
            acc["normalized"] = True
        self.doc["accessors"].append(acc)
        return len(self.doc["accessors"]) - 1

    def node(self, **kw) -> int:
        self.doc["nodes"].append(kw)
        return len(self.doc["nodes"]) - 1

    def write(self, path: Path):
        self.doc["buffers"] = [{"uri": path.with_suffix(".bin").name, "byteLength": len(self.bin)}]
        doc = {k: v for k, v in self.doc.items() if v != [] or k in ("nodes", "scenes")}
        path.with_suffix(".bin").write_bytes(bytes(self.bin))
        path.write_text(json.dumps(doc, indent=1), encoding="utf-8")


F32, U16, U32, U8 = 5126, 5123, 5125, 5121


# --------------------------------------------------------------------------- resolution

def resolve_prefab_parts(con, env_loader, prefab: str):
    row = con.execute("SELECT path, archive_id, path_id FROM container_best WHERE path REGEXP ? LIMIT 1",
                      (PREFAB_RE.format(re.escape(prefab)),)).fetchone()
    if not row:
        raise SystemExit(f"no prefab JSON named {prefab!r} under Character/Prefab")
    env = env_loader({row[1]})
    for o in env.objects:
        if o.path_id == row[2]:
            text = o.read().m_Script
            text = text if isinstance(text, str) else bytes(text).decode("utf-8", "replace")
            return row[0], json.loads(text)["parts"]
    raise SystemExit(f"prefab object missing in bundle for {row[0]}")


# (prefab, partName) -> renderer names the prefab binds that part to; filled by
# prefab_avatar_parts and used to pick a quality that actually has those meshes.
PREFAB_RENDERERS: dict[tuple, set] = {}


def _covering_quality(con, part_name, qualities, want, first):
    """Quality sets are not nested: e.g. 2_81_body_059 `extra` has mesh_body09
    where lod0..5 have mesh_bodytrans, and the prefab's renderers follow lod0.
    Return the first (highest) quality whose meshDatas include every renderer
    the prefab binds to this part, else `first` unchanged."""
    if not want:
        return first
    for q in qualities:
        path = f"{PART_DIR}ast_{part_name}{'_' + q if q else ''}.asset"
        row = con.execute("SELECT archive_id, path_id FROM container_best WHERE path = ? COLLATE NOCASE",
                          (path,)).fetchone()
        if not row:
            continue
        env = load_env(con, {row[0]}, SKIP_BUNDLES)
        o = next((o for o in env.objects if o.path_id == row[1] and o.type.name == "MonoBehaviour"), None)
        if o is None:
            continue
        have = {md["meshName"] for md in o.read_typetree().get("meshDatas") or []}
        if want <= have:
            return path, row[0], row[1], q
    return first


def resolve_part(con, part_name: str, qualities):
    for q in qualities:
        path = f"{PART_DIR}ast_{part_name}{'_' + q if q else ''}.asset"
        row = con.execute("SELECT archive_id, path_id FROM container_best WHERE path = ? COLLATE NOCASE",
                          (path,)).fetchone()
        if row:
            return path, row[0], row[1], q
    return None


# --------------------------------------------------------------------------- build

class Builder:
    def __init__(self, con, out: Path, name: str):
        self.con, self.out, self.name = con, out, name
        self.g = Gltf()
        self.root = self.g.node(name=name, children=[])
        self.g.doc["scenes"][0]["nodes"].append(self.root)
        self.bones: dict[int, dict] = {}          # boneHash -> bone record
        self.bone_node: dict[int, int] = {}
        self.materials: dict[tuple, int] = {}
        self.textures: dict[tuple, int] = {}
        self.images: dict[tuple, tuple] = {}      # texture key -> (PIL image, is sRGB)
        self.bake_albedo = True
        self.material_info = []
        self.report = {"parts": [], "synthesized_bones": [], "orphan_bones": []}

    # bones -----------------------------------------------------------------
    def add_bones(self, bones):
        for b in bones:
            self.bones.setdefault(b["boneHash"], b)

    def build_skeleton(self):
        for h, b in self.bones.items():
            p, e, s = b["localPosition"], b["localEulerAngles"], b["localScale"]
            q = euler_to_quat(e["x"], e["y"], e["z"])
            self.bone_node[h] = self.g.node(name=b["boneName"], translation=[-p["x"], p["y"], p["z"]],
                                            rotation=[q[0], -q[1], -q[2], q[3]],
                                            scale=[s["x"], s["y"], s["z"]])
        for h, b in self.bones.items():
            parent = self.bone_node.get(b["parentHash"])
            if parent is None:
                parent = self.root
                if b["parentHash"]:
                    self.report["orphan_bones"].append(b["boneName"])
            self.g.doc["nodes"][parent].setdefault("children", []).append(self.bone_node[h])

    def bone_for(self, h: int, bindpose_unity: np.ndarray, label: str) -> int:
        if h not in self.bone_node:
            world = MIRROR @ np.linalg.inv(bindpose_unity) @ MIRROR
            t, q, s = decompose(world)
            n = self.g.node(name=f"{label}_{h & 0xffffffff:08x}", translation=list(t), rotation=list(q),
                            scale=list(s))
            self.g.doc["nodes"][self.root]["children"].append(n)
            self.bone_node[h] = n
            self.report["synthesized_bones"].append(self.g.doc["nodes"][n]["name"])
        return self.bone_node[h]

    # materials -------------------------------------------------------------
    def texture(self, tex) -> int | None:
        key = (tex.object_reader.assets_file.name, tex.object_reader.path_id)
        if key in self.textures:
            return self.textures[key]
        try:
            img = tex.image
        except Exception as e:  # unsupported format
            self.report.setdefault("texture_errors", []).append(f"{_name(tex)}: {e}")
            self.textures[key] = None
            self.images[key] = None
            return None
        self.images[key] = (img, int(getattr(tex, "m_ColorSpace", 1) or 0) == 1)
        self.textures[key] = self._add_image(img, _safe(_name(tex)))
        return self.textures[key]

    def _add_image(self, img, stem) -> int:
        tdir = self.out / "textures"
        tdir.mkdir(exist_ok=True)
        fn = f"{stem}.png"
        img.save(tdir / fn)
        self.g.doc["images"].append({"uri": f"textures/{fn}"})
        self.g.doc["textures"].append({"source": len(self.g.doc["images"]) - 1, "sampler": 0})
        return len(self.g.doc["textures"]) - 1

    def _tex_info(self, t, scale=(1.0, 1.0), offset=(0.0, 0.0)):
        ti = self.texture(t)
        return ti, {"texture": _name(t), "file": None if ti is None else
                    self.g.doc["images"][self.g.doc["textures"][ti]["source"]]["uri"],
                    "scale": list(scale), "offset": list(offset),
                    # Texture2D.m_ColorSpace: 1 = sRGB (linearise on sample), 0 = linear data
                    "srgb": bool((self.images.get((t.object_reader.assets_file.name, t.object_reader.path_id)) or (None, True))[1]),
                    # Texture2D.m_TextureSettings wrap: 0 repeat, 1 clamp, 2 mirror, 3 mirror once
                    "wrap": _wrap(t)}

    def material(self, mat, ov=None) -> int:
        """glTF material for `mat`; `ov` = recipe overrides for one renderer (see `Recipe.overrides`)."""
        key = (mat.object_reader.assets_file.name, mat.object_reader.path_id, ov["key"] if ov else None)
        if key in self.materials:
            return self.materials[key]
        kws = getattr(mat, "m_ValidKeywords", None) or getattr(mat, "m_ShaderKeywords", None)
        if isinstance(kws, str):
            kws = kws.split()
        info = {"name": mat.m_Name, "shader": shader_name(self.con, mat), "textures": {}, "floats": {},
                "colors": {}, "keywords": list(kws or []),
                # -1 = the shader's own queue; >= 2501 selects the transparent passes
                "queue": int(getattr(mat, "m_CustomRenderQueue", -1))}
        tex_index, tex_obj = {}, {}
        for key_, envt in mat.m_SavedProperties.m_TexEnvs:
            t = _pptr_target(envt.m_Texture)
            if t is None or type(t).__name__ != "Texture2D":
                continue
            tex_obj[key_] = t
            tex_index[key_], info["textures"][key_] = self._tex_info(
                t, (envt.m_Scale.x, envt.m_Scale.y), (envt.m_Offset.x, envt.m_Offset.y))
        info["floats"] = {k: v for k, v in mat.m_SavedProperties.m_Floats}
        info["colors"] = {k: [c.r, c.g, c.b, c.a] for k, c in mat.m_SavedProperties.m_Colors}
        name = mat.m_Name
        if ov:
            name = f"{mat.m_Name}@{ov['recipe']}"
            info["name"], info["recipe"] = name, ov["record"]
            info["colors"].update(ov["colors"])
            info["floats"].update(ov["floats"])
            for k, t in ov["textures"].items():
                old = info["textures"].get(k, {})
                tex_obj[k] = t
                tex_index[k], info["textures"][k] = self._tex_info(
                    t, old.get("scale", (1.0, 1.0)), old.get("offset", (0.0, 0.0)))
            for k, on in ov["keywords"].items():
                if on and k not in info["keywords"]:
                    info["keywords"].append(k)
                elif not on and k in info["keywords"]:
                    info["keywords"].remove(k)
        if info["shader"]:
            from .shaderprog import PROP_HDR, colour_flags
            fl = colour_flags(self.con, info["shader"])
            # [HDR] colours are stored linear; the viewer converts only the others
            info["hdr"] = sorted(k for k in info["colors"] if fl.get(k, 0) & PROP_HDR)
        gm = {"name": name, "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 1.0},
              "extras": {"shader": info["shader"]}}
        if (info.get("shader") or "").endswith("/CharacterShadowProxy"):
            # the shader's only pass is ShadowCaster: never drawn, casts the shadow
            gm["extras"]["shadowCasterOnly"] = True
        if float((info.get("floats") or {}).get("_Cull", 2.0)) == 0.0:
            gm["doubleSided"] = True  # Unity CullMode.Off
        for k in BASE_COLOR_KEYS:
            if tex_index.get(k) is not None:
                gm["pbrMetallicRoughness"]["baseColorTexture"] = {"index": tex_index[k]}
                break
        if self.bake_albedo:
            # The raw base map is not the colour for Lens toon shaders (dye
            # masks, hair data maps); bake the shader's unlit albedo instead.
            from . import albedo
            imgs, srgb = {}, {}
            for k, t in tex_obj.items():
                ik = (t.object_reader.assets_file.name, t.object_reader.path_id)
                if self.images.get(ik):
                    imgs[k], srgb[k] = self.images[ik]
            baked = albedo.bake(info, imgs, srgb)
            if baked is not None:
                img, how = baked
                ti = self._add_image(img, _safe(f"{name}_albedo"))
                gm["pbrMetallicRoughness"]["baseColorTexture"] = {"index": ti}
                info["albedo"] = dict(how, file=self.g.doc["images"][self.g.doc["textures"][ti]["source"]]["uri"])
        self.g.doc["materials"].append(gm)
        self.material_info.append(info)
        self.materials[key] = len(self.g.doc["materials"]) - 1
        return self.materials[key]

    # meshes ----------------------------------------------------------------
    def add_mesh(self, part_label, md, mesh, mats, ov=None, overlay=None):
        """`overlay` = (material, overrides): an extra material drawn over the
        last sub-mesh, as Unity does for materials past the sub-mesh count."""
        from UnityPy.helpers.MeshHelper import MeshHandler
        h = MeshHandler(mesh)
        h.process()
        n = h.m_VertexCount
        g = self.g
        attrs = {}
        pos = np.asarray(h.m_Vertices, dtype=np.float32)[:, :3] * [-1, 1, 1]
        attrs["POSITION"] = g.accessor(pos.astype(np.float32), "VEC3", F32, 34962, minmax=True)
        if h.m_Normals and len(h.m_Normals) == n:
            nr = np.asarray(h.m_Normals, dtype=np.float32)[:, :3] * [-1, 1, 1]
            ln = np.linalg.norm(nr, axis=1, keepdims=True)
            nr = np.where(ln > 1e-8, nr / np.maximum(ln, 1e-8), [0, 1, 0])
            attrs["NORMAL"] = g.accessor(nr.astype(np.float32), "VEC3", F32, 34962)
        if h.m_Tangents and len(h.m_Tangents) == n:
            tg = np.asarray(h.m_Tangents, dtype=np.float32)[:, :4] * [-1, 1, 1, -1]
            ln = np.linalg.norm(tg[:, :3], axis=1, keepdims=True)
            tg[:, :3] = np.where(ln > 1e-8, tg[:, :3] / np.maximum(ln, 1e-8), [1, 0, 0])
            tg[:, 3] = np.where(tg[:, 3] < 0, -1.0, 1.0)
            attrs["TANGENT"] = g.accessor(tg.astype(np.float32), "VEC4", F32, 34962)
        for i in range(8):
            uv = getattr(h, f"m_UV{i}", None)
            if uv and len(uv) == n:
                a = np.asarray(uv, dtype=np.float32)[:, :2].copy()
                a[:, 1] = 1.0 - a[:, 1]
                attrs[f"TEXCOORD_{i}"] = g.accessor(a, "VEC2", F32, 34962)
        if h.m_Colors and len(h.m_Colors) == n:
            c = np.asarray(h.m_Colors, dtype=np.float32)[:, :4]
            if c.max() > 1.0:
                c = c / 255.0
            attrs["COLOR_0"] = g.accessor(np.clip(c, 0, 1).astype(np.float32), "VEC4", F32, 34962)

        skin = None
        bindposes = list(mesh.m_BindPose or [])
        use = md.get("useBoneHashes") or []
        bone_w = h.m_BoneWeights
        if bindposes and h.m_BoneIndices is not None and len(h.m_BoneIndices) and (bone_w is None or not len(bone_w)):
            # Rigid parts (eyes, eyebrows) carry only a 1-wide BlendIndices
            # channel and no BlendWeight channel: Unity skins each vertex to
            # that one bone with weight 1.  Treating them as unskinned leaves
            # the eyes behind when the head animates.
            k = max(1, len(h.m_BoneIndices) // max(n, 1))
            bone_w = np.zeros((n, k), np.float32)
            bone_w[:, 0] = 1.0
        if bindposes and bone_w is not None and len(bone_w) and h.m_BoneIndices is not None and len(h.m_BoneIndices):
            joints = []
            ibm = []
            for i, bp in enumerate(bindposes):
                bu = unity_matrix(bp)
                bh = use[i] if i < len(use) else None
                joints.append(self.bone_for(bh, bu, md["meshName"]) if bh is not None else
                              self.bone_for(-(i + 1) - 1000 * len(g.doc["meshes"]), bu, md["meshName"]))
                ibm.append((MIRROR @ bu @ MIRROR).T.reshape(-1))
            # Meshes may carry fewer than 4 influences per vertex (bodytrans
            # shells use 2); pad to the VEC4 that glTF JOINTS_0/WEIGHTS_0 need.
            w = np.asarray(bone_w, dtype=np.float32).reshape(n, -1)[:, :4]
            j = np.asarray(h.m_BoneIndices, dtype=np.int64).reshape(n, -1)[:, :4]
            if w.shape[1] < 4:
                w = np.pad(w, ((0, 0), (0, 4 - w.shape[1])))
                j = np.pad(j, ((0, 0), (0, 4 - j.shape[1])))
            j = np.where(w > 0, j, 0)
            j = np.clip(j, 0, len(joints) - 1)
            s = w.sum(axis=1, keepdims=True)
            zero = s[:, 0] <= 1e-8
            w = np.where(s > 1e-8, w / np.maximum(s, 1e-8), 0)
            w[zero, 0] = 1.0
            attrs["JOINTS_0"] = g.accessor(j.astype(np.uint16), "VEC4", U16, 34962)
            attrs["WEIGHTS_0"] = g.accessor(w.astype(np.float32), "VEC4", F32, 34962)
            g.doc["skins"].append({"name": f"{part_label}/{md['meshName']}", "joints": joints,
                                   "inverseBindMatrices": g.accessor(np.asarray(ibm, dtype=np.float32), "MAT4", F32)})
            skin = len(g.doc["skins"]) - 1

        prims = []
        for si, tris in enumerate(h.get_triangles()):
            if not tris:
                continue
            idx = np.asarray(tris, dtype=np.uint32)[:, [0, 2, 1]].reshape(-1)
            prim = {"attributes": attrs, "indices": g.accessor(idx, "SCALAR", U32, 34963)}
            if mats:
                prim["material"] = self.material(mats[min(si, len(mats) - 1)], ov)
            prims.append(prim)
        if overlay and prims:
            om = self.material(overlay[0], overlay[1])
            self.g.doc["materials"][om].setdefault("extras", {})["overlay"] = True
            self.material_info[om]["overlay"] = True
            prims.append({"attributes": attrs, "indices": prims[-1]["indices"], "material": om})
        g.doc["meshes"].append({"name": f"{part_label}/{md['meshName']}", "primitives": prims})
        node = {"name": f"{part_label}/{md['meshName']}", "mesh": len(g.doc["meshes"]) - 1}
        if skin is not None:
            node["skin"] = skin
        g.doc["nodes"][self.root]["children"].append(g.node(**node))
        return {"mesh": md["meshName"], "vertices": n, "triangles": sum(len(t) for t in h.get_triangles()),
                "bindposes": len(bindposes), "skinned": skin is not None}


RECIPE_KINDS = ("customMaterials", "customColors", "customFloats", "customKeywords",
                "customTextures", "customEnums")


def _wrap(t) -> list[int]:
    ts = getattr(t, "m_TextureSettings", None)
    u = getattr(ts, "m_WrapU", None)
    if u is None:  # pre-5.x single wrap mode
        u = getattr(ts, "m_WrapMode", 0) or 0
        return [int(u), int(u)]
    return [int(u), int(getattr(ts, "m_WrapV", u) or 0)]


# MeshRecipe group `colorType`s that are alternative looks, not part of the
# default skin.  17 occurs only on kibo (ast_81_*, 144 groups) and always names
# a `*_starcolor` Effect/Crystal material.  That material alpha-clips on its
# `_MaskTex` R channel (`_AlphaClipOn` 1, `_Cutoff` 0.5, `_MaskUseR` 1 only)
# and the `*_xm` masks cover only small patches, so it cannot replace the body
# (the kibo would vanish outside the patches): it is drawn as an extra material
# over the dyed toon body (Unity draws materials beyond the sub-mesh count on
# the last sub-mesh again), and the star colour shows on the masked parts.  The
# TDPetColorTable (pet_color_shell: starcolorId, colorRgb1/2, colorHsv,
# FlowHsv, tintColor, tintRange, rimPower) carries the per-pet star-colour
# parameters, and the game's own icons show the default (dyed toon) look.
VARIANT_COLOR_TYPES = {"starcolor": 17}


class Recipe:
    """One MeshRecipe MonoBehaviour; hands out per-renderer overrides."""

    def __init__(self, obj, variants=()):
        self.obj = obj
        self.tt = obj.read_typetree()
        self.name = self.tt.get("m_Name") or f"recipe_{obj.path_id}"
        self.items = []                      # (group index, kind, item, renderer names, overlay)
        self.skipped = []                    # groups of a variant colorType not asked for
        want = {VARIANT_COLOR_TYPES[v] for v in variants}
        for gi, grp in enumerate(self.tt.get("data") or []):
            ct = grp.get("colorType")
            overlay = ct in VARIANT_COLOR_TYPES.values()
            if overlay and ct not in want:
                self.skipped.append({"group": gi, "colorType": ct, "renderers": grp.get("rendererNames")})
                continue
            for kind in RECIPE_KINDS:
                for it in grp.get(kind) or []:
                    self.items.append((gi, kind, it, list(it.get("rendererNames") or grp.get("rendererNames") or []),
                                       overlay))
        self.used = set()
        self.null_textures = 0

    def match(self, part_type, mesh_name, overlay=False):
        """Indices of the items that reach renderer `mesh_name` of a Part of `part_type`.

        `partType` must share a bit with the Part's.  `rendererNames` (item's,
        else group's) narrows that to named renderers; an empty list on both
        is no narrowing: every renderer of a matching Part (all of
        ast_13_700097 / _700098 are written this way).
        """
        return [n for n, (_, _, it, rn, ovl) in enumerate(self.items)
                if ovl == overlay and (not rn or mesh_name in rn)
                and int(it.get("partType") or 0) & int(part_type or 0)]

    def overrides(self, part_type, mesh_name, overlay=False):
        """Overrides for renderer `mesh_name` of a Part of `part_type`, or None.

        `overlay` selects the items of the variant groups that were asked for
        (their material is drawn over the base one, see VARIANT_COLOR_TYPES)."""
        ov = {"recipe": self.name, "colors": {}, "floats": {}, "textures": {}, "keywords": {},
              "enums": {}, "material": None, "record": []}
        for n in self.match(part_type, mesh_name, overlay):
            gi, kind, it, rn, _ = self.items[n]
            k, v = it.get("key"), it.get("value")
            rec = {"group": gi, "kind": kind, "key": k, "isBlock": it.get("isBlock")}
            if kind == "customColors":
                ov["colors"][k] = [v["r"], v["g"], v["b"], v["a"]]
                rec["value"] = ov["colors"][k]
            elif kind == "customFloats":
                ov["floats"][k] = float(v)
                rec["value"] = v
            elif kind == "customKeywords":
                ov["keywords"][k] = str(v) not in ("0", "", "False", "false")
                rec["value"] = v
            elif kind == "customEnums":
                ov["enums"][k] = it.get("selectValue")
                rec["value"] = {"select": it.get("selectValue"), "names": it.get("enumNames"), "ints": it.get("enumInts")}
            elif kind in ("customTextures", "customMaterials"):
                t = _pptr_target(_pptr_obj(self.obj, v)) if isinstance(v, dict) else None
                rec["value"] = _name(t) if t is not None else None
                if t is None:
                    if kind == "customTextures":
                        self.null_textures += 1
                        rec["note"] = "null texture: material keeps its own"
                    else:
                        rec["note"] = "material reference did not resolve"
                elif kind == "customTextures":
                    if type(t).__name__ == "Texture2D":
                        ov["textures"][k] = t
                    else:
                        rec["note"] = f"{type(t).__name__} value not exported"
                else:
                    ov["material"] = t
            self.used.add(n)
            ov["record"].append(rec)
        if not ov["record"]:
            return None
        ov["key"] = json.dumps(ov["record"], sort_keys=True, default=str)
        return ov

    def unmatched(self):
        return [{"group": gi, "kind": kind, "key": it.get("key"), "partType": it.get("partType"), "renderers": rn}
                for n, (gi, kind, it, rn, _) in enumerate(self.items) if n not in self.used]


def recipe_archive(con, prefab_obj, ref):
    """(archive id, path_id) of the PPtr `ref` (typetree dict) held by `prefab_obj`."""
    fid, pid = ref.get("m_FileID", 0), ref.get("m_PathID", 0)
    if not pid:
        return None
    sf = prefab_obj.assets_file
    cab = sf.name if fid == 0 else sf.externals[fid - 1].path
    cab = cab.replace("\\", "/").split("/")[-1].lower()
    row = con.execute("SELECT b.archive_id FROM container_best b JOIN cabs c ON c.archive_id = b.archive_id "
                      "WHERE c.cab = ? AND b.path_id = ?", (cab, pid)).fetchone()
    if row is None:
        # not a container root: a recipe embedded in the prefab's own file
        # (pre_1_04_700323) - take the object row of the winning bundle
        row = con.execute("SELECT o.archive_id FROM objects o JOIN bundle_best b ON b.id = o.archive_id "
                          "WHERE lower(o.cab) = ? AND o.path_id = ?", (cab, pid)).fetchone()
    return (row[0], pid) if row else None


def build(con, part_names, out: Path, name: str, qualities, keep_shadowproxy=False, recipe=None,
          bake_albedo=True, variants=()):
    """`recipe` = (archive id, path_id) of a MeshRecipe to apply, or None;
    `variants` = names from VARIANT_COLOR_TYPES whose recipe groups to apply too."""
    resolved, missing = [], []
    for pn in part_names:
        if not keep_shadowproxy and "_shadowproxy_" in pn:
            continue
        r = resolve_part(con, pn, qualities)
        if r:
            r = _covering_quality(con, pn, qualities, PREFAB_RENDERERS.get((name, pn)), r)
        (resolved if r else missing).append(r or pn)
    if not resolved:
        raise SystemExit(f"no part resolved; missing: {missing}")

    def kind(path):
        m = re.search(r"_([a-z]+)_\d+", path.rsplit("/", 1)[1])
        return PART_ORDER.index(m.group(1)) if m and m.group(1) in PART_ORDER else len(PART_ORDER)
    resolved.sort(key=lambda r: kind(r[0]))

    env = load_env(con, {r[1] for r in resolved} | ({recipe[0]} if recipe else set()), SKIP_BUNDLES)
    by_key = {(o.assets_file.name.lower(), o.path_id): o for o in env.objects}
    rcp = None
    if recipe:
        robj = next((o for o in env.objects if o.path_id == recipe[1] and o.type.name == "MonoBehaviour"), None)
        rcp = Recipe(robj, variants) if robj is not None else None
    cabs_of = {}
    for aid, cab in con.execute(f"SELECT archive_id, cab FROM cabs WHERE archive_id IN "
                                f"({','.join(str(r[1]) for r in resolved)})"):
        cabs_of.setdefault(aid, []).append(cab)

    out.mkdir(parents=True, exist_ok=True)
    b = Builder(con, out, name)
    b.bake_albedo = bake_albedo
    parts = []
    for path, aid, pid, q in resolved:
        obj = next((by_key[(c, pid)] for c in cabs_of.get(aid, []) if (c, pid) in by_key), None)
        if obj is None:
            missing.append(path)
            continue
        tt = obj.read_typetree()
        parts.append((path, q, obj, tt))
        for md in tt["meshDatas"]:
            b.add_bones(md.get("bones") or [])
    b.build_skeleton()
    for path, q, obj, tt in parts:
        label = tt["partName"]
        meshes = []
        for md in tt["meshDatas"]:
            mesh = _pptr_target(_pptr_obj(obj, md["mesh"]))
            if mesh is None:
                # The client ships some Parts with null mesh references in every
                # quality (e.g. 1_03_cloth_002, 1_03_head_000): nothing to load.
                b.report.setdefault("empty_meshes", []).append(f"{tt['partName']}/{md['meshName']}")
                continue
            mats = [m for m in (_pptr_target(_pptr_obj(obj, p)) for p in (md.get("materials") or [md.get("material")]) if p)
                    if m is not None]
            ov = rcp.overrides(tt["partType"], md["meshName"]) if rcp else None
            if ov and ov["material"] is not None:
                mats = [ov["material"]] + mats[1:]
            oov = rcp.overrides(tt["partType"], md["meshName"], overlay=True) if rcp else None
            overlay = (oov["material"], oov) if oov and oov["material"] is not None else None
            meshes.append(b.add_mesh(label, md, mesh, mats, ov, overlay))
            if ov:
                meshes[-1]["recipe_items"] = len(ov["record"])
            if overlay:
                meshes[-1]["overlay_material"] = _name(overlay[0])
        b.report["parts"].append({"container": path, "quality": q, "partType": tt["partType"],
                                  "partName": tt["partName"], "lodLv": tt.get("lodLv"), "meshes": meshes})
    if rcp:
        b.report["recipe"] = {"name": rcp.name, "items": len(rcp.items), "applied": len(rcp.used),
                              "null_textures": rcp.null_textures, "unmatched": rcp.unmatched(),
                              "variants": list(variants), "skipped_variant_groups": rcp.skipped}
    elif recipe:
        b.report["recipe"] = {"error": f"recipe object {recipe} not found"}
    b.report["missing"] = missing
    b.report["loaded_archives"] = sorted(env.loaded.values())
    gltf_path = out / f"{_safe(name)}.gltf"
    b.g.write(gltf_path)
    (out / "materials.json").write_text(json.dumps(b.material_info, indent=1, default=str), encoding="utf-8")
    (out / "character_report.json").write_text(json.dumps(b.report, indent=1), encoding="utf-8")
    # bone physics (MagicaCloth) for the WebUI solver; only hero Parts have it
    if out.parent.name == "characters":
        from . import physics
        stale = out / "physics.json"
        try:
            if physics.build_physics(physics.sqlite3.connect(physics.DB), _safe(name)) is None and stale.exists():
                stale.unlink()
        except Exception as e:  # the glTF is complete without physics; say why it is missing
            b.report["physics_error"] = f"{type(e).__name__}: {e}"
            (out / "character_report.json").write_text(json.dumps(b.report, indent=1), encoding="utf-8")
    return gltf_path, b.report


def _pptr_obj(owner, ref):
    """Turn a typetree PPtr dict into a UnityPy PPtr bound to `owner`'s file."""
    from UnityPy.classes import PPtr
    if not ref or (ref.get("m_FileID", 0) == 0 and ref.get("m_PathID", 0) == 0):
        return None
    p = PPtr(m_FileID=ref["m_FileID"], m_PathID=ref["m_PathID"])
    p.assetsfile = owner.assets_file
    return p


def prefab_avatar_parts(con, prefab: str, with_recipe=False):
    """partNames authored in a character prefab's BiologyAvatar `avatarPartMap`.

    Covers every `Character/Prefab/pre_*.prefab` (NPCs, creatures, race 3
    bodies); their SkinnedMeshRenderers are mesh-less and the map is what the
    runtime loads.  Returns None when no such prefab exists (player outfits
    are `pre_*.json` part lists instead).  With `with_recipe` returns
    `(names, recipe)` where recipe is the BiologyAvatar `matParamAsset`
    MeshRecipe as (archive id, path_id) or None.
    """
    from .creatures import read_prefab
    row = con.execute("SELECT archive_id FROM container_best WHERE path = ?",
                      (f"Assets/ResourcesAssets/Character/Prefab/{prefab}.prefab",)).fetchone()
    if not row:
        return (None, None) if with_recipe else None
    env = load_env(con, {row[0]})
    entries, rends = read_prefab(env)[:2]
    names = []
    for e in entries:
        if e["partName"] not in names:
            names.append(e["partName"])
        want = PREFAB_RENDERERS.setdefault((prefab, e["partName"]), set())
        for r in e.get("renderers") or []:
            nm = rends.get(r["renderer"]["m_PathID"], (None,))[0]
            if nm:
                want.add(nm)
    if not with_recipe:
        return names or None
    recipe = None
    for o in env.objects:
        if o.type.name != "MonoBehaviour":
            continue
        try:
            d = o.read_typetree().get("data")
        except Exception:  # noqa: BLE001 - scripts without typetree
            continue
        ref = d.get("material", {}).get("matParamAsset") if isinstance(d, dict) else None
        if isinstance(ref, dict) and ref.get("m_PathID"):
            recipe = recipe_archive(con, o, ref)
            break
    return (names or None), recipe


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prefab", nargs="?", help="Character/Prefab JSON name, e.g. pre_1_06_199001; "
                    "a .prefab name (pre_2_81_500096, pre_1_13_700052) uses its BiologyAvatar avatarPartMap")
    ap.add_argument("--parts", nargs="*", default=[], help="extra/explicit partNames, e.g. 1_05_hair_039")
    ap.add_argument("--quality", default="extra", choices=[q for q in QUALITIES if q],
                    help="preferred part quality; falls back through the remaining ones")
    ap.add_argument("--shadowproxy", action="store_true", help="also include shadow proxy parts")
    ap.add_argument("--no-recipe", action="store_true", help="skip the prefab's MeshRecipe overrides")
    ap.add_argument("--raw-base", action="store_true", help="use the raw base map as glTF base colour "
                    "instead of the baked shader albedo (azurlab.albedo)")
    ap.add_argument("--variant", action="append", default=[], choices=sorted(VARIANT_COLOR_TYPES),
                    help="also apply the recipe's alternative-look groups (starcolor = colorType 17, "
                    "the kibo star-colour material); the build goes to <prefab>__<variant>")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    con = connect(a.db)
    names = []
    name = a.prefab or (a.parts[0] if a.parts else None)
    if not name:
        ap.error("give a prefab name or --parts")
    declared, recipe = prefab_avatar_parts(con, a.prefab, with_recipe=True) if a.prefab else (None, None)
    if a.no_recipe:
        recipe = None
    if declared is not None:
        names += declared
    elif a.prefab:
        _, parts = resolve_prefab_parts(con, lambda ids: load_env(con, ids), a.prefab)
        names += [p["partName"] for p in parts]
    names += a.parts
    qualities = [a.quality] + [q for q in QUALITIES if q != a.quality]
    out = a.out or (EXPORT_DIR / "characters" / _safe("__".join([name, *a.variant])))
    path, rep = build(con, names, out, name, qualities, a.shadowproxy, recipe, not a.raw_base, a.variant)
    for p in rep["parts"]:
        print(f"  {p['partName']:28s} {p['quality']:12s} " +
              ", ".join(f"{m['mesh']} {m['vertices']}v/{m['triangles']}t" for m in p["meshes"]))
    if rep["missing"]:
        print("  missing:", rep["missing"])
    if "recipe" in rep:
        r = rep["recipe"]
        print(f"  recipe {r.get('name', r.get('error'))}: {r.get('applied', 0)}/{r.get('items', 0)} items applied, "
              f"{len(r.get('unmatched', []))} unmatched, {r.get('null_textures', 0)} null textures"
              + (f", {len(r['skipped_variant_groups'])} variant groups skipped" if r.get("skipped_variant_groups") else ""))
    print(f"  orphan bones (parent in no loaded part): {len(rep['orphan_bones'])}; "
          f"synthesized from bind pose: {len(rep['synthesized_bones'])}")
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
