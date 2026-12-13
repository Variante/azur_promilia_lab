"""Build every character prefab to glTF so the viewer never waits on a build.

    python -m azurlab.build_all [--jobs 8] [--force] [--like 1_01] [--list FILE] [--variant starcolor]

The prefab list is reports/prefab_parts.tsv (every Character/Prefab with a
resolved Part list).  Each prefab runs ``python -m azurlab.character <prefab>``
in its own process; a prefab whose glTF already exists is skipped unless
--force.  Results go to reports/build_all.tsv (prefab, status, seconds,
error tail) so failures can be re-run alone.  `--list` takes prefab names
from a file (one per line); `--variant` builds the recipe's alternative look
into `<prefab>__<variant>` (see azurlab.character VARIANT_COLOR_TYPES).
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

LAB_ROOT = Path(__file__).resolve().parents[1]
REPORTS = LAB_ROOT / "reports"
CHAR_DIR = LAB_ROOT / "exports" / "characters"


def prefabs(like: str | None = None) -> list[str]:
    with open(REPORTS / "prefab_parts.tsv", encoding="utf-8", newline="") as f:
        names = sorted({r["prefab"] for r in csv.DictReader(f, delimiter="\t")})
    return [n for n in names if not like or like in n]


def built(name: str, variant: str | None = None) -> bool:
    d = f"{name}__{variant}" if variant else name
    return (CHAR_DIR / d / f"{name}.gltf").is_file()


def run_one(name: str, variant: str | None = None) -> tuple[str, str, float, str]:
    t = time.time()
    p = subprocess.run([sys.executable, "-m", "azurlab.character", name, *(["--variant", variant] if variant else [])],
                       cwd=LAB_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = p.returncode == 0 and built(name, variant)
    tail = [] if ok else (p.stderr or p.stdout).strip().splitlines()[-1:]
    return name, "ok" if ok else "failed", time.time() - t, (tail[0] if tail else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--like")
    ap.add_argument("--list", type=Path, help="file of prefab names, one per line")
    ap.add_argument("--variant")
    a = ap.parse_args(argv)
    names = ([n.strip() for n in a.list.read_text(encoding="utf-8").splitlines() if n.strip()]
             if a.list else prefabs(a.like))
    todo = [n for n in names if a.force or not built(n, a.variant)]
    print(f"{len(todo)} prefabs to build", flush=True)
    rows, t0 = [], time.time()
    with ThreadPoolExecutor(a.jobs) as ex:
        for i, fut in enumerate(as_completed([ex.submit(run_one, n, a.variant) for n in todo]), 1):
            rows.append(fut.result())
            if i % 20 == 0 or i == len(todo):
                bad = sum(r[1] != "ok" for r in rows)
                print(f"{i}/{len(todo)} built, {bad} failed, {time.time() - t0:.0f} s", flush=True)
    REPORTS.mkdir(exist_ok=True)
    with open(REPORTS / f"build_all{'_' + a.variant if a.variant else ''}.tsv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["prefab", "status", "seconds", "error"])
        w.writerows(sorted((n, s, f"{sec:.1f}", e) for n, s, sec, e in rows))
    print(f"done: {sum(r[1] == 'ok' for r in rows)}/{len(rows)} ok in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
