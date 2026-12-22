"""ADR-628 as amended by ADR-636: a `github.*` step acts only with an identity of its task or of the task owner. The
instructing person (the acting user of HOT-14) never lends their own account and need not be known (a typed turn, a
continuation); a choice of another person's own account is refused, counted
(`agent_runner_github_identity_foreign_total`) and logged (`runner.alert github_identity_foreign`)."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.contexts import outcomes
from agent_runner.credentials import acting, cache, identities
from agent_runner.github import identity, ops, stand_in
from agent_runner.metrics import counters
from agent_runner.operations import register
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS

from ..credentials.identity_kit import (
    IdentityHub,
    choose,
    identity_body,
    operation_of,
    session_of,
    two_orgs,
)
from ..credentials.kit import ALICE, BOB, RELEASED_WG, Env, kit_env, make_record

Body = Callable[[Env, IdentityHub], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn, two_orgs(), github_url="http://127.0.0.1:9") as env:
            await body(env, IdentityHub(env.hub).install())

    asyncio.run(main())


def request_of(
    env: Env, *, actor: str | None = BOB, owner: str | None = ALICE, params: dict[str, Any] | None = None
) -> PrecheckRequest:
    operation = operation_of(actor, owner=owner)
    operation.owner_id = owner  # None: a session whose owner is not known on the device
    operation.task_id, operation.session_id = "task-1", "session-1"
    session: Any = session_of(owner)
    return PrecheckRequest(env.context, operation, session, DEFAULTS, params or {})


async def primary_of(env: Env, owner: str, author: str, login: str, user_id: int) -> str:
    """A primary record of `owner` at the hub (legacy endpoint) with its `CK` on the device; its record ID."""
    record = make_record(identity_body(login=login, user_id=user_id), owner=owner, author=author)
    env.hub.records[(owner, "github")] = record
    await env.add_ck(owner=owner)
    return str(record["header"]["id"])


async def refusal(request: PrecheckRequest) -> CheckFailed:
    with pytest.raises(CheckFailed) as failed:
        await identity.resolve(request)
    return failed.value


def foreign_total(env: Env) -> float | None:
    return counters.device_values(env.context, 0)["agent_runner_github_identity_foreign_total"]


def test_another_members_instruction_acts_with_the_owners_account_never_their_own(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        alices = await primary_of(env, ALICE, "alice", "alice-account", 101)
        await primary_of(env, BOB, "bob", "bob-account", 301)
        found = await identity.resolve(request_of(env))
        assert (found.identity_id, found.owner, found.acting_user, found.primary) == (alices, ALICE, ALICE, True)
        assert found.data()["identity_owner"] == ALICE
        # the owner's own instruction resolves the same identity
        same = await identity.resolve(request_of(env, actor=ALICE))
        assert same.identity_id == alices
        assert foreign_total(env) == 0

    run(store_dsn, body)


def test_without_the_owners_connection_the_step_waits_and_never_takes_the_instructors(store_dsn: str) -> None:
    async def body(env: Env, _hub: IdentityHub) -> None:
        await env.add_ck(owner=ALICE)
        await primary_of(env, BOB, "bob", "bob-account", 301)
        failed = await refusal(request_of(env))
        assert failed.code == "github_not_connected"
        operation = request_of(env).operation
        assert acting.identity_user(operation) == ALICE
        with pytest.raises(cache.CredentialUnavailable):  # the owner holds no record
            await acting.opened(env.context, operation, "github").__aenter__()
        async with env.pool.connection() as conn:
            assert await acting.cached_version(conn, operation, "github") is None
            assert await acting.primary_record_id(conn, operation) is None

    run(store_dsn, body)


def test_a_choice_of_another_persons_own_account_is_refused_counted_and_logged(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await primary_of(env, ALICE, "alice", "alice-account", 101)
        await env.add_ck(owner=BOB)
        bobs = hub.add(identity_body(login="bob-two", user_id=302), owner=BOB, author="bob")
        failed = await refusal(request_of(env, params={"github_identity": bobs}))
        assert (failed.code, failed.message) == ("identity_forbidden", identity.FORBIDDEN)
        await choose(env.pool, session_choice=bobs)
        assert (await refusal(request_of(env))).message == identity.FORBIDDEN
        await choose(env.pool, task_choice=bobs)
        assert (await refusal(request_of(env, actor=ALICE))).message == identity.FORBIDDEN
        assert foreign_total(env) == 3
        lines = [line for line in env.log().splitlines() if "github_identity_foreign" in line]
        assert [line.rsplit("source=", 1)[1] for line in lines] == ["param", "session", "task"]
        assert all("task_id=task-1 session_id=session-1" in line for line in lines)
        # the record never opens for the task, also not with pre-check data written before the update
        operation = request_of(env).operation
        found = await identities.meta(env.context, bobs)
        assert found is not None
        with pytest.raises(cache.CredentialUnavailable) as closed:
            await acting.opened_identity(env.context, operation, found).__aenter__()
        assert closed.value.reason == "not_owner"
        stale = {"github_identity": bobs, "identity_owner": BOB, "identity_kind": "user", "identity_primary": False}
        with pytest.raises(ops.NotConnected):
            await ops.identity_client(env.context, operation, stale).__aenter__()
        stale_primary = {**stale, "identity_primary": True}
        with pytest.raises(ops.NotConnected):
            await ops.identity_client(env.context, operation, stale_primary).__aenter__()

    run(store_dsn, body)


def test_an_unknown_owner_acts_with_no_identity_whoever_instructs(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await primary_of(env, BOB, "bob", "bob-account", 301)
        asked = len(env.hub.requests)
        failed = await refusal(request_of(env, owner=None))
        assert (failed.code, failed.message) == ("identity_forbidden", identity.OWNER_UNKNOWN)
        assert len(env.hub.requests) == asked
        assert hub.asked == []
        # a turn without a known person (typed text, prompts of several people) acts as the agent of its task (ADR-636)
        assert acting.identity_user(SimpleNamespace(actor_id=None, owner_id=ALICE)) == ALICE
        assert acting.identity_user(SimpleNamespace(actor_id=BOB, owner_id=None)) is None
        with pytest.raises(CheckFailed) as person:
            identity.person(SimpleNamespace(actor_id=BOB, owner_id=None))
        assert person.value.message == identity.OWNER_UNKNOWN

    run(store_dsn, body)


def test_every_refused_use_of_another_persons_record_raises_the_alarm() -> None:
    """The stand-ins of the background reads (the conflict watch, the moved-target check) and of the outcome reads act
    for a task and are counted like every step; an operation that still names itself a person's own read (`own_read`,
    whose path went with its last producer, ADR-1316 P2) is counted as well."""
    context = SimpleNamespace(log=io.StringIO())
    stand_ins = (
        stand_in.Stand(ALICE, RELEASED_WG, task_id="task-1", session_id="session-1"),
        outcomes.Reader(ALICE, RELEASED_WG, task_id="task-1", session_id="session-1"),
    )
    for standing in stand_ins:
        refused = identity.foreign(context, standing, "task")
        assert (refused.code, refused.message) == ("identity_forbidden", identity.FORBIDDEN)
    lines = context.log.getvalue().splitlines()
    assert len(lines) == 2
    assert all("task_id=task-1 session_id=session-1 source=task" in line for line in lines)
    marked = SimpleNamespace(type="github.get_pull_request", id=stand_in.NIL, owner_id=BOB, own_read=True)
    assert identity.foreign(context, marked, "task").message == identity.FORBIDDEN
    assert identity.foreign_total(context, 0) == 3
    refused = identity.foreign(SimpleNamespace(), SimpleNamespace(id="op-1"), "param")  # no log stream: counted only
    assert identity.foreign_total(context, 0) == 3


def test_a_subagent_may_not_be_given_another_persons_own_account(store_dsn: str) -> None:
    async def body(env: Env, hub: IdentityHub) -> None:
        await env.add_ck(owner=BOB)
        await env.add_ck(owner=ALICE)
        bobs = hub.add(identity_body(login="bob-two", user_id=302), owner=BOB, author="bob")
        alices = hub.add(identity_body(login="alice-two", user_id=202), owner=ALICE)
        operation = operation_of(BOB, "subagent.request", owner=ALICE)
        session = session_of(ALICE)
        with pytest.raises(CheckFailed) as failed:
            await register.attribution(env.context, session, operation, {"github_identity": bobs})
        assert failed.value.message == identity.FORBIDDEN
        assert foreign_total(env) == 1
        assert await register.attribution(env.context, session, operation, {"github_identity": alices}) == {
            "github_identity": alices
        }
        # a turn without a known person asks for the owner's account: allowed like any turn of the task (ADR-636)
        nobody = operation_of(None, "subagent.request", owner=ALICE)
        assert await register.attribution(env.context, session, nobody, {"github_identity": alices}) == {
            "github_identity": alices
        }
        unknown = operation_of(BOB, "subagent.request")
        unknown.owner_id = None
        with pytest.raises(CheckFailed) as forbidden:
            await register.attribution(env.context, session, unknown, {"github_identity": alices})
        assert forbidden.value.code == "identity_forbidden"

    run(store_dsn, body)
