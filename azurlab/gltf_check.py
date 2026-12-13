"""Sanity-check and preview a glTF written by azurlab.character.

    python -m azurlab.gltf_check exports/characters/<name>/<name>.gltf [--png out.png]

* bind check: for every skin joint, world(rest) @ inverseBind should be the
  identity when the Part rest skeleton agrees with the mesh bind pose.  The
  report gives the worst translation/rotation residual per skin.
* preview: skins the mesh at rest pose with the actual joint matrices (so a
  wrong skeleton shows as exploded geometry) and rasterizes front and side
  views with a z-buffer and Lambert shading into a PNG.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

COMP = {5126: np.float32, 5123: np.uint16, 5125: np.uint32, 5121: np.uint8}
NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def load(path: Path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    buf = (path.parent / doc["buffers"][0]["uri"]).read_bytes()

    def acc(i):
        a = doc["accessors"][i]
        bv = doc["bufferViews"][a["bufferView"]]
        n = NCOMP[a["type"]]
        arr = np.frombuffer(buf, COMP[a["componentType"]], a["count"] * n, bv["byteOffset"] + a.get("byteOffset", 0))
        return arr.reshape(a["count"], n) if n > 1 else arr
    return doc, acc


def quat_mat(q):
    x, y, z, w = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def world_matrices(doc):
    nodes = doc["nodes"]
    local = []
    for n in nodes:
        m = np.eye(4)
        if "matrix" in n:
            m = np.array(n["matrix"]).reshape(4, 4).T
        else:
            m[:3, :3] = quat_mat(n.get("rotation", [0, 0, 0, 1])) * n.get("scale", [1, 1, 1])
            m[:3, 3] = n.get("translation", [0, 0, 0])
        local.append(m)
    world = [None] * len(nodes)

    def walk(i, parent):
        world[i] = parent @ local[i]
        for c in nodes[i].get("children", []):
            walk(c, world[i])
    for r in doc["scenes"][0]["nodes"]:
        walk(r, np.eye(4))
    return world


def skinned_meshes(doc, acc, world):
    out = []
    for ni, n in enumerate(doc["nodes"]):
        if "mesh" not in n:
            continue
        mesh = doc["meshes"][n["mesh"]]
        skin = doc["skins"][n["skin"]] if "skin" in n else None
        for p in mesh["primitives"]:
            pos = acc(p["attributes"]["POSITION"]).astype(np.float64)
            if skin:
                ibm = acc(skin["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)
                jm = np.stack([world[j] @ ibm[k] for k, j in enumerate(skin["joints"])])
                J = acc(p["attributes"]["JOINTS_0"]).astype(np.int64)
                W = acc(p["attributes"]["WEIGHTS_0"]).astype(np.float64)
                hp = np.c_[pos, np.ones(len(pos))]
                v = np.zeros_like(hp)
                for k in range(4):
                    v += W[:, k:k + 1] * np.einsum("nij,nj->ni", jm[J[:, k]], hp)
                pos = v[:, :3]
            else:
                pos = (world[ni] @ np.c_[pos, np.ones(len(pos))].T).T[:, :3]
            idx = acc(p["indices"]).reshape(-1, 3)
            out.append((mesh["name"], pos, idx))
    return out


def bind_check(doc, acc, world):
    rows = []
    for s in doc["skins"]:
        ibm = acc(s["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)
        worst_t = worst_r = 0.0
        for k, j in enumerate(s["joints"]):
            d = world[j] @ ibm[k]
            worst_t = max(worst_t, float(np.abs(d[:3, 3]).max()))
            worst_r = max(worst_r, float(np.abs(d[:3, :3] - np.eye(3)).max()))
        rows.append((s["name"], len(s["joints"]), worst_t, worst_r))
    return rows


def render(meshes, size=720):
    allv = np.concatenate([m[1] for m in meshes])
    lo, hi = allv.min(0), allv.max(0)
    views = []
    span = max(hi[1] - lo[1], 1e-6)
    sc = (size - 40) / span
    for axes, sign in (((0, 1), 1.0), ((2, 1), -1.0)):   # front (looks down -Z in glTF), side
        width = int(min((hi[axes[0]] - lo[axes[0]]) * sc + 40, 3 * size))
        img = np.full((size, max(width, 80), 3), 245, np.uint8)
        zb = np.full(img.shape[:2], -np.inf)
        for name, v, idx in meshes:
            x = (v[:, axes[0]] - (lo[axes[0]] + hi[axes[0]]) / 2) * sc * sign + img.shape[1] / 2
            y = (hi[1] - v[:, 1]) * sc + 20
            depth = v[:, 2] if axes[0] == 0 else v[:, 0] * -sign
            tri = v[idx]
            nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
            light = np.array([0.3, 0.5, 1.0]) if axes[0] == 0 else np.array([-1.0, 0.5, 0.3])
            light /= np.linalg.norm(light)
            shade = np.clip(np.abs(nrm @ light), 0.15, 1.0)
            for t, (a, b, c) in enumerate(idx):
                xs, ys = np.array([x[a], x[b], x[c]]), np.array([y[a], y[b], y[c]])
                x0, x1 = int(max(xs.min(), 0)), int(min(xs.max() + 1, img.shape[1]))
                y0, y1 = int(max(ys.min(), 0)), int(min(ys.max() + 1, img.shape[0]))
                if x0 >= x1 or y0 >= y1:
                    continue
                gx, gy = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
                d = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
                if abs(d) < 1e-12:
                    continue
                l0 = ((ys[1] - ys[2]) * (gx - xs[2]) + (xs[2] - xs[1]) * (gy - ys[2])) / d
                l1 = ((ys[2] - ys[0]) * (gx - xs[2]) + (xs[0] - xs[2]) * (gy - ys[2])) / d
                l2 = 1 - l0 - l1
                m = (l0 >= 0) & (l1 >= 0) & (l2 >= 0)
                if not m.any():
                    continue
                z = l0 * depth[a] + l1 * depth[b] + l2 * depth[c]
                sub = zb[y0:y1, x0:x1]
                upd = m & (z > sub)
                sub[upd] = z[upd]
                img[y0:y1, x0:x1][upd] = int(60 + 190 * shade[t])
        views.append(img)
    return Image.fromarray(np.concatenate(views, axis=1))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("gltf", type=Path)
    ap.add_argument("--png", type=Path)
    a = ap.parse_args(argv)
    doc, acc = load(a.gltf)
    world = world_matrices(doc)
    print(f"{'skin':40s} joints  max|dT|   max|dR|")
    for name, n, t, r in bind_check(doc, acc, world):
        print(f"{name:40s} {n:6d}  {t:8.5f}  {r:8.5f}")
    meshes = skinned_meshes(doc, acc, world)
    allv = np.concatenate([m[1] for m in meshes])
    print("bounds min", allv.min(0).round(3), "max", allv.max(0).round(3))
    png = a.png or a.gltf.with_suffix(".preview.png")
    render(meshes).save(png)
    print(png)
    return 0


if __name__ == "__main__":
    sys.exit(main())
