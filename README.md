# Azur Promilia Lab

Browse the assets of your local Azur Promilia (PC) install offline. The lab
decrypts and indexes the game files, gives every asset its real path, rebuilds
characters as animated 3D models, and shows characters, images, audio and
tables in a local web page.

![Characters: a hero rebuilt from its parts, playing its own idle animation](res/characters.png)

> [!CAUTION]
> Unofficial community project, not affiliated with or endorsed by the game's
> developers or publishers. Use a legally obtained client and do not
> redistribute game content. Much of the work was done with LLM assistance;
> verify it against the original data. Provided **AS IS**, without warranty or
> promise of support.

## Setup

**1. Install the requirements**

| Need | Version used | Notes |
| --- | --- | --- |
| Windows | 10 / 11 | |
| Python | 3.12 | `pip install UnityPy==1.25.0 pycryptodome numpy pillow` |
| Azur Promilia client | CBT2 (Unity 2022.3.62f3) | your own install |
| Free disk | ~100 GiB | for the index and exports |
| [vgmstream](https://github.com/vgmstream/vgmstream) (optional) | r2117 | plays audio in the WebUI |
| [AnimeStudio](https://github.com/Variante/AnimeStudio) (optional) | 1.1.0 (`a14566c`) | only for FBX export |

**2. Tell the lab where things are**

```bat
python -m azurlab.paths --game-root "D:\Games\AzurPromilia"
python -m azurlab.paths --vgmstream "C:\tools\vgmstream-cli.exe" --animestudio "C:\tools\AnimeStudio.CLI.exe"
python -m azurlab.paths
```

`--game-root` takes the folder that contains `AzurPromilia_Data` (or a folder up
to two levels above it). The last command shows the paths in use and checks
them. Settings are saved in `azurlab.local.json` (not committed). Without
settings, the lab looks for the game in `D:\AzurPromilia\AzurPromilia_Game` and
for the tools in its own `tools\` folder.

**3. Build** (run from the lab root, in this order)

```bat
python -m azurlab.index --jobs 12      :: decrypt and index the game (~40 min)
python -m azurlab.manifest --db        :: read the asset manifests
python -m azurlab.refpaths             :: name assets, step 1
python -m azurlab.scenes               :: name assets, step 2
python -m azurlab.poolpaths            :: name every asset from the game's string pool
python -m azurlab.build_all            :: build every character model
```

After a game update, run `azurlab.index` again; it only reads changed files.

**4. Open the WebUI**

```bat
python -m azurlab.serve --port 8790    :: then open http://127.0.0.1:8790/
```

## WebUI

| Page | What it shows |
| --- | --- |
| Overview | the installed build and how much has been recovered |
| Characters | every character, outfit, pet, enemy and NPC as a 3D model with the game's shading and animations; Day picks the day or night toon ramp and Light sets exposure |
| Images | every texture and sprite, by game path |
| Audio | voice and sound, by event name, with subtitle text when the game has it; pick an event to play its media |
| Tables | the game's config tables |

**Theme** switches between *Atlas* (light) and *Starsea* (dark); `?theme=atlas`
or `?theme=starsea` in the URL picks one. **Developer** shows the extraction
reports and low-level tools.

| Overview | Images |
| --- | --- |
| ![Overview](res/overview.png) | ![Images](res/images.png) |
| **Audio** | **Tables** |
| ![Audio](res/audio.png) | ![Tables](res/tables.png) |

## How it works

[METHOD.md](METHOD.md) explains each step, what it proves and what is still
unknown. It is also on the WebUI's Method page.

## Acknowledgements

[UnityPy](https://github.com/K0lb3/UnityPy),
[AnimeStudio](https://github.com/Escartem/AnimeStudio) (via the
[Variante fork](https://github.com/Variante/AnimeStudio)),
[vgmstream](https://github.com/vgmstream/vgmstream) and
[three.js](https://threejs.org/).
