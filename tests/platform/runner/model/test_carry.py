"""U-RUN-model (ADR-081 section 4 point 10, `model.carry`): a continued conversation whose model is known names a model
its access allows explicitly - the carried one when the access does not allow the last one, the kind's default after a
changed preference, else the same again; one that never left its access keeps the CLI's default (`null`, no
`--model`).

The first test is the flow of task #813: the operator's pool used up -> moved to the platform model -> the pool
released -> the idle, suspended session resumed on the pool. Before the fix the resume sent `model_id: null`, Claude
Code went on with the transcript's platform model and the gateway refused every request."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_runner.model import access, carry, fallback, limits
from agent_runner.model.catalog import AccessPolicy, load_catalog
from agent_runner.model.limits import EXHAUSTED, Limit
from agent_runner.prompts.resume import RESUMED, Resumer, desired_of
from agent_runner.sessions import records
from agent_runner.sessions.start import Starter

from ..sessions.kit import desired, session_id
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
        carried = f"model_named session_id={sid} access=subscription from={FLASH} to={OPUS} reason=carried"
        assert f"runner.session {carried}" in found.log()
        causes = [a["detail"]["cause"] for a in await found.env.audits() if a["action"] == "session.model_switched"]
        assert causes == ["exhausted", "released"]
        # the hub learns the model with the session's next transition (the resumed agent is ready)
        senv = found.kit.session_env
        async with senv.transaction() as conn:
            assert await records.advance(conn, senv.outbox, sid, "idle", at=senv.at()) is not None
        transitions = [b for b in await found.kit.of_kind("session_transition") if b["session_id"] == sid]
        assert transitions[-1]["model_id"] == OPUS
        # the next resume (a wake for a terminal, or an idle suspend before any turn ran on that model: the transcript
        # may still name the platform model) names the model again
        again = await resume_idle(found, sid)
        assert again["model"] == {"access": "subscription", "model_id": OPUS, "env": {}}
        assert (await found.stored(sid)).model_id == OPUS
        assert f"session_id={sid} access=subscription from={OPUS} to={OPUS} reason=kept" in found.log()
        await found.env.sync.pusher.drain()  # the contract-checking hub takes every item

    run(store_dsn, tmp_path, body)


def test_a_session_left_on_a_refused_model_by_the_former_rule_gets_going(store_dsn: str, tmp_path: Path) -> None:
    """The six sessions of 2026-12-08 and #813: their resume back to the pool recorded `model_id` null while their
    transcript still names the platform model. They were paused for model quota, so their next resume names the
    kind's default model."""

    async def body(found: FKit) -> None:
        sid = await on_pool(found)
        await to_platform(found, sid)
        await limits.release(found.context, [A, B])
        async with found.env.pool.connection() as conn:
            await records.update(conn, sid, model_access="subscription", model_id=None)
        back = await resume_idle(found, sid)
        assert back["model"] == {"access": "subscription", "model_id": OPUS, "env": {}}
        assert f"session_id={sid} access=subscription from=None to={OPUS} reason=paused" in found.log()

    run(store_dsn, tmp_path, body)


def test_a_running_session_left_on_a_refused_model_is_switched_at_once(store_dsn: str, tmp_path: Path) -> None:
    """Such a session may still run its agent on the platform model when the fixed runner starts: the deliverer
    suspends it at once when idle, and a prompt that reaches it idle first suspends it (`carry.stuck`), so its resume
    names the model - once: the resume records the model, and the session is no longer stuck."""

    async def body(found: FKit) -> None:
        sid = await on_pool(found)
        await to_platform(found, sid)
        await limits.release(found.context, [A, B])
        async with found.env.pool.connection() as conn:
            await records.update(conn, sid, model_access="subscription", model_id=None, state="idle")
        deliverer = found.deliverer
        # a prompt reaching it idle: switched first; not again while that switch was tried and the session stays idle
        assert await deliverer._switch_target(await found.stored(sid)) == carry.STUCK
        deliverer.switched[sid] = carry.STUCK
        assert await deliverer._switch_target(await found.stored(sid)) is None
        del deliverer.switched[sid]
        # the idle rule: suspended at once, long before the idle time
        await deliverer.suspend_idle()
        assert ("control", (sid, "suspend")) in found.guest.calls
        assert f"model_switch session_id={sid} model={carry.STUCK} at=idle" in found.log()
        back = await resume_idle(found, sid)
        assert back["model"] == {"access": "subscription", "model_id": OPUS, "env": {}}
        await found.state(sid, "idle")
        assert await deliverer._switch_target(await found.stored(sid)) is None

    run(store_dsn, tmp_path, body)


