"""U-RUN-github: the agent of a session acts as the agent of its task (KONZEPT E-71, ADR-636; before HOT-14, ADR-070;
05-runner.md section 12 step 3). A personal connection is the task owner's, used only where the owner released it, and
never the connection of the person who started the turn.

The class, not the single case:

- **One place** (`credentials/acting.py`): no module of the runner opens a personal credential kind for an operation
  anywhere else and no GitHub or operation module reads the session's owner itself (an AST scan of the source), and
  every registered `github.*` pre-check and executor refuses an operation of a session without a known task owner
  without a single GitHub request.
- **Against the GitHub double** (the scenario of the package): alice owns the task; bob (connected, write access)
  gives the instruction of the turn and asks for a GitHub operation while alice is not connected -> held, the `waiting`
  card names alice, GitHub sees no request at all (bob's token is never used); alice connects -> the operation runs
  with alice's token. A turn of nobody known (a typed turn, prompts of two people) and a continuation of the platform
  act with alice's token too; alice's own connection that is not released to the workgroup acts for no task.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agent_runner
from agent_runner.credentials import acting, cache
from agent_runner.crypto.ids import uuid7
from agent_runner.github import identity
from agent_runner.github.client import GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed, PrecheckRequest
from agent_runner.operations.pipeline import install
from agent_runner.operations.settings import DEFAULTS
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key

from ..credentials.continued import continued_request
from ..credentials.kit import ALICE, BOB, CLIENT_ID, RELEASED_WG, Env, ck, github_body, make_record, pid
from ..operations.kit import OKit, setup
from ..reconcile.rig import Rig, standard_world
from .conftest import OTHER_TOKEN, REPO, TOKEN, GitHub, seed
from .test_executors import with_env

SOURCE = Path(agent_runner.__file__).parent
ONE_PLACE = SOURCE / "credentials" / "acting.py"
OPENERS = frozenset({"opened", "cached", "fetch"})
"""Functions of `credentials.cache` that read a credential of an owner."""
OWNER_READERS = ("github", "operations")
"""Areas that act for an operation: they never read the session's owner themselves (`acting.identity_user` and
`acting.task_owner` decide, ADR-636)."""
REFUSED = frozenset({"identity_forbidden", "github_not_connected"})
"""A step without a task owner: the resolution's `OWNER_UNKNOWN`, or no connection for `github.request_connection`."""
OTHER_WG = pid("a/wg/elsewhere")
HARNESS = SOURCE / "sessions" / "harness.py"
"""The session's harness line names the login of the task owner's connection at the start (a fact for the agent, no
token is used and no operation reads it); the only reader of a personal kind outside the one place."""


def _kind_literals(call: ast.Call) -> set[str]:
    values = [*call.args, *(keyword.value for keyword in call.keywords)]
    return {value.value for value in values if isinstance(value, ast.Constant) and isinstance(value.value, str)}


