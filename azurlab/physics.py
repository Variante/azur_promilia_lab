"""Secondary-motion physics (hair, cloth, tails) from the game's MagicaCloth data.

    python -m azurlab.physics [--prefab PREFAB ...] [--raw PART]

Hero Parts carry their bone physics as ScriptableObject twins of MagicaCloth
components, one asset per Part name:

* `Assets/ResourcesAssets/Character/MagicaCloth2/ast_<part>.asset`
  (`MagicaCloth2Asset`): `magicaCloth2ComponentDatas[]` ->
  `MagicaCloth2ComponentAsset` {nodeName, clothType (0 MeshCloth, 1 BoneCloth,
  2 BoneSpring), useTranHashList / useTranPos/Qua/ScaleList (the bones the
  component drives, with their authored local pose), rootTranHashList,
  colliderHashList, clothSerializeData (the MagicaCloth2 inspector block:
  gravity, damping, radius, inertia, distance / angle restoration / angle
  limit / motion / collider constraints, each a `{value, useCurve, curve}`
  over normalised depth)}; `magicaCapsule/SphereColliderDatas[]` ->
  collider assets {nodeName, parentNameHash, pos/qua, center, direction,
  length, start/endRadius, symmetryMode, symmetryTargetHash}.
* `Assets/ResourcesAssets/Character/MagicaCloth/ast_<part>.asset`
  (`MagicaClothAsset`, MagicaCloth 1): `magicaBoneClothDatas[]` /
  `magicaBoneSpringDatas[]` -> `BoneClothComponentAsset` {useTranHashList,
  rootTranHashList, colliderHashList, clothParams (v1 BezierParam fields
  start/end/curve over depth), clothData -> `ClothData` {useVertexList,
  selectionData (0 invalid, 1 move, 2 fixed), parentList, vertexDepthList,
  ...}}.

Every hash is the signed CRC-32 of a Transform name (bones as named in the
built glTF, colliders as `MagicaCapsuleCollider(<bone>)` /
`MagicaSphereCollider(<bone>)`), so a chain binds to the build's skeleton
by name and a collider authored in one Part's asset serves every chain of
the build that lists its hash.  45 Parts ship both a v1 and a v2 asset; the
v2 asset is used then (newer component set, the one `Assets/Program/Avatar/
MagicaCloth2` registers), which is an assumption - no client code was read
to confirm the runtime selection.

Output `exports/characters/<prefab>/physics.json`: chains (particles in
root-to-tip order with parent index, fixed flag, normalised depth and
per-particle parameters already evaluated along the depth curves) plus
colliders, for the WebUI's position-based solver.  MeshCloth (proxy-mesh)
components are reported but not simulated.

Colliders are stored in their bone's glTF frame with the capsule axis the
shape runs along, start -> end: every capsule runs toward -axis (all 84
open capsules then follow their limb's child bone, and centred Head capsules
put the larger radius at the cranium; structuralOnly).  `gravityFalloff`
is exported for the viewer (MagicaCloth2: gravity fades while the team's
initial gravity direction still points along gravity), as are the local
inertia speed limits (`localMoveLimit` m/s, `localRotLimit` deg/s, from
`localMovementSpeedLimit` / `localRotationSpeedLimit` when `use` is set).
Symmetric twins are reflected through the build's x = 0 plane at the glTF
bind pose (`mirror_collider`), not copied - the left/right local frames are
not mirror images.  Not proven: the runtime's solver step rate (no
MagicaSettings asset ships); the viewer uses MagicaCloth2's 90 Hz default
(conditional).  `animationPoseRatio` (v2; 1.0 for v1) is exported for the
viewer's restoration target blend.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import zlib
from pathlib import Path

import numpy as np

from .export import load_env

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "index.sqlite"
EXPORTS = ROOT / "exports" / "characters"
REPORTS = ROOT / "reports"

V2_DIR = "Assets/ResourcesAssets/Character/MagicaCloth2/"
V1_DIR = "Assets/ResourcesAssets/Character/MagicaCloth/"


def name_hash(name: str) -> int:
    """Signed CRC-32 of a Transform name (the hash every Magica list uses)."""
    v = zlib.crc32(name.encode("utf-8"))
    return v - (1 << 32) if v >= 1 << 31 else v


# ---------------------------------------------------------------- reading


def _resolve_tree(env, obj, seen):
    """Typetree of `obj` with every MonoBehaviour PPtr replaced by its typetree."""
    key = (obj.assets_file.name, obj.path_id)
    if key in seen:
        return seen[key]
    d = obj.read_typetree()
    mb = obj.read()
    sc = mb.m_Script.read() if mb.m_Script else None
    d["_class"] = getattr(sc, "m_ClassName", None)
    seen[key] = d

    def deref(v, src):
        fid, pid = v["m_FileID"], v["m_PathID"]
        if not pid:
            return None
        f = src.assets_file
        tgt = f if fid == 0 else env.find_file(f.externals[fid - 1].path.split("/")[-1])
        o = tgt.objects.get(pid) if tgt is not None else None
        if o is None or o.type.name != "MonoBehaviour":
            return None
        return _resolve_tree(env, o, seen)

    def walk(v):
        if isinstance(v, dict):
            for k, x in list(v.items()):
                if isinstance(x, dict) and set(x) == {"m_FileID", "m_PathID"}:
                    r = deref(x, obj)
                    if r is not None:
                        v[k] = r
                else:
                    walk(x)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                if isinstance(x, dict) and set(x) == {"m_FileID", "m_PathID"}:
                    r = deref(x, obj)
                    if r is not None:
                        v[i] = r
                else:
                    walk(x)

    walk(d)
    return d


def part_asset(con, part: str):
    """(version, archive_id, path_id) of the Part's Magica asset, v2 preferred."""
    for ver, base in ((2, V2_DIR), (1, V1_DIR)):
        row = con.execute("SELECT archive_id, path_id FROM containers WHERE path = ? LIMIT 1",
                          (f"{base}ast_{part}.asset",)).fetchone()
        if row:
            return ver, row[0], row[1]
    return None


