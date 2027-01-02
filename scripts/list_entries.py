"""The entries beside a list of test runs or response times, so that two branches never conflict in it (ADR-3245).

A list is a CSV file with one row per name (`Form.header`) and a folder of the same name without `.csv`. Whoever renews
rows adds one file to that folder and changes no other: `<time of the entry>-<mark>.csv`, one line per row, without a
header; the mark is random. Nobody ever changes such a file, so git has nothing to merge, also when two branches renew
the same row. The list as it stands is the CSV file with every entry on top (`merged`):

- **The run** (or measurement) of a row is the newest one, whichever branch it came from and in whatever order they
  were merged. Of two with the same time the worse one stays: a failure, or the longer duration. One that lies more
  than `CLOCKS` ahead of its own entry comes from a wrong clock and counts as none.
- **`ignored_until`** is what the newest run that decides it says: a good run takes it back, a line with a time sets
  it, one with `TAKEN_BACK` takes it back by hand, and a bad run without one says nothing. A bad run repeats the time
  its row has, so an older good run of another branch does not take it back. Of one run the later entry decides.
  In the CSV file a bad run may have a time there that is not after the run itself: the nightly measuring run writes it
  in place of a good run. It is that of the run, or the end of the measuring run by the hub's clock when that is
  earlier, so it has come and ignores nothing. It ends what an older entry still says (ADR-3245 point 3).
  When `write` removed a good run because a newer bad one replaced it, a time another branch set before that good run
  holds the bad one if it is merged only then (ADR-3245 point 5).
- **`NEW`** gives a row that never ran, **`GONE`** takes a row away for good: also a later run of a branch that still
  had the row does not bring it back, only an entry with `NEW` after it does. The line with `GONE` has the time of the
  row in the CSV file, which stays gone then too, but one a later run wrote there counts again (`_stays`). So does the
  value of production (`Form.production`) in a row that came back without a run: the nightly measuring run writes it
  there with its old time, and no run would ever replace the line (ADR-3245 point 3).

A line has the mark of its file first and the name last. git takes a removed file and an added one for a renamed file
when half of the larger one is in the other, and a branch that removed a file conflicts with one where git took it for
a renamed one. git compares in pieces, each a line or `PIECE` bytes of one, and only by a hash of each piece with
107,927 values: two pieces that differ count as equal about once in 108,000 pairs. An entry of one short line is one
piece, so that chance alone made a removed entry and any new one a renamed file, and the folders held such pairs. So
each line of a new entry has random characters behind its mark, as many pieces of them as it takes (`salted`) until
the entry is apart from every other file (`apart`): what another entry can repeat, which is every piece without the
mark, and the largest of its pieces with the mark that chance can give another file are less than half of it. For a
small entry these are two, so git takes it for another file only when three of its pieces meet the hash of that
file's pieces at once, and for an entry of one line from before this, which is smaller than half of it, never. A
reader passes over these characters as over the mark.

The chance grows with the entry: each of its pieces meets one of the pieces of a file of its size by their number
in 107,927, so a large entry has many such pieces and one of 107,927 pieces could never be apart. So the rows of one
call are as many entries as it takes for the lines of each to be at most `ENTRY` bytes (`_parts`), and `apart` counts
as many pieces for chance as an entry of its size may meet, those that are the same as one piece. All entries of one
call have the time of the call in their names, because a reader takes the time of an entry from there, and marks in
ascending order, which keep the order a reader takes them in (`_named`).

Each line gets its own random characters, every line one piece more at a time and none more than `SALTED`: all of
them behind one mark made that field longer than a CSV reader takes (131,072 characters) once an entry had some
hundred long lines. So no field grows with the number of lines, and the random characters of an entry are at most as
many as its lines have bytes, twice the room for chance and one piece a line: an entry of 151,776 bytes for 64,800
bytes of rows of 900.

A line that sets a time may say in its first field, after the mark, why its row is ignored: the ID of the task that
repairs it, or the statement or call that took over `FORMER_BOUND_MS`, as `106.2 ms: <statement>` (ADR-3374, `repairs`).
Whoever reads the rows alone passes over that field, so an older reader takes such a line like any other. A later line
with the same time says it again until that time has come (`write`). A time set for an overrun counts for the run
it was given for alone: once a newer run is there, whichever branch or file it came from, the row counts again, also
when the newer run repeats the time and no line says another reason for it. A later line that names a task for the same
run and time lifts that, but only for a time at most `TASK_AHEAD` after its entry. A response time says no reason: the
time of one that was an overrun and is within its maximum now (`outgrown`) holds no newer one either (`_ends`).

`write` also removes files no row needs any more (`Merged.used`), at most `TIDIED` per call and none with a line that
is longer without its random characters, unless each of its lines names a task and its times have come. Before these
characters a new line could repeat more than half of such a longer one, such as the statement of an overrun with a
later time; it stays as before, and a task that follows an overrun still finds it. Both branches may remove the same
one. What a file is superseded by stands in the tree it is removed from, and newer entries only supersede more, so no
order of merges loses the newest one.

A reader holds no lock (`held`): it sees each entry whole or not at all, and each row as it was before a call or as
it is after it.

This file stands twice, byte for byte: in `scripts/`, which the checks run without the hub's code, and in
`src/agent_hub/pulls/`, which the hub runs without the scripts. It needs the standard library alone.
"""

