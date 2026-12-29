"""U-HUB-records (ADR-4405): a head the hub does not keep yet, from the runner to the hub and back to the CI controller.

Nothing is put into the hub's tables by the tests: the runner's store holds the operations of the session as the
pipeline leaves them, and everything the hub learns of the pull request comes from the production code of the runner - the
registrations of who took part (`agent_runner.contexts.involvement.round`), the field `review_record` of a verdict
(`agent_runner.operations.review_record.field`, `register._read_field`) and the CI area's read and end of the starts
(`agent_runner.ci.starts.HubStarts`, `agent_runner.ci.area.Area`) - over the device API of the hub on a real PostgreSQL.
Stubbed are the workgroup key of the runner and, for the controller, GitHub and the check VMs (its own kit).

- a record given on a read within five minutes of the push says that it does not count and how it will, and exactly that
  makes it count: a later read of the same head by the same session, and the same verdict again;
- the start of the checks of such a head is stored, reaches no controller before the record counts, and then runs;
- a start of a pull request whose creator the hub does not know is refused by the controller that attributes its checks
  to another workgroup, and the person who asked reads why.

Red on the old state: the runner registered one read per session and head, so the later read proved nothing to the hub
and the record never counted."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from agent_cli.pg import create_database, drop_database
from agent_runner.ci.area import Area, Owner
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.starts import HubStarts
from agent_runner.contexts import involvement, prlinks
from agent_runner.operations import register, review_record
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal
from tests.platform.hub.cistart.support import ask, listed
from tests.platform.hub.conftest import admin_params
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import done
from tests.platform.hub.contexts.test_records_outside import fresh_budget, rows
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.runner.ci.kit import REPO, SHA
from tests.platform.runner.ci.test_controller import HEAVY_DEFINITION, FakeLink, _controller

__all__ = ["fresh_budget"]
NUMBER, BRANCH, PUSHED = 7, "feature/invented", "e" * 40
"""The pull request, its branch, and the head a push outside the platform gave it; `SHA` is the one the hub keeps."""
READ = "github.get_pull_request"
CLEAN: dict[str, Any] = {"run": 1, "passes": 1, "models": ["model-one"], "findings": []}


class DeviceHub:
    """The runner's hub client (`agent_runner.sync.http.HubClient`): each call is a signed request of the device."""

    def __init__(self, ops: Ops) -> None:
        self.ops = ops

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self.ops.hub.clock.advance(1)  # no two signed requests carry the same time
        client: Any = self.ops.fleet.client(self.ops.device)
        status, answer = error(client.request(method, target, **({} if body is None else {"json": body})))
        if status >= 400:
            raise HubRefusal(status, str(answer["error"]), answer.get("detail"))
        return dict(answer)