def test_a_session_that_never_left_its_access_keeps_the_default(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await on_pool(found)
        resumed = await resume_idle(found, sid)
        assert resumed["resume_claude_session_id"] == CLAUDE
        assert resumed["model"] == {"access": "subscription", "model_id": None, "env": {}}
        stored = await found.stored(sid)
        assert (stored.model_access, stored.model_id) == ("subscription", None)
        assert "model_named" not in found.log()
        # never paused: not stuck, the idle rule waits its time
        await found.state(sid, "idle")
        assert await found.deliverer._switch_target(await found.stored(sid)) is None
        await found.deliverer.suspend_idle()
        assert ("control", (sid, "suspend")) not in found.guest.calls

    run(store_dsn, tmp_path, body)


def test_a_cleared_task_model_reaches_the_continued_conversation(store_dsn: str, tmp_path: Path) -> None:
    """ADR-641 section 3: a session whose task's model was cleared runs the person's default from its next resume.
    Without `--model` the conversation would stay on the task's model, so the kind's default is named; a resume after
    that, or one whose earlier resolution this daemon does not know (a restart), keeps the model."""

    async def body(found: FKit) -> None:
        sid = session_id(1)
        found.set_desired(state(entry(1, model_id_pref=SONNET, model_required=True)))
        assert (await found.start(1, model_id_pref=SONNET, model_required=True)).started, found.log()
        assert created(found, sid)["model"]["model_id"] == SONNET
        async with found.env.pool.connection() as conn:
            await records.update(conn, sid, claude_session_id=CLAUDE)
        found.set_desired(state(entry(1)))
        # an attempt that resolved the access and fitted its request but failed before the model was recorded (the
        # guest could not be reached): the resolution forgot the earlier preference, the note of the change stays
        senv = found.kit.session_env
        attempt = desired_of(senv, await found.stored(sid))
        choice, _credential = await Starter(senv)._model(attempt)
        request: dict[str, Any] = {"resume_claude_session_id": CLAUDE, "model": {"access": choice.access}}
        assert (await carry.fit(senv, attempt, choice, request)).model_id == OPUS
        cleared = await resume_idle(found, sid)
        assert cleared["model"]["model_id"] == OPUS
        assert f"session_id={sid} access=subscription from={SONNET} to={OPUS} reason=default" in found.log()
        assert (await resume_idle(found, sid))["model"]["model_id"] == OPUS
        # the task's model again, then a restart of the daemon forgets the resolution before the clear
        found.set_desired(state(entry(1, model_id_pref=SONNET, model_required=True)))
        assert (await resume_idle(found, sid))["model"]["model_id"] == SONNET
        found.set_desired(state(entry(1)))
        access.provisions(found.context).models.clear()
        assert (await resume_idle(found, sid))["model"]["model_id"] == SONNET

    run(store_dsn, tmp_path, body)


def test_the_catalog_lists_the_default_model_of_a_kind_first() -> None:
    """05 section 10.5: the first allowed model of a kind whose default is `null` is the model the CLI takes by default
    (observed with the pinned CLI against a stub that records the requested model: a new conversation without
    `--model` asked for this model)."""
    catalog = load_catalog(None)
    for kind in ("subscription", "api_key"):
        assert catalog.policy(kind).default is None
        assert catalog.policy(kind).allowed[0] == OPUS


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
        assert (await resume_idle(found, sid))["model"]["model_id"] == SONNET  # and keeps it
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
    # without a daemon context nothing is kept; with one a note is taken exactly once
    carry.note(None, session_id(1), FLASH)
    carry.before(SimpleNamespace(context=None), desired(1))
    carry.done(SimpleNamespace(context=None), session_id(1))
    assert carry.taken(None, session_id(1)) == (False, None, False)

    class Context:
        pass

    context = Context()
    carry.note(context, session_id(1), FLASH)
    carry.note(context, session_id(2), None)
    assert carry.taken(context, session_id(1)) == (True, FLASH, False)
    assert carry.taken(context, session_id(1)) == (False, None, False)
    assert carry.taken(context, session_id(2)) == (True, None, False)
