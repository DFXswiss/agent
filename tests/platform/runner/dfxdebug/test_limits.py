"""U-RUN-dfxdebug-limits (ADR-110 sections 3 and 6): through the real operation pipeline,

- the queries of one task owner are bounded at once and per minute over all the owner's sessions, whichever way a
  session asks; the earliest arrivals pass, refused queries do not count, another owner's queries are not counted,
  and a refused query never reaches the DFX API;
- a continuation the platform writes for an interrupted turn acts for the person of that turn: a continuation of the
  owner's own turn uses the sign-in, one of another person's turn or of a turn without a person does not.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.dfxdebug import limits

from ..credentials.kit import BOB
from ..operations.kit import OWNER, WG, OKit
from .kit import DfxApi
from .test_pipeline import QUERY, release, with_kit


async def _sql(kit: OKit, statement: str, *params: object) -> None:
    async with kit.env.pool.connection() as conn:
        await conn.execute(statement, params or None)


async def _refused(kit: OKit, sid: str, code: str = "limit_exceeded") -> Any:
    kit.hub.decisions.append({"state": "rejected", "error_code": code})
    return await kit.run(sid, "dfx.debug", QUERY)


def test_queries_of_one_owner_are_bounded_at_once_and_per_minute(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(kit: OKit, api: DfxApi, served: dict[str, Any]) -> None:
        release(served, [WG])
        first, second = await kit.session(), await kit.session(2)  # two sessions of the same owner
        # at once: two queries arrived and are still open; the third one of the owner is refused
        early = [await kit.request(first, "dfx.debug", QUERY), await kit.request(second, "dfx.debug", QUERY)]
        late = await _refused(kit, first)
        assert late.state == "rejected"
        assert late.answer is not None
        assert late.answer["error"] == {"code": "limit_exceeded", "message": limits.RUNNING}
        assert api.requests == []  # the refused query never reached the API
        # the earliest arrivals pass, also when they are worked on after the later one
        for op_id in early:
            await kit.pipeline.process(op_id)
            assert (await kit.op(op_id)).state == "succeeded"
        # neither the finished queries nor the refused one keep the next one out
        assert (await kit.run(second, "dfx.debug", QUERY)).state == "succeeded"
        assert len(api.paths()) == 6  # three queries, sign-in and query each

        # per minute: the owner's queries of the last minute reach the bound, refused ones do not count
        await _sql(kit, "UPDATE runner.operation SET state = 'rejected' WHERE type = 'dfx.debug'")
        for _ in range(limits.MAX_PER_MINUTE):
            await _sql(
                kit,
                "UPDATE runner.operation SET state = 'rejected' WHERE id = %s",
                await kit.request(first, "dfx.debug", QUERY),
            )
        assert (await kit.run(second, "dfx.debug", QUERY)).state == "succeeded"  # refused ones do not count
        await _sql(kit, "UPDATE runner.operation SET state = 'succeeded' WHERE state = 'rejected'")
        busy = await _refused(kit, first)
        assert busy.answer is not None
        assert busy.answer["error"] == {"code": "limit_exceeded", "message": limits.TOO_MANY}
        # a minute later the window is free again
        await _sql(
            kit,
            "UPDATE runner.operation SET created_at = created_at - make_interval(secs => %s)",
            limits.WINDOW_SECONDS + 1,
        )
        assert (await kit.run(first, "dfx.debug", QUERY)).state == "succeeded"

        # another owner's queries are not counted for this owner
        other = await kit.session(3)
        await _sql(kit, "UPDATE runner.session SET credential_owner = %s WHERE id = %s", BOB, other)
        for _ in range(limits.MAX_RUNNING):
            await kit.request(other, "dfx.debug", QUERY)
        assert (await kit.run(first, "dfx.debug", QUERY)).state == "succeeded"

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