@dataclass
class Runner:
    """The device of `ops` with its own store."""

    ops: Ops
    dsn: str
    lines: list[str] = field(default_factory=list)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection, connection.transaction():
            yield connection

    def operation(self, session: str, op_type: str, params: dict[str, Any], result: dict[str, Any]) -> str:
        """An operation of the session that succeeded: at the hub through the device API, on the device in its store."""
        self.ops.hub.clock.advance(1)
        operation = done(self.ops, session, op_type)
        scene = self.ops.scene
        task, wg = scene.sessions[session]
        row = (operation, session, task, str(wg), str(scene.org), op_type, Jsonb(params), Jsonb(result))
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                " created_at) VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)",
                (*row, self.ops.hub.clock()),
            )
        return operation

    def registers(self) -> None:
        """One round of the registrations of who took part."""
        env: Any = SimpleNamespace(
            sessions=SimpleNamespace(transaction=self.transaction, storage_key=b""),
            hub=DeviceHub(self.ops),
            now=self.ops.hub.clock,
            line=self.lines.append,
        )
        asyncio.run(involvement.round(env))

    def created(self, *, adopted: bool = False) -> tuple[str, str]:
        """A session pushes `SHA` and opens the pull request on it, or takes over one that was open (`adopted`); its
        task and the session."""
        task, session = self.ops.session()
        self.operation(session, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": SHA}, {"sha": SHA})
        opened = {"number": NUMBER, **({"existing": True} if adopted else {})}
        self.operation(session, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, opened)
        self.registers()
        assert rows(self.ops) == [(REPO, NUMBER, SHA, task, 0, 0)], self.lines
        return task, session

    def read(self, session: str, head: str) -> str:
        """The session reads the pull request, which GitHub shows at `head`."""
        shown = {"state": "open", "head": {"ref": BRANCH, "sha": head}}
        operation = self.operation(session, READ, {"repo": REPO, "number": NUMBER}, shown)
        self.registers()
        return operation

    def verdict(self, session: str, head: str) -> tuple[Any, ...]:
        """A clean Review 1 of `head`, registered as the runner does it: the facts of the checked parameters and the
        task's newest read the hub heard of. The session gives it under one dedupe tag."""
        params = {"repo": REPO, "number": NUMBER, "head_sha": head, "outcome": "passed", "record": CLEAN}
        facts = review_record.field("review.verdict", params, enabled=True)
        operation: Any = SimpleNamespace(task_id=self.ops.scene.sessions[session][0])

        async def named() -> dict[str, Any]:
            async with self.transaction() as connection:
                return await register._read_field(connection, operation, params, facts)

        self.ops.hub.clock.advance(1)
        body = verdict(self.ops, session, dedupe="verdict") | asyncio.run(named())
        return told(self.ops.register(body).json())


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.fixture
def runner(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> Iterator[Runner]:
    server, name = make_conninfo(**admin_params()), f"t_runner_{secrets.token_hex(6)}"

    async def key(*_: Any) -> tuple[int, bytes]:
        return 1, b"k" * 32

    async def aliases(*_: Any) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr(involvement, "current_key", key)
    monkeypatch.setattr(prlinks, "aliases", aliases)
    dsn = create_database(server, name)
    try:
        migrate(dsn)
        yield Runner(ops, dsn)
    finally:
        drop_database(server, name)


def uncounted(runner: Runner, session: str) -> None:
    """A push outside the platform moved the head to `PUSHED` right after the registered one; the session read it and
    reviews it, two minutes after that push."""
    runner.ops.hub.clock.advance(120)
    runner.read(session, PUSHED)
    stored = {"accepted": True, "counts": False, "head_sha": SHA}
    assert runner.verdict(session, PUSHED) == ("accepted", None, stored, False)
    assert runner.ops.desk.rows("SELECT kind FROM hub.pull_record") == [("unseen_review",)]


def counted(runner: Runner, session: str) -> None:
    """What the answer to `uncounted` names as the next step: five minutes after the push the pull request read again,
    which shows the same head, and the same verdict once more."""
    runner.ops.hub.clock.advance(301)
    runner.read(session, PUSHED)
    assert runner.verdict(session, PUSHED) == ACCEPTED


def test_a_second_read_of_the_same_head_makes_the_record_count(ops: Ops, runner: Runner) -> None:
    task, session = runner.created()
    uncounted(runner, session)
    # the same verdict at once: its read is as early as the first one
    again = runner.verdict(session, PUSHED)
    assert again[0] != "accepted" or again[2] != {"accepted": True}
    assert rows(ops) == [(REPO, NUMBER, SHA, task, 0, 0)]
    counted(runner, session)
    assert rows(ops) == [(REPO, NUMBER, PUSHED, task, 0, 0)]
    kinds = ops.desk.rows("SELECT kind, head_sha FROM hub.pull_record ORDER BY kind")
    assert kinds == [("review", PUSHED), ("unseen_review", PUSHED)]
    # the hub learned no head from a read: the registration of one names neither the repository nor the head
    reads = ops.desk.rows("SELECT count(*) FROM hub.pr_involvement WHERE role = 'read'")
    assert reads == [(2,)]


class ControllerLink(FakeLink):
    """The controller's link of a device: the starts go through the runner's CI area to the hub, the rest is of the kit."""

    def __init__(self, area: Area, owner: Owner) -> None:
        super().__init__()
        self.area = area
        self.pulls = {NUMBER: owner}

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op in ("starts", "start_end"):
            self.calls.append((op, body))
            return dict(await self.area.handle(op, body))
        return await super().call(op, **body)


async def _nothing(*_: Any) -> None:
    return None


def controller(ops: Ops, tmp_path: Path, owner: Owner, head: str) -> tuple[Controller, ControllerLink, list[float]]:
    """The CI controller beside the runner of `ops`; it attributes the checks of the pull request to `owner`."""
    control, _link, github, clock, logs = _controller(tmp_path)
    starts = HubStarts(DeviceHub(ops), logs.append, clock=lambda: clock[0])
    unused: Any = None
    link = ControllerLink(Area(workvms=unused, enqueue_audit=_nothing, log=logs.append, starts=starts), owner)
    control.link = link
    github.files["develop"] = HEAVY_DEFINITION
    github.open = [Pull(NUMBER, head, "develop")]
    return control, link, clock


def turns(control: Controller, clock: list[float], count: int = 3) -> None:
    async def turn() -> None:
        await control.poll()
        await control.advance()

    for _ in range(count):
        asyncio.run(turn())
        clock[0] += 10.0


def shown(checkpoints: Checkpoints) -> tuple[Any, ...]:
    """The state, the reason and `awaits_head` of the one start, as the person who gave it reads them."""
    [found] = listed(checkpoints, checkpoints.scene.writer, NUMBER, repo=REPO)[1]["starts"]
    return found["state"], found["reason"], found["awaits_head"]


def test_a_start_on_a_record_that_does_not_count_reaches_the_controller_only_once_it_does(
    checkpoints: Checkpoints, ops: Ops, runner: Runner, tmp_path: Path
) -> None:
    task, session = runner.created()
    scene = ops.scene
    owner = Owner(str(scene.org), str(scene.wg), task, session)
    control, link, clock = controller(ops, tmp_path, owner, PUSHED)
    uncounted(runner, session)
    status, made = ask(checkpoints, scene.writer, NUMBER, repo=REPO, head_sha=PUSHED, checks=["unit"])
    assert (status, made["state"], made["awaits_head"]) == (200, "open", True), made
    turns(control, clock)
    assert (link.ops("start_end"), link.ops("check")) == ([], [])
    counted(runner, session)
    turns(control, clock)
    taken = {"start_id": made["id"], "outcome": "taken", "reason": None}
    assert link.ops("start_end") == [taken]
    assert [(body["head"]["sha"], body["check"]["name"]) for body in link.ops("check")] == [(PUSHED, "unit")]
    assert shown(checkpoints) == ("taken", None, False)


def test_a_start_of_another_workgroup_than_the_bearer_s_is_refused_by_the_controller(
    checkpoints: Checkpoints, ops: Ops, runner: Runner, tmp_path: Path
) -> None:
    """The session took over a pull request that was open: the hub knows no creator and stores the start for the row's
    workgroup, and the controller, which attributes the checks to another one, starts nothing."""
    task, session = runner.created(adopted=True)
    scene = ops.scene
    bearer = Owner(str(scene.org), str(scene.wg), task, session)
    elsewhere = replace(bearer, wg_id=str(scene.draft.default_wg))
    assert runner.verdict(session, SHA) == ACCEPTED
    status, made = ask(checkpoints, scene.writer, NUMBER, repo=REPO, head_sha=SHA, checks=["unit"])
    assert status == 200, made
    control, link, clock = controller(ops, tmp_path, elsewhere, SHA)
    turns(control, clock)
    ended = {"start_id": made["id"], "outcome": "refused", "reason": "other_workgroup"}
    assert (link.ops("start_end"), link.ops("check")) == ([ended], [])
    assert shown(checkpoints) == ("refused", "other_workgroup", False)