from __future__ import annotations

import csv
import io
import math
import re
import secrets
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

Values = tuple[str, ...]
"""The columns of a row after its name, `ignored_until` last."""
Rows = dict[str, Values]

NEVER, NEW, GONE, TAKEN_BACK = "0", "new", "gone", "0"
"""The time of a row that never ran, and what the column `ignored_until` of an entry may say beside a time."""
CLOCKS = timedelta(minutes=5)
"""How far the clocks of two machines may lie apart."""
STAMP = "%Y%m%dT%H%M%SZ"
FILE = re.compile(r"(\d{8}T\d{6}Z)-[0-9a-f]{8}\.csv", re.ASCII)
TASK = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.ASCII)
"""The ID of a task of agent.dfx.swiss, as a line names it."""
TASK_AHEAD = timedelta(days=3)
"""How far after its entry a time may lie that a task takes over from an overrun; `IGNORE_DAYS` of
`scripts/last_test_results.py`."""
DEFAULT_MAX_MS = 500.0
"""The maximum response time in ms of everything that has none of its own: an endpoint, a page, a statement, a piece of
measured work (owner's rule of 2026-12-30). The one place of this number: the hub, the scripts, the checks, the web
volume gate and the tests read it from here."""
FORMER_BOUND_MS = 100
"""The bound until 2026-12-30: a line says an overrun by it, because lines of that time stay as they were written."""
OVERRUN = re.compile(r"(\d{1,9}(?:\.\d{1,3})?) ms: [^\s\x00-\x1f\x7f][^\x00-\x1f\x7f]{0,299}", re.ASCII)
"""A measured value and its statement or call, as a line names an overrun (`overrun`)."""
PIECE = 64
"""The bytes of a piece git compares two files by; a line ends one earlier (module docstring)."""
PIECES = 2 * PIECE
"""From this length on a line from before the random characters can be half the same as a new one."""
MARK = 8
"""The characters of a mark, and how many random ones a piece needs to be one of its entry alone."""
HEX = b"0123456789abcdef"
HASHES = 107927
"""The values of the hash git compares two pieces by."""
ENTRY = 1024 * PIECE
"""The bytes the lines of one entry have together at most, before their random characters; a longer line stands
alone. Of so many pieces one meets a piece of another such entry by chance about once in 50."""
SALTED = 512
"""The most pieces of random characters one line gets, a quarter of the longest field a CSV reader takes. A line
of about that many pieces, which no list has, keeps what it got and may be less than `apart`."""
TIDIED = 10
READS = 100
"""How often a reader starts again because a call changed the folder meanwhile."""
FIRST = datetime.min.replace(tzinfo=UTC)


class Form(NamedTuple):
    """One kind of list."""

    header: tuple[str, ...]
    time: int
    """The place of the time among the values."""
    never: Values
    """The values of a row that never ran."""
    bad: Callable[[Values], float]
    """How bad a run is: of two with the same time the higher one stays."""
    good: Callable[[Values, float], bool]
    """Whether a run takes the `ignored_until` of its row back, by the maximum of the row (`takes_back`)."""
    fixed: tuple[str, ...] = ()
    """The columns only the CSV file has, after those of `header`: what a person sets and no run or entry changes."""
    limits: Mapping[str, float] = MappingProxyType({})
    """The maximum of each row by its name, `DEFAULT_MAX_MS` for a name it does not hold (`limited`)."""
    production: str | None = None
    """The file beside the list with the values of production, in the form of the list."""
    left: Callable[[Values, float], bool] | None = None
    """Whether a run was an overrun when its time was set and is none by the maximum of the row (`outgrown`); None for a
    list whose runs no duration judges."""

    def limited(self, limits: Mapping[str, float]) -> Form:
        """This form with the maxima of a list."""
        return self._replace(limits=limits)

    def takes_back(self, name: str, values: Values) -> bool:
        """Whether the run `values` of the row `name` takes the `ignored_until` of the row back."""
        return self.good(values, self.limits.get(name, DEFAULT_MAX_MS))

    def has_left(self, name: str, values: Values) -> bool:
        """Whether the run `values` of the row `name` has left the overrun its time was given for."""
        return self.left is not None and self.left(values, self.limits.get(name, DEFAULT_MAX_MS))


