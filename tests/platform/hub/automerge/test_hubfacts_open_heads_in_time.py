"""The replay of the late facts of 2026-12-24 (`hubfacts.build_due` through the reader's pass, a real PostgreSQL).

Production 6b468e96 at 12:24 UTC: the facts of backend#7173 and #7174 were built 10:55, an hour before their change at
11:52; those of agent#2561, #2567 and #2569 never. The reader built at most two pull requests of the first ranks and
then five more per pass, one after another, and the five-minute rebuilds of the finished pull requests that merely
aged came before every other change (`hubfacts._RANK`): with dozens of finished pull requests open, their rebuilds
filled every pass, the first of them aged again before the last was built, and a head that changed - or had no facts
yet - never got its turn.

The replay: 41 finished pull requests whose facts aged, one open pull request never built and two whose head changed.
GitHub is a stand-in (`build`), which takes `BUILD_S` of the hub's time; the reader's own reads of a pass take `READS_S`
(the reconciliation and the queued reads, left out here). The time of each build follows from the order and the number
of builds that read at once, as the pass ran them. Red on the old state: the changed heads were built after more than
ten minutes (the bound is `hubfacts.LATE_S`, two minutes), the facts of the finished ones grew older than `MAX_AGE_S`
while they waited, and one build read at a time."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, selfmerge
from agent_hub.automerge.rules import checks
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls import metrics
from agent_hub.pulls.github_app import RateGuard
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, scene
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import FINISHED, MANY, _kept, _many, _row
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.measured import measured
from tests.platform.hub.seeding import seeding

__all__ = ["scene"]

BUILD_S = 20.0
"""The hub's time of one build (the incident of 2026-12-22 measured about two builds a minute before the memo of
`AppRead`; 20 seconds is the slower side of it since)."""
READS_S = 30.0
"""The reader's own reads of a pass between its two calls of `build_due`."""
FINISHED_OPEN = 41
"""The finished pull requests open beside the changed ones (the queue of 2026-12-24 that the hub could not merge)."""
PASSES = 12
LATE_S = 120
"""The bound of the order of 2026-12-24: the facts of an open head at most two minutes after its last change
(`hubfacts.LATE_S`)."""


