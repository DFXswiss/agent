"""U-RUN-dfxdebug-limits (ADR-110 sections 3 and 6): through the real operation pipeline,

- the queries of one task owner are bounded at once and per minute over all the owner's sessions; admission is decided
  one query at a time per owner, so the order in which queries were created or committed does not matter: a query
  created earlier but checked later still sees the queries admitted before it;
- queries that were refused - by the guest, by the access check or by the bound itself - never count, also while they
  still wait for the hub's decision; another owner's queries are not counted; a refused query never reaches the API;
- a continuation the platform writes for an interrupted turn acts for the person of that turn: a continuation of the
  owner's own turn uses the sign-in, one of another person's turn or of a turn without a person does not.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.dfxdebug import limits

from ..credentials.kit import BOB
from ..operations.kit import OWNER, WG, OKit
from .kit import DfxApi
from .test_pipeline import QUERY, release, with_kit

GUEST_REFUSED = {"code": "params_invalid", "message": "The parameters do not match the schema."}


async def _sql(kit: OKit, statement: str, *params: object) -> None:
    async with kit.env.pool.connection() as conn:
        await conn.execute(statement, params or None)


async def _refused(kit: OKit, sid: str, code: str = "limit_exceeded") -> Any:
    """Run one query the device refuses; the hub double confirms the refusal."""
    kit.hub.decisions.append({"state": "rejected", "error_code": code})
    return await kit.run(sid, "dfx.debug", QUERY)


async def _waiting(kit: OKit, op_id: str) -> Any:
    """Check and prepare `op_id` like the pipeline does, but leave it waiting for the hub's decision (`received`)."""
    found = await kit.pipeline._checks(await kit.op(op_id))
    assert found is not None
    op, error, checked = found
    prepared = await kit.pipeline._prepare(op, kit.env.clock() + 600, error, checked)
    assert prepared is not None
    assert prepared.state == "received"
    return prepared


def _error(op: Any) -> Any:
    """The code of the refusal the device recorded for `op` (None: admitted)."""
    return (op.checked or {}).get("error", {}).get("code")


async def _open(kit: OKit, sid: str) -> Any:
    """An admitted query that is still open (it waits for the hub's decision)."""
    op = await _waiting(kit, await kit.request(sid, "dfx.debug", QUERY))
    assert _error(op) is None
    return op


