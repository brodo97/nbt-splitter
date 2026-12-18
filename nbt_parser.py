"""Strict reading and interpretation of NBT schematics.

Create schematics (`.nbt`) use Minecraft's "structure template" format:
root Compound with

    DataVersion : Int            (optional but expected)
    size        : List<Int>[3]   X, Y, Z
    palette     : List<Compound> {Name: String, Properties?: Compound<String>}
    blocks      : List<Compound> {pos: List<Int>[3], state: Int, nbt?: Compound}
    entities    : List<Compound> {pos: List<Double>[3], blockPos: List<Int>[3], nbt: Compound}  (optional)

Any deviation from this structure raises an explicit error
(`UnsupportedFormatError`) instead of producing potentially corrupted data.
Unknown top-level tags are kept and rewritten unchanged.
"""

from __future__ import annotations

import gzip
import io
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import nbtlib
from nbtlib import Compound, Double, Int, List, String

from utils import (
    ProgressFn,
    SchematicError,
    UnsupportedFormatError,
    noop_progress,
)

KNOWN_KEYS = {"DataVersion", "size", "palette", "blocks", "entities"}
BLOCK_KEYS = {"pos", "state", "nbt"}
ENTITY_KEYS = {"pos", "blockPos", "nbt"}
PALETTE_KEYS = {"Name", "Properties"}


@dataclass
class Block:
    x: int
    y: int
    z: int
    state: int
    nbt: Optional[Compound] = None


@dataclass
class Entity:
    pos: tuple[float, float, float]
    block_pos: Optional[tuple[int, int, int]]
    nbt: Optional[Compound]
    raw: Optional[Compound] = None  # original Compound (tag order preserved)


@dataclass
class Schematic:
    root_name: str
    size: tuple[int, int, int]
    palette: list[Compound]
    blocks: list[Block]
    entities: Optional[list[Entity]]  # None = tag absent in the original
    data_version: Optional[int]
    extra: dict  # unrecognized top-level tags, preserved
    key_order: list[str]  # original order of top-level tags
    compressed: bool  # True if the original file was gzip
    source_bytes: int = 0
    warnings: list[str] = field(default_factory=list)

    # ---- useful statistics -------------------------------------------------
    @property
    def block_entities(self) -> int:
        return sum(1 for b in self.blocks if b.nbt is not None)

    @property
    def entity_count(self) -> int:
        return len(self.entities) if self.entities else 0

    def palette_key(self, index: int) -> tuple:
        return palette_entry_key(self.palette[index])


def palette_entry_key(entry: Compound) -> tuple:
    """Canonical key (name, sorted properties) of a palette entry."""
    props = entry.get("Properties") or {}
    return (str(entry["Name"]), tuple(sorted((str(k), str(v)) for k, v in props.items())))


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def decode_nbt_bytes(data: bytes) -> tuple[nbtlib.File, bool]:
    """Decode bytes (gzip or raw NBT). Returns (file, was_gzip)."""
    compressed = data[:2] == b"\x1f\x8b"
    if compressed:
        try:
            raw = gzip.decompress(data)
        except (OSError, EOFError, zlib.error) as exc:
            raise UnsupportedFormatError(f"Corrupted gzip file: {exc}") from exc
    else:
        raw = data
    buf = io.BytesIO(raw)
    try:
        root = nbtlib.File.parse(buf)
    except Exception as exc:  # nbtlib raises various types
        raise UnsupportedFormatError(
            f"Not a valid NBT file (Compound root expected): {exc}"
        ) from exc
    if buf.read(1):
        raise UnsupportedFormatError("Extra data after the root tag: non-standard file.")
    return root, compressed


def read_schematic(path: Path | str, progress: ProgressFn = noop_progress) -> Schematic:
    path = Path(path)
    if not path.is_file():
        raise SchematicError(f"File not found: {path}")
    data = path.read_bytes()
    progress(f"Reading {path.name} ({len(data)} bytes)...", None)
    root, compressed = decode_nbt_bytes(data)
    schem = interpret(root, compressed)
    schem.source_bytes = len(data)
    return schem


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise UnsupportedFormatError(msg)


def _int_list(tag, n: int, what: str) -> tuple[int, ...]:
    _require(isinstance(tag, List), f"{what}: expected List, found {type(tag).__name__}.")
    _require(len(tag) == n, f"{what}: expected {n} elements, found {len(tag)}.")
    _require(all(type(v) is Int for v in tag), f"{what}: elements must be Int tags.")
    return tuple(int(v) for v in tag)