def read_part(con, part: str):
    """(version, resolved asset tree) for one Part, or None."""
    hit = part_asset(con, part)
    if hit is None:
        return None
    ver, aid, pid = hit
    env = load_env(con, [aid])
    for o in env.objects:
        if o.path_id == pid and o.type.name == "MonoBehaviour":
            return ver, _resolve_tree(env, o, {})
    return None


# ---------------------------------------------------------------- curves


def _hermite(keys, t):
    """Unity AnimationCurve.Evaluate for non-weighted keys (clamped ends)."""
    if not keys:
        return 1.0
    if t <= keys[0]["time"]:
        return keys[0]["value"]
    if t >= keys[-1]["time"]:
        return keys[-1]["value"]
    for a, b in zip(keys, keys[1:]):
        if a["time"] <= t <= b["time"]:
            dt = b["time"] - a["time"]
            if dt <= 0:
                return b["value"]
            s = (t - a["time"]) / dt
            m0, m1 = a["outSlope"] * dt, b["inSlope"] * dt
            if not (math.isfinite(m0) and math.isfinite(m1)):   # constant (stepped) key
                return a["value"]
            s2, s3 = s * s, s * s * s
            return ((2 * s3 - 3 * s2 + 1) * a["value"] + (s3 - 2 * s2 + s) * m0
                    + (-2 * s3 + 3 * s2) * b["value"] + (s3 - s2) * m1)
    return keys[-1]["value"]


def curve2(c, depth: float) -> float:
    """MagicaCloth2 CurveSerializeData {value, useCurve, curve} at `depth`."""
    if not isinstance(c, dict):
        return float(c)
    v = float(c.get("value", 0.0))
    if c.get("useCurve"):
        v *= _hermite((c.get("curve") or {}).get("m_Curve") or [], depth)
    return v


