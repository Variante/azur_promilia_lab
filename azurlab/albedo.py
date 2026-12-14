"""Bake the unlit albedo the Lens character shaders compute, as a glTF base colour.

`character.py` used to hand glTF the raw `_DiffuseMap`.  For Lens characters
that is not a colour: cloth diffuse is mostly a grey base that dye masks
recolour, and the hair "diffuse" is a linear data map (x = gradient,
z = AO, w = part mask).  The formulas below are read from the shipped D3D11
`CharacterGbuffer` fragment programs (`python -m azurlab.shaderprog <shader>
--pass CharacterGbuffer --keywords ...`), up to the point where lighting
starts; constants are the shader's literals.

* `Lens Render Pipeline/Character/Hair` (exact up to the vertex-colour terms):
  t = smoothstep(D.x); c = lerp(_ColorMinR, _ColorMaxR, t);
  p = smoothstep(saturate((D.w - 0.05) * 1.052632)); c = lerp(c, _PartColor, p);
  l = dot(c, (0.2125, 0.7154, 0.0721)); c = lerp(l, c, 2.77 - 1.77 * D.z);
  c *= D.z.  The `_BrightenColor` and `_SkinColor` lerps are driven by vertex
  colour channels (v6.z, v6.y) and are omitted (`conditional`).
* `.../Character/Standard` with `_DYE_LAYER_ON` (exact): base = D.rgb;
  M = _DyeingTex; for i, w in ((1, M.r), (2, M.g), (3, M.b),
  (4, saturate(M.a * _DyeingIntensity4))): target = _DyeingColor_i if
  _DyeingLerpMode != 0 else base * _DyeingColor_i; c = lerp(c, target, w),
  sequentially.  Wet/rain/silk/hue-shift branches are runtime state and are
  not applied.
* `.../Character/Standard` skin layer (both keyword sets, exact): the
  `_DiffuseMap` alpha is not opacity but a material-layer id, quantised as
  0 (<0.1), 1 (<0.2), 2 (<0.3), 3; it also picks the `_ColorRamp` row pair.
  Layer 1 is skin: c = lerp(c, c * _SkinColor, _SkinColor.a); then with
  w = _ILMMap.a, s = saturate(w * _SkinColor.a * (1 - _AOColorSaturation) +
  _AOColorSaturation), c = lerp(luma(c), c, s) * (1 + _SkinColor.a *
  _AOIntensity * (w - 1)).  The output alpha is 1 (the layer id is not
  coverage).  `_DiffuseColorInfluence` (a pow on the base by a lighting
  term) and the ramp multiply are lighting and are not applied.
* `.../Character/NewFace` (exact up to the dye layer): `_ILMMap.z` is a
  region id (`face_regions`); `_SkinColor` tints region 0 only, so the
  sclera/teeth keep the base map instead of turning skin-coloured; regions
  2..8 take `_MaskColor02..08` (`FACE_TINTS`), then the AO saturation/darken
  by `_BaseMap.a`.  Blusher/dye, makeup, timeline gradient and expression
  layers are runtime state and are not applied.

Colour handling follows the asset: textures with `m_ColorSpace == 1` are
sRGB and are linearised before use, `m_ColorSpace == 0` maps are linear data;
material colours are gamma values that Unity linearises in a linear project.
The result is written as sRGB PNG.  What this does not reproduce: ramp
lighting, matcap, rim, outlines (see METHOD.md open question on the toon shader).
"""
from __future__ import annotations

import numpy as np
from PIL import Image

LUMA = np.array([0.2125, 0.7154, 0.0721], np.float32)


def srgb_to_linear(c):
    c = np.asarray(c, np.float32)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def load(img: Image.Image, srgb: bool, size=None):
    a = np.asarray(img.convert("RGBA"), np.float32) / 255.0
    if size is not None and a.shape[:2] != size:
        a = np.asarray(img.convert("RGBA").resize((size[1], size[0]), Image.BILINEAR), np.float32) / 255.0
    if srgb:
        a[..., :3] = srgb_to_linear(a[..., :3])
    return a


def color(colors, key, default=(1.0, 1.0, 1.0, 1.0)):
    v = colors.get(key)
    if v is None:
        return None if default is None else np.array(default, np.float32)
    v = np.array(v, np.float32)
    v[:3] = srgb_to_linear(v[:3])
    return v


