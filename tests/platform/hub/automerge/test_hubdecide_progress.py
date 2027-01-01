"""U-HUB-automerge (ADR-695 section 10 point 9; Review 2 of #4209 at 75dffb98, merge blocker 1): every pull request that
turns ready, and every one whose live attempt ends, is decided within a bound of sweeps, whatever waits before it.

A simulation of `SWEEPS` sweeps of the job `automerge.hub_decide` (`hubdecide.decide_finished`) with the real limits of
the decision (`SCAN_LIMIT`, `DECIDE_PER_PASS`, `HAND_OVERS_PER_PASS`, `FINISHED_WINDOW_LIMIT`, `TRIED_SECONDS`) and a
clock that moves `SWEEP_SECONDS` per sweep, on a real PostgreSQL. After a restart 100 finished pull requests with seven
waiting links each (`WAITING`; seven does not divide `DECIDE_PER_PASS`, so passes split pull requests, Review 1 of #4209
at 0d8224c9), 40 with a live attempt (`LIVE`) and a ready one with the newest build (`READY`) after them in the order
of the keys - the scene of the blocker. Then live attempts end (sweeps 10 and 70), a waiting one turns
ready and a write wakes its workgroup during a sweep (25), a new ready pull request comes (30), every build is renewed
(60, 120), the hub restarts with a waiting one ready (90), and a write wakes every link with another one ready (110).
The waiting list holds at most `WAITING_MAX` entries (140), fewer than the 141 and later 142 finished pull requests, so
its overflow is part of every sweep: after each restart it leaves out the oldest builds, which are all due, until a pass
lets entries wait, and from then it drops one that waits or holds a live attempt in each sweep and finds it again. The
bound holds for a pull request in the list; one the overflow leaves out while every entry is due has none until it
gets a place (`hubdecide.WAITING_MAX`), so none turns while it is left out; and a restart empties the list, so the
bound of one not decided by then counts from the restart. Each link's decision is a model
(`hubdecide._decided`): a waiting link waits, a ready one is ordered and its attempt is live from then, the end of a
live attempt is taken.

The bound (`BOUND`): the sweeps to decide the most links, orders and pull requests that can be due ahead of one that
turned - every other finished pull request - at the limits of a pass, plus the sweep that finds a new one and the
sweep the write of sweep 25 overtakes; this scene holds it (`hubdecide._FINISHED_AFTER` claims no general bound
from it, Review 2 of #4209 at ac436270). The test reads only what every version of the module has
(`decide_finished`, `again`, `_decided`, `wake`), so it runs on the states before this design as well."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import hubdecide
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts, ready
from tests.platform.hub.automerge.test_executor_handover import core_repo
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7

SWEEPS = 150
WAITING = range(1000, 1100)
LIVE = range(900, 940)
READY = 1100
NEW = 1200
SPLIT = 1300
LINKS = 7
SIZE = 140
"""`hubdecide.WAITING_MAX` in the simulation: fewer than its finished pull requests."""
LINKS_AHEAD = len(WAITING) * LINKS + len(LIVE) + 1
"""The most links due ahead of one that turned: every other finished pull request's (`READY` and `NEW` one each)."""
ORDERS_AHEAD = 4
"""The most of those links that order: the other pull requests that turn ready (an ended attempt orders nothing)."""
PULLS_AHEAD = len(WAITING) + len(LIVE) + 1
"""The most pull requests due ahead of one that turned: every other finished one."""
BOUND = (
    math.ceil(LINKS_AHEAD / hubdecide.DECIDE_PER_PASS)
    + math.ceil(ORDERS_AHEAD / hubdecide.HAND_OVERS_PER_PASS)
    + math.ceil(PULLS_AHEAD / hubdecide.SCAN_LIMIT)
    + 1
    + 2
)
"""After how many sweeps at most a pull request that turned ready or whose attempt ended is decided, counted from the
sweep in which it turned, that one included: for the most due ahead of it 38 + 1 + 4 + 1, and two sweeps more - the
one that finds a new pull request and the one the write of sweep 25 overtakes: 46."""
MEMORY = ("WAITING", "TRIED", "TRIED_PULLS", "_DUE", "_LIVE", "_FINISHED_AFTER", "_UNLINKED_AFTER", "_UNLINKED_FIRST")
"""The memory of the process in every version of the module: a restart begins with all of it empty."""