def bezier1(p, depth: float) -> float:
    """MagicaCloth1 BezierParam {start, end, useEnd, curve, useCurve} at `depth`.

    v1 bends the start->end ramp with one control point; the quadratic Bezier
    through (0,0)-(c)-(1,1) with c = (0.5 - k/2, 0.5 + k/2) for curveValue k
    reproduces its shape (k > 0 rises early, k < 0 late)."""
    if not isinstance(p, dict):
        return float(p)
    a = float(p.get("startValue", 0.0))
    if not p.get("useEndValue"):
        return a
    b = float(p.get("endValue", a))
    t = depth
    if p.get("useCurveValue"):
        k = max(-1.0, min(1.0, float(p.get("curveValue", 0.0))))
        cx, cy = 0.5 - k / 2, 0.5 + k / 2
        # solve x(u) = 2u(1-u)cx + u^2 = t for u, then y(u)
        A = 1 - 2 * cx
        if abs(A) < 1e-6:
            u = t / (2 * cx) if cx else t
        else:
            u = (-2 * cx + math.sqrt(max(0.0, 4 * cx * cx + 4 * A * t))) / (2 * A)
        t = 2 * u * (1 - u) * cy + u * u
    return a + (b - a) * t


# ---------------------------------------------------------------- chains


def _chain_topology(use_names, fixed_names, parent_of):
    """Order particles root-to-tip; parent index within the chain or -1."""
    order, idx = [], {}
    pending = list(use_names)
    while pending:
        progressed = False
        for n in list(pending):
            p = parent_of.get(n)
            if p in idx or p not in use_names:
                idx[n] = len(order)
                order.append(n)
                pending.remove(n)
                progressed = True
        if not progressed:
            break
    parents = [idx.get(parent_of.get(n), -1) for n in order]
    # normalised depth: hops from the nearest fixed ancestor / longest chain
    hops = []
    for i, n in enumerate(order):
        h, j = 0, i
        while parents[j] >= 0 and order[j] not in fixed_names:
            j = parents[j]
            h += 1
        hops.append(h)
    return order, parents, hops


def _norm_depth(order, parents, hops):
    """Depth in [0, 1] per particle (hops over the deepest hop of its root)."""
    root_of, deepest = [], {}
    for i in range(len(order)):
        j = i
        while parents[j] >= 0:
            j = parents[j]
        root_of.append(j)
        deepest[j] = max(deepest.get(j, 0), hops[i])
    return [hops[i] / deepest[root_of[i]] if deepest[root_of[i]] else 0.0 for i in range(len(order))]


