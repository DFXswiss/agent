"""U-RUN-model (ADR-791): one model and provider family per session for its whole lifetime.

- The first resolution binds the session to the family of its access (`claude`: the owner's subscription or API key
  and the organization's subscriptions; `openrouter`: DFX access) and to its model (`runner.session.bound_family`,
  `bound_model_id`); every later resolution - a resume, a move after a used-up access, a probe - walks only that
  family and runs that model, whatever the preferences, the fallback settings or the task's consent say.
- The hub's binding (`binding` of the device state) serves a session continued on this device after a failure
  elsewhere; the binding this device stored wins over it.
- A binding to a model of the other family is refused (`model_not_allowed`); one to a model of its own family that
  this device's catalog does not list, and a bound session without an access of its family, wait (a release) or fail
  `model_access_unavailable`.
- A running or paused session served across families - its binding names another family than its access or a model
  of the other family, or its gateway refused a model of another family - fails `model_not_allowed` and its guest
  session is stopped (never an idle session that swallows prompts); one that ended meanwhile is left as it is.

Real starts, resumes and journal handling against the fake guest, the credential hub and a real store."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import access, fallback, gateways, limits, usage
from agent_runner.model.access import AccessRefused, Resolved, Wait
from agent_runner.model.catalog import load_catalog
from agent_runner.reconcile import wire
from agent_runner.sessions import events
from agent_runner.sessions.desired import parse

from ..sessions.kit import desired, session_id
from ..sessions.kit import wire as wire_entry
from .fallback_kit import AT, HOUR, FKit, entry, state
from .kit import ALICE, OPUS, TOKEN
from .test_fallback import controls, mark, run, running
from .test_operator import token

PLATFORM_MODEL = "deepseek/deepseek-v4.1-flash-1017"
KEY = "Bearer test-platform-key-SECRETMARKER-0123456789abcdef"
OWN = limits.own_key(ALICE)
BOUND = "SELECT bound_family, bound_model_id FROM runner.session WHERE id = %s"
BIND = "UPDATE runner.session SET bound_family = %s, bound_model_id = %s WHERE id = %s"
UNBIND = "UPDATE runner.session SET bound_family = NULL, bound_model_id = NULL WHERE id = %s"
"""A session resolved before the binding existed."""


async def started(found: FKit, state_: str = "working", **overrides: Any) -> str:
    """Session 1 started and in `state_`, the guest's calls kept (`test_fallback.running` clears them)."""
    report = await found.start(**overrides)
    assert report.started, found.log()
    await found.state(session_id(), state_)
    return session_id()


async def bound_row(found: FKit, sid: str) -> tuple[Any, ...]:
    return tuple((await found.env.rows(BOUND, sid))[0])


def auth(found: FKit) -> list[str]:
    return [credential["auth_value"] for _sid, credential in found.credentials()]


async def failed_with(found: FKit, sid: str) -> list[str | None]:
    return [
        body.get("reason")
        for body in await found.kit.of_kind("session_transition")
        if body["session_id"] == sid and body["state"] == "failed"
    ]


def test_the_families_of_the_catalog() -> None:
    catalog = load_catalog(None)
    assert access.family_serves(catalog, access.CLAUDE, None)
    assert access.family_serves(catalog, access.CLAUDE, OPUS)
    assert not access.family_serves(catalog, access.CLAUDE, PLATFORM_MODEL)
    assert access.family_serves(catalog, access.OPENROUTER, PLATFORM_MODEL)
    assert not access.family_serves(catalog, access.OPENROUTER, OPUS)
    assert access.foreign(catalog, access.CLAUDE, PLATFORM_MODEL)
    assert access.foreign(catalog, access.OPENROUTER, OPUS)
    assert not access.foreign(catalog, access.CLAUDE, OPUS)
    assert not access.foreign(catalog, access.CLAUDE, "claude-unlisted-1")  # the same family, not in the catalog
    assert not access.foreign(catalog, access.CLAUDE, None)
    assert {access.FAMILY_OF[kind] for kind in ("subscription", "api_key", access.OPERATOR)} == {access.CLAUDE}
    assert access.FAMILY_OF["platform"] == access.OPENROUTER


