"""Create, convert and restamp migrations with IDs (ADR-504 section 2).

A migration gets its ID when it is created: the UTC time `YYYYMMDDHHMMSS`, or one above the highest ID of every series
of the repository when that is later, so an ID is unique across all series (`hub` and `runner`) and sorts after every
migration the branch already has. The series and their directories come from `.agent/migrations.json`.

    python scripts/new_migration.py <series> <name> --purpose "<one line>" [--requires <stem>]...
        writes <dir>/<id>_<name>.sql with the header `-- <id>_<name>: <purpose>` and one `-- requires: <stem>` line per
        requirement (the required migration must be in the same series)
    python scripts/new_migration.py --convert <file>... [--base <ref>]
        renames numbered migrations of the branch that the base does not have to IDs, in their order, with consecutive
        IDs; the bytes stay, so the checksum stays
    python scripts/new_migration.py --restamp <file> [--base <ref>]
        gives a new ID to a migration of the branch that the base does not have, and to the branch's later migrations of
        the same series, in their order (a duplicate ID, or a requirement on a migration with a larger ID)

Every command refuses a file that is on the base branch (`--base`, default `origin/develop`, read with `git ls-tree`).
It prints one line `<old> -> <new>` per renamed or written file; references to a renamed migration in other files are
left to the caller (the branch keeper rewrites them in the branch's own lines, ADR-386 section 3).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from agent_hub.clock import Clock, system_clock
from agent_runner.store.migration_files import (
    FILE_RE,
    FIRST_ID,
    STEM_RE,
    MigrationFileError,
    check_series,
    read_file,
    stem_of,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DECLARATION = ".agent/migrations.json"
DEFAULT_BASE = "origin/develop"
NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
REQUIRES_LINE = re.compile(r"^([ \t]*--[ \t]*requires:[ \t]*)(\S+)", re.MULTILINE)

BaseFiles = Callable[[Path, str, str], set[str]]
"""`(root, base, directory)` -> the file names of `directory` on the base."""


class ToolError(Exception):
    """A request the tool refuses; the message says why."""


def series_dirs(root: Path) -> dict[str, Path]:
    """The declared series of the repository: name -> directory (`.agent/migrations.json`)."""
    try:
        document = json.loads((root / DECLARATION).read_text(encoding="utf-8"))
        return {str(item["name"]): root / str(item["dir"]) for item in document["series"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ToolError(f"{DECLARATION} is missing or malformed") from error


def highest_id(dirs: dict[str, Path]) -> int:
    """The highest ID of every series on disk, or 0."""
    found = 0
    for directory in dirs.values():
        for path in directory.glob("*.sql"):
            match = FILE_RE.fullmatch(path.name)
            if match is not None and int(match["version"]) >= FIRST_ID:
                found = max(found, int(match["version"]))
    return found


def next_ids(count: int, now: datetime, dirs: dict[str, Path]) -> list[int]:
    """`count` consecutive IDs: from the UTC time `now`, or from one above the highest ID when that is later."""
    start = max(int(now.astimezone(UTC).strftime("%Y%m%d%H%M%S")), highest_id(dirs) + 1)
    return list(range(start, start + count))


def git_base_files(root: Path, base: str, directory: str) -> set[str]:
    """The file names of `directory` on `base` (`git ls-tree`)."""
    result = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "--name-only", f"{base}:{directory}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ToolError(f"cannot read {directory} on {base}")
    return {line for line in result.stdout.splitlines() if line}


def _series_of(path: Path, dirs: dict[str, Path]) -> tuple[str, Path]:
    for series, directory in dirs.items():
        if path.resolve().parent == directory.resolve():
            return series, directory
    raise ToolError(f"{path.name} is not in the directory of a declared series")


def _check(directory: Path, renames: dict[str, str], contents: dict[str, bytes]) -> None:
    """The series after the renames (and new contents) still follows the file rules (no duplicate, gap or bad
    requirement)."""
    files = []
    for path in sorted(directory.glob("*.sql")):
        files.append(read_file(renames.get(path.name, path.name), contents.get(path.name, path.read_bytes())))
    try:
        check_series(files)
    except MigrationFileError as error:
        raise ToolError(f"the series would break the rule {error.rule}: {error.name}") from None


def create(
    root: Path, *, series: str, name: str, purpose: str, requires: Sequence[str], now: datetime
) -> list[tuple[str, str]]:
    """Write a new migration; `[("", <new file>)]`."""
    dirs = series_dirs(root)
    if series not in dirs:
        raise ToolError(f"unknown series {series}; declared: {', '.join(sorted(dirs))}")
    if not 1 <= len(name) <= 64 or not set(name) <= NAME_CHARS:
        raise ToolError("the name must be 1 to 64 of a-z, 0-9 and _")
    if not purpose.strip() or "\n" in purpose:
        raise ToolError("the purpose is one non-empty line")
    for item in requires:
        if STEM_RE.fullmatch(item) is None:
            raise ToolError(f"--requires takes one stem <version>_<name>, not {item!r}")
    directory = dirs[series]
    version = next_ids(1, now, dirs)[0]
    stem = stem_of(version, name)
    header = [f"-- {stem}: {purpose.strip()}", *(f"-- requires: {item}" for item in requires)]
    text = "\n".join(header) + "\n"
    existing = [read_file(path.name, path.read_bytes()) for path in sorted(directory.glob("*.sql"))]
    try:
        check_series([*existing, read_file(f"{stem}.sql", text.encode("utf-8"))])
    except MigrationFileError as error:
        raise ToolError(f"the series would break the rule {error.rule}: {error.name}") from None
    target = directory / f"{stem}.sql"
    target.write_text(text, encoding="utf-8")
    return [("", str(target.relative_to(root)))]


def _own_files(root: Path, paths: Sequence[Path], base: str, base_files: BaseFiles) -> tuple[str, Path, list[Path]]:
    """The series, directory and files of `paths` (resolved); all in one series, each once and none on the base."""
    dirs = series_dirs(root)
    resolved = [path.resolve() for path in paths]
    if len(set(resolved)) != len(resolved):
        raise ToolError("a file is named twice")
    found = {_series_of(path, dirs) for path in resolved}
    if len(found) != 1:
        raise ToolError("the files must belong to one series")
    series, directory = found.pop()
    on_base = base_files(root, base, str(directory.relative_to(root)))
    for path in resolved:
        if not path.is_file():
            raise ToolError(f"{path.name} does not exist")
        if path.name in on_base:
            raise ToolError(f"{path.name} is on {base}; a migration of the base is never renamed")
    return series, directory, resolved


def rewrite_requirements(text: str, stems: dict[str, str]) -> str:
    """`text` with every `-- requires: <old stem>` line naming the new stem of a moved migration."""
    return REQUIRES_LINE.sub(lambda match: match[1] + stems.get(match[2], match[2]), text)


def _rename(
    root: Path, directory: Path, moves: list[tuple[Path, str]], *, rewrite_requires: bool
) -> list[tuple[str, str]]:
    """Rename the files; with `rewrite_requires` also the `-- requires:` lines of the moved files that name a moved
    stem (a restamp of unmerged files may change their bytes, a conversion must not)."""
    stems = {path.name.removesuffix(".sql"): new.removesuffix(".sql") for path, new in moves}
    contents: dict[str, bytes] = {}
    if rewrite_requires:
        for path, _new in moves:
            text = path.read_text(encoding="utf-8")
            contents[path.name] = rewrite_requirements(text, stems).encode("utf-8")
    _check(directory, {path.name: new for path, new in moves}, contents)
    done = []
    for path, new in moves:
        target = directory / new
        if path.name in contents:
            path.write_bytes(contents[path.name])
        path.rename(target)
        done.append((str(path.relative_to(root)), str(target.relative_to(root))))
    return done


def convert(
    root: Path, paths: Sequence[Path], base: str, base_files: BaseFiles, now: datetime
) -> list[tuple[str, str]]:
    """Rename numbered migrations of the branch to consecutive IDs in their order; the bytes stay."""
    _series, directory, files = _own_files(root, paths, base, base_files)
    parsed = []
    for path in files:
        item = read_file(path.name, path.read_bytes())
        if item.is_id:
            raise ToolError(f"{path.name} already has an ID")
        parsed.append((item.version, item.name, path))
    parsed.sort()
    ids = next_ids(len(parsed), now, series_dirs(root))
    moves = [(path, f"{stem_of(new, name)}.sql") for new, (_version, name, path) in zip(ids, parsed, strict=True)]
    return _rename(root, directory, moves, rewrite_requires=False)


def restamp(root: Path, path: Path, base: str, base_files: BaseFiles, now: datetime) -> list[tuple[str, str]]:
    """Give a new ID to a migration of the branch and to the branch's later migrations of the same series."""
    _series, directory, _files = _own_files(root, [path], base, base_files)
    item = read_file(path.name, path.read_bytes())
    if not item.is_id:
        raise ToolError(f"{path.name} has no ID; convert it first")
    on_base = base_files(root, base, str(directory.relative_to(root)))
    later = []
    for other in sorted(directory.glob("*.sql")):
        parsed = read_file(other.name, other.read_bytes())
        if other.name not in on_base and parsed.is_id and parsed.version >= item.version:
            later.append((parsed.version, parsed.name, other))
    later.sort()
    ids = next_ids(len(later), now, series_dirs(root))
    moves = [(other, f"{stem_of(new, name)}.sql") for new, (_version, name, other) in zip(ids, later, strict=True)]
    return _rename(root, directory, moves, rewrite_requires=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path = REPO_ROOT,
    base_files: BaseFiles = git_base_files,
    now: Clock = system_clock,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("target", nargs="*", help="<series> <name> of a new migration")
    parser.add_argument("--purpose", default="", help="one line that says what the new migration does")
    parser.add_argument("--requires", action="append", default=[], help="stem of a migration the new one builds on")
    parser.add_argument("--convert", nargs="+", type=Path, help="numbered migrations of the branch to convert")
    parser.add_argument("--restamp", type=Path, help="a migration of the branch that needs a new ID")
    parser.add_argument("--base", default=DEFAULT_BASE, help="the base branch (default origin/develop)")
    args = parser.parse_args(argv)
    root = root.resolve()
    modes = [bool(args.target), args.convert is not None, args.restamp is not None]
    if sum(modes) != 1:
        parser.error("give either <series> <name>, --convert or --restamp")
    try:
        if args.convert is not None:
            done = convert(root, args.convert, args.base, base_files, now())
        elif args.restamp is not None:
            done = restamp(root, args.restamp, args.base, base_files, now())
        elif len(args.target) == 2:
            done = create(
                root,
                series=args.target[0],
                name=args.target[1],
                purpose=args.purpose,
                requires=args.requires,
                now=now(),
            )
        else:
            parser.error("a new migration needs <series> and <name>")
    except (ToolError, MigrationFileError) as error:
        print(f"new_migration: {error}", file=sys.stderr)
        return 1
    for old, new in done:
        print(f"{old} -> {new}" if old else new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