def kind(shader: str | None, keywords) -> str | None:
    s = (shader or "").rsplit("/", 1)[-1]
    if s in ("Hair", "NewHair"):
        return "hair"
    if s == "Standard":
        return "dye" if "_DYE_LAYER_ON" in keywords else "standard"
    if s in ("NewFace", "Face"):
        return "face"
    if s == "Eyes":
        return "eye"
    if s == "Eyebrow":
        return "eyebrow"
    return None


def bake_hair(D, colors):
    t = smoothstep(D[..., 0])[..., None]
    lo, hi = color(colors, "_ColorMinR")[:3], color(colors, "_ColorMaxR")[:3]
    c = lo + (hi - lo) * t
    p = smoothstep((D[..., 3] - 0.05) * 1.052632)[..., None]
    part = color(colors, "_PartColor")[:3]
    c = c + (part - c) * p
    ao = D[..., 2:3]
    lum = (c @ LUMA)[..., None]
    c = lum + (c - lum) * (2.77 - 1.77 * ao)
    return c * ao


def bake_dye(D, M, colors, floats):
    base = D[..., :3]
    c = base.copy()
    direct = float(floats.get("_DyeingLerpMode", 0.0)) != 0.0
    weights = (M[..., 0], M[..., 1], M[..., 2],
               np.clip(M[..., 3] * float(floats.get("_DyeingIntensity4", 1.0)), 0, 1))
    for key, w in zip(("_DyeingColor", "_DyeingColor2", "_DyeingColor3", "_DyeingColor4"), weights):
        col = color(colors, key, None)
        if col is None:
            continue
        target = np.broadcast_to(col[:3], base.shape) if direct else base * col[:3]
        c = c + (target - c) * w[..., None]
    return c


def skin_layer(D, c, colors, floats, ilm=None):
    """`Character/Standard` layer-1 (skin) tint and skin AO; see module doc."""
    skin = color(colors, "_SkinColor", None)
    if skin is None:
        return c
    a = D[..., 3]
    mask = ((a >= 0.1) & (a < 0.2))[..., None]
    t = c + (c * skin[:3] - c) * skin[3]
    if ilm is not None:
        w = ilm[..., 3:4]
        sat_k = float(floats.get("_AOColorSaturation", 1.0))
        sat = np.clip(w * skin[3] * (1 - sat_k) + sat_k, 0, 1)
        l = (t @ LUMA)[..., None]
        t = (l + (t - l) * sat) * (1 + skin[3] * float(floats.get("_AOIntensity", 0.0)) * (w - 1))
    return np.where(mask, t, c)


def face_regions(z):
    """`NewFace` region id from `_ILMMap.z` (exact): 1..8 for z in
    (0.05, 0.15], (0.15, 0.25], ... (0.75, 0.85]; 0 for z <= 0.05 or z > 0.85."""
    rid = np.zeros(z.shape, np.int32)
    for i, t in enumerate((0.05, 0.15, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75), 1):
        rid[z > t] = i
    rid[z > 0.85] = 0
    return rid


# region id -> tint property, in the order the fragment program applies them
FACE_TINTS = ((2, "_MaskColor02"), (4, "_MaskColor03"), (3, "_MaskColor04"), (5, "_MaskColor05"),
              (6, "_MaskColor06"), (7, "_MaskColor07"), (8, "_MaskColor08"))


