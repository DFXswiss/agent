"""U-HUB-prflow pace (ADR-1661, `agent_hub.prflow.live`, "Pace"): the one budget of the hub's writes to GitHub.

The jobs run as in the hub, `prflow.live` every 30 s, `prflow.ci_status` every 15 s and `prflow.dispatch` every 30 s,
over a stand-in for the database that answers their statements from memory; `test_live.py` holds the statements
themselves to a real PostgreSQL."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.ghmirror import ci
from agent_hub.prflow import cistatus, dispatch, live, plan, ready, store
from agent_hub.prflow.cistatus import Entry, Head

ORG, REPO_ID, REPO = UUID(int=1), UUID(int=2), "invented-org/invented-repo"
BEGIN = datetime(2026, 12, 28, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
WORKFLOWS = ("check.yml", "static.yml")
UNASKED: Any = object()
"""The assessor: `Hub.revalidated` answers in its place."""


class Answer(list[Any]):
    def fetchall(self) -> list[Any]:
        return self

    def fetchone(self) -> Any:
        return self[0] if self else None


class Hub:
    """The recorded intents and entries of a hub, what its jobs sent and when."""

    def __init__(self, pace: live.Pace | None = None) -> None:
        self.now = BEGIN
        self.pace = live.Pace() if pace is None else pace
        self.pending: dict[str, tuple[Any, ...]] = {}
        self.turns: dict[int, datetime] = {}
        """When the last text of a head that was claimed had been recorded."""
        self.newest: dict[int, str] = {}
        self.entries: dict[int, Entry] = {}
        self.settled: set[int] = set()
        """The heads whose page shows their entry already."""
        self.noted: dict[int, tuple[Any, ...]] = {}
        """The tries, the next time and the failure stored of a head (`cistatus._FAILED`, `cistatus._POSTED`)."""
        self.sent: list[tuple[datetime, str, int]] = []
        self.limited = False
        self.made = 0

    # what the hub records

    def intent(self, kind: str, number: int = 7) -> str:
        self.made += 1
        key = f"{kind} {self.made}"
        at = (self.now, UUID(int=self.made))
        self.pending[key] = (ORG, REPO_ID, number, f"{number:040x}", kind, key, {}, *at, store.LIVE)
        if kind == "status":
            self.newest[number] = key
        return key

    def entry(self, number: int = 7, state: str = "pending", run: int | None = None) -> None:
        self.entries[number] = Entry(state, f"text {self.made}", "https://hub.invented.example", run)

    # the database of `prflow.live` and `prflow.dispatch`

    def execute(self, statement: str, params: Any = None) -> Answer:
        if statement == live._RUN:
            self._ran(params[2], params[3])
            return Answer()
        if statement in (cistatus._FAILED, cistatus._POSTED):
            # an entry is also stored before it is sent, and taken back when GitHub took nothing
            self.noted[params[3]] = params[5:8] if statement == cistatus._FAILED else params[12:]
            return Answer()
        if statement in (live._PENDING, dispatch._PENDING):
            start, at, ident, *kinds, limit = params
            # each start here is one of `prflow.dispatch`
            wanted = set(kinds[0]) - {"ci_dispatch"} if kinds else {"ci_dispatch"}
            first = max((start, UUID(int=2**128 - 1)), (at, ident))
            return self._page(lambda row: row[7:9] > first and row[4] in wanted, slice(limit))
        if statement == live._SUCCESSOR:
            place, since = (params["number"], "status"), params["since"]
            had = self.turns.get(place[0], BEGIN - HOUR) >= since
            return self._page(lambda row: not had and (row[2], row[4]) == place and row[7] >= since, slice(-1, None))
        if statement == live._RAN:
            return Answer([] if params[1] in self.pending else [(1,)])
        assert statement == ci.POSITION or "pg_try_advisory_xact_lock" in statement
        return Answer([(statement != ci.POSITION,)])

    def _ran(self, key: str, outcome: str) -> None:
        row = self.pending.pop(key, None)
        if row is not None and row[4] == "status" and outcome == live.CLAIMED:
            self.turns[row[2]] = row[7]

    def _page(self, wanted: Callable[[tuple[Any, ...]], bool], part: slice) -> Answer:
        found = sorted((row for row in self.pending.values() if wanted(row)), key=lambda row: row[7:9])
        return Answer(found[part])

    def revalidated(self, _connection: Any, row: Sequence[Any], *_args: Any, **_kwargs: Any) -> live.Write | str:
        if row[4] == "status" and self.newest[row[2]] != row[5]:
            return "stale"
        runs = (1,) if row[4] in live.RUN_KINDS else ()
        return live.Write(REPO, row[2], "x", row[3], row[4], {}, org=ORG, runs=runs)

    # the writers

    def available(self) -> bool:
        return True

    known = available

    def held(self, _org: UUID) -> None:
        return None

    def lists(self, _repo: str) -> bool:
        return True

    decides = lists

    def bound(self, _trusted: Sequence[str]) -> Hub:
        return self

    def organizations(self) -> frozenset[str]:
        return frozenset({str(ORG)})

    def permits(self, _org: str, _repo: str) -> bool:
        return True

    def write(self, write: live.Write) -> None:
        self.sent += [(self.now, write.kind, write.number)] * (2 if write.kind == "ci_dispatch" else 1)
        if self.limited:
            raise live.WriteRefused("github_429", limited=True)

    def send(self, _org: str, _repo: str, _ident: int | None, body: dict[str, Any]) -> tuple[str, int | None]:
        number = int(body["head_sha"], 16)
        self.sent.append((self.now, "entry", number))
        if self.limited:
            return RATE_LIMITED, None
        del self.entries[number]
        self.noted.pop(number, None)
        return "done", number

    # the passes

    def run_live(self) -> dict[str, int]:
        orgs = live.OrgWriters({ORG: self})
        return live.run_pass(self, self.now, orgs, UNASKED, pace=self.pace, clock=lambda: self.now)

    def run_status(self) -> dict[str, int]:
        return cistatus.run_pass(self, self.now, self, origin="https://hub.invented.example", known={}, pace=self.pace)

    def run_starts(self) -> dict[str, int]:
        return dispatch.run_pass(self, self.now, self, UNASKED, pace=self.pace, clock=lambda: self.now)

    def heads(self, *_args: Any) -> list[tuple[Head, list[Any]]]:
        return [(self.head(number), []) for number in sorted(self.entries)]

    def head(self, number: int) -> Head:
        tries, next_at, failure = self.noted.get(number, (0, None, None))
        sha, noted = f"{number:040x}", failure is not None
        return Head(ORG, REPO_ID, number, REPO, sha, (), (7, "x"), None, tries, next_at, noted=noted)

    def most(self, within: timedelta) -> int:
        """The most requests sent within any such time."""
        times, first, most = [at for at, _, _ in self.sent], 0, 0
        for last, at in enumerate(times):
            while times[first] <= at - within:
                first += 1
            most = max(most, last - first + 1)
        return most


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    made = Hub()

    @contextmanager
    def transaction(pool: Any) -> Iterator[Any]:
        yield pool

    for module in (live, cistatus, dispatch, ready):
        monkeypatch.setattr(module, "transaction", transaction)
    monkeypatch.setattr(live, "_revalidated", made.revalidated)
    monkeypatch.setattr(dispatch, "trusted_of", lambda *_: (REPO, WORKFLOWS))
    monkeypatch.setattr(dispatch, "RESUME", [None])
    monkeypatch.setattr(cistatus, "_read", made.heads)
    monkeypatch.setattr(cistatus, "_keep", lambda *_, **_kwargs: None)
    monkeypatch.setattr(cistatus, "_DUE", {})
    monkeypatch.setattr(
        cistatus, "desired", lambda head, *_: None if head.number in made.settled else made.entries[head.number]
    )
    return made


def _spent(hub: Hub, left: int) -> None:
    """Leave room for `left` requests."""
    assert hub.pace.room(hub.now)
    hub.pace.spend(live.PACE_BURST - left)


def test_who_goes_first_when_room_is_short(hub: Hub) -> None:
    for kind in ("status", "ci_cancel"):
        hub.intent(kind)
    hub.entry()
    _spent(hub, live.STATUS_KEEP)
    assert hub.run_live() == {"done": 1, "paced": 1}  # the cancellation; the explanation waits
    assert hub.run_status() == {"done": 1}
    hub.entry()
    hub.pace.spend(live.STATUS_KEEP - live.ENTRY_KEEP - 2)
    assert hub.run_status() == {"later": 1}
    hub.intent("ci_cancel")
    assert hub.run_live() == {"done": 1, "paced": 1}
    hub.pace.spend(live.ENTRY_KEEP - 1)
    hub.intent("ci_cancel")
    assert hub.run_live() == {"paced": 1}  # no room at all
    hub.intent("ci_dispatch")
    assert hub.run_starts() == {"done": 1}  # and the start of the light checks goes all the same
    assert [kind for _, kind, _ in hub.sent] == ["ci_cancel", "entry", "ci_cancel", "ci_dispatch", "ci_dispatch"]


def test_what_starts_checks_goes_before_an_older_write_of_the_same_pass(hub: Hub) -> None:
    for kind in ("status", "ci_cancel", "ci_approve"):
        hub.intent(kind)
        hub.now += timedelta(seconds=1)
    assert hub.run_live() == {"done": 3}
    assert [kind for _, kind, _ in hub.sent] == ["ci_approve", "ci_cancel", "status"]


def test_a_pending_draft_hold_never_overrides_a_person_s_newer_ready(hub: Hub) -> None:
    """Review 2 of #3240: the hub judged a bot's Ready and recorded the hold; before the write a person returned the
    pull request to draft and marked it Ready. The writer has no condition for that and the kept facts do not show it
    yet, so the stand-in still allows the write: the hub sends none, however it was recorded."""
    hub.intent("draft_hold")
    assert hub.run_live() == {}
    assert hub.sent == []
    assert store._mode_of(plan.Intent("draft_hold", "a key", "a" * 40), store.LIVE) == store.SHADOW
    assert store._mode_of(plan.Intent("status", "a key", "a" * 40), store.LIVE) == store.LIVE


def test_a_start_and_a_ready_are_booked_and_the_others_make_up_for_them(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spent(hub, 0)
    hub.intent("ci_dispatch")
    assert hub.run_starts() == {"done": 1}
    write = live.Write(REPO, 7, "x", "a" * 40, "ready", {}, org=ORG)
    monkeypatch.setattr(ready, "_prepared", lambda *_: None)
    monkeypatch.setattr(ready, "_claim", lambda *_: (live.CLAIMED, write))
    monkeypatch.setattr(ready, "_held_write", lambda *_: ("done", write.head_sha))
    row: Any = (ORG, REPO_ID, 7, write.head_sha, "ready", "a key", {}, hub.now, UUID(int=9))
    assert ready._one(hub, row, hub.now, live.OrgWriters(), pace=hub.pace) == "done"
    # two workflows and one Ready below zero: room for one more after four steps
    step = timedelta(seconds=live.PACE_SECONDS)
    assert not hub.pace.room(hub.now + 4 * step - timedelta(seconds=1))
    assert hub.pace.room(hub.now + 4 * step)


@pytest.mark.parametrize("first", ["entry", "status"])
def test_a_rate_limit_holds_both_jobs_and_no_start(hub: Hub, first: str) -> None:
    hub.entry()
    hub.intent("status")
    hub.limited = True
    if first == "entry":
        assert hub.run_status() == {RATE_LIMITED: 1}
    else:
        assert hub.run_live() == {"refused:again_github_429": 1}
    hub.limited = False
    hub.intent("ci_cancel")
    hub.intent("ci_dispatch", 8)
    hub.now += live.HOLD - timedelta(seconds=1)
    assert hub.run_status() == {"later": 1}
    assert "done" not in hub.run_live()
    assert hub.run_starts() == {"done": 1}
    hub.now += timedelta(seconds=1)
    assert hub.run_status() == {"done": 1}
    assert hub.run_live()["done"] >= 1


@pytest.mark.parametrize("ends", [(60, 45), (45, 60), (60, 60)])
def test_of_two_holds_the_later_end_stays_and_both_are_set_under_the_lock(ends: tuple[int, int]) -> None:
    pace = live.Pace()
    held: list[datetime | None] = []

    class Lock:
        def __enter__(self) -> None:
            held.append(pace._until)

        def __exit__(self, *_: object) -> None:
            held.append(pace._until)

    pace._lock = Lock()  # type: ignore[assignment]
    for seconds in ends:
        pace.hold(BEGIN + timedelta(seconds=seconds))
    first, latest = (BEGIN + timedelta(seconds=seconds) for seconds in (ends[0], max(ends)))
    assert held == [None, first, first, latest]
    assert not pace.room(latest - timedelta(seconds=1))
    assert pace.room(latest)


def test_a_rate_limited_entry_and_those_behind_it_are_noted_before_the_pass_ends(hub: Hub) -> None:
    """Red before: nothing was stored, so a head whose pull request then ended was never found again."""
    hub.entry(7, "success", 901)
    hub.entry(8)
    hub.limited = True
    assert hub.run_status() == {RATE_LIMITED: 1}
    assert hub.noted == {7: (0, None, RATE_LIMITED), 8: (0, None, cistatus.LATER)}
    hub.limited = False
    hub.noted[8] = (3, BEGIN, "held:unreachable")  # the head's own failure stays as it is
    assert hub.run_status() == {"later": 2}
    assert hub.noted == {7: (0, None, RATE_LIMITED), 8: (3, BEGIN, "held:unreachable")}
    hub.now += live.HOLD
    assert hub.run_status() == {"done": 2}


def test_the_results_go_first_then_the_runs_then_the_waits_and_of_each_the_one_due_longest(hub: Hub) -> None:
    """Red before: within the runs and the waits the lower number always went first."""
    hub.pace.hold(BEGIN + timedelta(minutes=5))

    def passed(*due: tuple[int, str, int | None]) -> dict[str, int]:
        for number, state, run in due:
            hub.entry(number, state, run)
        hub.now += timedelta(seconds=15)
        return hub.run_status()

    passed((9, "pending", None), (8, "pending", 908))
    passed((6, "pending", 906), (5, "failure", 905), (4, "error", None))
    passed((3, "success", 903), (2, "pending", 902), (1, "pending", None))
    # what a head shows may change while it waits: it stays due since the same pass
    assert passed((8, "success", 908)) == {"later": 8}
    assert len(cistatus._DUE) == 8
    hub.settled.add(6)
    passed()
    assert (REPO_ID, f"{6:040x}") not in cistatus._DUE  # due no more, so forgotten
    hub.settled.clear()
    passed((6, "pending", 906))
    hub.now += timedelta(minutes=5)
    assert hub.run_status() == {"done": 8}
    assert [number for _, _, number in hub.sent] == [8, 5, 3, 2, 6, 9, 4, 1]
    assert cistatus._DUE == {}


def test_a_head_that_not_every_pass_reads_keeps_its_place(hub: Hub) -> None:
    """Review 2 of #3766: a scan of more rows than one pass reads goes on in the next one (`_AFTER`). A result it read
    only now and then was the newest one each time, so those found meanwhile went before it for good."""
    hub.pace.hold(BEGIN + timedelta(minutes=5))
    hub.entry(9, "success", 909)
    for number in (None, 5, 6):
        waits = hub.entries.pop(9) if number else None
        if number:
            hub.entry(number, "success", 900 + number)
        assert set(hub.run_status()) == {"later"}
        if waits is not None:
            hub.entries[9] = waits
        hub.now += timedelta(seconds=15)
    hub.now = BEGIN + timedelta(minutes=5)
    assert hub.run_status() == {"done": 3}
    assert [number for _, _, number in hub.sent] == [9, 5, 6]


def test_a_head_no_pass_reads_any_more_is_forgotten_after_a_day(hub: Hub) -> None:
    hub.pace.hold(BEGIN + timedelta(days=9))
    hub.entry(9, "success", 909)
    hub.run_status()
    hub.entries.clear()
    for within, kept in ((timedelta(seconds=1), 1), (timedelta(), 0)):
        hub.now = BEGIN + cistatus.FOLLOW - within
        assert hub.run_status() == {}
        assert len(cistatus._DUE) == kept


@pytest.mark.parametrize("an_hour", [90, 120])
def test_in_a_busy_hour_every_result_is_prompt_whatever_its_number(hub: Hub, an_hour: int) -> None:
    """Heads with the five entries of a usual one within 15 minutes - Review 1 ordered, Review 1 runs, the start is due,
    the checks run, they ended -, more than the budget sends, beside the explanations that take what is left. In the
    order of the numbers alone a result waited until the load ended."""
    waits, run = ("pending", None), ("pending", 901)
    steps = ((0, *waits), (60, *waits), (420, *waits), (480, *run), (900, "success", 901))
    since: dict[int, datetime] = {}
    every, longest = 3600 // an_hour, 0
    for second in range(0, 4 * 3600, 5):
        hub.now = BEGIN + timedelta(seconds=second)
        for after, state, ident in steps:
            made, rest = divmod(second - after, every)
            if rest < 5 and 0 <= made < 3 * an_hour:
                number = made * 37 % (3 * an_hour) + 1  # the order of the numbers is not that of the heads
                hub.entry(number, state, ident)
                if state == "success":
                    since[number] = hub.now
        if second % 30 == 10:
            hub.intent("status", 5000 + second)
            hub.run_live()
        if second % 15 == 0:
            before = len(hub.sent)
            left = {number for number, entry in hub.entries.items() if entry.state == "success"}
            hub.run_status()
            for at, _, number in hub.sent[before:]:
                if number in left:
                    longest = max(longest, int((at - since.pop(number)).total_seconds()))
    print(f"{an_hour} heads an hour: the longest wait of a result {longest} s")
    assert hub.entries == {}
    assert since == {}
    assert longest <= 60


def test_every_job_takes_the_one_budget_of_the_process(monkeypatch: pytest.MonkeyPatch) -> None:
    taken: dict[str, Any] = {}

    def keeps(name: str) -> Callable[..., dict[str, int]]:
        def run_pass(*_args: Any, **kwargs: Any) -> dict[str, int]:
            taken[name] = kwargs["pace"]
            return {}

        return run_pass

    names = {
        *(features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE, features.RECORDS_DECIDE),
        *(features.GITHUB_MIRROR, features.GITHUB_MIRROR_CHECKS_MODEL),
    }
    config = SimpleNamespace(
        features=features.Switches("dev", frozenset(names)), public=SimpleNamespace(origin="https://x.example")
    )
    for module in (live, cistatus, dispatch, ready):
        monkeypatch.setattr(module, "run_pass", keeps(module.__name__))
        module.sweep(SimpleNamespace(pool=None, clock=lambda: BEGIN, config=config))
    assert len(taken) == 4
    assert all(pace is live.PACE[0] for pace in taken.values())


def test_both_jobs_together_stay_below_the_limits_of_a_minute_and_an_hour(hub: Hub) -> None:
    """Before, the two could send 26 + 60 = 86 a minute. Each always has something to send, and starts come at once."""
    began = []
    for second in range(0, 3 * 3600, 5):
        hub.now = BEGIN + timedelta(seconds=second)
        for number in range(1, 41):
            hub.entry(number)
        if second % 300 == 0:
            hub.intent("ci_dispatch", second)
            began.append(hub.now)
        if second % 30 == 0:
            hub.run_starts()
        if second % 15 == 0:
            hub.run_status()
        if second % 30 == 10:
            hub.intent("status", 1000 + second)
            hub.run_live()
    minute, hour = hub.most(timedelta(minutes=1)), hub.most(HOUR)
    print(f"at most {minute} requests in a minute and {hour} in an hour")
    assert minute <= 26
    assert hour <= 380
    assert [at for at, kind, _ in hub.sent if kind == "ci_dispatch"][::2] == began  # no start waited


def test_a_day_s_explanations_fit_and_none_falls_behind_for_good(hub: Hub) -> None:
    """The most planned on 2026-12-27, 21,000 a day (875 an hour), over 120 open pull requests, one of which changes its
    text every minute, beside 100 entries and 20 starts an hour. No outdated text is sent, no head waits longer than
    `LIVE_WINDOW`, and once the changes end every head shows its newest text."""
    since: dict[int, datetime] = {}  # the first change a head does not show yet
    planned = longest = 0
    changes = timedelta()

    def carry() -> None:
        nonlocal longest
        before = len(hub.sent)
        hub.run_live()
        for at, kind, number in hub.sent[before:]:
            if kind == "status":
                assert hub.newest[number] not in hub.pending  # the newest text, not an older one
                longest = max(longest, int((at - since.pop(number)).total_seconds()))

    for second in range(0, 7 * 3600, 5):
        hub.now = BEGIN + timedelta(seconds=second)
        changing = second < 6 * 3600
        changes += timedelta(seconds=5 * 875 / 3600) if changing else timedelta()
        while changes >= timedelta(seconds=1):
            changes -= timedelta(seconds=1)
            planned += 1
            number = 7 if planned % 15 == 0 else planned * 7 % 120 + 100
            hub.intent("status", number)
            since.setdefault(number, hub.now)
        if changing and second % 180 == 0:
            hub.intent("ci_dispatch", second)
        if second % 35 == 0:
            hub.entry(second)
        if second % 30 == 0:
            hub.run_starts()
        if second % 15 == 0:
            hub.run_status()
        if second % 30 == 10:
            carry()
    posted = sum(kind == "status" for _, kind, _ in hub.sent)
    often = sum((kind, number) == ("status", 7) for _, kind, number in hub.sent)
    print(f"{planned} planned, {posted} sent, the longest wait {longest} s, the one that changes most {often} times")
    assert planned > 5_000
    assert since == {}
    assert longest < live.LIVE_WINDOW.total_seconds()
    assert often >= 6
    assert hub.most(HOUR) <= 380


@pytest.mark.parametrize(
    ("good", "again", "sent"),
    [(False, False, False), (True, False, True), (True, True, True)],
    ids=["outdated or expired", "claimed", "may have arrived"],
)
def test_only_a_status_that_may_have_reached_github_uses_up_the_statuses_of_a_head(
    *, good: bool, again: bool, sent: bool
) -> None:
    """Before, an outdated text that was never sent counted as one of the head's `STATUS_LIMIT`, so a head whose text
    changed often kept an old explanation for good."""
    head = "a" * 40
    rows = [
        (f"key {n}", "status", head, {"description": f"text {n}"}, BEGIN, BEGIN, good, store.LIVE, False, again, False)
        for n in range(plan.STATUS_LIMIT + plan.AGAIN_TRIES + 1)
    ]
    connection: Any = SimpleNamespace(execute=lambda *_: Answer(rows))
    view = SimpleNamespace(head_sha=head, previous_head=None, number=7, cycle=0)
    pull: Any = SimpleNamespace(view=view, org_id=ORG, repo_id=REPO_ID, light_seen=False)
    done = store.read_done(connection, pull, BEGIN + HOUR, live=True)
    assert done.status_unsent == (0 if sent else len(rows))
    assert plan._status_wanted("a new text", done) is not sent
