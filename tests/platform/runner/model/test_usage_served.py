"""U-RUN-model (KOR-75, ADR-103 section 1): towards a hub whose device state has `subscriptions.api >= 2` a `usage`
item names the subscription record that served the request (`model.served`): the owner's own primary record,
the record of a shared pool entry `sub-<id>` - also after the renewal dropped the binding (the label and access key
the last resolution stored, ADR-103 section 5) -, the record a session of the second program runs
on, and nothing for a token file of the operator, for a session without a stored label that was provisioned from the
pool once, or for any other access; an older hub gets no `subscription_id`."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.crypto.ids import uuid7
from agent_runner.model import access, orders, served
from agent_runner.sessions.records import LocalSession

from ..model.kit import ALICE, FLASH, Env
from ..sessions.kit import session_id
from .test_usage import TOKENS, consume, immediate_usage, record, run, started

USAGE_API: dict[str, Any] = {"subscriptions": {"api": 2, "shared": []}}
RECORD = "01930050-0000-7000-8000-000000000050"
__all__ = ["immediate_usage"]  # one `usage` item per record (KOR-35): the autouse fixture of test_usage.py


def _session(model_access: str | None = "subscription", owner: str | None = ALICE) -> LocalSession:
    return LocalSession(
        id=uuid7(),
        task_id=uuid7(),
        org_id=uuid7(),
        wg_id=uuid7(),
        vm_id=None,
        parent_id=None,
        depth=0,
        state="working",
        claude_session_id=None,
        model_access=model_access,
        model_id=None,
        owner_id=owner,
        created_at=datetime(2026, 11, 26, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


SECOND = "01930001-0000-7000-8000-0000000000c2"
OWN_SECOND = "01930001-0000-7000-8000-0000000000c3"
CODEX = "codex-app-server"


def _order(source: str | None, kind: str = "subscription", record: str | None = None) -> orders.Order:
    return orders.Order(seq=1, kind=kind, source=source, subscription_id=record)


@pytest.mark.parametrize(
    ("given", "stamp", "program", "expected"),
    [
        # the organization's subscription: the record the order names, opened here or in the relay form
        (_order(orders.SHARED, record=SECOND), {"record": SECOND}, CODEX, SECOND),
        (_order(orders.SHARED, record=SECOND), {"grant": "g"}, CODEX, SECOND),
        (_order(orders.SHARED, record=SECOND), {"grant": "g"}, None, SECOND),
        # the owner's own: the record it was opened from, in the relay form the owner's cached one of the family
        (_order(orders.OWN), {"record": SECOND}, CODEX, SECOND),
        (_order(orders.OWN), {"opened": RECORD}, None, RECORD),
        (_order(orders.OWN), {"grant": "g"}, CODEX, OWN_SECOND),
        (_order(orders.OWN), {"grant": "g"}, "claude-code", RECORD),
        (_order(orders.OWN), {"grant": "g"}, "antigravity-cli", None),  # no record of its family on a device
        # a token file of the operator and every access that is no subscription name none
        (orders.Order(seq=1, kind="subscription", source=orders.FILE, file="team"), {}, None, None),
        (_order(orders.OWN, "api_key"), {"access": "api_key", "record": SECOND}, CODEX, None),
        (_order(None, "platform"), {"access": "platform"}, None, None),
    ],
)
def test_the_record_a_carried_out_order_runs_the_session_on_is_kept(
    store_dsn: str, given: orders.Order, stamp: dict[str, Any], program: str | None, expected: str | None
) -> None:
    async def body(env: Env) -> None:
        session = _session()
        async with env.pool.connection() as conn:
            await _stored(conn, session, "subscription", None)
            await conn.execute("UPDATE runner.session SET served_record = 'before' WHERE id = %s", (session.id,))
            for kind, record in (("claude_subscription", RECORD), ("openai_subscription", OWN_SECOND)):
                await conn.execute(
                    "INSERT INTO runner.credential_cache (owner_id, kind, version, record) VALUES (%s, %s, 1, %s)",
                    (ALICE, kind, Jsonb({"header": {"id": record}})),
                )
        held = access.Stamp(**{"access": "subscription", "owner_id": ALICE, **stamp})
        for _again in range(2):  # the same order again changes nothing
            await served.keep(SimpleNamespace(context=env.context), session.id, ALICE, given, held, program=program)
        assert await env.rows("SELECT served_record FROM runner.session") == [(expected,)]

    run(store_dsn, body)


def test_api_needs_version_two() -> None:
    assert served.api(USAGE_API)
    assert not served.api({"subscriptions": {"api": 1}})
    assert not served.api({"subscriptions": {"api": True}})
    assert not served.api({"subscriptions": []})
    assert not served.api({})
    assert not served.api(None)


def test_usage_names_the_own_subscription(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "subscription")
        found.session_env.desired = USAGE_API
        sid = session_id()
        found.guest.emit(sid, "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        found.session_env.desired = None
        found.guest.emit(sid, "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        async with env.pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT record FROM runner.credential_cache WHERE kind = 'claude_subscription' AND owner_id = %s",
                (ALICE,),
            )
            row = await cursor.fetchone()
        assert row is not None
        items = await found.of_kind("usage")
        assert [item.get("subscription_id", "absent") for item in items] == [row[0]["header"]["id"], "absent"]
        await env.sync.pusher.drain()  # the hub checks the items against contracts/outbox/usage.json

    run(store_dsn, body)


def test_usage_of_another_access_names_no_subscription(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        found.session_env.desired = USAGE_API
        found.guest.emit(session_id(), "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        assert [item["subscription_id"] for item in await found.of_kind("usage")] == [None]

    run(store_dsn, body)


def test_the_subscription_of_a_session(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        async with env.pool.connection() as conn:
            assert await served.subscription(conn, _session("platform")) is None
            # a shared pool entry, a malformed one and an operator token file
            for name, expected in ((f"sub-{RECORD}", RECORD), ("sub-x", None), ("team", None)):
                session = _session()
                await conn.execute(
                    "INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, %s)", (session.id, name)
                )
                assert await served.subscription(conn, session) == expected
            # provisioned from the pool once, the binding ended
            session = _session()
            await conn.execute("INSERT INTO runner.operator_origin (session_id) VALUES (%s)", (session.id,))
            assert await served.subscription(conn, session) is None
            # the own subscription: nothing cached, a malformed record, then the record's ID
            assert await served.subscription(conn, _session(owner=None)) is None
            assert await served.subscription(conn, _session()) is None
            for cached, expected in (({"header": "x"}, None), ({"header": {"id": RECORD}}, RECORD)):
                await conn.execute(
                    "INSERT INTO runner.credential_cache (owner_id, kind, version, record) VALUES (%s, %s, 1, %s)"
                    " ON CONFLICT (owner_id, kind) DO UPDATE SET record = EXCLUDED.record",
                    (ALICE, "claude_subscription", Jsonb(cached)),
                )
                assert await served.subscription(conn, _session()) == expected

    run(store_dsn, body)


async def _stored(conn: Any, session: LocalSession, label: str | None, key: str | None) -> None:
    """The session's row with the label and access key its last resolution stored (`model.access._remember`)."""
    await conn.execute(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, depth, state, created_at, model_label,"
        " model_key) VALUES (%s, %s, %s, %s, NULL, 0, 'stopped', %s, %s, %s)",
        (session.id, session.task_id, session.org_id, session.wg_id, session.created_at, label, key),
    )


