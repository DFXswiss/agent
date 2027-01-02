"""The sessions a pass of the periodic access review (`agent_hub.models.occasions.review`) finds due, at a volume like
production's on 2027-01-02 (hub call inventory F-PR5736), for its timing test and its measurements.

Production had 2,124 sessions due in every pass: 1,822 of them subagents whose turn had ended (idle or suspended, an
order a runner carried out on a subscription of the organization, no wait), in 418 groups of the same owner,
organization, device and access; the others main sessions and working subagents. No production row was read: the
organization, its `OWNERS` members, its `DEVICES` devices and its `RECORDS` released subscriptions are an estimate that
gives exactly these groups (38 owners on 11 devices), and the history around them is the volume of the model timing
tests (`tests/platform/hub/models/test_program_limits_timing.py`, `volume`: ended sessions of many owners with their
orders, the log of decisions, limits, observations and stored records).

Every due session is a copy of one session the hub itself decided for (`_decide`), so each look walks the accesses as
for a session a device runs; the owners are members of the organization, the devices are assigned to its workgroup and
announce that their runner carries the orders out, and every subscription verifies by the hub's verdict (`_further`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.device.features import MODEL_ACCESS_ORDER
from agent_hub.models import occasions
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models import test_program_limits_timing as history
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import OPUS, _decide, _further, _session
from tests.platform.hub.quiet import quiet

OWNERS = 38
DEVICES = 11
GROUPS = OWNERS * DEVICES
"""The groups of resting subagents with the same owner, organization, device and access: 418."""
RECORDS = 12
"""The subscriptions released for the organization; every group rests on one of them."""
RESTING = 1_822
"""The subagents whose turn ended: idle or suspended, on a subscription, without a wait."""
WORKING = 102
"""The subagents that work."""
MAINS = 200
"""The main sessions, one per task: working, idle and suspended ones."""
DUE = RESTING + WORKING + MAINS
"""The sessions a pass finds due: 2,124."""
SEEDED = history.SEEDED
"""The tables the estate fills, quieted before the first timed call."""

_TASK = {
    "id": "md5(%(prefix)s || 'task' || i)::uuid",
    "owner_id": "(%(owners)s::uuid[])[1 + i %% %(n_owners)s]",
    "number": "NULL",
    "rank": "NULL",
}
"""The task of main session `i`, of the owner of that session."""
_COMMON = {
    "model_access": "'subscription'",
    "first_working_at": "t.created_at",
    "active_at": "t.created_at",
}
"""What the runner of every due session reported: it runs on a subscription since its start."""
_MAIN = {
    **_COMMON,
    "id": "md5(%(prefix)s || 'main' || i)::uuid",
    "task_id": "md5(%(prefix)s || 'task' || i)::uuid",
    "owner_id": "(%(owners)s::uuid[])[1 + i %% %(n_owners)s]",
    "device_id": "(%(devices)s::uuid[])[1 + i %% %(n_devices)s]",
    "state": "(ARRAY['working', 'working', 'working', 'idle', 'idle', 'idle', 'idle', 'idle', 'suspended',"
    " 'suspended'])[1 + i %% 10]",
}
"""Main session `i` of `MAINS`: three in ten work, five rest, two are suspended."""
_PARENT = "(i %% %(groups)s) %% %(n_owners)s + %(n_owners)s * (1 + i %% 4)"
"""The number of the main session a subagent belongs to: one of its owner (`_MAIN` gives owner `m %% OWNERS`)."""
_CHILD = {
    **_COMMON,
    "id": "md5(%(prefix)s || 'child' || i)::uuid",
    "task_id": f"md5(%(prefix)s || 'task' || ({_PARENT}))::uuid",
    "parent_session_id": f"md5(%(prefix)s || 'main' || ({_PARENT}))::uuid",
    "depth": "1",
    "agent_path": "(1 + i)::text",
    "owner_id": "(%(owners)s::uuid[])[1 + (i %% %(groups)s) %% %(n_owners)s]",
    "device_id": "(%(devices)s::uuid[])[1 + (i %% %(groups)s) / %(n_owners)s]",
    "state": "CASE WHEN i > %(resting)s THEN 'working' WHEN i %% 2 = 0 THEN 'idle' ELSE 'suspended' END",
}
"""Subagent `i`: of group `i %% GROUPS` (its owner and its device), the first `RESTING` rest, the others work."""
_ORDERS = """
INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at, placed_at)
SELECT s.id, 1, 'subscription', 'shared', (%(records)s::text[])[1 + g.n %% %(n_records)s], NULL,
  '{"trigger": "start", "reason": null}'::jsonb, true, %(now)s, %(now)s
