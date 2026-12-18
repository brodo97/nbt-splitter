import gzip
from pathlib import Path

import pytest
from nbtlib import Compound, Double, Int, List, String

from helpers import build_root, entity, palette_entry, random_schematic, save
from nbt_parser import read_schematic
from nbt_writer import PartEncoder, compress, shift_block_nbt, shift_entity

REF = Path(__file__).resolve().parent.parent / "input" / "reference.nbt"


def test_full_range_is_byte_identical_synthetic(tmp_path):
    p = random_schematic(tmp_path / "a.nbt")
    s = read_schematic(p)
    enc = PartEncoder(s).encode(0, s.size[1] - 1, compact_palette=False)
    assert enc.raw == gzip.decompress(p.read_bytes())


@pytest.mark.skipif(not REF.exists(), reason="reference schematic missing")
def test_full_range_is_byte_identical_reference():
    s = read_schematic(REF)
    enc = PartEncoder(s).encode(0, s.size[1] - 1, compact_palette=False)
    data = REF.read_bytes()
    assert enc.raw == gzip.decompress(data)
    assert compress(enc.raw, True, 6) == data  # same gzip as the original


def test_part_reparses_and_remaps_palette(tmp_path):
    p = random_schematic(tmp_path / "a.nbt")
    s = read_schematic(p)
    enc = PartEncoder(s).encode(5, 9)
    q = tmp_path / "part.nbt"
    q.write_bytes(compress(enc.raw, True))
    part = read_schematic(q)
    assert part.size == (12, 5, 12)
    assert all(0 <= b.y < 5 for b in part.blocks)
    assert {b.state for b in part.blocks} == set(range(len(part.palette)))
    assert len(part.blocks) == sum(1 for b in s.blocks if 5 <= b.y <= 9)


def test_shift_block_nbt_with_own_coordinates():
    n = Compound({"id": String("x"), "x": Int(1), "y": Int(20), "z": Int(3)})
    out = shift_block_nbt(n, -10)
    assert int(out["y"]) == 10 and int(n["y"]) == 20  # originale intatto
    plain = Compound({"id": String("x")})
    assert shift_block_nbt(plain, -10) is plain


def test_shift_entity_all_y_fields():
    e = entity(1.25, 12.5, 3.75, extra_nbt={"TileY": Int(12)})
    out = shift_entity(e, -10)
    assert float(out["pos"][1]) == 2.5 and int(out["blockPos"][1]) == 2
    assert float(out["nbt"]["Pos"][1]) == 2.5 and int(out["nbt"]["TileY"]) == 2
    assert float(e["pos"][1]) == 12.5
