"""U-HUB-prflow parity (when the hub led, which day is due, and a whole pass): `agent_hub.prflow.parity_led`, the choice
of a day and `run` in `agent_hub.prflow.parity_store` (ADR-1661 section 6 step 3), without a database.

`Kept` answers the statements of all from lists of rows as PostgreSQL does; `test_parity.py` runs the same against a
real one, and `test_parity_waits.py` asks the coordinator's machine for the reasons that prove that the hub leads.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import inspect
import logging
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta
from types import ModuleType, SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.audit.chain import WAIT_AUDIT_LOCK, AuditRow
from agent_hub.ghmirror import ci
from agent_hub.prflow import dispatch, jobs, parity, parity_led, parity_store, parity_waits
from agent_hub.prflow.parity_store import BEGUN, COMPARED, FAILED, RULES, Due, Repo
from agent_hub.prflow.parity_waits import EVER, PASS

AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
ORG, WG, REPO, OTHER, TASK, SECOND = (UUID(f"01930000-0000-7000-8000-00000000000{n}") for n in range(2, 8))
DAY = AT.date()
NOW = datetime.fromisoformat("2026-11-21T12:00:00+00:00")
"""The compared day ended and settled by then."""


def _at(minutes: float) -> datetime:
    return AT + timedelta(minutes=minutes)


class Answer(list[Any]):
    """What a statement answers: read row by row, whole, or its first row."""

    def fetchall(self) -> list[Any]:
        return self

    def fetchone(self) -> Any:
        return self[0] if self else None


class Kept:
    """The starts and stops, the coordinators' rows of the default workgroup (minute, reason, actor), the changes of the
    setting (minute, enabled, workgroup) and the earlier results the hub kept."""

    def __init__(
        self,
        processes: list[tuple[str, float]],
        rows: list[tuple[Any, ...]] | None = None,
        changes: Sequence[tuple[Any, ...]] = (),
    ) -> None:
        self.changes = [(_at(minutes), enabled, *(wg or [WG])) for minutes, enabled, *wg in changes]
        self.processes = [(kind, _at(minutes)) for kind, minutes in processes]
        self.rows = [(n, _at(m), reason, *(actor or ["hub"])) for n, (m, reason, *actor) in enumerate(rows or [], 1)]
        self.results: list[tuple[Any, ...]] = []
        self.asked = 0

    def execute(self, statement: str, params: tuple[Any, ...] = ()) -> Answer:
        self.asked += 1
        return Answer(self._answer(statement, params))

    def _answer(self, statement: str, params: tuple[Any, ...]) -> list[Any]:
        if statement == parity_led.CHANGES:
            return [row[:2] for row in reversed(self.changes) if (ORG, row[2]) == params[:2]][: params[2]]
        if statement == parity_led.PROCESSES:
            before = [at for kind, at in self.processes if kind == "start" and at <= params[0]]
            return [row for row in self.processes if row[1] >= max(before, default=params[1])][: params[2]]
        if statement == parity_led.POSITION:
            return [(seq,) for seq, at, *_ in self.rows if at <= params[1]][-1:]
        if statement == parity_store.EARLIER:
            return [row for row in self.results if params[2] < -row[0] < params[3]][: params[4]]
        since, until, proofs, org, wg, position, most = params
        newest = statement == parity_led.NEWEST_PROOF
        page = [row for row in self.rows if (row[0] < position if newest else row[0] > position)]
        page = [] if (org, wg) != (ORG, WG) else page[::-1][:most] if newest else page[:most]
        if not page:
            return [(0, None, None, None, None)]
        times = [row[1] for row in page]
        proven = [at for _, at, reason, actor in page if reason in proofs and actor == "hub" and since <= at <= until]
        return [(len(page), page[-1][0], min(times), max(times), proven[0] if proven else None)]


Minutes = list[tuple[float, float | None]]


def _minutes(led: parity_waits.Led) -> Minutes:
    minute = timedelta(minutes=1)
    return [((begin - AT) / minute, None if end is None else (end - AT) / minute) for begin, end in led]


def _led(kept: Any, wg: UUID = WG, *, since: float = 0, now: float = 600) -> Minutes:
    return _minutes(parity_led.Leading(ORG, WG, _at(since), _at(now)).of(kept, ORG, wg))


PROOF = "fix_running"
SWITCH: dict[str, tuple[list[tuple[str, float]], list[tuple[Any, ...]], Minutes]] = {
    "one proof proves all of a process with a stop": ([("start", -30), ("stop", 100)], [(50, PROOF)], [(-28, 100)]),
    "a process without a proof did not lead": ([("start", -30), ("stop", 100)], [(50, "work_running")], []),
    "nor by the word of a device": ([("start", -30), ("stop", 100)], [(50, PROOF, "device")], []),
    "nor by a proof within a pass of its start": ([("start", 0), ("stop", 100)], [(1, PROOF)], []),
    "nor by one from after its stop": ([("start", 0), ("stop", 100)], [(50, "turn_open"), (101, PROOF)], []),
    "a start with a stop at once is none": ([("start", 0), ("stop", 1)], [(1, PROOF)], []),
    "a crash proves what lies between its proofs": (
        [("start", 0), ("start", 100), ("stop", 200)],
        [(10, PROOF), (40, PROOF), (70, PROOF), (90, "turn_open"), (150, "turn_open")],
        [(12, 70)],
    ),
    "one proof of a crash proves no time": ([("start", 0), ("start", 100)], [(10, PROOF)], []),
    "a restart within a pass is no break": (
        [("start", 0), ("stop", 100), ("start", 102), ("stop", 200)],
        [(50, PROOF), (150, PROOF)],
        [(2, 200)],
    ),
    "a longer one is": (
        [("start", 0), ("stop", 100), ("start", 103), ("stop", 200)],
        [(50, PROOF), (150, PROOF)],
        [(2, 100), (105, 200)],
    ),
    "a process that did not lead ends it": (
        [("start", 0), ("stop", 100), ("start", 101), ("stop", 200), ("start", 201), ("stop", 300)],
        [(50, PROOF), (150, "turn_open"), (250, PROOF)],
        [(2, 100), (203, 300)],
    ),
    "the last one never leads until today": ([("start", 0)], [(10, PROOF), (90, PROOF)], [(12, 90)]),
    "a stop alone says nothing": ([("stop", 5)], [(3, PROOF)], []),
    "a hub without a row of the audit proves nothing": ([("start", 0), ("stop", 100)], [], []),
    "without a row nothing is known": ([], [], []),
}


@pytest.mark.parametrize("name", SWITCH)
def test_only_the_kept_rows_prove_that_the_switch_was_on(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    processes, rows, expected = SWITCH[name]
    for wg in (WG, OTHER):  # the switch was the same for every workgroup
        assert _led(Kept(processes, rows), wg) == expected
        monkeypatch.setattr(parity_led, "ROWS", 1)  # page by page the same
        assert _led(Kept(processes, rows), wg) == expected


RUNS = [("start", -30.0)]
Rows = list[tuple[Any, ...]]
Case = tuple[list[tuple[str, float]], Rows, Rows, Minutes, Minutes]


def _case(processes: list[tuple[str, float]], rows: Rows, changes: Rows, own: Minutes, other: Minutes) -> Case:
    """The starts and stops, the rows and the changes; when the default and the other workgroup were led."""
    return processes, rows, changes, own, other


SETTING: dict[str, Case] = {
    "off without a row": (RUNS, [], [], [], []),
    "on until today": (RUNS, [], [(50, True)], [(52, None)], []),
    "each workgroup by its own": (RUNS, [], [(50, True), (60, True, OTHER)], [(52, None)], [(62, None)]),
    "off again": (RUNS, [], [(50, True), (90, False)], [(52, 90)], []),
    "on and off within a pass": (RUNS, [], [(50, True), (51, False)], [], []),
    "a short time off parts the times": _case(
        RUNS, [], [(50, True), (90, False), (91, True)], [(52, 90), (93, None)], []
    ),
    "on before the day": (RUNS, [], [(-20, True)], [(-18, None)], []),
    "an orderly restart": _case([("start", -30), ("stop", 70), ("start", 71)], [], [(50, True)], [(52, None)], []),
    "nobody leads while no process runs": _case(
        [("start", -30), ("stop", 70), ("start", 90)], [], [(50, True)], [(52, 70), (92, None)], []
    ),
    "a crash says when by the proofs alone": _case(
        [("start", -30), ("start", 100)], [(55, PROOF), (80, PROOF)], [(50, True)], [(57, 80), (102, None)], []
    ),
    "a crash without a proof": ([("start", -30), ("start", 100)], [], [(50, True)], [(102, None)], []),
    "a first row that switches off says nothing of before": (RUNS, [], [(50, False)], [], []),
    # the change from the switch of the image to the setting: a proof of the setting proves no switch
    "the setting proves nothing for another workgroup": (RUNS, [(60, PROOF)], [(50, True)], [(52, None)], []),
    "the switch and then the setting": _case(
        [("start", -30), ("stop", 20), ("start", 21)],
        [(10, PROOF)],
        [(50, True)],
        [(-28, 20), (52, None)],
        [(-28, 20)],
    ),
    "a first change ends what the switch says": _case(
        [("start", -30), ("stop", 100)], [(10, PROOF)], [(40, False, OTHER)], [(-28, 100)], [(-28, 40)]
    ),
}


@pytest.mark.parametrize("name", SETTING)
def test_the_setting_of_a_workgroup_says_when_the_hub_led_it(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    processes, rows, changes, own, other = SETTING[name]
    kept = Kept(processes, rows, changes)
    assert (_led(kept), _led(kept, OTHER)) == (own, other)
    monkeypatch.setattr(parity_led, "ROWS", 1)
    assert (_led(kept), _led(kept, OTHER)) == (own, other)


def test_the_statement_of_the_setting_reads_what_the_route_writes() -> None:
    assert "a.action = 'workgroup.hub_leads'" in parity_led.CHANGES


def test_a_process_from_before_the_time_counts_and_an_older_one_does_not() -> None:
    kept = Kept([("start", -300), ("stop", -200), ("start", -100), ("stop", 50)], [(-250, PROOF), (20, PROOF)])
    assert _led(kept) == [(-98, 50)]


def test_the_search_for_a_proof_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept([("start", 0), ("stop", 400)], [(5, PROOF), *((10 + n, "turn_open") for n in range(300))])
    assert _led(kept) == [(2, 400)]
    monkeypatch.setattr(parity_led, "ROWS", 3)
    kept.asked = 0
    assert _led(kept) == []
    assert kept.asked == 4 + parity_led.PAGES  # twice the changes, the processes and the position
    monkeypatch.setattr(parity_led, "STARTS_MOST", 1)  # more starts and stops than are read
    assert _led(Kept([("start", 0), ("stop", 100)], [(50, PROOF)])) == []


def test_what_was_before_the_changes_that_are_read_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept([("start", -30), ("stop", 20), ("start", 21)], [(10, PROOF)], [(50, True), (90, False), (120, True)])
    assert _led(kept) == [(-28, 20), (52, 90), (122, None)]
    monkeypatch.setattr(parity_led, "CHANGES_MOST", 2)
    assert _led(kept) == [(122, None)]


def test_each_workgroup_is_read_once_for_all_pull_requests() -> None:
    kept = Kept([("start", -30), ("stop", 100)], [(50, PROOF)])
    leading = parity_led.Leading(ORG, WG, _at(0), _at(600))
    first = leading.of(kept, ORG, WG), leading.of(kept, ORG, OTHER)
    asked = kept.asked
    assert (leading.of(kept, ORG, WG), leading.of(kept, ORG, OTHER)) == first
    assert kept.asked == asked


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


MODULES = (parity, parity_led, parity_store, parity_waits)


def _missing(module: ModuleType) -> set[str]:
    """Every name the module takes of another module that is not there."""
    known, bound = vars(module), _bound(module)
    found = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = known.get(node.value.id)
            if isinstance(owner, ModuleType) and not hasattr(owner, node.attr):
                found.add(f"{node.value.id}.{node.attr}")
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in known:
            found |= {node.id} - bound - set(dir(builtins))
    return found


def _bound(module: ModuleType) -> set[str]:
    """The names something inside the module binds."""
    tree = ast.parse(inspect.getsource(module))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    names |= {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}
    named = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.ExceptHandler)]
    names |= {name for name in named if name is not None}
    imported = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    return names | {alias.asname or alias.name for node in imported for alias in node.names}


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
def test_every_name_the_comparison_takes_of_another_module_is_there(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass catches the error of a call that is gone, so nothing else than this would show it."""
    assert _missing(module) == set()
    if module is parity_store:
        monkeypatch.delattr(parity_led, "Leading")
        assert _missing(module) == {"parity_led.Leading"}


