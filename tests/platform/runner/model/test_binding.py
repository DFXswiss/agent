"""U-RUN-model (ADR-791, ADR-818 section 11): one model and provider family per session for its whole lifetime -
what the runner does with it. The hub binds a session with its decision and orders only accesses of that family
(`tests/platform/hub/models/test_binding.py`); this device decides nothing about it:

- a bound session is read with the model of its binding as its required model (`sessions.desired.parse`), and the
  hub's binding is kept with the session once (`access.remember`);
- the runner's own check refuses an order of another family than the binding, and a binding to a model of the other
  family ends a start or a resume with `model_not_allowed`;
- a running or paused session served across families - its binding names another family than its access or a model
  of the other family, or its gateway refused a model of another family - fails `model_not_allowed` and its guest
  session is stopped (never an idle session that swallows prompts); one that ended meanwhile is left as it is.

Real starts, resumes and journal handling against the fake guest, the credential hub and a real store."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import access, gateways, usage
from agent_runner.model.catalog import load_catalog
from agent_runner.reconcile import wire
from agent_runner.sessions import events
from agent_runner.sessions.desired import parse

from ..sessions.kit import desired, session_id
from ..sessions.kit import wire as wire_entry
from .fallback_kit import FKit, listed, on_platform, order
from .kit import OPUS
from .test_fallback import controls
from .test_orders import case, give, no_waiting, obeying, started

PLATFORM_MODEL = "deepseek/deepseek-v4.1-flash-1017"
BOUND = "SELECT bound_family, bound_model_id FROM runner.session WHERE id = %s"
BIND = "UPDATE runner.session SET bound_family = %s, bound_model_id = %s WHERE id = %s"


async def bound_row(found: FKit, sid: str) -> tuple[Any, ...]:
    return tuple((await found.env.rows(BOUND, sid))[0])


async def bind(found: FKit, sid: str, family: str, model: str | None = None) -> None:
    """What this device kept of the session's binding."""
    async with found.env.pool.connection() as conn:
        await conn.execute(BIND, (family, model, sid))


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


def test_the_binding_of_the_device_state() -> None:
    item = wire_entry(desired(model_id_pref=OPUS, model_required=True))
    found = parse(item)
    assert (found.bound_family, found.bound_model_id) == (None, None)
    assert (found.model_id_pref, found.model_required) == (OPUS, True)
    assert parse({**item, "binding": None}).bound_family is None
    # a bound session runs the model of its binding as its required model, whatever the entry names
    found = parse({**item, "binding": {"family": "openrouter", "model_id": PLATFORM_MODEL}})
    assert (found.bound_family, found.bound_model_id) == ("openrouter", PLATFORM_MODEL)
    assert (found.model_id_pref, found.model_required) == (PLATFORM_MODEL, True)
    # bound to the family's default: no model, and none is required
    found = parse({**item, "binding": {"family": "claude", "model_id": None}})
    assert (found.bound_family, found.bound_model_id) == ("claude", None)
    assert (found.model_id_pref, found.model_required) == (None, False)
    # without a daemon nothing is kept on this device: the hub's binding is the session's
    assert asyncio.run(access.binding(SimpleNamespace(context=None), found)) == ("claude", None)
    for bad in ("claude", {"family": "other", "model_id": None}, {"family": "claude", "model_id": 7}, {}):
        with pytest.raises(wire.ResponseInvalid):
            parse({**item, "binding": bad})


def test_the_binding_of_the_hub_is_kept_with_the_session_once(store_dsn: str, tmp_path: Path) -> None:
    """`access.remember`: the runner binds nothing itself - it keeps the binding the hub named with the order it
    carried out, and a later one never replaces it (the hub's binding never changes either)."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        # a session the hub has not bound: nothing is kept
        plain = await started(found, 1, order())
        assert await bound_row(found, plain) == (None, None)
        # the hub bound the session with its order
        sid = await started(found, 2, on_platform(), bound_family=access.OPENROUTER, bound_model_id=PLATFORM_MODEL)
        assert await bound_row(found, sid) == (access.OPENROUTER, PLATFORM_MODEL)
        stored = await found.stored(sid)
        assert (stored.model_access, stored.model_id) == ("platform", PLATFORM_MODEL)
        await access.remember(senv, sid, "platform", None, (access.CLAUDE, OPUS))
        assert await bound_row(found, sid) == (access.OPENROUTER, PLATFORM_MODEL)
        # the binding this device kept wins over what an entry names; without one the entry's counts
        assert await access.binding(senv, desired(2, bound_family=access.CLAUDE)) == (
            access.OPENROUTER,
            PLATFORM_MODEL,
        )
        assert await access.binding(senv, desired(1, bound_family=access.CLAUDE)) == (access.CLAUDE, None)
        assert await access.binding(senv, desired(3)) == (None, None)

    case(store_dsn, tmp_path, body)


def test_an_order_of_another_family_than_the_binding_is_refused(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub orders only accesses of the bound family. An order that names another one is refused by the runner's
    own check like any order its catalog does not serve, and no other access is taken in its place."""
    no_waiting(monkeypatch)

    async def body(found: FKit) -> None:
        given = give(found, 1, on_platform(), bound_family=access.CLAUDE)
        report = await found.start(1, **vars(given))
        assert (report.started, report.reason) == (False, "model_access_unavailable")
        assert f"runner.model order_refused session_id={session_id(1)} seq=1 reason=model_not_served" in found.log()
        assert found.credentials() == []

    case(store_dsn, tmp_path, body)


