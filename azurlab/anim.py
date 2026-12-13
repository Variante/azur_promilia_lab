"""Character animation: the game's own state -> clip join, and clip decoding.

    python -m azurlab.anim states pre_1_01_700099
    python -m azurlab.anim clip   pre_1_01_700099 story_idle      # writes the cached track JSON

Which clips belong to a model
-----------------------------
``unit.json`` rows list the model prefabs in ``model`` and the animator assets
in ``animatorConfig``.  The ``Config/PlayableConfig/<kind>/ast_<model>.asset``
entries (kind = World, UIPreview, Hero, NPC, Kibo, Mount) are MonoBehaviours
that serialize the game's animator graph: ``layers`` (Base Layer plus per-part
layers such as cloth/hair/head) whose State -> ClipMotion references point at
``referenceClips[]`` groups, each ``{referenceId, clipPaths[]}``.  One group =
one playable state: the Base clip plus the per-part clips (e.g.
``Head/01_head_009/anim_700099@01_head_009_story_run.anim``) that the game
plays together.  An outfit prefab (``*_t1``) with no unit row of its own uses
the config of its base prefab (same skeleton, same name minus ``_t<n>``).

Clip storage
------------
Clips are standard Unity generic clips (``m_AclBlob`` is present in the type
but empty in every clip sampled).  ``m_MuscleClip.m_Clip.data`` holds the
curves in three blocks indexed in one global curve space: streamed (Hermite
keys, frame = ``time, numKeys, numKeys x (curveIndex, a, b, c, d)`` where the
value at ``dt`` after a key is ``((a dt + b) dt + c) dt + d``), dense (sampled
frames) and constant.  ``m_ClipBindingConstant.genericBindings`` assigns the
curves in order: a Transform (typeID 4) binding takes 3 (position, attribute
1), 4 (quaternion, 2), 3 (scale, 3) or 3 (euler degrees, 4) curves; any other
binding takes 1.  Euler curves carry their rotation order in the binding's
``customType`` (see ``_euler_to_quat``); FBX-imported bones are mostly XYZ
(x applied first), not Unity's ``Quaternion.Euler`` ZXY: read as ZXY the Idle
pelvis is 90 degrees off its bind pose and the model stands folded over.  ``path`` is CRC32 of the transform path below the animator
root, e.g. ``Global/Root/Bip001``; that is CRC32 of the Part bone chain from
``Global`` (141/142 transform paths of anim_700099@story_idle hit).

The output is in glTF space (mirror X, like azurlab.character): position
``(-x, y, z)``, rotation ``(x, -y, -z, w)``.  Root motion (Animator, typeID
95) and blendshape curves (SkinnedMeshRenderer, typeID 137) are counted but
not exported.
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import re
import sys
from functools import lru_cache

import numpy as np

from .export import load_env
from .paths import EXPORT_DIR, LAB_ROOT
from .query import connect

# bump when the decoder output changes; older cache files are ignored
DECODER_VERSION = 3
ANIM_DIR = EXPORT_DIR / "anim" / f"v{DECODER_VERSION}"
TABLES = EXPORT_DIR / "raw" / "tables"
CONFIG_KINDS = ("World", "UIPreview", "Hero", "NPC", "Kibo", "Mount")
FPS = 30.0
_NEG_INF = -1e30


# --------------------------------------------------------------- which clips

@lru_cache(maxsize=1)
def _unit_configs() -> dict[str, list[str]]:
    """prefab stem -> PlayableConfig asset paths declared by its unit rows."""
    rows = json.loads((TABLES / "unit.json").read_text(encoding="utf-8"))["rows"]
    out: dict[str, list[str]] = {}
    for r in rows:
        cfgs = [c for c in (r.get("animatorConfig") or "").split(",") if c.startswith("Config/PlayableConfig/")]
        for m in (r.get("model") or "").split(","):
            stem = m.rsplit("/", 1)[-1].removesuffix(".prefab")
            if stem and cfgs:
                lst = out.setdefault(stem, [])
                lst += [c for c in cfgs if c not in lst]
    return out


def configs_for(prefab: str) -> tuple[list[str], str]:
    """(PlayableConfig asset paths, how they were found)."""
    cfg = _unit_configs()
    if prefab in cfg:
        return cfg[prefab], "unit row"
    base = re.sub(r"_t\d+$", "", prefab)
    if base != prefab and base in cfg:
        return cfg[base], f"unit row of base prefab {base}"
    return [], "no unit row declares an animator config"


def _read_asset(con, suffix: str):
    row = con.execute("SELECT archive_id, path_id FROM container_best WHERE path LIKE ? LIMIT 1",
                      ("%/" + suffix,)).fetchone()
    if not row:
        return None
    env = load_env(con, {row[0]})
    o = next((o for o in env.objects if o.path_id == row[1]), None)
    return o.read_typetree() if o is not None else None


def _state_name(clip_paths: list[str]) -> str:
    stem = clip_paths[0].rsplit("/", 1)[-1].removesuffix(".anim")
    return stem.split("@", 1)[1] if "@" in stem else stem


_STATES: dict[str, dict] = {}


def states(con, prefab: str) -> dict:
    """{'configs': [...], 'source': str, 'states': [{name, kind, clips, length, loop}]} (cached per prefab)."""
    if prefab not in _STATES:
        _STATES[prefab] = _states(con, prefab)
    return _STATES[prefab]


def _states(con, prefab: str) -> dict:
    cfgs, source = configs_for(prefab)
    out, seen = [], set()
    for cfg in cfgs:
        kind = cfg.split("/")[2]
        tt = _read_asset(con, cfg)
        if not tt or "referenceClips" not in tt:
            continue
        # referenceId -> (length, loop) from the ClipMotion records
        info = {}
        for r in tt.get("references", {}).get("RefIds", []):
            d = r.get("data") or {}
            if r.get("type", {}).get("class") == "ClipMotion" and d.get("hasReferenceClipGroup"):
                info[d["referenceClipGroup"]["referenceId"]] = (d.get("m_length", 0.0), bool(d.get("m_isLooping")))
        for g in tt["referenceClips"]:
            paths = g.get("clipPaths") or []
            if not paths or tuple(paths) in seen:
                continue
            seen.add(tuple(paths))
            length, loop = info.get(g["referenceId"], (0.0, False))
            out.append({"name": _state_name(paths), "kind": kind, "clips": paths,
                        "length": round(length, 4), "loop": loop})
    own = own_clips(con, prefab)
    if own:
        # an outfit (`_t<n>`) borrows its base unit's animator, whose clips do
        # not drive the outfit's own skirt bones; its own clips come first so
        # the default Idle is the one authored for it
        out = own + out if re.search(r"_t\d+$", prefab) else out + own
        source += f" + {len(own)} clips filed under {own[0]['clips'][0].split('/')[-3]}"
    return {"configs": cfgs, "source": source, "states": out}


def own_clips(con, prefab: str) -> list[dict]:
    """Base clips filed under the model's own id (``Animation/Cinematic/101020_t1/Base``).

    Outfit prefabs (``pre_1_01_101020_t1``) have no unit row; the animator
    config they borrow from the base unit drives the body but not the
    outfit's skirt/smalls bones, which then ride rigidly on Spine and swing
    into the thighs.  The dorm clips authored for the outfit animate those
    bones (146 skirt tracks on ``anim_101020_t1@Home_Dorm_101020_T1_anim_Idle``).
    Length and loop flag are not in a config here: length 0 (= read from the
    clip), loop when the state name says Idle/Loop.
    """
    stem = re.sub(r"^pre_\d+_\d+_", "", prefab)
    if stem == prefab:
        return []
    rows = con.execute("SELECT DISTINCT path FROM containers WHERE path LIKE ? AND path LIKE '%.anim'",
                       (f"Assets/Arts/Character/Animation/Cinematic/{stem}/Base/%",)).fetchall()
    out = []
    # the plain standing idle (``..._anim_Idle``) first: the viewer opens on it
    for (path,) in sorted(rows, key=lambda r: (not re.search(r"_anim_idle\.anim$", r[0], re.I), r[0])):
        name = _state_name([path])
        out.append({"name": name, "kind": "Outfit", "clips": [path], "length": 0.0,
                    "loop": bool(re.search(r"idle|loop", name, re.I))})
    return out


# ------------------------------------------------------------------ decoding

def _clip_tt(con, path: str):
    row = con.execute("SELECT archive_id, path_id FROM container_best WHERE path=?", (path,)).fetchone()
    if not row:
        return None
    env = load_env(con, {row[0]})
    o = next((o for o in env.objects if o.path_id == row[1]), None)
    return o.read_typetree() if o is not None else None


def _streamed(data) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    buf = np.asarray(data, dtype=np.int64).astype(np.uint32)
    f32, i32 = buf.view(np.float32), buf.view(np.int32)
    times, idx, coef = [], [], []
    pos, n = 0, len(buf)
    while pos + 2 <= n:
        t, k = float(f32[pos]), int(i32[pos + 1])
        pos += 2
        blk = buf[pos:pos + 5 * k].reshape(k, 5)
        pos += 5 * k
        idx.append(blk[:, 0].view(np.int32))
        coef.append(blk[:, 1:].copy().view(np.float32))
        times.append(np.full(k, t, np.float64))
    if not idx:
        return np.zeros(0, np.int32), np.zeros(0), np.zeros((0, 4), np.float32)
    return np.concatenate(idx), np.concatenate(times), np.concatenate(coef)


def decode_clip(tt, fps: float = FPS) -> dict:
    """{'duration', 'frames', 'tracks': {path_hash: {'t'|'q'|'s'|'e': (frames, n) array}}, 'skipped': {...}}."""
    mc = tt["m_MuscleClip"]
    start, stop = float(mc["m_StartTime"]), float(mc["m_StopTime"])
    duration = max(stop - start, 0.0)
    frames = max(int(round(duration * fps)) + 1, 1)
    ts = start + np.arange(frames) / fps
    data = mc["m_Clip"]["data"]
    sc = data["m_StreamedClip"]
    n_stream = int(sc["curveCount"])
    dense = data["m_DenseClip"]
    n_dense = int(dense["m_CurveCount"])
    const = np.asarray(data["m_ConstantClip"]["data"], np.float64)
    n_total = n_stream + n_dense + len(const)
    values = np.zeros((frames, n_total), np.float64)

    idx, kt, co = _streamed(sc["data"])
    if len(idx):
        order = np.lexsort((kt, idx))
        idx, kt, co = idx[order], kt[order], co[order].astype(np.float64)
        bounds = np.flatnonzero(np.diff(idx)) + 1
        for seg in np.split(np.arange(len(idx)), bounds):
            c = int(idx[seg[0]])
            if c >= n_total:
                continue
            tk, ck = kt[seg], co[seg]
            j = np.clip(np.searchsorted(tk, ts, "right") - 1, 0, len(tk) - 1)
            dt = np.where(tk[j] < _NEG_INF, 0.0, ts - tk[j])
            a, b, cc, d = ck[j, 0], ck[j, 1], ck[j, 2], ck[j, 3]
            values[:, c] = ((a * dt + b) * dt + cc) * dt + d
    if n_dense:
        arr = np.asarray(dense["m_SampleArray"], np.float64).reshape(-1, n_dense)
        x = (ts - float(dense["m_BeginTime"])) * float(dense["m_SampleRate"])
        x = np.clip(x, 0, len(arr) - 1)
        i0 = np.floor(x).astype(int)
        i1 = np.minimum(i0 + 1, len(arr) - 1)
        w = (x - i0)[:, None]
        values[:, n_stream:n_stream + n_dense] = arr[i0] * (1 - w) + arr[i1] * w
    if len(const):
        values[:, n_stream + n_dense:] = const[None, :]

    tracks: dict[int, dict] = {}
    skipped = {"root_motion": 0, "blendshape": 0, "other": 0}
    cur = 0
    for b in tt["m_ClipBindingConstant"]["genericBindings"]:
        tid, attr = b["typeID"], b["attribute"]
        size = {1: 3, 2: 4, 3: 3, 4: 3}.get(attr, 1) if tid == 4 else 1
        if cur + size > n_total:
            break
        v = values[:, cur:cur + size]
        cur += size
        if tid != 4:
            skipped["root_motion" if tid == 95 else "blendshape" if tid == 137 else "other"] += 1
            continue
        key = {1: "t", 2: "q", 3: "s", 4: "e"}.get(attr)
        if key:
            tr = tracks.setdefault(b["path"] & 0xFFFFFFFF, {})
            tr[key] = v
            if key == "e":
                # Euler bindings carry their rotation order in customType
                tr["eo"] = int(b.get("customType", 0) or 0)
    return {"duration": duration, "frames": frames, "tracks": tracks, "skipped": skipped}


def _qmul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Row-wise Hamilton product a*b of (x, y, z, w) quaternions."""
    ax, ay, az, aw = a.T
    bx, by, bz, bw = b.T
    return np.stack([aw * bx + ax * bw + ay * bz - az * by,
                     aw * by - ax * bz + ay * bw + az * bx,
                     aw * bz + ax * by - ay * bx + az * bw,
                     aw * bw - ax * bx - ay * by - az * bz], 1)


