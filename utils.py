"""Shared helpers: errors, formatting, level names, project folders."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Callable, Optional

KB = 1024  # 1 KB = 1024 bytes, everywhere in the program

ROOT_DIR = Path(__file__).resolve().parent
INPUT_DIR = ROOT_DIR / "input"
OUTPUT_DIR = ROOT_DIR / "output"

ProgressFn = Callable[[str, Optional[float]], None]


class SchematicError(Exception):
    """Generic, explicit error: no corrupted file is ever generated."""


class UnsupportedFormatError(SchematicError):
    """Unrecognized or unsupported NBT structure."""


class LayerTooLargeError(SchematicError):
    """A single horizontal layer exceeds the limit on its own."""

    def __init__(self, message: str, layers: list[tuple[int, int]]):
        super().__init__(message)
        self.layers = layers  # [(y, compressed_bytes)]


class IntegrityError(SchematicError):
    """The integrity check failed."""


def format_size(num_bytes: int) -> str:
    """Format as KB (1 KB = 1024 bytes) with one decimal."""
    return f"{num_bytes / KB:.1f} KB"


def level_name(index: int, total: int) -> str:
    """Positional label of a part (index is 0-based, from the bottom)."""
    if total == 1:
        return "Single"
    if index == 0:
        return "Bottom"
    if index == total - 1:
        return "Top"
    return "Middle" if total == 3 else f"Middle {index}"


def part_filename(stem: str, index: int, total: int) -> str:
    """`stem_01.nbt`, ... ordered from bottom to top."""
    width = max(2, len(str(total)))
    return f"{stem}_{index + 1:0{width}d}.nbt"


def safe_stem(path: Path) -> str:
    """File name without extension, sanitized to be used as a folder name."""
    stem = path.stem
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")
    return stem or "schematic"


def default_output_dir(src: Path) -> Path:
    """`output/<schematic name>/` next to main.py."""
    return OUTPUT_DIR / safe_stem(src)


def make_stderr_progress() -> ProgressFn:
    """Progress callback that writes to stderr."""

    def _p(message: str, fraction: Optional[float] = None) -> None:
        prefix = f"[{fraction * 100:5.1f}%] " if fraction is not None else "         "
        print(prefix + message, file=sys.stderr, flush=True)

    return _p


def noop_progress(message: str, fraction: Optional[float] = None) -> None:
    return None


def render_table(headers: list[str], rows: list[list[str]]) -> str:
    """Simple markdown table (also readable in a terminal)."""
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    fmt = "| " + " | ".join(f"{{:<{w}}}" for w in widths) + " |"
    sep = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    out = [fmt.format(*headers), sep]
    out += [fmt.format(*r) for r in rows]
    return "\n".join(out)
