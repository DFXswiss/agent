"""U-RUN-model (ADR-081 section 5): a resume reports a switch of the model access only when the session really moved.

- A session on the operator's pool is paused (suspended: the renewal drops its binding, it is no longer live), the
  daemon restarts (nothing held in memory) and the session is resumed: it runs on the pool again, no
  `access_switched` line and no `session.model_switched` audit - also when its owner keeps an own Claude subscription
  record that is only measured (a further subscription's body), which counts as no own subscription at all.
- A session on the pool that really moves after a pause and a restart (the pool used up, to the owner's own
  subscription that was released meanwhile) reports the switch with the cause `exhausted`; one whose pool is used up
  and that has no other access of its family waits on the pool - it never moves to `platform` (ADR-791).
- A session whose former access is not known (`subscription` without a stored label and without a binding) reports no
  switch either.

Real session starts and resumes against the fake guest over the credential hub and a real store."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.model import access, exhaustion, fallback, gateways, limits, operator, pauses
from agent_runner.model.limits import EXHAUSTED, Limit
from agent_runner.prompts.deliver import Deliverer, install
from agent_runner.sessions.records import time_text

from ..credentials.kit import make_record
from ..sessions.kit import desired, session_id
from .fallback_kit import AT, HOUR, T0, FKit, entry, state
from .kit import ALICE, TOKEN, store_record
from .test_fallback import controls, run, running
from .test_operator import token

MEASURE = {"pool": False, "orgs": []}
BINDINGS = "SELECT session_id::text, file_name FROM runner.operator_binding"
LABEL = "SELECT model_label FROM runner.session WHERE id = %s"
KEY = "SELECT model_key FROM runner.session WHERE id = %s"


async def switched(found: FKit) -> list[dict[str, Any]]:
    return [item["detail"] for item in await found.env.audits() if item["action"] == "session.model_switched"]


async def label(found: FKit, sid: str) -> str | None:
    rows = await found.env.rows(LABEL, sid)
    return None if not rows else rows[0][0]


def restart(found: FKit) -> Deliverer:
    """The daemon restarts: no pool, no provisioning, no model pause held in memory; a new deliverer."""
    for attribute in (operator.ATTRIBUTE, access.ATTRIBUTE, pauses.ATTRIBUTE):
        setattr(found.context, attribute, None)
    return install(found.context, Deliverer(found.kit.session_env, idle_seconds=3600.0))


@pytest.mark.parametrize(("own_to_dfx", "renewed"), [(False, True), (True, True), (False, False)])
def test_a_session_on_the_pool_paused_and_resumed_after_a_restart_reports_no_switch(
    store_dsn: str, tmp_path: Path, own_to_dfx: bool, renewed: bool
) -> None:
    """`renewed`: a renewal ran while the session was paused and dropped its binding; without it the binding is still
    in the store when the daemon restarts (the restart alone)."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        # the owner's own record is a further subscription that is only measured
        store_record(found.env, "claude_subscription", {"token": TOKEN, "name": "Viewed", "use": MEASURE})
        sid = await running(found, state_="idle")
        assert found.pool.bindings == {sid: "a"}
        assert await label(found, sid) == access.OPERATOR

        # paused: suspended; a renewal drops its binding (the session is no longer live)
        await found.state(sid, "suspended")
        if renewed:
            await gateways.refresh_all(senv, set())
        assert [tuple(row) for row in await found.env.rows(BINDINGS)] == ([] if renewed else [(sid, "a")])

        # the daemon restarts, then the session is resumed
        deliverer = restart(found)
        found.guest.calls.clear()
        assert await deliverer.resumer.resume(await found.stored(sid)) == "resumed"

        assert "create_session" in found.guest.names()
        # on the pool again; with its old binding still counted the choice takes the other file (no switch either)
        file, n = ("a", 1) if renewed else ("b", 2)
        assert [credential["auth_value"] for _sid, credential in found.credentials()] == [f"Bearer {token(n)}"]
        assert [tuple(row) for row in await found.env.rows(BINDINGS)] == [(sid, file)]
        assert await label(found, sid) == access.OPERATOR
        assert (await found.stored(sid)).model_access == "subscription"
        assert "access_switched" not in found.log()
        assert "credential_unusable" not in found.log()  # the measured record is no own subscription
        assert await switched(found) == []
        await found.env.sync.pusher.drain()

    # without the owner's setting the pool is no crossing either: the measured record is no own subscription
    run(store_dsn, tmp_path, body, own=False, desired_state=state(entry(1, own_to_dfx=own_to_dfx)))


