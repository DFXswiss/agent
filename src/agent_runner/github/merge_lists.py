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
  the time decides, and the later time when both did;
- the maximum of an endpoint and its reason (`max_ms`, `max_reason`, the owner's rule of 2026-12-30) are those of the
  side that changed them, and the lower maximum when both did (`kept_maximum` in `scripts/response_times.py`). A side
  from before these columns says none, and a row neither side gives one gets the default.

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
"""The last column a run decides; a file or a row from before it is read as well."""
SECOND = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
MILLISECOND = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", re.ASCII)
NEVER = "0"
"""The time of a row without a run or a measurement."""
UNSAID_MS = "500"
"""The maximum in ms of a row that says none, as `scripts/response_times.py` reads and writes it (`DEFAULT_MAX_MS` of
`scripts/list_entries.py`). A runner has neither the scripts nor the hub's code, and merges the lists of repositories
without maxima too, so it names the number itself; `tests/platform/test_maximum.py` holds it to that one. The order of a
measuring VM takes it from here (`agent_runner.ci.measuring`)."""

Row = tuple[str, ...]
"""The values of a row after its name: those a run decides with `ignored_until` last, then those of `Form.fixed`."""
Rows = dict[str, Row]


@dataclass(frozen=True)
class Form:
    """One kind of list: its header, whether the values of a row have its form, whether `ours` stays instead of
    `theirs` with their ancestor at the time `now` (None: not to be told), whether a row is a good result, the sort key
    of a name, and the columns behind those of `header`, which no run changes."""

    header: tuple[str, ...]
    valid: Callable[[Row], bool]
    wins: Callable[[Row, Row | None, Row, datetime], bool | None]
    good: Callable[[Row], bool]
    key: Callable[[str], tuple[str, ...]]
    fixed: tuple[str, ...] = ()

    @property
    def headers(self) -> tuple[tuple[str, ...], ...]:
        """The headers a file may have, the longest first."""
        return tuple(dict.fromkeys((self.header + self.fixed, self.header, self.header[:-1])))

    def widths(self, header: tuple[str, ...]) -> set[int]:
        """The numbers of fields a row below this header may have: those of `fixed` only a header with them allows."""
        return {len(one) for one in self.headers if len(one) <= max(len(header), len(self.header))}

    @property
    def until(self) -> int:
        """The place of `ignored_until` among the values of a row."""
        return len(self.header) - 2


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
    ms, at, _until, maximum, _reason = row
    if maximum and not (_number(maximum) and float(maximum) > 0):
        return False
    if NEVER in (ms, at):
        return ms == at
    return _number(ms) and _timed(at, MILLISECOND)


def _time_wins(ours: Row, old: Row | None, theirs: Row, _now: datetime) -> bool | None:
    mine, held = ours[:2], theirs[:2]
    before = None if old is None else old[:2]
    if held in (mine, before):
        return True
    return False if mine == before else None


def _maximum(fixed: Row) -> float:
    """The maximum in ms the values of `TIMES.fixed` say."""
    return float(fixed[0] or UNSAID_MS)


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
    lambda row: row[1] != NEVER and float(row[0]) <= _maximum(row[-2:]),
    _path_first,
    ("max_ms", "max_reason"),
)
FORMS = (TESTS, TIMES)
"""Every generated list the platform merges by its rows: the one place that names them, for every repository."""


def _head(text: str) -> tuple[str, ...]:
    return tuple(text.partition("\n")[0].split(","))


def _form(text: str) -> Form | None:
    head = _head(text)
    return next((form for form in FORMS if head in form.headers), None)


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
    widths, width = form.widths(_head(text)), len(form.headers[0])
    try:
        lines = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error:
        return None
    for fields in lines[1:]:
        if not fields:
            continue
        if len(fields) not in widths:
            return None
        name, *values = fields
        row = (*values, *[""] * (width - len(fields)))
        until = row[form.until]
        if name in rows or not form.valid(row) or not (until == "" or _timed(until, SECOND)):
            return None
        rows[name] = row
    return rows


def _until(form: Form, ours: Row, old: str, theirs: Row, won: Row) -> str:
    """The `ignored_until` of the merged row `won` (`kept_until` in `scripts/response_times.py`)."""
    at = form.until
    if form.good(won) and ours[:at] != theirs[:at]:
        return won[at]
    if ours[at] == old:
        return theirs[at]
    if theirs[at] == old:
        return ours[at]
    return max(ours[at], theirs[at])


def _fixed(ours: Row, old: Row, theirs: Row) -> Row:
    """The maximum and the reason of the merged row (`kept_maximum` in `scripts/response_times.py`)."""
    if not ours or not (ours[0] and theirs[0]):
        return ours if ours and ours[0] else theirs
    if ours == old:
        return theirs
    if theirs == old:
        return ours
    return min(ours, theirs, key=_maximum)


def _merged(form: Form, old: Mapping[str, Row], ours: Rows, theirs: Rows, now: datetime) -> Rows | None:
    rows: Rows = {}
    at = form.until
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
        chosen = mine if wins else held
        fixed = _fixed(mine[at + 1 :], () if before is None else before[at + 1 :], held[at + 1 :])
        won = (*chosen[: at + 1], *fixed)
        until = _until(form, mine, "" if before is None else before[at], held, won)
        rows[name] = (*won[:at], until, *fixed)
    return rows


def _written(form: Form, rows: Rows, header: tuple[str, ...], *, blank: bool) -> bytes:
    """The file as its script writes it: a blank line between two rows when `blank`, and the columns of `header` in
    every line. A header without `ignored_until` has it only in the row that has one; one with the maxima gives a row
    without one the default."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    at = form.until
    for number, name in enumerate(sorted(rows, key=form.key)):
        if number and blank:
            out.write("\n")
        row = rows[name]
        if form.fixed and len(header) > len(form.header):
            row = (*row[: at + 1], row[at + 1] or UNSAID_MS, *row[at + 2 :])
        elif len(header) < len(form.header) and not row[at]:
            row = row[:at]
        else:
            row = row[: at + 1]
        writer.writerow((name, *row))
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
    return _written(form, merged, max(map(_head, both), key=len), blank=blank)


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
