"""U-HUB-records (ADR-4405): a head the hub does not keep, from the runner to the hub.

Nothing is put into the hub's tables by the tests: the runner's store holds the operations of the session as the
pipeline leaves them, and everything the hub learns of the pull request comes from the production code of the runner -
the registrations of who took part (`agent_runner.contexts.involvement.round`) and the field `review_record` of a
verdict (`agent_runner.operations.review_record.field`, `register._read_field`), registered again while the hub answers
`503`, with the runner's own backoff (`register.Registrar`, without its jitter) - over the device API of the hub on a
real PostgreSQL. Stubbed is the workgroup key of the runner.

A verdict given on a read within five minutes of the push is refused, and exactly what its message names makes the same
verdict count: a later read of the same head by the same session, under the same dedupe tag.

Red on the old state: the first verdict was stored although it counted for nothing."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from agent_cli.pg import create_database, drop_database
from agent_hub.operations import review_records
from agent_runner.contexts import involvement, prlinks
from agent_runner.operations import register, review_record
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal
from tests.platform.hub.conftest import admin_params
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import done
from tests.platform.hub.contexts.test_records_outside import fresh_budget, rows
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict

__all__ = ["fresh_budget"]
REPO, SHA = "example-org/invented", "a" * 40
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
class Sender:
    """The hub client of one registration: the hub's answers with the seconds since its first request."""

    ops: Ops
    sent: list[tuple[float, httpx.Response]] = field(default_factory=list)
    began: float = 0.0

    async def request(self, _method: str, _target: str, body: dict[str, Any]) -> dict[str, object]:
        now = self.ops.hub.clock().timestamp()
        self.began = self.began or now
        answer = self.ops.register(body)
        self.sent.append((now - self.began, answer))
        if answer.status_code >= 400:
            after = answer.headers.get("Retry-After")
            code = str(answer.json()["error"])
            raise HubRefusal(answer.status_code, code, retry_after=None if after is None else int(after))
        return dict(answer.json())


@dataclass
class Runner:
    """The device of `ops` with its own store."""

    ops: Ops
    dsn: str
    lines: list[str] = field(default_factory=list)
    times: list[int] = field(default_factory=list)
    """When the last verdict was sent, in seconds since it first was."""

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
        """One round of the registrations of who took part, with the two events of the runner's environment
        (`agent_runner.contexts.env.ContextEnv`) that start the next rounds."""
        env: Any = SimpleNamespace(
            sessions=SimpleNamespace(transaction=self.transaction, storage_key=b""),
            hub=DeviceHub(self.ops),
            now=self.ops.hub.clock,
            line=self.lines.append,
            wake=asyncio.Event(),
            involved=asyncio.Event(),
        )
        asyncio.run(involvement.round(env))

    def created(self) -> tuple[str, str]:
        """A session pushes `SHA` and opens the pull request on it; its task and the session."""
        task, session = self.ops.session()
        self.operation(session, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": SHA}, {"sha": SHA})
        self.operation(session, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": NUMBER})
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
        task's newest read the hub heard of, sent again while the hub answers `503`. The session gives it under one
        dedupe tag."""
        params = {"repo": REPO, "number": NUMBER, "head_sha": head, "outcome": "passed", "record": CLEAN}
        facts = review_record.field("review.verdict", params, enabled=True)
        operation: Any = SimpleNamespace(task_id=self.ops.scene.sessions[session][0])

        async def named() -> dict[str, Any]:
            async with self.transaction() as connection:
                return await register._read_field(connection, operation, params, facts)

        self.ops.hub.clock.advance(1)
        body = verdict(self.ops, session, dedupe="verdict") | asyncio.run(named())
        sender = Sender(self.ops)
        client: Any = sender

        async def sleep(seconds: float) -> None:
            self.ops.hub.clock.advance(seconds)

        def clock() -> float:
            return float(self.ops.hub.clock().timestamp())

        registrar = register.Registrar(client, clock=clock, sleep=sleep, random=lambda: 0.5, log=self.lines.append)
        decided = asyncio.run(registrar.send(str(body["operation_id"]), body, clock() + 600))
        assert decided is not None
        self.times = [round(at) for at, _answer in sender.sent]
        return told(sender.sent[-1][1].json())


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


def test_what_the_refusal_names_makes_the_same_verdict_count(ops: Ops, runner: Runner) -> None:
    """A push outside the platform moved the head to `PUSHED` right after the registered one; the session read it and
    reviews it, two minutes after that push."""
    task, session = runner.created()
    ops.hub.clock.advance(120)
    runner.read(session, PUSHED)
    refused = ("rejected", "params_invalid", {"refused": "head_not_seen", "head_sha": SHA}, False)
    assert runner.verdict(session, PUSHED) == refused
    # the wait ends after 180 s, and the first repetition after it is decided (`review_records.WAIT`)
    assert runner.times == [0, 15, 30, 45, 60, 76, 106, 136, 166, 196]
    assert review_records.WAIT.total_seconds() == 180
    # the same verdict at once: its read is as early as the first one
    assert runner.verdict(session, PUSHED) == refused
    assert rows(ops) == [(REPO, NUMBER, SHA, task, 0, 0)]
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record") == [(0,)]
    said = review_record.message("head_not_seen", {"head_sha": SHA})
    assert "at least five minutes after its last push through the platform" in said
    ops.hub.clock.advance(301)
    runner.read(session, PUSHED)
    assert runner.verdict(session, PUSHED) == ACCEPTED
    assert rows(ops) == [(REPO, NUMBER, PUSHED, task, 0, 0)]
    assert ops.desk.rows("SELECT kind, head_sha FROM hub.pull_record") == [("review", PUSHED)]
    # the hub learned no head from a read: the registration of one names neither the repository nor the head
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement WHERE role = 'read'") == [(2,)]
    # a second one of the run finds the first
    assert runner.verdict(session, PUSHED)[0] == "duplicate"
