"""U-HUB-openpulls-events (ADR-1517 section 12, rule E-105): the guard of open pull requests and the status of a task
follow an event or a deadline by themselves; the minute passes find nothing afterwards and log what they had to catch.
Against a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import pulls as attention_pulls
from agent_hub.attention import store as attention_store
from agent_hub.attention.derive import MERGE
from agent_hub.automerge import hubfacts
from agent_hub.coordinator import nextstore
from agent_hub.coordinator import noted as coordinator_noted
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, OPEN_PULL_GUARD
from agent_hub.jobs.turns import HOLDING_MS, Turns, bound
from agent_hub.merging import basetake
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.openpulls import jobs, noted, store, wakes
from agent_hub.operations.steps import FINISHED_SIGNAL
from agent_hub.pulls import told
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.transitions import RESTED_SIGNAL
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.openpulls.test_openpulls import (
    HEAD,
    LATER,
    NUMBER,
    REPO,
    _delivered,
    _notices,
    _now,
    _orders,
    _session,
    _sweep,
)
from tests.platform.hub.openpulls.test_wakes import (
    AGAIN,
    UNFINISHED,
    Scene,
    _audited,
    _base_moved,
    _fails,
    _former_orders,
    _idle,
    _kinds,
    _left_to_retire,
    _recheck,
    _record,
    _rows,
    _served,
    _shown,
    _used_up,
)
from tests.platform.hub.operations.support import Ops

MINUTE = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """No note, no deadline and no left-over step of another test, both passes past their first round; the wakes of the
    job, as `(name, after)`."""
    monkeypatch.setattr(noted, "NOTED", coordinator_noted.Noted())
    monkeypatch.setattr(noted, "DUE", noted.Deadlines())
    for module, name in ((jobs, "LEFT"), (jobs, "NOTED_LEFT"), (attention_jobs, "FOLLOWED")):
        monkeypatch.setattr(module, name, Turns("invented.job"))
    monkeypatch.setattr(jobs, "_after", [store.FIRST])
    monkeypatch.setattr(jobs, "_caught_up", [True])
    monkeypatch.setattr(attention_jobs, "_caught_up", [True])
    found: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> bool:
        found.append((name, after))
        return True

    for module in (noted, jobs):
        monkeypatch.setattr(module, "wake", wake)
    return found


def _context(ops: Ops, now: datetime, *off: str) -> Any:
    config = ops.hub.app.state.hub.config
    switches = SimpleNamespace(enabled=lambda name: name not in off and config.features.enabled(name))
    named = SimpleNamespace(features=switches, device_online_seconds=config.device_online_seconds)
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=named)


def _step(ops: Ops, now: datetime, *off: str) -> dict[str, int]:
    return jobs.step_noted(_context(ops, now, *off))


def _key(scene: Scene) -> tuple[UUID, int]:
    return UUID(scene.repo), NUMBER


def _finished(ops: Ops) -> Scene:
    """An idle task whose pull request has its facts."""
    scene = _idle(ops)
    _rows(ops, scene, "success")
    return scene


def _state(ops: Ops, scene: Scene, state: str) -> None:
    ops.desk.execute("UPDATE hub.core_pull SET state = %s WHERE repo_id = %s", state, scene.repo)


def _quiet(caplog: pytest.LogCaptureFixture) -> bool:
    return "caught" not in caplog.text


def _due(scene: Scene) -> datetime | None:
    found = noted.DUE.get(_key(scene))
    return None if found is None else found[0]


def _built(ops: Ops, scene: Scene) -> None:
    """A link of the open task names the pull request, as the device of its session reported it, so the hub builds its
    facts (`hubfacts.BUILT_FOR`)."""
    involvement, tag = uuid7(), f"w{1:041d}A"
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        ops.scene.wg,
        tag,
        scene.task,
        scene.session,
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, now(), now())",
        involvement,
        ops.scene.wg,
        tag,
        scene.task,
        scene.session,
        "A" * 379,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, %s, %s, 'created', 'operation', %s, %s)",
        involvement,
        ops.desk.org,
        scene.repo,
        NUMBER,
        scene.task,
        uuid7(),
        scene.ended - timedelta(hours=1),
    )


def _changed(ops: Ops, scene: Scene, at: datetime) -> None:
    """The pull request changed at `at`, and the event noted it."""
    ops.desk.execute("UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s", at, scene.repo)
    told.announce([_key(scene)])


def _after(ops: Ops, scene: Scene) -> datetime:
    """A time the guard may act at, not before the newest change of the scene, which has the database's own time."""
    [(changed,)] = ops.desk.rows("SELECT changed_at FROM hub.core_pull WHERE repo_id = %s", scene.repo)
    return max(scene.ended + LATER, cast(datetime, changed))


