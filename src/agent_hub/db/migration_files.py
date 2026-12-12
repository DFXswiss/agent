"""The migration files of one series: names, versions, checksums and requirements (ADR-504 sections 1 and 3).

The hub (`agent_hub.db.migrate`), the runner (`agent_runner.store.migrate`) and `scripts/new_migration.py` read their
series with this module. The runner must not import the hub (00-overview.md section 5), so
`src/agent_hub/db/migration_files.py` and `src/agent_runner/store/migration_files.py` are the same file, byte for byte;
`tests/platform/test_migration_files.py` checks that. The module uses the standard library only.

A file is `<version>_<name>.sql`:

- `version` is a number of four digits (`0001` ...), the series as it was numbered until ADR-504, gapless from 1, or
  an ID of fourteen digits that does not start with 0 (`20261203101530`, the UTC time the file was created). Every ID
  is larger than every number, so numbered files always sort first.
- `name` is 1 to 64 of `a-z`, `0-9` and `_`.

The header of a file - its leading lines that are comments or empty - may name migrations it builds on, one per line:
`-- requires: <version>_<name>`. A required migration must be in the same series and have a smaller version; a header
line that starts like a requirement but is not exactly one stem is refused.

`load` refuses a file that breaks one of these rules with `MigrationFileError`, whose `rule` and `name` name the rule
and the file (never its content): `name` (not `<version>_<name>.sql`), `encoding` (not UTF-8), `duplicate` (a version
twice), `gap` (the numbers are not 1, 2, ... without a gap) or `requires` (a malformed requirement line, or a required
migration that is missing, in another series or not older). `names` holds every file that breaks the rule - for
`duplicate` each file with that version, in name order - and `files` the same as file names, so a refusal names all of
them (the hub release of 2026-12-10 stopped with only `failed files` for two hub migrations numbered 0106).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

NUMBER_DIGITS = 4
ID_DIGITS = 14
FIRST_ID: int = 10_000_000_000_000
"""The smallest ID (the first number of 14 digits); every number is below it."""

FILE_RE = re.compile(r"(?P<version>[0-9]{4}|[1-9][0-9]{13})_(?P<name>[a-z0-9_]{1,64})\.sql")
STEM_RE = re.compile(r"(?:[0-9]{4}|[1-9][0-9]{13})_[a-z0-9_]{1,64}")
REQUIRES_RE = re.compile(r"--[ \t]*requires:[ \t]*(?P<stem>\S+)[ \t]*")
REQUIRES_START_RE = re.compile(r"--[ \t]*requires[ \t]*:", re.IGNORECASE)

RULE_NAME = "name"
RULE_ENCODING = "encoding"
RULE_DUPLICATE = "duplicate"
RULE_GAP = "gap"
RULE_REQUIRES = "requires"


class MigrationFileError(Exception):
    """A migration file breaks a rule; `rule` is the rule, `name` the file name or its stem, `names` every file name or
    stem that breaks it (`name` alone unless given; for `duplicate` all files of the version, `name` among them)."""

    def __init__(self, rule: str, name: str, names: tuple[str, ...] = ()) -> None:
        self.rule = rule
        self.name = name
        self.names = names or (name,)
        super().__init__(f"{rule}: {' '.join(self.names)}")

    @property
    def files(self) -> tuple[str, ...]:
        """`names` as file names: a stem gets its `.sql` (every migration file ends with it)."""
        return tuple(item if item.endswith(".sql") else f"{item}.sql" for item in self.names)


class Entry(Protocol):
    """A file of the migrations directory (a `pathlib.Path` or an `importlib.resources` traversable)."""

    @property
    def name(self) -> str: ...

    def read_bytes(self) -> bytes: ...


class Directory(Protocol):
    """The migrations directory."""

    def iterdir(self) -> Iterable[Entry]: ...


@dataclass(frozen=True)
class MigrationFile:
    """One migration file: version, name, text, the SHA-256 of its bytes and the stems it requires."""

    version: int
    name: str
    text: str
    checksum: str
    requires: tuple[str, ...] = ()

    @property
    def is_id(self) -> bool:
        """The version is an ID (ADR-504), not a number of the series as numbered before."""
        return self.version >= FIRST_ID

    @property
    def stem(self) -> str:
        """`<version>_<name>` as in the file name."""
        return stem_of(self.version, self.name)


def version_text(version: int) -> str:
    """A version as in a file name: four digits for a number, fourteen for an ID."""
    digits = ID_DIGITS if version >= FIRST_ID else NUMBER_DIGITS
    return f"{version:0{digits}d}"


def stem_of(version: int, name: str) -> str:
    """The stem of a migration: its version as in the file name, then the name."""
    return f"{version_text(version)}_{name}"


def requirements(text: str) -> tuple[str, ...]:
    """The stems a migration requires: `-- requires: <stem>` lines of its header, in their order.

    A header line that starts like a requirement (`-- requires:`, any case) but is not exactly one stem raises
    ValueError: a declared dependency never disappears unnoticed.
    """
    found: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("--"):
            break
        if REQUIRES_START_RE.match(line) is None:
            continue
        match = REQUIRES_RE.fullmatch(line)
        if match is None or STEM_RE.fullmatch(match["stem"]) is None:
            raise ValueError("malformed requirement")
        found.append(match["stem"])
    return tuple(found)


def read_file(file_name: str, raw: bytes) -> MigrationFile:
    """One file from its name and bytes; MigrationFileError for a bad name, text that is not UTF-8 or a malformed
    requirement line."""
    match = FILE_RE.fullmatch(file_name)
    if match is None or int(match["version"]) == 0:
        raise MigrationFileError(RULE_NAME, file_name)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise MigrationFileError(RULE_ENCODING, file_name) from None
    try:
        required = requirements(text)
    except ValueError:
        raise MigrationFileError(RULE_REQUIRES, file_name) from None
    return MigrationFile(
        version=int(match["version"]),
        name=match["name"],
        text=text,
        checksum=hashlib.sha256(raw).hexdigest(),
        requires=required,
    )


def check_series(files: Iterable[MigrationFile]) -> list[MigrationFile]:
    """The files in version order, after the series rules: unique versions, gapless numbers, valid requirements."""
    ordered = sorted(files, key=lambda item: (item.version, item.name))
    seen: set[int] = set()
    expected = 1
    for item in ordered:
        if item.version in seen:
            same = tuple(other.stem for other in ordered if other.version == item.version)
            raise MigrationFileError(RULE_DUPLICATE, item.stem, same)
        seen.add(item.version)
        if not item.is_id:
            if item.version != expected:
                raise MigrationFileError(RULE_GAP, item.stem)
            expected += 1
    by_stem = {item.stem: item for item in ordered}
    for item in ordered:
        for required in item.requires:
            target = by_stem.get(required)
            if target is None or target.version >= item.version:
                raise MigrationFileError(RULE_REQUIRES, item.stem)
    return ordered


def load(directory: Directory) -> list[MigrationFile]:
    """Every `*.sql` file of the directory, in version order; other files are ignored."""
    entries = sorted((entry for entry in directory.iterdir() if entry.name.endswith(".sql")), key=lambda e: e.name)
    return check_series(read_file(entry.name, entry.read_bytes()) for entry in entries)