@dataclass
class Replay:
    """The stand-in build and the hub's time of each build of a pass (module docstring)."""

    scene: Scene
    phase: str = ""
    started: dict[str, list[int]] = field(default_factory=lambda: {"urgent": [], "after": []})
    flying: int = 0
    most: dict[str, int] = field(default_factory=lambda: {"urgent": 0, "after": 0})
    finished_at: dict[int, datetime] = field(default_factory=dict)
    changes: dict[int, datetime] = field(default_factory=dict)
    lags: dict[int, float] = field(default_factory=dict)
    inject: tuple[int, int] | None = None
    """(the pass, the number) of a change written while the builds after the reads run (`build`): in the first pass from
    that one on that rebuilds anything."""
    passes: int = 0
    peak: int = 0
    """The most builds that read at once in any pass."""
    pass_start: datetime = FIXED_NOW
    """The hub's time the current pass started (`run`)."""

    async def build(self, _read: Any, _repo: str, number: int, **_named: Any) -> hubfacts.Built:
        self.started[self.phase].append(number)
        self.flying += 1
        self.most[self.phase] = max(self.most[self.phase], self.flying)
        self.peak = max(self.peak, self.flying)
        if self.inject is not None and self.inject[0] <= self.passes and self.phase == "after":
            injected, self.inject = self.inject[1], None
            self.change(injected, self.start_of("after"))
        for _ in range(3):  # the builds of a pass read at once, as far as `build_due` lets them
            await asyncio.sleep(0)
        self.flying -= 1
        return hubfacts.Built(HEAD, "develop", {checks.ROWS: "success"}, hubfacts.Checked(True))

    def change(self, number: int, at: datetime) -> None:
        """A change of the pull request's row at `at` (after its kept build's `source_read_at`)."""
        self.scene.desk.execute(
            "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = %s",
            at,
            str(self.scene.repo.id),
            number,
        )
        self.changes[number] = at

    def rounds(self, phase: str) -> int:
        return math.ceil(len(self.started[phase]) / max(1, self.most[phase]))

    def start_of(self, phase: str) -> datetime:
        """The hub's time a phase of the current pass starts."""
        start = self.pass_start
        if phase == "after":
            start += timedelta(seconds=self.rounds("urgent") * BUILD_S + READS_S)
        return start

    def run(self) -> None:
        """One pass of the reader; afterwards the hub's clock stands at its end."""
        self.pass_start = self.scene.desk.hub.clock()
        self.started = {"urgent": [], "after": []}
        self.most = {"urgent": 0, "after": 0}
        self.scene.reader.loop.run_until_complete(self.scene.reader._pass(self.scene.context))
        for phase in ("urgent", "after"):
            begin = self.start_of(phase)
            width = max(1, self.most[phase])
            for index, number in enumerate(self.started[phase]):
                done = begin + timedelta(seconds=(index // width + 1) * BUILD_S)
                self.finished_at[number] = done
                changed = self.changes.pop(number, None)
                if changed is not None:
                    self.lags[number] = (done - changed).total_seconds()
        length = self.rounds("urgent") * BUILD_S + READS_S + self.rounds("after") * BUILD_S
        self.scene.desk.hub.clock.advance(max(1.0, length))
        self.passes += 1

    def oldest_facts_s(self) -> float:
        """The age of the oldest kept facts of an open pull request now."""
        [(found,)] = self.scene.desk.rows(
            "SELECT EXTRACT(EPOCH FROM %s - min(f.built_at)) FROM hub.core_pull_facts f",
            self.scene.desk.hub.clock(),
        )
        return float(found)


@pytest.fixture
def replay(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> Replay:
    """The pull requests of the replay (module docstring), the stand-in build and the phases of the pass."""
    hubfacts.reset()  # the measurement of what waits starts anew (`hubfacts.look`)
    found = Replay(scene)
    _many(scene, FINISHED_OPEN + 2)
    # the hub's time after the seeded rows' times, so every change of the replay is later than them
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    ahead = (seeded - scene.desk.hub.clock()).total_seconds()
    if ahead > 0:
        scene.desk.hub.clock.advance(ahead + 60)
    now = scene.desk.hub.clock()
    finished = [support.NUMBER, *(support.NUMBER + n for n in range(1, FINISHED_OPEN))]
    for number in finished:
        _row(scene, number, **FINISHED)
        _kept(scene, number, built=now - timedelta(minutes=6), changed=False)
    never = support.NUMBER + FINISHED_OPEN  # agent#2561: open, no facts at all
    found.change(never, now)
    for number in (support.NUMBER + FINISHED_OPEN + 1, support.NUMBER + FINISHED_OPEN + 2):  # backend#7173, #7174
        _row(scene, number, draft=False, ci="success", mergeable="clean")
        _kept(scene, number, built=now - timedelta(minutes=1), changed=True)
        found.change(number, now)
    original = hubfacts.build_due

    async def phased(context: Any, app: Any, org_of: Any, *, urgent: bool = False) -> int:
        found.phase = "urgent" if urgent else "after"
        return await original(context, app, org_of, urgent=urgent)

    monkeypatch.setattr(hubfacts, "build_due", phased)
    monkeypatch.setattr(hubfacts, "build", found.build)
    return found


def test_the_heads_that_changed_are_built_within_two_minutes_beside_many_finished_ones(replay: Replay) -> None:
    """The changed heads and the head without facts are built in the first pass, before any rebuild of facts that merely
    aged; a change written while the rebuilds run is the next build; and over twelve passes the rebuilds keep the facts
    of every finished pull request within `MAX_AGE_S`, so its decision never lacks them."""
    changed = sorted(replay.changes)
    replay.inject = (3, support.NUMBER + 5)  # a review record of a finished head while the third pass rebuilds
    oldest = 0.0
    for _ in range(PASSES):
        replay.run()
        oldest = max(oldest, replay.oldest_facts_s())
    late = {number: lag for number, lag in replay.lags.items() if lag > LATE_S}
    assert late == {}, replay.lags
    assert sorted(replay.lags) == sorted([*changed, support.NUMBER + 5]), replay.lags  # every change was built
    assert oldest <= hubfacts.MAX_AGE_S, oldest
    assert replay.peak == hubfacts.CONCURRENT
    assert hubfacts.LATE_S == LATE_S


def test_every_change_comes_before_every_rebuild_of_facts_that_merely_aged(replay: Replay) -> None:
    """The order of one pass: the builds of the first call (`urgent`) are exactly the changes, the oldest build first;
    the rebuilds come only after them, `CONCURRENT` at a time."""
    changed = set(replay.changes)
    replay.run()
    assert set(replay.started["urgent"]) == changed
    assert not changed & set(replay.started["after"])
    assert len(replay.started["after"]) == hubfacts.PER_PASS
    assert replay.most == {"urgent": min(len(changed), hubfacts.CONCURRENT), "after": hubfacts.CONCURRENT}


def test_reviewed_pull_requests_keep_fresh_facts_while_the_changes_never_end(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The incident of 2026-12-26: about 88 pull requests changed again with every push to their base, one build at a
    time (the client of the one App), 15 seconds each, and 13 reviewed ones whose facts were an hour old. After the ten
    minutes a first round takes, the facts of all 13 are never older than `MAX_AGE_S` for half an hour, also those of
    one with a red check, and the changes keep at least half of the builds. Red on the old order: the 12 finished ones
    were never built."""
    hubfacts.reset()
    storm = 88
    _many(scene, storm + 12)
    clock = scene.desk.hub.clock
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 60)
    start = clock()
    reviewed = [support.NUMBER + n for n in range(13)]
    for number in reviewed:
        _row(scene, number, **{**FINISHED, "ci": "failure" if number == reviewed[-1] else "success"})
        _kept(scene, number, built=start - timedelta(minutes=60), changed=False)
    others = [support.NUMBER + n for n in range(13, storm + 13)]
    for number in others:
        _row(scene, number, draft=False, ci="success", mergeable="clean")
        _kept(scene, number, built=start - timedelta(minutes=30), changed=True)
    started: list[int] = []

    async def build(_read: Any, _repo: str, number: int, **_named: Any) -> hubfacts.Built:
        started.append(number)
        clock.advance(15.0)
        return hubfacts.Built(HEAD, "develop", {checks.ROWS: "success"}, hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(hubfacts, "_monotonic", lambda: clock().timestamp())
    setattr(cast(Any, scene.reader.app), "concurrent_reads", False)  # noqa: B010 - the stand-in's client
    oldest = 0.0
    while (clock() - start).total_seconds() < 2400:
        scene.reader.loop.run_until_complete(scene.reader._pass(scene.context))
        with seeding(scene.desk.hub.pool) as connection:  # the next push to the base, off the hub's timed pool
            connection.execute(
                "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = ANY(%s)",
                (clock(), str(scene.repo.id), others),
            )
        if (clock() - start).total_seconds() > hubfacts.MAX_AGE_S:
            [(age,)] = scene.desk.rows(
                "SELECT EXTRACT(EPOCH FROM %s - min(built_at)) FROM hub.core_pull_facts WHERE number = ANY(%s)",
                clock(),
                reviewed,
            )
            oldest = max(oldest, float(age))
    assert set(reviewed) <= set(started)
    assert 0 < oldest <= hubfacts.MAX_AGE_S, oldest
    assert sum(number in others for number in started) * 2 >= len(started), started


def test_neither_side_starves_while_a_moved_head_takes_every_other_build(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2864: builds of 31 seconds, so each call of `build_due` makes one, and a head that moved before
    every pass takes the first. The one contested build of each pass goes in turns, kept across the calls, to one of
    eight reviewed pull requests whose facts expired and to an ordinary one that changes again and again. Red when a
    moved head uses up a turn: the ordinary one was never built."""
    hubfacts.reset()
    _many(scene, 9)
    clock = scene.desk.hub.clock
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 60)
    start = clock()
    reviewed = [support.NUMBER + n for n in range(8)]
    moving, ordinary = support.NUMBER + 8, support.NUMBER + 9
    for number in reviewed:
        _row(scene, number, **FINISHED)
        _kept(scene, number, built=start - timedelta(minutes=60), changed=False)
    for number in (moving, ordinary):
        _row(scene, number, draft=False, ci="success", mergeable="clean")
        _kept(scene, number, built=start - timedelta(minutes=1), changed=True)
    started: list[int] = []
    heads = {moving: HEAD}

    async def build(_read: Any, _repo: str, number: int, **_named: Any) -> hubfacts.Built:
        started.append(number)
        clock.advance(31.0)
        return hubfacts.Built(heads.get(number, HEAD), "develop", {checks.ROWS: "success"}, hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(hubfacts, "_monotonic", lambda: clock().timestamp())
    setattr(cast(Any, scene.reader.app), "concurrent_reads", False)  # noqa: B010 - the stand-in's client
    passes = 12
    for turn in range(1, passes + 1):
        heads[moving] = f"{turn:040x}"
        with seeding(scene.desk.hub.pool) as connection:  # the pushes before the pass, off the hub's timed pool
            for number in (moving, ordinary):
                connection.execute(
                    "UPDATE hub.core_pull SET changed_at = %s, head_sha = %s WHERE repo_id = %s AND number = %s",
                    (clock(), heads.get(number, HEAD), str(scene.repo.id), number),
                )
        scene.reader.loop.run_until_complete(scene.reader._pass(scene.context))
    assert started[::2] == [moving] * passes, started
    contested = started[1::2]
    assert [number == ordinary for number in contested] == [True, False] * (passes // 2), started
    renewed = [number for number in contested if number != ordinary]
    assert len(set(renewed)) == passes // 2, started
    assert set(renewed) <= set(reviewed), started


def test_the_facts_of_drafts_stay_within_the_bound_while_the_changes_never_end(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merge conditions of 2026-12-30: 58 of 80 open pull requests were drafts, and the facts of 51 were older than
    ten minutes. One build at a time, 15 seconds each, ten pull requests that change again before every pass, two
    finished ones and eight drafts whose facts are an hour old: after a first round the facts of every one of them are
    never older than `BOUND_S`, and those of the finished ones never older than `MAX_AGE_S`. Red on the old order: aged
    drafts were the last rank and never built."""
    hubfacts.reset()
    _many(scene, 19)
    clock = scene.desk.hub.clock
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 60)
    start = clock()
    finished = [support.NUMBER + n for n in range(2)]
    drafts = [support.NUMBER + n for n in range(2, 10)]
    changing = [support.NUMBER + n for n in range(10, 20)]
    for number in (*finished, *drafts):
        _row(scene, number, **(FINISHED if number in finished else {"draft": True, "ci": "success"}))
        _kept(scene, number, built=start - timedelta(minutes=60), changed=False)
    for number in changing:
        _row(scene, number, draft=False, ci="success", mergeable="clean")
        _kept(scene, number, built=start - timedelta(minutes=1), changed=True)
    started: list[int] = []

    async def build(_read: Any, _repo: str, number: int, **_named: Any) -> hubfacts.Built:
        started.append(number)
        clock.advance(15.0)
        return hubfacts.Built(HEAD, "develop", {checks.ROWS: "success"}, hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(hubfacts, "_monotonic", lambda: clock().timestamp())
    setattr(cast(Any, scene.reader.app), "concurrent_reads", False)  # noqa: B010 - the stand-in's client
    oldest = {"finished": 0.0, "drafts": 0.0}
    while (clock() - start).total_seconds() < 3000:
        scene.reader.loop.run_until_complete(scene.reader._pass(scene.context))
        with seeding(scene.desk.hub.pool) as connection:  # the changes before the next pass, off the hub's timed pool
            connection.execute(
                "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = ANY(%s)",
                (clock(), str(scene.repo.id), changing),
            )
        if (clock() - start).total_seconds() > hubfacts.MAX_AGE_S:
            for name, numbers in (("finished", finished), ("drafts", drafts)):
                [(age,)] = scene.desk.rows(
                    "SELECT EXTRACT(EPOCH FROM %s - min(built_at)) FROM hub.core_pull_facts WHERE number = ANY(%s)",
                    clock(),
                    numbers,
                )
                oldest[name] = max(oldest[name], float(age))
    assert set(drafts) <= set(started)
    assert 0 < oldest["drafts"] <= hubfacts.BOUND_S, oldest
    assert 0 < oldest["finished"] <= hubfacts.MAX_AGE_S, oldest
    assert sum(number in changing for number in started) * 2 >= len(started), started


def test_the_turn_of_overdue_facts_never_comes_before_a_finished_pull_request(scene: Scene) -> None:
    """On a renewal's turn: the finished one whose facts expire, then the overdue draft although its facts are older,
    then the change; on the other turn the draft is no change and comes last."""
    _many(scene, 2)
    now = scene.desk.hub.clock()
    finished, draft, changed = (support.NUMBER + n for n in range(3))
    _row(scene, finished, **FINISHED)
    _kept(scene, finished, built=now - timedelta(minutes=8), changed=False)
    _row(scene, draft, draft=True)
    _kept(scene, draft, built=now - timedelta(minutes=60), changed=False)
    _row(scene, changed, draft=False, ci="success", mergeable="clean")
    _kept(scene, changed, built=now - timedelta(minutes=5), changed=True)
    with scene.desk.hub.pool.connection() as connection:
        renewed = [pull.number for pull in hubfacts.due(connection, now, 9, renew=True, urgent=True)]
        others = [pull.number for pull in hubfacts.due(connection, now, 9)]
        overdue = [pull.number for pull in hubfacts.due(connection, now, 9, renew=True, overdue=True)]
    assert renewed == [finished, draft, changed]
    assert others == [changed, finished, draft]
    assert overdue == [draft]


def test_while_the_guard_is_slow_one_build_a_minute_renews_facts(replay: Replay) -> None:
    """The finished pull requests' facts are ten minutes old and it is their turn: while the guard is slow the pass
    builds the changes and one renewal every `SLOW_RENEW_S`, whoever's turn it is; once it is not, the next pass
    renews."""
    now = replay.scene.desk.hub.clock()
    replay.scene.desk.execute(
        "UPDATE hub.core_pull_facts SET built_at = %s WHERE number < %s",
        now - timedelta(minutes=10),
        support.NUMBER + FINISHED_OPEN,
    )
    hubfacts._RENEW_TURN["next"] = True
    guard = cast(Any, replay.scene.reader.app).guard
    usual = guard.state
    setattr(guard, "state", lambda _at: "slow")  # noqa: B010 - the stand-in's guard
    changed = set(replay.changes)
    replay.run()
    assert changed < set(replay.started["urgent"])
    assert (len(replay.started["urgent"]), replay.started["after"]) == (len(changed) + 1, [])
    hubfacts._SLOW_RENEWED["at"] = replay.scene.desk.hub.clock()  # the minute is not over
    replay.run()
    assert replay.started == {"urgent": [], "after": []}
    setattr(guard, "state", usual)  # noqa: B010 - the stand-in's guard
    replay.run()
    renewed = replay.started["urgent"] + replay.started["after"]
    assert renewed
    assert not changed & set(renewed)


def test_a_clean_review_1_alone_is_renewed_where_review_2_follows_the_merge(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2864: where Review 2 follows the merge by the organization's setting (`mergerules.NAMED`, while the
    hub merges by itself) a clean Review 1 finishes the pull request, so its expiring facts are renewed before a mere
    change; without a rule, for another base, with `both`, with the switch off or with a defect in Review 1 the change
    comes first."""
    _many(scene, 1)
    now = scene.desk.hub.clock()
    expiring, changed = support.NUMBER, support.NUMBER + 1
    _row(scene, expiring, **{**FINISHED, "review2_on_head": False, "review2_result": None})
    _kept(scene, expiring, built=now - timedelta(minutes=8), changed=False)
    _row(scene, changed, draft=False, ci="success", mergeable="clean")
    _kept(scene, changed, built=now - timedelta(minutes=30), changed=True)

    def order() -> list[int]:
        with scene.desk.hub.pool.connection() as connection:
            return [pull.number for pull in hubfacts.due(connection, now, 2, renew=True)]

    renewed, waiting = [expiring, changed], [changed, expiring]
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    assert order() == waiting
    support.merge_rule(scene.desk, "invented-org/invented-core", base="next")
    assert order() == waiting
    support.merge_rule(scene.desk, "invented-org/invented-core", "both")
    assert order() == waiting
    [(repo,)] = scene.desk.rows("SELECT id::text FROM hub.core_repo WHERE full_name = 'invented-org/invented-core'")
    support.pull_release(scene.desk, repo, expiring, str(uuid7()))  # an admin's release (amendment of 2026-12-30)
    assert order() == renewed
    support.pull_release(scene.desk, repo, expiring, str(uuid7()), released=False)
    assert order() == waiting
    support.merge_rule(scene.desk, "invented-org/invented-core")
    assert order() == renewed
    monkeypatch.setattr(selfmerge, "_BOUND", [False])
    assert order() == waiting
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    _row(scene, expiring, review1_result="defects")
    assert order() == waiting


def test_changed_pull_requests_that_are_also_renewals_never_keep_the_turn(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2918: 16 reviewed pull requests with a red check change again and again; with builds of 31 seconds
    one after another each returns after 496 seconds, so every one is a change and a renewal at once. A finished one
    that did not change is renewed all the same. Red when a build passes the turn on by what it is instead of the order
    it was taken in: the finished one was never built."""
    hubfacts.reset()
    _many(scene, 16)
    clock = scene.desk.hub.clock
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 60)
    start = clock()
    finished, red = support.NUMBER, [support.NUMBER + n for n in range(1, 17)]
    _row(scene, finished, **FINISHED)
    _kept(scene, finished, built=start - timedelta(minutes=60), changed=False)
    for number in red:
        _row(scene, number, **{**FINISHED, "ci": "failure"})
        _kept(scene, number, built=start - timedelta(minutes=30), changed=True)
    started: list[int] = []

    async def build(_read: Any, _repo: str, number: int, **_named: Any) -> hubfacts.Built:
        started.append(number)
        clock.advance(31.0)
        return hubfacts.Built(HEAD, "develop", {checks.ROWS: "success"}, hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(hubfacts, "_monotonic", lambda: clock().timestamp())
    setattr(cast(Any, scene.reader.app), "concurrent_reads", False)  # noqa: B010 - the stand-in's client
    for _ in range(24):
        with seeding(scene.desk.hub.pool) as connection:  # the changes before the pass, off the hub's timed pool
            connection.execute(
                "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = ANY(%s)",
                (clock(), str(scene.repo.id), red),
            )
        scene.reader.loop.run_until_complete(scene.reader._pass(scene.context))
    assert started[1] == finished, started
    assert started.count(finished) >= 2, started
    assert set(red) <= set(started), started


def test_the_order_of_a_renewal_holds_among_hundreds(scene: Scene) -> None:
    """The take of a renewal (`due` with `renew`, as each call of a pass asks it) among 361 open pull requests: first
    the head without facts, then the reviewed one whose facts expire, both before the changes of the others; the time
    of each statement is printed and judged by no test (ADR-3753)."""
    _many(scene)
    now = scene.desk.hub.clock()
    expiring, moved = support.NUMBER + 200, support.NUMBER
    for number in range(support.NUMBER + 1, support.NUMBER + MANY + 1):
        if number != expiring:
            _kept(scene, number, built=now - timedelta(minutes=30), changed=True)
    _row(scene, expiring, **FINISHED)
    _kept(scene, expiring, built=now - timedelta(minutes=8), changed=False)
    for urgent in (True, False):
        with scene.desk.hub.pool.connection() as connection:
            repos = [scene.repo.id]
            hubfacts.due(connection, now, 2, repos=repos, urgent=urgent, renew=True)  # warm
            began = time.perf_counter()
            found = hubfacts.due(connection, now, 2, repos=repos, urgent=urgent, renew=True)
            took = time.perf_counter() - began
        assert [pull.number for pull in found] == [moved, expiring], urgent
        measured("hubfacts.due_renew", took, f"urgent={urgent}")  # row `WORK hubfacts.due_renew`, judged there alone


@pytest.mark.parametrize("renew", [False, True])
@pytest.mark.parametrize("awaited", [False, True])
def test_what_the_job_of_the_merge_facts_takes_is_found_among_hundreds(
    scene: Scene, renew: bool, awaited: bool
) -> None:
    """The take of the job `pulls.ready` (`due` with `told` and `asked`, `_take_told`) among 361 open pull requests
    that all changed, every one of them announced: the asked and the announced finished one first; the time of each
    statement is printed and judged by no test (ADR-3753)."""
    _many(scene)
    now = scene.desk.hub.clock()
    numbers = range(support.NUMBER, support.NUMBER + MANY + 1)
    for number in numbers:
        _kept(scene, number, built=now - timedelta(minutes=30), changed=True)
    asked, finished = support.NUMBER + 200, support.NUMBER + 100
    _row(scene, asked, **FINISHED)
    _row(scene, finished, **FINISHED)
    told = [(scene.repo.id, number) for number in numbers]
    named: dict[str, Any] = {"told": told, "asked": [(scene.repo.id, asked)], "renew": renew, "awaited": awaited}
    with scene.desk.hub.pool.connection() as connection:
        hubfacts.due(connection, now, 2, repos=[scene.repo.id], **named)  # warm
        began = time.perf_counter()
        found = hubfacts.due(connection, now, 2, repos=[scene.repo.id], **named)
        took = time.perf_counter() - began
    assert {pull.number for pull in found} == {asked, finished}
    measured("hubfacts.due_told", took, f"renew={renew} awaited={awaited}")  # row `WORK hubfacts.due_told`


def test_a_moved_head_never_waits_behind_a_push_to_the_base(replay: Replay) -> None:
    """A push to `develop` changes every open pull request at once (GitHub computes their mergeability anew): the head
    without current facts is built first, though its last build is the newest."""
    _row(replay.scene, moved := support.NUMBER + FINISHED_OPEN + 1, head_sha="e" * 40)
    pushed = replay.scene.desk.hub.clock()
    for number in range(support.NUMBER, support.NUMBER + FINISHED_OPEN):
        _row(replay.scene, number, review2_on_head=False, review2_result=None)
        replay.change(number, pushed)
    replay.run()
    first = replay.started["urgent"][: hubfacts.CONCURRENT]
    assert {moved, support.NUMBER + FINISHED_OPEN} <= set(first), first


def test_the_facts_of_a_pull_request_that_cannot_be_merged_age_later(replay: Replay) -> None:
    """A red pull request whose build is seven minutes old is not due (`REBUILD_UNMERGEABLE_S`), one of nine is; a
    finished one is due after `REBUILD_S`."""
    red = support.NUMBER + 1
    now = replay.scene.desk.hub.clock()
    _row(replay.scene, red, ci="failure")
    for minutes, expected in ((7, False), (9, True)):
        replay.scene.desk.execute(
            "UPDATE hub.core_pull_facts f SET source_read_at = p.changed_at, built_at = %s FROM hub.core_pull p"
            " WHERE p.repo_id = f.repo_id AND p.number = f.number AND f.number = %s",
            now - timedelta(minutes=minutes),
            red,
        )
        with replay.scene.desk.hub.pool.connection() as connection:
            due = {pull.number for pull in hubfacts.due(connection, now, 100)}
        assert (red in due) is expected, minutes
        assert support.NUMBER in due


def test_a_late_head_is_measured_and_named_as_an_error(replay: Replay, caplog: pytest.LogCaptureFixture) -> None:
    """A head whose change waits longer than `LATE_S` (here: three minutes, the reader held meanwhile) is named in an
    error of the reader's measurement (`look`), the gauges show how many wait and how long the oldest, and its build
    counts as late; the head without any build waits since the reader first found it due (`watch` before the wait)."""
    hubfacts.watch(replay.scene.context, [replay.scene.repo.id])
    replay.scene.desk.hub.clock.advance(180)
    before = _value(metrics.FACTS.lines(), metrics.FACTS_LATE)
    with caplog.at_level(logging.ERROR, logger="agent_hub.automerge"):
        replay.run()
    lines = metrics.FACTS.lines()
    assert _value(lines, metrics.FACTS_WAITING) == 3
    assert _value(lines, metrics.FACTS_WAIT) == 180
    assert _value(lines, metrics.FACTS_LATE) - before == 3
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert errors[0].startswith("pulls.facts late: 3 open heads wait for their facts, the oldest 180 s (more than 120")
    assert f"invented-org/invented-core#{support.NUMBER + FINISHED_OPEN} 180 s" in errors[0]
    replay.run()  # built: nothing waits any more at the next measurement
    replay.scene.desk.hub.clock.advance(hubfacts.WAITING_EVERY_S)
    replay.run()
    assert _value(metrics.FACTS.lines(), metrics.FACTS_WAITING) == 0


def test_facts_older_than_the_bound_are_measured_and_named_as_late(
    scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing changed since the build, so no change waits: the facts of an open draft older than `BOUND_S` are late all
    the same, by the same gauge and error; younger than `AGED_WAIT_S` they do not count at all."""
    hubfacts.reset()
    now = scene.desk.hub.clock()
    _row(scene, support.NUMBER, draft=True)
    _kept(scene, support.NUMBER, built=now, changed=False)
    for age, count, late in (
        (hubfacts.AGED_WAIT_S - 1, 0, False),
        (hubfacts.BOUND_S - 1, 1, False),
        (hubfacts.BOUND_S + 1, 1, True),
    ):
        caplog.clear()
        hubfacts._LOOKED.clear()  # the ages lie closer together than `WAITING_EVERY_S`
        with scene.desk.hub.pool.connection() as connection, caplog.at_level(logging.ERROR, "agent_hub.automerge"):
            found = hubfacts.look(connection, now + timedelta(seconds=age), [scene.repo.id])
        assert found is not None
        assert (found.count, bool(found.late)) == (count, late), age
        assert (f"#{support.NUMBER} 121 s" in caplog.text) is late, caplog.text


def test_a_head_with_old_facts_waits_only_since_it_became_due_again(scene: Scene) -> None:
    """Review 1 of #4580: red before, a repository that could be read again after an hour made each of its pull requests
    late at once, so the alert fired for one measurement. It still is late once the reader leaves it unbuilt for longer
    than `LATE_S`; after a start of the process the wait counts from the start."""
    now = scene.desk.hub.clock()
    _row(scene, support.NUMBER, draft=True)
    _kept(scene, support.NUMBER, built=now - timedelta(hours=1), changed=False)

    def look(seconds: float) -> tuple[int, float, bool]:
        with scene.desk.hub.pool.connection() as connection:
            found = hubfacts.look(connection, now + timedelta(seconds=seconds), [scene.repo.id])
        assert found is not None
        return found.count, found.oldest_s, bool(found.late)

    def readable(error: str | None) -> None:
        scene.desk.execute("UPDATE hub.core_repo SET read_error = %s WHERE id = %s", error, str(scene.repo.id))

    hubfacts.reset()
    readable("forbidden")
    assert look(0) == (0, 0.0, False)
    readable(None)
    assert look(30) == (1, 30.0, False)
    assert look(120) == (1, 120.0, False)
    assert look(150) == (1, 150.0, True)
    readable("forbidden")
    assert look(180) == (0, 0.0, False)
    readable(None)
    assert look(210) == (1, 30.0, False)
    hubfacts.reset()
    assert look(240) == (1, 0.0, False)
    assert look(361) == (1, 121.0, True)


def test_the_builds_are_held_back_while_a_window_of_any_quota_is_low() -> None:
    """`hubfacts.slow` asks the guard's state, not the period of the reconciliation: a low window of `core`, which the
    builds spend, holds them back although the reconciliation keeps its 60 seconds (`RateGuard.reconcile_seconds`). A
    paused guard is not slow (the pass builds nothing then), and neither is an App without a guard."""
    now = FIXED_NOW
    at = now.timestamp()
    guard = RateGuard()
    app = SimpleNamespace(guard=guard)
    assert not hubfacts.slow(app, now)
    assert not hubfacts.slow(SimpleNamespace(), now)
    guard.observe(999, at + 600, "core", now=at)
    assert guard.reconcile_seconds(at) == 60
    assert hubfacts.slow(app, now)
    assert not hubfacts.slow(app, now + timedelta(seconds=600))  # the window is over
    low = RateGuard()
    low.observe(999, at + 600, "graphql", now=at)
    assert (low.reconcile_seconds(at), hubfacts.slow(SimpleNamespace(guard=low), now)) == (300, True)
    guard.observe(199, at + 900, "core", now=at)
    assert (guard.state(at), hubfacts.slow(app, now)) == ("throttled", False)


def test_while_the_guard_is_slow_one_build_reads_at_a_time_and_the_changes_come_first(replay: Replay) -> None:
    """Fewer than `SLOW_BELOW` points of a live window remain (the guard's state is `slow`): the builds of a pass
    are the changes, one after another; the rebuilds of facts that are neither about to expire nor overdue wait for the
    budget."""
    guard = cast(Any, replay.scene.reader.app).guard
    setattr(guard, "state", lambda _at: "slow")  # noqa: B010 - the stand-in's guard
    changed = set(replay.changes)
    replay.run()
    assert set(replay.started["urgent"]) == changed
    assert replay.started["after"] == []
    assert replay.most["urgent"] == 1


def test_a_head_that_only_now_became_due_is_not_late_for_its_old_change(
    replay: Replay, caplog: pytest.LogCaptureFixture
) -> None:
    """Reviews 1 and 2 of #2576: a pull request without any build whose change is an hour old - it only now became due,
    by a new task link, a merge request or a review record - waits since the reader first found it, not since its old
    change: neither the measure nor its build calls it late. The hub's clock moves on by that hour, since the database
    never moves the time of a change back."""
    never = support.NUMBER + FINISHED_OPEN
    clock = replay.scene.desk.hub.clock
    clock.advance(3600)
    [(changed,)] = replay.scene.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = %s", never)
    assert clock() - changed == timedelta(hours=1)
    before = _value(metrics.FACTS.lines(), metrics.FACTS_LATE)
    with caplog.at_level(logging.ERROR, logger="agent_hub.automerge"):
        replay.run()
    assert never in replay.started["urgent"]
    assert _value(metrics.FACTS.lines(), metrics.FACTS_LATE) == before
    assert [record for record in caplog.records if record.levelno == logging.ERROR] == []


def test_a_build_that_keeps_failing_is_counted_as_failing_and_never_as_late(
    replay: Replay, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2576: a build that keeps failing keeps the old head, so it looks changed for ever. It stays last in
    the order also after `REBUILD_S` and is counted by the gauge of failing builds, never as a late change."""
    failing = support.NUMBER + FINISHED_OPEN + 1
    built = replay.build

    async def build(read: Any, repo: str, number: int, **named: Any) -> hubfacts.Built:
        if number == failing:
            raise hubfacts.Unbuilt("config_invalid")
        return await built(read, repo, number, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    replay.run()
    replay.changes.pop(failing, None)
    replay.scene.desk.hub.clock.advance(hubfacts.REBUILD_S + 1)
    with caplog.at_level(logging.ERROR, logger="agent_hub.automerge"):
        replay.run()
    assert failing not in replay.started["urgent"]
    assert _value(metrics.FACTS.lines(), metrics.FACTS_FAILING) == 1
    assert not [record for record in caplog.records if f"#{failing}" in record.getMessage()]


def test_a_failing_rebuild_of_a_head_that_did_not_move_is_counted_as_failing_at_once(scene: Scene) -> None:
    """Review 2 of #2617: a rebuild that failed keeps the head it had, so its row is due only once its facts aged; the
    gauge of failing builds counts it from the failure on, not only after `REBUILD_S`, and never as a waiting change."""
    hubfacts.reset()
    now = scene.desk.hub.clock()
    _row(scene, support.NUMBER, draft=False, ci="success", mergeable="clean")
    _kept(scene, support.NUMBER, built=now, changed=False)
    scene.desk.execute(
        "UPDATE hub.core_pull_facts SET failure = 'config_invalid', built_at = %s WHERE repo_id = %s AND number = %s",
        now,
        str(scene.repo.id),
        support.NUMBER,
    )
    with scene.desk.hub.pool.connection() as connection:
        assert not [pull for pull in hubfacts.due(connection, now, 9) if pull.number == support.NUMBER]
        found = hubfacts.look(connection, now, [scene.repo.id])
    assert found is not None
    assert (found.count, found.failing) == (0, 1)


def test_a_change_with_old_facts_waits_only_since_its_pull_request_became_due(scene: Scene) -> None:
    """Review 2 of #2617: a pull request with kept facts whose change is an hour old - its repository could not be read,
    or no task named it - waits since it became due, by the measurement and by the build, not since the old change. A
    change after the last measurement counts from the change itself."""
    clock = scene.desk.hub.clock
    # the scene writes the row at the database's own time, and no write takes `changed_at` back before it
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 3660)
    now = clock()
    _row(scene, support.NUMBER, draft=False, ci="success", mergeable="clean")
    scene.desk.execute(
        "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = %s",
        now - timedelta(hours=1),
        str(scene.repo.id),
        support.NUMBER,
    )
    _kept(scene, support.NUMBER, built=now - timedelta(minutes=1), changed=True)

    def look(seconds: float) -> tuple[int, float, bool]:
        with scene.desk.hub.pool.connection() as connection:
            found = hubfacts.look(connection, now + timedelta(seconds=seconds), [scene.repo.id])
        assert found is not None
        return found.count, found.oldest_s, bool(found.late)

    def readable(error: str | None) -> None:
        scene.desk.execute("UPDATE hub.core_repo SET read_error = %s WHERE id = %s", error, str(scene.repo.id))

    hubfacts.reset()
    readable("forbidden")
    assert look(0) == (0, 0.0, False)
    readable(None)
    assert look(30) == (1, 30.0, False)
    with scene.desk.hub.pool.connection() as connection:
        [pull] = [pull for pull in hubfacts.due(connection, now, 9) if pull.number == support.NUMBER]
    assert pull.changed
    assert hubfacts._since(pull, now + timedelta(seconds=40)) == now  # the build: since it became due
    assert look(150) == (1, 150.0, True)
    changed = replace(pull, changed_at=now + timedelta(seconds=170))
    assert hubfacts._since(changed, now + timedelta(seconds=175)) == now + timedelta(seconds=170)


def test_the_lag_of_a_change_is_measured_when_its_facts_are_kept(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #2617: a build taken 30 seconds after the change that takes 100 seconds keeps the facts 130 seconds
    after it, so it is late; measured when it was taken it was not."""
    clock, _start = _changed_now(scene, monkeypatch, build_s=100.0)
    clock.advance(30.0)
    before = _value(metrics.FACTS.lines(), metrics.FACTS_LATE)
    with caplog.at_level(logging.ERROR, logger="agent_hub.automerge"):
        scene.reader.loop.run_until_complete(scene.reader._pass(scene.context))
    assert _value(metrics.FACTS.lines(), metrics.FACTS_LATE) - before == 1
    assert any(f"#{support.NUMBER} kept 130 s after its change" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("rolled_back", [False, True])
def test_the_lag_counts_the_storage_of_the_facts_and_nothing_of_a_rollback(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, rolled_back: bool
) -> None:
    """Review 2 of #5132: the lag is read after the facts are committed, so a storage of 100 seconds after a build taken
    30 seconds after the change makes it late, and a transaction that rolls back counts nothing. Red before: the time
    was read before the write and counted before the commit. The failure comes after the facts were written, at the
    last statement of the transaction (`requests.facts_kept`, hint of Review 2 of #5222)."""
    from agent_hub.merging import requests  # noqa: PLC0415 - as `hubfacts` imports it

    clock, start = _changed_now(scene, monkeypatch, build_s=0.0)
    real, kept = hubfacts.keep, requests.facts_kept

    def keep(*args: Any, **named: Any) -> bool:
        clock.advance(100.0)
        return real(*args, **named)

    def facts_kept(*args: Any, **named: Any) -> Any:
        if rolled_back:
            raise RuntimeError("the commit of the facts fails")
        return kept(*args, **named)

    monkeypatch.setattr(hubfacts, "keep", keep)
    monkeypatch.setattr(requests, "facts_kept", facts_kept)
    clock.advance(30.0)
    before = metrics.FACTS.lines()
    with contextlib.suppress(Exception):
        scene.reader.loop.run_until_complete(scene.reader._pass(scene.context))
    after = metrics.FACTS.lines()
    [(built_at,)] = scene.desk.rows(
        "SELECT built_at FROM hub.core_pull_facts WHERE repo_id = %s AND number = %s",
        str(scene.repo.id),
        support.NUMBER,
    )
    counted = f"{metrics.FACTS_LAG}_count"
    if rolled_back:
        assert built_at == start - timedelta(minutes=1)  # the facts before the build stay
        assert (_value(after, counted), _value(after, metrics.FACTS_LATE)) == (
            _value(before, counted),
            _value(before, metrics.FACTS_LATE),
        )
    else:
        assert built_at > start
        assert _value(after, metrics.FACTS_LATE) - _value(before, metrics.FACTS_LATE) == 1


def test_facts_kept_without_a_build_count_the_lag_of_their_change() -> None:
    """Review 2 of #5132: facts a change keeps without a build - its inputs are the same (`_renew`) or a draft's
    facts carried after its Ready (`_carry`) - count the lag of the change like a build's; facts that merely aged count
    none."""
    now = FIXED_NOW
    changed = now - timedelta(seconds=200)
    repo = UUID(uuid7())
    pull = hubfacts.Due(repo, support.NUMBER, "invented-org/invented-core", now, changed_at=changed, changed=True)
    job = hubfacts._Job(pull, UUID(uuid7()), False, (), now, since=changed)
    before = metrics.FACTS.lines()
    hubfacts._renewed(hubfacts._Pass(), job, now, waited=False, finished=False)
    hubfacts._renewed(hubfacts._Pass(), replace(job, since=None), now, waited=False, finished=False)
    after = metrics.FACTS.lines()
    assert _value(after, metrics.FACTS_LATE) - _value(before, metrics.FACTS_LATE) == 1
    counted = f"{metrics.FACTS_LAG}_count"
    assert _value(after, counted) - _value(before, counted) == 1


def _changed_now(scene: Scene, monkeypatch: pytest.MonkeyPatch, *, build_s: float) -> tuple[Any, datetime]:
    """The scene's pull request changed now, its facts a minute older and measured at once (`watch`), and a stand-in
    build that takes `build_s` of the hub's time; the hub's clock and the time of the change."""
    hubfacts.reset()
    clock = scene.desk.hub.clock
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 60)
    _row(scene, support.NUMBER, draft=False, ci="success", mergeable="clean")
    start = clock()
    scene.desk.execute(
        "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = %s",
        start,
        str(scene.repo.id),
        support.NUMBER,
    )
    _kept(scene, support.NUMBER, built=start - timedelta(minutes=1), changed=True)
    hubfacts.watch(scene.context, [scene.repo.id])

    async def build(_read: Any, _repo: str, _number: int, **_named: Any) -> hubfacts.Built:
        clock.advance(build_s)
        return hubfacts.Built(HEAD, "develop", {checks.ROWS: "success"}, hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(hubfacts, "_monotonic", lambda: clock().timestamp())
    return clock, start


def _an_hour_after_the_change(scene: Scene) -> datetime:
    """The hub's time an hour after the newest change of the seeded rows, the scene's pull request changed then: the
    trigger `hub.core_pull_changed` never moves `changed_at` back, so the clock moves forward instead."""
    hubfacts.reset()
    clock = scene.desk.hub.clock
    _row(scene, support.NUMBER, draft=False, ci="success", mergeable="clean")
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    clock.advance(max(0.0, (seeded - clock()).total_seconds()) + 3600)
    return cast(datetime, clock())


def test_what_was_observed_of_a_repository_that_left_the_scope_is_forgotten(scene: Scene) -> None:
    """Review 2 of #5132: a repository leaves the reader's scope, also for an empty one, and comes back an hour later:
    its pull request waits since it is measured again, not since the measurement before it left. Red before: an hour."""
    now = _an_hour_after_the_change(scene)
    _kept(scene, support.NUMBER, built=now - timedelta(minutes=1), changed=True)

    def look(seconds: float, repos: list[Any]) -> tuple[int, float]:
        with scene.desk.hub.pool.connection() as connection:
            found = hubfacts.look(connection, now + timedelta(seconds=seconds), repos)
        assert found is not None
        return found.count, found.oldest_s

    for gone in ([], [UUID(uuid7())]):
        hubfacts.reset()
        assert look(0, [scene.repo.id])[0] == 1
        assert look(30, gone) == (0, 0.0)
        count, oldest = look(3630, [scene.repo.id])
        assert count == 1
        assert oldest < hubfacts.LATE_S, gone


def test_a_pass_of_the_reader_without_any_repository_forgets_what_was_observed(scene: Scene) -> None:
    """Review 2 of #5222: the reader's pass with no repository in scope measures as well (`build_due` with `urgent`
    runs `watch` before it returns), so the repository that left is forgotten and waits, back an hour later, only since
    it is measured again. Red before: the pass returned first, and the wait was an hour."""
    clock = scene.desk.hub.clock
    now = _an_hour_after_the_change(scene)
    _kept(scene, support.NUMBER, built=now - timedelta(minutes=1), changed=True)
    hubfacts.watch(scene.context, [scene.repo.id])
    clock.advance(30.0)
    built = scene.reader.loop.run_until_complete(hubfacts.build_due(scene.context, cast(Any, None), {}, urgent=True))
    assert built == 0
    clock.advance(3600.0)
    found = hubfacts.watch(scene.context, [scene.repo.id])
    assert found is not None
    assert found.count == 1
    assert found.oldest_s < hubfacts.LATE_S


def test_while_the_guard_holds_the_reader_the_wait_is_measured_and_logged(
    replay: Replay, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #2576: a pass the guard holds builds nothing, yet the reader measures what waits, so the gauges stay
    current and a wait the hold causes is logged as late."""
    hubfacts.watch(replay.scene.context, [replay.scene.repo.id])
    guard = cast(Any, replay.scene.reader.app).guard
    setattr(guard, "paused_until", lambda _at: _at + 3600)  # noqa: B010 - the stand-in's guard
    replay.scene.desk.hub.clock.advance(180)
    with caplog.at_level(logging.ERROR, logger="agent_hub.automerge"):
        replay.run()
    assert replay.started == {"urgent": [], "after": []}
    assert _value(metrics.FACTS.lines(), metrics.FACTS_WAIT) == 180
    assert any(record.getMessage().startswith("pulls.facts late: 3 open heads") for record in caplog.records)


def _value(lines: list[str], name: str) -> float:
    return float(next(line for line in lines if line.startswith(f"{name} ")).split()[1])