def chain_v2(comp, names, parent_of):
    """One MagicaCloth2ComponentAsset -> chain dict (BoneCloth/BoneSpring)."""
    cs = comp.get("clothSerializeData") or {}
    # MagicaCloth2 ClothType: MeshCloth = 0, BoneCloth = 1, BoneSpring = 10
    kind = {0: "MeshCloth", 1: "BoneCloth", 10: "BoneSpring"}.get(comp.get("clothType"), str(comp.get("clothType")))
    use = [names.get(h) for h in comp.get("useTranHashList") or []]
    roots = {names.get(h) for h in comp.get("rootTranHashList") or []}
    out = {"component": comp.get("nodeName"), "source": "MagicaCloth2", "kind": kind,
           "unresolved": sum(1 for n in use if n is None)}
    if kind == "MeshCloth" or not use:
        return out
    use = [n for n in use if n]
    useset = set(use)
    order, parents, hops = _chain_topology(useset, roots, parent_of)
    # BoneCloth: the root bones are fixed, every bone below them moves.
    # BoneSpring: the root bones themselves are the springs - they move and
    # are pulled back toward the animated position (springConstraint)
    if kind == "BoneSpring":
        fixed = [False] * len(order)
    else:
        fixed = [n in roots or parents[i] < 0 for i, n in enumerate(order)]
    sp = cs.get("springConstraint") or {}
    depth = _norm_depth(order, parents, hops)
    ar = cs.get("angleRestorationConstraint") or {}
    al = cs.get("angleLimitConstraint") or {}
    inert = cs.get("inertiaConstraint") or {}
    coll = cs.get("colliderCollisionConstraint") or {}
    dist = cs.get("distanceConstraint") or {}
    motion = cs.get("motionConstraint") or {}
    gdir = cs.get("gravityDirection") or {"x": 0, "y": -1, "z": 0}
    out.update({
        "bones": order, "parents": parents, "fixed": fixed, "depth": [round(d, 4) for d in depth],
        "radius": [round(curve2(cs.get("radius"), d), 5) for d in depth],
        "damping": [round(curve2(cs.get("damping"), d), 5) for d in depth],
        "distanceStiffness": [round(curve2(dist.get("stiffness"), d), 5) for d in depth],
        "restoreStiffness": [round(curve2(ar.get("stiffness"), d), 5) if ar.get("useAngleRestoration") else 0.0 for d in depth],
        "angleLimit": [round(curve2(al.get("limitAngle"), d), 3) if al.get("useAngleLimit") else None for d in depth],
        "maxDistance": [round(curve2(motion.get("maxDistance"), d), 5) if motion.get("useMaxDistance") else None for d in depth],
        "gravity": float(cs.get("gravity", 0.0)),
        "gravityDir": _gl_pos([gdir["x"], gdir["y"], gdir["z"]]),
        "gravityFalloff": float(cs.get("gravityFalloff", 0.0)),
        "blendWeight": float(cs.get("blendWeight", 1.0)),
        "animationPoseRatio": float(cs.get("animationPoseRatio", 1.0)),
        "velocityAttenuation": float(ar.get("velocityAttenuation", 0.8)),
        "worldInertia": float(inert.get("worldInertia", 1.0)),
        "localInertia": float(inert.get("localInertia", 1.0)),
        "depthInertia": float(inert.get("depthInertia", 0.0)),
        "particleSpeedLimit": (inert.get("particleSpeedLimit") or {}).get("value") if (inert.get("particleSpeedLimit") or {}).get("use") else None,
        "localMoveLimit": (inert.get("localMovementSpeedLimit") or {}).get("value") if (inert.get("localMovementSpeedLimit") or {}).get("use") else None,
        "localRotLimit": (inert.get("localRotationSpeedLimit") or {}).get("value") if (inert.get("localRotationSpeedLimit") or {}).get("use") else None,
        "collision": int(coll.get("mode", 0)),
        "friction": float(coll.get("friction", 0.0)),
        "colliders": [h for h in comp.get("colliderHashList") or []],
        "spring": kind == "BoneSpring",
        "springPower": float(sp.get("springPower", 0.0)) if sp.get("useSpring") else 0.0,
        "springLimit": float(sp.get("limitDistance", 0.0)),
        "springNormalRatio": float(sp.get("normalLimitRatio", 1.0)),
    })
    if kind == "BoneSpring":
        # MagicaCloth2 BoneSpring forces gravity off and only collides the
        # Transforms registered in colliderCollisionConstraint.collisionBones
        # (Point mode) - magicasoft.jp/en/mc2_bonespring_startguide/
        out["gravity"] = 0.0
        if not coll.get("collisionBones"):
            out["collision"] = 0
    return out