def test_a_session_on_dfx_access_is_never_served_by_a_subscription_again(store_dsn: str, tmp_path: Path) -> None:
    """The incident of 2026-12-07: a session started on DFX access while the pool was used up. Once the pool has room
    again, neither a resolution nor a probe nor a resume after a pause takes it back to the pool."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        for name in ("a", "b"):
            await mark(found, limits.operator_key(name), AT + HOUR)
        sid = await started(found, "idle")
        assert auth(found) == [KEY]
        stored = await found.stored(sid)
        assert (stored.model_access, stored.model_id) == ("platform", PLATFORM_MODEL)
        assert await bound_row(found, sid) == (access.OPENROUTER, PLATFORM_MODEL)

        # the pool is released: the preference `auto` would take it first
        await limits.release(found.context, [limits.operator_key("a"), limits.operator_key("b")])
        decided = await access.decide(senv, desired())
        assert isinstance(decided, Resolved)
        assert decided.label == "platform"
        assert (await access.resolve(senv, desired())).label == "platform"

        # paused and resumed: still DFX access, still its model
        await found.state(sid, "suspended")
        found.guest.calls.clear()
        assert await found.deliverer.resumer.resume(await found.stored(sid)) == "resumed"
        assert auth(found) == [KEY]
        stored = await found.stored(sid)
        assert (stored.model_access, stored.model_id) == ("platform", PLATFORM_MODEL)
        assert found.pool.bindings == {}
        assert await bound_row(found, sid) == (access.OPENROUTER, PLATFORM_MODEL)

    run(store_dsn, tmp_path, body, own=False)


def test_a_claude_session_is_never_served_by_dfx_access(store_dsn: str) -> None:
    """A session bound to the Claude family whose own subscription is used up: DFX access is allowed by the owner's
    setting and the task's consent, but the session waits for its own family - at a resolution, in a probe and in the
    reconcile step `model_fallback`."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await started(found)
        assert auth(found) == [f"Bearer {TOKEN}"]
        assert await bound_row(found, sid) == (access.CLAUDE, None)
        await mark(found, OWN, AT + HOUR)

        assert await access.decide(senv, desired()) == Wait(AT + HOUR, False)
        resolved = await access.resolve(senv, desired())
        assert (resolved.label, resolved.wait) == ("subscription", Wait(AT + HOUR, False))
        assert resolved.choice.model_id is None

        await fallback.run_once(found.deliverer)
        assert "suspend" in controls(found, sid)
        assert KEY not in auth(found)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.until, pause.dfx_choice) == (datetime.fromtimestamp(AT + HOUR, UTC), False)

    run(store_dsn, None, body, desired_state=state(entry(1, own_to_dfx=True, consent=True)))


def test_the_binding_runs_its_model_whatever_the_preference_says(store_dsn: str) -> None:
    """A session bound to a model of the Claude family runs that model, although the owner's default changed to a
    model of DFX access with the preference `platform`; a session without a model keeps the family default."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found, model_id_pref=OPUS)
        assert await bound_row(found, sid) == (access.CLAUDE, OPUS)
        changed = desired(model_access_pref="platform", model_id_pref=PLATFORM_MODEL)
        resolved = await access.resolve(senv, changed)
        assert (resolved.label, resolved.choice.model_id) == ("subscription", OPUS)
        assert await bound_row(found, sid) == (access.CLAUDE, OPUS)

    run(store_dsn, None, body)


def test_the_hub_binding_serves_a_session_continued_on_this_device(store_dsn: str) -> None:
    """A successor after a failure on another device has no row here yet: the hub's binding (`binding` of the device
    state) decides, although the owner's own subscription has room. Once this device stored the binding, it wins over
    whatever the hub names."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        continued = desired(bound_family=access.OPENROUTER, bound_model_id=PLATFORM_MODEL)
        found.set_desired(state(wire_entry(continued)))
        report = await found.start(bound_family=access.OPENROUTER, bound_model_id=PLATFORM_MODEL)
        assert report.started, found.log()
        assert auth(found) == [KEY]
        assert await bound_row(found, session_id()) == (access.OPENROUTER, PLATFORM_MODEL)

        other = desired(bound_family=access.CLAUDE, bound_model_id=None)
        assert (await access.resolve(senv, other)).label == "platform"

    run(store_dsn, None, body)


