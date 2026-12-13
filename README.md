# TPHD Launcher

Portable one-folder setup + build UI that turns an extracted Wii U dump of
**Twilight Princess HD** into a native Switch homebrew (`.nro`), using the bundled
[TPHD4Switch](https://github.com/supremeowl/TPHD4Switch) recompilation source
(a fork of SwitchWakerHD, itself a fork of ZeldaWWHDRecomp).

Double-click **`Launch-TPHD.bat`**. No system Python, devkitPro or admin rights needed —
everything is downloaded into this folder or the work folder (below).

## What you need

- Windows 10/11 64-bit
- ~8 GB free disk (SD output alone is ~4.5 GB)
- Internet on the first run (~1.2 GB of downloads: Python, Pillow, Qt, MSYS2, devkitPro packages)
- Your own extracted Wii U dump folder (the one containing `code\`, `content\`, `meta\`)
  of Twilight Princess HD **Rev 2** (USA disc `000500001019E500`; the EU disc works too —
  its `Zelda.rpx` is byte-identical, see below)

## Phases

1. **Portable runtime** — embedded Python 3.11 + Pillow + PySide6 (Qt) inside `runtime\`,
   bootstrapped by `Launch-TPHD.ps1` before the window opens.
2. **Switch toolchain** — portable MSYS2 + devkitPro packages (`switch-dev deko3d uam …`)
   in the work folder. Skipped automatically if a devkitPro install is found
   (`<drive>:\devkitPro` or `$TPHD_DEVKITPRO`).
3. **Select & verify ROM** — pick the game folder; `code\Zelda.rpx` is SHA-256-checked.
4. **Prepare workspace** — the bundled `repo\` is copied to `<drive>:\TPHD-Launcher-Work`
   because the build breaks on paths containing spaces (this launcher folder may live anywhere).
5. **Recompile game code** — PowerPC → C via the repo's `make_sd.py` (a few minutes).
6. **Build Switch homebrew** — CMake/Make produces `tphd.nro` (longest step first time).
7. **Package SD folder** — copied to `output\sd\switch\tphd\` (`tphd.nro` + `game\`).
   Copy the contents of `output\sd\` to the SD card root.

The finished game runs on a modded Switch via hbmenu **title mode** (hold R on a game icon),
or in an emulator that can load `.nro` homebrew (see the note at the bottom).

## Folder layout

```
TPHD-Launcher\
  Launch-TPHD.bat        double-click entry point
  Launch-TPHD.ps1        portable-runtime bootstrap (Python/Pillow/Qt) -&gt; launcher.py
  launcher.py            the UI + build worker (PySide6)
  theme.qss              UI theme - edit to redesign (Qt stylesheet, CSS-like)
  LICENSE                Mozilla Public License 2.0
  assets\                UI artwork (bg.jpg, logo, plaque buttons, Triforce font)
  assets\music\          optional hyrule-field.mp3/.wav - looped during builds
  repo\                  bundled TPHD4Switch source (with the two patches below)
  runtime\               portable Python (created on first run)
  output\sd\             finished SD layout (created after a build)
<drive>:\TPHD-Launcher-Work\
  repo\                  working copy used for the build (increments kept between runs)
  msys64\  devkitPro\    portable toolchain (created on first run)
```

## Why the EU disc works

The launcher (and upstream TPHD4Switch) only supports one exact `Zelda.rpx` binary —
USA Rev 2, SHA-256 `28922198…b12a9` — because every hook in the recompilation is addressed
for that binary. The EU (AZAP01) disc ships the *identical* `Zelda.rpx`, and the check is by
hash, so EU dumps pass. A different revision's RPX would be rejected on purpose.

## Patches carried in the bundled `repo\` (vs upstream TPHD4Switch)

1. `runtime/src/platform/core_switch.cpp` — fall back to `CUR_PROCESS_HANDLE` when
   `envGetOwnProcessHandle()` is 0. Emulator NRO loaders omit that loader entry, which
   otherwise makes `svcMapProcessCodeMemory` fail at boot in emulators. No effect on hardware.
2. `tools/switch/make_sd.py` — `find_devkitpro_win()` honours `$TPHD_DEVKITPRO` first, so the
   portable toolchain in the work folder is found without writing to a drive root.

## Build music (optional)

`assets\music\hyrule-field.wav` is bundled: the Hyrule Field day theme extracted
from the dump's JAS sequences (`Z2BGM_FIELD_LINK_DAY` in `Z2SoundSeqs.arc` +
`Z2Sound.baa`) with [dolphinsf2](https://github.com/ogumaza/dolphinsf2) and rendered
with FluidSynth. It loops only while a build runs; the gold-speaker **Music** button
on the build page (and menu options row) toggles it. Replace the .wav with your own
`hyrule-field.mp3` (`.wma`/`.ogg`/`.m4a` also work) in `assets\music\` to change track.

## Emulator note

The newest suyu-main (v14.x) currently aborts inside its GPU code right after the game's
deko3d device creation. The older suyu build (`dev-0de49070e4`, 2024) loads the `.nro`
fine and reaches the title screen — if you test in an emulator, use that lineage.

## Troubleshooting

- **"not the supported binary"** — your dump is a different revision/region binary. See above.
- **Build fails with path errors** — the work folder must be spaceless; the launcher picks
  `<drive>:\TPHD-Launcher-Work` automatically. Don't move the *work* folder into a spaced path.
- **First run is slow** — shader compilation happens at runtime (on Switch or in the emulator);
  expect stutter/black textures on first visits to new areas, then it caches.
- **Details log** — expand "Details" in the UI; the port also writes
  `sdmc:/switch/tphd/logs/` next to the game on the SD card.
- Self-check without the UI: `Launch-TPHD.bat --self-test <rom-folder>`

## Credits

This launcher stands on other people's work:

- [TPHD4Switch](https://github.com/supremeowl/TPHD4Switch) by supremeowl: the Twilight Princess HD
  Switch recompilation bundled in `repo\` (a fork of SwitchWakerHD v1.0.0).
- [SwitchWakerHD](https://github.com/centollOS/SwitchWakerHD) by centollOS: the Switch port of
  Wind Waker HD the recompilation is forked from (deko3d renderer, Switch host, menus, build tools).
- [ZeldaWWHDRecomp](https://github.com/ZeldaWWHDRecomp/ZeldaWWHDRecomp) by Lukas S and contributors:
  the static recompiler and runtime everything is built on.
- [twilight-princess-hd-recomp](https://github.com/AsadSi/twilight-princess-hd-recomp) by AsadSi:
  the Twilight Princess HD support (OS, graphics, sound, file and amiibo calls) ported into TPHD4Switch.
- [Cemu](https://github.com/cemu-project/Cemu), devkitPro (incl. libnx and deko3d), MSYS2, Python,
  PySide6/Qt and Pillow — see `repo\THIRD_PARTY.md` for the recompilation's third-party components
  and their licenses.
- The bundled Hyrule Field theme was extracted from the game dump with
  [dolphinsf2](https://github.com/ogumaza/dolphinsf2) and rendered with FluidSynth.
- Launcher application, fullscreen UI design and artwork: Ormas12.

The Legend of Zelda: Twilight Princess HD is © Nintendo. This project is not affiliated with or endorsed by Nintendo.

## License

[MPL-2.0](LICENSE), like the projects it is based on. Third-party code keeps its own license
(see `repo\THIRD_PARTY.md`); the bundled TPHD4Switch source in `repo\` is likewise under MPL-2.0
(see `repo\LICENSE`).