def test_a_binding_to_a_model_of_the_other_family_ends_a_start_and_a_resume(store_dsn: str, tmp_path: Path) -> None:
    """A session bound to a model of the other family (served across families before the binding existed): no access
    of its family can run it. A start fails `model_not_allowed`; so does the resume of a paused one that gets a
    prompt before the renewal checked it, and the failure marks it like every such failure
    (`runner.session.model_crossed`), so no cached checkpoint of it is restored again."""

    async def body(found: FKit) -> None:
        wrong = {"bound_family": access.CLAUDE, "bound_model_id": PLATFORM_MODEL}
        report = await found.start(1, **vars(give(found, 1, order(), **wrong)))
        assert (report.started, report.reason) == (False, "model_not_allowed")
        assert found.credentials() == []
        sid = await started(found, 2, order())
        await found.state(sid, "suspended")
        found.set_desired(obeying(listed(2, order(), **wrong)))
        assert await found.deliverer.resumer.resume(await found.stored(sid)) == "model_not_allowed"
        assert await failed_with(found, sid) == ["model_not_allowed"]
        assert (await found.env.rows("SELECT model_crossed FROM runner.session WHERE id = %s", sid))[0][0] is True

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("state_", ["working", "idle", "suspended"])
def test_a_session_served_across_families_before_the_binding_ends_visibly(
    store_dsn: str, tmp_path: Path, state_: str
) -> None:
    """A session that already ran across families when the binding came (the hub bound it to its access's family and
    its model, a model of the other family): the renewal fails it `model_not_allowed` and stops its guest
    session, also while it is paused."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order())
        await found.state(sid, state_)
        found.set_desired(obeying(listed(1, order(), bound_family=access.CLAUDE, bound_model_id=PLATFORM_MODEL)))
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

    case(store_dsn, tmp_path, body)


def test_a_binding_of_another_family_than_the_access_ends_the_session(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found, 1, order())
        await bind(found, sid, access.OPENROUTER)
        assert await gateways.misbound(found.kit.session_env, await found.stored(sid))
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert await failed_with(found, sid) == ["model_not_allowed"]

    case(store_dsn, tmp_path, body)


def test_a_well_bound_session_and_an_unbound_one_stay(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await started(found, 1, order())
        assert not await gateways.misbound(senv, await found.stored(sid))
        await gateways.refresh_all(senv, set())
        assert (await found.stored(sid)).state == "working"
        await bind(found, sid, access.CLAUDE)
        assert not await gateways.misbound(senv, await found.stored(sid))
        # a model of its own family that this device's catalog does not list is not served across families (a
        # catalog of another release): the running session is not ended
        await bind(found, sid, access.CLAUDE, "claude-unlisted-1")
        assert not await gateways.misbound(senv, await found.stored(sid))
        await gateways.refresh_all(senv, set())
        assert await failed_with(found, sid) == []
        # a paused session that is withdrawn already is not checked again
        await found.state(sid, "suspended")
        access.provisions(found.context).withdrawn.add(sid)
        access.provisions(found.context).refused.add(sid)
        await gateways.check_binding(senv, await found.stored(sid))
        assert await failed_with(found, sid) == []

    case(store_dsn, tmp_path, body)


def test_a_session_that_ended_before_it_is_ended_is_left_as_it_is(store_dsn: str, tmp_path: Path) -> None:
    """`_ended_misbound` reads the session before it fails it; when the session ended meanwhile (stopped by a person),
    no second end is recorded and no guest session is stopped again."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await started(found, 1, order())
        session = await found.stored(sid)
        await bind(found, sid, access.OPENROUTER)
        await found.state(sid, "stopped")
        found.guest.calls.clear()
        await gateways.refresh(senv, session)  # the row read before the stop
        assert await failed_with(found, sid) == []
        assert "stop" not in controls(found, sid)
        assert f"runner.model model_not_allowed session_id={sid}" in found.log()
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_a_store_error_while_ending_a_mis_bound_session_leaves_it_to_the_next_check(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure of a session served across families is not stored (a store error): it is not counted as withdrawn,
    so the next renewal checks it again and ends it, instead of leaving a live session that swallows prompts."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await started(found, 1, order())
        await bind(found, sid, access.OPENROUTER)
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

    case(store_dsn, tmp_path, body)


def test_a_refusal_of_a_model_of_another_family_ends_the_session(store_dsn: str, tmp_path: Path) -> None:
    """The gateway refused the conversation's model of DFX access on a subscription (`400 model_not_allowed`): every
    further turn would end the same way. The record marks the session and the renewal ends it; a refused model of the
    same family that the catalog does not list leaves it as it is, and so does any other status."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await started(found, 1, order())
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

    case(store_dsn, tmp_path, body)


def test_a_refusal_without_a_daemon_or_an_access_marks_nothing() -> None:
    catalog = load_catalog(None)
    session = SimpleNamespace(id=session_id(), model_access="subscription")
    usage._foreign(SimpleNamespace(context=None, catalog=catalog), session, 400, PLATFORM_MODEL)  # type: ignore[arg-type]
    context = SimpleNamespace()
    unresolved = SimpleNamespace(id=session_id(), model_access=None)
    usage._foreign(SimpleNamespace(context=context, catalog=catalog), unresolved, 400, PLATFORM_MODEL)  # type: ignore[arg-type]
    assert access.provisions(context).refused == set()
