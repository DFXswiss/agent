"""A pull request whose checks still run is not built for every step of a check
(`agent_hub.automerge.pendingwait`, `hubfacts._waits`, ADR-2939, amendment of 2027-01-02), and everything else that
changes it is built at once.

Red on the old state: every step of a check moved `changed_at`, and each one was a build that asked GitHub.

The scene is the one of `test_hubfacts_unchanged`: the real passes of builds against one state of GitHub, its
deliveries in the mirror and the reader's rows."""

from __future__ import annotations

import ast
import asyncio
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from agent_hub.automerge import buildhours, hubfacts, mirrored, pendingwait
from agent_hub.db import migrate
from agent_hub.deliveryledger import ledger
from agent_hub.pulls import metrics
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.test_hubfacts_requests import BASE, HEAD, NUMBER, Desk, stored
from tests.platform.hub.automerge.test_hubfacts_unchanged import NEXT, Lane, label
from tests.platform.hub.automerge.test_mirrored import HUMAN, STATES, Scene, at
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
AT = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
KEY = (uuid4(), 7)
ROW = pendingwait.Scene(pendingwait.PENDING, HEAD, "row", BASE, False)
HELD = mirrored.Mirrored(None, KEY[0], 1, "owner/name", KEY[1], 1, HEAD, False, 0, "digest", AT, apart="apart")
CONTEXT = SimpleNamespace(config=SimpleNamespace(features=None))
REQUESTED = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " idempotency_key, state, created_at, updated_at) SELECT gen_random_uuid(), r.org_id, gen_random_uuid(),"
    " r.full_name, p.number, 'develop', p.head_sha, 'hub', 'auto_merge', 'key-00001', 'queued', now(), now()"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id WHERE r.id = %s"
)
"""A live merge request of the scene's pull request, as `test_hubfacts_requests` writes it."""
ORDERED = (
    "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
    " SELECT gen_random_uuid(), p.org_id, p.repo_id, p.number, p.head_sha, 'ready', repeat('e', 64), 'hub', '{}', now()"
    " FROM hub.core_pull p WHERE p.repo_id = %s"
)
"""A Ready the hub ordered for the head of the scene's pull request."""
WRITTEN = (
    "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(), i.org_id, i.key,"
    " 'claimed', now() FROM hub.core_pull_intent i WHERE i.repo_id = %s"
)
"""The hub began to write it."""
ACTED = (
    "INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, number, base, head_sha,"
    " passed_over, role, role_read_at, created_at, outcome, outcome_at) SELECT gen_random_uuid(), gen_random_uuid(),"
    " p.org_id, gen_random_uuid(), 101, 'approve', r.full_name, p.number, p.base, p.head_sha, '{}', 'admin', now(),"
    " now(), 'done', p.changed_at FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.id = %s"
)
"""An act of a person at the newest time of the scene's pull request."""
CHECK = (
    "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id,"
    " read_at) SELECT gen_random_uuid(), p.org_id, p.repo_id, p.head_sha, %s::text, %s::text, %s::text, %s::text,"
    " %s::text, 1, GREATEST(p.read_at, p.changed_at) + interval '1 second' FROM hub.core_pull p WHERE p.repo_id = %s"
    " ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE SET status = EXCLUDED.status,"
    " conclusion = EXCLUDED.conclusion, read_at = EXCLUDED.read_at"
)
"""A step of a check of the head, written as the reader does: the trigger gives the pull request its time."""
TRIGGER = re.compile(r"CREATE (?:OR REPLACE )?FUNCTION hub\.core_pull_changed\(\).*?\$\$(.*?)\$\$", re.DOTALL)
"""The body of the trigger's function in a migration that defines it."""


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    TOLD.clear()
    hubfacts.reset()


# ------------------------------------------------------------------------------------------------ the rule alone