def test_a_pool_session_whose_binding_was_dropped_still_names_its_subscription(store_dsn: str) -> None:
    """The root cause of the missing rows (ADR-103 section 5): the renewal drops the binding of a session that is not
    live (`model.operator.prune`) while the journal may still hand over its requests; only the origin was left, so
    those requests named no subscription. The label and access key the last resolution stored name the entry."""

    async def body(env: Env) -> None:
        async with env.pool.connection() as conn:
            for label, key, expected in (
                ("operator", f"operator:sub-{RECORD}", RECORD),  # a shared subscription of the pool
                ("operator", "operator:team", None),  # a token file of the operator: no record
                ("operator", None, None),
                ("api_key", None, None),  # the last resolution chose another access
            ):
                session = _session()
                await _stored(conn, session, label, key)
                await conn.execute("INSERT INTO runner.operator_origin (session_id) VALUES (%s)", (session.id,))
                assert await served.subscription(conn, session) == expected, (label, key)
            # the owner's own subscription: its record, also after a move away from the pool and back
            await conn.execute(
                "INSERT INTO runner.credential_cache (owner_id, kind, version, record) VALUES (%s, %s, 1, %s)",
                (ALICE, "claude_subscription", Jsonb({"header": {"id": RECORD}})),
            )
            session = _session()
            await _stored(conn, session, "subscription", f"own:{ALICE}")
            await conn.execute("INSERT INTO runner.operator_origin (session_id) VALUES (%s)", (session.id,))
            assert await served.subscription(conn, session) == RECORD
            nobody = _session(owner=None)
            await _stored(conn, nobody, "subscription", None)
            assert await served.subscription(conn, nobody) is None
            # a live binding still wins over the stored label (the renewal moved it in place)
            bound = _session()
            await _stored(conn, bound, "operator", "operator:team")
            await conn.execute(
                "INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, %s)",
                (bound.id, f"sub-{RECORD}"),
            )
            assert await served.subscription(conn, bound) == RECORD
            # a session of the second program (its own record or its organization's subscription, ADR-1882 as
            # amended) names the record its last order ran it on, never the owner's record of the first program; the
            # first program's names its record
            for program, kept, expected in (
                ("codex-app-server", None, None),  # no order was carried out since the migration
                ("codex-app-server", SECOND, SECOND),
                ("claude-code", SECOND, RECORD),
            ):
                further = _session()
                await _stored(conn, further, "subscription", None)
                await conn.execute(
                    "UPDATE runner.session SET agent_program = %s, served_record = %s WHERE id = %s",
                    (program, kept, further.id),
                )
                assert await served.subscription(conn, further) == expected, program
            # the relay form of a subscription of the pool keeps no access key: the kept record names it
            relayed = _session()
            await _stored(conn, relayed, "operator", None)
            await conn.execute("UPDATE runner.session SET served_record = %s WHERE id = %s", (SECOND, relayed.id))
            assert await served.subscription(conn, relayed) == SECOND

    run(store_dsn, body)


