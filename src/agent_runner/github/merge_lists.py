"""The merge of a generated list by its rows, for `github.merge_base` and `github.rebase` (`merge_text`, ADR-3037).

A generated list is a CSV file with one row per name that a script writes from real runs: the last run of every test
(`TESTS`) and the last measurement of every endpoint (`TIMES`). Its header alone tells it (`FORMS`), in every
repository and under every path: no repository names its lists anywhere. A new kind of list is a new entry of `FORMS`.

Two sides that renewed neighbouring rows conflict line by line although nothing is to decide. The rows are merged as
the scripts of the lists resolve such a conflict (`resolved` in `scripts/last_test_results.py` and
`scripts/response_times.py`; `tests/platform/runner/github/test_merge_lists.py` holds both to the same result):

- a row only one side has stays, and a row that one side removed and the other left as it was is gone;
- of a test only one side changed, that side stays, also when it set the row back to an older run;
- of a test both sides changed the newer run stays, and a failed run of the same start goes before one that did not
  fail;
- a run with a time in the future, from a wrong clock, gives way to a real one of the other side unless it failed;
- of an endpoint the measurement of the side that measured it stays. When both sides did, the merge does not decide it:
  a value measured in production goes before a newer one of a test, and no row says where it was measured;
- `ignored_until` follows the row: a good result that replaces another one brings its own, else the side that changed
  the time decides, and the later time when both did.

`merge` answers None for everything it cannot tell for sure, and the conflict stays one for the session: a version that
is no such list, a value of another form, a name twice, a row one side removed and the other renewed, an endpoint both
sides measured. So does the conflict of a list to which both sides gave another file mode (`merge_base.one_mode`).
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from agent_runner.github import merge3

UNTIL = "ignored_until"
"""The last column of every list; a file or a row from before it is read as well."""
SECOND = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
MILLISECOND = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", re.ASCII)
NEVER = "0"
"""The time of a row without a run or a measurement."""
FAST = 100.0
"""A measurement in ms up to this one takes an `ignored_until` back (`BOUND_MS` of `scripts/response_times.py`)."""

Row = tuple[str, ...]
"""The values of a row after its name, `ignored_until` last."""
Rows = dict[str, Row]


@dataclass(frozen=True)
class Form:
    """One kind of list: its header, whether the values of a row have its form, whether `ours` stays instead of
    `theirs` with their ancestor at the time `now` (None: not to be told), whether a row is a good result, and the
    sort key of a name."""

    header: tuple[str, ...]
    valid: Callable[[Row], bool]
    wins: Callable[[Row, Row | None, Row, datetime], bool | None]
    good: Callable[[Row], bool]
    key: Callable[[str], tuple[str, ...]]


def _timed(text: str, form: re.Pattern[str]) -> bool:
    if not form.fullmatch(text):
        return False
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def _number(text: str) -> bool:
    try:
        value = float(text)
    except ValueError:
        return False
    return math.isfinite(value) and value >= 0


def _test_valid(row: Row) -> bool:
    last_run, seconds, _cores, result, _until = row
    if last_run == NEVER:
        return seconds == NEVER and result == ""
    return _timed(last_run, SECOND) and _number(seconds) and result in ("pass", "fail", "")


def _test_wins(ours: Row, old: Row | None, theirs: Row, now: datetime) -> bool:
    """`ours_stays` of `scripts/last_test_results.py`. Times of one form compare as text, and `NEVER` comes before all
    of them."""
    clock = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    ahead = [row[0] > clock and row[3] != "fail" for row in (ours, theirs)]
    if ahead[0] != ahead[1] and NEVER not in (ours[0], theirs[0]):
        return ahead[1]
    mine, held = ours[:-1], theirs[:-1]
    before = None if old is None else old[:-1]
    if held in (mine, before):
        return True
    if mine == before:
        return False
    if ours[0] == theirs[0] and theirs[3] == "fail" and ours[3] != "fail":
        return False
    return ours[0] >= theirs[0]


def _time_valid(row: Row) -> bool:
    ms, at, _until = row
    if NEVER in (ms, at):
        return ms == at
    return _number(ms) and _timed(at, MILLISECOND)


def _time_wins(ours: Row, old: Row | None, theirs: Row, _now: datetime) -> bool | None:
    mine, held = ours[:-1], theirs[:-1]
    before = None if old is None else old[:-1]
    if held in (mine, before):
        return True
    return False if mine == before else None


def _path_first(name: str) -> tuple[str, ...]:
    """`GET /v1/tasks` by its path, then its method."""
    method, _, path = name.partition(" ")
    return path, method


TESTS = Form(
    ("test", "last_run", "duration_seconds", "cpu_cores", "result", UNTIL),
    _test_valid,
    _test_wins,
    lambda row: row[3] == "pass",
    lambda name: (name,),
)
TIMES = Form(
    ("endpoint", "duration_ms", "measured_at", UNTIL),
    _time_valid,
    _time_wins,
    lambda row: row[1] != NEVER and float(row[0]) <= FAST,
    _path_first,
)
FORMS = (TESTS, TIMES)
"""Every generated list the platform merges by its rows: the one place that names them, for every repository."""


def _form(text: str) -> Form | None:
    head = tuple(text.partition("\n")[0].split(","))
    return next((form for form in FORMS if head in (form.header, form.header[:-1])), None)


def _text(data: bytes) -> str | None:
    """The text of a version; the scripts of the lists write no carriage return."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\r" in text else text


