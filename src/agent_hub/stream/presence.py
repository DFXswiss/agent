"""Presence of the devices (02-data-model.md section 2.1 `device_presence`, 03-api.md sections 6.2 and 12).

A device is **online** while its heartbeats arrive: its `device_presence` row belongs to a connection that has not
ended (`disconnected_at` NULL) and `last_heartbeat_at` is less than `AGENT_HUB_DEVICE_ONLINE_SECONDS` (30) ago
(`is_online`, `online_devices`; other areas such as the scheduler and the device lists ask the same of the row). The
row is never deleted: its `last_heartbeat_at` is the device's last contact time, which the device lists
return as `last_seen_at` also while the device is offline (NULL only for a device without an audited contact: for a
device offline when migration 0095_device_presence_kept ran, it carried over the last contact the hub recorded in its
audit as an ended row, the time the hub saw the connection end). The device
WebSocket (`agent_hub.stream.ws`) writes the rows:

- `connect`: the device must be usable by the rule of the signature gate (`agent_hub.device.keys`: `active`, its
  principal enabled, an org device still an active member of its org); the row is (re)written for this connection
  (`hub_instance`, `connected_at`, heartbeat = now, `disconnected_at` NULL, no `inbox_drained`: the drained scopes of an
  earlier pull no longer say anything after the device was away, `agent_hub.device.pull`), `device.offline_since` is
  cleared and `device.connect` is audited; a device that announces the feature `model.access_order` for the first
  time gets access orders that count for its live sessions (`agent_hub.models.access.adopt`, ADR-818 section 7);
- `heartbeat`: the heartbeat time and `device.capacity` are updated - only while the row still belongs to this
  connection, the connection has not ended and the device is still usable (otherwise the connection was superseded by
  a newer one, expired, or the device was decertified or removed, and the socket closes); of a heartbeat recorded
  after its connection ended the load measurement alone is stored, its free figure only beside the disk figures of the
  stored capacity. The states of the sessions it names go to `reported_states` (session ID to state and the hub's time
  of the frame): they do not pass the outbox, so the watchdog sees by them that a session moved on whose report is late
  (`agent_hub.failover.watchdog`), and nothing else reads them. Every frame adds its share, because a heartbeat may be
  split into several, and an entry goes once a complete heartbeat left the session out (`WHOLE`). A connect
  keeps the entries apart, as the words of an earlier connection (`BEFORE`). Beside them stand the time of the newest
  frame, of the first frame of the newest heartbeat, of the newest heartbeat known to be complete and since when none
  was (`FRAME`, `BACK`, `WHOLE`, `UNSTEADY`): a heartbeat is known to be complete by the next one with a load
  measurement over the same connection, so a connection without two measured heartbeats proves nothing. A heartbeat of
  a device that could not read its sessions (`states` None) is contact and a measurement, and says nothing of any
  session. `worked_at`
  keeps for each session the hub's time of the last heartbeat that named it `working` (`WORKED_KEPT_SECONDS`; a connect
  keeps it), so the watchdog also sees a turn that ended again (`agent_hub.failover.watchdog.Heard`). `worked_at`, the
  entries of the present connection and those of `BEFORE` hold at most `KEPT_SESSIONS` sessions each; a connect joins
  the last two until the next frame. A heartbeat that carries a
  load measurement (`cpu_use_pct` and `memory_use_pct`, ADR-819) adds one row to the append-only history
  `hub.device_load` in the same transaction, stamped with the hub's clock, with the score the hub computes
  (`agent_hub.scheduler.core.score`) and the free figure (ADR-2020 D-2020-15, `agent_hub.scheduler.core.free_share`:
  the smallest free share of CPU, memory and disk, with the binding resource and the three shares, the disk share
  from the heartbeat's disk figures, its container size and the hub's reservations on the device), and copies the
  score, its time and the free figure to `device.load_score`, `device.load_measured_at`, `device.free_milli` and
  `device.free_binding` (`record_load`). A changed capacity is written first, so the reservations count from this
  heartbeat's disk measurement. The two figures are not part of the stored `device.capacity`: the history and the
  device's columns hold them. A heartbeat without a measurement - an early heartbeat between two regular
  ones, a later frame of a split heartbeat, a failed measurement - is valid, adds no row and leaves the two columns
  and the stored capacity's comparison as they are: the score counts from its last measurement and stops being fresh
  when none follows. A device measures with its regular heartbeat every 15 s, so one row per device and 15 s is
  stored. No row of the history is ever changed or removed (E-66);
- `disconnect`: the row of this connection gets `disconnected_at` and `device.disconnect` is audited (not again when
  the row was taken over or had ended already by `expire`);
- `expire` (job of this area, every few seconds in every hub process): rows of connections that have not ended and
  whose heartbeat is older than the online window get `disconnected_at` - a hub process that died leaves rows behind, a
  socket that stopped sending is closed by its own process - and `device.disconnect` is audited;
- `end` (the retirement of a device, `agent_hub.platform.retire`): the row of a connection that has not ended gets
  `disconnected_at` in the transaction that retires the device, and `device.disconnect` is audited (`audit_end`).

When a device goes offline by `disconnect`, `expire` or `end`, `device.offline_since` gets the hub time (only when
unset: the first moment counts); the failover of ADR-087 measures its deadline from there (`agent_hub.failover`).

Audit rows carry the device as actor and target and, for org devices, the owning org.

Every change of the online state (the one by `end` by its caller) or of the capacity is announced after the commit as
the internal signal `device.presence` (`device_id`, `online` 1/0) or `device.capacity` (`device_id`) through
`agent_hub.signals`; the scheduler (HUB-09) subscribes in `scheduler/signals.py` to re-run placement. A heartbeat whose
measurement gives the device a fresh load score again (it had none, or one older than `LOAD_FRESH_SECONDS` when the
heartbeat is recorded) announces `device.capacity` as well, also when the capacity did not change: the device became
eligible by it. A connection that takes the place of another one while the device is still online changes no online
state; it may store another runner version, host name or hardware name, so it is announced as `device.renewed`
(`device_id`), which the operations page follows (ADR-4753). A
heartbeat that clears an offline time its connect had left (a connect through a hub process of an older release)
announces `device.presence` as a connect does (`Heartbeat.returned`): for everything that reads the device row the
device is back by it, and the tasks that depend on the device follow by that event and not by an interval (ADR-4581,
section 1). The signal only says that the device changed; what a subscriber stores it derives from the rows, so the
heartbeat stores nothing a connect of the same device would not store. The hub never queues hints for offline devices
(they reconcile on connect).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import signals
from agent_hub.audit.chain import AuditRow, hold
from agent_hub.device import runner_version
from agent_hub.device.features import MODEL_ACCESS_ORDER, announced, record_features
from agent_hub.device.host_name import record_host
from agent_hub.device.name_hint import record_name
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import DISK_SIZE, LOAD_FRESH_SECONDS, LOAD_KEYS, free_share, measurement, score
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
PRESENCE_SIGNAL = "device.presence"
CAPACITY_SIGNAL = "device.capacity"
RENEWED_SIGNAL = "device.renewed"
SIGNALS = (PRESENCE_SIGNAL, CAPACITY_SIGNAL, RENEWED_SIGNAL)
CHANNEL_DETAIL = {"channel": "ws"}
WORKING = "working"
WORKED_KEPT_SECONDS = 7200
"""How long `worked_at` keeps the time a heartbeat last named a session `working`: longer than the watchdog holds an
undelivered prompt back (`agent_hub.failover.watchdog.HELD_SECONDS` after `PROMPT_SECONDS`), and no longer, so
the column stays small."""
NAMED_KEPT_SECONDS = 30
"""How long before the newest complete heartbeat (`WHOLE`) what a frame named of a session still counts: two heartbeats,
so in a steady contact two complete ones leave a session out before its word goes, 45 s after the frame that named it.
No time alone ends a word: without a complete heartbeat the device did not say that it has the session no more."""
FRAME, BACK, WHOLE, UNSTEADY = "frame", "back", "whole", "unsteady"
"""The entries of `reported_states` beside the sessions, each a time of the hub or null: of the device's newest
heartbeat frame; of the first frame of the present connection's newest regular heartbeat (null until one came); of the
first frame of the newest heartbeat known to be complete; and since when none was known to be: the time the newest one
was proved, or the first connect after the device was away. Only the first frame of a regular heartbeat carries the load
measurement (`agent_runner.sync.ws.split_heartbeat`), and a connection handles its frames in order, so the next measured
frame proves that every frame of the heartbeat before arrived, however late each came. A frame without a measurement
proves nothing. A connect moves none of the first three forward and keeps `WHOLE`, so what a complete heartbeat said
stays said however the device connects. A heartbeat of a device that could not read its sessions proves the one before
it, and is never complete itself: it does not move `FRAME`, and it leaves `BACK` null, so the next one proves nothing
either. A row without `WHOLE` was written by a hub process of a release before."""
BEFORE = "before"
"""The entry of `reported_states` with what the frames of earlier connections named, by session ID as beside it: a
connect moves the entries there. The watchdog of the release before looks for a session beside it alone, so during a
rollout it takes no word from before a connect for one of the present connection."""
AWAY_SECONDS = 300
"""A connect this long after the last contact (a frame or a connect) begins the unsteady time anew: the device was away
and not unsteady. The default of `AGENT_HUB_DEVICE_FAILOVER_SECONDS`, after which its sessions go to other devices."""
KEPT_SESSIONS = 2_000
"""How many sessions `worked_at`, the entries of the present connection in `reported_states` and those of `BEFORE` hold
at most each, the ones named last: two full frames (03-api.md section 6.2). From a connect until its first frame
`BEFORE` holds up to twice as many, because the connect joins the two without a sort (`_MOVED`). A device names its
sessions itself and the hub does not check them here, so without a bound a faulty one could make every heartbeat and
every read of the watchdog slow."""


def _kept(column: str, at: str, since: str = "%s") -> str:
    """SQL: the entries of a JSON object column joined with a frame's (the first parameter), without those named at or
    before `since` (the second parameter, or an expression), the newest first and at most so many (the last). `at`: the
    time of an entry `e`; one without it goes."""
    return (
        "(SELECT COALESCE(jsonb_object_agg(k.key, k.value), '{}'::jsonb) FROM (SELECT e.key, e.value"
        f" FROM jsonb_each(COALESCE({column}, '{{}}'::jsonb) || %s) e"
        f" WHERE {at} > {since} ORDER BY {at} DESC LIMIT %s) k)"
    )


def _words(row: str = "") -> str:
    """SQL: the entries of `reported_states` that are sessions the present connection named."""
    beside = "".join(f" - '{name}'" for name in (FRAME, BACK, WHOLE, UNSTEADY, BEFORE))
    return f"(COALESCE({row}reported_states, '{{}}'::jsonb){beside})"


# an entry without a time (of a hub of `develop` from before the times, never of a release) goes
_NAMED_AT = "CASE WHEN jsonb_typeof(e.value) = 'array' THEN (e.value ->> 1)::float8 END"
_NAMED_SINCE = f"COALESCE(n.whole, 0) - {NAMED_KEPT_SECONDS}"
_NAMED = (
    "(SELECT "
    + _kept(_words(), _NAMED_AT, _NAMED_SINCE)
    + f" || jsonb_build_object('{FRAME}', n.frame, '{BACK}', n.back, '{WHOLE}', n.whole, '{UNSTEADY}', n.unsteady,"
    f" '{BEFORE}', " + _kept(f"(reported_states -> '{BEFORE}')", _NAMED_AT, _NAMED_SINCE) + ") FROM (SELECT"
    " CASE WHEN r.known THEN r.at ELSE r.frame END AS frame,"
    " CASE WHEN NOT r.measured THEN r.back WHEN r.known THEN r.at END AS back,"
    " CASE WHEN r.measured AND r.back IS NOT NULL THEN r.back ELSE r.whole END AS whole,"
    " CASE WHEN r.measured AND r.back IS NOT NULL THEN r.at ELSE COALESCE(r.unsteady, r.at) END AS unsteady"
    " FROM (SELECT %s::float8 AS at, %s::boolean AS measured, %s::boolean AS known,"
    f" (reported_states ->> '{FRAME}')::float8 AS frame, (reported_states ->> '{BACK}')::float8 AS back,"
    f" (reported_states ->> '{WHOLE}')::float8 AS whole, (reported_states ->> '{UNSTEADY}')::float8 AS unsteady"
    " OFFSET 0) r OFFSET 0) n)"
)
"""What a frame leaves in `reported_states`: the sessions no complete heartbeat left out, of the present connection and
from before it, and the four times beside them. `known`: the device could read its sessions. `OFFSET 0`
keeps the planner from merging the two inner queries into the outer one: it would unpack the whole
column again for every entry it compares with `whole`."""
_MOVED = (
    f"jsonb_build_object('{FRAME}', p.reported_states -> '{FRAME}', '{BACK}', NULL,"
    f" '{WHOLE}', p.reported_states -> '{WHOLE}', '{UNSTEADY}', CASE WHEN p.last_heartbeat_at > %s"
    f" AND p.reported_states ->> '{UNSTEADY}' IS NOT NULL THEN p.reported_states -> '{UNSTEADY}'"
    f" ELSE EXCLUDED.reported_states -> '{UNSTEADY}' END,"
    f" '{BEFORE}', COALESCE(p.reported_states -> '{BEFORE}', '{{}}'::jsonb) || {_words('p.')})"
)
"""What a connect leaves in `reported_states` of the row `p`: every word, as one from before the connection. The next
frame bounds them (`KEPT_SESSIONS`), and further connects without a frame add none."""
_WORKED = _kept("worked_at", "e.value::float8")
NONE_NAMED: Mapping[str, str] = {}
"""The states of a frame that names no session (`heartbeat`), unlike None, which says that they are unknown."""


@dataclass(frozen=True)
class Heartbeat:
    """Outcome of a heartbeat: `current` False ends the connection, `revoked` because the device may no longer be used
    (not because a newer connection took its place); `capacity_changed` announces the new capacity (or a load score
    that is fresh again); `returned`: the heartbeat cleared an offline time left on the device row, so the device is
    announced again as after a connect (`announce_presence`). Only a heartbeat of the device's living connection and of
    a device that may be used clears one, so `returned` is never true beside `revoked` or without `current`."""

    current: bool
    revoked: bool = False
    capacity_changed: bool = False
    returned: bool = False


# The device rule of the signature gate (agent_hub.device.keys): active, principal enabled, an org device still an
# active member of its org.
_USABLE = (
    "d.state = 'active' AND p.disabled_at IS NULL AND (d.kind <> 'org' OR EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = d.owner_org AND m.principal_id = d.id AND m.removed_seq IS NULL))"
)
# Gives (usable, capacity, load_measured_at).
_DEVICE = (
    f"SELECT {_USABLE}, d.capacity, d.load_measured_at"
    " FROM hub.device d JOIN hub.principal p ON p.id = d.id WHERE d.id = %s"
)


def usable(connection: Connection, device_ids: Iterable[UUID]) -> set[UUID]:
    """The devices among `device_ids` that may be used now, by the rule their next heartbeat is judged by."""
    rows = connection.execute(
        f"SELECT d.id FROM hub.device d JOIN hub.principal p ON p.id = d.id WHERE d.id = ANY(%s::uuid[]) AND {_USABLE}",
        (sorted({str(item) for item in device_ids}),),
    ).fetchall()
    return {UUID(str(row[0])) for row in rows}


def _device(connection: Connection, device_id: UUID, lock: str) -> tuple[bool, Any, datetime | None] | None:
    row = connection.execute(f"{_DEVICE} FOR {lock} OF d", (device_id,)).fetchone()
    return None if row is None else (bool(row[0]), row[1], row[2])


def _audit(connection: Connection, action: str, device_id: UUID, now: datetime) -> None:
    owner = connection.execute("SELECT owner_org FROM hub.device WHERE id = %s", (device_id,)).fetchone()
    row = AuditRow(
        at=now,
        actor_kind="device",
        actor_id=device_id,
        action=action,
        result="ok",
        device_id=device_id,
        org_id=None if owner is None else owner[0],
        target_kind="device",
        target_id=str(device_id),
        detail=CHANNEL_DETAIL,
    )
    hold(connection, row)  # at once, but for the retirement, which appends all its rows together


def _fresh(last_heartbeat_at: datetime | None, now: datetime, window: int) -> bool:
    return last_heartbeat_at is not None and last_heartbeat_at > now - timedelta(seconds=window)


def connect(
    connection: Connection,
    device_id: UUID,
    instance: str,
    now: datetime,
    window: int,
    *,
    features: Sequence[str] = (),
    name: str | None = None,
    effects: Effects | None = None,
    runner: runner_version.Reported | None = None,
    host: str | None = None,
) -> bool | None:
    """Record a new connection, the features the device announced with it (`agent_hub.device.features`), the
    hardware name it proposed (`agent_hub.device.name_hint`), its host name (`agent_hub.device.host_name`, kept for a
    platform device only) and the version its runner named (`runner`, KONZEPT
    E-89: the live channel always passes it, None only for a caller that is no connection of a runner and leaves the
    stored version as it is); None when the device is not active, else whether it was online before. `effects`: what
    the orders of an adopted device announce (the `session` frame of a wait), sent by the caller after its commit."""
    device = _device(connection, device_id, "SHARE")
    if device is None or not device[0]:
        return None
    obeyed = announced(connection, device_id, MODEL_ACCESS_ORDER)
    record_features(connection, device_id, features)
    if runner is not None:
        runner_version.record(connection, device_id, runner, now)
    if MODEL_ACCESS_ORDER in features and not obeyed:
        # the runner obeys the access orders from now on: its live sessions get orders that count (ADR-818 section 7)
        from agent_hub.models import access  # noqa: PLC0415 - the decision imports the session area, which imports this

        access.adopt(connection, device_id, now, effects)
    record_name(connection, device_id, name)
    record_host(connection, device_id, host)
    previous = connection.execute(
        "SELECT last_heartbeat_at, disconnected_at FROM hub.device_presence WHERE device_id = %s FOR UPDATE",
        (device_id,),
    ).fetchone()
    # `runner_reported`: this connection's runner version was judged (KONZEPT E-89, `agent_hub.failover.outdated`)
    connection.execute(
        "INSERT INTO hub.device_presence AS p (device_id, hub_instance, connected_at, last_heartbeat_at,"
        " runner_reported, reported_states)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET hub_instance = EXCLUDED.hub_instance,"
        " connected_at = EXCLUDED.connected_at, last_heartbeat_at = EXCLUDED.last_heartbeat_at, inbox_drained = NULL,"
        " disconnected_at = NULL, runner_reported = EXCLUDED.runner_reported,"
        f" reported_states = {_MOVED}",
        (
            device_id,
            instance,
            now,
            now,
            runner is not None,
            Jsonb({FRAME: None, BACK: None, WHOLE: None, UNSTEADY: now.timestamp(), BEFORE: {}}),
            now - timedelta(seconds=AWAY_SECONDS),
        ),
    )
    connection.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", (device_id,))
    _audit(connection, "device.connect", device_id, now)
    return previous is not None and previous[1] is None and _fresh(previous[0], now, window)


def record_load(
    connection: Connection,
    device_id: UUID,
    now: datetime,
    cpu_use_pct: int,
    memory_use_pct: int,
    *,
    figures: Mapping[str, Any] | None = None,
) -> bool:
    """Store one load measurement of a device, received at the hub's time `now` (ADR-819 section 3): a new row of the
    append-only history `hub.device_load` with the score computed here and the free figure (ADR-2020 D-2020-15,
    `agent_hub.scheduler.core.free_share`) computed from the measurement, the disk figures of the same heartbeat's
    capacity (`figures`) and the hub's reservations on the device (`diskroom.reservations`, one statement), and the copy
    of the newest row on the device (`load_score`, `load_measured_at`, `free_milli`, `free_binding`; never moved back to
    an older time). Without disk figures or the container's size the free figure is NULL. False when the history
    already holds a measurement of the device at exactly `now` - that one stays, nothing is replaced."""
    value = score(cpu_use_pct, memory_use_pct)
    found = {} if figures is None else figures
    # the reservations are read only for a device that reports the disk figures the free figure needs
    reserved = (
        diskroom.reservations(connection, [str(device_id)], now).get(str(device_id), diskroom.NONE)
        if DISK_SIZE in found and diskroom.CONTAINER_FREE in found
        else diskroom.NONE
    )
    free = free_share(cpu_use_pct, memory_use_pct, found, reserved)
    stored = connection.execute(
        "INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score, free_milli,"
        " free_binding, free_cpu_milli, free_memory_milli, free_disk_milli)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (device_id, measured_at) DO NOTHING RETURNING 1",
        (
            device_id,
            now,
            cpu_use_pct,
            memory_use_pct,
            value,
            free.milli,
            free.binding,
            free.cpu_milli,
            free.memory_milli,
            free.disk_milli,
        ),
    ).fetchone()
    if stored is None:
        return False
    connection.execute(
        "UPDATE hub.device SET load_score = %s, load_measured_at = %s, free_milli = %s, free_binding = %s"
        " WHERE id = %s AND (load_measured_at IS NULL OR load_measured_at < %s)",
        (value, now, free.milli, free.binding, device_id, now),
    )
    return True


def _revived(
    connection: Connection,
    device_id: UUID,
    now: datetime,
    capacity: Mapping[str, Any],
    before: datetime | None,
    *,
    figures: Mapping[str, Any] | None,
    clock: Callable[[], datetime] | None,
) -> bool:
    """Store the load measurement a heartbeat carries, if any (`record_load`, with the disk figures `figures`). True
    when the device had no fresh score (`before`: the time of the one it had) and has one now: it became eligible, so
    the placement runs again. Both are judged at the time of the record (`clock`), not of the arrival `now`: the score
    the device had may have expired while the heartbeat waited."""
    found = measurement(capacity)
    if found is None or not record_load(connection, device_id, now, *found, figures=figures):
        return False
    oldest = (now if clock is None else clock()) - timedelta(seconds=LOAD_FRESH_SECONDS)
    return now >= oldest and (before is None or before < oldest)


def heartbeat(
    connection: Connection,
    device_id: UUID,
    *,
    instance: str,
    connected_at: datetime,
    now: datetime,
    capacity: Mapping[str, Any],
    states: Mapping[str, str] | None = NONE_NAMED,
    clock: Callable[[], datetime] | None = None,
) -> Heartbeat:
    """Record a heartbeat of this connection that arrived at `now`, the session states it names (`states`, by session
    ID; None when the device could not read its sessions, which takes no session's word away, `BACK`), the reported
    capacity and its load measurement, if it carries one (`record_load`; lock order: device row, presence row - the same
    as `connect`). `clock`: the hub's, for a heartbeat that may have waited (`_revived`); None records it at `now`."""
    # `NO KEY UPDATE` (`agent_hub.platform.pause.DEVICE_ROW_LOCK`): the heartbeat changes no key of the row, and the
    # weaker lock never holds up the `FOR KEY SHARE` of an insert that names the device under the audit lock
    device = _device(connection, device_id, "NO KEY UPDATE")
    at = now.timestamp()
    named = {session: [state, at] for session, state in (states or {}).items()}
    worked = {session: at for session, state in (states or {}).items() if state == WORKING}
    found = measurement(capacity)  # only the first frame of a regular heartbeat carries one (`BACK`)
    owned = connection.execute(
        f"UPDATE hub.device_presence SET last_heartbeat_at = %s, reported_states = {_NAMED}, worked_at = {_WORKED}"
        " WHERE device_id = %s AND hub_instance = %s AND connected_at = %s AND disconnected_at IS NULL RETURNING 1",
        (
            now,
            Jsonb(named),
            KEPT_SESSIONS,
            Jsonb({}),
            KEPT_SESSIONS,
            at,
            found is not None,
            states is not None,
            Jsonb(worked),
            at - WORKED_KEPT_SECONDS,
            KEPT_SESSIONS,
            device_id,
            instance,
            connected_at,
        ),
    ).fetchone()
    if device is None or not device[0]:
        return Heartbeat(current=False, revoked=True)
    if owned is None:
        # the connection ended while its heartbeat waited: only the measurement still counts, at its own time. The
        # reservations are read against the stored capacity, which may be another heartbeat's: beside other disk figures
        # the free figure stays unknown, as without any
        figures = capacity if diskroom.stamp(device[1]) == diskroom.stamp(capacity) else None
        revived = _revived(connection, device_id, now, capacity, device[2], figures=figures, clock=clock)
        return Heartbeat(current=False, capacity_changed=revived)
    # a connect through a hub process of an older release did not clear it (ADR-087 section 1); the caller announces
    # the device again, as a connect does, so what depends on it follows by the event (ADR-4581 section 1)
    returned = connection.execute(
        "UPDATE hub.device SET offline_since = NULL WHERE id = %s AND offline_since IS NOT NULL RETURNING 1",
        (device_id,),
    ).fetchone()
    # the measurement is stored in its history and on the device's load columns, never in `device.capacity`: a
    # heartbeat without one (an early one, a later frame of a split one) therefore leaves the capacity as it is
    kept = {key: value for key, value in capacity.items() if key not in LOAD_KEYS}
    changed = device[1] != kept
    if changed:
        # written before the measurement, so the reservations of its free figure count from this heartbeat's disk
        # measurement (`diskroom.RESERVED_SQL` reads `disk_measured_s` and `updated_at` of the stored capacity)
        connection.execute(
            "UPDATE hub.device SET capacity = %s, updated_at = %s WHERE id = %s", (Jsonb(kept), now, device_id)
        )
    revived = _revived(connection, device_id, now, capacity, device[2], figures=capacity, clock=clock)
    return Heartbeat(current=True, capacity_changed=changed or revived, returned=returned is not None)


def disconnect(connection: Connection, device_id: UUID, instance: str, connected_at: datetime, now: datetime) -> bool:
    """End the row of this connection (`disconnected_at`; the row and its last heartbeat stay); True when the device
    went offline by it (audited as `device.disconnect`). A row taken over by a newer socket or ended by `expire` is
    left alone and not audited again. Lock order: device row, presence row, as `heartbeat`, which may still run."""
    _device(connection, device_id, "NO KEY UPDATE")
    ended = connection.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s"
        " WHERE device_id = %s AND hub_instance = %s AND connected_at = %s AND disconnected_at IS NULL RETURNING 1",
        (now, device_id, instance, connected_at),
    ).fetchone()
    if ended is None:
        return False
    went_offline(connection, [device_id], now)
    _audit(connection, "device.disconnect", device_id, now)
    return True


