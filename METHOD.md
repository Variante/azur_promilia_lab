# Method

How the lab turns the installed Azur Promilia client into named, browsable
assets, what each step proves, and what is still open. Setup and the WebUI are
in `README.md`; per-route detail lives in each module's docstring.

Ground rules: index first; tie every claim to bytes of the installed build
(an ordered bone-hash list, a count equal to another table's length, a pool
index, an FNV hash); a name match or ordering only breaks ties; what cannot be
proven stays unnamed and is counted in the tool's report.

## 1. Setup

Python 3.12 with `UnityPy` 1.25, `pycryptodome`, `numpy`, `Pillow`.
Machine paths come from: environment variable (`AZUR_GAME_ROOT`,
`ANIMESTUDIO_CLI`, `AZURLAB_VGMSTREAM`) > git-ignored `azurlab.local.json`
(written by `python -m azurlab.paths`) > defaults in `azurlab/paths.py`
(tools under the git-ignored `tools\`). `--game-root` accepts the install
folder or a parent up to two levels above `AzurPromilia_Data`.
AnimeStudio (FBX route only), checked 2026-12-13: `--version` =
`1.1.0+a14566c`, one commit behind the fork's `a873f9f` (an OBJ-only change);
`--game AzurPromiliaCBT2` forces Unity 2022.3.62f3, matching
`azurlab.crypto.UNITY_VERSION`.

## 2. Pipeline

Run from the repo root, in this order. Outputs go to `exports\`, indexes to
`data\`, run reports to `reports\` (all git-ignored).

| Step | Command | What it produces / proves |
| --- | --- | --- |
| Index | `python -m azurlab.index --jobs 12` (+ `--packages static_package`) | every UnityFS archive, CAB, container and object -> `data\index.sqlite` (~40 min first time, incremental after a patch) |
| Shader names | `python -m azurlab.shaders` | Shader names from `m_ParsedForm` -> `shader_names` |
| Raw kinds | `python -m azurlab.raw_classify` | magic-based kinds of raw_* files -> `data\raw_index.sqlite` |
| Manifests | `python -m azurlab.manifest --db` | every asset id -> bundle, `.r` file, byte range; default/static paths -> `data\manifest.sqlite` |
| Raw names | `python -m azurlab.refpaths`, `azurlab.scenes`, `azurlab.poolpaths` | names for raw_* assets (see section 5) |
| Raw decode | `python -m azurlab.extract --out exports\raw` | tables, text, Lua, JSON, proto, nav, audio, video + `report.json` |
| Audio | `python -m azurlab.wwise`, `azurlab.audiotext` | Wwise media id -> event/bank; event line text and speaker |
| Characters | `python -m azurlab.creatures`, `azurlab.build_all --jobs 8` | prefab -> Part join; every prefab -> skinned glTF (~25 min) |
| Images | `python -m azurlab.images --jobs 12` | every Texture2D/Sprite -> PNG + `data\images.sqlite` |
| Browse | `python -m azurlab.serve` | WebUI at http://127.0.0.1:8790/; makes missing or stale Characters thumbnails in the background with headless Edge (`--no-auto-thumbs` to skip; `azurlab.thumbs` runs it by hand) |

Single-item tools: `azurlab.character <prefab>` (one build),
`azurlab.anim states <prefab>`, `azurlab.albedo [prefab..] --kind face`
(re-bake in place), `azurlab.gltf_check <gltf>`, `azurlab.export
unitypy|fbx <regex>`, `azurlab.query stats|find|tree`, `azurlab.shaderprog
<shader> --pass .. --stage ..` (DXBC disassembly), `azurlab.luac53 <chunk>`.

## 3. Module map

| Module | Role |
| --- | --- |
| `paths` | per-machine paths; `python -m azurlab.paths` sets and checks them |
| `crypto`, `unityfs`, `vfs` | UnityCN key and signature; split concatenated UnityFS; enumerate both layers |
| `index`, `query`, `shaders`, `raw_classify` | SQLite index and queries over it |
| `manifest`, `refpaths`, `scenes`, `poolpaths` | asset id -> path, by four independent routes |
| `formats`, `extract`, `luac53` | raw payload readers and the content-routed extractor |
| `wwise`, `audiotext` | Wwise HIRC walk; event tags and line text |
| `export` | lazy index-backed UnityPy environment; UnityPy and AnimeStudio exports |
| `character`, `creatures`, `build_all`, `gltf_check` | Part assembler -> glTF; prefab -> Part join; batch build; validator |
| `albedo`, `shaderprog` | shader-derived base colour bake; shader blob / DXBC reader |
| `anim`, `physics` | animator states and clip decoder; MagicaCloth assets -> `physics.json` |
| `images`, `thumbs`, `logo` | 2D export; gallery thumbnails; WebUI logo |
| `serve`, `webui/` | the local browser |

## 4. The installed client

* Unity **2022.3.62f3** IL2CPP, custom render pipeline **Lens**, asset
  delivery **YooAsset 2.3.1**. Five packages, each in two layers: `builtin`
  (`StreamingAssets\.res`, manifest 2868078) and `patch` (`.res\..\BundleFiles`,
  manifest 3403586, newer; overrides matched by bundle name).
* `default_package` (~55 GiB) holds UnityFS AssetBundles; `raw_streaming`
  (~40 GiB: Wwise, CRI video, world cells), `raw_nostreaming`, `raw_base` and
  `static_package` hold the rest.
* Every payload is `<random>.r`, often **several UnityFS archives
  concatenated**. Archives are LZ4HC + **UnityCN**: key
  `z4l23bh5#35h&321` (hint from AnimeStudio's CBT2 support), proven per
  archive because the CN signature decrypts to Manjuu's `#$manjuuunity*!@`.
* Bundles have no usable dependency list (SBP leaves it empty). The real
  graph is the serialized-file externals (`CAB-<hash>`); its closure explodes
  through shared `d_sh_` bundles (one rock prefab: 808 archives), so exports
  load a CAB only when a reference is dereferenced (the same rock: 10).
  A `d_sh_` bundle is named after one member: never infer its content from
  the name.
* Index of the current build: 0 archive errors; builtin 375,720 + patch
  148,964 archives (121,670 of them replace a builtin bundle).

## 5. Naming every asset

The YooAsset manifest stores no paths: an asset is a number. Four routes name
them; each reads only the install plus the previous step's database.

1. **Manifest order** (`manifest`). Names are packed base-38 strings; ids are
   allocated in sorted path order (builtin default: 405,707 paths, 0 order
   inversions), so sorted ids pair with sorted container paths. Covers
   default/static: 405,707/406,042 builtin, 432,855/433,190 patch; the rest
   are 334 ambiguous shader variants and one absent bundle. Bundle GUIDs are
   not a hash of the name.
2. **CN path list** (`refpaths`). Raw ids are a constant shift of the public
   CN list's ids per range (hint source: github.com/X-Zero-L/AzurPromiliaData).
3. **Scene bytes** (`scenes`). The PC StreamingScene block is joined to its
   scene by collider and tile counts equal to the scene config's list lengths.
4. **String pool** (`poolpaths`, authoritative). `Config/VString/vstring.bytes`
   is the client's string pool and string number N is the path of asset id N.
   Result: **all 464,260 patch and 437,118 builtin ids named**. Routes 1-3
   agree with it everywhere except platform folders (CN `Android` vs PC
   `Windows`) and one reference shift, now fixed.

**Raw decoding** (`extract`): MMap tables, XOR 0x40 payloads (JSON, Lua with
RSA signature check, protobuf), task graphs, nav graphs, Wwise `AKPK`, CRI
`CRID`; anything else is copied as `.bin`. Table text cells are keys into the
language tables (`row << 32 | column << 8 | element`). 499 of 2,264 tables
are **schema-only** (header rows, no data). That is how the client ships them:
the public CN 1.0.1 and JP 1.0.2 dumps have the same empty tables. Fishing is
the clearest case: icons, animations and `fish_group` ship, but `fish`,
`fish_rod`, `fish_bait` and the fish ids they reference are empty.

**Audio**: a Wwise short id is FNV-1 of the lower-cased name, and every name
is a pool string, so all 6,851 banks are named. `SoundbanksInfo.bytes` is the
event table (95,578 of 95,583 ids equal the hash of their name). The HIRC walk
reaches 68,926 of 68,930 streamed `.wem` from a named event.

## 6. Characters

**Assembly.** A Part asset carries its mesh, material and a rest-skeleton slice
(`bones[]` with `boneHash`). A character prefab names its Parts in
`BiologyAvatar.avatarPartMap`; the join is proven because each renderer's bone
list equals the Part's `useBoneHashes` in order (940 prefabs, 4,010 of 4,036
renderers `binding`, 23 `binding_differs`, 3 `part_missing`). Bone lists are
unioned by hash; rigid one-bone meshes are still skinned so they follow the
head. Skin recipes (`MeshRecipe`) add per-renderer dye colours and texture
overrides; `colorType` 17 groups are an alternative crystal look, skipped by
default and built with `--variant starcolor`. The client recolours that crystal
per kibo from table `pet_color` (15 schemes; `pet.petColorParam` draws
1001..1015 at equal weight) in C# (`C_BiologyAvatar.SetStarColor`, not readable
offline). The viewer's Scheme picker maps columns to Crystal properties by name
only (`conditional`): `configId`→`_InnerTex1`, `colorRgb1/2`→
`_Layer1GradualColor1/2`, `colorHsv`→`_InnerTex1Hue/Saturation/Value`,
`FlowHsv`→`_FlowColor`, `tintColor/tintRange/rimPower`→`_TintColor/_TintRange/
_RimPower`; cells are `r|g|b|a|exposure` (sRGB bytes, linear × 2^exposure).

