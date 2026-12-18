"""Generation of the new schematics (vertical slices) in NBT format.

Structural tags (blocks, size, ...) are encoded by hand at byte level, so it is
fast even with hundreds of thousands of blocks, while arbitrary payloads
(palette, block entities, entities, extra tags) are serialized with `nbtlib`,
which preserves their types and order.

Guaranteed property (and covered by tests): encoding the whole Y range of a
schematic returns bytes identical to the original decompressed NBT.
"""

from __future__ import annotations

import copy
import io
import json
import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from nbtlib import Compound, Double, Int, List

from nbt_parser import Schematic

DEFAULT_COMPRESS_LEVEL = 6

_I = struct.Struct(">i")
_I3 = struct.Struct(">3i")

T_INT, T_LIST, T_COMPOUND = 3, 9, 10


def _name(name: str) -> bytes:
    raw = name.encode("utf-8")
    return struct.pack(">H", len(raw)) + raw


_POS_HEAD = bytes([T_LIST]) + _name("pos") + bytes([T_INT]) + _I.pack(3)
_STATE_HEAD = bytes([T_INT]) + _name("state")
_NBT_HEAD = bytes([T_COMPOUND]) + _name("nbt")


def _payload(tag) -> bytes:
    buf = io.BytesIO()
    tag.write(buf, byteorder="big")
    return buf.getvalue()


def _named(name: str, tag) -> bytes:
    return bytes([tag.tag_id]) + _name(name) + _payload(tag)


# ---------------------------------------------------------------------------
# Y coordinate shift (global -> part-local)
# ---------------------------------------------------------------------------
def shift_block_nbt(nbt: Compound, dy: int) -> Compound:
    """If the block entity carries its own x/y/z coordinates, shift y by dy."""
    if all(k in nbt and type(nbt[k]) is Int for k in ("x", "y", "z")):
        nbt = copy.deepcopy(nbt)
        nbt["y"] = Int(int(nbt["y"]) + dy)
    return nbt


def shift_entity(raw: Compound, dy: int) -> Compound:
    """Copy the entity, shifting every Y coordinate that concerns it by dy."""
    e = copy.deepcopy(raw)
    p = e["pos"]
    p[1] = Double(float(p[1]) + dy)
    if "blockPos" in e:
        e["blockPos"][1] = Int(int(e["blockPos"][1]) + dy)
    nbt = e.get("nbt")
    if isinstance(nbt, Compound):
        pos = nbt.get("Pos")
        if isinstance(pos, List) and len(pos) == 3 and all(type(v) is Double for v in pos):
            pos[1] = Double(float(pos[1]) + dy)
        if type(nbt.get("TileY")) is Int:  # paintings, item frames, ...
            nbt["TileY"] = Int(int(nbt["TileY"]) + dy)
    return e


def entity_layer(y: float, size_y: int) -> int:
    """Layer (integer Y) the entity belongs to, clamped to the bounds."""
    import math

    return min(max(math.floor(y), 0), size_y - 1)


# ---------------------------------------------------------------------------
# Encoding a part
# ---------------------------------------------------------------------------
@dataclass
class EncodedPart:
    y0: int
    y1: int  # inclusive
    raw: bytes
    blocks: int
    block_entities: int
    entities: int
    palette_size: int


class PartEncoder:
    """Encode vertical slices [y0, y1] of a schematic."""

    def __init__(self, schem: Schematic):
        self.s = schem
        self._pal_bytes: dict[int, bytes] = {}
        self._nbt_bytes: dict[int, bytes] = {}
        self._ent_layers: Optional[list[int]] = None
        if schem.entities:
            sy = schem.size[1]
            self._ent_layers = [entity_layer(e.pos[1], sy) for e in schem.entities]

    # -- cache -----------------------------------------------------------
    def _palette_bytes(self, idx: int) -> bytes:
        b = self._pal_bytes.get(idx)
        if b is None:
            b = self._pal_bytes[idx] = _payload(self.s.palette[idx])
        return b

    def _block_nbt_bytes(self, i: int, dy: int) -> bytes:
        blk = self.s.blocks[i]
        shifted = shift_block_nbt(blk.nbt, dy)
        if shifted is blk.nbt:  # no coordinates to shift: cache is valid
            b = self._nbt_bytes.get(i)
            if b is None:
                b = self._nbt_bytes[i] = _NBT_HEAD + _payload(blk.nbt)
            return b
        return _NBT_HEAD + _payload(shifted)

    # -- encoding --------------------------------------------------------
    def encode(self, y0: int, y1: int, compact_palette: bool = True) -> EncodedPart:
        s = self.s
        sx, sy, sz = s.size
        if not (0 <= y0 <= y1 < sy):
            raise ValueError(f"Invalid Y range: {y0}..{y1} (height {sy})")
        height = y1 - y0 + 1

        sel = [i for i, b in enumerate(s.blocks) if y0 <= b.y <= y1]
        if compact_palette:
            used = sorted({s.blocks[i].state for i in sel})
        else:
            used = list(range(len(s.palette)))
        remap = {old: new for new, old in enumerate(used)}

        out = bytearray()
        out += bytes([T_COMPOUND]) + _name(s.root_name)

        n_be = 0
        n_ent = 0
        for key in s.key_order:
            if key == "DataVersion":
                out += bytes([T_INT]) + _name(key) + _I.pack(s.data_version)
            elif key == "size":
                out += bytes([T_LIST]) + _name(key) + bytes([T_INT]) + _I.pack(3)
                out += _I3.pack(sx, height, sz)
            elif key == "palette":
                out += bytes([T_LIST]) + _name(key) + bytes([T_COMPOUND]) + _I.pack(len(used))
                for old in used:
                    out += self._palette_bytes(old)
            elif key == "blocks":
                out += bytes([T_LIST]) + _name(key) + bytes([T_COMPOUND]) + _I.pack(len(sel))
                blocks = s.blocks
                pack3 = _I3.pack
                pack1 = _I.pack
                for i in sel:
                    b = blocks[i]
                    out += _POS_HEAD
                    out += pack3(b.x, b.y - y0, b.z)
                    out += _STATE_HEAD
                    out += pack1(remap[b.state])
                    if b.nbt is not None:
                        out += self._block_nbt_bytes(i, -y0)
                        n_be += 1
                    out += b"\x00"
            elif key == "entities":
                mine = [
                    j
                    for j, L in enumerate(self._ent_layers or [])
                    if y0 <= L <= y1
                ]
                n_ent = len(mine)
                out += bytes([T_LIST]) + _name(key) + bytes([T_COMPOUND]) + _I.pack(n_ent)
                for j in mine:
                    out += _payload(shift_entity(s.entities[j].raw, -y0))
            else:
                out += _named(key, s.extra[key])
        out += b"\x00"
        return EncodedPart(y0, y1, bytes(out), len(sel), n_be, n_ent, len(used))


# ---------------------------------------------------------------------------
# Compression and writing
# ---------------------------------------------------------------------------
def compress(raw: bytes, gzipped: bool, level: int = DEFAULT_COMPRESS_LEVEL) -> bytes:
    """Same container as the original: gzip (mtime 0) or raw NBT."""
    if not gzipped:
        return raw
    co = zlib.compressobj(level, zlib.DEFLATED, 31)
    return co.compress(raw) + co.flush()


def write_file_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_manifest(path: Path, manifest: dict) -> None:
    write_file_atomic(
        path, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    )