def bake_face(B, colors, floats=None, ilm=None, dye=None):
    """`Character/NewFace` CharacterGbuffer base colour up to the dye layer.

    Without an `_ILMMap` only the skin tint over the whole map (old reading).
    With it: region id from ILM.z (`face_regions`); `_SkinColor` tints region 0
    only (the sclera, mouth and teeth regions keep the base map); region k
    gets `lerp(c, c * _MaskColorNN, _MaskColorNN.a)` per `FACE_TINTS`
    (`_MaskColor02` only when `_UseDiffuse < 0.5`); then the AO desaturation
    and darkening by `_BaseMap.a` as in `skin_layer`.  Region 1 is the
    eyelash strip (`_UseDiffuse < 0.5`): its colour is replaced by
    `lerp(_DyeingColorAMin, _DyeingColorAMax, smoothstep(_AMin, _AMax, c.r))`,
    then lerped to `_DyeingColorA` by `_DyeingTex.a * _DyeingColorA.a` where
    uv.v < 0.3 (the bottom 30 % of the exported image); without it the lashes
    keep the white base map.  The timeline gradient, blusher and the R/G/B dye
    layers (applied before the lash read in the shader), makeup and expression
    layers are not applied.
    """
    floats = floats or {}
    c = B[..., :3]
    skin = color(colors, "_SkinColor", None)
    if ilm is None:
        return c if skin is None else c + (c * skin[:3] - c) * skin[3]
    rid = face_regions(ilm[..., 2])[..., None]
    if skin is not None:
        c = np.where(rid == 0, c + (c * skin[:3] - c) * skin[3], c)
    use_diffuse = float(floats.get("_UseDiffuse", 0.0)) >= 0.5
    for r, key in FACE_TINTS:
        m = color(colors, key, None)
        if m is None or (key == "_MaskColor02" and use_diffuse):
            continue
        c = np.where(rid == r, c + (c * m[:3] - c) * m[3], c)
    w = B[..., 3:4]
    sat_k = float(floats.get("_AOColorSaturation", 1.0))
    sat = np.clip(w * (1 - sat_k) + sat_k, 0, 1)
    l = (c @ LUMA)[..., None]
    c = (l + (c - l) * sat) * (1 + float(floats.get("_AOIntensity", 0.0)) * (w - 1))
    lo, hi = color(colors, "_DyeingColorAMin", None), color(colors, "_DyeingColorAMax", None)
    if not use_diffuse and lo is not None and hi is not None:
        a0, a1 = float(floats.get("_AMin", 0.0)), float(floats.get("_AMax", 1.0))
        t = smoothstep(np.clip((c[..., 0:1] - a0) / max(a1 - a0, 1e-6), 0, 1))
        lash = lo[:3] + (hi[:3] - lo[:3]) * t
        da = color(colors, "_DyeingColorA", None)
        if dye is not None and da is not None:
            v_low = (np.arange(c.shape[0]) >= c.shape[0] * 0.7)[:, None, None]
            k = dye[..., 3:4] * v_low * da[3]
            lash = lash + (da[:3] - lash) * k
        c = np.where(rid == 1, lash, c)
    return c


def bake_eye(D, colors, floats):
    """`Character/Eyes` pass0 base colour (day side, `_DayNightValue` = 1).

    `_DiffuseMap` is a data map: R = iris shade, G/B/A = lerp masks.  With
    `_UseDiffuse <= 0.5` the shader maps R through smoothstep between
    `_Min`/`_Max`, lerps `_ColorMin`->`_ColorMax`, overlay-blends the result
    with R, then lerps to `_ColorG`/`_ColorB`/`_ColorA` by G/B/A times the
    matching `_*LerpIntensity`.  The additive highlight layers (`_HighLightTex1/2`
    on rotated/offset UVs), expression and matcap layers are left out.
    """
    if float(floats.get("_UseDiffuse", 0.0)) > 0.5:
        return D[..., :3].copy()
    r = D[..., 0:1]
    lo_v, hi_v = float(floats.get("_Min", 0.0)), float(floats.get("_Max", 1.0))
    t = smoothstep(np.clip((r - lo_v) / max(hi_v - lo_v, 1e-6), 0, 1))
    lo, hi = color(colors, "_ColorMin")[:3], color(colors, "_ColorMax")[:3]
    c = lo + (hi - lo) * t
    c = np.where(r >= 0.5, 1 - 2 * (1 - c) * (1 - r), 2 * r * c)
    for ch, ckey, fkey in ((1, "_ColorG", "_GLerpIntensity"), (2, "_ColorB", "_BLerpIntensity"),
                           (3, "_ColorA", "_ALerpIntensity")):
        w = D[..., ch:ch + 1] * float(floats.get(fkey, 0.0))
        if np.any(w):
            c = c + (color(colors, ckey)[:3] - c) * w
    return c


def bake_eyebrow(D, colors):
    """`Character/Eyebrow` lit side: `_DayColor.rgb * _DiffuseMap.rgb` (day)."""
    return D[..., :3] * color(colors, "_DayColor")[:3]