NO_ROWS: Mapping[str, Values] = MappingProxyType({})


def _milliseconds(values: Values) -> float:
    try:
        found = float(values[0])
    except ValueError:
        return math.inf
    return found if math.isfinite(found) else math.inf


def maximum(text: str) -> float | None:
    """The maximum in ms a column `max_ms` says, None for one that is no number above 0."""
    try:
        found = float(text)
    except ValueError:
        return None
    return found if math.isfinite(found) and found > 0 else None


def outgrown(milliseconds: float, limit: float) -> bool:
    """Whether a response time was an overrun and is none any more: over the bound of all times given before 2026-12-30,
    and within the maximum `limit` its row has now. A faster one was never an overrun, so whoever ignored its row meant
    what comes after it."""
    return FORMER_BOUND_MS < milliseconds <= limit


TESTS = Form(
    ("test", "last_run", "duration_seconds", "cpu_cores", "result", "ignored_until"),
    0,
    (NEVER, NEVER, "", "", ""),
    lambda values: float(values[3] == "fail"),
    lambda values, _maximum: values[3] == "pass",
)
TIMES = Form(
    ("endpoint", "duration_ms", "measured_at", "ignored_until"),
    1,
    (NEVER, NEVER, ""),
    _milliseconds,
    lambda values, maximum: _milliseconds(values) <= maximum,
    ("max_ms", "max_reason"),
    production="production-values.csv",
    left=lambda values, limit: outgrown(_milliseconds(values), limit),
)
Given = tuple[datetime | str, datetime | str]
"""A run and the time it is ignored until, both as `_when` compares them."""
NO_REASONS: Mapping[Given, str] = MappingProxyType({})


class Merged(NamedTuple):
    rows: Rows
    used: frozenset[str]
    """The files that still decide something of a row."""


def moment(text: str) -> datetime | None:
    """The UTC time of an ISO 8601 text with a time zone, else None, also for a row that never ran."""
    try:
        found = datetime.fromisoformat(text)
        return None if found.tzinfo is None else found.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _when(text: str) -> datetime | str:
    """What a time is compared by: its moment, because two lines may write one time in two forms (`Z`, `+00:00`); a text
    that is no time stands for itself."""
    return moment(text) or text


def overrun(why: str) -> bool:
    """Whether the reason of an ignored row is a measured value over `FORMER_BOUND_MS` with its statement or call."""
    found = OVERRUN.fullmatch(why)
    return found is not None and float(found.group(1)) > FORMER_BOUND_MS


def over_maximum(why: str) -> bool:
    """Whether such a reason names a value over `DEFAULT_MAX_MS`, as one that is given since 2026-12-30 must; one from
    before that day may name a value above `FORMER_BOUND_MS` alone (`overrun`)."""
    return overrun(why) and float(why.partition(" ")[0]) > DEFAULT_MAX_MS


def _line(form: Form, mark: str, name: str, values: Values) -> Values:
    return (mark, values[form.time], *values[: form.time], *values[form.time + 1 :], name)


def text_of(form: Form, mark: str, rows: Mapping[str, Values], tasks: Mapping[str, str] | None = None) -> str:
    """The text of the entry with this mark and these rows; `tasks` says why a row is ignored, where a time is set."""
    named = {name: task for name, task in (tasks or {}).items() if name in rows and moment(rows[name][-1])}
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(
        _line(form, f"{mark} {named.get(name, '')}".rstrip(), name, rows[name]) for name in sorted(rows)
    )
    return out.getvalue()


def read(form: Form, file: str, text: str) -> Rows:
    """The rows of the entry `file`; ValueError for one of another form."""
    rows: Rows = {}
    try:
        for _mark, at, *values, name in filter(None, csv.reader(io.StringIO(text), strict=True)):
            if len(values) != len(form.header) - 2 or name in rows:
                raise ValueError
            rows[name] = (*values[: form.time], at, *values[form.time :])
    except (csv.Error, ValueError) as error:
        raise ValueError(f"{file} is no entry of {form.header[0]} rows") from error
    return rows


