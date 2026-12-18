import copy

import pytest
from nbtlib import Compound, Int, List, String

from helpers import build_root, palette_entry, random_schematic, save
from nbt_parser import read_schematic, describe
from utils import SchematicError, UnsupportedFormatError

PAL = [palette_entry("minecraft:stone"), palette_entry("minecraft:oak_stairs", facing="north", half="top")]


def _ok_root():
    return build_root((4, 4, 4), PAL, [(0, 0, 0, 0, None), (1, 1, 1, 1, None)])


def test_reads_synthetic(tmp_path):
    p = random_schematic(tmp_path / "a.nbt")
    s = read_schematic(p)
    d = describe(s)
    assert d["size"] == (12, 40, 12)
    assert d["blocks"] == len(s.blocks) > 0
    assert d["block_entities"] > 0 and d["entities"] == 27
    assert d["data_version"] == 3955 and s.compressed


def test_reads_uncompressed(tmp_path):
    p = save(_ok_root(), tmp_path / "raw.nbt", gz=False)
    s = read_schematic(p)
    assert not s.compressed and len(s.blocks) == 2


@pytest.mark.parametrize(
    "mutate,msg",
    [
        (lambda r: r.pop("size"), "size"),
        (lambda r: r.pop("palette"), "palette"),
        (lambda r: r.pop("blocks"), "blocks"),
        (lambda r: r.__setitem__("palettes", List[List[Compound]]([])), "palettes"),
        (lambda r: r["blocks"][0].__setitem__("state", Int(9)), "out of palette"),
        (lambda r: r["blocks"][0].__setitem__("pos", List[Int]([Int(9), Int(0), Int(0)])), "outside size"),
        (lambda r: r["blocks"][1].__setitem__("pos", List[Int]([Int(0), Int(0), Int(0)])), "duplicate"),
        (lambda r: r["blocks"][0].__setitem__("weird", Int(1)), "unknown"),
        (lambda r: r["size"].__setitem__(0, Int(0)), "invalid size"),
    ],
)
def test_rejects_unsupported(tmp_path, mutate, msg):
    r = _ok_root()
    mutate(r)
    p = save(r, tmp_path / "bad.nbt")
    with pytest.raises(UnsupportedFormatError, match=msg):
        read_schematic(p)


def test_rejects_garbage(tmp_path):
    p = tmp_path / "x.nbt"
    p.write_bytes(b"not an nbt file at all")
    with pytest.raises(SchematicError):
        read_schematic(p)


def test_missing_file(tmp_path):
    with pytest.raises(SchematicError):
        read_schematic(tmp_path / "nope.nbt")
