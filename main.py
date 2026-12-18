#!/usr/bin/env python3
"""Create Schematic Splitter -- command line.

Examples:
    python main.py split input/tower.nbt               # 256 KB limit (1 KB = 1024 bytes)
    python main.py split tower.nbt -l 200 -o out/      # custom limit and folder
    python main.py split-all                           # every .nbt in input/
    python main.py info input/tower.nbt                # analysis only, writes nothing
    python main.py verify input/tower.nbt output/tower # re-check already generated parts
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from nbt_parser import describe, read_schematic
from schematic_splitter import TOOL_NAME, TOOL_VERSION, split_schematic
from utils import (
    INPUT_DIR,
    KB,
    LayerTooLargeError,
    SchematicError,
    default_output_dir,
    format_size,
    make_stderr_progress,
    render_table,
    safe_stem,
)
from validator import format_report, validate_split

DEFAULT_LIMIT_KB = 256.0


def _print_info(path: Path, schem) -> None:
    d = describe(schem)
    x, y, z = d["size"]
    print(f"Schematic: {path.name}")
    print(f"  File size:         {format_size(d['source_bytes'])} ({d['source_bytes']} bytes)"
          f", {'gzip' if d['compressed'] else 'uncompressed NBT'}")
    print(f"  Dimensions X,Y,Z:  {x} x {y} x {z}  (volume {d['volume']})")
    print(f"  Blocks:            {d['blocks']}")
    print(f"  Block entities:    {d['block_entities']}"
          + (f"  {d['block_entity_types']}" if d["block_entity_types"] else ""))
    print(f"  Entities:          {d['entities']}")
    print(f"  Palette:           {d['palette_size']} entries ({d['palette_used']} used)")
    print(f"  DataVersion:       {d['data_version']}")
    print(f"  NBT root name:     {d['root_name']!r}")
    if d["top_blocks"]:
        print("  Most frequent blocks: " + ", ".join(f"{n} ({c})" for n, c in d["top_blocks"]))
    if d["extra_tags"]:
        print(f"  Extra tags:        {', '.join(d['extra_tags'])}")
    for w in d["warnings"]:
        print(f"  WARNING: {w}")
    if d["position_references"]:
        print(f"  WARNING: {d['position_references']} position references (X/Y/Z) "
              "inside block entities: if they point to another part they may break.")


def _limit_bytes(kb: float) -> int:
    if kb <= 0:
        raise SchematicError("The limit in KB must be greater than zero.")
    return int(kb * KB)


def cmd_info(args) -> int:
    path = Path(args.file)
    _print_info(path, read_schematic(path))
    return 0


def process_one(path: Path, limit_kb: float, out_dir: Path | None, force: bool, verbose: bool) -> int:
    """Split one schematic, verify it, print the summary. Returns an exit code."""
    progress = make_stderr_progress()
    limit = _limit_bytes(limit_kb)
    schem = read_schematic(path, progress)
    _print_info(path, schem)
    print()
    out_dir = out_dir or default_output_dir(path)
    stem = safe_stem(path)

    result = split_schematic(
        schem, path.name, limit, out_dir, stem, progress=progress, overwrite=force
    )

    progress("Integrity check (re-reading the files from disk)...", 0.92)
    rep = validate_split(schem, out_dir, limit, result.manifest)
    print()
    print(format_report(rep, verbose=verbose))
    if not rep.ok:
        for p in result.parts:
            (out_dir / p.filename).unlink(missing_ok=True)
        (out_dir / "manifest.json").unlink(missing_ok=True)
        print("\nERROR: verification failed, the generated files were deleted.", file=sys.stderr)
        return 1
    progress("Done.", 1.0)

    print(f"\nOriginal schematic: {path.name}")
    print(f"Limit: {limit_kb:g} KB (1 KB = 1024 bytes)")
    print(f"Folder: {out_dir}\n")
    rows = [
        [p.filename, p.level, f"Y {p.y_min}..{p.y_max}", format_size(p.size_bytes)]
        for p in result.parts
    ]
    print(render_table(["Part", "Level", "Y range", "Size"], rows))
    print(f"\n{len(result.parts)} part(s) generated. Manifest: {out_dir / 'manifest.json'}")
    if len(result.parts) > 1:
        print("Rebuild order: bottom (_01) to top; same X/Z origin, each part raised "
              "by its 'y_offset' (see manifest).")
    for w in result.warnings:
        print(f"WARNING: {w}")
    return 0


def cmd_split(args) -> int:
    out = Path(args.output) if args.output else None
    return process_one(Path(args.file), args.limit_kb, out, args.force, args.verbose)


def cmd_split_all(args) -> int:
    in_dir = Path(args.input_dir) if args.input_dir else INPUT_DIR
    files = sorted(p for p in in_dir.glob("*.nbt") if p.is_file()) if in_dir.is_dir() else []
    if not files:
        print(f"ERROR: no .nbt files found in {in_dir}", file=sys.stderr)
        return 1
    failed: list[str] = []
    for i, path in enumerate(files, 1):
        print(f"\n===== [{i}/{len(files)}] {path.name} =====")
        try:
            rc = process_one(path, args.limit_kb, None, args.force, args.verbose)
        except SchematicError as exc:
            print(f"\nERROR: {exc}", file=sys.stderr)
            rc = 1
        if rc != 0:
            failed.append(path.name)
    print(f"\n{len(files) - len(failed)}/{len(files)} schematic(s) split successfully.")
    if failed:
        print("Failed: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


def cmd_verify(args) -> int:
    src = Path(args.file)
    out_dir = Path(args.dir)
    schem = read_schematic(src)
    if args.limit_kb:
        limit = _limit_bytes(args.limit_kb)
    else:
        m = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        limit = int(m["limit_bytes"])
    rep = validate_split(schem, out_dir, limit)
    print(format_report(rep, verbose=True))
    return 0 if rep.ok else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="main.py",
        description=f"{TOOL_NAME} {TOOL_VERSION}: splits Create NBT schematics into "
        "vertical parts under a size limit.",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    def add_common(p):
        p.add_argument("-l", "--limit-kb", type=float, default=DEFAULT_LIMIT_KB,
                       help="max size per part in KB (1 KB = 1024 bytes); default 256")
        p.add_argument("-f", "--force", action="store_true",
                       help="overwrite parts/manifest from a previous run")
        p.add_argument("-v", "--verbose", action="store_true", help="also show the checks that passed")

    sp = sub.add_parser("split", help="split one schematic")
    sp.add_argument("file", help=".nbt schematic")
    sp.add_argument("-o", "--output", help="destination folder (default: output/<schematic name>/)")
    add_common(sp)
    sp.set_defaults(func=cmd_split)

    ap_all = sub.add_parser("split-all", help="split every .nbt in the input/ folder")
    ap_all.add_argument("--input-dir", help="folder to read instead of input/")
    add_common(ap_all)
    ap_all.set_defaults(func=cmd_split_all)

    ip = sub.add_parser("info", help="show information about a schematic")
    ip.add_argument("file")
    ip.set_defaults(func=cmd_info)

    vp = sub.add_parser("verify", help="check already generated parts against the original")
    vp.add_argument("file", help="original schematic")
    vp.add_argument("dir", help="folder with the parts and manifest.json")
    vp.add_argument("-l", "--limit-kb", type=float, help="limit (default: the one in the manifest)")
    vp.set_defaults(func=cmd_verify)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except LayerTooLargeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        for y, s in exc.layers[:10]:
            print(f"  layer Y={y}: {format_size(s)}", file=sys.stderr)
        print("No file was generated.", file=sys.stderr)
        return 1
    except SchematicError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
