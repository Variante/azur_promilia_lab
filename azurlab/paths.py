"""Locations of the installed client, the external tools and this lab's outputs.

Each location is resolved in this order, first hit wins:

1. an environment variable (``AZUR_GAME_ROOT``, ``ANIMESTUDIO_CLI``,
   ``AZURLAB_VGMSTREAM``);
2. ``azurlab.local.json`` at the lab root (git-ignored, per machine), written by
   ``python -m azurlab.paths --game-root <folder>`` (also ``--animestudio``,
   ``--vgmstream``);
3. the built-in default (the author's layout).

The game root is the folder that holds ``AzurPromilia_Data`` (next to
``AzurPromilia.exe``).  ``--game-root`` also accepts a parent folder such as the
launcher's install directory and finds ``AzurPromilia_Data`` up to two levels
below it.  ``python -m azurlab.paths`` prints what is in effect and checks it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

LAB_ROOT = Path(__file__).resolve().parent.parent
LOCAL_CONFIG = LAB_ROOT / "azurlab.local.json"

DEFAULTS = {
    "game_root": r"D:\AzurPromilia\AzurPromilia_Game",
    "animestudio": str(LAB_ROOT / "tools" / "AnimeStudio" / "AnimeStudio.CLI.exe"),
    "vgmstream": str(LAB_ROOT / "tools" / "vgmstream" / "vgmstream-cli.exe"),
}
ENV = {"game_root": "AZUR_GAME_ROOT", "animestudio": "ANIMESTUDIO_CLI", "vgmstream": "AZURLAB_VGMSTREAM"}


def _local() -> dict:
    try:
        return json.loads(LOCAL_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def setting(key: str) -> tuple[Path, str]:
    """(path, source) for one configurable location; source is env/local/default."""
    if os.environ.get(ENV[key]):
        return Path(os.environ[ENV[key]]), "env " + ENV[key]
    v = _local().get(key)
    if v:
        return Path(v), LOCAL_CONFIG.name
    return Path(DEFAULTS[key]), "default"


def find_game_root(folder) -> Path | None:
    """The folder holding ``AzurPromilia_Data`` at or up to two levels below `folder`."""
    folder = Path(folder)
    if (folder / "AzurPromilia_Data").is_dir():
        return folder
    for pattern in ("*/AzurPromilia_Data", "*/*/AzurPromilia_Data"):
        hit = sorted(p.parent for p in folder.glob(pattern) if p.is_dir())
        if hit:
            return hit[0]
    return None


GAME_ROOT = setting("game_root")[0]
DATA_DIR = GAME_ROOT / "AzurPromilia_Data"

# Two YooAsset roots.  The `.res` folder directly under AzurPromilia_Data is the
# downloaded/patch cache (YooAsset CacheFileSystem: <package>/BundleFiles,
# ManifestFiles), and it carries the *newer* manifest version.  The
# StreamingAssets copy is the build-in (shipped) package set.
LAYERS = {
    "patch": DATA_DIR / ".res",
    "builtin": DATA_DIR / "StreamingAssets" / ".res",
}
PACKAGES = (
    "default_package",
    "raw_base_package",
    "raw_nostreaming_package",
    "raw_streaming_package",
    "static_package",
)

INDEX_DB = LAB_ROOT / "data" / "index.sqlite"
EXPORT_DIR = LAB_ROOT / "exports"
REPORT_DIR = LAB_ROOT / "reports"

ANIMESTUDIO_CLI = setting("animestudio")[0]
VGMSTREAM = setting("vgmstream")[0]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Show or set where the game install and external tools are.")
    ap.add_argument("--game-root", help="game install folder (or a parent of it); saved to azurlab.local.json")
    ap.add_argument("--animestudio", help="path to AnimeStudio.CLI.exe")
    ap.add_argument("--vgmstream", help="path to vgmstream-cli.exe")
    a = ap.parse_args(argv)
    cfg, changed = _local(), False
    if a.game_root:
        root = find_game_root(a.game_root)
        if root is None:
            ap.error(f"no AzurPromilia_Data under {a.game_root}")
        cfg["game_root"], changed = str(root.resolve()), True
    for key in ("animestudio", "vgmstream"):
        v = getattr(a, key)
        if v:
            if not Path(v).is_file():
                ap.error(f"{key}: no file at {v}")
            cfg[key], changed = str(Path(v).resolve()), True
    if changed:
        LOCAL_CONFIG.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        print(f"saved {LOCAL_CONFIG}")
    ok = True
    for key in ("game_root", "animestudio", "vgmstream"):
        p, src = setting(key)
        good = (p / "AzurPromilia_Data").is_dir() if key == "game_root" else p.is_file()
        ok &= good or key != "game_root"
        print(f"{key:12} {'ok     ' if good else 'MISSING'} {p}  ({src})")
    if (p := setting("game_root")[0] / "AzurPromilia_Data").is_dir():
        for name, layer in (("patch", p / ".res"), ("builtin", p / "StreamingAssets" / ".res")):
            print(f"  layer {name:8} {'ok     ' if layer.is_dir() else 'MISSING'} {layer}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
