"""A measuring run that stands still (`agent_hub.measuring.standstill`, ADR-2852): the hub notices it from its own rows,
keeps since when and why, tells one person once, and ends it when the run moves again or ends.

The scene of `test_place`: two devices with room that host measuring VMs, and the organization's task."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.ciplace import store as ciplace
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import jobs as measuring_jobs
from agent_hub.measuring import place, read, rules, standstill, store
from agent_hub.measuring import signals as measuring_signals
from agent_hub.notifications import rules as notification_rules
from agent_hub.notifications import signals as worker
from agent_hub.scheduler import load
from agent_hub.stream import bus
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measuring.support import Heard, heard, prompted
from tests.platform.hub.measuring.test_place import (
    OTHER,
    UNIT,
    bound,
    end,
    host,
    later,
    line,
    online,
    placed,
    run_of,
    scene,
    start,
    vm,
    vms,
    written,
)
from tests.platform.hub.measuring.test_sources import ask
from tests.platform.hub.orgs.support import Actor

__all__ = ["scene"]
SECOND = "invented-org/second"
MINUTE = timedelta(minutes=1)
TURN = timedelta(minutes=90)
"""As long as a test VM lives at most."""


class Stopped(BaseException):
    """The process ends here: nothing after it runs, and no handler of an error either."""


@pytest.fixture
def frames(migrated_db: HubDatabase) -> Iterator[Heard]:
    """What another hub process receives, and with it the browsers there."""
    with heard(migrated_db.writer_url) as listener:
        yield listener


@pytest.fixture
def prompt(scene: Moves) -> Iterator[None]:
    """The notification worker with the hub's context, as the running hub binds it."""
    with prompted(scene.context):
        yield


def there(scene: Moves) -> tuple[Actor, dict[str, Any]]:
    """The only placed VM, claimed by its device and there: it asked for its source."""
    device, job = host(scene)
    claim = uuid7()
    assert start(scene, device, job, claim) is not None
    assert ask(scene, device, job, claim)["state"] == "waiting"
    return device, job


def marked(scene: Moves, frames: Heard) -> int:
    """How many frames told the organization's browsers that a standstill began or ended."""
    sent = [item for item in frames.items() if item.frame == "pulls"]
    assert {str(item.audience.id) for item in sent} <= {scene.desk.org}
    assert all(item.data == {"org_id": scene.desk.org, "measuring": True} for item in sent)
    return len(sent)


def watch(scene: Moves) -> int:
    """One look of the job `measuring.night`."""
    return standstill.watch(scene.context)


def standing(scene: Moves) -> dict[UUID, tuple[datetime, datetime, str]]:
    """What the hub keeps of the runs that stand still."""
    kept = "SELECT id, stands_since, stands_at, stands_why FROM hub.measuring_run WHERE stands_at IS NOT NULL"
    kept += " AND ended_at IS NULL"
    return {row[0]: (row[1], row[2], row[3]) for row in scene.desk.rows(kept)}


def audited(scene: Moves) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in scene.desk.rows(
            "SELECT actor_kind, action, target_id, detail FROM hub.audit"
            " WHERE action IN ('measuring_run.standstill', 'measuring_run.standstill_over') ORDER BY seq"
        )
    ]


def notices(scene: Moves, kind: str = "measuring.standstill") -> list[tuple[Any, ...]]:
    kept = "SELECT recipient_id, org_id::text, wg_id::text, task_id, ref FROM hub.notification"
    return [tuple(row) for row in scene.desk.rows(kept + " WHERE kind = %s ORDER BY ref", kind)]


OVER = "measuring.standstill_over"


def task_of(scene: Moves) -> tuple[UUID, UUID]:
    """The task of the organization's runs and its owner."""
    kept = "SELECT t.id, t.owner_id FROM hub.task t JOIN hub.measuring_setting m ON m.task_id = t.id"
    [found] = scene.desk.rows(kept)
    return found[0], found[1]


def shown(scene: Moves, name: str = "stands") -> list[dict[str, Any] | None]:
    """What the page and the tool read of each run, the newest first."""
    with transaction(scene.context.pool) as connection:
        found, _next = read.runs(connection, UUID(scene.desk.org), None)
    return [run[name] for run in found]