PULLS = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by, review1_on_head, review1_result,
  review2_on_head, review2_result, ci)
SELECT {V7}, p.org_id, p.repo_id, n, p.title, p.author, p.draft, p.state, p.base, p.head, p.head_sha, p.created_at,
  p.updated_at, p.class, p.counted, p.merge_ready, p.release, p.read_at, p.written_by, p.review1_on_head,
  p.review1_result, p.review2_on_head, p.review2_result, p.ci
FROM hub.core_pull p CROSS JOIN unnest(%(numbers)s::int[]) n WHERE p.repo_id = %(repo)s AND p.number = %(template)s;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT f.repo_id, n, f.org_id, f.head_sha, f.base_ref, f.facts, f.checks_read,
  %(now)s + n * interval '1 millisecond', f.source_read_at
FROM hub.core_pull_facts f CROSS JOIN unnest(%(numbers)s::int[]) n
WHERE f.repo_id = %(repo)s AND f.number = %(template)s;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, p.org_id, p.repo_id, p.number, %(task)s, {V7}, 'created', 'operation', now() - k * interval '1 second'
FROM hub.core_pull p CROSS JOIN generate_series(1, %(links)s) k
WHERE p.repo_id = %(repo)s AND p.number = ANY(%(numbers)s::int[]);
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)
SELECT ct.id, %(wg)s, 1, left(md5(ct.id::text) || md5(ct.task_id::text), 42) || 'A', ct.task_id, %(user)s, 'asked',
  repeat('A', 379), ct.at, ct.at
FROM hub.core_pull_task ct WHERE ct.repo_id = %(repo)s AND ct.number = ANY(%(numbers)s::int[]);
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT i.wg_id, i.epoch, i.tag, i.task_id, {V7}, i.created_at FROM hub.pr_involvement i JOIN hub.core_pull_task ct
  ON ct.id = i.id WHERE ct.repo_id = %(repo)s AND ct.number = ANY(%(numbers)s::int[])
"""
"""Finished pull requests `numbers` as copies of the scene's (`template`), each with `links` task links of the scene's
task, an involvement and a link each, and its own build `now` plus its number in milliseconds."""
MERGING = """
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, head_key, facts_key, attempt, handed, refusals, restarted,
  classed, updated_at)
SELECT wg_id, epoch, tag, 'merging', repeat('A', 43), repeat('A', 43), attempt, attempt, 0, false, false, now()
FROM (SELECT %(wg)s::uuid AS wg_id, 1 AS epoch, tag, gen_random_uuid() AS attempt FROM unnest(%(tags)s::text[]) tag) s
ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = 'merging', attempt = EXCLUDED.attempt, handed = EXCLUDED.handed
"""
"""An attempt handed to the executor whose request is open: live (`hubdecide._LIVE_OF`)."""
ENDED = "UPDATE hub.auto_merge_state SET state = 'waiting', attempt = NULL, handed = NULL WHERE tag = ANY(%(tags)s)"
"""The executor ended the attempt: the link may be decided again (`hubdecide._LINKS_OF`)."""
FINISHED_AS_READY = (
    "UPDATE hub.core_pull p SET review2_on_head = r.review2_on_head, review2_result = r.review2_result"
    f" FROM hub.core_pull r WHERE r.repo_id = p.repo_id AND r.number = {READY} AND p.repo_id = %(repo)s"
    f" AND p.number = {NEW}"
)
"""`NEW`, copied from the template after the template's Review 2 was marked with defects, finished as `READY` is."""
REBUILT = (
    "UPDATE hub.core_pull_facts SET built_at = %(now)s + number * interval '1 millisecond'"
    " WHERE repo_id = %(repo)s AND number = ANY(%(numbers)s::int[])"
)


