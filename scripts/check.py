#!/usr/bin/env python3
"""Validate the package and run the test suite locally, one process per test file."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys


def execute(root: Path, command: list[str]) -> tuple[int, str]:
    try:
        result = subprocess.run([sys.executable, *command], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", check=False)
    except OSError as error:
        return 1, f"FAILED: {error}\n"
    return result.returncode, result.stdout


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent),
                        help="Pack checkout to validate; defaults to this script's checkout")
    parser.add_argument("--jobs", type=int, default=min(6, os.cpu_count() or 1), help="Test files to run at once")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not (root / "scripts/validate.py").is_file() or not (root / "tests").is_dir():
        parser.error("Expected a pack checkout with scripts/validate.py and tests/.")

    code, output = execute(root, ["scripts/validate.py"])
    print(output, end="")
    print(f"Package validation: {'PASS' if code == 0 else 'FAIL'} (exit {code})", flush=True)
    invalid, failed = code != 0, False

    files = sorted(p.name for p in (root / "tests").glob("test_*.py"))
    total = 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        runs = pool.map(lambda name: execute(root, ["-m", "unittest", "discover", "-s", "tests", "-p", name]), files)
        for name, (code, output) in zip(files, runs):
            # Some unittest versions return zero even when discovery runs nothing.
            found = re.search(r"Ran (\d+) tests? in", output)
            count = int(found.group(1)) if found else 0
            total += count
            passed = code == 0 and count > 0
            failed |= not passed
            print(f"{name}: {'pass' if passed else 'FAIL'} ({count} tests)", flush=True)
            if not passed:
                print(output)
    if not total:
        failed = True
        print("No executed test count found; do not treat empty discovery as a pass.", file=sys.stderr)
    print(f"Local tests: {'FAIL' if failed else 'PASS'} ({total} tests)")
    return 1 if invalid or failed else 0


if __name__ == "__main__":
    sys.exit(main())
