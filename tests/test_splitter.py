import math
from pathlib import Path

import pytest

from helpers import random_schematic
from nbt_parser import read_schematic
from schematic_splitter import split_schematic
from utils import KB, LayerTooLargeError, SchematicError
from validator import validate_split

REF = Path(__file__).resolve().parent.parent / "input" / "reference.nbt"


def run(src, limit_kb, out, **kw):
    s = read_schematic(src)
    limit = int(limit_kb * KB)
    res = split_schematic(s, src.name, limit, out, "t", **kw)
    return s, res, validate_split(s, out, limit, res.manifest)


def test_single_part_when_small(tmp_path):
    src = random_schematic(tmp_path / "a.nbt", size=(6, 8, 6))
    s, res, rep = run(src, 1024, tmp_path / "o")
    assert len(res.parts) == 1 and res.parts[0].level == "Single"
    assert rep.ok, rep.failures


def test_multiple_parts_respect_limit(tmp_path):
    src = random_schematic(tmp_path / "a.nbt")
    total = src.stat().st_size
    limit_kb = total / KB / 3.2
    s, res, rep = run(src, limit_kb, tmp_path / "o")
    assert rep.ok, rep.failures
    assert len(res.parts) >= 4
    for p in res.parts:
        assert (tmp_path / "o" / p.filename).stat().st_size <= limit_kb * KB
    names = [p.filename for p in res.parts]
    assert names == sorted(names) and names[0].endswith("_01.nbt")
    assert [p.level for p in res.parts][0] == "Bottom" and res.parts[-1].level == "Top"


def test_parts_cover_all_y_without_gaps(tmp_path):
    src = random_schematic(tmp_path / "a.nbt")
    s, res, rep = run(src, src.stat().st_size / KB / 4, tmp_path / "o")
    ys = [(p.y_min, p.y_max) for p in res.parts]
    assert ys[0][0] == 0 and ys[-1][1] == s.size[1] - 1
    assert all(a[1] + 1 == b[0] for a, b in zip(ys, ys[1:]))
    assert sum(p.blocks for p in res.parts) == len(s.blocks)
    assert sum(p.entities for p in res.parts) == s.entity_count
    assert sum(p.block_entities for p in res.parts) == s.block_entities


def test_part_count_is_minimal_and_balanced(tmp_path):
    from schematic_splitter import SizeOracle

    src = random_schematic(tmp_path / "a.nbt", irregular=False)
    limit = int(src.stat().st_size / 2.6)
    s, res, rep = run(src, limit / KB, tmp_path / "o")
    assert rep.ok
    # minimality: merging any two adjacent parts exceeds the real limit
    oracle = SizeOracle(s)
    for a, b in zip(res.parts, res.parts[1:]):
        assert oracle.size(a.y_min, b.y_max) > limit
    sizes = [p.size_bytes for p in res.parts]
    assert min(sizes) > 0.45 * max(sizes)  # balanced, no tiny part


def test_irregular_distribution_no_empty_parts(tmp_path):
    src = random_schematic(tmp_path / "a.nbt", irregular=True)
    s, res, rep = run(src, src.stat().st_size / KB / 5, tmp_path / "o")
    assert rep.ok, rep.failures
    assert all(p.blocks > 0 for p in res.parts)
    heights = {p.y_max - p.y_min for p in res.parts}
    assert len(heights) > 1  # not an equal-height split


def test_entities_on_edges_assigned(tmp_path):
    src = random_schematic(tmp_path / "a.nbt")
    s, res, rep = run(src, src.stat().st_size / KB / 4, tmp_path / "o")
    assert rep.ok
    top = read_schematic(tmp_path / "o" / res.parts[-1].filename)
    bottom = read_schematic(tmp_path / "o" / res.parts[0].filename)
    assert any(abs(e.pos[1] - top.size[1]) < 1e-9 for e in top.entities)  # y == size_y stays in the top part
    assert any(abs(e.pos[1]) < 1e-9 for e in bottom.entities)


def test_layer_too_large_writes_nothing(tmp_path):
    src = random_schematic(tmp_path / "a.nbt", irregular=False, density=1.0)
    out = tmp_path / "o"
    with pytest.raises(LayerTooLargeError) as ei:
        run(src, 1, out)
    assert ei.value.layers
    assert not out.exists() or not any(out.iterdir())


def test_refuses_to_overwrite_without_force(tmp_path):
    src = random_schematic(tmp_path / "a.nbt", size=(6, 8, 6))
    run(src, 1024, tmp_path / "o")
    with pytest.raises(SchematicError, match="--force"):
        run(src, 1024, tmp_path / "o")
    run(src, 1024, tmp_path / "o", overwrite=True)


def test_uncompressed_stays_uncompressed(tmp_path):
    src = random_schematic(tmp_path / "a.nbt", size=(8, 20, 8), gz=False)
    s, res, rep = run(src, src.stat().st_size / KB / 2.5, tmp_path / "o")
    assert rep.ok, rep.failures
    for p in res.parts:
        assert (tmp_path / "o" / p.filename).read_bytes()[:2] != b"\x1f\x8b"


@pytest.mark.parametrize("pal", [3, 40, 300])
def test_various_palette_sizes(tmp_path, pal):
    src = random_schematic(tmp_path / "a.nbt", size=(10, 30, 10), palette_size=pal, seed=pal)
    s, res, rep = run(src, src.stat().st_size / KB / 3, tmp_path / "o")
    assert rep.ok, rep.failures


@pytest.mark.skipif(not REF.exists(), reason="reference schematic missing")
@pytest.mark.parametrize("limit_kb", [256, 100])
def test_reference_schematic(tmp_path, limit_kb):
    s, res, rep = run(REF, limit_kb, tmp_path / "o")
    assert rep.ok, rep.failures
    assert len(res.parts) >= math.ceil(REF.stat().st_size / (limit_kb * KB))
    assert all(p.size_bytes <= limit_kb * KB for p in res.parts)
    if limit_kb == 256:
        assert len(res.parts) == 3