def test_the_wait_is_what_makes_a_later_build_provable() -> None:
    """The value itself is pinned: 95 seconds are the bound of the accepted exception (ADR-2939), and a longer wait
    needs a new decision of the owner, not only another constant somewhere else."""
    assert pendingwait.WAIT_S == mirrored.PROVEN_S + ledger.PASS_SECONDS == 95
    assert min(hubfacts.LATE_S, hubfacts.REBUILD_S, hubfacts.MAX_AGE_S) > pendingwait.WAIT_S


def test_only_the_build_of_the_facts_knows_the_wait() -> None:
    """What writes and announces the check rows, `ci` and `ci_counts` (the reader, the projector, `told`) imports no
    part of it, so none of them can be held back by it."""
    source, found = Path(migrate.__file__).parents[1], set()
    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "pendingwait" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import | ast.ImportFrom):
                module = node.module or "" if isinstance(node, ast.ImportFrom) else ""
                if any("pendingwait" in f"{module}.{name.name}" for name in node.names):
                    found.add(path.relative_to(source).as_posix())
    assert found == {"automerge/hubfacts.py"}


def test_the_row_leaves_out_exactly_the_columns_the_trigger_does() -> None:
    """`pendingwait.ROW_APART` against the newest migration that defines `hub.core_pull_changed()`, which names the
    columns once for the new row and once for the old one."""
    migrations = sorted(Path(migrate.__file__).with_name("migrations").glob("*.sql"))
    bodies = [found[1] for path in migrations if (found := TRIGGER.search(path.read_text(encoding="utf-8")))]
    lists = [re.findall(r"'(\w+)'", names) for names in re.findall(r"- ARRAY\[(.*?)\]", bodies[-1], re.DOTALL)]
    assert [sorted(names) for names in lists] == [sorted(pendingwait.ROW_APART)] * 2


def test_a_ground_needs_every_witness() -> None:
    found = pendingwait.ground("inputs", ROW, HELD, AT)
    assert found is not None
    assert found == pendingwait.Ground("inputs", pendingwait.PENDING, HEAD, "row", BASE, "apart", AT)
    assert found.until() == AT + timedelta(seconds=pendingwait.WAIT_S)
    assert pendingwait.ground("inputs", None, HELD, AT) is None
    assert pendingwait.ground("inputs", replace(ROW, tip=None), HELD, AT) is None
    assert pendingwait.ground("inputs", ROW, None, AT) is None
    assert pendingwait.ground("inputs", ROW, replace(HELD, apart=""), AT) is None


def later(seconds: float = 30, **changes: Any) -> pendingwait.Ground | None:
    found = pendingwait.ground("inputs", ROW, HELD, AT + timedelta(seconds=seconds))
    return None if found is None else replace(found, **changes)


def test_only_checks_changed_while_every_witness_is_the_same_and_the_checks_run() -> None:
    last = pendingwait.ground("inputs", ROW, HELD, AT)
    assert last is not None
    assert pendingwait.only_checks(last, later())
    assert pendingwait.only_checks(last, later(pendingwait.WAIT_S - 1))
    assert not pendingwait.only_checks(last, later(pendingwait.WAIT_S))
    assert not pendingwait.only_checks(None, later())
    assert not pendingwait.only_checks(last, None)
    others = {"inputs": "other", "sha": NEXT, "row": "other", "tip": NEXT, "apart": "other"}
    for name, value in others.items():
        change: dict[str, Any] = {name: value}
        assert not pendingwait.only_checks(last, later(**change)), change
    for name in ("light", "failed"):  # the light checks all ended, a check failed: news since the last build
        news: dict[str, Any] = {name: "other"}
        assert not pendingwait.only_checks(last, later(**news)), news
        assert pendingwait.only_checks(replace(last, **news), later(**news)), news  # the last build read them
        assert pendingwait.only_checks(replace(last, **news), later()), news  # they run again
    for state in ("success", "failure", "none"):
        assert not pendingwait.only_checks(last, later(ci=state)), state
        # a head whose checks had ended and run again is built as well
        assert not pendingwait.only_checks(replace(last, ci=state), later()), state


