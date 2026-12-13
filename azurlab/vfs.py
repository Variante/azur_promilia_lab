"""Discover YooAsset package files across the patch and built-in layers.

Layout observed on the installed client:

* built-in  `StreamingAssets/.res/<package>/` - flat: `<guid>.r` payloads plus
  `00_<package>_<ver>.bytes|.hash|.version`, `BuildinCatalog.json|.bytes`.
* patch     `.res/<package>/BundleFiles/<guid>.r` and
  `.res/<package>/ManifestFiles/00_<package>_<ver>.bytes|.hash`.

File names are random 21-22 char ids and never repeat across layers, so the
override relation (patch replaces built-in) is only visible through the
bundle names stored inside the archives (see index.py `bundle_best`).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .paths import LAYERS, PACKAGES

MANIFEST_RE = re.compile(r"^00_(?P<pkg>.+)_(?P<ver>\d+)\.bytes$")


@dataclass(frozen=True)
class PackageFile:
    layer: str
    package: str
    path: Path
    relpath: str
    size: int
    mtime: float


def payload_dir(layer: str, package: str) -> Path:
    root = LAYERS[layer] / package
    sub = root / "BundleFiles"
    return sub if sub.is_dir() else root


def manifest_files(layer: str, package: str) -> list[tuple[int, Path]]:
    root = LAYERS[layer] / package
    out = []
    for d in (root / "ManifestFiles", root):
        if not d.is_dir():
            continue
        with os.scandir(d) as it:
            for e in it:
                m = MANIFEST_RE.match(e.name)
                if m and e.is_file():
                    out.append((int(m["ver"]), Path(e.path)))
    return sorted(out)


def iter_payloads(layers=None, packages=None) -> Iterator[PackageFile]:
    """Yield every `.r` payload (os.scandir; huge folders make `ls` slow)."""
    for layer in layers or LAYERS:
        for pkg in packages or PACKAGES:
            d = payload_dir(layer, pkg)
            if not d.is_dir():
                continue
            base = LAYERS[layer]
            with os.scandir(d) as it:
                for e in it:
                    if not e.name.endswith(".r") or not e.is_file():
                        continue
                    st = e.stat()
                    p = Path(e.path)
                    yield PackageFile(layer, pkg, p, p.relative_to(base).as_posix(), st.st_size, st.st_mtime)
