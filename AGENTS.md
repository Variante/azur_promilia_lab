Agent notes for this repo. The user-facing method, results and open questions
belong in `README.md`.

## Git Authorship

- Every commit created, amended, cherry-picked, or rebased by an agent must use
  `Variante <382086919@qq.com>` as its author. No other author name or email
  is allowed; do not rely on inherited Git configuration or preserved authors.
- Claude, Codex, Antigravity, and Gemini may be credited with `Co-authored-by`
  trailers. No other coauthors are allowed.
- Before committing, verify the effective author identity. Before pushing,
  verify the author and coauthor trailers of every commit being pushed and
  correct any violations first.
- The remote is `origin` = `https://github.com/Variante/azur_promilia_lab`.
  Commit locally in coherent topic bundles; push only when the user asks.

## Tracked versus local-only paths

| Path | State | Consequence for an agent |
| --- | --- | --- |
| `AGENTS.md`, `README.md`, `METHOD.md`, `res/` | tracked | the durable record; a conclusion survives only here or in a module docstring |
| `azurlab/` | tracked | readers, codecs, joins, builders, the server |
| `webui/` (incl. `webui/vendor/three`) | tracked | the local lab browser |
| `data/` | ignored | rebuildable indexes (`index.sqlite`, `raw_index.sqlite`, `manifest.sqlite`), caches, external clones |
| `exports/`, `reports/` | ignored | tool output; writing one does not commit it |
| `scratch/`, `tmp/` | ignored | disposable; may vanish between sessions |
| `tests/` | ignored, stays in place | the suite runs locally; it is not part of the repo |
| `CLAUDE.md` | ignored symlink to `AGENTS.md` | edit `AGENTS.md` |

Because `reports/` and `data/` are not tracked, "move it to a report" removes a
fact from the repository. Changing counts go to `reports/`; the durable
interpretation, and any conclusion a later session must not re-derive, stays in
`METHOD.md` or the owning module docstring. Never cite a `reports/`, `data/`,
`scratch/` or `tmp/` path as the sole evidence for a documented conclusion.

Nothing decoded from the game is committed: assets, tables, audio, models and
extracted text stay under the ignored roots.

### What gets tracked

Track a file only if it is reusable and general enough to explain the data.

| Tracked | Not tracked |
| --- | --- |
| format readers, decoders, codecs, joins | whatever a tool run emits |
| tools that sweep or audit an installed build | generated exports, reports, indexes |
| contracts documenting a data structure | tests, trials, probes, run output |
| README, AGENTS.md, webui sources | anything regenerated, not reviewed |

- A tool is reusable; its output is not.
- New per-build constant blocks (keys, manifest versions, id-shift tables,
  offsets) go into a reviewed contract JSON under `azurlab/contracts/` that the
  module loads, not into a module whose body is mostly pinned values. Keep the
  algorithm in code. A contract pins one build: check it against the installed
  build before trusting it, and regenerate it after a client update rather than
  carrying values over.
- A script that cannot run against a future build without a rewrite belongs in
  `scratch/`, not `azurlab/`.

## Evidence rules

- Every claim is anchored to bytes of the installed client
  (`D:\AzurPromilia\AzurPromilia_Game`, layers `builtin` and `patch`). A join
  is proven by byte equality: an ordered bone-hash list, a count that equals
  another table's length, a string-pool index, an FNV hash.
- A name match, an order, a size or a proximity argument is a tie-break only,
  never the sole evidence, and never removes the last candidate.
- Constants come from the game's assets or binaries, not from fits.
- Fail closed: what cannot be proven stays unnamed, unmatched or raw, and is
  counted in the tool's report (unnamed scene tiles, unmatched recipe items,
  `binding_differs` renderers). Do not paper over a failed parse with
  try/except; correct the layout.
- Online sources (the public CN asset-path list, the Lua dumper, mod repos) are
  hints. Use them only after the PC client's own bytes confirm them, and record
  which source supplied which hint.
- Record what a proof covers with this vocabulary where it helps:
  `exact`, `direct`, `structuralOnly`, `conditional`, `unresolved`.

## Documentation

- `README.md` is the short user-facing entry point: what the lab is, a
  screenshot gallery (`res/`), quick start and WebUI pages. Keep it short.
- `METHOD.md` is the method: setup, pipeline order, what each step proves,
  results and open questions (the WebUI Method page serves it). Keep it concise; replace superseded conclusions
  instead of appending chronology, and do not add dated snapshot files.
- Each module docstring states what it reads, what it proves, its evidence
  tier, and what it does not prove. Per-route detail lives there, not in the
  method doc.
- Update the METHOD.md layout table and quick start when a module or command is
  added, and its open questions when one is answered.

## Running

- The tooling is stdlib plus `UnityPy`, `numpy`, `pycryptodome`, `Pillow` and
  (only for the proto route) `protobuf`; `vgmstream-cli` is an external tool.
  Add a dependency only when a task requires it.
- Run entry points as `python -m azurlab.<module>` from the repo root.
- Pipeline order matters: `azurlab.index` → `azurlab.manifest --db` →
  `azurlab.refpaths` → `azurlab.scenes` → `azurlab.poolpaths`, then
  `azurlab.extract`, `azurlab.creatures`, `azurlab.wwise`.
- Long sweeps (index, extract, creatures, wwise) run serially with a generous
  timeout; wait for them instead of polling. Check free space on `E:` and `D:`
  at long-build boundaries and prune superseded exports, failed runs and
  caches that no report references.
- Before starting the WebUI, check whether `http://127.0.0.1:8790/` is already
  served and reuse it. Do not start a second server unless asked.
- External tools (AnimeStudio CLI, vgmstream) live in the git-ignored `tools/`
  folder or wherever `python -m azurlab.paths` points; the lab uses them
  read-only and never modifies them.

## Scratch and tests

- Experiments go to `scratch/<topic>/<task>/`, disposable intermediates to
  `tmp/<topic>/<run>/`; keep both roots free of loose files. Promote a reusable
  helper into `azurlab/` with a docstring and a METHOD.md entry, otherwise delete
  it after use.
- Tests live in `tests/`, use stdlib `unittest`, and run by module path
  (`python -m unittest tests.test_formats`). Keep fixtures small and in-repo;
  a test never reads the installed game or a generated export, and never
  asserts that one installed build is the valid one.

## Out of scope

- Network protocol, server or account interaction.
- **Frida is prohibited**, as is any other injector or runtime instrumentation
  of the game. HybridCLR hotfix DLLs stay parked: they are decrypted natively,
  and runtime dumping is not an option here.

## Progress reports

When asked how far extraction has progressed, keep it short: lead with the
current position (assets named, raw payloads decoded, schemas understood,
models/audio reproduced), give a small table of current report counts, name
the few families that hold the remaining work, and end with the next steps.
Do not describe partial framing as a complete schema.