HEAD = "a" * 40
NAME = "invented-org/invented-core"


class Stored(Kept):
    """What a whole pass reads for one repository with one pull request, whose Review 1 nobody gave while the
    coordinators of its two tasks, each in a workgroup of its own, named an open turn; and what it records."""

    def __init__(self, changes: Sequence[tuple[Any, ...]]) -> None:
        super().__init__([("start", -6000)], None, changes)
        self.recorded: list[AuditRow] = []
        self.other_task = False

    def _answer(self, statement: str, params: tuple[Any, ...]) -> list[Any]:
        if statement == parity_store.EARLIER:
            rows = [
                (n, row.at, row.detail["day"], row.detail["event"], row.detail.get("rules"))
                for n, row in enumerate(self.recorded, 1)
            ]
            return [row for row in reversed(rows) if params[2] < -row[0] < params[3]][: params[4]]
        task = SECOND if self.other_task else TASK
        intent: tuple[Any, ...] = ("review_1", HEAD, _at(0), "shadow", {}, None, None)
        turn = (1, _at(-5), "coordinator", "observe", "turn_open", None, None, None)
        answers: dict[str, list[Any]] = {
            parity_store.REPOS: [(REPO, ORG, NAME, NAME, WG)],
            parity_store.OPEN: [(7,)],
            parity_store.PULL: [(HEAD, REPO, "develop", "feature", None, False, False, [], None, _at(0), None)],
            parity_store.INTENTS: [intent],
            parity_store.STATUSES: [(HEAD, _at(-600), "review1_missing")],
            parity_store.TASKS: [(task, ORG, OTHER if self.other_task else WG)],
            parity_store.LINKS: [(7, _at(-6000), REPO, None)],
            parity_store.JOBS: [turn],
        }
        silent = (
            *(parity_store.ENDED, parity_store.CHANGES, parity_store.REVIEWS, parity_store.FIXES, parity_store.STOPS),
            *(parity_store.MERGED, ci.POSITION, WAIT_AUDIT_LOCK),
        )
        if statement in answers or statement in silent:
            return answers.get(statement, [])
        return super()._answer(statement, params)


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> Stored:
    """The setting of the default workgroup is on since before the day, the one of the other workgroup is off."""
    kept = Stored([(-900, True)])

    @contextlib.contextmanager
    def transaction(pool: Any) -> Iterator[Any]:
        before = len(kept.recorded)
        try:
            yield kept
        except BaseException:
            del kept.recorded[before:]
            raise

    monkeypatch.setattr(parity_store, "transaction", transaction)
    monkeypatch.setattr(parity_store, "append_audits", lambda _, rows: kept.recorded.extend(rows))
    monkeypatch.setattr(dispatch, "trusted_in", lambda *_: (None, []))
    known = {**jobs.chains(), NAME: next(iter(jobs.chains().values()))}
    monkeypatch.setattr(jobs, "chains", lambda: known)
    return kept