def bake(info, images, srgb_of):
    """Albedo for one material record (`character.Builder.material` info).

    `images[key]` = PIL image of texture property `key`; `srgb_of[key]` =
    its `m_ColorSpace == 1`.  Returns (PIL RGBA image, recipe dict) or None
    when the shader is not one of the baked kinds or an input is missing.
    """
    k = kind(info.get("shader"), info.get("keywords") or [])
    colors, floats = info.get("colors") or {}, info.get("floats") or {}
    if k == "hair" and "_DiffuseMap" in images and "_ColorMinR" in colors:
        D = load(images["_DiffuseMap"], srgb_of["_DiffuseMap"])
        rgb, alpha = bake_hair(D, colors), np.ones(D.shape[:2], np.float32)
    elif k in ("dye", "standard") and "_DiffuseMap" in images and (k == "standard" or "_DyeingTex" in images):
        D = load(images["_DiffuseMap"], srgb_of["_DiffuseMap"])
        rgb = D[..., :3]
        if k == "dye":
            rgb = bake_dye(D, load(images["_DyeingTex"], srgb_of["_DyeingTex"], D.shape[:2]), colors, floats)
        ilm = load(images["_ILMMap"], srgb_of["_ILMMap"], D.shape[:2]) if "_ILMMap" in images else None
        rgb, alpha = skin_layer(D, rgb, colors, floats, ilm), np.ones(D.shape[:2], np.float32)
    elif k == "face" and "_BaseMap" in images:
        B = load(images["_BaseMap"], srgb_of["_BaseMap"])
        ilm = None
        if "_ILMMap" in images:  # region ids: nearest, never blended across a boundary
            im = images["_ILMMap"]
            if im.size != (B.shape[1], B.shape[0]):
                im = im.convert("RGBA").resize((B.shape[1], B.shape[0]), Image.NEAREST)
            ilm = load(im, srgb_of["_ILMMap"])
        dye = load(images["_DyeingTex"], srgb_of["_DyeingTex"], B.shape[:2]) if "_DyeingTex" in images else None
        rgb, alpha = bake_face(B, colors, floats, ilm, dye), np.ones(B.shape[:2], np.float32)
    elif k == "eye" and "_DiffuseMap" in images:
        D = load(images["_DiffuseMap"], srgb_of["_DiffuseMap"])
        rgb, alpha = bake_eye(D, colors, floats), D[..., 3]
    elif k == "eyebrow" and "_DiffuseMap" in images:
        D = load(images["_DiffuseMap"], srgb_of["_DiffuseMap"])
        rgb, alpha = bake_eyebrow(D, colors), D[..., 3]
    else:
        return None
    out = np.concatenate([linear_to_srgb(rgb), alpha[..., None]], axis=-1)
    img = Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
    return img, {"kind": k, "formula": "azurlab.albedo." + {"hair": "bake_hair", "dye": "bake_dye+skin_layer",
                                                            "standard": "skin_layer",
                                                            "face": "bake_face", "eye": "bake_eye",
                                                            "eyebrow": "bake_eyebrow"}[k]}


def rebake(build_dir, kinds=("face",)) -> int:
    """Re-bake the albedo of one existing build from its exported textures.

    `materials.json` keeps every texture file and its colour space, so a
    formula change (e.g. the NewFace region tints) does not need a rebuild:
    the baked PNG named in `info["albedo"]["file"]` is overwritten in place.
    Returns the number of materials re-baked.
    """
    import json
    from pathlib import Path
    d = Path(build_dir)
    mats = json.loads((d / "materials.json").read_text(encoding="utf-8"))
    n = 0
    for info in mats:
        alb = info.get("albedo") or {}
        if alb.get("kind") not in kinds or not alb.get("file"):
            continue
        tx = info.get("textures") or {}
        imgs = {k: Image.open(d / t["file"]) for k, t in tx.items() if t.get("file") and (d / t["file"]).is_file()}
        srgb = {k: bool(tx[k].get("srgb", True)) for k in imgs}
        baked = bake(info, imgs, srgb)
        if baked is None:
            continue
        baked[0].save(d / alb["file"])
        n += 1
    if n:  # the build's look changed: its WebUI thumbnail is now stale (serve.thumb_url)
        (d / "materials.json").touch()
    return n


def main(argv=None):
    import argparse
    from .paths import EXPORT_DIR
    ap = argparse.ArgumentParser(description="Re-bake character albedo PNGs of existing builds in place.")
    ap.add_argument("prefabs", nargs="*", help="build names (default: every build)")
    ap.add_argument("--kind", nargs="+", default=["face"], help="albedo kinds to re-bake (face, eye, hair, dye, standard, eyebrow)")
    a = ap.parse_args(argv)
    root = EXPORT_DIR / "characters"
    dirs = [root / p for p in a.prefabs] if a.prefabs else sorted(p.parent for p in root.glob("*/materials.json"))
    total = 0
    for d in dirs:
        total += rebake(d, tuple(a.kind))
    print(f"re-baked {total} materials in {len(dirs)} builds ({', '.join(a.kind)})")


if __name__ == "__main__":
    main()