def chain_v1(comp, names, kind="BoneCloth"):
    """One v1 BoneCloth/BoneSpring component asset -> chain dict."""
    cd = comp.get("clothData") or {}
    hashes = comp.get("useTranHashList") or []
    out = {"component": comp.get("nodeName"), "source": "MagicaCloth", "kind": kind,
           "unresolved": sum(1 for h in hashes if h not in names)}
    uv = cd.get("useVertexList") or list(range(len(hashes)))
    sel = cd.get("selectionData") or []
    par = cd.get("parentList") or []
    dep = cd.get("vertexDepthList") or []
    if not uv:
        return out
    # particles are vertices of useVertexList (indices into the transform list)
    keep = [i for i in range(len(uv)) if i < len(sel) and sel[i] in (1, 2) and hashes[uv[i]] in names]
    pos = {i: k for k, i in enumerate(keep)}
    order = [names[hashes[uv[i]]] for i in keep]
    parents = [pos.get(par[i], -1) if i < len(par) else -1 for i in keep]
    # a vertex listed before its parent: reorder root-to-tip
    seq, done = [], set()
    while len(seq) < len(keep):
        moved = False
        for k in range(len(keep)):
            if k not in done and (parents[k] < 0 or parents[k] in done):
                seq.append(k); done.add(k); moved = True
        if not moved:
            seq += [k for k in range(len(keep)) if k not in done]
            break
    remap = {k: n for n, k in enumerate(seq)}
    order = [order[k] for k in seq]
    parents = [remap.get(parents[k], -1) if parents[k] >= 0 else -1 for k in seq]
    fixed = [sel[keep[k]] == 2 for k in seq]
    depth = [float(dep[keep[k]]) if keep[k] < len(dep) else 0.0 for k in seq]
    p = comp.get("clothParams") or {}
    g = bezier1(p.get("gravity"), 0.0) if p.get("useGravity") else 0.0
    gd = p.get("gravityDirection") or {"x": 0, "y": 1, "z": 0}
    out.update({
        "bones": order, "parents": parents, "fixed": fixed, "depth": [round(d, 4) for d in depth],
        "radius": [round(bezier1(p.get("radius"), d), 5) for d in depth],
        # v1 drag is a per-step velocity loss, the v2 `damping` equivalent
        "damping": [round(bezier1(p.get("drag"), d), 5) if p.get("useDrag") else 0.0 for d in depth],
        "distanceStiffness": [round(bezier1(p.get("structDistanceStiffness"), d), 5) for d in depth],
        # v1 restoreRotation is a per-step power (~0.002-0.05); scaled to the
        # v2 stiffness range by the solver's step rate
        "restoreStiffness": [round(min(1.0, bezier1(p.get("restoreRotation"), d) * 10), 5) if p.get("useRestoreRotation") else 0.0 for d in depth],
        "angleLimit": [round(bezier1(p.get("clampRotationAngle"), d), 3) if p.get("useClampRotation") else None for d in depth],
        "maxDistance": [None for _ in depth],
        "clampDistance": [p.get("clampDistanceMinRatio", 0.9), p.get("clampDistanceMaxRatio", 1.05)] if p.get("useClampDistanceRatio") else None,
        # v1 gravityDirection is the axis the signed gravity value scales
        "gravity": abs(g),
        "gravityDir": _gl_pos([gd["x"] * (1 if g >= 0 else -1), gd["y"] * (1 if g >= 0 else -1), gd["z"] * (1 if g >= 0 else -1)]),
        "blendWeight": float(comp.get("userBlendWeight", 1.0)),
        "animationPoseRatio": 1.0,
        "velocityAttenuation": float(p.get("restoreRotationVelocityInfluence", 0.2)),
        "worldInertia": bezier1(p.get("worldMoveInfluence"), 0.0),
        "localInertia": 1.0,
        "depthInertia": 0.0,
        "particleSpeedLimit": bezier1(p.get("maxVelocity"), 0.0) if p.get("useMaxVelocity") else None,
        "collision": 1 if p.get("useCollision") else 0,
        "friction": float(p.get("friction", 0.0)),
        "colliders": [h for h in comp.get("colliderHashList") or []],
        "spring": kind == "BoneSpring",
        # v1 BoneSpring: springPower pulls the particle to its animated
        # position, springRadius bounds the offset
        "springPower": float(p.get("springPower", 0.0)) if p.get("useSpring") else 0.0,
        "springLimit": float(p.get("springRadius", 0.0)),
        "springNormalRatio": 1.0,
    })
    if kind == "BoneSpring":
        out["fixed"] = [False] * len(order)
    return out


