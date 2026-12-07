"""Static check of the migration series of the repository (ADR-504 sections 1 and 3), part of `make platform-lint`.

Every series that `.agent/migrations.json` declares must load after the rules of `agent_runner.store.migration_files`
(the module the hub and the runner load their series with): names, encoding, no version twice, gapless numbers and
valid requirements. A series that breaks one makes `agent-hub migrate` and the runner's store refuse to start
(`failed files`) and every test that migrates a database fail; this check finds it without a database, in the cheap
static job, also while the platform test workflow does not run.

    python scripts/check_migrations.py [--root <repository>]

It prints one line per broken series, `<series>: <rule>: <file or stem>`, and exits 1; otherwise one line `migrations:
<n> series ok` and exit 0.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_runner.store.migration_files import MigrationFileError, load

REPO_ROOT = Path(__file__).resolve().parents[1]
DECLARATION = ".agent/migrations.json"


def problems(root: Path) -> tuple[int, list[str]]:
    """The number of declared series and one line per series that breaks a rule (or for a broken declaration).

    A declaration without a series is malformed: the check would pass without checking anything. A file of a series
    that cannot be read (a directory named `*.sql`, missing rights) is the rule `unreadable` of its series directory.
    """
    try:
        document = json.loads((root / DECLARATION).read_text(encoding="utf-8"))
        series = [(str(item["name"]), str(item["dir"])) for item in document["series"]]
    except (OSError, ValueError, KeyError, TypeError):
        series = []
    if not series:
        return 0, [f"{DECLARATION} is missing or malformed"]
    found = []
    for name, directory in series:
        if not (root / directory).is_dir():
            found.append(f"{name}: directory {directory} is missing")
            continue
        try:
            load(root / directory)
        except MigrationFileError as error:
            found.append(f"{name}: {error.rule}: {error.name}")
        except OSError:
            found.append(f"{name}: unreadable: {directory}")
    return len(series), found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check every declared migration series without a database.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="the repository (default: this one)")
    args = parser.parse_args(argv)
    count, found = problems(args.root)
    for line in found:
        print(line, file=sys.stderr)
    if found:
        return 1
    print(f"migrations: {count} series ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
