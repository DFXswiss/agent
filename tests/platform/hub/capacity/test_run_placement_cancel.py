"""A placed run that is stopped leaves neither a ticket nor a placement at the hub (ML-19, ADR-1776 section 6): the
runner's own side of a run (`agent_runner.runplace.source.Source`) against the hub and its worker
(`agent_hub.capacity.later`).

A poll that meets the placement lock held answers `unplaced`, and the worker places the run right after that answer. The
runner hears of the placement only with its next poll, which a run that is stopped before it never sends.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

import pytest

from agent_hub.capacity import later
from agent_hub.scheduler import occupancy
from agent_runner.runplace.source import CANCEL, Order, Source
from agent_runner.sync.http import HubTransportError
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import attempts, operation, scene

__all__ = ["scene"]

pytestmark = pytest.mark.usefixtures("work_start_tries")


@contextmanager
def held(scene: Moves) -> Iterator[None]:
    """Another placement holds the placement lock until the block ends."""
    with scene.desk.hub.pool.connection() as writer, writer.transaction():
        occupancy.lock_alone(writer)
        yield


class Run:
    """One `test.run` of a working session, driven by the runner's `Source` and stopped at its first wait."""

    def __init__(self, scene: Moves, *, locked: bool, cancel_fails: bool = False) -> None:
        self.scene, self.locked, self.cancel_fails = scene, locked, cancel_fails
        _, self.session = scene.task(state="working")
        self.operation = operation(scene, self.session)
        self.sent: list[tuple[str, str]] = []
        """What the runner sent, each with the state the hub answered."""

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        action = "cancel" if path == CANCEL else str(body["action"])
        if action == "cancel" and self.cancel_fails:
            self.sent.append((action, "unreachable"))
            raise HubTransportError("unreachable")
        client = self.scene.fleet.client(self.scene.short)
        lock: AbstractContextManager[None] = nullcontext()
        if action == "poll" and self.locked:
            lock = held(self.scene)
        with lock:
            response = await asyncio.to_thread(client.post, path, json=dict(body))
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        self.sent.append((action, str(answer["state"])))
        return answer

    def stopped_after(self, meanwhile: Callable[[], None]) -> dict[str, Any]:
        """The end of the run whose session ends during its first wait, after `meanwhile`."""
        ended: list[str] = []

        async def sleep(_seconds: float) -> None:
            await asyncio.to_thread(meanwhile)
            ended.append("session_ended")

        source = Source(
            device=self.scene.short.id,
            post=self.post,
            client=None,
            peer_keys=lambda _device, _org: None,
            kem=None,
            signing=None,
            log=lambda _line: None,
            sleep=sleep,
        )
        order = Order(
            session_id=self.session,
            task_id="unused",
            operation_id=self.operation,
            cpus=1,
            kind="unit",
            command="pytest -q",
            cwd="/workspace",
            timeout_seconds=60,
            digest="unused",
        )
        return asyncio.run(source.run("run-1", order, Path("unused"), stopped=lambda: ended[0] if ended else None))

    def ticket(self) -> list[tuple[Any, ...]]:
        """Whether the run's ticket is closed, and the device it still holds."""
        return self.scene.desk.rows(
            "SELECT closed_at IS NOT NULL, target::text FROM hub.work_start WHERE session_id = %s", self.session
        )

    def placements(self) -> list[tuple[Any, ...]]:
        return [row[1:] for row in attempts(self.scene, self.session)]


def test_a_run_stopped_before_the_worker_commits_its_placement_leaves_none(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker placed the run in its own transaction, which is still open when the close arrives: the hub leaves the
    close to the worker, which ends the ticket together with that placement."""
    decided, commits = threading.Event(), threading.Event()
    original = later.judge

    def judge(*args: Any, **rest: Any) -> Any:
        found = original(*args, **rest)
        decided.set()
        assert commits.wait(20)
        return found

    def judged() -> None:
        assert decided.wait(10)

    monkeypatch.setattr(later, "judge", judge)
    run = Run(scene, locked=True)
    try:
        ended = run.stopped_after(judged)
        assert run.placements() == []  # not committed yet
    finally:
        commits.set()
        later.wait()
    assert (ended["state"], ended["reason"]) == ("cancelled", "session_ended")
    assert run.sent == [("poll", "unplaced"), ("close", "unplaced")]
    assert run.ticket() == [(True, None)]
    assert run.placements() == [("cancelled", "operation_ended")]


def test_a_run_stopped_after_that_commit_and_before_its_next_poll_leaves_no_placement(scene: Moves) -> None:
    run = Run(scene, locked=True)

    def committed() -> None:
        later.wait()
        assert run.placements() == [("placed", None)]

    ended = run.stopped_after(committed)
    assert (ended["state"], ended["reason"]) == ("cancelled", "session_ended")
    assert run.sent == [("poll", "unplaced"), ("close", "closed")]
    assert run.ticket() == [(True, None)]
    assert run.placements() == [("cancelled", "operation_ended")]


@pytest.mark.parametrize("cancel_fails", [False, True])
def test_a_run_stopped_with_its_placement_known_ends_it_also_when_the_cancel_fails(
    scene: Moves, cancel_fails: bool
) -> None:
    """The cancel names the reason; the close after it changes nothing then, and ends the placement when the cancel did
    not reach the hub."""
    run = Run(scene, locked=False, cancel_fails=cancel_fails)

    def known() -> None:
        assert run.placements() == [("placed", None)]

    ended = run.stopped_after(known)
    assert (ended["state"], ended["reason"]) == ("cancelled", "session_ended")
    assert run.sent == [
        ("poll", "placed"),
        ("cancel", "unreachable" if cancel_fails else "cancelled"),
        ("close", "closed"),
    ]
    assert run.ticket() == [(True, None)]
    assert run.placements() == [("cancelled", "operation_ended" if cancel_fails else "session_ended")]