def test_at_once_the_bound_holds_whatever_order_queries_are_created_and_checked(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(kit: OKit, api: DfxApi, served: dict[str, Any]) -> None:
        release(served, [WG])
        first, second = await kit.session(), await kit.session(2)  # two sessions of the same owner
        await _open(kit, first)
        # a later query is checked first; a query created before it is committed and checked only afterwards (two
        # journal pages that commit out of order): the earlier one still counts the later admitted one
        late = await kit.request(second, "dfx.debug", QUERY)
        assert _error(await _waiting(kit, late)) is None
        early = await kit.request(first, "dfx.debug", QUERY)
        await kit.age(early, 30)  # created before `late`
        refused = await _waiting(kit, early)
        assert refused.checked == {"error": {"code": "limit_exceeded", "message": limits.RUNNING}}
        assert api.requests == []  # nothing reached the API
        # an admitted query that ends frees its place; a query checked again does not count itself
        await _sql(kit, "UPDATE runner.operation SET state = 'succeeded' WHERE id = %s", late)
        again = await _open(kit, second)
        found = await kit.pipeline._checks(await kit.op(again.id))
        assert found is not None
        assert "error" not in found[2]
        # another owner's open queries are not counted for this owner
        await _sql(kit, "UPDATE runner.operation SET state = 'succeeded' WHERE state = 'received'")
        other = await kit.session(3)
        for _ in range(limits.MAX_RUNNING):
            await _open(kit, other)
        await _sql(kit, "UPDATE runner.session SET credential_owner = %s WHERE id = %s", BOB, other)
        assert (await kit.run(first, "dfx.debug", QUERY)).state == "succeeded"

    with_kit(store_dsn, monkeypatch, body)


def test_admission_is_decided_one_query_at_a_time_per_owner(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(kit: OKit, api: DfxApi, served: dict[str, Any]) -> None:
        release(served, [WG])
        sid = await kit.session()
        # the owner's admission waits while another transaction decides one for the same owner
        op_id = await kit.request(sid, "dfx.debug", QUERY)
        async with kit.env.pool.connection() as conn, conn.transaction():
            await conn.execute(limits.LOCK, (OWNER,))
            waiting = asyncio.ensure_future(_waiting(kit, op_id))
            await asyncio.sleep(0.3)
            assert not waiting.done()
        assert _error(await waiting) is None
        # two queries checked at the same time: exactly one of them gets the last place
        both = [await kit.request(sid, "dfx.debug", QUERY) for _ in range(2)]
        outcomes = await asyncio.gather(*(_waiting(kit, op) for op in both))
        assert sorted(str(_error(op)) for op in outcomes) == ["None", "limit_exceeded"]

    with_kit(store_dsn, monkeypatch, body)


def test_per_minute_the_bound_is_exact(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(kit: OKit, api: DfxApi, served: dict[str, Any]) -> None:
        release(served, [WG])
        sid = await kit.session()
        for n in range(limits.MAX_PER_MINUTE):  # the first MAX_PER_MINUTE of the minute pass ...
            assert (await kit.run(sid, "dfx.debug", QUERY)).state == "succeeded", n
        busy = await _refused(kit, sid)  # ... the next one is refused
        assert busy.answer is not None
        assert busy.answer["error"] == {"code": "limit_exceeded", "message": limits.TOO_MANY}
        assert len(api.paths()) == 2 * limits.MAX_PER_MINUTE  # sign-in and query of each admitted one, no more
        # an admitted query the hub refused later does not count
        await _sql(
            kit,
            "UPDATE runner.operation SET state = 'rejected'"
            " WHERE id = (SELECT id FROM runner.operation WHERE dfx_admitted_at IS NOT NULL ORDER BY id DESC LIMIT 1)",
        )
        assert (await kit.run(sid, "dfx.debug", QUERY)).state == "succeeded"
        again = await _refused(kit, sid)
        assert again.answer is not None
        assert again.answer["error"]["message"] == limits.TOO_MANY
        # a minute after their admission the window is free again
        await _sql(
            kit,
            "UPDATE runner.operation SET dfx_admitted_at = dfx_admitted_at - make_interval(secs => %s)",
            limits.WINDOW_SECONDS + 1,
        )
        assert (await kit.run(sid, "dfx.debug", QUERY)).state == "succeeded"

    with_kit(store_dsn, monkeypatch, body)


def test_refused_queries_never_count_also_while_they_wait_for_the_hub(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(kit: OKit, api: DfxApi, served: dict[str, Any]) -> None:
        release(served, [WG])
        owner = await kit.session()
        writer = await kit.session(2, actor=BOB)  # a co-writer's turn: the access check refuses it - here for no owner
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET credential_owner = NULL WHERE id = %s", (writer,))
        many = limits.MAX_PER_MINUTE + limits.MAX_RUNNING
        # refused by the guest: journaled with its local error, the hub has not decided yet
        for _ in range(many):
            guest = await kit.request(owner, "dfx.debug", QUERY, rejected=GUEST_REFUSED)
            assert (await kit.op(guest)).state == "received"
        # refused by the device's access check, still waiting for the hub
        for _ in range(many):
            denied = await _waiting(kit, await kit.request(writer, "dfx.debug", QUERY))
            assert _error(denied) == "rights_denied"
        # refused by the bound itself, still waiting for the hub
        await _open(kit, owner)
        await _open(kit, owner)
        for _ in range(many):
            bounded = await _waiting(kit, await kit.request(owner, "dfx.debug", QUERY))
            assert _error(bounded) == "limit_exceeded"
        # the two admitted ones end; every refused query still waits, and none of them keeps the owner out
        await _sql(
            kit,
            "UPDATE runner.operation SET state = 'succeeded' WHERE dfx_admitted_at IS NOT NULL AND state = 'received'",
        )
        assert (await kit.run(owner, "dfx.debug", QUERY)).state == "succeeded"
        assert (await kit.run(owner, "dfx.debug", QUERY)).state == "succeeded"
        async with kit.env.pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT count(*) FROM runner.operation WHERE state = 'received' AND dfx_admitted_at IS NULL"
            )
            row = await cursor.fetchone()
        assert row is not None
        assert row[0] == 3 * many
        assert len(api.paths()) == 4  # only the two admitted queries that ran reached the API

    with_kit(store_dsn, monkeypatch, body)


def test_a_continuation_of_the_owners_turn_uses_the_sign_in_and_no_other(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(kit: OKit, api: DfxApi, served: dict[str, Any]) -> None:
        release(served, [WG])
        sid = await kit.session(actor=None)

        async def continued(actor: str | None) -> None:
            """The platform continues an interrupted turn of `actor` and the session accepts it (HOT-28)."""
            prompt_id = uuid7()
            async with kit.env.pool.connection() as conn:
                await acting.turn_ended(conn, sid)
                await acting.continuation(conn, session_id=sid, prompt_id=prompt_id, actor_id=actor, cause="credit")
                await acting.prompt_accepted(conn, sid, prompt_id)

        await continued(OWNER)
        own = await kit.run(sid, "dfx.debug", QUERY)
        assert (own.state, own.actor_id) == ("succeeded", OWNER)
        for actor in (BOB, None):
            await continued(actor)
            refused = await _refused(kit, sid, "rights_denied")
            assert (refused.state, refused.actor_id) == ("rejected", actor)
            assert refused.answer is not None
            assert refused.answer["error"]["code"] == "rights_denied"
        assert len(api.paths()) == 2  # only the owner's continuation reached the API

    with_kit(store_dsn, monkeypatch, body)
