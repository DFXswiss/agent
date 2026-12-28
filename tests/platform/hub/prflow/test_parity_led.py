"""U-HUB-prflow parity (when the hub led, and which day is due): `agent_hub.prflow.parity_led` and the choice of a day
in `agent_hub.prflow.parity_store` (ADR-1661 section 6 step 3), without a database.

`Kept` answers the statements of both from lists of rows as PostgreSQL does; `test_parity.py` runs the same against a
real one, and `test_parity_waits.py` asks the coordinator's machine for the reasons that prove that the hub leads.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.prflow import parity_led, parity_store
from agent_hub.prflow.parity_store import BEGUN, COMPARED, RULES, Due, Repo
from agent_hub.prflow.parity_waits import EVER, PASS

AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
ORG, WG, REPO = (UUID(f"01930000-0000-7000-8000-00000000000{n}") for n in (2, 3, 4))
DAY = AT.date()
NOW = datetime.fromisoformat("2026-11-21T12:00:00+00:00")
"""The compared day ended and settled by then."""


def _at(minutes: float) -> datetime:
    return AT + timedelta(minutes=minutes)


class Kept:
    """The starts and stops, the coordinators' rows (minute, reason, actor) and the earlier results the hub kept."""

    def __init__(self, processes: list[tuple[str, float]], rows: list[tuple[Any, ...]] | None = None) -> None:
        self.processes = [(kind, _at(minutes)) for kind, minutes in processes]
        self.rows = [(n, _at(m), reason, *(actor or ["hub"])) for n, (m, reason, *actor) in enumerate(rows or [], 1)]
        self.results: list[tuple[Any, ...]] = []
        self.asked = 0

    def execute(self, statement: str, params: tuple[Any, ...]) -> SimpleNamespace:
        self.asked += 1
        found = self._answer(statement, params)
        return SimpleNamespace(fetchall=lambda: found, fetchone=lambda: found[0] if found else None)

    def _answer(self, statement: str, params: tuple[Any, ...]) -> list[Any]:
        if statement == parity_led.PROCESSES:
            before = [at for kind, at in self.processes if kind == "start" and at <= params[0]]
            return [row for row in self.processes if row[1] >= max(before, default=params[1])][: params[2]]
        if statement == parity_led.POSITION:
            return [(seq,) for seq, at, *_ in self.rows if at <= params[1]][-1:]
        if statement == parity_store.EARLIER:
            return [row for row in self.results if params[2] < -row[0] < params[3]][: params[4]]
        since, until, proofs, _, position, most = params
        newest = statement == parity_led.NEWEST_PROOF
        page = [row for row in self.rows if (row[0] < position if newest else row[0] > position)]
        page = page[::-1][:most] if newest else page[:most]
        if not page:
            return [(0, None, None, None, None)]
        times = [row[1] for row in page]
        proven = [at for _, at, reason, actor in page if reason in proofs and actor == "hub" and since <= at <= until]
        return [(len(page), page[-1][0], min(times), max(times), proven[0] if proven else None)]


def _led(kept: Kept, *, leads: bool = False, since: float = 0, now: float = 600) -> list[tuple[float, float | None]]:
    found = parity_led.led(kept, ORG, WG, _at(since), _at(now), leads=leads)
    minute = timedelta(minutes=1)
    return [((begin - AT) / minute, None if end is None else (end - AT) / minute) for begin, end in found]


PROOF = "fix_running"
LED: dict[str, tuple[list[tuple[str, float]], list[tuple[Any, ...]], bool, list[tuple[float, float | None]]]] = {
    "one proof proves all of a process with a stop": (
        [("start", -30), ("stop", 100)],
        [(50, PROOF)],
        False,
        [(-28, 100)],
    ),
    "a process without a proof did not lead": ([("start", -30), ("stop", 100)], [(50, "work_running")], True, []),
    "nor by the word of a device": ([("start", -30), ("stop", 100)], [(50, PROOF, "device")], False, []),
    "nor by a proof within a pass of its start": ([("start", 0), ("stop", 100)], [(1, PROOF)], False, []),
    "nor by one from after its stop": ([("start", 0), ("stop", 100)], [(50, "turn_open"), (101, PROOF)], False, []),
    "a start with a stop at once is none": ([("start", 0), ("stop", 1)], [(1, PROOF)], False, []),
    "a crash proves what lies between its proofs": (
        [("start", 0), ("start", 100), ("stop", 200)],
        [(10, PROOF), (40, PROOF), (70, PROOF), (90, "turn_open"), (150, "turn_open")],
        False,
        [(12, 70)],
    ),
    "one proof of a crash proves no time": ([("start", 0), ("start", 100)], [(10, PROOF)], False, []),
    "a restart within a pass is no break": (
        [("start", 0), ("stop", 100), ("start", 102), ("stop", 200)],
        [(50, PROOF), (150, PROOF)],
        False,
        [(2, 200)],
    ),
    "a longer one is": (
        [("start", 0), ("stop", 100), ("start", 103), ("stop", 200)],
        [(50, PROOF), (150, PROOF)],
        False,
        [(2, 100), (105, 200)],
    ),
    "a process that did not lead ends it": (
        [("start", 0), ("stop", 100), ("start", 101), ("stop", 200), ("start", 201), ("stop", 300)],
        [(50, PROOF), (150, "turn_open"), (250, PROOF)],
        False,
        [(2, 100), (203, 300)],
    ),
    "the running one leads from its first proof on": ([("start", 0)], [(10, PROOF), (90, PROOF)], True, [(12, None)]),
    "but only while its switch is on": ([("start", 0)], [(10, PROOF), (90, PROOF)], False, [(12, 90)]),
    "the running one without a proof does not": ([("start", 0)], [(10, "turn_open")], True, []),
    "a stop alone says nothing": ([("stop", 5)], [(3, PROOF)], True, []),
    "a hub without a row of the audit proves nothing": ([("start", 0), ("stop", 100)], [], False, []),
    "without a row nothing is known": ([], [], True, []),
}


