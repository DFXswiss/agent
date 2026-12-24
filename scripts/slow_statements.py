"""The hub's slow statements beside the server's own time for each: the last observation of a part of a storage
comparison (the input `storage_comparison` of `.github/workflows/platform-runner.yml`).

    python scripts/slow_statements.py results.xml postgres.log

`results.xml` is the part's JUnit report. A test that ran a statement over the hub's budget names it there with its
`hub.statement` line, which `tests/platform/hub/statement_budget.py` ends with the pressure of the machine, the time the
garbage collector held the process, and the statement's end. `postgres.log` is the log of the PostgreSQL service, which
names every statement of 50 ms or more (`scripts/ci_postgres_observe.sql`).

One line per `hub.statement` line: the hub's milliseconds, the server's for the same statement (the same text without
its values, ended while the hub timed it), the pressure, the collector's time, the end, the owner and the text. The
server's figure is `under 50` when its log has no such statement: no single entry (parse, bind or execute, each logged
alone) took 50 ms, though together they may have taken more. It is `n/a` when the two cannot be compared:

- the line names no end or no text (a hub in a process of its own, a text the hub shows only as a hash);
- the hub counts it under a fixed name that is not the server's text (`NOT_SERVER_TEXT`: a wait of a pipeline, a
  savepoint and its release, another command of psycopg);
- it is an `executemany` (the line's `executemany`): the hub times the whole batch, and the server logs each row's
  statement alone, and only one of 50 ms or more.

A statement the server logged that stands beside no `hub.statement` line is SQL of the tests' own connections, one
within the budget, or part of a statement that is `n/a`: it is counted once at the end and never as a slow statement of
the hub.

It only prints. It decides nothing and always ends with 0 for files it can read. A slow statement made after the last
test stands in the log of the test step alone, since the report has no test to name it with.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from agent_hub.http import timing

TEXT = r'"(?:[^"\\]|\\.)*"'
HUB = re.compile(
    rf"hub\.statement owner=(?P<owner>{TEXT}) ms=(?P<ms>[0-9.]+) statement=\S+ sql=(?P<sql>{TEXT})(?P<rest>[^\n]*)"
)
"""A `hub.statement` line (`agent_hub.http.timing.Timings.statement_done`) with what the statement budget adds."""
MACHINE = re.compile(r"machine (cpu_some_avg10=\S+ io_some_avg10=\S+ io_full_avg10=\S+)")
PROCESS = re.compile(r"process gc=(?P<gc>\S+) ended=(?P<ended>\d\d:\d\d:\d\d\.\d{3})(?P<batch> executemany)?")
ENTRY = re.compile(r"^\d{4}-\d\d-\d\d (?P<at>\d\d:\d\d:\d\d\.\d{3}) \S+ \[(?P<pid>\d+)\] (?P<message>.*)$")
"""The first line of an entry of the server's log (the image's `log_line_prefix`); a further line starts with a tab."""
DURATION = re.compile(
    r"LOG:  duration: (?P<ms>[0-9.]+) ms  (?:statement|(?:parse|bind|execute) [^:]*): (?P<sql>.*)", re.DOTALL
)
PARAMETER = re.compile(r"%\(\w+\)[sbt]|%[sbt]|\$\d+")
"""A value's place in the client's text (`%s`, `%(name)s`) or in the server's (`$1`)."""
CUT_PARAMETER = re.compile(r"(?:%(?:\(\w*\)?)?|\$)$")
"""A value's place the hub's cut of a long text (`SQL_SHOWN`) left incomplete."""
NOT_SERVER_TEXT = (frozenset(timing._COMMAND_SHAPES) | {timing.PIPELINE_WAIT}) - {"BEGIN", "COMMIT", "ROLLBACK"}
"""The fixed names of the hub that never are the text the server logs: `SAVEPOINT` stands for a text with the
savepoint's name, `PIPELINE WAIT` for no statement at all. The three left out are the texts psycopg sends
(`same_text`)."""
DAY = 86_400.0
SLACK = 0.005
"""Seconds the two ends of a statement's time may lie outside each other: both logs cut the time to milliseconds."""
SERVER_FLOOR = 50
"""`log_min_duration_statement` in milliseconds."""


@dataclass(frozen=True)
class Slow:
    """One `hub.statement` line; its end as the line names it (`clock`, UTC, `n/a` without one) and in seconds of the
    day (`ended`, None without one); `batch`: an `executemany`."""

    owner: str
    ms: float
    sql: str
    pressure: str
    gc: str
    clock: str
    ended: float | None
    batch: bool

    def comparable(self) -> bool:
        """The server's log can name this statement with its time (module docstring)."""
        return not (self.ended is None or self.batch or self.sql.startswith("(") or self.sql in NOT_SERVER_TEXT)


@dataclass
class Logged:
    """One statement of the server's log: when it ended (seconds of the day), its process, milliseconds and text."""

    ended: float
    pid: str
    ms: float
    sql: str
    used: bool = False


def seconds(clock: str) -> float:
    hours, minutes, rest = clock.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(rest)


