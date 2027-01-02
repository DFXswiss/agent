"""U-RUN-model (HOT-26; ADR-092 section 5): a device whose subscription login was renewed by another device reads the
record again as soon as the provider refuses its copy - it waits for no hint `credentials` and no reconcile.

Red before: only a passed `expires_at` led to this read, so a session kept the revoked token until the hint came. The
scenes are real session starts on sealed records, the real journal handlers and the credential hub, for every kind of
subscription, the owner's own record and a further one the organization shares, a main session and a subagent."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import cache, subscriptions
from agent_runner.model import access, gateways, operator, orders, refused_login, revocation, tasks
from tests.platform.kind_cases import each_kind

from ..credentials.kit import make_record
from ..credentials.subscription_kit import SubscriptionHub
from ..sessions.kit import ORG, session_id
from .fallback_kit import FKit, fallback_kit, listed, order, state
from .kit import ALICE, RECORD_KINDS, SECOND, model_env, openai_login_body, program_fields, subscription_body
from .test_operator import token

RECORD = "01930050-0000-7000-8000-000000000060"
SHARED = orders.SHARED_PREFIX + RECORD
FORMER, NEW = token(1), token(9)
AGAIN = f"runner.model login_read_again id={RECORD} refused_version=1"
SUBAGENT = {"depth": 1, "parent_session_id": session_id(9)}
each_holder = pytest.mark.parametrize("shared", [False, True], ids=["own", "shared"])


@dataclass
class Scene:
    found: FKit
    hub: SubscriptionHub
    kind: str
    shared: bool

    @property
    def context(self) -> Any:
        return self.found.context

    def store(self, version: int, value: str) -> None:
        """The record at the hub, written by the device that renews it."""
        body = subscription_body(value) if self.kind == RECORD_KINDS[None]["subscription"] else openai_login_body(value)
        if self.shared:
            body["use"] = {"pool": False, "orgs": [ORG]}
            self.hub.add(body, owner=ALICE, kind=self.kind, version=version, record_id=RECORD)
        else:
            sealed = make_record(body, kind=self.kind, version=version, record_id=RECORD)
            self.found.env.hub.records[(ALICE, self.kind)] = sealed

    def remove(self) -> None:
        self.hub.served.clear()
        self.found.env.hub.records.pop((ALICE, self.kind), None)

    async def start(self, **over: Any) -> str:
        """A session on version 1 of the record."""
        [program] = [name for name, kinds in RECORD_KINDS.items() if kinds["subscription"] == self.kind]
        fields = {**program_fields(program), **over}
        given = order(1, "subscription", "shared", subscription_id=RECORD) if self.shared else order()
        row = {"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG], "kind": self.kind}
        section = {"api": 11, "shared": [row] if self.shared else [], "duplicates": []}
        self.store(1, FORMER)
        self.found.set_desired(state(listed(1, given, **fields), subscriptions=section))
        started = await self.found.start(1, access=orders.parse(given), **fields)
        assert started.started, self.found.log()
        await self.found.state(session_id(), "working")
        assert self.holds(FORMER)
        return session_id()

    async def refuse(self, status: int = 401) -> None:
        """The provider refuses one request of the session; what follows from it runs to its end."""
        self.found.emit(status, session_id())
        await self.found.consume()
        await refused_login.settle(self.context)

    def holds(self, value: str) -> bool:
        """The last credential the session's gateway got carries the token `value`."""
        return value in json.dumps(self.found.credentials()[-1][1])

    def reads(self) -> int:
        return self.found.log().count(AGAIN)

    def at_rest(self) -> bool:
        known = refused_login.logins(self.context)
        return (known.refused, known.tasks) == ({}, {})


def run(dsn: str, kind: str, body: Callable[[Scene], Awaitable[None]], *, shared: bool) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, pooled=False, own=False) as found:
            scene = Scene(found, SubscriptionHub(env.hub).install(), kind, shared)
            await body(scene)
            for secret in (FORMER, NEW):
                assert secret not in found.log()

    asyncio.run(main())


@pytest.mark.parametrize("over", [{}, SUBAGENT], ids=["main", "subagent"])
@pytest.mark.parametrize("status", [401, 403])
@each_holder
@each_kind()
def test_a_refused_login_is_read_from_the_hub_without_a_hint(
    store_dsn: str, *, subscription_kind: str, shared: bool, status: int, over: dict[str, Any]
) -> None:
    async def body(scene: Scene) -> None:
        await scene.start(**over)
        scene.store(2, NEW)  # another device renewed it, and no hint came
        await scene.refuse(status)
        assert scene.holds(NEW), scene.found.log()
        assert scene.reads() == 1
        assert scene.at_rest()

    run(store_dsn, subscription_kind, body, shared=shared)