def end(connection: Connection, device_id: UUID, now: datetime) -> bool:
    """End whatever connection of the device has not ended, fresh or not, for a caller that holds the device row
    (`agent_hub.platform.retire`): the row gets `disconnected_at` and the device its offline time. True when a row
    ended; the caller then audits it with `audit_end` after its other row locks, because that takes the audit lock, and
    announces the change after its commit (`announce_presence`). The socket of that connection finds its row ended and
    audits and announces nothing (`disconnect`), so both happen once."""
    ended = connection.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s AND disconnected_at IS NULL"
        " RETURNING 1",
        (now, device_id),
    ).fetchone()
    if ended is None:
        return False
    went_offline(connection, [device_id], now)
    return True


def audit_end(connection: Connection, device_id: UUID, now: datetime) -> None:
    """The audit row `device.disconnect` of a connection ended by `end`."""
    _audit(connection, "device.disconnect", device_id, now)


def went_offline(connection: Connection, device_ids: Sequence[UUID], now: datetime) -> None:
    """Record the hub time the devices went offline (`device.offline_since`, ADR-087 section 1), only when unset."""
    if device_ids:
        connection.execute(
            "UPDATE hub.device SET offline_since = %s WHERE id = ANY(%s::uuid[]) AND offline_since IS NULL",
            (now, [str(item) for item in device_ids]),
        )


