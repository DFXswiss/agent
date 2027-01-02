"""U-HUB-pulls-claims-left (ADR-3826, fifth amendment, migration `20270102101500_core_pull_claim_due`): a link of a
task, its close, its reopening and its creation never wait for the row of a pull request another transaction holds, the
job `pulls.claims` stores the responsible task right after it, and a decision never reads the value from before.

Red on the old state: each of the four waited for the holder (`test_no_route_waits_for_a_held_row`), the close, the
reopening and the creation while they held the global audit lock every other route waits for."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.pulls import claims, frames, responsible, tasks
from agent_hub.stream.bus import JOB_CHANNEL
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_claim_races import (
    Write,
    close_task,
    link_row,
    new_task,
    pull_row,
    race,
    stored,
)

REPO = "dfxswiss/left"
NEW = "cafe0101-0000-7000-8000-000000000001"
KEPT = "SELECT claimed, responsible_task::text FROM hub.core_pull WHERE repo_id = %s AND number = %s"
MARKS = "SELECT number FROM hub.core_pull_claim_due ORDER BY id"


class Scene:
    """A core repository with pull requests and tasks, and the job."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
        self.repo = self.seed.repo(REPO)

    def task(self, state: str = "working") -> str:
        return self.seed.task(self.desk.scene.wg, self.desk.scene.writer.id, state=state, session=None)

    def write(self, *writes: Write) -> None:
        with self.desk.hub.pool.connection() as connection, connection.transaction():
            for write in writes:
                write(connection)

    def link(self, number: int, task: str, role: str = "pushed") -> Write:
        return link_row(self.seed, self.repo, number, task, role)

    def hold(self, *numbers: int) -> Write:
        """The rows as a push holds them."""

        def lock(connection: Any) -> None:
            connection.execute(
                "SELECT id FROM hub.core_pull WHERE repo_id = %s AND number = ANY(%s) ORDER BY number FOR UPDATE",
                (self.repo, list(numbers)),
            )

        return lock

    def drain(self) -> int:
        """One pass of the job."""
        return claims.drain(SimpleNamespace(pool=self.desk.hub.pool))

    def kept(self, number: int) -> tuple[bool, str | None]:
        """The claim and the task the row of the pull request holds."""
        [row] = self.desk.fleet.rows(KEPT, self.repo, number)
        return bool(row[0]), row[1]

    def decided(self, number: int) -> str | None:
        """The responsible task as a decision reads it."""
        [(task,)] = self.desk.fleet.rows(
            f"SELECT {responsible.NOW}::text FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s",
            self.repo,
            number,
        )
        return None if task is None else str(task)

    def marks(self) -> list[int]:
        return [int(number) for (number,) in self.desk.fleet.rows(MARKS)]


@pytest.fixture
def scene(desk: Desk) -> Scene:
    return Scene(desk)


def reopen_task(task: str) -> Write:
    def write(connection: Any) -> None:
        connection.execute("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %s", (task,))

    return write


def linked(scene: Scene) -> tuple[Write, str | None, str | None]:
    scene.seed.pull(scene.repo, 1)
    task = scene.task()
    return scene.link(1, task), None, task


def closed(scene: Scene) -> tuple[Write, str | None, str | None]:
    scene.seed.pull(scene.repo, 1)
    task = scene.task()
    scene.write(scene.link(1, task))
    return close_task(task), task, None


def reopened(scene: Scene) -> tuple[Write, str | None, str | None]:
    scene.seed.pull(scene.repo, 1)
    task = scene.task("closed")
    scene.write(scene.link(1, task))
    return reopen_task(task), None, task


def created(scene: Scene) -> tuple[Write, str | None, str | None]:
    scene.seed.pull(scene.repo, 1, title=f"{NEW[:8]} - Invented change")
    return new_task(scene.desk, scene.seed, NEW), None, NEW