@each_holder
@each_kind()
def test_a_newer_copy_of_the_device_is_provisioned_without_another_read(
    store_dsn: str, *, subscription_kind: str, shared: bool
) -> None:
    async def body(scene: Scene) -> None:
        await scene.start()
        scene.store(2, NEW)
        if shared:
            await subscriptions.fetch(scene.context, RECORD, subscription_kind)
        else:
            await cache.fetch(scene.context, ALICE, subscription_kind)
        assert scene.holds(FORMER)  # the copy is there, the gateway does not have it yet
        await scene.refuse()
        assert scene.holds(NEW)
        assert scene.reads() == 0

    run(store_dsn, subscription_kind, body, shared=shared)


@each_holder
@each_kind()
def test_without_a_newer_login_the_hub_is_asked_a_few_times_only(
    store_dsn: str, *, subscription_kind: str, shared: bool
) -> None:
    async def body(scene: Scene) -> None:
        await scene.start()
        delivered = len(scene.found.credentials())
        await scene.refuse()
        # at once, then every 60 s, until the refusal is 300 s old
        assert scene.reads() == 5
        waits = scene.context.host.clock.sleeps[-5:]
        assert (waits, sum(waits)) == ([operator.FETCH_RETRY_S] * 5, revocation.WAIT_S)
        assert len(scene.found.credentials()) == delivered
        assert scene.at_rest()

    run(store_dsn, subscription_kind, body, shared=shared)


@each_holder
@each_kind()
def test_a_failed_read_is_repeated_and_a_deleted_record_ends_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, subscription_kind: str, shared: bool
) -> None:
    async def body(scene: Scene) -> None:
        await scene.start()
        module: Any = subscriptions if shared else cache
        fetch = module.fetch
        failures = [RuntimeError("no answer")]

        async def failing(*args: Any) -> Any:
            if failures:
                raise failures.pop()
            return await fetch(*args)

        monkeypatch.setattr(module, "fetch", failing)
        scene.store(2, NEW)
        await scene.refuse()
        assert f"runner.model login_read_failed id={RECORD} error=RuntimeError" in scene.found.log()
        assert scene.reads() == 2
        assert scene.holds(NEW)
        scene.context.host.clock.now += 60.0
        scene.remove()
        await scene.refuse()
        assert f"login_read_again id={RECORD} refused_version=2" in scene.found.log()
        assert await refused_login._held(scene.context, RECORD) is None
        assert scene.at_rest()

    run(store_dsn, subscription_kind, body, shared=shared)


@each_kind()
def test_a_failing_renewal_of_one_session_is_logged(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, subscription_kind: str
) -> None:
    async def body(scene: Scene) -> None:
        sid = await scene.start()

        async def failing(_env: Any, _session: Any) -> None:
            raise RuntimeError("refresh")

        monkeypatch.setattr(gateways, "refresh", failing)
        scene.store(2, NEW)
        await scene.refuse()
        assert f"runner.model login_refresh_failed session_id={sid} error=RuntimeError" in scene.found.log()
        assert scene.at_rest()

    run(store_dsn, subscription_kind, body, shared=False)


@each_kind()
def test_the_reads_end_with_the_daemon_task(store_dsn: str, *, subscription_kind: str) -> None:
    async def body(scene: Scene) -> None:
        await scene.start()
        waiting = asyncio.Event()

        async def sleep(_seconds: float) -> None:
            waiting.set()
            await asyncio.Event().wait()

        scene.context.host.sleep = sleep
        scene.found.emit(401, session_id())
        await scene.found.consume()
        await waiting.wait()
        assert set(refused_login.logins(scene.context).tasks) == {RECORD}
        scene.context.stopping.set()
        await tasks.run_fallback(scene.context)
        assert refused_login.logins(scene.context).tasks == {}

    run(store_dsn, subscription_kind, body, shared=False)


# -- what a `usage` record notes, and the task by itself ---------------------------------------------------------------

AT = "1970-01-01T00:01:41.000Z"
"""101 seconds of wall time."""


def quiet_env(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[str]]:
    """A session env with a running service whose session `s` holds version 2 of its owner's record, and the records a
    task was started for."""
    started: list[str] = []
    service = SimpleNamespace(env=None, tasks={})
    monkeypatch.setattr(gateways, "running_service", lambda _context: service)
    monkeypatch.setattr(refused_login, "_start", lambda _context, record: started.append(record))
    context = SimpleNamespace(host=SimpleNamespace(clock=lambda: 5.0), log=io.StringIO())
    access.provisions(context).stamps["s"] = access.Stamp("subscription", ALICE, version=2, record=RECORD)
    return SimpleNamespace(context=context, wall=lambda: 100.0), started