def later(file: str, until: str, old: str, why: str) -> str:
    """Why a time is set after a line of the entry `file` that says `why`; `old` is the reason before it. A line without
    a reason leaves the old one. A task takes over from an overrun only for a time at most `TASK_AHEAD` after its entry:
    one further ahead would hide every later failure of the row."""
    if overrun(why):
        return why
    if not TASK.fullmatch(why):
        return old
    ends = moment(until)
    return old if overrun(old) and (ends is None or ends > _entered(file) + TASK_AHEAD) else why


def repairs(form: Form, files: Mapping[str, str]) -> dict[tuple[str, str], str]:
    """The task that repairs a row, or its overrun, by the row's name and the `ignored_until` whose line names it, for
    every line of the entries `files` that sets a time; empty when none does. Of several the latest one decides
    (`later`), also when they write the time in two forms: each form then has the same reason."""
    found: dict[tuple[str, datetime], str] = {}
    forms: dict[tuple[str, str], datetime] = {}
    for file in sorted(files):
        rows = read(form, file, files[file])
        for first, *_values, name in filter(None, csv.reader(io.StringIO(files[file]), strict=True)):
            until, why = rows[name][-1], first.partition(" ")[2]
            if (at := moment(until)) is not None:
                forms[name, until] = at
                found[name, at] = later(file, until, found.get((name, at), ""), why)
    return {(name, until): found[name, at] for (name, until), at in forms.items()}


def lines(form: Form, files: Mapping[str, str]) -> dict[str, list[tuple[str, Values, str]]]:
    """The lines of the entries `files` by the row's name, the oldest entry first: its file, the values and the reason
    after the mark (`reason_of`)."""
    found: dict[str, list[tuple[str, Values, str]]] = {}
    for file in sorted(files):
        rows = read(form, file, files[file])
        for first, *_values, name in filter(None, csv.reader(io.StringIO(files[file]), strict=True)):
            found.setdefault(name, []).append((file, rows[name], first.partition(" ")[2]))
    return found


def reason_of(form: Form, named: Iterable[tuple[str, Values, str]], values: Values) -> str:
    """Why the row `values` is ignored until its time, by the lines `named` of its name (`lines`); empty when none says
    it. Of several of its own run the latest one decides (`later`), whatever a line of another run says. Where none of
    its own run names a reason, the latest task of another one does; an overrun counts for its own run alone."""
    own = other = ""
    ran, until = _when(values[form.time]), _when(values[-1])
    for file, line, why in named:
        if _when(line[-1]) != until:
            continue
        if _when(line[form.time]) == ran:
            own = later(file, values[-1], own, why)
        elif not overrun(why):
            other = later(file, values[-1], other, why)
    return own or other


def reasons(form: Form, files: Mapping[str, str], rows: Mapping[str, Values]) -> dict[str, str]:
    """Why the entries `files` ignore each of `rows` until its time (`reason_of`), empty where none says it."""
    named = lines(form, files)
    return {name: reason_of(form, named.get(name, ()), values) for name, values in rows.items()}


def _entered(file: str) -> datetime:
    """The time in the name of an entry."""
    found = FILE.fullmatch(file)
    if found is None:
        raise ValueError(f"{file} is not named as an entry of a list")
    return datetime.strptime(found.group(1), STAMP).replace(tzinfo=UTC)


def _stays(form: Form, held: Values, file: str, gone: Values) -> bool:
    """Whether the row `held` of the CSV file is a later run than the entry `file`, which took the row away with the
    line `gone`. That line names the time of the row it saw there, which may come from a clock that was ahead."""
    at = moment(held[form.time])
    return at is not None and at > _entered(file) and at != moment(gone[form.time])


def _is(form: Form, held: Values, real: Values | None) -> bool:
    """Whether the row `held` of the CSV file is its value of production `real`, whatever its `ignored_until`."""
    if real is None:
        return False
    at = form.time
    return _when(held[at]) == _when(real[at]) and (held[:at], held[at + 1 : -1]) == (real[:at], real[at + 1 : -1])


def _ends(form: Form, name: str, line: Values, run: Values, why: Mapping[Given, str]) -> tuple[bool, set[Given]]:
    """Whether the time the `line` of the row `name` sets holds the row's newest `run` no more, because it was given for
    another failure alone (module docstring), and what the entries give for the reasons that decide it. `why` are the
    reasons the entries name. A line that names none repeats the time of an earlier run, so the reasons of that time
    count for it: one task among them holds the newer run as well, overruns alone do not. Beside an overrun the tasks
    of that time decide as long as it lasts: without their lines the overrun would be all there is."""
    given, ends = _when(line[form.time]), _when(line[-1])
    newer = given != _when(run[form.time])
    own = why.get((given, ends), "")
    same = {one: reason for one, reason in why.items() if one[1] == ends and reason}
    told = {(given, ends): own} if own else same
    if told and all(map(overrun, told.values())):
        return newer or not own, set(told)
    tasks = {one for one, reason in same.items() if not overrun(reason)}
    return newer and form.has_left(name, line), tasks if len(tasks) < len(same) else set()