# Unity math::RotationOrder, named by the order the axes are applied
# (OrderXYZ: x first, so q = qz * qy * qx).  Quaternion.Euler is OrderZXY.
EULER_ORDERS = {0: "XYZ", 1: "XZY", 2: "YZX", 3: "YXZ", 4: "ZXY", 5: "ZYX"}


def _euler_to_quat(e: np.ndarray, order: int = 0) -> np.ndarray:
    """Euler-curve degrees per row -> (x, y, z, w) in the binding's rotation order.

    Euler bindings (Transform attribute 4) are ``localEulerAnglesRaw`` curves;
    ``GenericBinding.customType`` holds their ``RotationOrder``.  FBX-imported
    bones are mostly OrderXYZ (0): on anim_1010@Idle that reading puts Hips
    frame 0 within 1 degree of the bind pose while ZXY is 90 degrees off
    (scratch/anim_hips.py).  Bones keyed in Unity use ZXY (4) and some rigs ZYX
    (5); anim_500007@Idle mixes all three, and reading its ZXY shoulders as
    XYZ turned the left wing 180 degrees."""
    h = np.radians(e) / 2
    z0 = np.zeros(len(e))
    q = {"X": np.stack([np.sin(h[:, 0]), z0, z0, np.cos(h[:, 0])], 1),
         "Y": np.stack([z0, np.sin(h[:, 1]), z0, np.cos(h[:, 1])], 1),
         "Z": np.stack([z0, z0, np.sin(h[:, 2]), np.cos(h[:, 2])], 1)}
    a, b, c = EULER_ORDERS.get(order, "XYZ")      # applied a, then b, then c
    return _qmul(q[c], _qmul(q[b], q[a]))