def _called(call: ast.Call) -> str | None:
    """The called function's name; None for the one place itself (`acting.opened`)."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return None if isinstance(func.value, ast.Name) and func.value.id == "acting" else func.attr
    return func.id if isinstance(func, ast.Name) else None


def test_only_the_one_place_opens_a_personal_connection() -> None:
    assert frozenset({"github"}) == acting.PERSONAL_KINDS
    found: list[str] = []
    for path in sorted(SOURCE.rglob("*.py")):
        if path in (ONE_PLACE, HARNESS) or "crypto" in path.relative_to(SOURCE).parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if isinstance(node, ast.Call) and _called(node) in OPENERS and _kind_literals(node) & acting.PERSONAL_KINDS:
                found.append(f"{path.relative_to(SOURCE)}:{node.lineno}")
    assert found == []
    harness = [
        node.lineno
        for node in ast.walk(ast.parse(HARNESS.read_text()))
        if isinstance(node, ast.Call) and _called(node) in OPENERS and _kind_literals(node) & acting.PERSONAL_KINDS
    ]
    assert len(harness) == 2  # cached + opened of the login for the harness line, nothing else


def test_no_github_or_operation_module_reads_the_session_owner() -> None:
    found: list[str] = []
    for area in OWNER_READERS:
        for path in sorted((SOURCE / area).rglob("*.py")):
            source = path.read_text()
            for node in ast.walk(ast.parse(source, str(path))):
                if isinstance(node, ast.Attribute) and node.attr == "owner_id":
                    found.append(f"{path.relative_to(SOURCE)}:{node.lineno}")
                if isinstance(node, ast.Name) and node.id == "owner_client":
                    found.append(f"{path.relative_to(SOURCE)}:{node.lineno}")
    assert found == []


def _operation(op_type: str, actor: str | None, owner: str | None = ALICE) -> Any:
    """An operation of `owner`'s task (default alice) in the test workgroup, from a turn of `actor`."""
    return SimpleNamespace(id=uuid7(), type=op_type, actor_id=actor, owner_id=owner, wg_id=RELEASED_WG, params={})


PARAMS: dict[str, Any] = {
    "repo": REPO,
    "number": 1,
    "branch": "work",
    "from": "main",
    "head": "work",
    "base": "main",
    "title": "T",
    "body": "B.",
    "message": "M.",
    "ref": "main",
    "commit_sha": "a" * 40,
    "state": "open",
}


def test_every_github_type_refuses_an_operation_without_a_task_owner(store_dsn: str, github: GitHub) -> None:
    """Alice is connected; the operation's session names no task owner (and its turn bob): every pre-check and every
    executor refuses it and GitHub sees no request - neither alice's token nor bob's is ever sent."""

    async def body(env: Env) -> None:
        settings = type(DEFAULTS)(repositories=frozenset({REPO}), protected_branches=(), pr_draft_default=True)
        assert set(EXECUTORS) == set(PRECHECKS)
        assert all(op_type.startswith("github.") and acting.needs(op_type) == "github" for op_type in EXECUTORS)
        owner_session = SimpleNamespace(id=uuid7(), owner_id=ALICE, vm_id=None, task_id=uuid7(), depth=0)
        for op_type in sorted(EXECUTORS):
            operation = _operation(op_type, BOB, owner=None)
            request = PrecheckRequest(env.context, operation, owner_session, settings, PARAMS)  # type: ignore[arg-type]
            with pytest.raises(CheckFailed) as refused:
                await PRECHECKS[op_type](request)
            assert refused.value.code in REFUSED, op_type
            ctx = OperationContext(env.context, operation, owner_session, PARAMS, {}, 1, None)  # type: ignore[arg-type]
            with pytest.raises(OperationFailed) as failed:
                await EXECUTORS[op_type](ctx)
            assert failed.value.code in REFUSED, op_type
        assert github.journal() == []

    with_env(store_dsn, github, body)


