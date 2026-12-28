"""`agent_hub.models.limits.sessions_on` reads only the sessions its keys name (`limits._SESSIONS`); its rows are held
to those of the join over every order it replaced (`JOINED`), for every kind of key, also with `waiting`."""

from __future__ import annotations

from itertools import combinations
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.models import limits
from tests.platform.hub.models.support import Keys, own_record
from tests.platform.hub.models.test_access import _kind, _session
from tests.platform.hub.models.test_choice import _record

JOINED = (
    "SELECT a.session_id FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " JOIN hub.device d ON d.id = s.device_id"
    + limits.PROGRAM_JOIN
    + " WHERE a.applied AND s.state NOT IN ('stopped', 'failed')"
    " AND (NOT %(waiting)s OR a.wait IS NOT NULL) AND "
    + limits.ACCESS_KEY.format(key="a.key", order="a")
    + " = ANY(%(keys)s) ORDER BY a.session_id"
)
"""`limits._SESSIONS` before it read only the sessions its keys name: the reference of its rows."""
WAIT = {"until": "2026-11-21T13:00:00Z"}


def _order(keys: Keys, session: str, kind: str | None, source: str | None, key: str | None, **options: Any) -> None:
    """Give `session` the order (`kind`, `source`, `key`): carried out unless `applied` is False, with `wait`."""
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, now()) ON CONFLICT (session_id) DO UPDATE SET kind = EXCLUDED.kind,"
        " source = EXCLUDED.source, key = EXCLUDED.key, wait = EXCLUDED.wait, applied = EXCLUDED.applied",
        session,
        kind,
        source,
        key,
        None if options.get("wait") is None else Jsonb(options["wait"]),
        Jsonb({"trigger": "start", "reason": None}),
        options.get("applied", True),
    )


def _found(keys: Keys, statement: str, wanted: list[str], waiting: bool) -> list[UUID]:
    with keys.hub.pool.connection() as connection:
        if statement == JOINED:
            rows = connection.execute(JOINED, {"keys": sorted(set(wanted)), "waiting": waiting}).fetchall()
            return [UUID(str(row[0])) for row in rows]
        return limits.sessions_on(connection, wanted, waiting=waiting)


def test_the_sessions_on_some_accesses_are_those_of_the_join_over_every_order(keys: Keys) -> None:
    writer, org_device, platform_device = keys.bill.scene.writer.id, keys.device, keys.issuer
    _kind(keys, org_device, "org")
    _kind(keys, platform_device, "platform")
    record, other = str(uuid7()), str(uuid7())
    _record(keys, writer, "claude_subscription")
    _record(keys, writer, "openai_subscription")
    mine, program = own_record(keys, writer), own_record(keys, writer, "openai")
    shared = _session(keys)
    _order(keys, shared, "subscription", "shared", record)
    waits = _session(keys)
    _order(keys, waits, "subscription", "shared", record, wait=WAIT)
    unapplied = _session(keys)
    _order(keys, unapplied, "subscription", "shared", other, applied=False)
    own = _session(keys)
    _order(keys, own, "subscription", "own", None)
    own_waits = _session(keys)
    _order(keys, own_waits, "subscription", "own", None, wait=WAIT)  # made before own orders named their record
    named = _session(keys)
    _order(keys, named, "subscription", "own", mine)
    pinned = _session(keys)
    _order(keys, pinned, "subscription", "own", None)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'codex-app-server', 'openai', 'subscription', now() FROM hub.session WHERE id = %s",
        pinned,
    )
    api = _session(keys)
    _order(keys, api, "api_key", "own", None)
    dfx = _session(keys)
    _order(keys, dfx, "platform", None, None)
    on_platform = _session(keys, platform_device)
    _order(keys, on_platform, "platform", None, None)
    without = _session(keys)
    _order(keys, without, None, None, None)
    ended = _session(keys)
    _order(keys, ended, "subscription", "own", None)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", ended)
    candidates = [
        record,
        other,
        mine,
        program,
        limits.own_api_key(writer),
        f"{limits.DFX_KEY}{org_device.id}",
        f"{limits.DFX_KEY}{platform_device.id}",
        str(uuid7()),
        "operator:max-1",  # the key of a former token file: no session has it
    ]
    # every kind of key finds its sessions: the reference is no empty comparison
    assert _found(keys, JOINED, [record], False) == sorted([UUID(shared), UUID(waits)])
    assert _found(keys, JOINED, [mine], False) == sorted([UUID(own), UUID(own_waits), UUID(named)])
    assert _found(keys, JOINED, [program], False) == [UUID(pinned)]
    assert _found(keys, JOINED, [f"{limits.DFX_KEY}{org_device.id}"], False) == [UUID(dfx)]
    for size in (1, 2, len(candidates)):
        for wanted in combinations(candidates, size):
            for waiting in (False, True):
                found = _found(keys, "sessions_on", list(wanted), waiting)
                assert found == _found(keys, JOINED, list(wanted), waiting), (wanted, waiting)
