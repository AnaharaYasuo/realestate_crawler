#!/usr/bin/env python3
"""Run a deterministic shard of unit tests under src/crawler/tests/unit/ (Issue #2686)."""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys


def parse_shard_spec(spec: str) -> tuple[int, int]:
    """Parse '<index>/<total>' (1-based) into (zero_based_idx, total)."""
    parts = spec.strip().split("/")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"Invalid shard spec: {spec!r} (expected '<index>/<total>', e.g. '1/3')")
    index = int(parts[0])
    total = int(parts[1])
    if total < 1 or index < 1 or index > total:
        raise ValueError(f"Shard index out of range: {spec!r}")
    return index - 1, total


def collect_unit_test_files(unit_dir: pathlib.Path) -> list[str]:
    """Collect and sort all pytest unit test files under unit_dir."""
    files = sorted(
        {
            p.as_posix()
            for pattern in ("test_*.py", "*_test.py")
            for p in unit_dir.rglob(pattern)
            if p.is_file()
        }
    )
    return files


def select_shard_files(files: list[str], shard_spec: str) -> list[str]:
    """Select files belonging to shard_spec using deterministic round-robin slicing."""
    idx, total = parse_shard_spec(shard_spec)
    return files[idx::total]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a unit test shard with pytest -n auto")
    parser.add_argument("--shard", required=True, help="Shard spec '<index>/<total>', e.g. '1/3'")
    parser.add_argument("--unit-dir", default="src/crawler/tests/unit", help="Unit test directory")
    parser.add_argument("--dry-run", action="store_true", help="Print selected files without running pytest")
    args, extra_pytest_args = parser.parse_known_args(argv)

    all_files = collect_unit_test_files(pathlib.Path(args.unit_dir))
    selected = select_shard_files(all_files, args.shard)
    print(f"Unit shard {args.shard}: selected {len(selected)}/{len(all_files)} test files.")
    if not selected:
        return 0
    if args.dry_run:
        for path in selected:
            print(path)
        return 0

    cmd = ["pytest", "-n", "auto", *extra_pytest_args, *selected]
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