def _rows(text: str, form: Form) -> Rows | None:
    """The rows by name, with or without blank lines between them; None for one of another form or a name twice."""
    rows: Rows = {}
    width = len(form.header)
    try:
        lines = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error:
        return None
    for fields in lines[1:]:
        if not fields:
            continue
        if len(fields) not in (width, width - 1):
            return None
        name, *values = fields
        row = tuple(values) if len(fields) == width else (*values, "")
        if name in rows or not form.valid(row) or not (row[-1] == "" or _timed(row[-1], SECOND)):
            return None
        rows[name] = row
    return rows


def _until(ours: Row, old: str, theirs: Row, won: Row, good: bool) -> str:
    """The `ignored_until` of the merged row (`kept_until` in `scripts/response_times.py`)."""
    if good and ours[:-1] != theirs[:-1]:
        return won[-1]
    if ours[-1] == old:
        return theirs[-1]
    if theirs[-1] == old:
        return ours[-1]
    return max(ours[-1], theirs[-1])


def _merged(form: Form, old: Mapping[str, Row], ours: Rows, theirs: Rows, now: datetime) -> Rows | None:
    rows: Rows = {}
    for name in ours.keys() | theirs.keys():
        mine, held, before = ours.get(name), theirs.get(name), old.get(name)
        if mine is None or held is None:
            left = mine or held
            assert left is not None
            if before is None:
                rows[name] = left
            elif before != left:
                return None
            continue
        wins = form.wins(mine, before, held, now)
        if wins is None:
            return None
        won = mine if wins else held
        until = _until(mine, "" if before is None else before[-1], held, won, form.good(won))
        rows[name] = (*won[:-1], until)
    return rows


def _written(form: Form, rows: Rows, *, blank: bool, full: bool) -> bytes:
    """The file as its script writes it: a blank line between two rows when `blank`, the last column in every line when
    `full`, else only in the row that has one."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(form.header if full else form.header[:-1])
    for number, name in enumerate(sorted(rows, key=form.key)):
        if number and blank:
            out.write("\n")
        values = (name, *rows[name])
        writer.writerow(values if full or values[-1] else values[:-1])
    return out.getvalue().encode("utf-8")


def merge(o: bytes | None, a: bytes, b: bytes, *, now: datetime | None = None) -> bytes | None:
    """The merge of the versions `a` and `b` of a generated list with the common ancestor `o` (None: both sides added
    the file); None when it cannot be told for sure (module docstring)."""
    texts = [text for data in (a, b, *(() if o is None else (o,))) if (text := _text(data)) is not None]
    if len(texts) != (2 if o is None else 3):
        return None
    form = _form(texts[0])
    if form is None or any(_form(text) is not form for text in texts):
        return None
    sides = [rows for text in texts if (rows := _rows(text, form)) is not None]
    if len(sides) != len(texts):
        return None
    ours, theirs, *old = sides
    merged = _merged(form, old[0] if old else {}, ours, theirs, now or datetime.now(UTC))
    if merged is None:
        return None
    both = texts[:2]
    blank = any("\n\n" in text for text in both) or all(len(text.splitlines()) < 3 for text in both)
    full = any(text.partition("\n")[0] == ",".join(form.header) for text in both)
    return _written(form, merged, blank=blank, full=full)


def merge_text(
    o: bytes | None,
    a: bytes,
    b: bytes,
    labels: merge3.Labels,
    *,
    rows: bool = True,
    now: datetime | None = None,
) -> tuple[bytes, bool]:
    """`merge3.merge_text`, and where the lines of a generated list conflict, the merge of its rows without one. With
    `rows` false the conflict stays: something beside the rows is to decide, such as two modes of the file. A caller
    whose repeated attempts must give the same bytes names one time `now` for all of them."""
    text, conflicted = merge3.merge_text(o, a, b, labels)
    merged = merge(o, a, b, now=now) if conflicted and rows else None
    return (text, conflicted) if merged is None else (merged, False)