def expire(connection: Connection, now: datetime, window: int) -> list[UUID]:
    """End the rows of connections that have not ended and whose heartbeat is older than the online window
    (`disconnected_at`; the rows and their last heartbeat stay); the devices that went offline. Lock order: device
    rows, presence rows, as `heartbeat`; a heartbeat that came first keeps its row."""
    oldest = now - timedelta(seconds=window)
    stale = connection.execute(
        "SELECT device_id FROM hub.device_presence WHERE disconnected_at IS NULL AND last_heartbeat_at <= %s",
        (oldest,),
    ).fetchall()
    if not stale:
        return []
    ids = [str(row[0]) for row in stale]
    connection.execute("SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) ORDER BY id FOR NO KEY UPDATE", (ids,))
    rows = connection.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = ANY(%s::uuid[])"
        " AND disconnected_at IS NULL AND last_heartbeat_at <= %s RETURNING device_id",
        (now, ids, oldest),
    ).fetchall()
    devices = sorted(UUID(str(row[0])) for row in rows)
    went_offline(connection, devices, now)
    for device in devices:
        _audit(connection, "device.disconnect", device, now)
    return devices


def online_devices(connection: Connection, device_ids: Iterable[UUID | str], now: datetime, window: int) -> set[UUID]:
    """The devices among `device_ids` that are online now."""
    ids = sorted({str(item) for item in device_ids})
    if not ids:
        return set()
    rows = connection.execute(
        "SELECT device_id FROM hub.device_presence WHERE device_id = ANY(%s::uuid[]) AND disconnected_at IS NULL"
        " AND last_heartbeat_at > %s",
        (ids, now - timedelta(seconds=window)),
    ).fetchall()
    return {UUID(str(row[0])) for row in rows}


def is_online(connection: Connection, device_id: UUID | str, now: datetime, window: int) -> bool:
    """The device is online now."""
    return bool(online_devices(connection, [device_id], now, window))


def announce_presence(device_id: UUID, online: bool) -> None:
    """The signal `device.presence` (after the commit)."""
    signals.emit(PRESENCE_SIGNAL, device_id=device_id, online=int(online))


def announce_renewed(device_id: UUID) -> None:
    """The signal `device.renewed` (after the commit)."""
    signals.emit(RENEWED_SIGNAL, device_id=device_id)


def announce_capacity(device_id: UUID) -> None:
    """The signal `device.capacity` (after the commit)."""
    signals.emit(CAPACITY_SIGNAL, device_id=device_id)