def test_a_binding_its_family_does_not_serve_is_refused(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        wrong = desired(bound_family=access.CLAUDE, bound_model_id=PLATFORM_MODEL)
        assert await access.decide(senv, wrong) is None
        with pytest.raises(AccessRefused) as refused:
            await access.resolve(senv, wrong)
        assert refused.value.reason == "model_not_allowed"
        report = await found.start(bound_family=access.CLAUDE, bound_model_id=PLATFORM_MODEL)
        assert (report.started, report.reason) == (False, "model_not_allowed")

    run(store_dsn, None, body)


def test_a_mis_bound_session_that_fails_at_its_resume_is_marked(store_dsn: str) -> None:
    """A paused session bound to a model of the other family (served across families before the binding) gets a
    prompt before the renewal checked it: its resume fails `model_not_allowed`, and the failure marks it like every
    such failure (`runner.session.model_crossed`), so no cached checkpoint of it is restored again."""

    async def body(found: FKit) -> None:
        sid = await running(found, state_="suspended")
        async with found.env.pool.connection() as conn:
            await conn.execute(BIND, (access.CLAUDE, PLATFORM_MODEL, sid))
        assert await found.deliverer.resumer.resume(await found.stored(sid)) == "model_not_allowed"
        assert await failed_with(found, sid) == ["model_not_allowed"]
        assert (await found.env.rows("SELECT model_crossed FROM runner.session WHERE id = %s", sid))[0][0] is True

    run(store_dsn, None, body)


def test_a_bound_session_without_an_access_of_its_family_fails_with_its_reason(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        senv.platform_key = lambda _org: None
        bound = desired(bound_family=access.OPENROUTER, bound_model_id=PLATFORM_MODEL)
        with pytest.raises(AccessRefused) as refused:
            await access.resolve(senv, bound)
        assert refused.value.reason == "model_access_unavailable"
        probe = await access.walk(senv, bound, probe=True)
        assert (probe.found, probe.releases, probe.fitting) == (None, [], ["platform"])

    run(store_dsn, None, body)


@pytest.mark.parametrize("state_", ["working", "idle", "suspended"])
def test_a_session_served_across_families_before_the_binding_ends_visibly(store_dsn: str, state_: str) -> None:
    """A session that already ran across families when the binding came (the hub bound it to its access's family and
    its model, a model of the other family): the renewal fails it `model_not_allowed` and stops its guest
    session, also while it is paused."""

    async def body(found: FKit) -> None:
        sid = await running(found, state_=state_)
        async with found.env.pool.connection() as conn:
            await conn.execute(UNBIND, (sid,))
        found.set_desired(state(entry(1, bound_family=access.CLAUDE, bound_model_id=PLATFORM_MODEL)))
        await gateways.refresh_all(found.kit.session_env, set())
        assert (await found.stored(sid)).state == "failed"
        assert await failed_with(found, sid) == ["model_not_allowed"]
        assert "stop" in controls(found, sid)
        assert f"runner.model model_not_allowed session_id={sid} access=subscription" in found.log()
        # marked: no cached checkpoint of it is ever restored (`contexts.restore`)
        assert (await found.env.rows("SELECT model_crossed FROM runner.session WHERE id = %s", sid))[0][0] is True
        # withdrawn: the next run leaves it alone
        await gateways.refresh_all(found.kit.session_env, set())
        assert await failed_with(found, sid) == ["model_not_allowed"]

    run(store_dsn, None, body)


def test_a_binding_of_another_family_than_the_access_ends_the_session(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = 'openrouter' WHERE id = %s", (sid,))
        assert await gateways.misbound(found.kit.session_env, await found.stored(sid))
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert await failed_with(found, sid) == ["model_not_allowed"]

    run(store_dsn, None, body)


def test_a_well_bound_session_and_an_unbound_one_stay(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        await gateways.refresh_all(senv, set())
        assert (await found.stored(sid)).state == "working"
        async with found.env.pool.connection() as conn:
            await conn.execute(UNBIND, (sid,))
        assert not await gateways.misbound(senv, await found.stored(sid))
        # a paused session that is withdrawn already is not checked again
        await found.state(sid, "suspended")
        access.provisions(found.context).withdrawn.add(sid)
        access.provisions(found.context).refused.add(sid)
        await gateways.check_binding(senv, await found.stored(sid))
        assert await failed_with(found, sid) == []

    run(store_dsn, None, body)


def test_a_model_of_its_own_family_the_catalog_does_not_list_is_not_served_across_families(store_dsn: str) -> None:
    """A binding to a model of the session's own family that this device's catalog does not list (a catalog of another
    release): the running session is not ended, and a resolution finds no access for the required model instead of
    refusing it as served across families."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        async with found.env.pool.connection() as conn:
            await conn.execute(BIND, (access.CLAUDE, "claude-unlisted-1", sid))
        assert not await gateways.misbound(senv, await found.stored(sid))
        await gateways.refresh_all(senv, set())
        assert await failed_with(found, sid) == []
        with pytest.raises(AccessRefused) as refused:
            await access.resolve(senv, desired())
        assert refused.value.reason == "model_access_unavailable"

    run(store_dsn, None, body)


def test_a_session_that_ended_before_it_is_ended_is_left_as_it_is(store_dsn: str) -> None:
    """`_ended_misbound` reads the session before it fails it; when the session ended meanwhile (stopped by a person),
    no second end is recorded and no guest session is stopped again."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        session = await found.stored(sid)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = 'openrouter' WHERE id = %s", (sid,))
        await found.state(sid, "stopped")
        await gateways.refresh(senv, session)  # the row read before the stop
        assert await failed_with(found, sid) == []
        assert "stop" not in controls(found, sid)
        assert f"runner.model model_not_allowed session_id={sid}" in found.log()
        assert sid in access.provisions(found.context).withdrawn

    run(store_dsn, None, body)


def test_a_store_error_while_ending_a_mis_bound_session_leaves_it_to_the_next_check(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure of a session served across families is not stored (a store error): it is not counted as withdrawn,
    so the next renewal checks it again and ends it, instead of leaving a live session that swallows prompts."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = 'openrouter' WHERE id = %s", (sid,))
        calls: list[tuple[Any, ...]] = []

        async def flaky(*args: Any, **kwargs: Any) -> Any:
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("store unavailable")
            return await events.fail(*args, **kwargs)

        monkeypatch.setattr(gateways, "fail", flaky)  # the name `_ended_misbound` calls
        await gateways.refresh_all(senv, set())
        assert f"runner.model refresh_failed session_id={sid} error=RuntimeError" in found.log()
        assert sid not in access.provisions(found.context).withdrawn
        assert (await found.stored(sid)).state == "working"
        await gateways.refresh_all(senv, set())
        assert await failed_with(found, sid) == ["model_not_allowed"]
        assert sid in access.provisions(found.context).withdrawn

    run(store_dsn, None, body)


def test_a_refusal_of_a_model_of_another_family_ends_the_session(store_dsn: str) -> None:
    """The gateway refused the conversation's model of DFX access on a subscription (`400 model_not_allowed`): every
    further turn would end the same way. The record marks the session and the renewal ends it; a refused model of the
    same family that the catalog does not list leaves it as it is, and so does any other status."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        found.emit(400, sid, model="claude-unlisted-1")
        found.emit(500, sid, model=PLATFORM_MODEL)
        await found.consume()
        assert sid not in access.provisions(found.context).refused
        found.emit(usage.REFUSED_MODEL, sid, model=PLATFORM_MODEL)
        await found.consume()
        assert sid in access.provisions(found.context).refused
        assert f"runner.model model_foreign session_id={sid} access=subscription model={PLATFORM_MODEL}" in found.log()
        await gateways.refresh_all(senv, set())
        assert await failed_with(found, sid) == ["model_not_allowed"]
        assert "stop" in controls(found, sid)
        # an ended session leaves the marks
        await gateways.refresh_all(senv, set())
        assert sid not in access.provisions(found.context).refused

    run(store_dsn, None, body)


def test_a_refusal_without_a_daemon_or_an_access_marks_nothing() -> None:
    catalog = load_catalog(None)
    session = SimpleNamespace(id=session_id(), model_access="subscription")
    usage._foreign(SimpleNamespace(context=None, catalog=catalog), session, 400, PLATFORM_MODEL)  # type: ignore[arg-type]
    context = SimpleNamespace()
    unresolved = SimpleNamespace(id=session_id(), model_access=None)
    usage._foreign(SimpleNamespace(context=context, catalog=catalog), unresolved, 400, PLATFORM_MODEL)  # type: ignore[arg-type]
    assert access.provisions(context).refused == set()


def test_the_binding_of_the_device_state() -> None:
    item = wire_entry(desired())
    assert (parse(item).bound_family, parse(item).bound_model_id) == (None, None)
    assert parse({**item, "binding": None}).bound_family is None
    found = parse({**item, "binding": {"family": "openrouter", "model_id": PLATFORM_MODEL}})
    assert (found.bound_family, found.bound_model_id) == ("openrouter", PLATFORM_MODEL)
    found = parse({**item, "binding": {"family": "claude", "model_id": None}})
    assert (found.bound_family, found.bound_model_id) == ("claude", None)
    for bad in ("claude", {"family": "other", "model_id": None}, {"family": "claude", "model_id": 7}, {}):
        with pytest.raises(wire.ResponseInvalid):
            parse({**item, "binding": bad})


def test_a_resolution_stores_the_binding_once(store_dsn: str, tmp_path: Path) -> None:
    """`_remember`: the first resolution binds; a later one of the same family keeps the binding (a move inside the
    family to another entry of the pool changes the access, never the binding)."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await started(found, model_id_pref=OPUS)
        assert await bound_row(found, sid) == (access.CLAUDE, OPUS)
        assert found.pool.bindings == {sid: "a"}
        await mark(found, limits.operator_key("a"), AT + HOUR)
        moved = await access.resolve(senv, replace(desired(), model_id_pref=None))
        assert (moved.label, moved.key, moved.choice.model_id) == (
            access.OPERATOR,
            limits.operator_key("b"),
            OPUS,
        )
        assert auth(found)[-1] == f"Bearer {token(1)}"  # the resolution provisions nothing itself
        assert await bound_row(found, sid) == (access.CLAUDE, OPUS)

    run(store_dsn, tmp_path, body, own=False)