def test_the_one_place_opens_only_the_task_owners_released_kind(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        with pytest.raises(ValueError, match="personal connection"):
            async with acting.opened(env.context, _operation("task.set_title", ALICE), "github"):
                pass
        with pytest.raises(ValueError, match="personal connection"):
            async with acting.opened(env.context, _operation("github.comment", ALICE), "claude"):
                pass
        with pytest.raises(cache.CredentialUnavailable) as missing:
            async with acting.opened(env.context, _operation("github.comment", ALICE, owner=None), "github"):
                pass
        assert missing.value.reason == "no_owner"
        # alice's task: alice's released token, whoever started the turn (alice, bob, nobody known)
        for actor in (ALICE, BOB, None):
            async with acting.opened(env.context, _operation("github.comment", actor), "github") as found:
                assert found["token"] == TOKEN
        # another workgroup than the release names: nothing opens
        elsewhere = SimpleNamespace(**{**vars(_operation("github.comment", ALICE)), "wg_id": OTHER_WG})
        with pytest.raises(cache.CredentialUnavailable) as unreleased:
            async with acting.opened(env.context, elsewhere, "github"):
                pass
        assert unreleased.value.reason == acting.NOT_RELEASED_REASON
        assert acting.released({"use": {"wgs": [RELEASED_WG]}}, RELEASED_WG)
        assert not acting.released({"use": {"wgs": [RELEASED_WG]}}, None)
        assert not acting.released({"use": "all"}, RELEASED_WG)
        assert not acting.released({}, RELEASED_WG)
        async with session(env.pool) as conn:
            assert await acting.cached_version(conn, _operation("github.comment", BOB), "github") == 1
            assert await acting.cached_version(conn, _operation("github.comment", BOB, owner=BOB), "github") is None
            assert await acting.cached_version(conn, _operation("github.comment", None, owner=None), "github") is None
            assert await acting.primary_record_id(conn, _operation("github.comment", None, owner=None)) is None
        assert acting.needs("task.set_title") is None
        assert acting.task_owner(SimpleNamespace(owner_id=ALICE)) == ALICE

    with_env(store_dsn, github, body)


# -- the scenario against the GitHub double ---------------------------------------------------------------------------


def two_people(dsn: str, github: GitHub, body: Callable[[OKit, dict[str, Any]], Awaitable[None]]) -> None:
    """A pipeline in the daemon context, the `CK` of alice and bob on the device; the hub serves the `github` records
    put into the returned mapping (by owner, `404` while absent). Alice is the task owner."""

    async def main() -> None:
        async with Rig(dsn).env(standard_world()) as env:
            env.context.config.github_client_id = CLIENT_ID
            env.context.config.github_api_url = github.url
            env.context.config.github_web_url = github.url
            env.context.github_options = GitHubOptions(wall=github.clock)
            found = await setup(env, executors=EXECUTORS, prechecks=PRECHECKS)
            await found.settings([REPO])
            async with session(env.pool) as conn:
                for owner in (ALICE, BOB):
                    await store_scope_key(conn, env.sync.storage_key, ("cred", owner, 1), ck(owner), source="wrap")
            install(env.context, found.pipeline)
            served: dict[str, Any] = {}
            original = env.hub.route

            def route(method: str, target: str, data: Any) -> tuple[int, dict[str, Any]]:
                for owner in (ALICE, BOB):
                    if (method, target) == ("GET", f"/v1/device/credentials/{owner}/github"):
                        return (200, {"record": served[owner]}) if owner in served else (404, {"error": "not_found"})
                return original(method, target, data)

            env.hub.route = route  # type: ignore[method-assign,assignment]
            await body(found, served)

    asyncio.run(main())
    assert github.failures() == []


async def connect(
    kit: OKit,
    served: dict[str, Any],
    owner: str,
    *,
    released: tuple[str, ...] | None = (RELEASED_WG,),
    version: int = 1,
) -> None:
    """`owner` connected GitHub (released to the test workgroup unless `released` says otherwise, ADR-636): the hub
    holds the record and the device fetches it (hint `credentials`)."""
    if owner == ALICE:
        served[owner] = make_record(github_body(token=TOKEN, released=released), version=version)
    else:
        served[owner] = make_record(
            github_body(token=OTHER_TOKEN, login="other-user", released=released),
            owner=BOB,
            author="bob",
            key=ck(BOB),
            version=version,
        )
    await cache.fetch(kit.env.context, owner, "github")


def callers(github: GitHub) -> list[str]:
    """Whose token each GitHub request carried (the double's journal redacts tokens to their length)."""
    lengths = {f"Bearer <redacted {len(TOKEN)} chars>": "alice", f"Bearer <redacted {len(OTHER_TOKEN)} chars>": "bob"}
    assert len(TOKEN) != len(OTHER_TOKEN)
    found = []
    for record in github.double.journal.records():
        headers = {name.lower(): value for name, value in record["headers"].items()}
        found.append(lengths.get(headers.get("authorization", ""), "nobody"))
    return found


async def results(kit: OKit) -> list[tuple[str, str | None]]:
    """`(operation_id, connection_of)` of every `operation.result` event in the outbox."""
    bodies = [item["body"] for kind, item in await kit.outbox() if kind == "event"]
    return [(body["operation_id"], body.get("connection_of")) for body in bodies if "status" in body]


async def turn(kit: OKit, sid: str, actor: str | None) -> None:
    async with kit.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET turn_actor = %s, turn_open = true WHERE id = %s", (actor, sid))


def test_a_shared_task_acts_with_the_github_of_its_owner_whoever_gave_the_instruction(
    store_dsn: str, start_github: Callable[..., GitHub]
) -> None:
    """KONZEPT E-71: bob (connected, his account reaches the repository) instructs alice's task while alice is not
    connected: the step waits for alice - the card names her - and GitHub never sees bob's token; once alice connects
    (released to the workgroup) it runs with hers; the audit keeps bob as the person of the turn."""
    world = seed()
    world["installations"][0]["users"].append("other-user")  # bob's account reaches the repository too
    github = start_github(world=world)

    async def body(kit: OKit, served: dict[str, Any]) -> None:
        await connect(kit, served, BOB)
        sid = await kit.session(actor=BOB)  # alice's task, bob wrote the prompt of this turn
        op_id = await kit.request(sid, "github.comment", {"repo": REPO, "number": 1, "body": "From bob."})
        await kit.pipeline.process(op_id)
        held = await kit.op(op_id)
        assert (held.state, held.held, held.actor_id, held.owner_id) == ("received", True, BOB, ALICE)
        (card,) = [item["body"] for kind, item in await kit.outbox() if kind == "event"]
        assert (card["waiting_for"], card["for_user"]) == ("github_connection", ALICE)
        assert github.journal() == []  # never a request with bob's token
        await connect(kit, served, ALICE)
        await kit.pipeline.process(op_id)
        done = await kit.op(op_id)
        assert done.state == "succeeded"
        assert callers(github) == [
            "alice",
            "alice",
            "alice",
        ]  # the account check (KOR-47), the access check, the comment
        comments = [c for c in github.repo()["comments"] if c["body"] == "From bob."]
        assert [c["user"] for c in comments] == ["octo-user"]
        assert await results(kit) == [(op_id, ALICE)]  # the task's record names whose connection was used
        assert kit.hub.requests[-1]["triggered_by"] == BOB  # the audit names the person of the turn
        assert any(f"held operation_id={op_id}" in line for line in kit.lines)

    two_people(store_dsn, github, body)


def test_a_continuation_of_the_platform_acts_with_the_github_of_the_task_owner(
    store_dsn: str, start_github: Callable[..., GitHub]
) -> None:
    """HOT-28 with ADR-636: bob instructs a turn in alice's task; the platform interrupts it and continues it with its
    own prompt. The `github.*` step after the continuation names bob in the audit and runs with alice's token."""
    world = seed()
    world["installations"][0]["users"].append("other-user")
    github = start_github(world=world)

    async def body(kit: OKit, served: dict[str, Any]) -> None:
        await connect(kit, served, ALICE)
        await connect(kit, served, BOB)
        sid = await kit.session(actor=BOB)
        prompt_id = uuid7()
        async with kit.env.pool.connection() as conn:
            # what the pause recorded for bob's interrupted turn, stored with the platform's continuation
            await acting.continuation(conn, session_id=sid, prompt_id=prompt_id, actor_id=BOB, cause="model")
        requested = await continued_request(kit.kit.session_env, await kit.vm(), sid, prompt_id)
        await kit.pipeline.process(requested.id)
        done = await kit.op(requested.id)
        assert (done.state, done.actor_id) == ("succeeded", BOB)
        assert callers(github) == ["alice", "alice", "alice"]  # the account check, the access check, the comment
        comments = [c for c in github.repo()["comments"] if c["body"] == "Continued."]
        assert [c["user"] for c in comments] == ["octo-user"]
        assert await results(kit) == [(requested.id, ALICE)]

    two_people(store_dsn, github, body)


def test_a_turn_of_nobody_known_acts_with_the_github_of_the_task_owner(store_dsn: str, github: GitHub) -> None:
    """A typed turn with no single writer attached, or prompts of two people in one turn: no person is named, and the
    step acts with the task owner's released connection like any other (KONZEPT E-71: never "for nobody")."""

    async def body(kit: OKit, served: dict[str, Any]) -> None:
        await connect(kit, served, ALICE)
        await connect(kit, served, BOB)
        sid = await kit.session(actor=None)
        op = await kit.run(sid, "github.comment", {"repo": REPO, "number": 1, "body": "Whose?"})
        assert (op.state, op.actor_id) == ("succeeded", None)
        assert await results(kit) == [(op.id, ALICE)]
        assert "triggered_by" not in kit.hub.requests[-1]  # nobody to name in the audit
        assert callers(github) == ["alice", "alice", "alice"]

    two_people(store_dsn, github, body)


def test_the_owners_own_connection_acts_only_where_it_is_released(store_dsn: str, github: GitHub) -> None:
    """KONZEPT E-71 point 1B: alice's connection released to another workgroup acts for no task here - the step is
    refused with the remedy, is not held and sends nothing to GitHub; released to this workgroup it acts."""

    async def body(kit: OKit, served: dict[str, Any]) -> None:
        await connect(kit, served, ALICE, released=(OTHER_WG,))
        sid = await kit.session(actor=BOB)
        kit.hub.decisions.append({"state": "rejected", "error_code": "identity_unavailable"})
        op = await kit.run(sid, "github.comment", {"repo": REPO, "number": 1, "body": "Not yet."})
        assert (op.state, op.held_until) == ("rejected", None)
        assert op.answer is not None
        assert op.answer["error"] == {"code": "identity_unavailable", "message": acting.NOT_RELEASED}
        assert github.journal() == []
        await connect(kit, served, ALICE, version=2)  # alice releases it to this workgroup
        released = await kit.run(sid, "github.comment", {"repo": REPO, "number": 1, "body": "Now."})
        assert released.state == "succeeded", released.answer
        assert callers(github) == ["alice", "alice", "alice"]

    two_people(store_dsn, github, body)


def test_a_session_without_a_known_owner_is_refused_and_never_held(store_dsn: str, github: GitHub) -> None:
    """ADR-628: the owner names the only identities a step may use; a session row without one refuses the step at
    once (`OWNER_UNKNOWN`) and never holds it for anybody."""

    async def body(kit: OKit, served: dict[str, Any]) -> None:
        await connect(kit, served, ALICE)
        await connect(kit, served, BOB)
        sid = await kit.session(actor=BOB)
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET credential_owner = NULL WHERE id = %s", (sid,))
        kit.hub.decisions.append({"state": "rejected", "error_code": "identity_forbidden"})
        op = await kit.run(sid, "github.comment", {"repo": REPO, "number": 1, "body": "Whose?"})
        assert (op.state, op.held_until, op.actor_id) == ("rejected", None, BOB)
        assert op.answer is not None
        assert op.answer["error"] == {"code": "identity_forbidden", "message": identity.OWNER_UNKNOWN}
        bodies = [item["body"] for kind, item in await kit.outbox() if kind == "event"]
        assert [body for body in bodies if body.get("state") == "waiting"] == []
        assert github.journal() == []
        assert any(f"no_task_owner operation_id={op.id}" in line for line in kit.lines)

    two_people(store_dsn, github, body)
