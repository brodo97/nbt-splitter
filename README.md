# Create Schematic Splitter

> Split big [Minecraft](https://www.minecraft.net) schematics from the [Create](https://modrinth.com/mod/create) mod into smaller files that fit a server's upload limit.

## What is this?

The **Create** mod lets you save a build as a **schematic** (a `.nbt` file) and print it with the Schematicannon. Many Minecraft servers cap the size of an uploaded schematic (for example **256 KB**), so large builds are rejected.

This tool takes one big `.nbt` schematic and cuts it **horizontally into stacked slices** (along the Y axis, from the bottom up). Each slice is a valid schematic on its own and stays under your size limit. You upload the slices and place them one on top of the other to rebuild the original.

- Example: a 566 KB schematic with a 256 KB limit becomes 3 files, each at most 256 KB.
- The number of parts is found automatically from the real compressed size of each file.
- After splitting, the tool re-reads the files and checks that no block, block entity or entity was lost or duplicated.
- Limit: **256 KB** by default, where **1 KB = 1024 bytes**. Works fully offline. No GUI.

## Disclaimer

This is an unofficial, fan-made tool. It is **not affiliated with, endorsed by, or associated with Mojang Studios, Microsoft, or the Create mod team**. "Minecraft" is a trademark of Mojang Studios / Microsoft. "Create" is a mod by the Create team. All names are used only to describe compatibility.

The software is provided as is (see the license). Always keep a copy of your original schematic and try the parts in a test world before using them on a real server.

## Layout

```
nbt-splitter/
├── input/    <- put your .nbt schematics here
├── output/   <- generated parts, one subfolder per schematic
│   └── tower/
│       ├── tower_01.nbt      (bottom)
│       ├── tower_02.nbt
│       ├── tower_03.nbt      (top)
│       └── manifest.json
├── tests/
└── main.py ...
```

The contents of `input/` and `output/` are ignored by git (only the folders are kept).

## Install

Python 3.11+ (tested with 3.12).

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt      # Windows: .venv\Scripts\pip
```

## Usage

```bash
python main.py split input/tower.nbt               # 256 KB limit -> output/tower/
python main.py split input/tower.nbt -l 200        # custom limit
python main.py split input/tower.nbt -o some/dir   # custom destination folder
python main.py split-all                           # every .nbt in input/
python main.py split input/tower.nbt --force       # overwrite a previous run
python main.py info input/tower.nbt                # analysis only
python main.py verify input/tower.nbt output/tower # re-check parts already generated
```

Exit codes: `0` ok, `1` error (no corrupted file is ever left on disk).

## Rebuilding in game

Every part keeps the **original X and Z size** and has a reduced height. Place the parts with the same X/Z origin, each raised by `y_offset` blocks (field in `manifest.json`; part `_01` is at 0).

`manifest.json` contains: original name and dimensions, configured limit, number of parts, name/size/original Y range of every part.

## Supported format

The "structure template" format used by Create:
`DataVersion`, `size`, `palette` (Name + Properties), `blocks` (`pos`, `state`, `nbt`), `entities` (`pos`, `blockPos`, `nbt`).
A real Create schematic was analyzed: root name `SchematicBlocks`, DataVersion 3955, only `DataVersion/size/palette/blocks`, gzip.

The parser is strict: missing/unknown tags in blocks, `palettes` (multiple palettes), states outside the palette, positions outside `size` or duplicated -> **explicit error**, no output.
Unknown top-level tags are copied unchanged into every part.

## Algorithm

1. Every candidate slice is really encoded and compressed: the limit is compared with the real file size.
2. If a single horizontal layer exceeds the limit on its own: clear error, nothing is written.
3. Greedy search with binary search -> minimum number of parts.
4. Balancing: partition into N parts weighted by each layer's compressed size; adopted only if every part meets the limit under real compression.
5. For each part: local Y coordinates, compacted palette with reassigned indices, block entities and entities assigned by position (Y shifted by `y_min`; `Pos`/`TileY` inside entity NBT and `x/y/z` of block entities are updated when present).
6. Same container as the original (gzip stays gzip, same header). Encoding the full range returns bytes identical to the original (tested on the reference file).

## Automatic checks (after every split)

Re-read from disk: limit respected by every file; strict parsing; DataVersion, root name, gzip and tag order identical; X/Z unchanged; contiguous Y ranges; compact palette without duplicates; no block lost/duplicated/invented; state (name + properties) and block-entity NBT identical; entities preserved with correct coordinates. **Logical reconstruction**: merging the parts equals the original. If anything fails, the generated files are deleted.

## Tests

```bash
.venv/bin/python -m pytest
```

Covers an optional real-world reference schematic (skipped if `input/reference.nbt` is absent), synthetic schematics (different block properties, block entities, entities, palettes from 3 to 300 entries, very uneven layers) and tests proving the validator detects lost/duplicated blocks, wrong coordinates, lost entities, changed states, wrong DataVersion and exceeded limits.

## Compatibility limitations (please read)

- **Not tested inside Minecraft/Create** (cannot be run here). "Compatible" means: same structure, tags, types, DataVersion and gzip as the original. Try one part in game before using all of them.
- **Vertical split only.** If a single layer exceeds the limit, the program stops (no horizontal splitting).
- **Position references inside block entities** (e.g. belts, kinetic networks, linked blocks) are not modified. A link that crosses two parts breaks; the program warns when it finds `X/Y/Z` sub-tags. Check belts and kinetic networks that straddle a cut in game.
- Parts are independent schematics: Create loads them one at a time; place each part by hand using the manifest offset.
- Entities: the Y position is shifted with double arithmetic; difference at most 1 ulp (checked with a 1e-6 tolerance).
- `palettes` (multi-palette, used by shipwreck-like structures) is not supported -> error.
- The format is not tied to a Create version: only DataVersion 3955 (1.21.x) was read. Formats other than structure template are unsupported; 1.18-1.21 use the same schema but were not tested.
- The "blocks" count includes every stored block (air that is not stored is not counted).

## License

MIT