def test_an_event_and_then_the_deadline_act_without_a_pass(
    ops: Ops, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """Red before: the change waited for the minute pass, and so did the end of the ten minutes."""
    scene = _finished(ops)
    told.announce([_key(scene)])
    assert woken == [(noted.JOB, coordinator_noted.SETTLE_S)]
    assert _step(ops, scene.ended + MINUTE) == {"left": 1}  # its turn just ended
    due = _due(scene)
    assert due is not None
    assert scene.ended < due <= scene.ended + LATER
    assert woken[1:] == [(noted.JOB, (due - scene.ended - MINUTE).total_seconds())]  # the job comes at that time
    assert _step(ops, due - timedelta(seconds=1)) == {}
    assert _step(ops, due) == {"notice": 1}  # nobody noted anything
    assert [row[:3] for row in _orders(ops, scene.repo)] == [("notice", scene.session, HEAD)]
    assert _due(scene) == due + store.REPEAT_AFTER
    assert _sweep(ops, due + MINUTE) == {"told": 1}
    _recheck(ops)
    assert _quiet(caplog)


def _hinted(ops: Ops, published: MemoryPublisher) -> bool:
    """Whether the session's device was told to fetch its notices since the last call."""
    told_to = {str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT}
    published.clear()
    assert told_to <= {str(ops.device.id)}
    return bool(told_to)


@pytest.mark.parametrize("wait", ["outdated", "merge_state"])
def test_a_notice_kept_back_is_told_to_the_device_when_it_is_on_offer_again(
    ops: Ops, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    """A push to the base while the device asks. Red before: the pass that ended the wait told nobody, so the session
    got its notice with the device's own tick, up to two minutes later."""
    scene = _idle(ops)
    step = ["draft"]  # the next step the hub works out in a pass
    monkeypatch.setattr(nextstore, "store_now", lambda _context, _pulls: _shown(ops, scene, *step))
    at = _after(ops, scene)
    told.announce([_key(scene)])
    assert _step(ops, at) == {"notice": 1}
    assert _hinted(ops, published)
    _base_moved(ops, scene)
    assert _notices(ops) == []  # the device follows the hint in exactly this moment
    if wait == "merge_state":  # GitHub works the merge state out again, and its answer is the next event
        step.append(wait)
        told.announce([_key(scene)])
        at += timedelta(seconds=1)
        assert _step(ops, at) == {"told": 1}
        assert not _hinted(ops, published)  # there is nothing to fetch yet
        assert _notices(ops) == []
        step.remove(wait)
    told.announce([_key(scene)])
    at += timedelta(seconds=1)
    assert _step(ops, at) == {"told": 1}
    assert _hinted(ops, published)
    _delivered(ops, scene.session, at)
    published.clear()
    told.announce([_key(scene)])
    assert _step(ops, at + LATER) == {"told": 1}
    assert not _hinted(ops, published)  # it was taken
    assert [row[0] for row in _orders(ops, scene.repo)] == ["notice"]


def test_a_notice_kept_back_is_due_when_what_keeps_it_back_counts_as_lost(ops: Ops) -> None:
    """Without an event the deadline ends the wait, also when the decision itself holds longer or has no end."""
    scene = _idle(ops)
    with ops.hub.pool.connection() as connection:
        found = store.read_pull(connection, UUID(scene.repo), NUMBER)
    assert found is not None
    now, device = scene.ended, UUID(str(ops.device.id))
    began = now - timedelta(minutes=50)
    waits = wakes.Known(actor="nobody", kind="idle", blockers=("merge_state",), waited=began)
    pull, lost = replace(found, own=True, known=waits), began + store.REPEAT_AFTER
    for due, expected in ((None, lost), (now + store.REPEAT_AFTER, lost), (now + MINUTE, now + MINUTE)):
        kept = store._told_again(pull, store.Step("told", due=due), device, now, None)
        assert (kept.device, kept.due) == (None, expected)
    told_again = store._told_again(pull, store.Step("told"), device, lost, None)
    assert (told_again.device, told_again.due) == (device, None)
    other = replace(pull, own=False)
    assert store._told_again(other, store.Step("told"), device, now, None) == store.Step("told")


def test_the_close_of_a_pull_request_ends_the_shown_limit_at_once(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    """Red before: nothing is written to the task, so the status kept the limit until the recheck. It follows also while
    the guard is off."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    assert _sweep(ops, at) == {"limit": 1}
    assert _record(ops, scene) == UNFINISHED
    caplog.clear()
    _state(ops, scene, "merged")
    told.announce([_key(scene)])
    assert _step(ops, at, OPEN_PULL_GUARD) == {}
    assert _record(ops, scene) != UNFINISHED
    _recheck(ops)
    assert _quiet(caplog)


def test_the_close_ends_what_a_failed_task_says_beside_its_failure_at_once(
    ops: Ops, caplog: pytest.LogCaptureFixture
) -> None:
    """Red before: a failed task keeps its own reason, so the event did not find it, and that its wakes are used up
    stayed until the recheck, which logged it as a defect of the event path."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    _fails(ops, scene)
    assert _sweep(ops, at + LATER) == {"gave_up": 1}
    at += AGAIN
    assert _sweep(ops, at) == {"start": 1}
    _fails(ops, scene)
    at += AGAIN
    assert _sweep(ops, at) == {"limit": 1}
    assert _served(ops, scene)["pulls_unfinished"] is True
    caplog.clear()
    _state(ops, scene, "closed")
    told.announce([_key(scene)])
    assert _step(ops, at, OPEN_PULL_GUARD) == {}
    after = _served(ops, scene)
    assert "pulls_unfinished" not in after
    assert after["reason"] == "session_failed"
    _recheck(ops)
    assert _served(ops, scene) == after
    assert _quiet(caplog)


def _failed_limit(ops: Ops, scene: Scene) -> datetime:
    """Both sessions the hub started for the closed task failed, and the wakes are used up: when."""
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    _fails(ops, scene)
    assert _sweep(ops, at + LATER) == {"gave_up": 1}  # once per head, before the next start
    at += AGAIN
    assert _sweep(ops, at) == {"start": 1}
    _fails(ops, scene)
    at += AGAIN
    assert _sweep(ops, at) == {"limit": 1}
    return at


@pytest.mark.parametrize("way", ["event", "recheck"])
def test_a_failed_task_says_again_that_its_wakes_are_used_up(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, way: str
) -> None:
    """Red before: once a person had the next step, the record said it no more, and nothing looked at the failed task
    again when an agent had the next step once more."""
    scene, lack = _idle(ops), [MERGE[1]]
    at = _failed_limit(ops, scene)
    _built(ops, scene)  # an open link, without which no lack is read

    def lacks(_connection: Any, tasks: Any, *_args: Any, **_named: Any) -> Any:
        return lambda: dict.fromkeys(tasks, lack[0])

    monkeypatch.setattr(attention_pulls, "lacks_sent", lacks)
    _recheck(ops)
    assert "pulls_unfinished" not in _served(ops, scene)
    caplog.clear()
    _recheck(ops)
    assert _quiet(caplog)  # nothing changed, so the look is no correction
    lack[0] = "pull_review_missing"
    if way == "event":
        told.announce([_key(scene)])
        assert _step(ops, at, OPEN_PULL_GUARD) == {}
    else:
        _recheck(ops)
        assert not _quiet(caplog)
    after = _served(ops, scene)
    assert (after["reason"], after.get("pulls_unfinished")) == ("session_failed", True)
    caplog.clear()
    _recheck(ops)
    assert _quiet(caplog)


def _older_links(ops: Ops, scene: Scene, count: int) -> list[str]:
    """`count` more open links of the task, each older than the one before and than the one of `_built`; their tags."""
    tags = [f"m{place:041d}A" for place in range(count)]
    for place, tag in enumerate(tags, start=1):
        ops.desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, now() - make_interval(mins => %s))",
            ops.scene.wg,
            tag,
            scene.task,
            scene.session,
            place,
        )
    return tags


@pytest.mark.parametrize("state", ["failed", "idle"])
def test_the_record_of_a_task_with_many_links_stays_the_same_from_pass_to_pass(
    ops: Ops, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, state: str
) -> None:
    """The wakes are used up, and the task has more open links than a refresh reads. Red before for the failed task: the
    job's read of every link took from its record that an agent has the next step, and the next pass, which read only
    the newest links, put it there again, so the record changed every minute."""
    scene = _idle(ops)
    if state == "failed":
        at = _failed_limit(ops, scene)
    else:
        _shown(ops, scene, "draft")
        at = _used_up(ops, scene)
        assert _sweep(ops, at) == {"limit": 1}
    _built(ops, scene)
    oldest = _older_links(ops, scene, 6)[-1]
    monkeypatch.setattr(attention_pulls, "LINKS", 1)
    monkeypatch.setattr(attention_pulls, "PAGES", 2)
    lacks: dict[str, str] = {}
    monkeypatch.setattr(attention_pulls, "_code", lambda row, **_alone: lacks.get(row["tag"], MERGE[1]))

    def says() -> bool:
        found = _served(ops, scene)
        return found["reason"] == UNFINISHED[1] or found.get("pulls_unfinished") is True

    assert says()
    for lack in (MERGE[1], "pull_review_missing", MERGE[1]):
        lacks[oldest] = lack  # beyond the links a refresh reads
        _recheck(ops)
        assert says() is (lack != MERGE[1])
        caplog.clear()
        published.clear()
        before = _served(ops, scene), ops.desk.rows("SELECT count(*) FROM hub.audit")
        for _ in range(3):
            _recheck(ops)
            told.announce([_key(scene)])
            _step(ops, at, OPEN_PULL_GUARD)
            with ops.hub.pool.connection() as connection, connection.transaction():
                assert not attention_store.refresh(connection, scene.task, _now(ops), Effects())
            assert (_served(ops, scene), ops.desk.rows("SELECT count(*) FROM hub.audit")) == before
        assert [item for item in published.items() if item.frame == attention_store.FRAME] == []
        assert _quiet(caplog)


def test_the_minute_passes_log_what_they_had_to_catch(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    assert "openpulls.sweep caught what no event and no deadline brought (a defect of the event path): " in caplog.text
    assert f"repo={scene.repo} number={NUMBER}" in caplog.text
    assert _sweep(ops, at) == {"limit": 1}
    _state(ops, scene, "closed")
    _recheck(ops)
    assert _record(ops, scene) != UNFINISHED
    assert f"attention.recheck caught what no event brought (a defect of the event path): {scene.task}" in caplog.text


def test_the_first_round_of_a_process_catches_up_and_is_no_defect(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    """A restart between the event and its effect: notes and deadlines are gone, the first pass acts and sets the
    deadline again."""
    scene = _finished(ops)
    told.announce([_key(scene)])
    noted.NOTED = coordinator_noted.Noted()
    noted.DUE.clear()
    jobs._caught_up[0] = attention_jobs._caught_up[0] = False
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _recheck(ops)
    assert _quiet(caplog)
    assert (jobs._caught_up, attention_jobs._caught_up) == ([True], [True])
    assert _due(scene) == at + store.REPEAT_AFTER
    assert _step(ops, at) == {}


def test_two_events_at_once_are_one_order(ops: Ops) -> None:
    """Two notes join one pass, and two passes at once - this job's and the sweep's - give one order."""
    scene = _finished(ops)
    at = scene.ended + LATER
    _step(ops, at - timedelta(hours=1))
    told.announce([_key(scene)])
    noted.note_task(UUID(scene.task))
    start = threading.Barrier(2)

    def run(what: Any) -> dict[str, int]:
        start.wait(timeout=30)
        return cast(dict[str, int], what(ops, at))

    with ThreadPoolExecutor(2) as threads:
        both = list(threads.map(run, (_step, _sweep)))
    assert sum(each.get("notice", 0) for each in both) == 1, both
    assert [row[0] for row in _orders(ops, scene.repo)] == ["notice"]


def test_a_task_at_work_costs_one_read(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its pull request is neither judged nor decided, and the end of the turn notes it again."""
    scene = _finished(ops)
    nextstore.store_now(ops.hub.app.state.hub, {_pull_id(ops, scene): UUID(str(ops.desk.org))})
    _session(ops, scene.session, "working", scene.ended)
    monkeypatch.setattr(nextstore, "_page", _never)
    monkeypatch.setattr(store, "step", _never)
    told.announce([_key(scene)])
    assert _step(ops, scene.ended + LATER) == {}
    assert _due(scene) is None


def _at_work_behind_former_orders(ops: Ops) -> tuple[Scene, list[str]]:
    """A pull request whose task works, with five orders of former tasks, and the sessions of those."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    # as the hub stores it, with its workgroup and person: without the task the step says of no task that it works
    ops.desk.execute(
        "UPDATE hub.core_pull_shown SET task_id = t.id, wg_id = t.wg_id, person_id = t.owner_id"
        " FROM hub.task t WHERE t.id = %s",
        scene.task,
    )
    sessions = _former_orders(ops, scene, 5)
    _session(ops, scene.session, "working", scene.ended)
    noted.NOTED.take()  # the ends of the turns of the scene
    return scene, sessions


@pytest.mark.parametrize("event", [False, True], ids=["alone", "with an event"])
def test_the_orders_of_former_tasks_are_taken_back_without_a_pause_while_the_task_works(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, event: bool
) -> None:
    """Red before: the repetition was dropped because the task works, so each pass of the sweep took back one part, a
    minute apart. Its next step is still nobody's to work out."""
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene, _sessions = _at_work_behind_former_orders(ops)
    asked: list[Any] = []
    monkeypatch.setattr(nextstore, "store_now", lambda _context, pulls: asked.append(pulls))
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"busy": 1}
    assert _left_to_retire(ops) == 3
    for left, decided in ((1, "busy"), (0, "left")):
        if event:
            noted.note_task(UUID(scene.task))
        at += noted.AGAIN
        assert _step(ops, at) == {decided: 1}
        assert _left_to_retire(ops) == left
    assert _due(scene) is None
    assert _step(ops, at + noted.AGAIN) == {}
    assert asked == []


def test_an_event_before_its_time_keeps_the_repetition_for_a_task_at_work(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the event found the task at work and took the deadline away, so the rest waited for the sweep."""
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene, _sessions = _at_work_behind_former_orders(ops)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"busy": 1}
    told.announce([_key(scene)])
    assert _step(ops, at + 0.3 * noted.AGAIN) == {}
    assert _due(scene) == at + noted.AGAIN
    assert _step(ops, at + noted.AGAIN) == {"busy": 1}
    assert _left_to_retire(ops) == 1


def test_a_failed_read_keeps_the_repetition_for_a_task_at_work(
    ops: Ops, woken: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: only a note came back, which decides nothing for a task at work."""
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene, _sessions = _at_work_behind_former_orders(ops)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"busy": 1}
    at += noted.AGAIN
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_NOTED", "SELECT nothing")
        assert _step(ops, at) == {}
    assert woken[-1] == (noted.JOB, jobs.UNREAD_S)
    assert noted.NOTED.take() == ([], [])  # nothing is new of it
    at += timedelta(seconds=jobs.UNREAD_S)
    assert _step(ops, at) == {"busy": 1}
    assert _left_to_retire(ops) == 1


def test_a_new_event_comes_before_the_left_over_decisions_of_tasks_at_work(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: a full page of them left the new pull request no place, and with one they used up the refusals of the
    pass before it."""
    monkeypatch.setattr(jobs, "PASS_LIMIT", jobs.ROOM_PART)
    monkeypatch.setattr(nextstore, "store_now", lambda *_args: None)
    at_work = [(UUID(int=number), 1) for number in range(1, jobs.PASS_LIMIT + 1)]
    new, at = (UUID(int=99), 1), _now(ops)
    tried: list[Any] = []

    def read(_connection: Any, keys: list[Any], _tasks: Any) -> list[Any]:
        return [jobs._Found(key, key[0], UUID(int=100), True, key != new, None, True, []) for key in sorted(keys)]

    def decided(_context: Any, repo_id: UUID, number: int, *_args: Any) -> str:
        tried.append((repo_id, number))
        if (repo_id, number) != new:
            raise psycopg.errors.LockNotAvailable
        return store.NOTICE

    monkeypatch.setattr(jobs, "_read", read)
    monkeypatch.setattr(jobs, "_decide", decided)
    for key in at_work:
        noted.DUE.put(key, at, at, noted.RETRY)
    at += noted.AGAIN
    assert _step(ops, at) == {}
    assert set(jobs.NOTED_LEFT.left()) == set(at_work)
    tried.clear()
    noted.note_pulls([new])
    assert _step(ops, at + noted.AGAIN) == {store.NOTICE: 1}
    assert tried[0] == new
    assert set(jobs.NOTED_LEFT.left()) == set(at_work)


@pytest.mark.parametrize("contention", ["one holder", "a queue"])
def test_the_repetition_for_a_task_at_work_waits_briefly_however_often_it_is_refused(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, contention: str
) -> None:
    """ADR-4716 section 7: it is tried again between short waits until the lock is free, and then takes back each order
    once. Red before: from its fifth try one statement waited 640 ms and longer for the audit lock."""
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene, sessions = _at_work_behind_former_orders(ops)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"busy": 1}
    waits: list[int] = []

    def bounded(connection: Any, wait_ms: int) -> None:
        waits.append(wait_ms)
        bound(connection, wait_ms)

    monkeypatch.setattr(jobs, "bound", bounded)
    with held(ops.hub.pool) if contention == "one holder" else queued(ops.hub.config.database):
        for _ in range(7):
            at += noted.AGAIN
            brief(partial(_step, ops, at))
    assert max(waits) <= HOLDING_MS
    if contention == "one holder":
        assert waits == [80, 80, 160, 320, 320, 320, 320]
        assert list(jobs.NOTED_LEFT.left()) == [_key(scene)]
        assert _left_to_retire(ops) == 3
    for _ in range(3):
        at += noted.AGAIN
        _step(ops, at)
    assert _left_to_retire(ops) == 0
    assert jobs.NOTED_LEFT.left() == {}
    assert _audited(ops) == [("retired", session, True, True) for session in sessions]


def _never(*_args: Any, **_named: Any) -> Any:
    raise AssertionError("nothing more is read")


def _pull_id(ops: Ops, scene: Scene) -> UUID:
    [(found,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", scene.repo)
    return UUID(str(found))


def test_the_end_of_a_turn_and_of_an_operation_note_the_task(ops: Ops) -> None:
    task = UUID(int=7)
    named: dict[str, UUID | int | str] = {
        "operation_id": UUID(int=8),
        "session_id": UUID(int=9),
        "org_id": UUID(int=10),
        "state": "succeeded",
    }
    assert signals.emit(FINISHED_SIGNAL, task_id=str(task), **named) == 0
    assert noted.NOTED.take() == ([], [task])
    assert signals.emit(RESTED_SIGNAL, task_id=task) == 0
    assert noted.NOTED.take() == ([], [task])
    scene = _finished(ops)
    noted.note_task(UUID(scene.task))  # its open pull request is found by its links
    assert _step(ops, scene.ended + LATER) == {"notice": 1}


@pytest.mark.parametrize("coordinated", [False, True])
def test_the_facts_and_the_next_step_note_the_pull_request(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, coordinated: bool
) -> None:
    """The facts of every pull request, whatever the mode of its task (red before for one without the mode)."""
    scene = _finished(ops)
    pull = SimpleNamespace(coordinated=coordinated, changed=True, repo_id=UUID(scene.repo), number=NUMBER)
    monkeypatch.setattr(coordinator_noted, "NOTED", coordinator_noted.Noted())
    noted.NOTED.take()  # the end of the turn of the scene
    hubfacts._step(cast(Any, SimpleNamespace(pull=pull)), repaired=False)
    assert noted.NOTED.take() == ([_key(scene)], [])
    assert nextstore.run_job(ops.hub.app.state.hub) == 1
    assert noted.NOTED.take() == ([_key(scene)], [])
    assert nextstore.run_job(ops.hub.app.state.hub) == 0
    assert noted.NOTED.take() == ([], [])


def test_the_decision_waits_for_the_facts_of_the_change(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    """The facts of a change are built within seconds, and until then the hub may take the next step itself: neither
    the event nor the sweep wakes a session meanwhile. It waits no longer than `GUARD_AFTER`, whatever changes."""
    scene = _idle(ops)
    _built(ops, scene)
    at = _after(ops, scene)
    _changed(ops, scene, at)
    assert _step(ops, at) == {}
    assert noted.DUE.parked(_key(scene))
    assert _due(scene) == at + store.GUARD_AFTER
    assert _sweep(ops, at + MINUTE) == {}
    _changed(ops, scene, at + 9 * MINUTE)
    assert _step(ops, at + 9 * MINUTE) == {}
    assert _due(scene) == at + store.GUARD_AFTER  # the second change moved nothing
    assert _step(ops, at + store.GUARD_AFTER) == {"notice": 1}
    assert not noted.DUE.parked(_key(scene))
    assert _quiet(caplog)


def test_a_restart_keeps_the_wait_for_the_facts(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    """Red before: the wait lived in memory alone, so the first pass of a new process, or of a second hub, woke a
    session for a step the hub was about to take."""
    scene = _idle(ops)
    _built(ops, scene)
    at = _after(ops, scene)
    _changed(ops, scene, at)
    assert _step(ops, at) == {}
    noted.DUE.clear()
    assert _sweep(ops, at + MINUTE) == {}
    assert noted.DUE.parked(_key(scene))
    assert _due(scene) == at + store.GUARD_AFTER
    assert _step(ops, at + store.GUARD_AFTER) == {"notice": 1}
    assert _quiet(caplog)


def test_a_sweep_that_cannot_read_the_facts_decides_all_the_same(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scene = _finished(ops)
    monkeypatch.setattr(jobs, "_NOTED", "SELECT nothing")
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}
    assert "openpulls.sweep reading which facts are still to come failed" in caplog.text


def test_a_sweep_takes_no_more_than_its_limit_with_those_left_over(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: a full page of new pull requests came beside those a lock had left over, so a pass took twice its
    limit."""
    keys = [(UUID(int=7), number) for number in range(1, 5)]
    free, asked = [False], cast(list[int], [])

    def candidates(_connection: Any, limit: int, after: tuple[UUID, int]) -> list[tuple[UUID, int]]:
        return [key for key in keys if key > after][:limit]

    def decided(_context: Any, _repo: UUID, number: int, *_args: Any, **_named: Any) -> str:
        asked.append(number)
        if not free[0]:
            raise psycopg.errors.LockNotAvailable
        return "told"

    def passed() -> list[int]:
        asked.clear()
        _sweep(ops, _now(ops))
        return list(asked)

    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 2)
    monkeypatch.setattr(store, "candidates", candidates)
    monkeypatch.setattr(jobs, "_decide", decided)
    assert passed() == [1, 2]
    assert passed() == [1, 2]
    assert jobs._after[0] == keys[1]  # nothing new was read, so the place stays
    free[0] = True
    assert passed() == [1, 2]
    assert passed() == [3, 4]
    assert passed() == []
    assert jobs._after[0] == store.FIRST
    assert passed() == [1, 2]


def test_the_first_round_takes_one_page_a_pass_and_ends_with_the_last_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound ADR-1517 section 12 names: with two and a half pages the third pass decides the last pull request, and
    only then an order of the sweep counts as one the events missed."""
    keys = [(UUID(int=7), number) for number in range(1, 6)]
    asked: list[int] = []

    def candidates(_connection: Any, limit: int, after: tuple[UUID, int]) -> list[tuple[UUID, int]]:
        return [key for key in keys if key > after][:limit]

    def decided(_context: Any, _repo: UUID, number: int, *_args: Any, **_named: Any) -> str:
        asked.append(number)
        return "told"

    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 2)
    monkeypatch.setattr(store, "candidates", candidates)
    monkeypatch.setattr(jobs, "_decide", decided)
    jobs._caught_up[0] = False
    for page, ends in (([1, 2], False), ([3, 4], False), ([5], True)):
        asked.clear()
        _sweep(ops, _now(ops))
        assert (asked, jobs._caught_up) == (page, [ends])


@pytest.mark.parametrize("sweeps", [False, True], ids=["step", "sweep"])
def test_the_wake_for_a_deadline_counts_from_the_end_of_the_pass(
    ops: Ops, woken: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch, sweeps: bool
) -> None:
    """Red before: it counted from the beginning, so a pass that took a minute came a minute late."""
    scene = _finished(ops)
    at, plain = scene.ended + LATER, store.step
    clock = [at]

    def slow(*args: Any, **named: Any) -> Any:
        clock[0] = at + MINUTE
        return plain(*args, **named)

    monkeypatch.setattr(store, "step", slow)
    told.announce([_key(scene)])
    context = _context(ops, at)
    context.clock = lambda: clock[0]
    assert (jobs.sweep if sweeps else jobs.step_noted)(context) == {"notice": 1}
    assert _due(scene) == at + store.REPEAT_AFTER
    assert woken[-1] == (noted.JOB, (store.REPEAT_AFTER - MINUTE).total_seconds())


@pytest.mark.parametrize("why", ["busy", "refused", "unread"])
def test_the_wait_for_the_facts_never_begins_again(ops: Ops, monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    """Red before: what held the decision back at the end of the ten minutes forgot that they were over, so the next
    change parked the pull request for ten more."""
    scene = _idle(ops)
    _built(ops, scene)
    at = _after(ops, scene)
    _changed(ops, scene, at)
    assert _step(ops, at) == {}
    end = at + store.GUARD_AFTER

    def refused(*_args: Any, **_named: Any) -> Any:
        raise psycopg.errors.LockNotAvailable

    with monkeypatch.context() as patch:
        if why == "busy":
            patch.setattr(store, "prompt_lock", lambda *_args: False)
        elif why == "refused":
            patch.setattr(store, "step", refused)
        else:
            patch.setattr(jobs, "_NOTED", "SELECT nothing")
        assert _step(ops, end) == ({"busy": 1} if why == "busy" else {})
    _changed(ops, scene, end)
    assert noted.DUE.waited(_key(scene))
    assert _step(ops, end + noted.AGAIN) == {"notice": 1}
    assert not noted.DUE.waited(_key(scene))


def test_facts_the_hub_never_builds_are_not_waited_for(ops: Ops) -> None:
    """Red before: a pull request no open link names waited ten minutes after each change for facts that never come."""
    scene = _idle(ops)
    at = _after(ops, scene)
    _changed(ops, scene, at)
    assert _step(ops, at) == {"notice": 1}


def test_one_part_that_fails_costs_no_decision(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Red before: a status or a next step that failed ended the pass after it took the notes."""
    scene = _finished(ops)
    monkeypatch.setattr(attention_jobs, "follow", _never)
    monkeypatch.setattr(nextstore, "store_now", _never)
    told.announce([_key(scene)])
    assert _step(ops, scene.ended + LATER) == {"notice": 1}
    assert "openpulls.step status failed" in caplog.text
    assert "openpulls.step next step failed" in caplog.text


def test_a_status_that_fails_stops_no_other(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    assert _sweep(ops, at) == {"limit": 1}
    _state(ops, scene, "closed")
    tasks = [UUID(scene.task)]
    with monkeypatch.context() as patch:
        patch.setattr(attention_store, "refresh", _never)
        assert attention_jobs.follow(ops.hub.app.state.hub, tasks) == 1
    assert f"refresh of task {scene.task} failed" in caplog.text
    assert attention_jobs.FOLLOWED.left() == {}
    assert attention_jobs.follow(ops.hub.app.state.hub, tasks) == 1
    assert _record(ops, scene) != UNFINISHED


def test_a_status_whose_look_fails_stops_no_other(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Red before: one look that failed ended the whole part, so no status of the pass followed its event."""
    scenes = sorted((_idle(ops, name=f"{REPO}-{index}") for index in range(3)), key=lambda scene: UUID(scene.task))
    for scene in scenes:
        _shown(ops, scene, "draft")
    at = max(scene.ended for scene in scenes) + LATER
    for _ in range(2):
        assert _sweep(ops, at) == {"notice": len(scenes)}
        ops.desk.execute(
            "UPDATE hub.core_pull_order SET delivered_at = %s, delivered_by = %s WHERE delivered_at IS NULL",
            at,
            ops.device.id,
        )
        at += AGAIN
    assert _sweep(ops, at) == {"limit": len(scenes)}
    for scene in scenes:
        _state(ops, scene, "closed")
    broken, plain = UUID(scenes[0].task), attention_store.moved

    def moved(connection: Any, tasks: Any, *args: Any, **named: Any) -> list[UUID]:
        if broken in tasks:
            raise RuntimeError("invented failure")
        return plain(connection, tasks, *args, **named)

    monkeypatch.setattr(attention_store, "moved", moved)
    assert attention_jobs.follow(ops.hub.app.state.hub, [UUID(scene.task) for scene in scenes]) == 2
    assert _record(ops, scenes[0]) == UNFINISHED
    assert all(_record(ops, scene) != UNFINISHED for scene in scenes[1:])
    assert str(broken) in caplog.text


def test_a_pass_takes_one_page_and_the_next_the_rest(
    ops: Ops, woken: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "PASS_LIMIT", 1)
    scene = _finished(ops)
    noted.NOTED.take()  # the end of the turn of the scene
    other = UUID(int=5)
    told.announce([(other, 1), _key(scene)])
    for task in (UUID(int=6), UUID(int=7)):
        noted.note_task(task)
    woken.clear()
    assert _step(ops, scene.ended + LATER) == {}
    assert woken == [(noted.JOB, coordinator_noted.SETTLE_S)]
    assert _step(ops, scene.ended + LATER) == {"notice": 1}
    assert noted.NOTED.take() == ([], [])


def test_a_decision_a_lock_held_back_is_repeated_alone(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither the hub's decision nor the next step is worked out again each second; a new event brings them."""
    scene = _finished(ops)
    at, asked = scene.ended + LATER, cast(list[str], [])

    def judged(_context: Any, found: list[Any], _now: datetime) -> list[Any]:
        asked.extend("judged" for _ in found)
        return []

    told.announce([_key(scene)])
    with monkeypatch.context() as patch:
        patch.setattr(store, "prompt_lock", lambda *_args: False)
        assert _step(ops, at) == {"busy": 1}
        patch.setattr(jobs, "_judged", judged)
        patch.setattr(nextstore, "store_now", lambda *_args: asked.append("next step"))
        assert _step(ops, at + noted.AGAIN) == {"busy": 1}
        assert asked == []
        told.announce([_key(scene)])
        assert _step(ops, at + 2 * noted.AGAIN) == {"busy": 1}
        assert asked == ["judged", "next step"]
    assert _step(ops, at + 3 * noted.AGAIN) == {"notice": 1}


def test_the_sweep_leaves_what_the_job_set_meanwhile(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: it asked once at its start which pull requests wait for their facts, and its late write replaced a
    newer deadline."""
    scene = _finished(ops)
    at, newer = scene.ended + LATER, scene.ended + 2 * LATER
    plain_step, plain_candidates = store.step, store.candidates

    def parked(*args: Any) -> Any:
        found = plain_candidates(*args)
        noted.DUE.put(_key(scene), newer, at, noted.PARKED)
        return found

    def stepped(*args: Any, **named: Any) -> Any:
        found = plain_step(*args, **named)
        noted.DUE.put(_key(scene), newer, at)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(store, "candidates", parked)
        assert _sweep(ops, at) == {}
    noted.DUE.clear()
    monkeypatch.setattr(store, "step", stepped)
    assert _sweep(ops, at) == {"notice": 1}
    assert _due(scene) == newer


def test_a_task_another_writer_holds_is_tried_again_soon(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = _finished(ops)
    at = scene.ended + LATER
    monkeypatch.setattr(store, "prompt_lock", lambda *_args: False)
    told.announce([_key(scene)])
    assert _step(ops, at) == {"busy": 1}
    assert _due(scene) == at + noted.AGAIN


def test_a_held_audit_lock_leaves_the_order_and_the_status_over(ops: Ops) -> None:
    """ADR-4716 section 7: no thread waits for the lock; what it left over comes with the next pass."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    assert _sweep(ops, at) == {"limit": 1}
    _state(ops, scene, "closed")
    told.announce([_key(scene)])
    with held(ops.hub.pool):
        assert _step(ops, at) == {}
    assert _record(ops, scene) == UNFINISHED
    assert list(attention_jobs.FOLLOWED.left()) == [UUID(scene.task)]
    assert _step(ops, at) == {}  # nobody noted anything
    assert _record(ops, scene) != UNFINISHED
    assert attention_jobs.FOLLOWED.left() == {}


def test_an_order_under_a_held_audit_lock_comes_with_the_next_pass(ops: Ops) -> None:
    """The decision waits for the audit lock only for a moment, and the next pass takes it without a new note."""
    scene = _finished(ops)
    at = scene.ended + LATER
    told.announce([_key(scene)])
    with held(ops.hub.pool):
        assert brief(lambda: _step(ops, at)) == {}
        assert brief(lambda: _sweep(ops, at)) == {}
    assert _kinds(ops, scene) == []
    assert list(jobs.NOTED_LEFT.left()) == list(jobs.LEFT.left()) == [_key(scene)]
    assert _step(ops, at) == {"notice": 1}
    assert jobs.NOTED_LEFT.left() == {}
    assert _sweep(ops, at) == {"told": 1}


def test_the_events_give_every_order_once_while_writers_queue_for_the_audit_lock(ops: Ops) -> None:
    """ADR-4716 section 7, as for the sweep: the lock is never free, and each left-over decision waits longer."""
    scenes = [_idle(ops, name=f"{REPO}-{index}") for index in range(3)]
    at = max(_after(ops, scene) for scene in scenes)
    told.announce([_key(scene) for scene in scenes])
    with queued(ops.hub.config.database):
        passes_until(lambda: all(_kinds(ops, scene) for scene in scenes), lambda: _step(ops, at))
    assert _sweep(ops, at) == {"told": len(scenes)}
    assert [len(_kinds(ops, scene)) for scene in scenes] == [1] * len(scenes)


def test_a_decision_another_lock_refused_comes_first_in_the_next_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = _finished(ops)
    at = scene.ended + LATER
    told.announce([_key(scene)])

    def refused(*_args: Any, **_named: Any) -> Any:
        raise psycopg.errors.LockNotAvailable

    with monkeypatch.context() as patch:
        patch.setattr(store, "step", refused)
        assert _step(ops, at) == {}
    assert list(jobs.NOTED_LEFT.left()) == [_key(scene)]
    assert _step(ops, at) == {"notice": 1}
    assert jobs.NOTED_LEFT.left() == {}


def test_what_could_not_be_read_is_noted_again(
    ops: Ops, woken: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scene = _finished(ops)
    told.announce([_key(scene)])
    noted.note_task(UUID(scene.task))
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_NOTED", "SELECT nothing")
        assert _step(ops, scene.ended + LATER) == {}
    assert "openpulls.step reading what was noted failed" in caplog.text
    assert woken[-1] == (noted.JOB, jobs.UNREAD_S)
    assert _step(ops, scene.ended + LATER) == {"notice": 1}


def test_the_decision_a_status_reads_is_made_anew(
    ops: Ops, woken: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Of an open pull request with its facts alone, and only while the hub decides; one whose row another transaction
    holds is tried again soon, and one that fails costs neither the status nor the guard. The open pages are told of a
    decision that shows something else, since the job `evaluation.decide` finds no change any more."""
    scene = _finished(ops)
    at, made, pages = scene.ended + MINUTE, cast(list[tuple[UUID, int]], []), cast(list[set[UUID]], [])
    plain = decide.decide_switched

    def decided(connection: Any, repo_id: UUID, number: int, *rest: Any, **named: Any) -> str:
        made.append((repo_id, number))
        return plain(connection, repo_id, number, *rest, **named)

    monkeypatch.setattr(decide, "decide_switched", decided)
    monkeypatch.setattr(jobs, "frames", SimpleNamespace(send=pages.append))
    for off in ((), (), (E93_AGENT_DB_AUTHORITY,)):
        told.announce([_key(scene)])
        assert _step(ops, at, *off) == {"left": 1}
    assert made == [_key(scene)] * 2
    assert pages == [{UUID(str(ops.desk.org))}]  # the second one says the same

    def refused(*_args: Any, **_named: Any) -> str:
        raise psycopg.errors.LockNotAvailable

    monkeypatch.setattr(decide, "decide_switched", refused)
    told.announce([_key(scene)])
    assert _step(ops, at) == {"left": 1}
    assert (noted.JOB, noted.AGAIN.total_seconds()) in woken
    assert noted.NOTED.take() == ([_key(scene)], [])
    monkeypatch.setattr(decide, "decide_switched", _never)
    told.announce([_key(scene)])
    assert _step(ops, at) == {"left": 1}
    assert f"openpulls.step judging repo={scene.repo} number={NUMBER} failed" in caplog.text


def test_a_decision_that_fails_stops_no_other(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    scene = _finished(ops)
    monkeypatch.setattr(store, "step", _never)
    told.announce([_key(scene)])
    assert _step(ops, scene.ended + LATER) == {}
    assert _sweep(ops, scene.ended + LATER) == {}
    assert f"openpulls decision repo={scene.repo} number={NUMBER} failed" in caplog.text


@pytest.mark.parametrize("why", ["outdated", "runs", "told", "waiting", "base", "gave_up"])
def test_every_decision_that_ends_with_the_time_says_when(ops: Ops, why: str) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    if why == "outdated":
        ops.desk.execute("UPDATE hub.core_pull_shown SET changed_at = changed_at - interval '1 hour'")
        expected, kind = at + store.GUARD_AFTER, "left"
    elif why == "runs":
        _shown(ops, scene, "checks_running")
        expected, kind = at + store.REPEAT_AFTER, "left"
    elif why == "told":
        assert _sweep(ops, at) == {"notice": 1}
        expected, kind = at + store.GUARD_AFTER, "told"  # the notice was not handed out yet
        at += MINUTE
    elif why == "waiting":
        expected, kind = at + timedelta(hours=2), "left"
        ops.desk.execute("UPDATE hub.session SET github_wait_until = %s WHERE id = %s", expected, scene.session)
    elif why == "base":  # the hub took the base in a minute ago, and no new head came yet
        ops.desk.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", scene.repo)
        ops.desk.execute(
            "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip,"
            " merge_base, common, own, round, state, taken_at, held_until) SELECT %s, p.org_id, p.id, %s, 'a/b',"
            " p.number, p.base, p.head_sha, %s, %s, ARRAY['a.py'], NULL, 1, 'sent', %s, %s FROM hub.core_pull p"
            " WHERE p.repo_id = %s",
            uuid7(),
            uuid7(),
            "b" * 40,
            "c" * 40,
            at - MINUTE,
            at + 29 * MINUTE,
            scene.repo,
        )
        expected, kind = at - MINUTE + timedelta(seconds=basetake.CONFIRM_SECONDS), "left"
    else:
        _session(ops, scene.session, "stopped", scene.ended)
        assert _sweep(ops, at) == {"start": 1}
        [(started,)] = ops.desk.rows(
            "SELECT id::text FROM hub.session WHERE task_id = %s ORDER BY created_at DESC LIMIT 1", scene.task
        )
        _session(ops, started, "stopped", at)
        at += LATER
        expected, kind = at + noted.AGAIN, "gave_up"
    assert _sweep(ops, at) == {kind: 1}
    assert _due(scene) == expected


def test_a_deadline_wakes_once_and_the_earliest_counts(woken: list[tuple[str, float]]) -> None:
    now = datetime.fromisoformat("2027-01-01T00:00:00+00:00")
    one, other, due = (UUID(int=1), 1), (UUID(int=1), 2), noted.Deadlines()
    due.arm(now)
    assert woken == []  # nothing is due
    due.put(one, now + 10 * MINUTE, now)
    due.arm(now)
    due.arm(now)
    assert woken == [(noted.JOB, 600.0)]
    due.put(other, now, now)  # never at once: a decision that says so again does not turn without a pause
    due.arm(now)
    assert woken[1:] == [(noted.JOB, 1.0)]
    assert due.ripe(now, 9) == {}
    assert due.ripe(now + MINUTE, 9) == {other: None}
    due.arm(now + MINUTE)
    assert woken[2:] == [(noted.JOB, 540.0)]
    due.put(one, None, now)
    assert due.ripe(now + timedelta(days=1), 9) == {}


def test_the_deadlines_are_bounded_and_need_a_running_job(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.fromisoformat("2027-01-01T00:00:00+00:00")
    monkeypatch.setattr(noted, "NOTES_MAX", 2)
    monkeypatch.setattr(noted, "wake", lambda *_args, **_named: False)
    due = noted.Deadlines()
    for number in (1, 2, 3):
        due.put((UUID(int=1), number), now + MINUTE, now)
    due.arm(now)
    assert due._alarm is None  # no loop of the job took the wake, so the next one asks again
    assert [number for _repo, number in due.ripe(now + MINUTE, 1)] == [1]  # no more than a pass takes
    assert [number for _repo, number in due.ripe(now + MINUTE, 9)] == [2]


def test_no_event_notes_nothing(ops: Ops, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture) -> None:
    """`announce` without a key (a push to a base) only begins the build of the facts, which notes each pull request."""
    told.announce([])
    assert woken == []
    with caplog.at_level(logging.INFO, "agent_hub.openpulls"):
        assert _step(ops, _now(ops)) == {}
    assert caplog.text == ""
    assert attention_jobs.follow(ops.hub.app.state.hub, []) == 0