@pytest.mark.parametrize(
    "body",
    [
        {"status": 200},
        {"status": 429},
        {"status": True},
        {"status": "401"},
        {},
        {"status": 403, "gateway_refusal": True},
        {"status": 403, "refusal": "model_not_in_plan"},
    ],
)
def test_an_answer_that_refuses_no_login_notes_nothing(monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]) -> None:
    env, started = quiet_env(monkeypatch)
    refused_login.observe(env, "s", body, AT, RECORD)
    assert (refused_login.logins(env.context).refused, started) == ({}, [])


def test_the_refused_version_is_the_one_the_gateway_held(monkeypatch: pytest.MonkeyPatch) -> None:
    env, started = quiet_env(monkeypatch)
    context, refusal = env.context, {"status": 401}
    known = refused_login.logins(context)

    def noted(session: str = "s", at: str = AT, record: str | None = RECORD) -> int | None:
        known.refused.clear()
        refused_login.observe(env, session, refusal, at, record)
        found = known.refused.get(RECORD)
        return None if found is None else found.version

    assert noted() == 2
    assert noted(record=None) is None
    assert noted(session="other") is None  # no provisioning is known
    assert noted(record="01930050-0000-7000-8000-000000000061") is None  # the session left that record meanwhile
    assert started == [RECORD]
    # an entry of the pool keeps since when it is held: the version at the time of the request counts
    access.provisions(context).stamps["s"] = access.Stamp("subscription", ALICE, operator=(SHARED, (0, 0, 4, 0)))
    assert noted() is None
    orders.provisioned(context, "s", (SHARED, (0, 0, 3, 0)), 50.0)
    orders.provisioned(context, "s", (SHARED, (0, 0, 4, 0)), 101.0)
    assert noted() == 4
    assert noted(at="1970-01-01T00:01:40.000Z") == 3
    assert noted(at="no time") == 3  # the time the record is handled
    assert noted(at="1970-01-01T00:00:01.000Z") is None
    env.context = None
    assert noted() is None


def test_a_refusal_of_a_former_version_hides_no_later_one(monkeypatch: pytest.MonkeyPatch) -> None:
    env, started = quiet_env(monkeypatch)
    known = refused_login.logins(env.context)
    known.refused[RECORD] = later = refused_login.Refused(3, 1.0)
    refused_login.observe(env, "s", {"status": 401}, AT, RECORD)
    assert (known.refused[RECORD], started) == (later, [])
    # no second task while one runs, a new one after it ended
    known.refused.clear()
    for ended, expected in ((False, []), (True, [RECORD])):
        known.tasks[RECORD] = SimpleNamespace(done=lambda ended=ended: ended)  # type: ignore[assignment]
        refused_login.observe(env, "s", {"status": 401}, AT, RECORD)
        assert started == expected
    monkeypatch.setattr(gateways, "running_service", lambda _context: None)
    known.refused.clear()
    refused_login.observe(env, "s", {"status": 401}, AT, RECORD)
    assert known.refused == {}


def test_a_refusal_during_the_work_is_not_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    """A note made while the sessions get the newer copy is followed by itself; without the session area the task ends,
    and an unexpected failure is logged."""
    env, _started = quiet_env(monkeypatch)
    context = env.context
    known = refused_login.logins(context)
    rounds: list[int] = []

    async def held(_context: Any, _record: str) -> refused_login.Copy:
        return refused_login.Copy(ALICE, "kind", 2, own=True)

    async def provision(_service: Any, _record: str, version: int) -> None:
        rounds.append(version)
        if len(rounds) == 1:
            known.refused[RECORD] = refused_login.Refused(1, 5.0)

    async def broken(_context: Any, _record: str) -> None:
        raise RuntimeError("store")

    monkeypatch.setattr(refused_login, "_held", held)
    monkeypatch.setattr(refused_login, "_provision", provision)
    known.refused[RECORD] = refused_login.Refused(1, 4.0)
    asyncio.run(refused_login._follow(context, RECORD))
    assert (rounds, known.refused) == ([2, 2], {})
    monkeypatch.undo()

    async def failing() -> None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(gateways, "running_service", lambda _context: object())
            patch.setattr(refused_login, "_held", broken)
            known.refused[RECORD] = refused_login.Refused(1, 5.0)
            refused_login._start(context, RECORD)
            await refused_login.settle(context)

    asyncio.run(failing())
    assert context.log.getvalue() == f"runner.model login_follow_failed id={RECORD} error=RuntimeError\n"
    known.refused[RECORD] = refused_login.Refused(1, 5.0)
    asyncio.run(refused_login._follow(context, RECORD))  # no session area
    assert known.refused == {}


def test_every_kind_has_a_program_of_the_scenes() -> None:
    assert set(RECORD_KINDS) == {None, SECOND}