def test_a_process_that_stops_right_after_the_commit_has_told_everyone(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of the begin and of the end: what is written is told, once, and no later look has anything to send."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    change, changed = standstill._change, list[bool]()

    def keeps(*given: Any) -> bool:
        changed.append(change(*given))
        return changed[-1]

    @contextmanager
    def stops(pool: Any) -> Iterator[store.Connection]:
        with transaction(pool) as connection:
            yield connection
        if changed:
            raise Stopped

    monkeypatch.setattr(standstill, "_change", keeps)
    monkeypatch.setattr(standstill, "transaction", stops)
    with pytest.raises(Stopped):
        watch(scene)
    assert list(standing(scene)) == [run]
    assert marked(scene, frames) == 1
    [(written_id,)] = scene.desk.rows("SELECT id::text FROM hub.notification WHERE kind = 'measuring.standstill'")
    sent = [item.data for item in frames.items() if item.frame == "notification"]
    assert [(data["notification_id"], data["unread"]) for data in sent] == [(written_id, 1)]
    changed.clear()
    assert watch(scene) == 0
    assert placed(scene) == 1
    there(scene)
    with pytest.raises(Stopped):
        standstill.moved(scene.context, run=run)
    assert standing(scene) == {}
    changed.clear()
    later(scene, standstill.SETTLES)
    assert watch(scene) == 0
    assert marked(scene, frames) == 2
    assert (len(notices(scene)), len(audited(scene))) == (1, 2)
    assert notices(scene, OVER) == notices(scene)
    kinds = [item.data["kind"] for item in frames.items() if item.frame == "notification"]
    assert kinds == ["measuring.standstill", OVER]


def _moves(scene: Moves, run: UUID) -> None:
    """A VM of the run is there, and the look after that event finds it."""
    assert placed(scene) == 1
    there(scene)
    standstill.moved(scene.context, run=run)


def _stops(scene: Moves, run: UUID) -> None:
    person, org = UUID(str(scene.desk.scene.writer.id)), UUID(scene.desk.org)
    written(scene, lambda connection: store.stop(connection, run, person, scene.now(), org_id=org))


def _overtaken(scene: Moves, run: UUID) -> None:
    """The night takes over from a renewal, whose run has neither a night nor a person."""
    [(repo,)] = scene.desk.rows("SELECT repo_id FROM hub.measuring_run WHERE id = %s", run)
    scene.desk.execute("UPDATE hub.measuring_run SET night = NULL, started_by = NULL WHERE id = %s", run)
    written(scene, lambda connection: store.overtaken(connection, repo, run, scene.now()))


@pytest.mark.parametrize("ends", [_moves, _stops, _overtaken])
def test_whoever_was_told_hears_once_that_the_standstill_is_over(
    scene: Moves, frames: Heard, ends: Callable[[Moves, UUID], None]
) -> None:
    """Not the person the task has by then, and not again with the next looks."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    told = notices(scene)
    task, owner = task_of(scene)
    assert ([ref for *_rest, ref in told], notices(scene, OVER)) == ([str(run)], [])
    reader = UUID(str(scene.desk.scene.reader.id))
    scene.desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", reader, task)
    ends(scene, run)
    assert standing(scene) == {}
    assert notices(scene, OVER) == told
    sent = [item for item in frames.items() if item.frame == "notification" and item.data["kind"] == OVER]
    assert [(item.audience.id, item.data["detail"], item.data["unread"]) for item in sent] == [
        (owner, {"run": str(run)}, 2)
    ]
    standstill.moved(scene.context, run=run)
    later(scene, standstill.SETTLES)
    assert watch(scene) == 0
    assert len(notices(scene, OVER)) == 1


def test_the_end_of_a_second_standstill_is_told_to_the_one_told_of_it(scene: Moves) -> None:
    """Each of the two persons hears once of the end, although both notices name the same run."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    task, owner = task_of(scene)
    _moves(scene, run)
    assert [row[0] for row in notices(scene, OVER)] == [owner]
    reader = UUID(str(scene.desk.scene.reader.id))
    scene.desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", reader, task)
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    _stops(scene, run)
    assert sorted(row[0] for row in notices(scene, OVER)) == sorted([owner, reader])


def test_who_was_not_told_or_reads_the_workgroup_no_more_does_not_hear_of_the_end(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    task, _owner = task_of(scene)
    reader = UUID(str(scene.desk.scene.reader.id))
    scene.desk.execute("UPDATE hub.task SET assignee_id = gen_random_uuid() WHERE id = %s", task)
    assert watch(scene) == 1
    _moves(scene, run)
    assert (notices(scene), notices(scene, OVER)) == ([], [])
    scene.desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", reader, task)
    later(scene, rules.STANDS)
    assert watch(scene) == 1
    assert len(notices(scene)) == 1
    scene.desk.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s", reader)
    _stops(scene, run)
    assert notices(scene, OVER) == []


def test_an_end_that_cannot_be_told_is_not_written(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next look writes and tells both, with one notice."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1

    def unsent(*_given: Any) -> None:
        raise RuntimeError("no frame")

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "tell_rows", unsent)
        _moves(scene, run)
    assert (list(standing(scene)), notices(scene, OVER), len(audited(scene))) == ([run], [], 1)
    later(scene, standstill.SETTLES)
    assert watch(scene) == 1
    assert (standing(scene), len(notices(scene, OVER))) == ({}, 1)
    assert [item.frame for item in frames.items()].count("notification") == 2


def test_a_standstill_that_cannot_be_told_is_not_written(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next look writes and tells both, with one notice."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)

    def unsent(*_given: Any) -> None:
        raise RuntimeError("no frame")

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "tell_rows", unsent)
        assert watch(scene) == 0
    assert (standing(scene), notices(scene), audited(scene)) == ({}, [], [])
    assert watch(scene) == 1
    assert len(notices(scene)) == 1
    assert [item.frame for item in frames.items()].count("notification") == 1


@pytest.mark.parametrize("gone", [False, True])
def test_a_lasting_error_is_at_the_run_until_a_look_works(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    """Its kind and since when, for the page and the tool; it goes with the next write, or when nothing is to write."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    first = scene.now()

    def broken(*_given: Any) -> Any:
        raise psycopg.errors.CheckViolation("a text with a value")

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "standstill_rule", broken)
        for _look in range(3):
            assert watch(scene) == 0
            later(scene, MINUTE)
    assert shown(scene) == [None]
    assert shown(scene, "stands_failed") == [{"since": format_time(first), "reason": "check_violation"}]
    assert marked(scene, frames) == 1  # not once more for the same error
    online(scene)
    if gone:
        assert placed(scene) == 1
        there(scene)
    assert watch(scene) == int(not gone)
    assert shown(scene, "stands_failed") == [None]
    assert marked(scene, frames) == 2
    assert len(notices(scene)) == int(not gone)


def test_an_error_of_the_frames_themselves_is_at_the_run(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What sends the notice sends the page's frame too: without both the error is kept, and the next write tells it."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    first = scene.now()

    def broken(*_given: Any) -> None:
        raise psycopg.errors.ProgramLimitExceeded("no room in the queue")

    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", broken)
        patched.setattr(notification_rules, "tell_all", broken)
        for _look in range(2):
            assert watch(scene) == 0
            later(scene, MINUTE)
    assert shown(scene, "stands_failed") == [{"since": format_time(first), "reason": "program_limit_exceeded"}]
    assert (standing(scene), notices(scene), marked(scene, frames)) == ({}, [], 0)
    online(scene)
    assert watch(scene) == 1
    assert (list(standing(scene)), shown(scene, "stands_failed")) == ([run], [None])
    assert (len(notices(scene)), marked(scene, frames)) == (1, 1)


def _unwritten(*_given: Any) -> Any:
    raise psycopg.errors.CheckViolation("a text with a value")


def _stopped(*_given: Any) -> None:
    raise Stopped


@pytest.mark.parametrize("stops", [False, True])
def test_an_error_goes_only_together_with_its_frame(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch, stops: bool
) -> None:
    """Nothing is left to write, but the frame fails or the process stops at it: the next look does both again."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    with monkeypatch.context() as patched:
        patched.setattr(standstill, "standstill_rule", _unwritten)
        assert watch(scene) == 0
    failed = shown(scene, "stands_failed")
    assert (failed != [None], marked(scene, frames)) == (True, 1)
    assert placed(scene) == 1
    there(scene)
    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", _stopped if stops else _unwritten)
        if stops:
            with pytest.raises(Stopped):
                watch(scene)
        else:
            assert watch(scene) == 0
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == (failed, 1)
    for _look in range(2):
        assert watch(scene) == 0
        assert (shown(scene, "stands_failed"), marked(scene, frames)) == ([None], 2)


def test_a_process_that_stops_at_the_frame_of_an_error_keeps_none(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else the next look would find the same error there and never tell the page."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    with monkeypatch.context() as patched:
        patched.setattr(standstill, "_keep", lambda *_given: None)  # its frame comes before the one of the error
        patched.setattr(store, "tell", _stopped)
        with pytest.raises(Stopped):
            watch(scene)
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == ([None], 0)
    assert watch(scene) == 0
    assert shown(scene, "stands_failed") != [None]
    assert marked(scene, frames) == 1


@pytest.mark.parametrize("works", [False, True], ids=["its frame fails", "its frame works"])
def test_an_error_covers_no_newer_one_of_another_hub(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    """Another hub keeps and tells an error of its own between the failed write here and the code: before the code is
    kept with its frame, or, where that frame fails, before it is kept without one."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    keep = standstill._keep_code

    def beside(context: Any, run: Any, code: str | None, times: dict[str, Any], *, tells: bool) -> bool:
        if tells is works:
            monkeypatch.setattr(store, "tell", bus.tell)
            keep(context, run, "newer", times, tells=True)
        return keep(context, run, code, times, tells=tells)

    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    monkeypatch.setattr(standstill, "_keep_code", beside)
    monkeypatch.setattr(store, "tell", _unwritten)
    assert watch(scene) == 0
    assert shown(scene, "stands_failed") == [{"since": format_time(scene.now()), "reason": "newer"}]
    assert marked(scene, frames) == 1


def test_an_error_is_not_kept_once_the_run_moved(scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another hub kept an error and took it back with a movement, all of it between the look here and its code."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    keep = standstill._keep_code

    def beside(context: Any, run: Any, code: str | None, times: dict[str, Any], *, tells: bool) -> bool:
        if not tells:
            scene.desk.execute("UPDATE hub.measuring_job SET waits_since = %s", scene.now())
        return keep(context, run, code, times, tells=tells)

    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    monkeypatch.setattr(standstill, "_keep_code", beside)
    monkeypatch.setattr(store, "tell", _unwritten)
    assert watch(scene) == 0
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == ([None], 0)


def _unfit(*_given: Any) -> Any:
    raise psycopg.errors.NumericValueOutOfRange("another error")


def test_an_error_whose_frame_fails_replaces_the_one_before(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It fails since the first error, and the page hears once of the second."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    first = format_time(scene.now())
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    assert (watch(scene), marked(scene, frames)) == (0, 1)
    later(scene, MINUTE)
    monkeypatch.setattr(standstill, "standstill_rule", _unfit)
    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", _unfit)  # the frame of the begin comes before its rule
        assert watch(scene) == 0
    second = [{"since": first, "reason": "numeric_value_out_of_range"}]
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == (second, 1)
    for _look in range(2):
        assert watch(scene) == 0
        assert (shown(scene, "stands_failed"), marked(scene, frames)) == (second, 2)


def test_the_missing_frame_of_an_error_is_no_reason_to_repeat_the_one_of_another_hub(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kept here without its frame, then replaced and told by another hub, whose error this one meets as well."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", _unwritten)
        assert watch(scene) == 0
    scene.desk.execute("UPDATE hub.measuring_run SET stands_failed = 'numeric_value_out_of_range'")
    monkeypatch.setattr(standstill, "standstill_rule", _unfit)
    assert watch(scene) == 0
    assert (shown(scene, "stands_failed") != [None], marked(scene, frames)) == (True, 0)


def _another_look_keeps(scene: Moves, code: str, *, tells: bool) -> bool:
    """Another hub or thread reads the run as it is now and keeps an error of its own there."""
    times = standstill._times(scene.now())
    with transaction(scene.context.pool) as connection:
        [now] = [standstill.Run(*row) for row in connection.execute(standstill._UNDER_WAY, times).fetchall()]
    return standstill._keep_code(scene.context, now, code, times, tells=tells)


def _untold(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """A begin that always fails, whose error is at the run without its frame."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", _unwritten)
        assert watch(scene) == 0
    assert shown(scene, "stands_failed") != [None]


def _around_the_next_error(
    monkeypatch: pytest.MonkeyPatch,
    *,
    before: Callable[[], None] | None = None,
    after: Callable[[], None] | None = None,
) -> None:
    """Right before or right after the commit of the next write of an error something else happens, once."""
    keep, armed = standstill._keep_code, list[bool]()

    def armed_once(*given: Any, tells: bool) -> bool:
        monkeypatch.setattr(standstill, "_keep_code", keep)
        armed.append(tells)
        return keep(*given, tells=tells)

    @contextmanager
    def committed(pool: Any) -> Iterator[store.Connection]:
        mine = bool(armed)
        armed.clear()
        with transaction(pool) as connection:
            yield connection
            if mine and before is not None:
                before()
        if mine and after is not None:
            after()

    monkeypatch.setattr(standstill, "_keep_code", armed_once)
    monkeypatch.setattr(standstill, "transaction", committed)


def test_the_frame_of_one_error_hides_no_later_one_without_a_frame(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right after the commit that told the first, another thread keeps a second one whose frame fails."""
    _untold(scene, monkeypatch)
    kept = list[bool]()
    _around_the_next_error(
        monkeypatch,
        after=lambda: kept.append(_another_look_keeps(scene, "numeric_value_out_of_range", tells=False)),
    )
    assert (watch(scene), kept, marked(scene, frames)) == (0, [True], 1)
    monkeypatch.setattr(standstill, "standstill_rule", _unfit)
    for _look in range(2):
        assert (watch(scene), marked(scene, frames)) == (0, 2)


def test_two_looks_at_once_send_the_missing_frame_of_an_error_once(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right after the commit that sent it, the look after an event fails by the same error."""
    _untold(scene, monkeypatch)
    kept = list[bool]()
    _around_the_next_error(
        monkeypatch, after=lambda: kept.append(_another_look_keeps(scene, "check_violation", tells=True))
    )
    assert (watch(scene), kept, marked(scene, frames)) == (0, [True], 1)
    assert (watch(scene), marked(scene, frames)) == (0, 1)


def test_a_missing_frame_whose_commit_fails_is_still_missing(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    _untold(scene, monkeypatch)
    tried = list[int]()

    def breaks() -> None:
        tried.append(1)
        raise RuntimeError("no commit")

    _around_the_next_error(monkeypatch, before=breaks)
    assert (watch(scene), tried, marked(scene, frames)) == (0, [1], 0)
    for _look in range(2):
        assert (watch(scene), marked(scene, frames)) == (0, 1)


def test_a_frame_whose_commit_held_but_lost_its_answer_is_not_sent_again(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    _untold(scene, monkeypatch)
    tried = list[int]()

    def lost() -> None:
        tried.append(1)
        raise psycopg.OperationalError("the answer of the commit is lost")

    _around_the_next_error(monkeypatch, after=lost)
    for _look in range(3):
        assert (watch(scene), tried, marked(scene, frames)) == (0, [1], 1)


def test_two_commits_that_fail_at_once_take_no_missing_frame_away(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right after the rollback of the look that was to send it, another thread holds the run for an error of its own
    without a frame. It reads what is missing there, the first look ends, and only then the other commit fails too."""
    _untold(scene, monkeypatch)
    failed, keep, kept = shown(scene, "stands_failed"), standstill._keep_code, list[str]()
    written, goes = threading.Event(), threading.Event()

    def beside() -> None:
        try:
            _another_look_keeps(scene, "numeric_value_out_of_range", tells=False)
        except RuntimeError as error:
            kept.append(str(error))

    other = threading.Thread(target=beside)

    @contextmanager
    def fails_late(pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:

            def execute(query: Any, given: Any) -> Any:
                done = connection.execute(query, given)
                if query.startswith("UPDATE"):
                    written.set()
                    assert goes.wait(20)
                return done

            yield SimpleNamespace(execute=execute)
            raise RuntimeError("no second commit")

    @contextmanager
    def fails(pool: Any) -> Iterator[store.Connection]:
        try:
            with transaction(pool) as connection:
                yield connection
                raise RuntimeError("no commit")
        finally:
            monkeypatch.setattr(standstill, "transaction", fails_late)
            other.start()
            assert written.wait(20)
            monkeypatch.setattr(standstill, "transaction", transaction)

    def first(*given: Any, tells: bool) -> bool:
        monkeypatch.setattr(standstill, "_keep_code", keep)
        monkeypatch.setattr(standstill, "transaction", fails)
        return keep(*given, tells=tells)

    monkeypatch.setattr(standstill, "_keep_code", first)
    try:
        assert watch(scene) == 0
    finally:
        goes.set()
        other.join(20)
    assert (kept, shown(scene, "stands_failed"), marked(scene, frames)) == (["no second commit"], failed, 0)
    for _look in range(2):
        assert (watch(scene), marked(scene, frames)) == (0, 1)


def _after_the_answer(
    monkeypatch: pytest.MonkeyPatch, statement: str, then: Callable[[psycopg.Connection[Any]], None]
) -> None:
    """Right after the answer of the next `statement` while an error is kept, and before that look goes on, something
    else happens, once; it gets the connection of that look."""
    keep = standstill._keep_code

    @contextmanager
    def watched(pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:

            def execute(query: Any, given: Any = None) -> Any:
                done = connection.execute(query, given)
                if query.startswith(statement):
                    monkeypatch.setattr(standstill, "transaction", transaction)
                    then(connection)
                return done

            yield SimpleNamespace(execute=execute)

    def armed(*given: Any, tells: bool) -> bool:
        monkeypatch.setattr(standstill, "_keep_code", keep)
        monkeypatch.setattr(standstill, "transaction", watched)
        return keep(*given, tells=tells)

    monkeypatch.setattr(standstill, "_keep_code", armed)


def _ends(scene: Moves, connection: psycopg.Connection[Any]) -> None:
    """The backend of the connection is gone, and the lock of the run with it; its look does not know yet."""
    [(gone,)] = scene.desk.rows("SELECT pg_terminate_backend(%s, 10000)", connection.info.backend_pid)
    assert gone


@pytest.mark.parametrize(
    "statement", [standstill._SENT, "SELECT pg_notify"], ids=["after the status", "after its frame"]
)
def test_a_look_that_lost_its_connection_brings_no_settled_mark_back(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    """The commit that was to send the frame failed. The next look loses its connection before it replaces the mark it
    read, and meanwhile another one sends the frame and settles that mark."""
    _untold(scene, monkeypatch)

    def breaks() -> None:
        raise RuntimeError("no commit")

    _around_the_next_error(monkeypatch, before=breaks)
    with pytest.raises(RuntimeError, match="no commit"):
        _another_look_keeps(scene, "check_violation", tells=True)
    assert marked(scene, frames) == 0
    monkeypatch.setattr(standstill, "transaction", transaction)
    kept = list[bool]()

    def overtaken(connection: psycopg.Connection[Any]) -> None:
        _ends(scene, connection)
        kept.append(_another_look_keeps(scene, "check_violation", tells=True))

    _after_the_answer(monkeypatch, statement, overtaken)
    for _look in range(3):
        assert (watch(scene), kept, marked(scene, frames)) == (0, [True], 1)


def test_a_look_that_lost_its_connection_marks_no_error_another_one_told(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No frame is missing when it reads the marks, and none once the other look kept the same error and told it: that
    there was a mark in between still holds it back."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    assert (watch(scene), marked(scene, frames)) == (0, 1)
    code, kept = "numeric_value_out_of_range", list[bool]()

    def overtaken(connection: psycopg.Connection[Any]) -> None:
        _ends(scene, connection)
        kept.extend(_another_look_keeps(scene, code, tells=tells) for tells in (False, True))

    _after_the_answer(monkeypatch, "UPDATE", overtaken)
    with pytest.raises(standstill.Overtaken):
        _another_look_keeps(scene, code, tells=False)
    assert (kept, marked(scene, frames)) == ([True, True], 2)
    monkeypatch.setattr(standstill, "standstill_rule", _unfit)
    for _look in range(2):
        assert (watch(scene), marked(scene, frames)) == (0, 2)


def test_a_look_goes_on_while_the_one_before_settles_its_frame(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It holds the run and read the mark right after the commit that sent the frame; that the other look then takes
    the mark away is what it finds itself, so its own error is kept and told at once."""
    _untold(scene, monkeypatch)
    asked, goes, kept = threading.Event(), threading.Event(), list[bool]()

    def waits(_connection: psycopg.Connection[Any]) -> None:
        asked.set()
        assert goes.wait(20)

    def beside() -> None:
        kept.append(_another_look_keeps(scene, "numeric_value_out_of_range", tells=True))

    other = threading.Thread(target=beside)

    def begins() -> None:
        _after_the_answer(monkeypatch, standstill._SENT, waits)
        other.start()
        assert asked.wait(20)

    _around_the_next_error(monkeypatch, after=begins)
    try:
        assert watch(scene) == 0
    finally:
        goes.set()
        other.join(20)
    assert (kept, marked(scene, frames)) == ([True], 2)
    monkeypatch.setattr(standstill, "standstill_rule", _unfit)
    assert (watch(scene), marked(scene, frames)) == (0, 2)


@pytest.mark.parametrize("works", [False, True], ids=["its frame fails", "its frame works"])
def test_an_error_covers_no_newer_one_that_reads_like_the_one_before(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    """Between the look here and its code another hub replaces the error and puts it back, which keeps its time."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    assert (watch(scene), marked(scene, frames)) == (0, 1)
    failed, keep = shown(scene, "stands_failed"), standstill._keep_code

    def beside(*given: Any, tells: bool) -> bool:
        if tells is works:
            monkeypatch.setattr(store, "tell", bus.tell)
            monkeypatch.setattr(standstill, "_keep_code", keep)
            for code in ("newer", "check_violation"):
                assert _another_look_keeps(scene, code, tells=True)
        return keep(*given, tells=tells)

    monkeypatch.setattr(standstill, "_keep_code", beside)
    monkeypatch.setattr(store, "tell", _unfit)  # the frame of the begin comes before its rule, so this is the error
    assert watch(scene) == 0
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == (failed, 3)


def test_a_commit_that_fails_takes_no_missing_frame_away(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first error is at the run without its frame, and the commit that was to replace it fails: the first is still
    there, and the page hears of it, once."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    keep, silent = standstill._keep_code, list[bool]()

    def quiet(*given: Any, tells: bool) -> bool:
        silent[:] = [] if tells else [True]
        return keep(*given, tells=tells)

    @contextmanager
    def breaks(pool: Any) -> Iterator[store.Connection]:
        with transaction(pool) as connection:
            yield connection
            if silent:
                raise RuntimeError("no commit")

    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", _unwritten)
        assert watch(scene) == 0
        failed = shown(scene, "stands_failed")
        patched.setattr(store, "tell", _unfit)  # the frame of the begin comes before its rule
        patched.setattr(standstill, "_keep_code", quiet)
        patched.setattr(standstill, "transaction", breaks)
        assert watch(scene) == 0
        assert silent == [True]
    assert (failed != [None], shown(scene, "stands_failed"), marked(scene, frames)) == (True, failed, 0)
    for _look in range(2):
        assert watch(scene) == 0
        assert (shown(scene, "stands_failed"), marked(scene, frames)) == (failed, 1)


def test_an_event_tries_a_held_run_again_to_take_its_error_back(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another transaction holds the run at the first try and ends before the second."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    with monkeypatch.context() as patched:
        patched.setattr(standstill, "standstill_rule", _unwritten)
        assert watch(scene) == 0
    assert shown(scene, "stands_failed") != [None]
    assert placed(scene) == 1
    there(scene)
    pauses = list[float]()
    with scene.context.pool.connection() as holder:
        holder.execute("BEGIN")
        holder.execute("SELECT 1 FROM hub.measuring_run FOR UPDATE")

        def release(seconds: float) -> None:
            pauses.append(seconds)
            holder.execute("COMMIT")

        monkeypatch.setattr(standstill, "time", SimpleNamespace(monotonic=time.monotonic, sleep=release))
        standstill.moved(scene.context, run=run)
    assert pauses == [place.PAUSE_SECONDS]
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == ([None], 2)


def test_a_movement_while_the_error_of_a_begin_is_kept_takes_it_back_at_once(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The VM is there before the error is committed, so the look after that event finds no error to take back."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    claim = uuid7()
    assert start(scene, device, job, claim) is not None
    keep, page, asked = standstill._keep_code, store.page_changed, list[str]()

    def told(*given: Any) -> None:
        monkeypatch.setattr(store, "page_changed", page)
        page(*given)
        asked.append(ask(scene, device, job, claim)["state"])
        standstill.moved(scene.context, run=run)

    def beside(*given: Any, tells: bool) -> bool:
        monkeypatch.setattr(standstill, "_keep_code", keep)
        monkeypatch.setattr(store, "page_changed", told)
        return keep(*given, tells=tells)

    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    monkeypatch.setattr(standstill, "_keep_code", beside)
    assert watch(scene) == 0
    assert asked == ["waiting"]
    assert (shown(scene, "stands_failed"), standing(scene), marked(scene, frames)) == ([None], {}, 2)


def test_an_event_takes_the_error_of_a_begin_back_at_once(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The begin was never written. An event that leaves the run standing neither begins it nor hides its error."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    with monkeypatch.context() as patched:
        patched.setattr(standstill, "standstill_rule", _unwritten)
        assert watch(scene) == 0
    failed = shown(scene, "stands_failed")
    standstill.moved(scene.context, run=run)
    assert (failed != [None], shown(scene, "stands_failed"), standing(scene)) == (True, failed, {})
    _moves(scene, run)
    assert (shown(scene, "stands_failed"), marked(scene, frames)) == ([None], 2)


def test_an_error_kept_without_its_frame_is_told_once_the_frames_work(
    scene: Moves, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error itself lasts, so no write that works tells the page."""
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "standstill_rule", _unwritten)
    with monkeypatch.context() as patched:
        patched.setattr(store, "tell", _unwritten)
        assert watch(scene) == 0
    failed = shown(scene, "stands_failed")
    assert (failed != [None], marked(scene, frames)) == (True, 0)
    for _look in range(3):
        later(scene, MINUTE)
        assert watch(scene) == 0
        assert (shown(scene, "stands_failed"), marked(scene, frames)) == (failed, 1)


def test_an_error_is_not_kept_once_another_hub_wrote_the_standstill(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the rollback here and the code another hub process begins the same standstill."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    rule, code = notification_rules.standstill_rule, standstill._code

    def broken(*_given: Any) -> Any:
        raise RuntimeError("no notice")

    def overtaken(error: Exception) -> str:
        monkeypatch.setattr(standstill, "standstill_rule", rule)
        assert watch(scene) == 1
        return code(error)

    monkeypatch.setattr(standstill, "standstill_rule", broken)
    monkeypatch.setattr(standstill, "_code", overtaken)
    assert watch(scene) == 0
    assert (list(standing(scene)), shown(scene, "stands_failed")) == ([run], [None])


def test_a_movement_while_the_begin_is_written_ends_it_at_once(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The VM is there before the begin is committed, so the look after that event finds no standstill to end."""
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    claim = uuid7()
    assert start(scene, device, job, claim) is not None
    audit, asked = standstill._audit, list[str]()

    def beside(*given: Any) -> None:
        if not asked:
            asked.append(ask(scene, device, job, claim)["state"])
            standstill.moved(scene.context, run=run)
        audit(*given)

    monkeypatch.setattr(standstill, "_audit", beside)
    assert watch(scene) == 1
    assert (asked, standing(scene)) == (["waiting"], {})
    assert [step[1] for step in audited(scene)] == ["measuring_run.standstill", "measuring_run.standstill_over"]
    assert (len(notices(scene)), len(notices(scene, OVER))) == (1, 1)


@pytest.mark.parametrize("losses", [0, 1])
def test_a_loss_found_after_a_long_outage_moves_the_other_run(scene: Moves, losses: int) -> None:
    """The VM started ten hours ago and is lost now, for its repetition or for good: now is when the turn came."""
    bound(scene, total_vms=1)
    run_of(scene, vm(2, UNIT))
    run_of(scene, vm(2, UNIT), name=SECOND)
    online(scene)
    assert placed(scene) == 1
    device, job = there(scene)
    scene.desk.execute("UPDATE hub.measuring_job SET losses = %s WHERE state = 'placed'", losses)
    later(scene, timedelta(hours=10))
    assert end(scene, device, job, "lost", reason="vm_lost")
    lost = scene.now()
    assert watch(scene) == 0
    later(scene, rules.STANDS - MINUTE)
    assert watch(scene) == 0
    later(scene, MINUTE)
    assert watch(scene) == 2
    assert {since for since, _at, _why in standing(scene).values()} == {lost}


@pytest.mark.parametrize("ends", [_stops, _overtaken])
@pytest.mark.parametrize("had_vm", [False, True])
def test_the_end_of_a_run_moves_another_one_only_by_a_vm_that_was_there(
    scene: Moves, had_vm: bool, ends: Callable[[Moves, UUID], None]
) -> None:
    """Between the claim and the VM nothing ran, so the run that waits goes on standing still, with its one notice."""
    bound(scene, total_vms=1)
    runs = {run_of(scene, vm(2, UNIT)), run_of(scene, vm(2, UNIT), name=SECOND)}
    online(scene)
    assert placed(scene) == 1
    if had_vm:
        there(scene)
    else:
        device, job = host(scene)
        assert start(scene, device, job) is not None
    _back(scene)
    assert watch(scene) == 2
    [(stopped,)] = scene.desk.rows("SELECT run_id FROM hub.measuring_job WHERE state = 'placed'")
    [other] = runs - {stopped}
    begun = standing(scene)[other]
    later(scene, MINUTE)
    ends(scene, stopped)
    standstill.moved(scene.context, run=stopped)
    assert standing(scene) == ({} if had_vm else {other: begun})
    later(scene, standstill.SETTLES)
    assert watch(scene) == 0
    assert sorted(ref for *_rest, ref in notices(scene)) == sorted(map(str, runs))


def test_only_a_lost_vm_says_at_the_start_that_the_run_moved(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    run_of(scene, vm(4, UNIT))
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    other = scene.room if device is scene.short else scene.short
    sent: list[str] = []

    def emit(name: str, **ids: Any) -> int:
        if name == rules.MOVED:
            sent.append(str(ids["job_id"]))
        return 0

    monkeypatch.setattr(signals, "emit", emit)
    assert start(scene, other, job) is None  # it is not placed there
    assert start(scene, device, {**job, "placement": job["placement"] + 1}) is None
    claim = uuid7()
    assert start(scene, device, job, claim) is not None
    assert start(scene, device, job, claim) is not None  # sent again
    assert sent == []
    assert start(scene, device, job) is None  # the runner restarted
    assert sent == [job["job_id"]]
    assert start(scene, device, job, claim) is None  # a placement of before
    assert sent == [job["job_id"]]
    assert placed(scene) == 1
    device, again = host(scene)
    assert start(scene, device, again) is not None
    assert end(scene, device, again, rows=[line(UNIT)])
    sent.clear()
    assert start(scene, device, again) is None  # the job has ended
    assert sent == []


@pytest.mark.parametrize(("total", "reason"), [(4, "not_placed"), (2, "vm_silent")])
def test_the_vm_of_another_run_is_the_reason_only_where_it_takes_the_turn(
    scene: Moves, total: int, reason: str
) -> None:
    """One VM is the whole guaranteed share of two VMs in all, and half of it of four."""
    bound(scene, total_vms=total)
    first = run_of(scene, vm(2, UNIT))
    online(scene)
    assert placed(scene) == 1
    there(scene)
    waits = run_of(scene, vm(2, UNIT), name=SECOND)
    _back(scene)
    assert watch(scene) == 2
    assert {run: why for run, (_since, _at, why) in standing(scene).items()} == {first: "vm_silent", waits: reason}


def test_a_run_waits_for_the_vms_of_another_one_that_are_on_every_device(scene: Moves) -> None:
    """The guaranteed share has room, but each device has a VM already, and none of these ever started."""
    bound(scene, total_vms=8)
    first = run_of(scene, vm(2, UNIT), vm(2, OTHER))
    given = "UPDATE hub.measuring_job SET state = 'placed', attempts = 1, placed_at = %s, device_id = %s WHERE id = %s"
    for device, job in zip((scene.short, scene.room), scene.desk.rows("SELECT id FROM hub.measuring_job"), strict=True):
        scene.desk.execute(given, scene.now(), device.id, job[0])
    waits = run_of(scene, vm(2, UNIT), name=SECOND)
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 2
    assert {run: why for run, (_since, _at, why) in standing(scene).items()} == {
        first: standstill.NOT_STARTED,
        waits: standstill.NOT_STARTED,
    }


def test_a_run_waits_where_the_devices_give_back_the_vm_of_another_one(scene: Moves) -> None:
    """Its own VM was never placed, yet the placement works: no device has the room it offers."""
    bound(scene, total_vms=1)
    runs = {run_of(scene, vm(2, UNIT)), run_of(scene, vm(2, UNIT), name=SECOND)}
    later(scene, rules.STANDS)
    online(scene)
    _given_back(scene)
    assert watch(scene) == 2
    assert {run: why for run, (_since, _at, why) in standing(scene).items()} == dict.fromkeys(
        runs, standstill.NOT_STARTED
    )


@pytest.mark.parametrize(("why", "own"), [("no_order", standstill.NO_ORDER), (None, standstill.NOT_STARTED)])
def test_that_another_repository_has_no_order_is_no_reason(scene: Moves, why: str | None, own: str) -> None:
    """Nor is a VM placed again whose refusal from before the column `refused_why` names nobody any more."""
    bound(scene, total_vms=1)
    first = run_of(scene, vm(2, UNIT))
    later(scene, MINUTE)
    waits = run_of(scene, vm(2, UNIT), name=SECOND)
    later(scene, rules.STANDS)
    online(scene)
    refused = "UPDATE hub.measuring_job SET refused_at = %s, refused_why = %s WHERE run_id = %s"
    scene.desk.execute(refused, scene.now(), why, first)
    assert watch(scene) == 2
    assert {run: reason for run, (_since, _at, reason) in standing(scene).items()} == {
        first: own,
        waits: standstill.NOT_PLACED,
    }


def test_the_job_looks_every_minute_and_long_before_the_last_limits() -> None:
    [job] = [job for job in measuring_jobs.JOBS if job.name == "measuring.night"]
    assert (job.interval_seconds, job.run) == (60.0, measuring_jobs.night)
    # longer than any VM may be waited for, so while one of the organization runs no run stands still
    assert rules.SILENT < rules.STANDS < rules.NO_ROOM < rules.MEASURED_WITHIN


@pytest.mark.parametrize("fails", [False, True])
def test_the_job_of_the_night_looks_also_after_a_failed_start(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    def starts(_context: Any) -> int:
        if fails:
            raise RuntimeError("no start")
        return 3

    monkeypatch.setattr(measuring_jobs, "start_waiting", starts)
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    if fails:
        with pytest.raises(RuntimeError, match="no start"):
            measuring_jobs.night(scene.context)
    else:
        assert measuring_jobs.night(scene.context) == 3
    assert list(standing(scene)) == [run]


def test_two_runs_whose_vms_all_wait_since_night_are_told_once(scene: Moves, frames: Heard) -> None:
    """The night to 2026-12-31: both runs measure since 02:00, every VM waits and none ever started."""
    begun = scene.now()
    runs = {run_of(scene, *vms(5, 2)), run_of(scene, *vms(3, 4), name=SECOND)}
    later(scene, rules.STANDS - MINUTE)
    online(scene)
    assert (watch(scene), standing(scene), shown(scene)) == (0, {}, [None, None])
    later(scene, MINUTE)
    online(scene)
    noticed = scene.now()
    assert watch(scene) == 2
    assert standing(scene) == dict.fromkeys(runs, (begun, noticed, standstill.NOT_PLACED))
    task, owner = task_of(scene)
    told = [(owner, scene.desk.org, scene.desk.wg, task, ref) for ref in sorted(map(str, runs))]
    assert notices(scene) == told
    assert marked(scene, frames) == 2
    sent = [item for item in frames.items() if item.frame == "notification"]
    assert [(item.audience.id, item.data["kind"]) for item in sent] == [(owner, "measuring.standstill")] * 2
    assert {item.data["detail"]["run"] for item in sent} == set(map(str, runs))
    assert [item.data["target"] for item in sent] == [{"kind": "measuring", "org": scene.desk.org}] * 2
    detail = {"reason": standstill.NOT_PLACED, "told": True}
    steps = audited(scene)
    assert {step[2] for step in steps} == set(map(str, runs))
    assert [(step[0], step[1], step[3]) for step in steps] == [("hub", "measuring_run.standstill", detail)] * 2
    # hours later nothing new is written, although no device is online any more
    later(scene, timedelta(hours=5))
    assert watch(scene) == 0
    assert standing(scene) == dict.fromkeys(runs, (begun, noticed, standstill.NOT_PLACED))
    assert (notices(scene), audited(scene)) == (told, steps)


def test_a_long_run_and_one_that_waits_for_its_turn_are_healthy(scene: Moves) -> None:
    """One VM of the organization runs at a time and nine repositories take turns: after 13.5 hours each had one VM, the
    last one none for 12 hours, and the first waits for its second turn all along."""
    bound(scene, total_vms=1)
    runs = {run_of(scene, *vms(2, 2), name=f"invented-org/turn-{number}") for number in range(9)}
    for _turn in range(9):
        online(scene)
        assert placed(scene) == 1
        device, job = there(scene)
        later(scene, TURN)
        assert watch(scene) == 0
        assert end(scene, device, job)
    assert watch(scene) == 0
    had = scene.desk.rows("SELECT run_id, sum(attempts)::integer FROM hub.measuring_job GROUP BY run_id")
    assert dict(had) == dict.fromkeys(runs, 1)
    assert (standing(scene), notices(scene), audited(scene)) == ({}, [], [])


def test_a_lost_vm_was_a_turn(scene: Moves) -> None:
    """The loss moved every run of the organization, from its own time and not from the start of the VM."""
    bound(scene, total_vms=1)
    run_of(scene, vm(2, UNIT))
    run_of(scene, vm(2, UNIT), name=SECOND)
    later(scene, rules.STANDS - MINUTE)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    later(scene, MINUTE)
    assert end(scene, device, job, "lost", reason="vm_lost")
    lost = scene.now()
    later(scene, rules.STANDS - MINUTE)
    assert watch(scene) == 0
    later(scene, MINUTE)
    assert watch(scene) == 2
    assert {since for since, _at, _why in standing(scene).values()} == {lost}


def test_a_claim_the_device_refuses_moves_nothing(scene: Moves) -> None:
    """A device claims a VM before it obtains it: two devices without room are one standstill and one notice."""
    begun = scene.now()
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    for _device in range(2):
        assert placed(scene) == 1
        device, job = host(scene)
        assert start(scene, device, job) is not None
        assert watch(scene) == 0
        assert end(scene, device, job, "refused", reason="no_capacity")
        assert watch(scene) == 0
    assert standing(scene)[run][0] == begun
    assert len(notices(scene)) == 1
    assert [step[1] for step in audited(scene)] == ["measuring_run.standstill"]


def test_a_claim_that_is_open_at_every_look_hides_no_standstill(scene: Moves) -> None:
    begun = scene.now()
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS - rules.NOT_STARTED)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert watch(scene) == 0
    later(scene, rules.NOT_STARTED)
    online(scene)
    assert watch(scene) == 1
    assert standing(scene) == {run: (begun, scene.now(), standstill.NOT_STARTED)}


def test_a_run_that_moves_again_stands_no_more_and_can_stand_again(scene: Moves) -> None:
    run = run_of(scene, *vms(2, 4))
    bound(scene, total_vms=1)
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    first = standing(scene)[run]
    assert placed(scene) == 1
    assert watch(scene) == 0  # a placement alone moves nothing: the device may never start it
    there(scene)
    moved = scene.now()
    later(scene, standstill.SETTLES)
    assert watch(scene) == 1
    assert (standing(scene), shown(scene)) == ({}, [None])
    assert watch(scene) == 0
    [(kept,)] = scene.desk.rows(
        "SELECT old_values->>'stands_why' FROM hub.row_history WHERE table_name = 'measuring_run'"
        " AND old_values->>'stands_at' IS NOT NULL"
    )
    assert kept == first[2]  # the standstill that is over
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    assert standing(scene)[run] == (moved, scene.now(), standstill.VM_SILENT)
    assert (len(notices(scene)), len(notices(scene, OVER))) == (2, 1)  # one per standstill, and one per end
    assert [step[1] for step in audited(scene)] == [
        "measuring_run.standstill",
        "measuring_run.standstill_over",
        "measuring_run.standstill",
    ]
    assert audited(scene)[1][3] == {}


def test_the_end_of_the_run_ends_its_standstill(scene: Moves) -> None:
    begun = scene.now()
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    [stands] = shown(scene)
    assert stands is not None
    assert datetime.fromisoformat(stands["since"]) == begun
    assert datetime.fromisoformat(stands["at"]) == scene.now()
    assert stands["reason"] == standstill.NOT_PLACED
    person = UUID(str(scene.desk.scene.writer.id))
    written(scene, lambda connection: store.stop(connection, run, person, scene.now(), org_id=UUID(scene.desk.org)))
    assert shown(scene) == [None]
    assert watch(scene) == 0  # a pass reads the runs under way alone
    assert [step[1] for step in audited(scene)] == ["measuring_run.standstill"]
    [(kept, ended)] = scene.desk.rows("SELECT stands_since, ended_at FROM hub.measuring_run WHERE id = %s", run)
    assert (kept, ended) == (begun, scene.now())  # the row says that it stood still until its end


def test_a_run_another_transaction_holds_is_left_to_the_next_pass(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    with scene.context.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.measuring_run FOR UPDATE")
        assert watch(scene) == 0
    assert watch(scene) == 1


def test_a_held_audit_chain_leaves_the_standstill_to_the_next_pass(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    with scene.context.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert watch(scene) == 0
    assert (standing(scene), notices(scene)) == ({}, [])
    assert watch(scene) == 1
    assert len(notices(scene)) == 1


def test_a_run_that_moved_since_it_was_read_is_not_told(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)

    def moved(*_given: Any) -> str:
        scene.desk.execute("UPDATE hub.measuring_job SET waits_since = %s", scene.now())
        return standstill.NOT_PLACED

    monkeypatch.setattr(standstill, "_reason", moved)
    assert watch(scene) == 0
    assert (standing(scene), notices(scene), audited(scene)) == ({}, [], [])


def test_a_pass_without_a_change_writes_nothing(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither beside a healthy run nor beside one whose standstill is written it opens a transaction to write."""
    run_of(scene, vm(4, UNIT))
    write = standstill._change

    def none(*_given: Any) -> Any:
        raise AssertionError("a write")

    monkeypatch.setattr(standstill, "_change", none)
    assert watch(scene) == 0
    later(scene, rules.STANDS)
    online(scene)
    monkeypatch.setattr(standstill, "_change", write)
    assert watch(scene) == 1
    monkeypatch.setattr(standstill, "_change", none)
    later(scene, MINUTE)
    assert watch(scene) == 0


def test_a_run_that_writes_its_pull_request_waits_for_no_turn(scene: Moves) -> None:
    """The VMs of other runs say nothing about it."""
    run = run_of(scene, vm(4, UNIT))
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert end(scene, device, job, rows=[line(UNIT)])
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert end(scene, device, job)
    ended = scene.now()
    assert placed(scene) == 0
    run_of(scene, vm(4, UNIT), name=SECOND)
    later(scene, rules.STANDS - MINUTE)
    online(scene)
    assert placed(scene) == 1
    there(scene)
    assert watch(scene) == 0
    later(scene, MINUTE)
    assert watch(scene) == 1
    assert standing(scene) == {run: (ended, scene.now(), "not_published")}


@pytest.mark.usefixtures("prompt")
def test_a_vm_that_is_there_ends_the_standstill_without_the_job(scene: Moves, frames: Heard) -> None:
    """And the standstill of every run of the organization, since each waits for the same bounds."""
    run_of(scene, vm(4, UNIT))
    run_of(scene, vm(4, UNIT), name=SECOND)
    bound(scene, total_vms=1)
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 2
    assert placed(scene) == 1
    device, job = host(scene)
    claim = uuid7()
    assert start(scene, device, job, claim) is not None
    worker.wait()
    assert (len(standing(scene)), marked(scene, frames)) == (2, 2)  # the device may still refuse the VM
    ask(scene, device, job, claim)
    worker.wait()
    assert (standing(scene), marked(scene, frames)) == ({}, 4)
    assert watch(scene) == 0
    ask(scene, device, job, claim)  # again, until the links are there
    worker.wait()
    assert marked(scene, frames) == 4


def _reports(outcome: str, **body: Any) -> Callable[[Moves, Actor, dict[str, Any]], object]:
    return lambda scene, device, job: end(scene, device, job, outcome, **body)


def _restarts(scene: Moves, device: Actor, job: dict[str, Any]) -> None:
    """The runner restarted and claims its placement anew: its VM is lost."""
    assert start(scene, device, job) is None


def _silent(scene: Moves, _device: Actor, _job: dict[str, Any]) -> None:
    """The device went offline: the job `measuring.place` finds the VM lost."""
    scene.desk.offline(scene.short)
    scene.desk.offline(scene.room)
    later(scene, rules.OFFLINE)
    place.place_waiting(scene.context)


@pytest.mark.usefixtures("prompt")
@pytest.mark.parametrize("event", [_reports("done"), _reports("lost", reason="vm_lost"), _restarts, _silent])
def test_the_end_and_the_loss_of_a_vm_end_the_standstill_without_the_job(
    scene: Moves, event: Callable[[Moves, Actor, dict[str, Any]], object]
) -> None:
    run_of(scene, vm(4, UNIT), vm(4, OTHER))
    bound(scene, total_vms=1)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    _back(scene)
    assert watch(scene) == 1
    event(scene, device, job)
    worker.wait()
    assert standing(scene) == {}
    assert [step[1] for step in audited(scene)][-1] == "measuring_run.standstill_over"


def _back(scene: Moves) -> None:
    """The run began `rules.STANDS` ago, but its open claim did not: no VM may stay silent that long."""
    ago = scene.now() - rules.STANDS
    scene.desk.execute("UPDATE hub.measuring_run SET created_at = %s", ago)
    scene.desk.execute("UPDATE hub.measuring_job SET waits_since = %s", ago)
    scene.desk.execute("UPDATE hub.measuring_source SET asked_at = %s", ago)


@pytest.mark.usefixtures("prompt")
def test_the_stop_of_a_run_that_stands_still_reaches_the_page(scene: Moves, frames: Heard) -> None:
    run = run_of(scene, vm(4, UNIT))
    _back(scene)
    assert watch(scene) == 1
    path = f"/v1/orgs/{scene.desk.org}/measuring-runs/{run}/stop"
    answer = scene.desk.scene.admin.browser.post(path, json={})
    assert answer.status_code == 200, answer.text
    worker.wait()
    assert marked(scene, frames) == 2


@pytest.mark.usefixtures("prompt")
@pytest.mark.parametrize("noticed", [True, False])
def test_a_run_whose_last_vms_were_given_up_begins_anew_with_its_pull_request(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, noticed: bool
) -> None:
    """Of its two VMs that enter the results the second never starts: the job `measuring.place` gives it up and moves
    the run on. What stood still before is over then, and nothing is said of the pull request before its own time."""
    monkeypatch.setattr(rules, "MAX_ROWS", 1)  # one entering VM per result
    bound(scene, total_vms=1)
    run = run_of(scene, vm(4, UNIT, OTHER))
    online(scene)
    for rows in ([line(UNIT), line(OTHER)], []):
        assert placed(scene) == 1
        device, job = host(scene)
        assert start(scene, device, job) is not None
        assert end(scene, device, job, rows=rows)
    later(scene, rules.STANDS)
    if noticed:
        online(scene)
        assert watch(scene) == 1
        assert standing(scene)[run][2] == standstill.NOT_PLACED
    later(scene, rules.NO_ROOM - rules.STANDS)
    given_up = scene.now()
    assert placed(scene) == 0  # it gives the VM up
    worker.wait()
    assert list(standing(scene)) == [run] * noticed
    assert placed(scene) == 0  # and moves the run on
    worker.wait()
    assert scene.desk.rows("SELECT state FROM hub.measuring_run WHERE id = %s", run) == [("publishing",)]
    assert standing(scene) == {}
    assert watch(scene) == 0
    later(scene, rules.STANDS)
    assert watch(scene) == 1
    assert standing(scene) == {run: (given_up, scene.now(), "not_published")}


def warned(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the measuring runs logged above the level of information."""
    kept = [item for item in caplog.records if item.name == standstill.LOG.name]
    return [item.getMessage() for item in kept if item.levelname != "INFO"]


def test_the_job_logs_each_end_the_event_path_missed(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """No worker is bound, as after a hub process that ended before its work ran."""
    caplog.set_level("INFO", logger=standstill.LOG.name)
    monkeypatch.setattr(measuring_jobs, "start_waiting", lambda _context: 0)
    runs = {run_of(scene, vm(4, UNIT)), run_of(scene, vm(4, UNIT), name=SECOND)}
    bound(scene, total_vms=1)
    later(scene, rules.STANDS)
    online(scene)
    measuring_jobs.night(scene.context)
    assert (set(standing(scene)), warned(caplog)) == (runs, [])  # a begin is no event, so the path missed none
    assert placed(scene) == 1
    there(scene)
    later(scene, standstill.SETTLES - timedelta(seconds=1))
    measuring_jobs.night(scene.context)
    assert (set(standing(scene)), warned(caplog)) == (runs, [])  # the worker may still be about to end them
    later(scene, timedelta(seconds=1))
    measuring_jobs.night(scene.context)
    assert standing(scene) == {}
    metric = "metric agent_measuring_standstill_missed_total"
    assert sorted(warned(caplog)) == sorted(
        f"{metric} run={run}: the event path did not end the standstill" for run in runs
    )
    measuring_jobs.night(scene.context)
    assert len(warned(caplog)) == 2


def test_an_error_of_one_run_holds_no_other(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither when the job writes the begins nor when an event ends them; the next look takes the run up again."""
    runs = {run_of(scene, vm(4, UNIT)), run_of(scene, vm(4, UNIT), name=SECOND)}
    bound(scene, total_vms=1)
    later(scene, rules.STANDS)
    online(scene)
    write, failed = standstill._change, list[UUID]()

    def first_fails(connection: store.Connection, run: standstill.Run, *given: Any) -> Any:
        if not failed:
            failed.append(run.id)
            raise RuntimeError("no write")
        return write(connection, run, *given)

    monkeypatch.setattr(standstill, "_change", first_fails)
    assert watch(scene) == 1
    assert set(standing(scene)) == runs - set(failed)
    assert warned(caplog) == [f"measuring: the standstill of run {failed[0]} failed"]
    assert watch(scene) == 1
    assert set(standing(scene)) == runs
    assert len(notices(scene)) == 2
    assert placed(scene) == 1
    there(scene)
    failed.clear()
    standstill.moved(scene.context, run=min(runs))
    assert list(standing(scene)) == failed
    standstill.moved(scene.context, run=min(runs))
    assert standing(scene) == {}


@pytest.mark.usefixtures("prompt")
def test_the_event_path_logs_no_defect(scene: Moves, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger=standstill.LOG.name)
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    assert placed(scene) == 1
    there(scene)
    worker.wait()
    assert standing(scene) == {}
    assert watch(scene) == 0
    assert warned(caplog) == []


def test_an_event_without_a_standstill_reads_once_and_writes_nothing(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, frames: Heard
) -> None:
    run = run_of(scene, vm(4, UNIT))

    def none(*_given: Any) -> Any:
        raise AssertionError("a judgement")

    monkeypatch.setattr(standstill, "_write", none)
    standstill.moved(scene.context, run=run)
    standstill.moved(scene.context, job=UUID(uuid7()))  # no job of the hub
    assert marked(scene, frames) == 0


@pytest.mark.usefixtures("prompt")
def test_a_judgement_that_fails_reaches_no_request(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    assert placed(scene) == 1

    def broken(*_given: Any, **_by: Any) -> None:
        raise RuntimeError("no judgement")

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "moved", broken)
        there(scene)  # both answers are 200
        worker.wait()
    assert len(standing(scene)) == 1
    later(scene, standstill.SETTLES)
    assert watch(scene) == 1  # the job is the safety net
    assert standing(scene) == {}


def test_a_judgement_waits_for_no_lock_and_leaves_a_held_chain_to_the_job(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    assert placed(scene) == 1
    there(scene)
    monkeypatch.setattr(place, "RETRY_SECONDS", 0.05)
    for held in ("SELECT 1 FROM hub.measuring_run FOR UPDATE", f"SELECT pg_advisory_xact_lock({AUDIT_LOCK})"):
        with scene.context.pool.connection() as holder, holder.transaction():
            holder.execute(held)
            standstill.moved(scene.context, run=run)
            assert list(standing(scene)) == [run]
    standstill.moved(scene.context, run=run)
    assert standing(scene) == {}


def test_the_signal_of_a_movement_has_its_subscriber() -> None:
    assert measuring_signals.on_moved in signals.subscribers()[rules.MOVED]


def _no_setting(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()")  # another organization's


def _no_session(scene: Moves) -> None:
    task, _owner = task_of(scene)
    scene.desk.execute("UPDATE hub.session SET task_id = gen_random_uuid() WHERE task_id = %s", task)


def _no_plan(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.measuring_run SET state = 'listing'")


def _offline(scene: Moves) -> None:
    scene.desk.offline(scene.short)
    scene.desk.offline(scene.room)


def _not_hosting(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.device SET features = '{}'")


def _checks(scene: Moves) -> None:
    """A check waits at the CI controller of each device."""
    scene.desk.execute("UPDATE hub.device SET features = features || %s::text[]", [ciplace.FEATURE])
    kept = "INSERT INTO hub.ci_wait (source_id, wg_id, cpus, asked_at) VALUES (%s, %s, 16, %s)"
    for device in (scene.short, scene.room):
        scene.desk.execute(kept, device.id, scene.desk.wg, scene.now())


def _checks_beyond_the_share(scene: Moves) -> None:
    """The guaranteed share is one VM here: it is placed, and its device never started it."""
    bound(scene, total_vms=2)
    assert placed(scene) == 1
    later(scene, rules.NOT_STARTED)
    online(scene)
    _checks(scene)


def _just_placed(scene: Moves) -> None:
    """Right before the look, so its device had no time to start it, and nothing was placed in all the time before."""
    assert placed(scene) == 1


def _given_back(scene: Moves) -> None:
    assert placed(scene) == 1
    device, job = host(scene)
    assert end(scene, device, job, "refused", reason="no_capacity")


def _no_order(scene: Moves) -> None:
    """The hub gives the VM back itself, and another device has it right before the look."""
    scene.desk.execute("UPDATE hub.core_repo SET full_name = NULL, alias = 'back', read_error = 'alias_unmapped'")
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is None
    assert placed(scene) == 1


def _no_order_before_the_column(scene: Moves) -> None:
    """Given back by the hub before the migration that keeps the code beside the time of the refusal."""
    scene.desk.execute("UPDATE hub.core_repo SET full_name = NULL, alias = 'back', read_error = 'alias_unmapped'")
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is None
    scene.desk.execute("UPDATE hub.measuring_job SET refused_why = NULL")


@pytest.mark.parametrize(
    ("cause", "reason", "told"),
    [
        (_no_setting, "no_task", False),
        (_no_session, "no_task", True),
        (_no_plan, "not_planned", True),
        (_offline, "no_device", True),
        (_not_hosting, "no_device", True),
        (_checks, "not_placed", True),  # they hold back no VM of the guaranteed share
        (_checks_beyond_the_share, "not_started", True),  # nor are they the reason where they hold back the others
        (_just_placed, "not_placed", True),
        (_given_back, "not_started", True),
        (_no_order, "no_order", True),
        (_no_order_before_the_column, "no_order", True),
    ],
)
def test_the_hub_says_why_as_far_as_it_knows(
    scene: Moves, cause: Callable[[Moves], None], reason: str, told: bool
) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    cause(scene)
    assert watch(scene) == 1
    assert standing(scene)[run][2] == reason
    assert audited(scene) == [("hub", "measuring_run.standstill", str(run), {"reason": reason, "told": told})]
    assert len(notices(scene)) == int(told)


def test_an_error_of_the_search_for_the_reason_takes_no_notice_away(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)

    def broken(connection: store.Connection, *_given: Any, **_by: Any) -> Any:
        return connection.execute("SELECT no_column FROM hub.device")

    monkeypatch.setattr(load, "candidates", broken)
    assert watch(scene) == 1
    assert standing(scene)[run][2] == standstill.UNKNOWN
    assert len(notices(scene)) == 1


def test_the_assignee_is_told_instead_of_the_owner(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    task, _owner = task_of(scene)
    reader = UUID(str(scene.desk.scene.reader.id))
    scene.desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", reader, task)
    assert watch(scene) == 1
    assert notices(scene) == [(reader, scene.desk.org, scene.desk.wg, task, str(run))]


def test_a_person_who_does_not_read_the_workgroup_is_not_told(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    task, _owner = task_of(scene)
    scene.desk.execute("UPDATE hub.task SET assignee_id = gen_random_uuid() WHERE id = %s", task)
    assert watch(scene) == 1
    assert notices(scene) == []
    assert [step[3]["told"] for step in audited(scene)] == [False]
    assert list(standing(scene)) == [run]  # the page still says it