def folded(text: str) -> str:
    """A statement's text without its values, the same for the client's text and the server's."""
    text = " ".join(timing._LITERALS.sub("?", text).split())
    return PARAMETER.sub("?", text).replace("%%", "%")


def hub_lines(report: Path) -> list[Slow]:
    """The `hub.statement` lines of the JUnit report: from the text of each failure and from the properties of reported
    fixture setup; a line that stands in both the call and the teardown of a test counts once."""
    texts: list[str] = []
    for element in ElementTree.parse(report).iter():
        if element.tag in ("failure", "error"):
            texts.append(element.text or "")
        elif element.tag == "property" and element.get("name") == "slow_fixture_statement":
            texts.append(element.get("value") or "")
    found: dict[str, Slow] = {}
    for match in (match for text in texts for match in HUB.finditer(text)):
        machine, process = MACHINE.search(match["rest"]), PROCESS.search(match["rest"])
        found.setdefault(
            match[0],
            Slow(
                owner=json.loads(match["owner"]),
                ms=float(match["ms"]),
                sql=json.loads(match["sql"]),
                pressure=machine[1] if machine else "pressure=n/a",
                gc=process["gc"] if process else "n/a",
                clock=process["ended"] if process else "n/a",
                ended=seconds(process["ended"]) if process else None,
                batch=bool(process and process["batch"]),
            ),
        )
    return list(found.values())


def server_lines(log: Path) -> list[Logged]:
    """The statements the server logged with their duration, the lines of each joined."""
    entries: list[tuple[str, str, str]] = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        start = ENTRY.match(line)
        if start:
            entries.append((start["at"], start["pid"], start["message"]))
        elif line.startswith("\t") and entries:
            at, pid, message = entries[-1]
            entries[-1] = (at, pid, f"{message}\n{line[1:]}")
    found: list[Logged] = []
    for at, pid, message in entries:
        timed = DURATION.match(message)
        if timed:
            found.append(Logged(seconds(at), pid, float(timed["ms"]), folded(timed["sql"])))
    return found


def same_text(hub: str, server: str) -> bool:
    """The hub shows at most `SQL_SHOWN` characters of a text: a cut one is the start of the server's. Its `BEGIN` also
    stands for one with the transaction's characteristics."""
    if hub == "BEGIN":
        return server == hub or server.startswith("BEGIN ")
    known = folded(CUT_PARAMETER.sub("", hub)) if len(hub) >= timing.SQL_SHOWN else folded(hub)
    return server.startswith(known) if len(hub) >= timing.SQL_SHOWN else server == known


def server_ms(slow: Slow, logged: Iterable[Logged]) -> float | None:
    """The server's milliseconds for the hub's statement `slow`: of the connection whose entry ended closest to it, its
    parse, bind and execute together; None when the server logged none. Each entry answers for one statement only."""
    assert slow.ended is not None
    near: dict[str, list[tuple[float, Logged]]] = {}
    for entry in logged:
        before = (slow.ended - entry.ended + DAY / 2) % DAY - DAY / 2
        if not entry.used and -SLACK <= before <= slow.ms / 1000 + SLACK and same_text(slow.sql, entry.sql):
            near.setdefault(entry.pid, []).append((before, entry))
    if not near:
        return None
    chosen = min(near.values(), key=lambda entries: min(before for before, _ in entries))
    for _, entry in chosen:
        entry.used = True
    return sum(entry.ms for _, entry in chosen)


def compare(slow: Sequence[Slow], logged: Sequence[Logged]) -> list[str]:
    budget = timing.BUDGET_SECONDS * 1000
    lines: list[str] = []
    counts = dict.fromkeys(("over", "between", "under", "n/a"), 0)
    for entry in sorted(slow, key=lambda one: (one.ended is None, one.ended or 0.0)):
        if not entry.comparable():
            kind, server = "n/a", "n/a"
        else:
            ms = server_ms(entry, logged)
            kind = "under" if ms is None else "over" if ms > budget else "between"
            server = f"under {SERVER_FLOOR}" if ms is None else f"{ms:.1f}"
        counts[kind] += 1
        lines.append(
            f"hub={entry.ms:.1f}ms server={server}{'' if server == 'n/a' else 'ms'} {entry.pressure} gc={entry.gc}"
            f" ended={entry.clock} owner={json.dumps(entry.owner)} sql={json.dumps(entry.sql)}"
        )
    lines.append(
        f"{len(slow)} hub.statement line(s) over {budget:.0f} ms; at the server {counts['over']} of them over"
        f" {budget:.0f} ms, {counts['between']} from {SERVER_FLOOR} to {budget:.0f} ms, {counts['under']} under"
        f" {SERVER_FLOOR} ms, {counts['n/a']} not comparable"
    )
    rest = sum(not entry.used for entry in logged)
    lines.append(f"not counted: {rest} statement(s) of {SERVER_FLOOR} ms or more at the server beside no such line")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        sys.stderr.write("usage: slow_statements.py <results.xml> <postgres.log>\n")
        return 2
    report, log = Path(args[0]), Path(args[1])
    if not report.is_file():
        print(f"no {report}: the tests did not end, so no hub.statement line can be compared")
        return 0
    print("\n".join(compare(hub_lines(report), server_lines(log))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