def test_a_session_on_a_used_up_pool_resumed_after_a_pause_and_a_restart_stays_in_its_family(
    store_dsn: str, tmp_path: Path
) -> None:
    """The incident of 2026-12-07 the other way round (ADR-791): the pool is used up while the session is paused (its
    binding dropped) and the daemon restarts. DFX access over OpenRouter would be allowed, but the session is bound to
    the Claude family: the resume takes the entry with the earliest release and the session waits there - no move to
    `platform`, no switch."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found, state_="idle")
        assert found.pool.bindings == {sid: "a"}
        await found.state(sid, "suspended")
        await gateways.refresh_all(senv, set())
        assert await found.env.rows(BINDINGS) == []

        deliverer = restart(found)
        found.set_desired(state(entry(1, model_access_pref="auto")))  # the hub lists the session with its preference
        await limits.mark(found.context, Limit(limits.operator_key("a"), EXHAUSTED, AT + 2 * HOUR, True, T0))
        await limits.mark(found.context, Limit(limits.operator_key("b"), EXHAUSTED, AT + HOUR, True, T0))
        found.guest.calls.clear()
        assert await deliverer.resumer.resume(await found.stored(sid)) == "resumed"

        assert await label(found, sid) == access.OPERATOR
        assert [credential["auth_value"] for _sid, credential in found.credentials()] == [f"Bearer {token(2)}"]
        assert (await found.stored(sid)).model_access == "subscription"
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.until is not None
        assert pause.until.timestamp() == AT + HOUR
        assert await switched(found) == []
        assert "access_switched" not in found.log()
        await found.env.sync.pusher.drain()

    run(store_dsn, tmp_path, body, own=False)


def test_a_move_within_the_pool_keeps_the_key_of_the_entry_the_session_ran_on_last(
    store_dsn: str, tmp_path: Path
) -> None:
    """Entry `a` is used up and the renewal moves the running session to `b` in place (no resolution); `b` is used up
    as well, the session is paused, the daemon restarts and the resume moves it to the owner's own subscription, which
    was released meanwhile (the same family, ADR-791): the switch names the release time of `b`, the entry it ran on
    last."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        await limits.mark(found.context, Limit(limits.own_key(ALICE), EXHAUSTED, AT + 600, True, T0))
        sid = await running(found, state_="idle")
        await limits.mark(found.context, Limit(limits.operator_key("a"), EXHAUSTED, AT + HOUR, True, T0))
        await gateways.refresh(senv, await found.stored(sid))
        assert found.pool.bindings == {sid: "b"}
        assert (await found.env.rows(KEY, sid))[0][0] == limits.operator_key("b")

        await limits.mark(found.context, Limit(limits.operator_key("b"), EXHAUSTED, AT + 2 * HOUR, True, T0))
        await found.state(sid, "suspended")
        await gateways.refresh_all(senv, set())
        deliverer = restart(found)
        limits.limits_for(found.context).wall = found.wall
        found.wall.now = AT + 600  # the own subscription is released
        assert await deliverer.resumer.resume(await found.stored(sid)) == "resumed"

        assert await label(found, sid) == "subscription"
        assert [(d["from_access"], d["to_access"], d["cause"], d["until"]) for d in await switched(found)] == [
            ("operator", "subscription", "exhausted", time_text(AT + 2 * HOUR))
        ]

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_a_running_session_on_the_pool_is_not_taken_for_one_on_the_own_subscription(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reconcile step `model_fallback` (`fallback.label_of`): the owner's own subscription is used up and the
    session runs on the pool; after a restart its binding is not seen (a pool of shared subscriptions only is built
    later). Its access is what its resolution stored, so it is not paused as a session on the used-up own
    subscription (no false switch). With its own entry of the pool used up and no pool to move within, that entry's
    limit counts."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        await limits.mark(found.context, Limit(limits.own_key(ALICE), EXHAUSTED, AT + HOUR, True, T0))
        sid = await running(found)
        assert found.pool.bindings == {sid: "a"}
        async with found.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.operator_binding")
        deliverer = restart(found)
        await fallback.run_once(deliverer)
        assert controls(found, sid) == []
        assert await found.pause_row(sid) is None
        assert "model_paused" not in found.log()

        entry_key = limits.operator_key("a")
        await limits.mark(found.context, Limit(entry_key, EXHAUSTED, AT + HOUR, True, T0))

        async def no_pool(_context: Any) -> None:
            return None

        monkeypatch.setattr(operator, "refreshed", no_pool)
        used = await fallback._used_up(senv, await found.stored(sid))
        assert used is not None
        assert (used[0], used[1].key) == (access.OPERATOR, entry_key)

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_the_former_access_comes_from_the_stored_label_then_the_binding(store_dsn: str, tmp_path: Path) -> None:
    """`access._previous`: the stored label and key first (not those of `model_access`), for a session resolved before
    they were stored the binding to the pool, and a `subscription` without either is unknown."""

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        model = (await found.stored(sid)).model_id
        pool_key = limits.operator_key("a")
        assert (await found.env.rows("SELECT model_key FROM runner.session WHERE id = %s", sid))[0][0] == pool_key

        async def stored_as(label_: str | None, key: str | None, model_access: str | None, bound: str | None) -> Any:
            async with found.env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.session SET model_label = %s, model_key = %s, model_access = %s WHERE id = %s",
                    (label_, key, model_access, sid),
                )
            if bound is None:
                await operator.unbind(found.context, sid)
            else:
                await operator.bind(found.context, found.pool, sid, bound)
            return await access._previous(senv, sid)

        # stored: kept through a dropped binding, and a resume that failed after its resolution (`model_access` apart)
        assert await stored_as("operator", pool_key, "subscription", None) == ("operator", pool_key, model)
        assert await stored_as("api_key", None, "subscription", None) == ("api_key", None, model)
        # resolved before the label was stored
        assert await stored_as(None, None, "subscription", "a") == ("operator", pool_key, model)
        assert await stored_as(None, None, "subscription", None) is None  # unknown: own subscription or pool
        # the reconcile step: a running session from before the label, bound to no entry, runs on its own subscription
        own = ("subscription", limits.own_key(ALICE))
        assert await fallback.label_of(senv, await found.stored(sid)) == own
        await stored_as("operator", pool_key, "subscription", None)
        assert await fallback.label_of(senv, await found.stored(sid)) == ("operator", pool_key)
        platform = exhaustion.access_key(senv, replace(await found.stored(sid), model_access="platform"), None)
        assert await stored_as(None, None, "platform", None) == ("platform", platform, model)
        assert await stored_as(None, None, None, None) is None  # never resolved
        assert await access._previous(senv, session_id(9)) is None  # no such session

    run(store_dsn, tmp_path, body, own=False)


def test_a_session_whose_former_access_is_not_known_reports_no_switch(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found)
        # neither a stored label nor a binding: what it ran on is not known (a session from before the label)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_label = NULL WHERE id = %s", (sid,))
        await operator.unbind(found.context, sid)
        # an own record this device cannot open: the walk finds an own credential that is unusable
        found.env.hub.records[(ALICE, "claude_subscription")] = make_record(
            {"token": TOKEN, "email": None, "kind": "setup_token"}, kind="claude_subscription", epoch=2
        )
        resolved = await access.resolve(senv, desired())
        assert resolved.label == access.OPERATOR
        assert "access_switched" not in found.log()
        assert await switched(found) == []
        assert await label(found, session_id()) == access.OPERATOR  # known from now on

    run(store_dsn, tmp_path, body, own=False, desired_state=state(entry(1, own_to_dfx=True)))