def _one(
    form: Form,
    name: str,
    held: Values | None,
    entries: list[tuple[str, Values]],
    why: Mapping[Given, str] = NO_REASONS,
    *,
    real: Values | None = None,
) -> tuple[Values | None, set[str]]:
    """The row `name` from the list file (`held`) and its `entries` in the order of their files, None when it is
    gone, and the files that decide it (module docstring). `why` are the reasons the entries name for its runs and their
    `ignored_until`; `real` is the value of production of the row, if there is one."""
    gone, line = max(((file, values) for file, values in entries if values[-1] == GONE), default=("", form.never))
    live = [(file, values) for file, values in entries if file > gone]
    anew = max((file for file, values in live if values[-1] == NEW), default="")
    if gone and not anew:
        return None, {gone}
    without_run = held  # what the row holds while no run of it counts
    if gone and held is not None and not _stays(form, held, gone, line):
        without_run = held if _is(form, held, real) else None
        held = None
    used = {gone, anew} if gone else set()
    timed: list[tuple[datetime, str, Values]] = [] if held is None else [(moment(held[form.time]) or FIRST, "", held)]
    for file, values in live:
        at = moment(values[form.time])
        if at is None or at <= _entered(file) + CLOCKS:
            timed.append((at or FIRST, file, values))
    runs = [run for run in timed if run[0] != FIRST]
    if runs:
        # the list file goes before an entry it holds already, which then decides nothing
        _at, file, run = max(runs, key=lambda one: (one[0], form.bad(one[2]), one[1] == "", one[1]))
    else:
        file, run = ("", without_run) if without_run is not None else (live[-1][0], form.never)
    used.add(file)
    says = [one for one in timed if one[2][-1] not in ("", NEW) or (one[0] != FIRST and form.takes_back(name, one[2]))]
    until = ""
    if says:
        at, file, values = max(says, key=lambda one: one[:2])
        until = "" if values[-1] == TAKEN_BACK else values[-1]
        # one that takes nothing back decides nothing, and neither does one that repeats the list file, unless another
        # entry of the same run says something else and would decide without it
        # (compared as text: the row takes its text from here, and a check reads one form of it alone)
        of_run = {one[1]: "" if one[2][-1] == TAKEN_BACK else one[2][-1] for one in says if one[0] == at}
        same = "" in of_run and set(of_run.values()) == {until}
        if any(one[2][-1] not in ("", TAKEN_BACK) for one in says) and (values[-1] == TAKEN_BACK or not same):
            used.add(file)
        over, told = _ends(form, name, values, run, why)
        # the list file says no reason, so without its entry the overrun would hold every later failure, and without
        # that of a task an overrun of the same time would end it
        used |= {one for one, line in live if (_when(line[form.time]), _when(line[-1])) in told}
        until = "" if over else until
    return (*run[:-1], until), used - {""}


def merged(
    form: Form, base: Mapping[str, Values], files: Mapping[str, str], production: Mapping[str, Values] = NO_ROWS
) -> Merged:
    """The list of the rows `base` of its CSV file and the texts of its entries by their file name; `production` are the
    values of production by name. ValueError for an entry of another form or name."""
    entries: dict[str, list[tuple[str, Values]]] = {}
    reasons: dict[str, dict[Given, str]] = {}
    told = any(" ms: " in text for text in files.values())  # without an overrun no reason decides a row
    for file in sorted(files):
        _entered(file)
        rows_of = read(form, file, files[file])
        for name, values in rows_of.items():
            entries.setdefault(name, []).append((file, values))
        for (name, until), why in repairs(form, {file: files[file]}).items() if told else ():
            given, of_row = (_when(rows_of[name][form.time]), _when(until)), reasons.setdefault(name, {})
            of_row[given] = later(file, until, of_row.get(given, ""), why)
    rows = dict(base)
    used: set[str] = set()
    for name, found in entries.items():
        held, why_of = rows.pop(name, None), reasons.get(name, NO_REASONS)
        row, needed = _one(form, name, held, found, why_of, real=production.get(name))
        used |= needed
        if row is not None:
            rows[name] = row
    return Merged(rows, frozenset(used))