def _run(now: datetime = NOW) -> dict[str, int]:
    switches = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION, features.GITHUB_MIRROR}))
    context = SimpleNamespace(pool=None, clock=lambda: now, config=SimpleNamespace(features=switches))
    return parity_store.run(context)


def _counted(kept: Stored) -> set[tuple[Any, ...]]:
    details = [row.detail for row in kept.recorded if row.detail["event"] == "counted"]
    return {(d["kind"], d["result"], d["cause"]) for d in details if d["kind"] != "status"}


@pytest.mark.parametrize(
    ("other", "cause"), [(False, ("explained", "coordinator_waited")), (True, ("not_judged", "reason_not_kept"))]
)
def test_a_whole_pass_records_a_day_by_the_setting_of_each_tasks_workgroup(
    stored: Stored, other: bool, cause: tuple[str, str]
) -> None:
    stored.other_task = other
    assert _run()["days"] == 1
    assert [row.detail["event"] for row in stored.recorded][:: len(stored.recorded) - 1] == [BEGUN, COMPARED]
    assert _counted(stored) == {("review_1", *cause)}
    last = stored.recorded[-1]
    assert (last.result, last.detail["led_seconds"], last.detail["rules"]) == ("ok", 24 * 3600, RULES)


BEFORE_RERUN_WAIT = 8
"""The number of the rules from before a job `rerun` no session got yet ended by itself (#5667)."""