def test_the_quota_read_after_a_429_is_that_of_the_subscription_that_served(store_dsn: str) -> None:
    """The access key the `429` of a session is read under (`quota.after_limit`), for both programs: the owner's own
    first-program subscription by its owner, a subscription of the second program - a person's own or an
    organization's - by its record, an entry of the pool by its name; no key without a known record."""

    async def body(env: Env) -> None:
        holder = SimpleNamespace(device_id="d", device_kind="platform")
        async with env.pool.connection() as conn:
            for program, kept, expected in (
                (None, None, f"own:{ALICE}"),
                ("claude-code", SECOND, f"own:{ALICE}"),
                (CODEX, SECOND, f"operator:sub-{SECOND}"),
                (CODEX, None, None),
            ):
                session = _session()
                await _stored(conn, session, "subscription", None)
                await conn.execute(
                    "UPDATE runner.session SET agent_program = coalesce(%s, agent_program), served_record = %s"
                    " WHERE id = %s",
                    (program, kept, session.id),
                )
                assert await served.measured_key(holder, conn, session, None) == expected, program
            assert await served.measured_key(holder, conn, _session(), None) == f"own:{ALICE}"  # no row
            assert await served.measured_key(holder, conn, _session(), f"sub-{RECORD}") == f"operator:sub-{RECORD}"
            assert await served.measured_key(holder, conn, _session("platform"), None) is None

    run(store_dsn, body)