def to_gltf(dec: dict) -> dict:
    """Mirror to glTF space and encode for the viewer (base64 float32, frame-major)."""
    out = []
    for h, tr in dec["tracks"].items():
        q = tr.get("q")
        if q is None and "e" in tr:
            q = _euler_to_quat(tr["e"], tr.get("eo", 0))
        if q is not None:
            q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)
            q = q * [1, -1, -1, 1]
            out.append({"h": h, "p": "quaternion", "v": base64.b64encode(q.astype("<f4").tobytes()).decode()})
        if "t" in tr:
            t = tr["t"] * [-1, 1, 1]
            out.append({"h": h, "p": "position", "v": base64.b64encode(t.astype("<f4").tobytes()).decode()})
        if "s" in tr and not np.allclose(tr["s"], 1.0, atol=1e-5):
            out.append({"h": h, "p": "scale", "v": base64.b64encode(tr["s"].astype("<f4").tobytes()).decode()})
    return out


def clip_part(path: str) -> str | None:
    """The Part folder of a part-layer clip (``.../Cloth/01_cloth_006/anim_*.anim``
    -> ``01_cloth_006``); None for Base-layer clips."""
    seg = path.split("/")
    if len(seg) < 3 or seg[-2] == "Base" or not re.fullmatch(r"\d+_[a-z]+_\d+", seg[-2]):
        return None
    return seg[-2]


