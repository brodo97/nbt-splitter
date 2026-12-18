import io
import json
from pathlib import Path

import nbtlib
import pytest
from nbtlib import Int

from helpers import random_schematic, save
from main import main
from nbt_parser import read_schematic
from schematic_splitter import split_schematic
from utils import KB
from validator import validate_split


@pytest.fixture()
def split(tmp_path):
    src = random_schematic(tmp_path / "a.nbt")
    s = read_schematic(src)
    limit = int(src.stat().st_size / 3.5)
    out = tmp_path / "o"
    res = split_schematic(s, "a.nbt", limit, out, "t")
    assert validate_split(s, out, limit, res.manifest).ok
    return s, res, out, limit


def _edit(path, fn):
    f = nbtlib.load(path, gzipped=True)
    fn(f)
    f.save(path, gzipped=True)


def test_detects_lost_block(split):
    s, res, out, limit = split
    _edit(out / res.parts[1].filename, lambda f: f["blocks"].pop())
    rep = validate_split(s, out, limit)
    assert not rep.ok and any("lost" in c.name or "total" in c.name for c in rep.failures)


def test_detects_duplicated_block(split):
    s, res, out, limit = split
    import copy
    _edit(out / res.parts[0].filename, lambda f: f["blocks"].append(copy.deepcopy(f["blocks"][0])))
    assert not validate_split(s, out, limit).ok


def test_detects_wrong_coordinate(split):
    s, res, out, limit = split
    _edit(out / res.parts[1].filename, lambda f: f["blocks"][0]["pos"].__setitem__(1, Int(int(f["blocks"][0]["pos"][1]) + 1) if int(f["blocks"][0]["pos"][1]) + 1 < int(f["size"][1]) else Int(0)))
    assert not validate_split(s, out, limit).ok


def test_detects_lost_entity(split):
    s, res, out, limit = split
    for p in res.parts:
        part = read_schematic(out / p.filename)
        if part.entities:
            _edit(out / p.filename, lambda f: f["entities"].pop())
            break
    assert not validate_split(s, out, limit).ok


def test_detects_changed_block_state(split):
    s, res, out, limit = split
    def f(file):
        file["palette"][0]["Name"] = nbtlib.String("minecraft:tnt")
    _edit(out / res.parts[0].filename, f)
    assert not validate_split(s, out, limit).ok


def test_detects_wrong_dataversion(split):
    s, res, out, limit = split
    _edit(out / res.parts[0].filename, lambda f: f.__setitem__("DataVersion", Int(1)))
    assert not validate_split(s, out, limit).ok


def test_detects_limit_exceeded(split):
    s, res, out, limit = split
    biggest = max(p.size_bytes for p in res.parts)
    rep = validate_split(s, out, biggest - 1)
    assert not rep.ok


def test_cli_split_info_verify(tmp_path, capsys):
    src = random_schematic(tmp_path / "a.nbt", size=(8, 24, 8))
    kb = src.stat().st_size / KB / 2.5
    out = tmp_path / "out"
    assert main(["info", str(src)]) == 0
    assert main(["split", str(src), "-l", str(kb), "-o", str(out)]) == 0
    assert main(["verify", str(src), str(out)]) == 0
    m = json.loads((out / "manifest.json").read_text())
    assert m["parts_count"] == len(m["parts"]) >= 2
    assert m["original"]["dimensions"] == {"x": 8, "y": 24, "z": 8}
    assert all(p["size_bytes"] <= m["limit_bytes"] for p in m["parts"])
    assert {"file", "size_bytes", "y_min", "y_max"} <= set(m["parts"][0])
    # without --force it does not overwrite
    assert main(["split", str(src), "-l", str(kb), "-o", str(out)]) == 1


def test_cli_errors(tmp_path):
    assert main(["split", str(tmp_path / "missing.nbt")]) == 1
    bad = tmp_path / "bad.nbt"
    bad.write_bytes(b"xxxx")
    assert main(["info", str(bad)]) == 1
    src = random_schematic(tmp_path / "a.nbt", size=(8, 8, 8))
    assert main(["split", str(src), "-l", "0"]) == 1


def test_cli_split_all_uses_input_and_output_folders(tmp_path, monkeypatch):
    import utils

    inp = tmp_path / "input"
    inp.mkdir()
    monkeypatch.setattr(utils, "OUTPUT_DIR", tmp_path / "output")
    a = random_schematic(inp / "alpha.nbt", size=(8, 24, 8), seed=1)
    random_schematic(inp / "beta.nbt", size=(8, 24, 8), seed=2)
    kb = a.stat().st_size / KB / 2.5
    assert main(["split-all", "--input-dir", str(inp), "-l", str(kb)]) == 0
    for name in ("alpha", "beta"):
        d = tmp_path / "output" / name
        assert (d / "manifest.json").is_file() and (d / f"{name}_01.nbt").is_file()
    # empty folder -> error
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["split-all", "--input-dir", str(empty)]) == 1