FROM hub.session s
CROSS JOIN LATERAL (SELECT (array_position(%(owners)s::uuid[], s.owner_id) - 1)
  + %(n_owners)s * (array_position(%(devices)s::uuid[], s.device_id) - 1) AS n) g
WHERE s.id = ANY(%(sessions)s)
"""
"""The order of every due session: a runner carried it out on the subscription of its group (owner and device)."""
_LIVE = "SELECT id FROM hub.session WHERE state NOT IN ('stopped', 'failed') ORDER BY id"


@dataclass(frozen=True)
class Estate:
    """What `estate` built."""

    sessions: list[UUID]
    """The due sessions, by ID."""
    records: list[str]
    owners: list[str]
    devices: list[str]


def _people(keys: Keys) -> tuple[list[str], list[str]]:
    """`OWNERS` members of the scene's organization and `DEVICES` devices assigned to its workgroup, online, whose
    runner carries the access orders out."""
    scene = keys.bill.scene
    owners = [scene.writer, scene.reader]
    while len(owners) < OWNERS:
        user = scene.world.user()
        scene.world.join(scene.draft, user)
        owners.append(user)
    devices = [scene.device, scene.other_device]
    while len(devices) < DEVICES:
        device = scene.world.device()
        scene.world.join(scene.draft, device, wgs={scene.wg: "device"})
        devices.append(device)
    for device in devices:
        keys.online(device)
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = ANY(%s::uuid[])"
        " AND NOT %s = ANY(features)",
        MODEL_ACCESS_ORDER,
        [device.id for device in devices],
        MODEL_ACCESS_ORDER,
    )
    return [owner.id for owner in owners], [device.id for device in devices]


def estate(keys: Keys, owner: psycopg.Connection[Any], database: HubDatabase, **sizes: int) -> Estate:
    """Build the estate (module docstring); `sizes` replace constants of the history (`history.SMALL` for a run that
    judges no time)."""
    hub = keys.hub
    kept = {name: getattr(history, name) for name in sizes}
    for name, value in sizes.items():
        setattr(history, name, value)
    try:
        # the history first: its load pins every task there is and leaves live sessions of its own
        first = _session(keys)
        history.volume(hub, owner, first, [])
    finally:
        for name, value in kept.items():
            setattr(history, name, value)
    owner.execute("UPDATE hub.session SET state = 'stopped' WHERE state NOT IN ('stopped', 'failed')")
    owners, devices = _people(keys)
    records = [_further(keys, owners[number], 10.0 + 4 * number) for number in range(RECORDS)]
    with hub.pool.connection() as connection, connection.transaction():
        # the stored records of other owners, each the marked one of its owner (`credential_primary_check`)
        marked = {**history._RECORD, "is_primary": "true"}
        history.clone(connection, "credential", records[0], history.CREDENTIALS, marked)
    # one session the hub itself decides for: the template of every due one
    template = _session(keys, model_id=OPUS)
    order = _decide(keys, template, hub.clock(), applied=True)
    assert order is not None
    assert (order.kind, order.source) == ("subscription", "shared"), order
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", template)
    values: dict[str, Any] = {
        "prefix": f"review-{template}",
        "owners": owners,
        "n_owners": OWNERS,
        "devices": devices,
        "n_devices": DEVICES,
        "groups": GROUPS,
        "resting": RESTING,
        "records": records,
        "n_records": RECORDS,
        "now": hub.clock(),
    }
    with hub.pool.connection() as connection, connection.transaction():
        history.clone(connection, "task", task, MAINS, _TASK, **values)
        history.clone(connection, "session", template, MAINS, _MAIN, **values)
        history.clone(connection, "session", template, RESTING + WORKING, _CHILD, **values)
        connection.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", (template,))
        sessions = [row[0] for row in connection.execute(_LIVE).fetchall()]
        connection.execute(_ORDERS, {**values, "sessions": sessions})
        due = occasions._sessions(connection, occasions._DUE, hub.clock())
    assert sorted(due) == sessions, (len(due), len(sessions))
    assert len(sessions) == DUE, len(sessions)
    owner.execute(f"ANALYZE {history.VOLUME_TABLES}, hub.credential")
    quiet(database, *SEEDED)
    return Estate(sessions, records, owners, devices)