def build_parts(prefab: str) -> set[str] | None:
    """Part folders (``partName`` minus its leading ``<n>_``) of a built model, or None if unbuilt."""
    rep = EXPORT_DIR / "characters" / prefab / "character_report.json"
    if not rep.is_file():
        return None
    parts = json.loads(rep.read_text(encoding="utf-8")).get("parts") or []
    return {p["partName"].split("_", 1)[1] for p in parts if p.get("partName") and "_" in p["partName"]}


def state_tracks(con, prefab: str, state: str, kind: str | None = None) -> dict:
    """Decode every clip of one state (Base + part layers) and cache the viewer JSON."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", state)
    if kind:
        cache = ANIM_DIR / re.sub(r"[^A-Za-z0-9_.-]", "_", prefab) / f"{kind}__{safe}.json"
        if cache.is_file():
            return json.loads(cache.read_text(encoding="utf-8"))
    st = states(con, prefab)
    cand = [s for s in st["states"] if s["name"] == state and (kind is None or s["kind"] == kind)]
    if not cand:
        raise KeyError(f"{prefab}: no state {state!r}")
    s = cand[0]
    cache = ANIM_DIR / re.sub(r"[^A-Za-z0-9_.-]", "_", prefab) / f"{s['kind']}__{re.sub(r'[^A-Za-z0-9_.-]', '_', state)}.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    merged: dict[int, dict] = {}
    duration, frames, skipped, missing, other_part = 0.0, 1, {}, [], []
    worn = build_parts(prefab)
    for path in s["clips"]:  # later (part-layer) clips override the base for the bones they drive
        # A part-layer clip is authored for one Part (its folder name); an
        # outfit that wears another Part on the same bone names must not get
        # it, or the base outfit's skirt pose drags this outfit's cloth into
        # the body.
        part = clip_part(path)
        if part and worn is not None and part not in worn:
            other_part.append(path)
            continue
        tt = _clip_tt(con, path)
        if tt is None:
            missing.append(path)
            continue
        dec = decode_clip(tt)
        if dec["frames"] > frames:
            duration, frames = dec["duration"], dec["frames"]
        for k, v in dec["skipped"].items():
            skipped[k] = skipped.get(k, 0) + v
        for h, tr in dec["tracks"].items():
            merged.setdefault(h, {}).update(tr)
    # pad shorter clips by holding their last frame
    for tr in merged.values():
        for k, v in tr.items():
            if isinstance(v, np.ndarray) and len(v) < frames:
                tr[k] = np.concatenate([v, np.repeat(v[-1:], frames - len(v), 0)])
    res = {"prefab": prefab, "state": state, "kind": s["kind"], "clips": [c for c in s["clips"] if c not in other_part], "missing": missing,
           "other_part": other_part,
           "fps": FPS, "frames": frames, "duration": duration, "loop": s["loop"], "skipped": skipped,
           "tracks": to_gltf({"tracks": merged})}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(res), encoding="utf-8")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("states")
    s1.add_argument("prefab")
    s2 = sub.add_parser("clip")
    s2.add_argument("prefab")
    s2.add_argument("state")
    s2.add_argument("--kind")
    a = ap.parse_args(argv)
    con = connect(None)
    if a.cmd == "states":
        st = states(con, a.prefab)
        print(f"{len(st['states'])} states via {st['source']}: {', '.join(st['configs'])}")
        for s in st["states"]:
            print(f"  {s['kind']:10s} {s['name']:40s} {s['length']:7.3f}s {'loop' if s['loop'] else '    '} {len(s['clips'])} clips")
    else:
        r = state_tracks(con, a.prefab, a.state, a.kind)
        print(f"{r['state']}: {r['frames']} frames, {r['duration']:.3f}s, {len(r['tracks'])} tracks, "
              f"skipped {r['skipped']}, missing {r['missing']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
