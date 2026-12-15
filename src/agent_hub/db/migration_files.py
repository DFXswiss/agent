r"""The migration files of one series: names, versions, checksums and requirements (ADR-504 sections 1 and 3).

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

The header line `-- transaction: none` (exactly so) marks a migration that runs outside a transaction block, one
statement at a time (`outside_transaction`, `split_statements`), after the transaction of every other pending file of
the run; only the hub's migration run applies such files (`agent_hub.db.migrate`, `load(..., outside=True)`). The
header is read as PostgreSQL reads the file: lines end at `\n` or `\r` only (where a `--` comment ends, `_lines`),
and only spaces and tabs are stripped. A line of any file that holds `-- transaction:` (in any case, with spaces or
tabs) but is not exactly the header, or is not in the header block, is refused (rule `transaction_header`), so no
file meant to run outside a transaction runs inside one.

Such a file exists only to build or drop indexes concurrently, so it takes an allow-list and refuses everything else
(rule `outside`). The whole file, comment lines included, holds only `\n`, the tab and the printable characters of
ASCII (0x20 to 0x7E): no `\r` (so no line ends otherwise than PostgreSQL's comments end), no other control character
(no `\f` or `\v`, which PostgreSQL's lexer takes as whitespace) and nothing outside ASCII (no Unicode line or paragraph
separator, no other space). Lines are split at `\n` only and stripped of spaces and tabs only. The file holds blank
lines and whole-line comments (a line whose first non-blank characters are `--`) between statements, and statements
that begin with `CREATE INDEX CONCURRENTLY`, `CREATE UNIQUE INDEX CONCURRENTLY` or `DROP INDEX CONCURRENTLY` (any
case, spaces, tabs and line breaks between the words), hold only letters and digits of ASCII, `_`, spaces, tabs, line
breaks, `. , ( ) = < > ! + - * / : [ ]` and simple strings, never `--` or `/*`, have balanced parentheses and end with
a `;` as the last non-blank character of a line. A simple string is `'...'` of letters and digits of ASCII, `_`, `.`,
`-` and spaces (no quote inside, so no doubled quote), and its opening quote follows no letter, digit or `_` (so no
`E'...'` or other prefixed form). A file that passes is split exactly as PostgreSQL splits it: its only line end is
`\n`, which ends a `--` comment for PostgreSQL as for `split_statements`; it holds no comment that could hide a `;` or
start inside a statement (every `--` begins a whole line between statements, no `/*` exists), no quoted form other
than the simple string (no `"`, `$`, backslash or prefix can open another), and a simple string holds no `;` and no
quote; so every `;` is a token of its own outside any string, and the only one of a statement is its last character,
at parenthesis depth 0, where PostgreSQL ends the statement too.

A migration inside a transaction must not require one outside a transaction (`-- requires:`): the hub applies the
latter after the transaction of the former, whatever their versions.

`load` refuses a file that breaks one of these rules with `MigrationFileError`, whose `rule` and `name` name the rule
and the file (never its content): `name` (not `<version>_<name>.sql`), `encoding` (not UTF-8), `duplicate` (a version
twice), `gap` (the numbers are not 1, 2, ... without a gap), `requires` (a malformed requirement line, or a required
migration that is missing, in another series or not older), `transaction_header` (a near-miss of the header),
`outside` (a migration outside a transaction outside the allow-list), `transaction` (a migration outside a
transaction in a series whose run does not apply such files) or `requires_outside` (a migration inside a transaction
that requires one outside a transaction). `names` holds every file that breaks the rule - for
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
OUTSIDE_HEADER = "-- transaction: none"
"""The header line of a migration outside a transaction, exactly (after stripping the line)."""
OUTSIDE_START_RE = re.compile(r"--[ \t]*transaction[ \t]*:", re.IGNORECASE)
"""A line that holds something like that header: it must be exactly the header, in the header block."""
OUTSIDE_FORM_RE = re.compile(
    r"(CREATE[ \t\n]+(UNIQUE[ \t\n]+)?INDEX|DROP[ \t\n]+INDEX)[ \t\n]+CONCURRENTLY[ \t\n]", re.IGNORECASE | re.ASCII
)
"""The forms a statement outside a transaction may begin with."""
BLANK = " \t"
"""What a line of a migration is stripped of: spaces and tabs, nothing else (never `str.strip()`)."""
FILE_CHARS = frozenset("\n\t" + "".join(chr(code) for code in range(0x20, 0x7F)))
r"""The characters of a whole migration outside a transaction: `\n`, the tab and printable ASCII."""
_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
STATEMENT_CHARS = frozenset(_LETTERS + " \t\n.,()=<>!+-*/:[]'")
"""The characters of a statement outside a transaction (the quote opens a simple string)."""
STRING_CHARS = frozenset(_LETTERS + ".- ")
"""The characters inside a simple string."""

RULE_NAME = "name"
RULE_ENCODING = "encoding"
RULE_DUPLICATE = "duplicate"
RULE_GAP = "gap"
RULE_REQUIRES = "requires"
RULE_OUTSIDE = "outside"
RULE_TRANSACTION = "transaction"
RULE_REQUIRES_OUTSIDE = "requires_outside"
RULE_TRANSACTION_HEADER = "transaction_header"
OUTSIDE_SERIES = frozenset({"hub"})
"""The series whose run applies migrations outside a transaction (`agent_hub.db.migrate`); the runner's store
(`agent_runner.store.migrate`) runs every file inside one. `scripts/check_migrations.py` and `scripts/new_migration.py`
check a series with `outside=<series> in OUTSIDE_SERIES`."""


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


def _lines(text: str) -> list[str]:
    r"""The lines of a migration as PostgreSQL ends a `--` comment: at `\n` or `\r`, and nowhere else (never
    `str.splitlines()`, which also breaks at `\f`, `\v`, `\x1c` to `\x1e`, U+0085, U+2028 and U+2029); each stripped
    of spaces and tabs only."""
    return [line.strip(BLANK) for line in re.split("[\r\n]", text)]


def outside_transaction(text: str) -> bool:
    """The header of the migration - its leading lines that are comments or empty - holds `-- transaction: none`."""
    for line in _lines(text):
        if line and not line.startswith("--"):
            return False
        if line == OUTSIDE_HEADER:
            return True
    return False


def check_outside_header(text: str) -> None:
    """ValueError for a line that holds something like the header `-- transaction: none` (`OUTSIDE_START_RE`) but is
    not exactly it, or not in the header block (module docstring)."""
    header = True
    for line in _lines(text):
        header = header and (not line or line.startswith("--"))
        if OUTSIDE_START_RE.search(line) is not None and not (header and line == OUTSIDE_HEADER):
            raise ValueError("near-miss header")


def check_outside_chars(text: str) -> None:
    r"""ValueError for a character of a migration outside a transaction other than `\n`, the tab and printable ASCII
    (`FILE_CHARS`, module docstring), anywhere in the file, comment lines included."""
    if not set(text) <= FILE_CHARS:
        raise ValueError("character outside the allow-list of the file")


def check_statement(statement: str) -> None:
    """ValueError unless the statement is in the allow-list of a migration outside a transaction (module docstring):
    one of the fixed forms, only the allowed characters, simple strings, no `--` or `/*`, balanced parentheses, and its
    only `;` as its last character."""
    if not statement.endswith(";") or OUTSIDE_FORM_RE.match(statement) is None:
        raise ValueError("not an index statement")
    depth, string = 0, False
    for at, char in enumerate(statement[:-1]):
        after = statement[at + 1]
        if string:
            if char == "'":
                if after == "'":
                    raise ValueError("doubled quote")
                string = False
            elif char not in STRING_CHARS:
                raise ValueError("character in a string")
            continue
        if char not in STATEMENT_CHARS or (char, after) in (("-", "-"), ("/", "*")):
            raise ValueError("character")
        string = char == "'"
        if string and at > 0 and statement[at - 1] in _LETTERS:
            raise ValueError("prefixed quote")  # `E'...'`, `B'...'`, `X'...'`, `N'...'`, `date'...'`
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth < 0:
            raise ValueError("parentheses")
    if string or depth != 0:
        raise ValueError("unterminated string or parentheses")


def split_statements(text: str) -> list[str]:
    r"""The statements of a migration outside a transaction, without the comments and blank lines between them: a
    statement ends with the line whose last non-blank character is `;`. ValueError for every text outside the
    allow-list (module docstring, `check_outside_chars`, `check_statement`): a comment or blank line is taken only
    between statements, and a statement without its `;` at the end of the text is refused. Lines end at `\n` only,
    the only line end the file may hold."""
    check_outside_chars(text)
    found: list[str] = []
    lines: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip(BLANK)
        if not lines and (not line or line.startswith("--")):
            continue
        lines.append(raw)
        if line.endswith(";"):
            statement = "\n".join(lines).strip(BLANK + "\n")
            check_statement(statement)
            found.append(statement)
            lines = []
    if lines:
        raise ValueError("statement without its semicolon")
    return found


def read_file(file_name: str, raw: bytes) -> MigrationFile:
    """One file from its name and bytes; MigrationFileError for a bad name, text that is not UTF-8, a malformed
    requirement line, a near-miss of the header `-- transaction: none` or a migration outside a transaction outside
    the allow-list."""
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
    try:
        check_outside_header(text)
    except ValueError:
        raise MigrationFileError(RULE_TRANSACTION_HEADER, file_name) from None
    if outside_transaction(text):
        try:
            split_statements(text)
        except ValueError:
            raise MigrationFileError(RULE_OUTSIDE, file_name) from None
    return MigrationFile(
        version=int(match["version"]),
        name=match["name"],
        text=text,
        checksum=hashlib.sha256(raw).hexdigest(),
        requires=required,
    )


def check_series(files: Iterable[MigrationFile]) -> list[MigrationFile]:
    """The files in version order, after the series rules: unique versions, gapless numbers, valid requirements, none
    of a migration inside a transaction on one outside a transaction."""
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
            if outside_transaction(target.text) and not outside_transaction(item.text):
                raise MigrationFileError(RULE_REQUIRES_OUTSIDE, item.stem)
    return ordered


def check_outside_series(files: Iterable[MigrationFile], *, outside: bool) -> None:
    """MigrationFileError (rule `transaction`, every such file named) for a migration outside a transaction in a series
    whose run does not apply such files (`outside` False; `OUTSIDE_SERIES` names the series whose run does)."""
    marked = tuple(item.stem for item in files if outside_transaction(item.text))
    if marked and not outside:
        raise MigrationFileError(RULE_TRANSACTION, marked[0], marked)


def load(directory: Directory, *, outside: bool = False) -> list[MigrationFile]:
    """Every `*.sql` file of the directory, in version order; other files are ignored. `outside`: the series' runner
    applies migrations outside a transaction (the hub's); without it a file with that header is refused (rule
    `transaction`, every such file named)."""
    entries = sorted((entry for entry in directory.iterdir() if entry.name.endswith(".sql")), key=lambda e: e.name)
    files = check_series(read_file(entry.name, entry.read_bytes()) for entry in entries)
    check_outside_series(files, outside=outside)
    return files