class Table(NamedTuple):
    """The CSV text of a list, read."""

    header: list[str]
    rows: Rows
    fixed: dict[str, list[str]]
    """The columns `Form.fixed` of each row, none for a text without them, empty for a row from before them."""
    odd: dict[str, list[list[str]]]
    """By name the lines with another number of columns or a name that stands twice."""


def _table(form: Form, text: str) -> Table:
    lines = [line for line in csv.reader(io.StringIO(text, newline=""), strict=True) if line] or [list(form.header)]
    width = len(form.header)
    extra = len(form.fixed) if tuple(lines[0]) == (*form.header, *form.fixed) else 0
    widths = (width - 1, width, width + extra)
    names = Counter(line[0] for line in lines[1:])
    base: Rows = {}
    fixed: dict[str, list[str]] = {}
    odd: dict[str, list[list[str]]] = {}
    for line in lines[1:]:
        if len(line) not in widths or names[line[0]] > 1:
            odd.setdefault(line[0], []).append(line)
        else:
            base[line[0]] = (*line[1:width], *[""] * (width - len(line)))
            fixed[line[0]] = line[width:] or [""] * extra
    return Table(lines[0], base, fixed, odd)


def rows_in(form: Form, text: str) -> Rows:
    """The rows of a CSV text in the form of a list, such as its values of production; a line of another form and a name
    that stands twice are left out. ValueError for a text that is no CSV."""
    try:
        return _table(form, text).rows
    except csv.Error as error:
        raise ValueError(f"no readable CSV of {form.header[0]} rows: {error}") from error


def merged_text(form: Form, text: str, files: Mapping[str, str], production: str = "") -> str:
    """The CSV text of a list with its entries, for a reader that judges its form itself: a row of the file with
    another number of columns, or a name that stands twice, stays as it is unless an entry names it. A row keeps the
    columns `Form.fixed` of its line in the file; one only an entry has gets them empty. `production` is the text of
    the file with the values of production (`Form.production`)."""
    if not files:
        return text
    header, base, fixed, odd = _table(form, text)
    limits = {name: found for name, said in fixed.items() if said and (found := maximum(said[0])) is not None}
    rows = merged(form.limited(limits), base, files, rows_in(form, production)).rows
    none = [""] * (len(form.fixed) if tuple(header) == (*form.header, *form.fixed) else 0)
    entered = {name for file, content in files.items() for name in read(form, file, content)}
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows((name, *values, *fixed.get(name, none)) for name, values in rows.items())
    writer.writerows(line for name, found in odd.items() if name not in entered for line in found)
    return out.getvalue()


def changes(form: Form, old: Mapping[str, Values], new: Mapping[str, Values]) -> Rows:
    """The lines that turn the rows `old` into `new`, none for a row that stays. A run gives way to a newer one alone,
    so a row that loses its run, such as one from a wrong clock, needs more than its line (`write`)."""
    found: Rows = {}
    for name in old.keys() | new.keys():
        before, after = old.get(name), new.get(name)
        if before == after:
            continue
        if after is None:
            found[name] = (*form.never[:-1], GONE)
            continue
        ran = moment(after[form.time]) is not None
        if before is None and not ran and not after[-1]:
            found[name] = (*form.never[:-1], NEW)
            continue
        renewed = before is None or before[:-1] != after[:-1]
        left = "" if before is None or (renewed and ran and form.takes_back(name, after)) else before[-1]
        found[name] = (*after[:-1], after[-1] or (TAKEN_BACK if left else ""))
    return found


# The files.


def folder(file: Path) -> Path:
    """The folder of the entries of the list `file`."""
    return file.with_suffix("")


def production_of(form: Form, file: Path) -> str:
    """The text of the values of production beside the list `file`, empty without their file."""
    place = None if form.production is None else file.with_name(form.production)
    return place.read_text(encoding="utf-8") if place is not None and place.exists() else ""


def held(file: Path) -> dict[str, str]:
    """The texts of the entries of the list `file` by their name; what is no `.csv` file, such as a note, is none. It
    reads again when a call added or removed one meanwhile; ValueError when one cannot be read however often."""
    place = folder(file)

    def listed() -> list[Path]:
        return sorted(place.glob("*.csv")) if place.is_dir() else []

    for _ in range(READS):
        found = listed()
        try:
            texts = {path.name: path.read_text(encoding="utf-8") for path in found}
        except FileNotFoundError:
            continue
        if found == listed():
            return texts
    raise ValueError(f"{place} changed during each of {READS} readings, or a file in it cannot be read")


