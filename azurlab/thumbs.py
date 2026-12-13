"""Make Characters-page thumbnails for every built prefab and look.

The thumbnail is the WebUI viewer's own render (the ported game shaders,
tone curve and bloom, idle clip playing), so this drives the running lab
server (`python -m azurlab.serve`) in a headless Edge: the page opened with
`?thumbs=run` walks `/api/thumbs/missing`, opens each model, snapshots the
canvas and posts it to `/api/thumbs`, which trims it and stores
`exports/thumbs/<name>.webp`.  A thumbnail older than its build's glTF counts
as missing, so after a rebuild this only redoes what changed.  The viewer
also captures a missing thumbnail whenever a model is opened by hand.

    python -m azurlab.thumbs [--server http://127.0.0.1:8790] [--edge PATH]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _get(server, path):
    with urllib.request.urlopen(server + path, timeout=30) as r:
        return json.load(r)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://127.0.0.1:8790")
    ap.add_argument("--edge", default=next((p for p in EDGE_CANDIDATES if os.path.isfile(p)), None))
    ap.add_argument("--angle", default="d3d11", help="WebGL backend: d3d11 (GPU) or swiftshader (CPU, slow)")
    ap.add_argument("--stall", type=int, default=300, help="give up after this many seconds without progress")
    a = ap.parse_args(argv)
    server = a.server.rstrip("/")
    try:
        todo = _get(server, "/api/thumbs/missing")["missing"]
    except OSError as e:
        sys.exit(f"lab server not reachable at {server} ({e}); start it with python -m azurlab.serve")
    if not todo:
        print("all thumbnails current")
        return 0
    if not a.edge:
        sys.exit("Microsoft Edge not found; pass --edge")
    print(f"{len(todo)} thumbnails to make")
    start = time.time()
    profile = tempfile.mkdtemp(prefix="azurlab_thumbs_")
    # headless Edge renders WebGL on the GPU through ANGLE/D3D11; swiftshader
    # is the CPU fallback for machines without one
    gl = [f"--use-angle={a.angle}"] + (["--enable-unsafe-swiftshader"] if a.angle == "swiftshader" else ["--enable-gpu"])
    p = subprocess.Popen([a.edge, "--headless=new", *gl,
                          "--window-size=1600,1000", f"--user-data-dir={profile}", "--no-first-run",
                          f"{server}/?thumbs=run#characters"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    left, last = len(todo), time.time()
    try:
        while True:
            time.sleep(5)
            st = _get(server, "/api/thumbs/status")
            n = len(_get(server, "/api/thumbs/missing")["missing"])
            if n != left:
                left, last = n, time.time()
                print(f"  {len(todo) - n}/{len(todo)} done", flush=True)
            if (st.get("done") or 0) > start:
                break
            if p.poll() is not None:
                print("Edge exited early", file=sys.stderr)
                break
            if time.time() - last > a.stall:
                print(f"no progress for {a.stall} s, stopping", file=sys.stderr)
                break
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
        shutil.rmtree(profile, ignore_errors=True)
    print(f"{len(todo) - left} made, {left} still missing, {time.time() - start:.0f} s")
    return 0 if not left else 1


if __name__ == "__main__":
    sys.exit(main())