def test_a_wait_holds_until_its_time_and_ends_with_the_next_build() -> None:
    waits = pendingwait.Waits()
    last = pendingwait.ground("inputs", ROW, HELD, AT)
    assert last is not None
    waits.wait(KEY, AT, last.until())  # nothing is known of its last build: no wait
    assert (waits.waiting(AT), waits.until(KEY, AT)) == ({}, None)
    waits.built(KEY, last)
    assert waits.of(KEY) == last
    waits.wait(KEY, AT, last.until())
    assert waits.waiting(last.until() - timedelta(seconds=1)) == {KEY: AT}
    assert waits.waiting(last.until()) == {}
    assert waits.until(KEY, AT) == last.until()  # known until the next build, for its lateness
    assert waits.until(KEY, AT + timedelta(seconds=1)) is None  # a later change was not judged
    waits.built(KEY, None)
    assert (waits.of(KEY), waits.waiting(AT), waits.until(KEY, AT)) == (None, {}, None)
    waits.built(KEY, last)
    waits.wait(KEY, AT, last.until())
    waits.clear()
    assert (waits.of(KEY), waits.waiting(AT), waits.until(KEY, AT)) == (None, {}, None)


def test_the_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pendingwait, "KEPT_MAX", 2)
    waits = pendingwait.Waits()
    last = pendingwait.ground("inputs", ROW, HELD, AT)
    assert last is not None
    keys = [(uuid4(), number) for number in range(3)]
    for key in keys:
        waits.built(key, last)
        waits.wait(key, AT, last.until())
    assert [waits.of(key) is None for key in keys] == [True, False, False]
    assert waits.waiting(AT) == dict.fromkeys(keys[1:], AT)
    assert waits.until(keys[0], AT) is None


# ------------------------------------------------------------------------------------------------ a taken pull request


def taken(seconds: float = 30, trigger: str = buildhours.CHANGED, **more: Any) -> Any:
    when = AT + timedelta(seconds=seconds)
    pull = hubfacts.Due(KEY[0], KEY[1], "owner/name", when, trigger=trigger)
    return hubfacts._Job(pull, uuid4(), False, (), when, **{"held": HELD, "scene": ROW, **more})


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> None:
    """The last build of the pull request, taken at `AT`."""
    monkeypatch.setattr(hubfacts, "_inputs", lambda _context, _job: "inputs")
    pendingwait.WAITS.built(KEY, pendingwait.ground("inputs", ROW, HELD, AT))


@pytest.mark.usefixtures("built")
def test_a_step_of_a_check_is_no_build_and_counts_as_none() -> None:
    state, job = hubfacts._Pass(), taken()
    with buildhours.measured(buildhours.READY, job.pull.trigger):
        assert hubfacts._waits(CONTEXT, state, job)
    assert state.waited == 1
    assert buildhours.BUILDS.drain() == {}
    assert pendingwait.WAITS.waiting(job.at) == {KEY: job.pull.source_read_at}
    assert pendingwait.WAITS.waiting(AT + timedelta(seconds=pendingwait.WAIT_S)) == {}


@pytest.mark.usefixtures("built")
def test_further_steps_do_not_extend_the_wait() -> None:
    state, end = hubfacts._Pass(), AT + timedelta(seconds=pendingwait.WAIT_S)
    for seconds in (1, 30, 60, pendingwait.WAIT_S - 1):
        job = taken(seconds)
        assert hubfacts._waits(CONTEXT, state, job)
        assert pendingwait.WAITS.until(KEY, job.pull.source_read_at) == end
    assert pendingwait.WAITS.waiting(end) == {}
    assert not hubfacts._waits(CONTEXT, state, taken(pendingwait.WAIT_S))