def write(
    form: Form,
    file: Path,
    base: Mapping[str, Values],
    new: Mapping[str, Values],
    now: datetime,
    *,
    tasks: Mapping[str, str] | None = None,
) -> None:
    """Enter what turns the list `file`, whose own rows are `base`, into the rows `new`, and tidy its folder (module
    docstring); nothing is written when nothing changes. `tasks` says why a row whose time is set now is ignored. The
    caller holds the list from its reading on."""
    files, real = held(file), rows_in(form, production_of(form, file))
    rows = merged(form, base, files, real).rows
    lines = changes(form, rows, new)
    if not lines:
        return
    known = {(name, _when(until)): why for (name, until), why in repairs(form, files).items()}
    ahead = {name: values[-1] for name, values in lines.items() if (moment(values[-1]) or FIRST) > now}
    # a line that keeps the time of its row keeps the reason of the run that counts, whatever another run names
    same = {name: rows[name] for name, until in ahead.items() if name in rows and _when(rows[name][-1]) == _when(until)}
    named = {name: known.get((name, _when(until)), "") for name, until in ahead.items()}
    named |= reasons(form, files, same) | dict(tasks or {})
    lines |= {name: _gone(form, base.get(name)) for name, values in lines.items() if values[-1] == GONE}
    went = {name for one, text in files.items() for name, values in read(form, one, text).items() if values[-1] == GONE}
    back = _anew(form, lines, went - rows.keys())
    added = _named(form, files, [back, lines], now, named)
    found = merged(form, base, files | added, real).rows
    if kept := {name for name in lines if found.get(name) != new.get(name)}:
        # the row holds a run no newer one replaces: it goes, and the entries after that give the new one
        gone = {name: _gone(form, base.get(name)) for name in kept}
        again = changes(form, {}, {name: new[name] for name in kept if name in new})
        added = _named(form, files, [back, lines | gone, _anew(form, again, kept), again], now, named)
    place = folder(file)
    place.mkdir(parents=True, exist_ok=True)
    # for a reader meanwhile (`held`): each entry whole, and the last one first, so that `GONE` finds those after it
    for name in reversed(added):
        part = place / f"{name}.new"
        part.write_text(added[name], encoding="utf-8")
        part.replace(place / name)
    for old in superseded(form, base, files | added, now, real):
        (place / old).unlink(missing_ok=True)


def _gone(form: Form, held: Values | None) -> Values:
    """The line that takes a row away, with the time of the row `held` of the CSV file (`_stays`)."""
    at = NEVER if held is None else held[form.time]
    return (*form.never[: form.time], at, *form.never[form.time + 1 : -1], GONE)


def _anew(form: Form, lines: Rows, names: Collection[str]) -> Rows:
    """The lines that bring those of `names` back which `lines` give a run or an ignored time."""
    return {name: (*form.never[:-1], NEW) for name in names if name in lines and lines[name][-1] not in (NEW, GONE)}