@dataclass
class Model:
    """The decisions of the links (`decide`) and when each pull request turned and was decided, by sweep."""

    owner: psycopg.Connection[Any]
    wg: str
    tags_of: dict[int, list[str]] = field(default_factory=dict)
    kinds: dict[str, str] = field(default_factory=dict)
    sweep: int = 0
    turned: dict[int, int] = field(default_factory=dict)
    decided: dict[int, int] = field(default_factory=dict)
    during: dict[int, Callable[[], None]] = field(default_factory=dict)

    def number_of(self, tag: str) -> int | None:
        return next((number for number, tags in self.tags_of.items() if tag in tags), None)

    def decide(self, _pool: Any, key: Any, _now: Any, tried: list[bool], *_args: Any, **_kwargs: Any) -> Any:
        """`hubdecide._decided`: a write during the sweep comes before its first decision (`during`)."""
        self.happen()
        tag = key[2]
        number = self.number_of(tag)
        kind = self.kinds.get(tag, "waiting")
        if number is not None and kind == "ready":
            for other in self.tags_of[number]:
                self.kinds[other] = "waiting"  # one live request per pull request
            self.kinds[tag] = "ordered"
            self.owner.execute(MERGING, {"wg": self.wg, "tags": [tag]})
            tried.append(True)
            self.decided.setdefault(number, self.sweep)
            return ["ordered"]
        if number is not None and kind == "ended":
            self.kinds[tag] = "taken"
            self.decided.setdefault(number, self.sweep)
        return None

    def happen(self) -> None:
        if self.sweep in self.during:
            self.during.pop(self.sweep)()

    def turn_ready(self, number: int) -> None:
        for tag in self.tags_of[number]:
            self.kinds[tag] = "ready"
        self.turned[number] = self.sweep

    def end(self, numbers: range) -> None:
        tags = [tag for number in numbers for tag in self.tags_of[number]]
        self.owner.execute(ENDED, {"tags": tags})
        for number in numbers:
            for tag in self.tags_of[number]:
                self.kinds[tag] = "ended"
            self.turned[number] = self.sweep


def restarted() -> None:
    for name in MEMORY:
        found = getattr(hubdecide, name, None)
        if found is not None:
            found.clear()


def seed(owner: psycopg.Connection[Any], model: Model, values: dict[str, Any], numbers: list[int], links: int) -> None:
    for statement in PULLS.split(";"):
        owner.execute(statement, {**values, "numbers": numbers, "links": links})
    rows = owner.execute(
        "SELECT ct.number, i.tag FROM hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id"
        " WHERE ct.repo_id = %s AND ct.number = ANY(%s::int[]) ORDER BY ct.number, i.tag",
        (values["repo"], numbers),
    ).fetchall()
    for number, tag in rows:
        model.tags_of.setdefault(int(number), []).append(str(tag))


def test_a_pass_goes_through_the_first_due_pull_request_in_full() -> None:
    """The proof's premise (`hubdecide._FINISHED_AFTER`): the links of one pull request a pass reads
    (`ROWS_PER_PULL`) fit into the links it reads (`SCAN_LIMIT`), decides (`DECIDE_PER_PASS`) and hands over
    (`HAND_OVERS_PER_PASS`), so the first due pull request is gone through in full unless a lock or a write ends the
    pass."""
    smallest = min(hubdecide.SCAN_LIMIT, hubdecide.DECIDE_PER_PASS, hubdecide.HAND_OVERS_PER_PASS)
    assert smallest >= hubdecide.ROWS_PER_PULL