NEVER: dict[str, Callable[[], tuple[Any, bool]]] = {
    "asked for once more": lambda: (taken(), True),
    "a new head": lambda: (taken(trigger=buildhours.MOVED), False),
    "a retry": lambda: (taken(trigger=buildhours.RETRY), False),
    "aged facts": lambda: (taken(trigger=buildhours.AGED), False),
    "a renewal": lambda: (taken(trigger=buildhours.RENEWAL), False),
    "the mirror's switches are off": lambda: (taken(scene=None), False),
    "the newest change is no step of a check": lambda: (taken(scene=replace(ROW, stepped=False)), False),
    "only the verdict on the heavy runs is left": lambda: (taken(scene=replace(ROW, running=False)), False),
    "the light checks ended": lambda: (taken(scene=replace(ROW, light="ended")), False),
    "a check or a suite failed beside others": lambda: (taken(scene=replace(ROW, failed="one")), False),
    "a merge, a Ready, a person or a release waits": lambda: (taken(scene=replace(ROW, awaited=True)), False),
    "the mirror does not hold it": lambda: (taken(held=None), False),
    "the mirror holds another head": lambda: (taken(held=replace(HELD, sha=NEXT)), False),
    "the row changed": lambda: (taken(scene=replace(ROW, row="other")), False),
    "the base moved": lambda: (taken(scene=replace(ROW, tip=NEXT)), False),
    "a comment, a review or a draft event": lambda: (taken(held=replace(HELD, apart="other")), False),
    "the checks ended": lambda: (taken(scene=replace(ROW, ci="success")), False),
    "a check failed": lambda: (taken(scene=replace(ROW, ci="failure")), False),
    "the time passed": lambda: (taken(pendingwait.WAIT_S), False),
}


@pytest.mark.usefixtures("built")
@pytest.mark.parametrize("name", NEVER)
def test_everything_else_is_built_at_once(name: str) -> None:
    state = hubfacts._Pass()
    job, asked = NEVER[name]()
    with buildhours.measured(buildhours.READ, job.pull.trigger) as build:
        assert not hubfacts._waits(CONTEXT, state, job, asked=asked)
    assert (state.waited, build.counted, pendingwait.WAITS.waiting(job.at)) == (0, True, {})


def test_a_pull_request_without_a_known_build_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hubfacts, "_inputs", lambda _context, _job: "inputs")
    assert not hubfacts._waits(CONTEXT, hubfacts._Pass(), taken())


@pytest.mark.usefixtures("built")
def test_a_second_process_without_the_last_build_builds_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The memory is the process's: one that does not know the last build takes the same step for a build."""
    assert hubfacts._waits(CONTEXT, hubfacts._Pass(), taken())
    state, job, other = hubfacts._Pass(), taken(), pendingwait.Waits()
    monkeypatch.setattr(pendingwait, "WAITS", other)
    with buildhours.measured(buildhours.READ, job.pull.trigger) as build:
        assert not hubfacts._waits(CONTEXT, state, job)
    assert (state.waited, build.counted, other.waiting(job.at)) == (0, True, {})


def deferred(job: str) -> int:
    """What the counter of the pull requests `job` left to wait shows."""
    line = f'{metrics.FACTS_DEFERRED}{{job="{job}"}} '
    return int(next(found for found in metrics.FACTS.lines() if found.startswith(line)).removeprefix(line))


def test_the_calls_count_and_log_what_they_left_to_wait(caplog: pytest.LogCaptureFixture) -> None:
    assert metrics.FACTS_JOBS == (buildhours.READ, buildhours.READY)
    before = [deferred(job) for job in metrics.FACTS_JOBS]
    caplog.set_level("INFO", logger="agent_hub.automerge")
    hubfacts._waited(buildhours.READY, hubfacts._Pass())
    assert caplog.messages == []
    hubfacts._waited(buildhours.READY, hubfacts._Pass(waited=2))
    assert caplog.messages == ["pulls.ready waited=2: only checks changed while they run"]
    assert [deferred(job) for job in metrics.FACTS_JOBS] == [before[0], before[1] + 2]
    with pytest.raises(ValueError, match="unknown job"):
        metrics.FACTS.deferred("another", 1)


