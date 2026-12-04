"""The times file of `scripts/pytest_shard.py` from measurements of GitHub runs (ADR-552).

    python scripts/shard_times.py merge --out tests/platform/shard_times.json <report or job log>...
    python scripts/shard_times.py plan --times tests/platform/shard_times.json --count 12 [--workers 4]

`merge` reads the reports a shard job writes (`PYTEST_SHARD_REPORT`, a JSON object) or the job logs that hold its line
`pytest-shard-times: {...}` (GitHub's timestamp before it is ignored) and writes the seconds per test file; a file that
several inputs measured keeps the longest time, so one slow run is not hidden by a fast one. `plan` prints, for a count
of shards, the files each shard gets and its expected test time: the sum of its files divided by the xdist workers.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest_shard  # noqa: E402

HEADER = (
    "Seconds per test file measured on GitHub's runners (setup, call and teardown, summed over the xdist workers);"
    " scripts/pytest_shard.py balances the shards with it. Refresh: docs/platform/spec/07-testing.md section 8."
)


def _reports(text: str) -> list[dict[str, Any]]:
    stripped = text.strip()
    if stripped.startswith("{"):
        return [json.loads(stripped)]
    found = []
    for line in text.splitlines():
        at = line.find(pytest_shard.REPORT_PREFIX)
        if at >= 0:
            found.append(json.loads(line[at + len(pytest_shard.REPORT_PREFIX) :]))
    return found


def merge(paths: Sequence[str]) -> dict[str, float]:
    files: dict[str, float] = {}
    for path in paths:
        reports = _reports(Path(path).read_text(encoding="utf-8", errors="replace"))
        if not reports:
            raise SystemExit(f"{path}: no report of scripts/pytest_shard.py")
        for report in reports:
            for name, seconds in report["files"].items():
                files[name] = max(files.get(name, 0.0), float(seconds))
    return files


def plan(times: dict[str, float], count: int, workers: int) -> list[tuple[int, float, list[str]]]:
    assignment = pytest_shard.balance(times, count, times)
    rows = []
    for shard in range(1, count + 1):
        names = sorted(name for name, target in assignment.items() if target == shard)
        rows.append((shard, sum(times[name] for name in names) / workers, names))
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    merging = commands.add_parser("merge")
    merging.add_argument("--out", required=True)
    merging.add_argument("inputs", nargs="+")
    planning = commands.add_parser("plan")
    planning.add_argument("--times", required=True)
    planning.add_argument("--count", type=int, required=True)
    planning.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    if args.command == "merge":
        files = merge(args.inputs)
        payload = {"about": HEADER, "files": {name: round(files[name], 1) for name in sorted(files)}}
        Path(args.out).write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"{len(files)} files, {sum(files.values()) / 60:.1f} minutes in all")
        return 0
    times = pytest_shard.load_times(args.times)
    for shard, seconds, names in plan(times, args.count, args.workers):
        print(f"shard {shard}/{args.count}: {seconds / 60:.1f} min, {len(names)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
