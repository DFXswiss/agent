"""U-RUN-model (ADR-081 section 4 point 10, `model.carry`): a conversation continued on an access whose catalog does not
allow the model it last ran names an allowed model explicitly; one that never left its access keeps Claude Code's
default (`null`, no `--model`).

The first test is the flow of task #813: the operator's pool used up -> moved to the platform model -> the pool
released -> the idle, suspended session resumed on the pool. Before the fix the resume sent `model_id: null`, Claude
Code went on with the transcript's platform model and the gateway refused every request."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_runner.model import carry, fallback, limits
from agent_runner.model.catalog import AccessPolicy
from agent_runner.model.limits import EXHAUSTED, Limit
from agent_runner.prompts.resume import RESUMED, Resumer
from agent_runner.sessions import records

from ..sessions.kit import session_id
from .fallback_kit import AT, HOUR, FKit, entry, fallback_kit, state
from .kit import FLASH, OPUS, model_env
from .test_operator import pool_dir

A, B = limits.operator_key("a"), limits.operator_key("b")
SONNET = "claude-sonnet-5-5"
CLAUDE = "0193000c-0000-7000-8000-00000000c1a0"
Body = Callable[[FKit], Awaitable[None]]


def run(dsn: str, tmp_path: Path, body: Body) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, pool_dir(tmp_path), own=False) as found:
            found.set_desired(state(entry(1)))
            await body(found)

    asyncio.run(main())


def created(found: FKit, sid: str) -> dict[str, Any]:
    requests: list[dict[str, Any]] = [
        value for name, value in found.guest.calls if name == "create_session" and value["session_id"] == sid
    ]
    return requests[-1]


async def on_pool(found: FKit) -> str:
    """Session 1 on the operator's pool, with a conversation the guest can resume."""
    sid = session_id(1)
    assert (await found.start(1)).started, found.log()
    assert created(found, sid)["model"] == {"access": "subscription", "model_id": None, "env": {}}
    async with found.env.pool.connection() as conn:
        await records.update(conn, sid, claude_session_id=CLAUDE)
    return sid


async def to_platform(found: FKit, sid: str) -> None:
    """Both files of the pool used up: the running session moves to the platform model (ADR-081 section 4 point 2)."""
    await found.state(sid, "working")
    for key in (A, B):
        await limits.mark(found.context, Limit(key, EXHAUSTED, AT + HOUR, True, AT))
    await fallback.run_once(found.deliverer)
    moved = created(found, sid)
    assert moved["resume_claude_session_id"] == CLAUDE
    assert (moved["model"]["access"], moved["model"]["model_id"]) == ("platform", FLASH)
    assert moved["model"]["env"]["ANTHROPIC_MODEL"] == FLASH
    assert (await found.stored(sid)).model_id == FLASH


async def resume_idle(found: FKit, sid: str) -> dict[str, Any]:
    """The idle session was suspended; the next prompt resumes it."""
    await found.state(sid, "suspended")
    assert await Resumer(found.kit.session_env).resume(await found.stored(sid)) == RESUMED, found.log()
    return created(found, sid)


def test_a_session_back_from_the_platform_model_resumes_on_an_allowed_model(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await on_pool(found)
        await to_platform(found, sid)
        # the pool is free again; the idle session was suspended and its next prompt resumes it on the pool
        await limits.release(found.context, [A, B])
        back = await resume_idle(found, sid)
        assert back["resume_claude_session_id"] == CLAUDE
        # an explicit model the subscription allows, and no platform model environment
        assert back["model"] == {"access": "subscription", "model_id": OPUS, "env": {}}
        stored = await found.stored(sid)
        assert (stored.model_access, stored.model_id) == ("subscription", OPUS)
        carried = f"runner.session model_carried session_id={sid} access=subscription from={FLASH} to={OPUS}"
        assert carried in found.log()
        causes = [a["detail"]["cause"] for a in await found.env.audits() if a["action"] == "session.model_switched"]
        assert causes == ["exhausted", "released"]
        # the hub learns the model with the session's next transition (the resumed agent is ready)
        senv = found.kit.session_env
        async with senv.transaction() as conn:
            assert await records.advance(conn, senv.outbox, sid, "idle", at=senv.at()) is not None
        transitions = [b for b in await found.kit.of_kind("session_transition") if b["session_id"] == sid]
        assert transitions[-1]["model_id"] == OPUS
        # the conversation now runs on that model: the next resume needs no `--model` again
        again = await resume_idle(found, sid)
        assert again["model"] == {"access": "subscription", "model_id": None, "env": {}}
        assert (await found.stored(sid)).model_id is None
        await found.env.sync.pusher.drain()  # the contract-checking hub takes every item

    run(store_dsn, tmp_path, body)


def test_a_session_that_never_left_its_access_keeps_the_default(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await on_pool(found)
        resumed = await resume_idle(found, sid)
        assert resumed["resume_claude_session_id"] == CLAUDE
        assert resumed["model"] == {"access": "subscription", "model_id": None, "env": {}}
        stored = await found.stored(sid)
        assert (stored.model_access, stored.model_id) == ("subscription", None)
        assert "model_carried" not in found.log()

    run(store_dsn, tmp_path, body)


def test_the_model_before_the_pause_and_a_kind_without_models(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await on_pool(found)
        await to_platform(found, sid)
        await limits.release(found.context, [A, B])
        # the session ran on Sonnet on the pool before its pause (the row stays after the pause ended): back to Sonnet
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.model_pause SET from_model = %s WHERE session_id = %s", (SONNET, sid))
        back = await resume_idle(found, sid)
        assert back["model"]["model_id"] == SONNET
        # a catalog whose kind allows no model at all: nothing to name, the request stays as the selection made it
        async with found.env.pool.connection() as conn:
            await records.update(conn, sid, model_id=FLASH)
        policy = senv.catalog.policy("subscription")
        empty = {**senv.catalog.access, "subscription": AccessPolicy(default=None, allowed=())}
        senv.catalog = replace(senv.catalog, access=empty)
        try:
            again = await resume_idle(found, sid)
        finally:
            senv.catalog = replace(senv.catalog, access={**empty, "subscription": policy})
        assert again["model"]["model_id"] is None

    run(store_dsn, tmp_path, body)


def test_the_rule_and_the_notes() -> None:
    allowed = (OPUS, SONNET)
    assert carry.choose(allowed, SONNET, None) == SONNET  # the owner's or task's model first
    assert carry.choose(allowed, FLASH, SONNET) == SONNET  # then the model before the pause
    assert carry.choose(allowed, None, None) == OPUS  # then the kind's first allowed model
    assert carry.choose((), None, None) is None
    assert carry.continues({"resume_claude_session_id": CLAUDE})
    assert carry.continues({"restore": {"claude_session_id": CLAUDE}})
    assert not carry.continues({"resume_claude_session_id": None})
    # a note without a daemon context is dropped; one with a context is taken exactly once
    carry.note(None, session_id(1), FLASH)
    assert carry.taken(None, session_id(1)) == (False, None)

    class Context:
        pass

    context = Context()
    carry.note(context, session_id(1), FLASH)
    carry.note(context, session_id(2), None)
    assert carry.taken(context, session_id(1)) == (True, FLASH)
    assert carry.taken(context, session_id(1)) == (False, None)
    assert carry.taken(context, session_id(2)) == (True, None)