def test_one_condition_says_where_facts_are_waited_for() -> None:
    """A wait is judged, kept and its lateness counted by the same condition, so none of them forgets an ordered Ready
    or an act of a person."""
    for statement in (hubfacts._SCENE, hubfacts._WAITS, hubfacts._WAITING):
        assert statement.count(hubfacts._AT_ONCE) == 1
    for part in (hubfacts._REQUESTED, hubfacts._RELEASE, hubfacts._READY_OWED, hubfacts._ACTED):
        assert part in hubfacts._AT_ONCE


class Rows:
    """A connection whose one statement finds these rows."""

    def __init__(self, *rows: tuple[Any, ...]) -> None:
        self.rows = list(rows)

    def execute(self, *_: Any) -> Any:
        return SimpleNamespace(fetchall=lambda: self.rows)


CHANGED = AT + timedelta(seconds=30)
"""The step of a check after the build at `AT`."""
UNTIL = AT + timedelta(seconds=pendingwait.WAIT_S)


def late(seconds: float, *, may_wait: bool = True, newest: datetime = CHANGED) -> list[float]:
    """How long the late heads wait `seconds` after `AT`, measured the last time at `AT`."""
    hubfacts._DUE_SEEN.clear()
    hubfacts._REPO_MEASURED.update({KEY[0]: AT})
    connection: Any = Rows((*KEY, "owner/name", newest, False, False, True, AT, newest, may_wait))
    found = hubfacts.waiting(connection, AT + timedelta(seconds=seconds), [KEY[0]])
    assert found.count == 1
    return [waits for _, _, waits in found.late]


@pytest.mark.usefixtures("built")
def test_facts_left_to_wait_are_late_from_the_end_of_the_wait() -> None:
    """Red before: a build that came right after its wait in a busy queue was late, 25 seconds after it became due."""
    limit = hubfacts.LATE_S
    assert late(30 + limit + 1) == [limit + 1]  # no wait was judged: late as before
    pendingwait.WAITS.wait(KEY, CHANGED, UNTIL)
    assert late(30 + limit + 1) == []
    assert late(pendingwait.WAIT_S + limit) == []
    assert late(pendingwait.WAIT_S + limit + 1) == [limit + 1]
    assert late(30 + limit + 1, may_wait=False) == [limit + 1]  # something waits for the facts
    step_after = CHANGED + timedelta(seconds=5)
    assert late(35 + limit + 1, newest=step_after) == [limit + 1]  # a later change was not judged
    pendingwait.WAITS.built(KEY, None)
    assert late(30 + limit + 1) == [limit + 1]


@pytest.mark.usefixtures("built")
def test_the_lag_of_a_build_counts_from_the_end_of_its_wait() -> None:
    hubfacts._DUE_SEEN[KEY] = AT
    pull = hubfacts.Due(KEY[0], KEY[1], "owner/name", CHANGED, changed_at=CHANGED, changed=True)
    after = UNTIL + timedelta(seconds=10)
    assert hubfacts._since(pull, after) == CHANGED
    pendingwait.WAITS.wait(KEY, CHANGED, UNTIL)
    assert hubfacts._since(pull, after) == UNTIL
    assert hubfacts._since(pull, after, awaited=True) == CHANGED
    assert hubfacts._since(pull, UNTIL - timedelta(seconds=1)) == CHANGED  # taken before the wait ended
    newer = replace(pull, source_read_at=after, changed_at=after)
    assert hubfacts._since(newer, after) == after


def test_outside_a_build_nothing_is_left_uncounted() -> None:
    buildhours.uncounted()  # no build runs in this context
    with buildhours.measured(buildhours.READ, buildhours.CHANGED):
        pass
    assert len(buildhours.BUILDS.drain()) == 1


# ------------------------------------------------------------------------------------------------ the real passes


