"""Integrity checks on the generated parts.

The validator does NOT trust the splitter's in-memory data: it re-reads every
file from disk with the strict parser, logically rebuilds the original
schematic by merging the parts and compares it with the original.

Honest limit: Minecraft/Create cannot be run here. "Compatible with Create"
means: the files follow exactly the structure-template layout that Create
reads (same tags, same types, same DataVersion, same gzip container, valid
palette, blocks in bounds, no extra data).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from nbtlib import Compound, Double, Float, Int, List

from nbt_parser import Schematic, palette_entry_key, read_schematic
from utils import KB, SchematicError


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class ValidationReport:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append(Check(name, ok, detail))
        return ok

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]


# ---------------------------------------------------------------------------
# Canonical form for comparisons (independent of key order and indices)
# ---------------------------------------------------------------------------
def canon(tag: Any, shift_y: int = 0) -> Any:
    """Convert an NBT tag into a comparable Python structure.

    Floats/doubles are rounded to 6 decimals (the entities' Y shift can
    introduce 1 ulp errors).
    """
    if isinstance(tag, Compound):
        return ("C", tuple(sorted((str(k), canon(v)) for k, v in tag.items())))
    if isinstance(tag, List):
        return ("L", tuple(canon(v) for v in tag))
    if isinstance(tag, (Double, Float)):
        return (type(tag).__name__, round(float(tag), 6))
    if isinstance(tag, (bytes, bytearray)):
        return ("B", bytes(tag))
    return (type(tag).__name__, str(tag))


def _be_canon(nbt: Optional[Compound], add_y: int) -> Any:
    """Canonical form of a block entity, mapped back to the original frame."""
    if nbt is None:
        return None
    if all(k in nbt and type(nbt[k]) is Int for k in ("x", "y", "z")):
        import copy

        nbt = copy.deepcopy(nbt)
        nbt["y"] = Int(int(nbt["y"]) + add_y)
    return canon(nbt)


def _entity_canon(e, add_y: int) -> tuple:
    """Canonical form of an entity, mapped back to the original frame."""
    import copy

    raw = copy.deepcopy(e.raw)
    p = raw["pos"]
    p[1] = Double(float(p[1]) + add_y)
    if "blockPos" in raw:
        raw["blockPos"][1] = Int(int(raw["blockPos"][1]) + add_y)
    nbt = raw.get("nbt")
    if isinstance(nbt, Compound):
        pos = nbt.get("Pos")
        if isinstance(pos, List) and len(pos) == 3:
            pos[1] = Double(float(pos[1]) + add_y)
        if type(nbt.get("TileY")) is Int:
            nbt["TileY"] = Int(int(nbt["TileY"]) + add_y)
    return canon(raw)


# ---------------------------------------------------------------------------
# Full validation
# ---------------------------------------------------------------------------
def validate_split(
    original: Schematic,
    out_dir: Path | str,
    limit_bytes: int,
    manifest: Optional[dict] = None,
) -> ValidationReport:
    out_dir = Path(out_dir)
    rep = ValidationReport()

    # --- manifest ----------------------------------------------------------
    if manifest is None:
        mpath = out_dir / "manifest.json"
        if not rep.add("manifest.json present", mpath.is_file(), str(mpath)):
            return rep
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    parts_meta = manifest.get("parts", [])
    rep.add("manifest: part count consistent", manifest.get("parts_count") == len(parts_meta),
            f"parts_count={manifest.get('parts_count')} list={len(parts_meta)}")
    sx, sy, sz = original.size
    dims = manifest.get("original", {}).get("dimensions", {})
    rep.add("manifest: original dimensions", (dims.get("x"), dims.get("y"), dims.get("z")) == (sx, sy, sz),
            f"manifest={dims} original={(sx, sy, sz)}")
    if not parts_meta:
        rep.add("at least one part", False)
        return rep

    # --- files, limit, strict parser ------------------------------------
    parsed: list[tuple[dict, Schematic]] = []
    for meta in parts_meta:
        path = out_dir / meta["file"]
        if not rep.add(f"{meta['file']}: file exists", path.is_file()):
            continue
        size = path.stat().st_size
        rep.add(f"{meta['file']}: size <= limit", size <= limit_bytes,
                f"{size} bytes / limit {limit_bytes}")
        rep.add(f"{meta['file']}: size matches manifest", size == meta["size_bytes"],
                f"disk={size} manifest={meta['size_bytes']}")
        try:
            part = read_schematic(path)
        except SchematicError as exc:
            rep.add(f"{meta['file']}: strict parsing", False, str(exc))
            continue
        rep.add(f"{meta['file']}: strict parsing", True)
        parsed.append((meta, part))
    if len(parsed) != len(parts_meta):
        return rep

    # --- structural consistency with the original (Create compatibility) ------
    for meta, part in parsed:
        n = meta["file"]
        rep.add(f"{n}: DataVersion identical", part.data_version == original.data_version,
                f"{part.data_version} vs {original.data_version}")
        rep.add(f"{n}: root name identical", part.root_name == original.root_name,
                f"{part.root_name!r} vs {original.root_name!r}")
        rep.add(f"{n}: container (gzip) identical", part.compressed == original.compressed)
        rep.add(f"{n}: top-level tag order identical", part.key_order == original.key_order)
        rep.add(f"{n}: X/Z unchanged", (part.size[0], part.size[2]) == (sx, sz),
                f"{part.size} vs {(sx, sz)}")
        rep.add(f"{n}: height = y_max-y_min+1",
                part.size[1] == meta["y_max"] - meta["y_min"] + 1,
                f"{part.size[1]} vs {meta['y_max'] - meta['y_min'] + 1}")
        rep.add(f"{n}: extra tags preserved", all(
            canon(part.extra.get(k)) == canon(v) for k, v in original.extra.items()
        ) and set(part.extra) == set(original.extra))
        used = {b.state for b in part.blocks}
        rep.add(f"{n}: palette compact, no orphan indices",
                used == set(range(len(part.palette))),
                f"used={len(used)} palette={len(part.palette)}")
        keys = [palette_entry_key(e) for e in part.palette]
        rep.add(f"{n}: palette without duplicates", len(keys) == len(set(keys)))

    # --- contiguity of the Y ranges -----------------------------------
    metas = sorted((m for m, _ in parsed), key=lambda m: m["y_min"])
    contiguous = (
        metas[0]["y_min"] == 0
        and metas[-1]["y_max"] == sy - 1
        and all(a["y_max"] + 1 == b["y_min"] for a, b in zip(metas, metas[1:]))
    )
    rep.add("Y ranges contiguous and complete", contiguous,
            ", ".join(f"{m['y_min']}..{m['y_max']}" for m in metas))
    rep.add("names ordered bottom to top",
            [m["file"] for m in parts_meta] == [m["file"] for m in metas]
            and [m["file"] for m in parts_meta] == sorted(m["file"] for m in parts_meta))

    # --- logical reconstruction ---------------------------------------------
    rebuilt_blocks: dict[tuple[int, int, int], tuple] = {}
    dup = 0
    total_blocks = 0
    for meta, part in parsed:
        y0 = meta["y_min"]
        for b in part.blocks:
            total_blocks += 1
            key = (b.x, b.y + y0, b.z)
            if key in rebuilt_blocks:
                dup += 1
            rebuilt_blocks[key] = (part.palette_key(b.state), _be_canon(b.nbt, y0))
    orig_blocks = {
        (b.x, b.y, b.z): (original.palette_key(b.state), _be_canon(b.nbt, 0)) for b in original.blocks
    }
    rep.add("no duplicated block", dup == 0, f"duplicates={dup}")
    missing = orig_blocks.keys() - rebuilt_blocks.keys()
    extra = rebuilt_blocks.keys() - orig_blocks.keys()
    rep.add("no lost block", not missing, f"missing={len(missing)}")
    rep.add("no invented block", not extra, f"extra={len(extra)}")
    rep.add("total block count", total_blocks == len(original.blocks),
            f"{total_blocks} vs {len(original.blocks)}")
    diff = [k for k in orig_blocks.keys() & rebuilt_blocks.keys() if orig_blocks[k] != rebuilt_blocks[k]]
    rep.add("coordinates, states (name+properties) and block entities identical", not diff,
            f"differences={len(diff)}" + (f" e.g. {sorted(diff)[:3]}" if diff else ""))

    be_orig = sum(1 for b in original.blocks if b.nbt is not None)
    be_new = sum(1 for _, p in parsed for b in p.blocks if b.nbt is not None)
    rep.add("block entities preserved", be_orig == be_new, f"{be_new} / {be_orig}")

    # entities
    orig_ent = sorted(_entity_canon(e, 0) for e in (original.entities or []))
    new_ent = sorted(
        _entity_canon(e, m["y_min"]) for m, p in parsed for e in (p.entities or [])
    )
    rep.add("entities preserved (none lost/duplicated, coordinates correct)",
            orig_ent == new_ent, f"{len(new_ent)} / {len(orig_ent)}")
    # rebuilt palette: the set of used states matches
    orig_states = {original.palette_key(b.state) for b in original.blocks}
    new_states = {p.palette_key(b.state) for _, p in parsed for b in p.blocks}
    rep.add("rebuilt palette: same block states", orig_states == new_states,
            f"{len(new_states)} / {len(orig_states)}")
    return rep


def format_report(rep: ValidationReport, verbose: bool = False) -> str:
    lines = []
    for c in rep.checks:
        if c.ok and not verbose:
            continue
        mark = "OK  " if c.ok else "FAIL"
        lines.append(f"  [{mark}] {c.name}" + (f" -- {c.detail}" if c.detail and not c.ok else ""))
    passed = sum(1 for c in rep.checks if c.ok)
    head = f"Checks: {passed}/{len(rep.checks)} passed"
    return head + ("\n" + "\n".join(lines) if lines else "")