@pytest.mark.parametrize("name", LED)
def test_only_the_kept_rows_prove_that_the_hub_led(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    processes, rows, leads, expected = LED[name]
    assert _led(Kept(processes, rows), leads=leads) == expected
    monkeypatch.setattr(parity_led, "ROWS", 1)  # page by page the same
    assert _led(Kept(processes, rows), leads=leads) == expected


def test_a_process_from_before_the_time_counts_and_an_older_one_does_not() -> None:
    kept = Kept([("start", -300), ("stop", -200), ("start", -100), ("stop", 50)], [(-250, PROOF), (20, PROOF)])
    assert _led(kept) == [(-98, 50)]


def test_the_search_for_a_proof_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept([("start", 0), ("stop", 400)], [(5, PROOF), *((10 + n, "turn_open") for n in range(300))])
    assert _led(kept) == [(2, 400)]
    monkeypatch.setattr(parity_led, "ROWS", 3)
    kept.asked = 0
    assert _led(kept) == []
    assert kept.asked == 2 + parity_led.PAGES
    monkeypatch.setattr(parity_led, "STARTS_MOST", 1)  # more starts and stops than are read
    assert _led(Kept([("start", 0), ("stop", 100)], [(50, PROOF)])) == []


def test_the_seconds_of_a_day_that_are_led() -> None:
    led = ((EVER, _at(1)), (_at(5), _at(6)), (_at(50), None))
    assert parity_led.seconds(led, _at(0), _at(60)) == 60 + 60 + 600
    assert parity_led.seconds(led, _at(2), _at(3)) == 0
    assert parity_led.seconds((), _at(0), _at(60)) == 0


def _day(back: int) -> date:
    return DAY - timedelta(days=back)


def _results(*rows: tuple[int, str, int | None]) -> list[tuple[Any, ...]]:
    """The rows of the repository, the oldest given first: how many days before `DAY`, its event and its rules."""
    kept = [(n, _at(n), _day(back).isoformat(), event, rules) for n, (back, event, rules) in enumerate(rows, 1)]
    return kept[::-1]


NEW, OLD = (COMPARED, RULES), (COMPARED, None)
DAYS: dict[str, tuple[list[tuple[int, str, int | None]], Due | None]] = {
    "the first day": ([], Due(DAY)),
    "the first day that failed": ([(2, BEGUN, None)], Due(_day(2), None, 1)),
    "the next new day": ([(1, *NEW)], Due(DAY, None, 1)),
    "a new day comes before an old number": ([(1, *OLD)], Due(DAY, None, 1)),
    "none": ([(1, *NEW), (0, *NEW)], None),
    "a number of a newer hub": ([(0, COMPARED, RULES + 1)], None),
    "an old number": ([(1, *NEW), (0, *OLD)], Due(DAY, _at(2), 2)),
    "the newest of two old numbers": ([(2, *OLD), (1, *OLD), (0, *NEW)], Due(_day(1), _at(2), 3)),
    "the oldest one, after the others": ([(2, *OLD), (1, *OLD), (0, *NEW), (1, *NEW)], Due(_day(2), _at(1), 4)),
    "all of them": ([(1, *OLD), (0, *NEW), (1, *NEW)], None),
    "the first result says when": ([(0, *OLD), (0, COMPARED, 0)], Due(DAY, _at(1), 2)),
    "the last of the days it goes back": ([(6, *OLD), (0, *NEW)], Due(_day(6), _at(1), 2)),
    "one before them": ([(7, *OLD), (0, *NEW)], None),
}


@pytest.mark.parametrize("name", DAYS)
def test_a_pass_takes_a_new_day_and_else_the_newest_one_of_older_rules(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, expected = DAYS[name]
    kept: Any = Kept([])
    kept.results = _results(*rows)
    repo = Repo(REPO, ORG, "invented-org/invented-core", "invented-org/invented-core", WG)
    oldest = parity_store._oldest(NOW)
    assert parity_store._due(parity_store._earlier(kept, repo, oldest), NOW) == expected
    # the rows of the cases of a day stand between its results, on pages of their own
    kept.results = [
        (4 * seq - n, at, day, "difference" if n else event, None if n else rules)
        for seq, at, day, event, rules in kept.results
        for n in range(4)
    ]
    monkeypatch.setattr(parity_store, "RESULTS", 3)
    found = parity_store._due(parity_store._earlier(kept, repo, oldest), NOW)
    assert found == (None if expected is None else expected._replace(position=4 * expected.position))


def test_a_pass_is_as_long_as_the_waits_say() -> None:
    assert timedelta(minutes=2) == PASS  # the minutes above count on it