def _vec(v, default=(0.0, 0.0, 0.0)):
    if not isinstance(v, dict):
        return list(default)
    return [float(v.get("x", 0)), float(v.get("y", 0)), float(v.get("z", 0))] + ([float(v["w"])] if "w" in v else [])


def _gl_pos(v):
    """Unity bone-local vector -> glTF (mirrored on X, as azurlab.character)."""
    return [-v[0], v[1], v[2]]


def _gl_rot(q):
    return [q[0], -q[1], -q[2], q[3]]


def collider(c, names, kind):
    """Collider asset -> dict in its parent bone's local space (glTF axes)."""
    nh = c.get("nodeHash") if c.get("nodeHash") is not None else name_hash(c.get("nodeName", ""))
    bone = names.get(c.get("parentNameHash"))
    out = {"name": c.get("nodeName"), "hash": nh, "kind": kind, "bone": bone,
           "pos": _gl_pos(_vec(c.get("pos"))),
           "rot": _gl_rot(_vec(c.get("qua"), (0, 0, 0, 1))) if c.get("qua") else [0, 0, 0, 1],
           "center": _gl_pos(_vec(c.get("center")))}
    if kind == "capsule":
        d = int(c.get("direction", 0))
        axis = [[1, 0, 0], [0, 1, 0], [0, 0, 1]][d] if d in (0, 1, 2) else [1, 0, 0]
        if c.get("reverseDirection"):
            axis = [-a for a in axis]
        # the capsule runs start -> end along -axis.  Open (not
        # alignedOnCenter) capsules: under that reading all 84 of the built
        # set point along their bone's child (the limb), under +axis all 84
        # point back into the body.  Centred capsules: it puts the larger
        # Head radius at the cranium and halves bind-pose particle
        # penetration (24 particles / 211 mm against 47 / 579 mm).  Store the
        # start -> end direction.
        axis = [-a for a in axis]
        out.update({"direction": d, "axis": _gl_pos(axis), "length": float(c.get("length", 0.0)),
                    "startRadius": float(c.get("startRadius", c.get("radius", 0.0))),
                    "endRadius": float(c.get("endRadius", c.get("radius", 0.0))),
                    "alignedOnCenter": int(c.get("alignedOnCenter", 1)), "reverse": int(c.get("reverseDirection", 0))})
    else:
        out["radius"] = float(c.get("radius", c.get("startRadius", 0.0)))
    if c.get("symmetryMode"):
        out["symmetry"] = {"mode": c.get("symmetryMode"), "bone": names.get(c.get("symmetryTargetHash"))}
    return out


def _colliders_of(tree, names):
    out = []
    for key, kind in (("magicaCapsuleColliderDatas", "capsule"), ("magicaSphereColliderDatas", "sphere"),
                      ("magicaPlaneColliderDatas", "plane")):
        for c in tree.get(key) or []:
            if isinstance(c, dict) and "nodeName" in c:
                out.append(collider(c, names, kind))
    return out


# ---------------------------------------------------------------- build


def gltf_skeleton(prefab: str):
    """(hash -> node name, child name -> parent name, name -> world matrix)
    of the built glTF; the matrices are the node pose the glTF stores (the
    bind pose), 4x4 numpy, scene space."""
    g = json.loads((EXPORTS / prefab / f"{prefab}.gltf").read_text(encoding="utf-8"))
    nodes = g["nodes"]
    parent_of, kids = {}, set()
    for n in nodes:
        for c in n.get("children", []):
            parent_of[nodes[c]["name"]] = n["name"]
            kids.add(c)
    world = {}

    def walk(i, pm):
        n = nodes[i]
        m = pm @ _trs(n.get("translation"), n.get("rotation"), n.get("scale"))
        if n.get("name"):
            world.setdefault(n["name"], m)
        for c in n.get("children", []):
            walk(c, m)
    for i in range(len(nodes)):
        if i not in kids:
            walk(i, np.eye(4))
    return {name_hash(n["name"]): n["name"] for n in nodes if n.get("name")}, parent_of, world