def test_a_day_compared_by_the_rules_before_the_wait_for_a_rerun_is_compared_again(
    stored: Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole pass of the hub of today takes the day an earlier hub recorded by the number 8: the earlier rows stay,
    the new result names today's number, and the day is done then."""
    assert RULES > BEFORE_RERUN_WAIT
    with monkeypatch.context() as patch:
        patch.setattr(parity_store, "RULES", BEFORE_RERUN_WAIT)
        assert _run()["days"] == 1
        assert _run() == {}  # by its own number the day is done
    first = list(stored.recorded)
    assert (first[-1].detail["event"], first[-1].detail["rules"]) == (COMPARED, BEFORE_RERUN_WAIT)
    assert _run()["days"] == 1
    assert stored.recorded[: len(first)] == first
    again = stored.recorded[len(first) :]
    assert {row.detail["day"] for row in again} == {DAY.isoformat()}
    assert [row.detail["event"] for row in again].count(COMPARED) == 1
    assert (again[-1].detail["event"], again[-1].detail["rules"]) == (COMPARED, RULES)
    assert _run() == {}
    assert stored.recorded == first + again


def test_a_comparison_that_failed_is_recorded_as_failed_and_stays_due(
    stored: Stored, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A call that is gone, as the switch's was: once in the audit, however often the pass fails."""
    with monkeypatch.context() as patch:
        patch.delattr(parity_led, "Leading")
        for _ in range(3):
            assert _run() == {"failed": 1}
        assert [(r.detail["event"], r.result) for r in stored.recorded] == [(BEGUN, "ok"), (FAILED, FAILED)]
        failed = stored.recorded[-1]
        shown = {"repository": NAME, "day": DAY.isoformat(), "event": FAILED, "error": "AttributeError"}
        assert (failed.detail, failed.action, failed.wg_id, failed.target_id) == (shown, "pr.parity", WG, str(REPO))
        assert _run(NOW + timedelta(days=1)) == {"failed": 1}
        assert len(stored.recorded) == 2  # the same day stays due
    assert _run()["days"] == 1
    assert (stored.recorded[-1].detail["event"], stored.recorded[-1].detail["day"]) == (COMPARED, DAY.isoformat())
    with monkeypatch.context() as patch:
        patch.setattr(parity_store, "_earlier", lambda *_: 1 / 0)  # before the day is chosen: the newest settled one
        assert _run() == {"failed": 1}
    assert stored.recorded[-1].detail["error"] == "ZeroDivisionError"
    assert stored.recorded[-1].detail["day"] == DAY.isoformat()
    caplog.clear()
    monkeypatch.setattr(parity_store, "append_audits", lambda *_: 1 / 0)
    with caplog.at_level(logging.ERROR, logger="agent_hub.prflow"):
        assert _run(NOW + timedelta(days=1)) == {"failed": 1}
    assert [record.message.split(" ", 1)[1].partition("day=")[2] for record in caplog.records] == [
        "2026-11-21 failed",
        "2026-11-21 could not record that it failed",
    ]