def running(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Lane:
    """A pull request whose check runs, with facts that stand: the first build asks before the base's tip settled."""
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    check(lane, "build", "in_progress")
    twice(lane)
    return lane


def twice(lane: Lane, *, told: bool = False) -> None:
    lane.due()
    lane.build(told=told)
    lane.due(pendingwait.WAIT_S)  # sooner, the second one would wait
    lane.build(told=told)


def passed(lane: Lane, *, told: bool = False) -> tuple[int, int]:
    """One pass of a job: the builds it kept and every request it sent."""
    before, org = lane.github.asked, {lane.stored.repo: lane.stored.desk.org}
    run: Any = hubfacts.build_told if told else hubfacts.build_due
    kept = asyncio.run(run(lane.stored.context, lane.github, org))
    return kept, lane.github.asked - before


def check(
    lane: Lane, name: str, status: str, conclusion: str | None = None, *, kind: str = "check_run", workflow: str = ""
) -> None:
    """A check of the head takes a step: the newest change of the pull request."""
    lane.scene.execute(CHECK, kind, workflow, name, status, conclusion, str(lane.stored.repo))


def step(lane: Lane, status: str = "queued", seconds: float = 30) -> None:
    """A second check of the head takes a step, and the reader's row follows it."""
    minute = 3 if status == "queued" else 4
    lane.stored.deliver(("check_run", checks.run(2, status, minute, name="test")))
    lane.scene.reader(ci="pending", ci_counts='{"pending": 2}')
    lane.due(seconds)
    check(lane, "test", status)


def comment(lane: Lane) -> None:
    """One comment more, delivered and counted by the reader."""
    more = {**HUMAN, "id": 90, "created_at": at(5), "updated_at": at(5)}
    issue = {"number": NUMBER, "state": "open", "pull_request": {"url": "https://example.invalid"}}
    lane.stored.deliver(("issue_comment", {"action": "created", "issue": issue, "comment": more}))
    lane.scene.reader(comments=len(lane.scene.state.comments) + 1)


def read(lane: Lane, number: int = NUMBER) -> pendingwait.Scene | None:
    with lane.stored.desk.hub.pool.connection() as connection:
        return pendingwait.scene(connection, hubfacts._SCENE, lane.stored.repo, number)


def test_the_scene_is_the_reader_s_row_without_its_checks(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    first = read(lane)
    assert first is not None
    assert (first.ci, first.sha, first.tip, first.awaited) == (pendingwait.PENDING, HEAD, BASE, False)
    assert (first.stepped, first.running, first.light, first.failed) == (False, True, None, None)
    lane.scene.reader(ci="failure", ci_counts='{"failure": 1}')
    lane.changed()
    assert read(lane) == replace(first, ci="failure")
    lane.scene.reader(title="Another title")
    other = read(lane)
    assert other is not None
    assert other.row != first.row
    lane.branch("develop", NEXT)
    assert read(lane) == replace(other, tip=NEXT)
    lane.scene.execute(REQUESTED, str(lane.stored.repo))
    assert read(lane) == replace(other, tip=NEXT, awaited=True)
    assert read(lane, NUMBER + 1) is None


def scene_of(lane: Lane) -> pendingwait.Scene:
    found = read(lane)
    assert found is not None
    return found


def test_the_scene_says_what_the_checks_of_the_head_do(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    check(lane, "test", "queued")
    assert scene_of(lane).steps_only
    lane.changed()  # an act of a person or a push to the base: no check has this time
    assert not scene_of(lane).stepped
    check(lane, "lint", "in_progress", workflow="PR CI")  # the light workflow of the scene's repository
    assert (scene_of(lane).stepped, scene_of(lane).light) == (True, None)
    check(lane, "lint", "completed", "success", workflow="PR CI")
    ended = scene_of(lane).light
    assert ended is not None
    check(lane, "test", "completed", "success")
    assert (scene_of(lane).light, scene_of(lane).running) == (ended, True)
    check(lane, "build", "completed", "success")
    check(lane, "heavy test rows", "pending", kind="status")
    assert (scene_of(lane).stepped, scene_of(lane).running, scene_of(lane).failed) == (True, False, None)
    check(lane, "an app", "completed", "failure", kind="check_suite")
    assert scene_of(lane).failed is not None


def test_every_end_of_a_check_is_news_where_the_light_checks_have_no_known_name(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane = running(stored, monkeypatch)
    check(lane, "test", "queued")
    lane.scene.execute("UPDATE hub.core_repo SET full_name = 'owner/other' WHERE id = %s", str(lane.stored.repo))
    before = scene_of(lane)
    check(lane, "test", "in_progress")
    assert scene_of(lane).light == before.light  # a step that ends nothing may wait
    check(lane, "test", "completed", "success")
    after = scene_of(lane)
    assert after.light not in (None, before.light)
    assert (after.steps_only, after.failed) == (True, None)  # others still run


def test_the_mirror_s_rows_apart_from_the_checks_follow_no_check(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    before = lane.scene.held()
    assert before.apart
    stored.deliver(("check_run", checks.run(2, "queued", 3, name="test")))
    lane.scene.reader(ci="pending", ci_counts='{"pending": 2}')
    after = lane.scene.held()
    assert (after.apart, after.digest == before.digest) == (before.apart, False)
    comment(lane)
    assert lane.scene.held().apart not in ("", before.apart)
    lane.scene.reader(comments=99)  # more than the mirror holds: its list is not sure
    assert lane.scene.held().apart == ""


@pytest.mark.parametrize("told", [False, True])
def test_the_steps_of_a_running_check_cost_one_build_per_wait(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    lane.scene.reader(review1_on_head=True, review1_result="no_defect")  # what the job of the events builds
    twice(lane, told=told)
    buildhours.BUILDS.drain()
    key = (lane.stored.repo, NUMBER)
    job = buildhours.READY if told else buildhours.READ
    before, decided = deferred(job), len(lane.decided)
    step(lane)
    TOLD.tell([key])
    assert passed(lane, told=told) == (0, 0)
    assert (deferred(job) - before, TOLD.known() if told else {}) == (1, {})
    assert passed(lane, told=told) == (0, 0)  # left out of the due ones, not judged again
    assert deferred(job) - before == 1
    step(lane, "in_progress", seconds=1)  # the next step: judged again, on the hub's own rows alone
    assert passed(lane, told=told) == (0, 0)
    assert (deferred(job) - before, len(lane.decided) - decided) == (2, 0)
    assert buildhours.BUILDS.drain() == {}  # none of them is a build
    lane.scene.clock.advance(pendingwait.WAIT_S)
    lane.scene.healthy(ahead=0)
    lane.stored.reconciled(lane.scene.clock())
    assert passed(lane, told=told)[0] == 1
    assert len(buildhours.BUILDS.drain()) == 1
    assert pendingwait.WAITS.waiting(lane.scene.clock()) == {}


CHANGES: dict[str, Callable[[Lane], object]] = {
    "a comment": comment,
    "a label": label,
    "a review": lambda lane: lane.scene.reader(review1_on_head=True, review1_result="no_defect"),
    "a push to the base": lambda lane: lane.branch("develop", NEXT),
    "the checks ended": lambda lane: lane.scene.reader(ci="success", ci_counts='{"success": 2}'),
    "a check failed": lambda lane: lane.scene.reader(ci="failure", ci_counts='{"pending": 1, "failure": 1}'),
}


@pytest.mark.parametrize("name", CHANGES)
def test_every_other_change_is_built_at_once(stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    CHANGES[name](lane)
    lane.due(1)
    check(lane, "another", "queued")  # a step of a check right after it does not hide it
    assert scene_of(lane).stepped
    assert passed(lane)[0] == 1


def test_a_change_that_is_no_step_of_a_check_is_built_at_once(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """An act of a person on the page moves the time of the pull request alone: no row of it says so."""
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    lane.due(1)
    assert passed(lane)[0] == 1


def test_an_act_of_a_person_is_built_at_once_behind_a_step(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    lane.scene.execute(ACTED, str(lane.stored.repo))
    assert due_now(lane) == [NUMBER]  # it ends the wait that runs
    check(lane, "another", "queued")
    assert (scene_of(lane).stepped, scene_of(lane).awaited) == (True, True)
    assert passed(lane)[0] == 1
    assert not scene_of(lane).awaited  # the build read it
    step(lane, "in_progress", 1)
    assert passed(lane) == (0, 0)


def test_an_ordered_ready_never_waits(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub defers its Ready while the facts of the head are not current. Red before: each step of a check that
    still ran put it off by up to `WAIT_S`."""
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    lane.scene.execute(ORDERED, str(lane.stored.repo))
    assert due_now(lane) == [NUMBER]  # it ends the wait that runs
    check(lane, "another", "queued")
    assert passed(lane)[0] == 1  # and begins none
    lane.scene.execute(WRITTEN, str(lane.stored.repo))
    step(lane, "in_progress", 1)
    assert passed(lane) == (0, 0)


def test_the_end_of_the_light_checks_is_built_at_once(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    check(lane, "build", "in_progress")
    check(lane, "lint", "in_progress", workflow="PR CI")
    twice(lane)
    step(lane)
    assert passed(lane) == (0, 0)
    lane.due(1)
    check(lane, "lint", "completed", "success", workflow="PR CI")
    check(lane, "another", "queued")  # a later step does not hide it
    assert passed(lane)[0] == 1
    step(lane, "in_progress", 1)
    assert passed(lane) == (0, 0)  # the build read it


@pytest.mark.parametrize("name", ["only the verdict on the heavy runs is left", "a suite failed"])
def test_the_end_of_what_a_build_waits_for_is_built_at_once(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    lane.due(1)
    if name == "a suite failed":
        check(lane, "an app", "completed", "failure", kind="check_suite")
    else:
        check(lane, "build", "completed", "success")
        check(lane, "test", "completed", "success")
        check(lane, "heavy test rows", "pending", kind="status")
    assert passed(lane)[0] == 1


def due_now(lane: Lane) -> list[int]:
    now = lane.scene.clock()
    with lane.stored.desk.hub.pool.connection() as connection:
        found = hubfacts.due(connection, now, repos=[lane.stored.repo], waits=pendingwait.WAITS.waiting(now))
    return [pull.number for pull in found]


def test_a_merge_request_ends_the_wait_without_a_change(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    assert due_now(lane) == []
    lane.scene.execute(REQUESTED, str(lane.stored.repo))
    assert due_now(lane) == [NUMBER]


@pytest.mark.parametrize("state", ["success", "failure"])
def test_no_wait_outlasts_the_checks(stored: Desk, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """The end of the checks ends a wait that runs by the CI state alone, whatever the times of the row say."""
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    assert due_now(lane) == []
    lane.scene.reader(ci=state, ci_counts=f'{{"{state}": 2}}')
    assert due_now(lane) == [NUMBER]
    assert passed(lane)[0] == 1


def test_a_build_asked_for_once_more_does_not_wait(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    lane.scene.reader(review1_on_head=True, review1_result="no_defect")
    twice(lane, told=True)
    step(lane)
    assert passed(lane, told=True) == (0, 0)
    assert TOLD.again((lane.stored.repo, NUMBER))  # the first one is due at once
    assert passed(lane, told=True)[0] == 1


def test_a_process_that_starts_builds_what_the_one_before_left_to_wait(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    hubfacts.reset()  # the memories of a process that starts
    assert passed(lane)[0] == 1


def test_a_failed_build_leaves_nothing_to_wait_on(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    key = (lane.stored.repo, NUMBER)
    assert pendingwait.WAITS.of(key) is not None
    pendingwait.WAITS.built(key, None)  # as `_build_one` does after a build that failed or is not sure
    step(lane)
    assert passed(lane)[0] == 1