def _trs(t=None, q=None, s=None):
    x, y, z, w = q or (0.0, 0.0, 0.0, 1.0)
    m = np.eye(4)
    m[:3, :3] = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                          [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                          [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]) * np.array(s or (1.0, 1.0, 1.0))
    m[:3, 3] = t or (0.0, 0.0, 0.0)
    return m


def mirror_collider(c, target, world):
    """Symmetric twin of collider ``c`` on bone ``target``.

    MagicaCloth's collider symmetry reflects the shape through the body's
    sagittal plane; the left and right bones' local frames are not mirror
    copies of each other (copying the local center/axis verbatim sends the
    right thigh and arm capsules into the torso), so the shape is reflected
    in scene space (glTF x -> -x, the build is centred on x = 0) at the
    glTF bind pose and expressed in the target bone's frame.  Returns None
    when either bone is missing from the build.
    """
    if c["bone"] not in world or target not in world:
        return None
    src = world[c["bone"]] @ _trs(c["pos"], c["rot"])
    S = np.diag([-1.0, 1.0, 1.0, 1.0])
    m = np.linalg.inv(world[target]) @ S @ src
    out = {k: v for k, v in c.items() if k != "symmetry"}
    out.update({"bone": target, "name": c["name"] + " (mirror)", "mirrorOf": c["hash"],
                "pos": [0.0, 0.0, 0.0], "rot": [0.0, 0.0, 0.0, 1.0],
                "center": [round(float(x), 6) for x in (m @ np.array([*c["center"], 1.0]))[:3]]})
    if "axis" in c:
        ax = m[:3, :3] @ np.array(c["axis"], dtype=float)
        out["axis"] = [round(float(x), 6) for x in ax / (np.linalg.norm(ax) or 1.0)]
    return out


def _add_tips(comp, names, parent_of, extra):
    """Recreate end bones the glTF lacks from the asset's own transform lists.

    Tip bones (e.g. ``LeftHairFrontB3``) carry no skin weight, so the Part's
    meshData bone list - and therefore the glTF - omits them, yet BoneCloth
    lists them: they give the last weighted bone its direction.  The asset
    stores every used Transform's Unity local position/rotation/scale
    (``useTranPos/Qua/ScaleList``, verified equal to the FBX Transforms), and
    the hash list is depth-first pre-order, so a leaf's parent is the entry
    before it (1460/1485 resolved pairs; the 25 exceptions are second
    branches, never leaves).  The synthesized bone is named after its parent.
    """
    hs = comp.get("useTranHashList") or []
    pos, rot, scl = (comp.get(k) or [] for k in ("useTranPosList", "useTranQuaList", "useTranScaleList"))
    roots = set(comp.get("rootTranHashList") or [])
    for i, h in enumerate(hs):
        if h in names or i == 0 or h in roots or hs[i - 1] not in names or i >= len(pos) or i >= len(rot):
            continue
        parent = names[hs[i - 1]]
        name = f"{parent}_tip"
        names[h] = name
        parent_of[name] = parent
        extra.append({"name": name, "parent": parent, "hash": h,
                      "pos": [round(x, 6) for x in _gl_pos(_vec(pos[i]))],
                      "rot": [round(x, 6) for x in _gl_rot(_vec(rot[i]))],
                      "scale": [round(x, 6) for x in _vec(scl[i] if i < len(scl) else None, (1.0, 1.0, 1.0))]})


