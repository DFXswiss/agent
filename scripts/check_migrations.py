"""Static check of the migration series of the repository (ADR-504 sections 1 and 3), part of `make platform-lint`.

Every series that `.agent/migrations.json` declares must load after the rules of `agent_runner.store.migration_files`
(the module the hub and the runner load their series with): names, encoding, no version twice, gapless numbers,
valid requirements, and the rules of a migration outside a transaction (`-- transaction: none`): the header exactly
(rule `transaction_header`), only statements of the loader's allow-list (rule `outside`: indexes built or dropped
concurrently, the characters and simple strings its docstring names), only in a series of OUTSIDE_SERIES (rule
`transaction`), and no migration inside a transaction that requires one (rule `requires_outside`).

A series that breaks one makes `agent-hub migrate` and the runner's store refuse to start (`failed files`) and every
test that migrates a database fail; this check finds it without a database, in the cheap static job, also while the
platform test workflow does not run. The declaration is read with the parser of the status `agent/migrations`
(`agent_runner.github.migration_numbers.parse_series`), so both accept the same declarations. Each declared
directory must exist, be readable and hold at least one migration.

    python scripts/check_migrations.py [--root <repository>]

It prints one line per broken series and exits 1: `<series>: <rule>: <file or stem> ...` for a rule of the loader
(every file that breaks it, both of a duplicate, as `MigrationFileError.names` holds them),
`<series>: unreadable: <dir>`, `<series>: directory <dir> is missing` or `<series>: directory <dir> holds no
migration`, or one line for a declaration that is missing or does not fit; otherwise one line `migrations: <n> series
ok` and exit 0.
"""

from __future__ import annotations

import argparse
import stat
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_runner.github.migration_numbers import SERIES_PATH, SeriesError, parse_series
from agent_runner.store.migration_files import MigrationFileError, load

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTSIDE_SERIES = frozenset({"hub"})
"""The series whose run applies migrations outside a transaction (`agent_hub.db.migrate`); the runner's store
(`agent_runner.store.migrate`) runs every file inside one."""


def problems(root: Path) -> tuple[int, list[str]]:
    """The number of declared series and one line per series that breaks a rule (or for a broken declaration).

    A declaration without a series does not fit `parse_series`: the check would pass without checking anything. A
    series directory or file that cannot be read (missing rights, a directory named `*.sql`) is the rule `unreadable`
    of its series directory; a path that does not exist or is no directory is `directory <dir> is missing`. The
    directory is told from an unreadable one with `stat()`, the same on every supported Python version. A series
    directory without any migration is `directory <dir> holds no migration`: a declaration that points at a wrong but
    existing directory would otherwise pass without checking anything.
    """
    try:
        raw = (root / SERIES_PATH).read_bytes()
    except OSError:
        return 0, [f"{SERIES_PATH} is missing or unreadable"]
    try:
        series = parse_series(raw)
    except SeriesError as error:
        return 0, [str(error)]
    found = []
    for item in series:
        directory = root / item.dir
        try:
            mode = directory.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            mode = 0
        except OSError:
            found.append(f"{item.name}: unreadable: {item.dir}")
            continue
        if not stat.S_ISDIR(mode):
            found.append(f"{item.name}: directory {item.dir} is missing")
            continue
        try:
            migrations = load(directory, outside=item.name in OUTSIDE_SERIES)
        except MigrationFileError as error:
            found.append(f"{item.name}: {error.rule}: {' '.join(error.names)}")
            continue
        except OSError:
            found.append(f"{item.name}: unreadable: {item.dir}")
            continue
        if not migrations:
            found.append(f"{item.name}: directory {item.dir} holds no migration")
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
