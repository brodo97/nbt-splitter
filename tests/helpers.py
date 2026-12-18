"""Synthetic schematic builders for the tests."""
from __future__ import annotations

import gzip
import io
import random
from pathlib import Path

import nbtlib
from nbtlib import Compound, Double, Int, List, String, Byte

from nbt_parser import Schematic, read_schematic


def palette_entry(name: str, **props) -> Compound:
    e = Compound({"Name": String(name)})
    if props:
        e["Properties"] = Compound({k: String(v) for k, v in props.items()})
    return e


def build_root(size, palette, blocks, entities=None, data_version=3955, extra=None, root_name="") -> nbtlib.File:
    root = nbtlib.File(root_name=root_name)
    if data_version is not None:
        root["DataVersion"] = Int(data_version)
    root["size"] = List[Int]([Int(v) for v in size])
    root["palette"] = List[Compound](palette)
    bl = []
    for (x, y, z, state, nbt) in blocks:
        c = Compound({"pos": List[Int]([Int(x), Int(y), Int(z)]), "state": Int(state)})
        if nbt is not None:
            c["nbt"] = nbt
        bl.append(c)
    root["blocks"] = List[Compound](bl)
    if entities is not None:
        root["entities"] = List[Compound](entities)
    for k, v in (extra or {}).items():
        root[k] = v
    return root


def save(root: nbtlib.File, path: Path, gz: bool = True) -> Path:
    buf = io.BytesIO()
    root.write(buf, byteorder="big")
    data = gzip.compress(buf.getvalue(), mtime=0) if gz else buf.getvalue()
    path.write_bytes(data)
    return path


def entity(x, y, z, eid="minecraft:armor_stand", extra_nbt=None) -> Compound:
    nbt = Compound({"id": String(eid), "Pos": List[Double]([Double(x), Double(y), Double(z)])})
    if extra_nbt:
        nbt.update(extra_nbt)
    return Compound({
        "pos": List[Double]([Double(x), Double(y), Double(z)]),
        "blockPos": List[Int]([Int(int(x // 1)), Int(int(y // 1)), Int(int(z // 1))]),
        "nbt": nbt,
    })


def random_schematic(path: Path, size=(12, 40, 12), seed=1, palette_size=60, density=0.6,
                     with_be=True, with_entities=True, irregular=True, gz=True) -> Path:
    """Random, poorly compressible content; layers with very uneven density."""
    rnd = random.Random(seed)
    palette = [palette_entry("minecraft:air")]
    for i in range(1, palette_size):
        kind = i % 4
        if kind == 0:
            palette.append(palette_entry(f"minecraft:block_{i}"))
        elif kind == 1:
            palette.append(palette_entry(f"minecraft:stairs_{i}", facing=rnd.choice(["north", "south", "east", "west"]), half=rnd.choice(["top", "bottom"])))
        elif kind == 2:
            palette.append(palette_entry(f"create:cogwheel_{i}", axis=rnd.choice("xyz")))
        else:
            palette.append(palette_entry(f"minecraft:chest_{i}", facing="north", type="single", waterlogged="false"))
    blocks = []
    for y in range(size[1]):
        if irregular:
            d = 0.0 if 10 <= y < 14 else (density if y % 7 else density * 0.05)
        else:
            d = density
        for x in range(size[0]):
            for z in range(size[2]):
                if rnd.random() < d:
                    st = rnd.randrange(1, palette_size)
                    nbt = None
                    if with_be and rnd.random() < 0.03:
                        nbt = Compound({
                            "id": String("minecraft:chest"),
                            "Items": List[Compound]([Compound({"Slot": Byte(0), "id": String("minecraft:stone"), "count": Int(rnd.randrange(1, 64)),
                                                               "tag": Compound({"junk": String("".join(rnd.choice("abcdef0123456789") for _ in range(40)))})})]),
                        })
                    blocks.append((x, y, z, st, nbt))
    ents = None
    if with_entities:
        ents = [entity(rnd.random() * size[0], rnd.random() * size[1], rnd.random() * size[2]) for _ in range(25)]
        ents.append(entity(1.5, 0.0, 1.5))                # bottom edge
        ents.append(entity(2.5, float(size[1]), 2.5))      # top edge (y == size_y)
    root = build_root(size, palette, blocks, ents, extra={"author": String("test")})
    return save(root, path, gz)