def hold_claims(scene: Scene) -> Write:
    """The claim lock of the repository, as a read and a step of the job hold it."""
    return lambda connection: tasks.lock_claims(connection, UUID(scene.repo))


def hold_row(scene: Scene) -> Write:
    return scene.hold(1)


@pytest.mark.parametrize("holder", [hold_row, hold_claims])
@pytest.mark.parametrize("change", [linked, closed, reopened, created])
def test_no_route_waits_for_a_held_row(
    scene: Scene, change: Callable[[Scene], tuple[Write, str | None, str | None]], holder: Callable[[Scene], Write]
) -> None:
    write, before, after = change(scene)
    assert (scene.kept(1)[1], scene.marks()) == (before, [])
    assert not race(scene.desk, holder(scene), write)
    # the row waits for the job, a decision does not
    assert (scene.kept(1)[1], scene.decided(1), scene.marks()) == (before, after, [1])
    assert scene.drain() == 1
    assert (stored(scene.desk, scene.repo, 1), scene.decided(1), scene.marks()) == (after, after, [])
    assert scene.kept(1)[0] == (after is not None and change is not created)


def test_the_free_rows_are_stored_with_the_change(scene: Scene) -> None:
    """Only what another transaction holds is left to the job, and a change beside no holder leaves nothing."""
    task = scene.task()
    for number in (1, 2, 3):
        scene.seed.pull(scene.repo, number)
        scene.write(scene.link(number, task))
    assert (scene.marks(), scene.kept(2)) == ([], (True, task))
    assert not race(scene.desk, scene.hold(2), close_task(task))
    assert [scene.kept(number) for number in (1, 2, 3)] == [(False, None), (True, task), (False, None)]
    assert scene.marks() == [2]
    # a later change of the same row stores it at once; the mark that is left changes nothing
    other = scene.task()
    scene.write(scene.link(2, other))
    assert scene.kept(2) == (True, other)
    assert scene.drain() == 1
    assert (scene.kept(2), scene.marks()) == ((True, other), [])


def test_the_job_waits_for_no_row_either(scene: Scene) -> None:
    """It holds the claim lock, for which the writers of titles wait: a row still held is marked for the next pass."""
    task = scene.task()
    for number in (1, 2):
        scene.seed.pull(scene.repo, number)
        scene.write(scene.link(number, task))
    assert not race(scene.desk, scene.hold(1, 2), close_task(task))
    newest = scene.desk.fleet.rows("SELECT max(id) FROM hub.core_pull_claim_due")[0][0]

    def step(connection: Any) -> None:
        assert claims.step(connection, UUID(scene.repo), newest) == 2

    assert not race(scene.desk, scene.hold(2), step)
    assert (scene.kept(1), scene.kept(2), scene.marks()) == ((False, None), (True, task), [2])
    assert (scene.drain(), scene.kept(2), scene.marks()) == (1, (False, None), [])


def test_a_new_task_and_the_job_see_each_other(scene: Scene) -> None:
    """The title of the pull request names the new task, whose claim by another task ended but still waits for the row.
    The new task counts it all the same, in either order. Without that the job would not see the task, the task would
    take the row for claimed, and the pull request would stay without its task."""

    def step(connection: Any) -> None:
        newest = connection.execute("SELECT max(id) FROM hub.core_pull_claim_due").fetchone()[0]
        claims.step(connection, UUID(scene.repo), newest)

    for number, task, job_first in ((1, NEW, False), (2, NEW.replace("cafe0101", "cafe0102"), True)):
        scene.seed.pull(scene.repo, number, title=f"{task[:8]} - Invented change")
        worker = scene.task()
        scene.write(scene.link(number, worker))
        assert not race(scene.desk, scene.hold(number), close_task(worker))
        assert (scene.kept(number), scene.marks()) == ((True, worker), [number])
        create = new_task(scene.desk, scene.seed, task)
        if job_first:
            assert not race(scene.desk, step, create)
            assert (scene.decided(number), scene.marks()) == (task, [number])
            scene.drain()
        else:
            assert race(scene.desk, create, step)
        assert (stored(scene.desk, scene.repo, number), scene.marks()) == (task, [])