def _named(
    form: Form, files: Iterable[str], entries: Iterable[Rows], now: datetime, tasks: Mapping[str, str]
) -> dict[str, str]:
    """The texts of new entries by their names, in the order of `entries`. All of them have one time, the one of the
    call: a reader takes the time of an entry from its name (`_entered`), so a later second for a later entry of the
    same call would take a measurement of that second for an older one (`_stays`). Their marks keep their order
    instead, random and ascending, since entries are read in the order of their names. The time is later than every
    entry before the call, so that of two calls in one second the second one decides."""
    at = max([now.astimezone(UTC).replace(microsecond=0), *(_entered(name) + timedelta(seconds=1) for name in files)])
    parts = [part for rows in filter(None, entries) for part in _parts(form, rows, tasks)]
    marks: set[str] = set()
    while len(marks) < len(parts):
        marks.add(secrets.token_hex(MARK // 2))
    named = zip(sorted(marks), parts, strict=True)
    return {f"{at.strftime(STAMP)}-{mark}.csv": salted(mark, text_of(form, mark, rows, tasks)) for mark, rows in named}


def _parts(form: Form, rows: Rows, tasks: Mapping[str, str]) -> list[Rows]:
    """`rows` as the rows of so many entries that the lines of each are at most `ENTRY` bytes, a longer line alone:
    a larger entry would meet too many pieces of another file by chance to be apart from it (module docstring)."""
    found: list[Rows] = []
    size = ENTRY
    for name in sorted(rows):
        line = len(text_of(form, "0" * MARK, {name: rows[name]}, tasks).encode())
        if size + line > ENTRY:
            found.append({})
            size = 0
        found[-1][name] = rows[name]
        size += line
    return found


def _mark(file: str) -> str:
    """The mark in the name of an entry. It is read without `FILE`, which is a rule of the hub's reader: a change of
    it would have every hub read each list once more (`READER` of `agent_hub.pulls.lists`)."""
    _entered(file)
    return file.rpartition("-")[2].removesuffix(".csv")


def apart(mark: str, text: str) -> bool:
    """Whether git takes the entry `text` of the file with this mark for another file only when more of its pieces
    meet the hash of a piece of that file at once than chance gives (module docstring). A piece is one of this entry
    alone when it has `MARK` of the random characters its line starts with, the mark first; every other piece may
    stand in another entry as well. What such pieces and the largest of its own that chance may give hold is less than
    half of the entry; pieces of its own that are the same count as one, as large as all of them. These are two and,
    for the `met` ones that a file with as many pieces meets on average (a larger file needs more of them than it
    meets), twice as many and twenty times their root more: three at once for a small entry, and for every other one
    more than one pair in 10^8 meets."""
    start_of, data = mark.encode(), text.encode()
    same, count, whole = 0, 0, True
    own: Counter[bytes] = Counter()
    for line in re.findall(rb"[^\n]*\n|[^\n]+", data):  # as git ends a piece: with a line feed alone
        start = end = int(line.startswith(b'"'))
        if whole and line.startswith(start_of, start):  # the further lines of a quoted field have no mark
            end = len(line) - len(line[start:].lstrip(HEX))
        whole ^= line.count(b'"') % 2 == 1
        for at in range(0, len(line), PIECE):
            piece = line[at : at + PIECE]
            count += 1
            if min(end, at + len(piece)) - max(start, at) < MARK:
                same += len(piece)
            else:
                own[piece] += len(piece)  # git adds up what has one hash, so pieces that are the same meet as one
    met = len(own) * count / HASHES
    by_chance = 2 + int(2 * met + 20 * math.sqrt(met))
    return 2 * (same + sum(sorted(own.values())[-by_chance:])) < len(data)


def _records(text: str) -> list[str]:
    """The lines of an entry as a CSV reader takes them: each with the further lines a quoted field of it has."""
    found: list[str] = []
    whole = True
    for line in re.findall(r"[^\n]*\n|[^\n]+", text):
        if whole:
            found.append(line)
        else:
            found[-1] += line
        whole ^= line.count('"') % 2 == 1
    return found


def salted(mark: str, text: str) -> str:
    """The text of a new entry with random characters behind the mark of each line: one piece more for every line
    until the entry is apart (`apart`), none for one that is so by its lines, and never more than `SALTED`. So no
    field grows with the number of lines: a line has about as many random characters as the lines of its entry are
    long on average."""
    records = _records(text)
    heads = [
        at + len(mark) if record.startswith(mark, at) else 0
        for record, at in ((record, int(record.startswith('"'))) for record in records)
    ]
    found, pieces = text, 0
    while pieces < SALTED and any(heads) and not apart(mark, found):
        pieces += 1
        random = io.StringIO(secrets.token_hex(PIECE * pieces * sum(map(bool, heads)) // 2))
        found = "".join(
            record[:head] + random.read(PIECE * pieces)[len(mark) :] + record[head:] if head else record
            for record, head in zip(records, heads, strict=True)
        )
    return found


def _plain(mark: str, text: str) -> str:
    """The entry without the random characters behind the mark of each line, or of its first one alone."""
    start = re.compile(rf'^("?{re.escape(mark)})[0-9a-f]*')
    return "".join(start.sub(r"\1", record, count=1) for record in _records(text))


def _short(text: str) -> bool:
    return all(len(line.encode()) < PIECES for line in text.splitlines(keepends=True))


def _over(form: Form, file: str, text: str, now: datetime) -> bool:
    """Whether the entry sets times alone that have come by `now`, each with its task."""
    named = repairs(form, {file: text})
    return bool(named) and all(
        TASK.fullmatch(why) and (moment(until) or now) <= now for (_name, until), why in named.items()
    )


def superseded(
    form: Form,
    base: Mapping[str, Values],
    files: Mapping[str, str],
    now: datetime = FIRST,
    production: Mapping[str, Values] = NO_ROWS,
) -> list[str]:
    """The oldest entries that decide nothing any more, at most `TIDIED`, none with a long line (module docstring)."""
    unused = sorted(files.keys() - merged(form, base, files, production).used)
    plain = {file: _plain(_mark(file), files[file]) for file in unused}
    return [file for file in unused if _short(plain[file]) or _over(form, file, files[file], now)][:TIDIED]