def test_every_ready_pull_request_is_decided_within_the_bound(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    clock = desk.hub.clock
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = %s", NUMBER)
    wg = str(checkpoints.scene.wg)
    values = {
        "repo": UUID(str(repo)),
        "template": NUMBER,
        "task": task,
        "wg": wg,
        "user": checkpoints.scene.reader.id,
        "now": clock(),
    }
    model = Model(owner, wg)
    seed(owner, model, values, list(WAITING), LINKS)
    seed(owner, model, values, [*LIVE, READY], 1)
    owner.execute(MERGING, {"wg": wg, "tags": [tag for number in LIVE for tag in model.tags_of[number]]})
    owner.execute("UPDATE hub.core_pull SET review2_result = 'defects' WHERE number = %s", (NUMBER,))  # the template
    owner.execute("ANALYZE hub.core_pull, hub.core_pull_facts, hub.core_pull_task, hub.pr_involvement, hub.pr_link")
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    monkeypatch.setattr(hubdecide, "WAITING_MAX", SIZE, raising=False)
    monkeypatch.setattr(hubdecide, "_decided", model.decide)
    restarted()
    model.turn_ready(READY)

    def woken() -> None:
        model.turn_ready(1050)
        hubdecide.again(wg=wg)  # a write of its workgroup during the sweep

    model.during[25] = woken
    everything = [*LIVE, *WAITING, READY]
    for sweep in range(SWEEPS):
        model.sweep = sweep
        before(model, values, everything, clock)
        hub_pass(checkpoints)
        model.happen()  # a write meant during a sweep that decided nothing comes after it
        clock.advance(hubdecide.SWEEP_SECONDS)
    late = reported(model)
    assert not late, late


def test_a_builds_pass_skips_no_link_a_sweep_decided(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4209 at 229a75d0: a sweep decided the first two links of a pull request (the hub's Ready) and split
    it (`hubdecide.Waiting.decided`); the Ready is written and its facts carried under the same build time
    (`hubfacts._carry`), which calls no `again`. The build's own pass skips nothing: the first link orders at once."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = %s", NUMBER)
    wg = str(checkpoints.scene.wg)
    values = {"repo": UUID(str(repo)), "template": NUMBER, "task": task, "wg": wg, "now": desk.hub.clock()}
    model = Model(owner, wg)
    seed(owner, model, {**values, "user": checkpoints.scene.reader.id}, [SPLIT], 3)
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    monkeypatch.setattr(hubdecide, "_decided", model.decide)
    restarted()
    pull = (UUID(str(repo)), SPLIT)
    [(built,)] = desk.rows("SELECT built_at FROM hub.core_pull_facts WHERE number = %s", SPLIT)
    first, second, _third = model.tags_of[SPLIT]
    split = frozenset((wg, 1, tag) for tag in (first, second))
    hubdecide.WAITING[pull] = hubdecide.Waiting(built, 1, decided=split, generation=hubdecide._generation())
    model.kinds[first] = "ready"  # the Ready is written, the facts carried: the first link may order now
    assert hub_pass(checkpoints, pulls=[pull]) == 1
    assert model.kinds[first] == "ordered"
    assert hubdecide.WAITING[pull].decided == frozenset()


def before(model: Model, values: dict[str, Any], everything: list[int], clock: Any) -> None:
    """What happens before the sweep `model.sweep` (module docstring)."""
    sweep = model.sweep
    if sweep == 10:
        model.end(LIVE[:20])
    if sweep == 30:
        seed(model.owner, model, {**values, "now": clock()}, [NEW], 1)
        model.owner.execute(FINISHED_AS_READY, {"repo": values["repo"]})  # the template's Review 2 is marked
        everything.append(NEW)
        model.turn_ready(NEW)
    if sweep in (60, 120):
        model.owner.execute(REBUILT, {"repo": values["repo"], "numbers": everything, "now": clock()})
    if sweep == 70:
        model.end(LIVE[20:])
    if sweep == 90:
        restarted()
        # the list's places are memory: a restart begins the bound of every one not decided yet anew
        for number in model.turned:
            if number not in model.decided:
                model.turned[number] = sweep
        model.turn_ready(1010)
    if sweep == 110:
        model.turn_ready(1090)
        hubdecide.again(every=True)


def reported(model: Model) -> dict[int, int | None]:
    """Print after how many sweeps each pull request that turned was decided; those over `BOUND` or never decided."""
    sweeps = {
        number: (model.decided[number] - turned + 1 if number in model.decided else None)
        for number, turned in model.turned.items()
    }
    late = {number: taken for number, taken in sweeps.items() if taken is None or taken > BOUND}
    taken = [value for value in sweeps.values() if value is not None]
    print()  # after the test's name
    print(
        "progress: bound",
        BOUND,
        "turned",
        len(sweeps),
        "decided",
        len(taken),
        "most sweeps",
        max(taken, default=None),
        "late",
        sorted(late.items())[:12],
    )
    for number in (READY, 1050, NEW, 1010, 1090, LIVE[0], LIVE[-1]):
        print("progress:", number, "turned in sweep", model.turned.get(number), "sweeps to decide", sweeps.get(number))
    return late