def build_physics(con, prefab: str):
    rep = json.loads((EXPORTS / prefab / "character_report.json").read_text(encoding="utf-8"))
    names, parent_of, world = gltf_skeleton(prefab)
    chains, colliders, parts, extra = [], [], [], []
    for p in rep.get("parts") or []:
        part = p.get("partName")
        r = read_part(con, part) if part else None
        if r is None:
            continue
        ver, tree = r
        parts.append({"part": part, "source": "MagicaCloth2" if ver == 2 else "MagicaCloth"})
        colliders += _colliders_of(tree, names)
        if ver == 2:
            for comp in tree.get("magicaCloth2ComponentDatas") or []:
                if isinstance(comp, dict) and "nodeName" in comp:
                    _add_tips(comp, names, parent_of, extra)
                    chains.append({"part": part, **chain_v2(comp, names, parent_of)})
        else:
            for key, kind in (("magicaBoneClothDatas", "BoneCloth"), ("magicaBoneSpringDatas", "BoneSpring")):
                for comp in tree.get(key) or []:
                    if isinstance(comp, dict) and "nodeName" in comp:
                        _add_tips(comp, names, parent_of, extra)
                        chains.append({"part": part, **chain_v1(comp, names, kind)})
    # mirrored colliders (symmetryMode): the shape reflected onto the target bone
    for c in list(colliders):
        s = c.get("symmetry")
        if s and s.get("bone") and s["bone"] != c["bone"]:
            m = mirror_collider(c, s["bone"], world)
            if m is not None:
                colliders.append(m)
    if not parts:
        return None
    by_hash = {}
    for c in colliders:
        by_hash.setdefault(c["hash"], []).append(c)
    for ch in chains:
        hs = ch.get("colliders") or []
        ch["colliderNames"] = sorted({c["name"] for h in hs for c in by_hash.get(h, [])})
        ch["collidersMissing"] = sum(1 for h in hs if h not in by_hash)
    doc = {"prefab": prefab, "parts": parts, "chains": chains, "colliders": colliders, "extraBones": extra}
    (EXPORTS / prefab / "physics.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--prefab", nargs="*", help="built prefabs (default: every build whose parts have physics)")
    ap.add_argument("--raw", help="dump one Part's resolved Magica asset tree as JSON and exit")
    a = ap.parse_args(argv)
    con = sqlite3.connect(DB)
    if a.raw:
        r = read_part(con, a.raw)
        json.dump(r and {"version": r[0], "tree": r[1]}, sys.stdout, ensure_ascii=False, indent=1, default=str)
        return
    with_physics = {p.split("/ast_")[-1][:-6] for (p,) in con.execute(
        "SELECT path FROM containers WHERE (path LIKE ? OR path LIKE ?) AND path LIKE '%.asset'", (V2_DIR + "%", V1_DIR + "%"))}
    prefabs = a.prefab
    if not prefabs:
        prefabs = []
        for f in sorted(EXPORTS.glob("*/character_report.json")):
            parts = {p.get("partName") for p in json.loads(f.read_text(encoding="utf-8")).get("parts") or []}
            if parts & with_physics:
                prefabs.append(f.parent.name)
    REPORTS.mkdir(exist_ok=True)
    rows = []
    for pf in prefabs:
        try:
            d = build_physics(con, pf)
        except Exception as e:  # report and continue: one bad Part must not stop the sweep
            rows.append(f"{pf}\terror\t{type(e).__name__}: {e}")
            print(pf, "ERROR", e, file=sys.stderr)
            continue
        if d is None:
            rows.append(f"{pf}\tnone\t")
            continue
        sim = [c for c in d["chains"] if c.get("bones")]
        msg = (f"{len(d['parts'])} parts, {len(sim)}/{len(d['chains'])} simulated chains, "
               f"{sum(len(c['bones']) for c in sim)} particles, {len(d['colliders'])} colliders, "
               f"{len(d.get('extraBones') or [])} tip bones added, "
               f"{sum(c.get('unresolved', 0) for c in d['chains'])} unresolved bones, "
               f"{sum(c.get('collidersMissing', 0) for c in d['chains'])} missing collider refs")
        rows.append(f"{pf}\tok\t{msg}")
        print(pf, msg)
    (REPORTS / "physics.tsv").write_text("prefab\tstatus\tdetail\n" + "\n".join(rows) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
