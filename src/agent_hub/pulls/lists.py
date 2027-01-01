"""The two lists of a core repository in the hub: its test runs and its response times (ADR-2784).

A core repository keeps one row per test run and one per endpoint in two CSV files (the rule:
`images/harness/topics/tests.md`; the column `ignored_until` is ADR-2777). The pull reader (`agent_hub.pulls.reader`)
asks for the blob IDs of both files on the branches `BRANCHES` in its reconciliation query and reads a file only when
its ID is another one than the hub holds, or when a hub of other rules read it (`mark`). A file may have a folder of
entries beside it (`agent_hub.pulls.list_entries`, ADR-3245): the hub asks for the folder's tree ID as well, one ID
stands for both (`identity`), and the list is the file with its entries. So it does for the values of production beside
a list of response times (`Spec.production`): a row that came back without a run holds its own, and the hub keeps
nothing else of that file.

- `specs`: the files of a repository, by its listed branches; `PATHS` where they lie elsewhere than `DEFAULT`.
- `see`: keeps the IDs GitHub names now (`hub.core_list.seen_sha`, None for a file the branch does not have), marks
  a file GitHub failed on (`failed_at`) and answers the files still to read.
- `reserve`: whether the content may be asked for now, kept before the request (`asked_at`).
- `texts`: the text of a file with its entries.
- `parse`: the rows of a file. A row that has another form, or stands twice, is kept as `unreadable`, never left out; a
  file with another header, or a row without a name the hub can keep, is refused as a whole (`ListUnreadable`).
- `read`: the rows of a list from GitHub's answer, by the two before; one GitHub cut, or that is no text, is refused.
- `row_of`, `fields`, `header`, `written`: a single line of a file, by the same reader.
- `write`: the rows of a file into `hub.core_list_row`; a row the file no longer has gets `gone_at` and stays (E-66).
- `refuse`: a file that was not taken over; the rows of the last one that was stay.

Nothing here judges a row: whether a run is due or red depends on the time of the question, so the reads of the hub
decide it. The hub keeps the values as the file has them.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

from agent_hub import repo_names
from agent_hub.pulls import list_entries
from agent_hub.pulls.derive import storable

TESTS = "test-results"
TIMES = "response-times"
LISTS = (TESTS, TIMES)
BRANCHES = ("develop", "staging")
"""The branches whose lists the hub keeps: the pull requests renew the rows on `develop`, and the release into `main` is
judged on `staging`."""
DEFAULT: Mapping[str, str] = MappingProxyType({TESTS: "docs/test-results.csv", TIMES: "docs/response-times.csv"})
PATHS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "dfxswiss/agent": MappingProxyType(
            {
                TESTS: "docs/platform/test-results.csv",
                TIMES: "docs/platform/measurements/response-times.csv",
            }
        )
    }
)
"""The repositories whose files lie elsewhere than `DEFAULT`, by their lower-case name."""
HEADERS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        TESTS: list_entries.TESTS.header + list_entries.TESTS.fixed,
        TIMES: list_entries.TIMES.header + list_entries.TIMES.fixed,
    }
)
"""The columns of each list; a file or a row from before its maxima (`Form.fixed`), or from before `ignored_until`, is
read as well (ADR-2777 point 1; `_columns`)."""
READER = "7bec0f8a0251"
"""The rules by which this hub reads a file, as a part of every `mark`: the digest of the code that turns GitHub's
answer into rows or refuses it (`read`). `test_the_mark_of_the_reader_is_the_one_of_its_rules` computes it and fails
with the new value once that code changes; with it every hub reads each list once more."""
MAX_ROWS = 5000
"""The rows of a file the hub takes; a longer file is refused as `too_large`."""
MAX_FILES = 3000
"""The entries of a list the hub takes; more are refused as `too_large`. Whoever writes one removes the oldest ones no
row needs, so there are about as many as rows."""
FORMS: Mapping[str, list_entries.Form] = MappingProxyType({TESTS: list_entries.TESTS, TIMES: list_entries.TIMES})
MAX_ENTRY_BYTES = 1024
"""The longest name of a row, the bound of `hub.core_list_row`. A repair names at most 200 bytes (`hub.entry_repair`,
ADR-2778): a row with a longer name has none, but holds no other row of its file back."""
MAX_DURATION = 1e12
MAX_CORES = 100_000
BATCH = 100
"""The rows one statement writes or marks as gone, so that each stays far below its maximum: the history keeps every
one."""
BATCH_BYTES = 20 * 1024
"""The names one statement writes or marks as gone, in bytes: a row's name stands in its row, its key and its history,
so 250 of the longest names wrote 1 MB of WAL in one statement where 250 of today's write a quarter of it (ADR-1191)."""
RUN, NEVER, UNREADABLE = "run", "never", "unreadable"
NO_TIME = frozenset({"", "0"})
"""A time that stands for none: the run or the measurement never was (`images/harness/topics/tests.md`)."""
RESULTS = frozenset({"pass", "fail"})
REFUSALS = frozenset({"unreadable", "too_large"})
_UNTIL = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
_CORES = re.compile(r"[0-9]{1,6}")
_ONE_LINE = re.compile(r"[^\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_WRITTEN = r'(?:"(?:[^"]|"")*"|[^",]*)'
_FIELDS = re.compile(f"{_WRITTEN}(?:,{_WRITTEN})*")
_FIELD = re.compile(f"(?:^|,)({_WRITTEN})")


class ListUnreadable(ValueError):
    """The file is no list the hub knows; `code` is one of `REFUSALS`."""

    def __init__(self, code: str = "unreadable") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Spec:
    """One file of a repository: its branch, its list and its path."""

    branch: str
    list: str
    path: str

    @property
    def expression(self) -> str:
        """The file as a Git revision expression, for GitHub's `object(expression:)`."""
        return f"refs/heads/{self.branch}:{self.path}"

    @property
    def entries(self) -> str:
        """The folder of the entries of the file, in the same way."""
        return self.expression.removesuffix(".csv")

    @property
    def production(self) -> str | None:
        """The file with the values of production beside the file, in the same way; None for a list without one."""
        name = FORMS[self.list].production
        return None if name is None else f"{self.expression.rpartition('/')[0]}/{name}"


@dataclass(frozen=True)
class Wanted:
    """A file still to read, with the ID GitHub named for it (`identity`), its blob ID when that is another one, the
    tree ID of its folder when it has one and the blob ID of its values of production when both are there."""

    spec: Spec
    sha: str
    blob: str | None = None
    tree: str | None = None
    production: str | None = None


@dataclass(frozen=True)
class Row:
    """One row of a list. `state` is `run` (a run or a measurement), `never` (`0` in the file) or `unreadable`;
    `duration` is in seconds for a test run and in ms for an endpoint; `result` and `cores` only a test run has."""

    entry: str
    state: str
    at: datetime | None = None
    duration: float | None = None
    cores: int | None = None
    result: str | None = None
    ignored_until: datetime | None = None
    ignored_unreadable: bool = False
    maximum: float | None = None
    """The maximum response time in ms the row of an endpoint names, None for one that names none."""


def _columns(name: str) -> tuple[tuple[str, ...], ...]:
    """The headers a file of the list may have, the longest first."""
    header = FORMS[name].header
    return tuple(dict.fromkeys((HEADERS[name], header, header[:-1])))


def specs(full_name: str | None, branches: Sequence[str]) -> tuple[Spec, ...]:
    """The files of a repository with these listed branches, in a stable order."""
    paths = repo_names.entry(PATHS, str(full_name)) or DEFAULT
    return tuple(Spec(branch, name, paths[name]) for branch in BRANCHES if branch in branches for name in LISTS)


def identity(blob: str | None, tree: str | None, production: str | None = None) -> str | None:
    """The one ID of a file, the folder of its entries and its values of production: the blob ID without a folder,
    where those values say nothing, None without the file."""
    if blob is None or tree is None:
        return blob
    named = " ".join(filter(None, (blob, tree, production)))
    return hashlib.sha1(named.encode(), usedforsecurity=False).hexdigest()


def mark(sha: str) -> str:
    """What `hub.core_list` keeps of a file with the ID `sha` this hub has read, in `blob_sha` when it took the rows
    over and in `refused_sha` when it refused the file: that ID together with `READER`. A hub that reads by other rules,
    a later one or the one before after a rollback, knows the mark as none of its own and reads the file once more."""
    return hashlib.sha1(f"{sha} {READER}".encode(), usedforsecurity=False).hexdigest()


def texts(name: str, text: str, entries: Mapping[str, str], production: str = "") -> str:
    """The text of the file of the list `name` with its entries, by the text of its values of production (module
    docstring)."""
    if len(entries) > MAX_FILES:
        raise ListUnreadable("too_large")
    try:
        return list_entries.merged_text(FORMS[name], text, entries, production)
    except (csv.Error, ValueError):
        raise ListUnreadable from None


def _time(text: str) -> datetime | None:
    """The UTC time of an ISO 8601 text with a time zone, else None."""
    try:
        found = datetime.fromisoformat(text)
        return None if found.tzinfo is None else found.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _duration(text: str) -> float | None:
    try:
        found = float(text)
    except ValueError:
        return None
    return found if math.isfinite(found) and 0 <= found <= MAX_DURATION else None


def _test(entry: str, values: Sequence[str]) -> Row:
    last_run, seconds, cores, result = values
    if last_run in NO_TIME and not result:  # some lists keep a 0 in the other columns as well
        return Row(entry, NEVER)
    at = _time(last_run)
    known = result if result in RESULTS else None
    return Row(
        entry,
        UNREADABLE if at is None or known is None else RUN,
        at,
        None if at is None else _duration(seconds),
        int(cores) if _CORES.fullmatch(cores) and int(cores) <= MAX_CORES else None,
        known,
    )


def _measurement(entry: str, values: Sequence[str]) -> Row:
    ms, measured_at = values
    if measured_at in NO_TIME and ms in NO_TIME:
        return Row(entry, NEVER)
    at, duration = _time(measured_at), _duration(ms)
    if at is None or duration is None:
        return Row(entry, UNREADABLE)
    return Row(entry, RUN, at, duration)


def _ignored(text: str) -> tuple[datetime | None, bool]:
    """The time of an `ignored_until`, and whether the text is none (the checks fail on it, ADR-2777 point 2)."""
    if not text:
        return None, False
    found = _time(text) if _UNTIL.fullmatch(text) else None
    return found, found is None


def _row(name: str, fields: Sequence[str], columns: int) -> Row:
    """The row of a line below a header of so many `columns`: one with a maximum stands only below a header with it."""
    entry, width = fields[0], len(FORMS[name].header)
    if len(fields) not in map(len, _columns(name)) or len(fields) > max(columns, width):
        return Row(entry, UNREADABLE)
    values = fields[1 : width - 1]
    found = _test(entry, values) if name == TESTS else _measurement(entry, values)
    until, wrong = _ignored(fields[width - 1] if len(fields) >= width else "")
    limit = list_entries.maximum(fields[width]) if len(fields) > width else None
    return Row(entry, found.state, found.at, found.duration, found.cores, found.result, until, wrong, limit)


def _named(entry: str) -> bool:
    return storable(entry) and 1 <= len(entry.encode()) <= MAX_ENTRY_BYTES


def one_line(text: str) -> bool:
    """Whether a text is one line and nothing else: not empty, and without any character that ends a line or a record
    somewhere, or any other control character."""
    return _ONE_LINE.fullmatch(text) is not None


def fields(line: str) -> tuple[str, ...] | None:
    """The fields of a single line of a list as `parse` reads them, None for a text that is not exactly one line with
    one readable record. Whoever judges a line reads it by this alone, so nobody sees another row in it than `parse`.
    The line comes without its end: who splits a file takes the LF or CRLF off first."""
    if not one_line(line):
        return None
    try:
        found = list(csv.reader(io.StringIO(line, newline=""), strict=True))
    except csv.Error:
        return None
    return tuple(found[0]) if len(found) == 1 and found[0] else None


def header(name: str, line: str) -> tuple[str, ...] | None:
    """The columns of a file of the list `name` by its first line, None for one that is no header `parse` takes."""
    found = fields(line)
    return found if found in _columns(name) else None


def written(line: str) -> tuple[str, ...] | None:
    """The `fields` of a line as they are written there, with their quotes; None as well where the two do not agree."""
    read = fields(line)
    if read is None or _FIELDS.fullmatch(line) is None:
        return None
    found = tuple(_FIELD.findall(line))
    plain = tuple(one[1:-1].replace('""', '"') if one.startswith('"') else one for one in found)
    return found if plain == read else None


def row_of(name: str, line: str) -> Row | None:
    """The row of a single line of the list `name`, None when the hub cannot read it (`fields`)."""
    found = fields(line)
    return None if found is None or not _named(found[0]) else _row(name, found, len(HEADERS[name]))


def parse(name: str, text: str) -> tuple[Row, ...]:
    """The rows of the file `text` of the list `name`, in its order (module docstring)."""
    found: dict[str, Row] = {}
    count = 0
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = tuple(next(reader, ()))
        if header not in _columns(name):
            raise ListUnreadable
        for record in reader:
            if not record:
                continue
            count += 1
            if count > MAX_ROWS:
                raise ListUnreadable("too_large")
            entry = record[0]
            if not _named(entry):
                raise ListUnreadable
            found[entry] = Row(entry, UNREADABLE) if entry in found else _row(name, record, len(header))
    except csv.Error:
        raise ListUnreadable from None
    return tuple(found.values())


def read(name: str, text: str | None, entries: Mapping[str, str], production: str, *, cut: bool) -> tuple[Row, ...]:
    """The rows of the list `name` from GitHub's answer (`agent_hub.pulls.graphql.ListText`). One that is no text, or
    whose end GitHub left out, is refused: a list must never lose rows because an answer did."""
    if text is None or cut:
        raise ListUnreadable("too_large" if cut else "unreadable")
    return parse(name, texts(name, text, entries, production))


def see(
    connection: Any, repo: Any, files: Sequence[Spec], found: Mapping[Spec, str | None], now: datetime
) -> tuple[bool, tuple[Wanted, ...]]:
    """Keep the blob IDs GitHub names now for the `files` of `repo` (module docstring): whether one changed, and the
    files whose content the hub neither holds nor refused by its own rules (`mark`). An unchanged ID writes nothing. A
    file that is not in `found` is one GitHub failed on: it stays as it is, with the time of the first failure
    (`failed_at`) until GitHub answers it again."""
    rows = connection.execute(
        "SELECT branch, list, path, seen_sha, seen_at, failed_at, blob_sha, refused_sha FROM hub.core_list"
        " WHERE repo_id = %s",
        (repo.id,),
    ).fetchall()
    stored = {(row[0], row[1]): tuple(row[2:]) for row in rows}
    changed = False
    wanted = []
    for spec in files:
        path, seen, seen_at, failed_at, blob, refused = stored.get((spec.branch, spec.list), (None,) * 6)
        if spec not in found:
            if failed_at is None:
                connection.execute(
                    "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, failed_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, branch, list) DO UPDATE SET"
                    " failed_at = EXCLUDED.failed_at",
                    (repo.org_id, repo.id, spec.branch, spec.list, spec.path, now),
                )
                changed = True
            continue
        sha = found[spec]
        same = path == spec.path and seen == sha and seen_at is not None
        if not same or failed_at is not None:
            connection.execute(
                "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, branch, list) DO UPDATE SET"
                " path = EXCLUDED.path, seen_sha = EXCLUDED.seen_sha, seen_at = EXCLUDED.seen_at, failed_at = NULL",
                (repo.org_id, repo.id, spec.branch, spec.list, spec.path, sha, seen_at if same else now),
            )
            changed = True
        if sha is not None and mark(sha) not in (blob, refused):
            wanted.append(Wanted(spec, sha))
    return changed, tuple(wanted)


def reserve(connection: Any, repo: Any, now: datetime, wait: timedelta) -> bool:
    """Whether the hub may ask GitHub for the content of the lists of `repo` at `now`: its last question lies `wait`
    back. The time of this one is kept before the request, so that neither a failed read nor a restart shortens the
    wait."""
    kept = connection.execute(
        "UPDATE hub.core_list SET asked_at = %s WHERE repo_id = %s AND NOT EXISTS"
        " (SELECT FROM hub.core_list x WHERE x.repo_id = %s AND x.asked_at > %s)",
        (now, repo.id, repo.id, now - wait),
    )
    return bool(kept.rowcount)


_VALUES = (
    *("state", "at", "duration", "cores", "result"),
    *("ignored_until", "ignored_unreadable", "maximum", "gone_at"),
)
_WRITE = (
    "INSERT INTO hub.core_list_row AS r (org_id, repo_id, branch, list, entry, state, at, duration, cores, result,"
    " ignored_until, ignored_unreadable, maximum) SELECT %s, %s, %s, %s, n.* FROM unnest(%s::text[], %s::text[],"
    " %s::timestamptz[], %s::double precision[], %s::integer[], %s::text[], %s::timestamptz[], %s::boolean[],"
    " %s::double precision[]) AS n"
    " ON CONFLICT (repo_id, branch, list, entry) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in _VALUES)
    + " WHERE ("
    + ", ".join(f"r.{column}" for column in _VALUES)
    + ") IS DISTINCT FROM ("
    + ", ".join(f"EXCLUDED.{column}" for column in _VALUES)
    + ")"
)
"""The rows of one batch; an unchanged row is not written, one that came back loses its `gone_at`."""
_GONE = (
    "UPDATE hub.core_list_row SET gone_at = %s WHERE ctid = ANY(ARRAY(SELECT (SELECT r.ctid FROM hub.core_list_row r"
    " WHERE r.repo_id = %s AND r.branch = %s AND r.list = %s AND r.entry = n.entry)"
    " FROM unnest(%s::text[]) AS n (entry)))"
)
"""The rows of one batch, each looked up by its key. With `entry = ANY(...)`, or a join with the names, the plan
PostgreSQL keeps for a repeated statement may read every row the list ever had, also those long gone, and compare each
with the batch (20,000 rows read to mark 250); one lookup per name leaves the planner no such choice (ADR-1191)."""


def _batches(entries: Sequence[str]) -> Iterator[slice]:
    """The parts of `entries` one statement takes each, in order: at most `BATCH` names and `BATCH_BYTES` of them."""
    start = size = 0
    for index, entry in enumerate(entries):
        length = len(entry.encode())
        if index > start and (index - start == BATCH or size + length > BATCH_BYTES):
            yield slice(start, index)
            start, size = index, 0
        size += length
    if start < len(entries):
        yield slice(start, len(entries))


def write(connection: Any, repo: Any, wanted: Wanted, rows: Sequence[Row], now: datetime) -> None:
    """Take over the rows of the file `wanted` (module docstring)."""
    spec = wanted.spec
    key = (repo.id, spec.branch, spec.list)
    for batch in _batches([row.entry for row in rows]):
        part = rows[batch]
        connection.execute(
            _WRITE,
            (
                repo.org_id,
                *key,
                [row.entry for row in part],
                [row.state for row in part],
                [row.at for row in part],
                [row.duration for row in part],
                [row.cores for row in part],
                [row.result for row in part],
                [row.ignored_until for row in part],
                [row.ignored_unreadable for row in part],
                [row.maximum for row in part],
            ),
        )
    held = connection.execute(
        "SELECT entry FROM hub.core_list_row WHERE repo_id = %s AND branch = %s AND list = %s AND gone_at IS NULL", key
    ).fetchall()
    gone = sorted({row[0] for row in held} - {row.entry for row in rows})
    for batch in _batches(gone):
        connection.execute(_GONE, (now, *key, gone[batch]))
    connection.execute(
        "UPDATE hub.core_list SET blob_sha = %s, written_at = %s, refused_sha = NULL, refused = NULL"
        " WHERE repo_id = %s AND branch = %s AND list = %s",
        (mark(wanted.sha), now, *key),
    )


def refuse(connection: Any, repo: Any, wanted: Wanted, code: str) -> None:
    """Keep that the file `wanted` was not taken over, and why (`REFUSALS`); a hub that reads by the same rules does
    not read its ID again (`mark`)."""
    connection.execute(
        "UPDATE hub.core_list SET refused_sha = %s, refused = %s WHERE repo_id = %s AND branch = %s AND list = %s",
        (mark(wanted.sha), code, repo.id, wanted.spec.branch, wanted.spec.list),
    )
