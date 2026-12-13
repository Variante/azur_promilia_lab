"""Rebuild the WebUI logo from the game: the badge on pre_1_01_700102's hard hat.

    python -m azurlab.logo

The badge (a chick over crossed hammers) is painted on the cloth diffuse
`tex_01_cloth_009_d__y0a3` of Part `1_01_cloth_009`; mesh UVs inside the
cut-out land on the hat crown.  The badge disc is found as the dark ring's
bounding circle inside a fixed search window, cut out round, and rotated
upright (-90 degrees: the texture stores it on its side).
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from .paths import EXPORT_DIR, LAB_ROOT

TEXTURE = "Arts/Character/Avatar/1/Mesh/Cloth/01/009/Texture/tex_01_cloth_009_d__y0a3.png"
WINDOW = (770, 1390, 970, 1590)  # 2048^2 texture pixels around the badge


def main():
    src = EXPORT_DIR / "images" / TEXTURE
    if not src.is_file():
        src = EXPORT_DIR / "characters" / "pre_1_01_700102" / "textures" / TEXTURE.rsplit("/", 1)[1]
    im = Image.open(src).convert("RGB")
    x0, y0, _, _ = WINDOW
    ys, xs = np.nonzero(np.asarray(im.crop(WINDOW), np.float32).sum(2) < 200)  # dark ring + field
    cx, cy, r = xs.mean() + x0, ys.mean() + y0, max(np.ptp(xs), np.ptp(ys)) / 2 + 1
    disc = im.crop((int(cx - r), int(cy - r), int(cx + r), int(cy + r))).resize((512, 512), Image.LANCZOS)
    mask = Image.new("L", (512, 512), 0)
    ImageDraw.Draw(mask).ellipse((2, 2, 509, 509), fill=255)
    disc = disc.convert("RGBA")
    disc.putalpha(mask)
    disc = disc.rotate(-90, Image.BICUBIC)
    out = LAB_ROOT / "webui"
    disc.resize((256, 256), Image.LANCZOS).save(out / "logo.png")
    disc.resize((64, 64), Image.LANCZOS).save(out / "favicon.png")
    print(f"{src.name}: badge centre ({cx:.0f}, {cy:.0f}) r {r:.0f} -> webui/logo.png, favicon.png")


if __name__ == "__main__":
    main()