**Colour.** Lens textures are data, not colours (dye masks, hair gradients).
`azurlab/albedo.py` bakes the base colour from formulas read in the shipped
DXBC: hair gradient and AO; four dye layers plus the skin layer on cloth;
face regions from `_ILMMap.z` (skin tint only on skin, so eye whites stay
white; region 1 is the eyelash strip, recoloured from `_DyeingColorAMin/Max`,
else the lashes stay white); eye iris lerps; eyebrow tint. The viewer adds a port of the toon
lighting, the Eyes pass (night tint and the two view-rotated highlight
layers), the Hair pass (ramp overlay, paint highlight, matcap and back rims),
the effect shaders (`Effect/Common`, `Effect/Crystal`), the game's
ACES + grading LUT tone path and bloom (each documented where it is
implemented in `webui/app.js`). Three traps: game normal maps are two-channel
(rebuild z); HDR-flagged material colours are already linear; and day is
`_DayNightValue = 1` (the Eyes pass is neutral only at 1), so 0 selects each
layer's cool night ramp row and turned kibo bodies mauve.

**Light level.** Scene directional lights do carry levels (`Sun` mostly
colour (1, .86, .86) × 3.38, `MainLight_Timeline` × 1–2.5, `Moon` × 0.001–1),
but the character passes (Standard, Eyes) never scale diffuse colour by them:
the only main-light term is `1 + 0.2·min(L, normalize(L)·_MainLightColorLimit·k)`
(k = ILM alpha, 1 on skin), so the level moves diffuse colour by at most
0.2·limit per channel and not at all once |L| exceeds limit·k (every scene sun
at limit 1). Only the rim (`_RimMainLightRatio` > 0, mostly 0.2 or 0.7, on
over half the exported Standard materials) and the
unported specular/wet terms read the raw light. `_MainLightColorLimit` and any
runtime exposure are globals set in code (the common volume overrides only
contrast and shadows/midtones/highlights), so the viewer uses limit 1 and white
light. Its Day and Light toolbar sliders (ramp row, pre-tonemap exposure) are
viewing aids. Dark saturated materials (e.g. 108001's crimson hair and boots)
sit low on the ACES curve and read darker than the game's art; Light ≈ 1.5 is
closer. Thumbnails always use the defaults.

**Shadow proxies** (`*_shadowproxy_*`) use a shadow-caster-only shader: the
viewer renders them into the shadow map only.

**Animation** (`azurlab/anim.py`). `unit.json` `animatorConfig` names a
PlayableConfig whose clip groups are the states. Clips bind by CRC32 of the
bone path, so Part skeletons take them directly; Euler curves keep their own
rotation order. Two rules keep clothes on the body:
* a part-layer clip (`.../Cloth/01_cloth_006/...`) plays only when the build
  wears that Part;
* outfits (`pre_*_t1`) borrow the base unit's animator, which never drives the
  outfit's skirt bones, so the skirt rode rigidly on `Spine` into the thighs.
  Their own clips under `Animation/Cinematic/<id>_t1/Base/` (22 of 23 outfits)
  animate those bones and are listed first. No `_t1` Part has a MagicaCloth
  asset, so there is no physics to fall back on.

**Physics** (`azurlab/physics.py`, `webui/app.js` `BonePhysics`). Hero Parts
ship MagicaCloth v1/v2 component copies (bone chains, per-depth parameters,
colliders) that bind by CRC32 of the Transform name. The viewer runs a small
position-based solver at 90 Hz over them. It is an approximation, not the
Magica solver; several terms follow the Magica docs rather than its bytes
(`conditional`). Much pass-through is authored: 98 of 202 chains list no
colliders.

**FBX route.** `azurlab.export fbx` runs AnimeStudio with a CAB map; it cannot
assemble Parts, so use `azurlab.character` for characters.

## 7. Open questions

1. GI probe tile body: SH layout after the 32-byte header.
2. Wwise: the 16-byte switch records of SoundbanksInfo; 4 streamed `.wem`
   reached by no event.
3. HybridCLR hot-update DLLs: decrypted natively, out of reach offline.
4. Recipe items that reach no declared renderer (partType 0): runtime target
   unknown.
5. Character shading ported: Standard (diffuse/rim), Eyes, Hair. Not yet:
   NewFace (SDF face shadow, blusher/makeup), Eyebrow, the Standard matcap
   and specular/wet terms, outlines.
6. MagicaCloth2 capsule `length`: end-sphere distance or total length? Some
   head capsules swallow the side bangs under the first reading; neither
   reading is proven (the solver is native code).
7. Whether the runtime tone curve is the shader's ACES or the volume's GT
   curve baked on the CPU (the viewer offers both).