def test_a_link_of_a_pull_request_whose_row_nobody_sees_yet_is_kept(scene: Scene) -> None:
    """The holder of the claim lock writes the pull request itself: the mark names it by its number."""
    task = scene.task()
    assert not race(scene.desk, pull_row(scene.seed, scene.repo, 7), scene.link(7, task, "created"))
    assert (scene.kept(7), scene.decided(7), scene.marks()) == ((False, None), task, [7])
    assert (scene.drain(), scene.kept(7), scene.marks()) == (1, (True, task), [])


def test_many_marks_are_settled_in_steps(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claims, "MARKS_MAX", 2)
    task = scene.task()
    numbers = list(range(1, 6))
    for number in numbers:
        scene.seed.pull(scene.repo, number)
        scene.write(scene.link(number, task))
    assert not race(scene.desk, scene.hold(*numbers), close_task(task))
    assert sorted(scene.marks()) == numbers
    told: list[list[str]] = []
    monkeypatch.setattr(frames, "counted", lambda orgs: told.append([str(org) for org in orgs]))
    assert scene.drain() == 5
    assert ({scene.kept(number) for number in numbers}, scene.marks()) == ({(False, None)}, [])
    # the open pages of the organization read again after the commit of each step, and of no empty pass
    assert told == [[str(scene.seed.org)]] * 3
    assert (scene.drain(), len(told)) == (0, 3)


@pytest.fixture
def listener(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        connection.execute(f"LISTEN {JOB_CHANNEL}")
        yield connection


def test_the_commit_of_the_change_wakes_the_job(scene: Scene, listener: psycopg.Connection[Any]) -> None:
    def woken() -> list[str]:
        names = [found.payload for found in listener.notifies(timeout=0.3)]
        return [name for name in names if name == claims.NAME]

    task = scene.task()
    for number in (1, 2):
        scene.seed.pull(scene.repo, number)
        scene.write(scene.link(number, task))
    assert woken() == []  # the rows were free
    assert not race(scene.desk, scene.hold(1, 2), close_task(task))
    assert woken() == [claims.NAME]


def test_a_pass_that_fails_looks_again_soon(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[float] = []
    monkeypatch.setattr(claims, "next_pass", lambda _job, seconds: asked.append(seconds))
    scene.drain()
    assert asked == [claims.AGAIN_SECONDS, claims.NET_SECONDS]  # the last call of a pass counts
    asked.clear()
    task = scene.task()
    scene.seed.pull(scene.repo, 1)
    scene.write(scene.link(1, task))
    assert not race(scene.desk, scene.hold(1), close_task(task))
    monkeypatch.setattr(claims, "step", lambda *_given: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        scene.drain()
    assert (asked, scene.marks()) == ([claims.AGAIN_SECONDS], [1])


def test_marks_the_timer_finds_are_a_defect_of_the_event_path(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    events = [0]
    monkeypatch.setattr(claims, "wakes", lambda _job: events[0])
    monkeypatch.setattr(claims, "_PASSES", claims._Passes())
    scene.seed.pull(scene.repo, 1)

    def found(*, event: bool, late: bool = False) -> bool:
        """A mark, a pass that an event began or the timer, and the pass after it (`late`: woken by the event)."""
        caplog.clear()
        scene.write(
            lambda connection: connection.execute(
                "INSERT INTO hub.core_pull_claim_due (repo_id, number) VALUES (%s, 1)", (scene.repo,)
            )
        )
        events[0] += event
        assert scene.drain() == 1
        assert "defect of the event path" not in caplog.text  # its wake may still be on its way
        events[0] += late
        scene.drain()
        return "defect of the event path" in caplog.text

    assert not found(event=False)  # the first pass of a process finds what came before it
    assert found(event=False)
    assert not found(event=True)
    assert not found(event=False, late=True)