def interpret(root: nbtlib.File, compressed: bool = True) -> Schematic:
    """Interpret and validate the root Compound."""
    keys = list(root.keys())
    for must in ("size", "palette", "blocks"):
        _require(
            must in root,
            f"Required tag '{must}' is missing: not a schematic in structure "
            f"template format (tags found: {', '.join(keys) or 'none'}).",
        )
    _require(
        "palettes" not in root,
        "The 'palettes' tag (multiple palettes) is not supported: refusing to process.",
    )

    warnings: list[str] = []

    data_version: Optional[int] = None
    if "DataVersion" in root:
        _require(type(root["DataVersion"]) is Int, "DataVersion must be an Int tag.")
        data_version = int(root["DataVersion"])
    else:
        warnings.append("DataVersion missing in the original schematic.")

    size = _int_list(root["size"], 3, "size")
    _require(all(s > 0 for s in size), f"invalid size: {size}.")

    # palette
    pal = root["palette"]
    _require(isinstance(pal, List), "palette must be a List.")
    palette: list[Compound] = []
    for i, e in enumerate(pal):
        _require(isinstance(e, Compound), f"palette[{i}] must be a Compound.")
        extra_k = set(e.keys()) - PALETTE_KEYS
        _require(not extra_k, f"palette[{i}]: unknown tags {sorted(extra_k)}.")
        _require(type(e.get("Name")) is String, f"palette[{i}]: missing 'Name' String.")
        props = e.get("Properties")
        if props is not None:
            _require(isinstance(props, Compound), f"palette[{i}]: Properties is not a Compound.")
            _require(
                all(type(v) is String for v in props.values()),
                f"palette[{i}]: Properties must be Strings.",
            )
        palette.append(e)
    seen_keys: dict[tuple, int] = {}
    for i, e in enumerate(palette):
        k = palette_entry_key(e)
        if k in seen_keys:
            warnings.append(f"Palette: entries {seen_keys[k]} and {i} are identical ({k[0]}).")
        else:
            seen_keys[k] = i

    # blocks
    bl = root["blocks"]
    _require(isinstance(bl, List), "blocks must be a List.")
    blocks: list[Block] = []
    occupied: set[tuple[int, int, int]] = set()
    sx, sy, sz = size
    npal = len(palette)
    for i, b in enumerate(bl):
        _require(isinstance(b, Compound), f"blocks[{i}] must be a Compound.")
        extra_k = set(b.keys()) - BLOCK_KEYS
        _require(not extra_k, f"blocks[{i}]: unknown tags {sorted(extra_k)}.")
        _require("pos" in b and "state" in b, f"blocks[{i}]: missing 'pos'/'state'.")
        x, y, z = _int_list(b["pos"], 3, f"blocks[{i}].pos")
        _require(type(b["state"]) is Int, f"blocks[{i}].state must be Int.")
        state = int(b["state"])
        _require(0 <= state < npal, f"blocks[{i}].state={state} out of palette (0..{npal - 1}).")
        _require(
            0 <= x < sx and 0 <= y < sy and 0 <= z < sz,
            f"blocks[{i}].pos={(x, y, z)} outside size {size}.",
        )
        _require((x, y, z) not in occupied, f"blocks[{i}]: duplicate position {(x, y, z)}.")
        occupied.add((x, y, z))
        nbt = b.get("nbt")
        if nbt is not None:
            _require(isinstance(nbt, Compound), f"blocks[{i}].nbt must be a Compound.")
        blocks.append(Block(x, y, z, state, nbt))

    # entities
    entities: Optional[list[Entity]] = None
    if "entities" in root:
        el = root["entities"]
        _require(isinstance(el, List), "entities must be a List.")
        entities = []
        for i, e in enumerate(el):
            _require(isinstance(e, Compound), f"entities[{i}] must be a Compound.")
            extra_k = set(e.keys()) - ENTITY_KEYS
            _require(not extra_k, f"entities[{i}]: unknown tags {sorted(extra_k)}.")
            _require("pos" in e, f"entities[{i}]: missing 'pos'.")
            p = e["pos"]
            _require(
                isinstance(p, List) and len(p) == 3 and all(type(v) is Double for v in p),
                f"entities[{i}].pos must be List<Double>[3].",
            )
            bp = None
            if "blockPos" in e:
                bp = _int_list(e["blockPos"], 3, f"entities[{i}].blockPos")
            nb = e.get("nbt")
            if nb is not None:
                _require(isinstance(nb, Compound), f"entities[{i}].nbt must be a Compound.")
            entities.append(Entity((float(p[0]), float(p[1]), float(p[2])), bp, nb, e))

    extra = {k: v for k, v in root.items() if k not in KNOWN_KEYS}
    if extra:
        warnings.append(
            f"Unrecognized top-level tags kept unchanged: {sorted(extra)}."
        )

    return Schematic(
        root_name=getattr(root, "root_name", "") or "",
        size=(sx, sy, sz),
        palette=palette,
        blocks=blocks,
        entities=entities,
        data_version=data_version,
        extra=extra,
        key_order=keys,
        compressed=compressed,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# User information
# ---------------------------------------------------------------------------
def find_position_references(nbt: Compound, _depth: int = 0) -> int:
    """Count sub-compounds with int X/Y/Z (possible position references)."""
    if _depth > 16:
        return 0
    n = 0
    for v in nbt.values():
        if isinstance(v, Compound):
            if {"X", "Y", "Z"} <= set(v.keys()) and all(type(v[k]) is Int for k in "XYZ"):
                n += 1
            n += find_position_references(v, _depth + 1)
        elif isinstance(v, List):
            for it in v:
                if isinstance(it, Compound):
                    n += find_position_references(it, _depth + 1)
    return n


def describe(schem: Schematic) -> dict:
    """Structured summary (used by the `info` command)."""
    used = {}
    for b in schem.blocks:
        used[b.state] = used.get(b.state, 0) + 1
    top_states = sorted(used.items(), key=lambda kv: -kv[1])[:5]
    be_types: dict[str, int] = {}
    pos_refs = 0
    for b in schem.blocks:
        if b.nbt is not None:
            be_types[str(b.nbt.get("id", "?"))] = be_types.get(str(b.nbt.get("id", "?")), 0) + 1
            pos_refs += find_position_references(b.nbt)
    sx, sy, sz = schem.size
    return {
        "size": schem.size,
        "volume": sx * sy * sz,
        "blocks": len(schem.blocks),
        "block_entities": schem.block_entities,
        "block_entity_types": be_types,
        "entities": schem.entity_count,
        "palette_size": len(schem.palette),
        "palette_used": len(used),
        "data_version": schem.data_version,
        "root_name": schem.root_name,
        "compressed": schem.compressed,
        "source_bytes": schem.source_bytes,
        "top_blocks": [(schem.palette_key(i)[0], n) for i, n in top_states],
        "extra_tags": sorted(schem.extra),
        "position_references": pos_refs,
        "warnings": list(schem.warnings),
    }
