"""Vertical (Y axis) splitting algorithm with a limit on the real file size.

Strategy
--------
1. Every candidate [y0, y1] is really encoded and compressed: the limit is
   always compared with the actual size of the final file (never an estimate).
2. If a single horizontal layer exceeds the limit on its own, the error is
   reported and nothing is written.
3. A "greedy" algorithm with binary search on the real byte count finds the
   minimum number N of parts (each part is as tall as possible within the
   limit).
4. The greedy result is unbalanced (small last part), so a balanced N-part
   partition is then searched, weighting each layer by its compressed size.
   It is adopted only if ALL parts respect the limit when checked with real
   compression; otherwise the greedy result is kept.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from nbt_parser import Schematic, describe
from nbt_writer import (
    DEFAULT_COMPRESS_LEVEL,
    EncodedPart,
    PartEncoder,
    compress,
    write_file_atomic,
    write_manifest,
)
from utils import (
    KB,
    LayerTooLargeError,
    ProgressFn,
    SchematicError,
    format_size,
    level_name,
    noop_progress,
    part_filename,
)

TOOL_NAME = "Create Schematic Splitter"
TOOL_VERSION = "1.0.0"


class SizeOracle:
    """Real size (compressed bytes) of a slice, cached."""

    def __init__(self, schem: Schematic, level: int = DEFAULT_COMPRESS_LEVEL):
        self.schem = schem
        self.level = level
        self.encoder = PartEncoder(schem)
        self._cache: dict[tuple[int, int], int] = {}
        self.evaluations = 0

    def size(self, y0: int, y1: int) -> int:
        key = (y0, y1)
        v = self._cache.get(key)
        if v is None:
            raw = self.encoder.encode(y0, y1).raw
            v = len(compress(raw, self.schem.compressed, self.level))
            self._cache[key] = v
            self.evaluations += 1
        return v

    def build(self, y0: int, y1: int) -> tuple[EncodedPart, bytes]:
        enc = self.encoder.encode(y0, y1)
        return enc, compress(enc.raw, self.schem.compressed, self.level)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
def _greedy(oracle: SizeOracle, limit: int, sy: int, progress: ProgressFn) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    y0 = 0
    while y0 < sy:
        if oracle.size(y0, sy - 1) <= limit:
            y1 = sy - 1
        else:
            lo, hi = y0, sy - 1  # size(y0, lo) <= limit; size(y0, hi) > limit
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if oracle.size(y0, mid) <= limit:
                    lo = mid
                else:
                    hi = mid
            y1 = lo
        ranges.append((y0, y1))
        progress(
            f"Part {len(ranges)}: Y {y0}..{y1} = {format_size(oracle.size(y0, y1))}",
            0.1 + 0.5 * (y1 + 1) / sy,
        )
        y0 = y1 + 1
    return ranges


def _balanced(weights: list[float], n: int) -> list[tuple[int, int]]:
    """Partition the weights into n contiguous ranges, minimizing the maximum."""
    total = sum(weights)
    lo, hi = max(weights), total

    def cuts(cap: float) -> list[tuple[int, int]]:
        out, start, acc = [], 0, 0.0
        for i, w in enumerate(weights):
            if acc + w > cap + 1e-9 and i > start:
                out.append((start, i - 1))
                start, acc = i, 0.0
            acc += w
        out.append((start, len(weights) - 1))
        return out

    for _ in range(60):
        mid = (lo + hi) / 2
        if len(cuts(mid)) <= n:
            hi = mid
        else:
            lo = mid
    return cuts(hi)


def plan_ranges(
    schem: Schematic,
    limit_bytes: int,
    oracle: Optional[SizeOracle] = None,
    progress: ProgressFn = noop_progress,
) -> tuple[list[tuple[int, int]], SizeOracle]:
    """Return the list of inclusive Y ranges [(y0, y1), ...] from the bottom."""
    oracle = oracle or SizeOracle(schem)
    sy = schem.size[1]

    progress("Measuring the compressed size of the whole schematic...", 0.05)
    if oracle.size(0, sy - 1) <= limit_bytes:
        return [(0, sy - 1)], oracle

    progress("Measuring every horizontal layer...", 0.08)
    layer = [oracle.size(y, y) for y in range(sy)]
    too_big = [(y, s) for y, s in enumerate(layer) if s > limit_bytes]
    if too_big:
        worst = max(too_big, key=lambda t: t[1])
        raise LayerTooLargeError(
            f"{len(too_big)} horizontal layer(s) exceed the limit of "
            f"{format_size(limit_bytes)} on their own (worst: Y={worst[0]} = {format_size(worst[1])}). "
            "A vertical-only split cannot meet the limit: "
            "raise the limit or split horizontally by hand.",
            too_big,
        )

    greedy = _greedy(oracle, limit_bytes, sy, progress)
    n = len(greedy)
    if n == 1:
        return greedy, oracle

    progress(f"Balancing over {n} parts...", 0.65)
    base = min(layer)
    weights = [float(s - base) for s in layer]
    balanced = _balanced(weights, n)
    # no part without blocks: merge empty ranges into a neighbor
    balanced = _merge_empty(schem, balanced)
    if len(balanced) == n and all(oracle.size(a, b) <= limit_bytes for a, b in balanced):
        gmax = max(oracle.size(a, b) for a, b in greedy)
        bmax = max(oracle.size(a, b) for a, b in balanced)
        if bmax <= gmax:
            return balanced, oracle
    return greedy, oracle


def _merge_empty(schem: Schematic, ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    has = [False] * schem.size[1]
    for b in schem.blocks:
        has[b.y] = True
    out: list[tuple[int, int]] = []
    for a, b in ranges:
        if not any(has[a : b + 1]) and out:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    if len(out) > 1 and not any(has[out[0][0] : out[0][1] + 1]):
        out[1] = (out[0][0], out[1][1])
        out.pop(0)
    return out


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------
@dataclass
class PartResult:
    index: int
    filename: str
    level: str
    y_min: int
    y_max: int
    size_bytes: int
    blocks: int
    block_entities: int
    entities: int


@dataclass
class SplitResult:
    source_name: str
    out_dir: Path
    limit_bytes: int
    parts: list[PartResult]
    manifest: dict
    warnings: list[str] = field(default_factory=list)


def _existing_outputs(out_dir: Path, stem: str) -> list[Path]:
    if not out_dir.is_dir():
        return []
    found = [p for p in out_dir.iterdir() if p.is_file() and p.name == "manifest.json"]
    found += [
        p
        for p in out_dir.iterdir()
        if p.is_file() and p.name.startswith(stem + "_") and p.suffix == ".nbt"
        and p.stem[len(stem) + 1 :].isdigit()
    ]
    return found


def split_schematic(
    schem: Schematic,
    source_name: str,
    limit_bytes: int,
    out_dir: Path,
    stem: str,
    progress: ProgressFn = noop_progress,
    overwrite: bool = False,
) -> SplitResult:
    """Plan, generate and write the parts + manifest.json.

    Nothing is written if: the limit cannot be met, some part exceeds the
    limit, or pre-existing files may not be overwritten.
    """
    if limit_bytes <= 0:
        raise SchematicError("The limit must be greater than zero.")
    out_dir = Path(out_dir)
    old = _existing_outputs(out_dir, stem)
    if old and not overwrite:
        raise SchematicError(
            f"Folder {out_dir} already contains generated files ({len(old)}): "
            "use --force to overwrite them."
        )

    ranges, oracle = plan_ranges(schem, limit_bytes, progress=progress)
    total = len(ranges)
    progress(f"Plan: {total} part(s). Generating files...", 0.7)

    built: list[tuple[str, EncodedPart, bytes]] = []
    for i, (y0, y1) in enumerate(ranges):
        enc, data = oracle.build(y0, y1)
        if len(data) > limit_bytes:  # must never happen: last line of defense
            raise SchematicError(
                f"Part {i + 1} ({format_size(len(data))}) exceeds the limit "
                f"{format_size(limit_bytes)}: no file written."
            )
        built.append((part_filename(stem, i, total), enc, data))
        progress(
            f"{built[-1][0]}: {format_size(len(data))} "
            f"({enc.blocks} blocks, {enc.block_entities} block entities, {enc.entities} entities)",
            0.7 + 0.2 * (i + 1) / total,
        )

    for p in old:
        p.unlink()
    parts: list[PartResult] = []
    for i, (name, enc, data) in enumerate(built):
        write_file_atomic(out_dir / name, data)
        parts.append(
            PartResult(
                i, name, level_name(i, total), enc.y0, enc.y1, len(data),
                enc.blocks, enc.block_entities, enc.entities,
            )
        )

    info = describe(schem)
    manifest = {
        "tool": f"{TOOL_NAME} {TOOL_VERSION}",
        "original": {
            "name": source_name,
            "size_bytes": schem.source_bytes,
            "dimensions": {"x": schem.size[0], "y": schem.size[1], "z": schem.size[2]},
            "data_version": schem.data_version,
            "blocks": info["blocks"],
            "block_entities": info["block_entities"],
            "entities": info["entities"],
            "gzip": schem.compressed,
        },
        "limit_kb": limit_bytes / KB,
        "limit_bytes": limit_bytes,
        "kb_definition": "1 KB = 1024 bytes",
        "parts_count": total,
        "parts": [
            {
                "index": p.index + 1,
                "file": p.filename,
                "level": p.level,
                "size_bytes": p.size_bytes,
                "size_kb": round(p.size_bytes / KB, 2),
                "y_min": p.y_min,
                "y_max": p.y_max,
                "y_offset": p.y_min,
                "height": p.y_max - p.y_min + 1,
                "blocks": p.blocks,
                "block_entities": p.block_entities,
                "entities": p.entities,
            }
            for p in parts
        ],
        "assembly": (
            "Every part keeps the original X and Z size. Place the parts with the same "
            "X/Z origin, each raised by 'y_offset' blocks relative to the first one "
            "(Y 0 = part 1). y_min/y_max are the original Y coordinates."
        ),
    }
    write_manifest(out_dir / "manifest.json", manifest)
    warnings = list(schem.warnings)
    if total > 1 and info["position_references"]:
        warnings.append(
            f"{info['position_references']} position references (X/Y/Z) in block entities "
            "are not modified: if they point to a block in another part (e.g. belts, "
            "linked gears) that link must be checked in game."
        )
    return SplitResult(source_name, out_dir, limit_bytes, parts, manifest, warnings)
