"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6), task 01a29cae: the statements the subscription reach
of the placement (`agent_hub.scheduler.reach`, `load.with_reach`) and the start failures without a model access
(`agent_hub.scheduler.health`, `DEVICE_ACCESS`) add, and the two device lists that now count the start failures of
every listed device, each single call within 100 ms at a volume far beyond production's.

The estate: the one of `test_runner_version_timing.py` (`DEVICES` online devices, 100,000 tasks, 500,000 ended and
20,000 resting main sessions) and on top `FAILED_NOW` sessions that failed without a model access in the window and
`FAILED_BEFORE` before it, each with an access decision that excluded a subscription for a reason of the device,
`RECORDS` subscription records of the session owner, `HISTORY` audit rows of the devices without an organization over a
week - half of them `runner.inbound_rejected` of those records, half other rows of the devices -, and the refusals of
`REFUSING` devices at the incident's rate over the last two hours (`BURST`), and `LIMITS` refused orders of the
records over a week; every device connected before that week, so every refusal counts as one of its current runner. The
writer also holds an own subscription and an own API key, with `OWN_LIMITS` refused orders of them over a week and the
refusals of their fetches by the refusing devices at the incident's rate (`reach._OWN_REFUSED`, measured on its own).
Measured (the slowest of `TRIES` calls each): the start failures of every candidate (`health.failures` with the
devices), of every device (the textfile, `health.failures` without), the owners each candidate opens
(`eligibility.owners_by_device`), the subscriptions a session may run on (`reach.subscriptions`), whether it needs one
(`reach.needs`), the devices that open none (`reach.lacking`), the whole check (`load.with_reach`), and the two HTTP
calls `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` at the hub (`HubTime`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.scheduler import health, load, reach
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    SEEDED,
    TRIES,
    V7,
    HubTime,
    _at_hub,
    _copied,
    _estate,
    _ok,
    _slowest,
)
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every call and every statement within 100 ms, each single one."""
FAILED_NOW = 3000
"""Starts without a model access because of a device in the window: the incident of 2026-12-22 had about 34 an hour."""
FAILED_BEFORE = 50_000
RECORDS = 200
"""The most subscription records one owner holds (`MAX_SUBSCRIPTIONS`)."""
HISTORY = 300_000
"""Audit rows of the devices without an organization over a week, every device alike (half of them refusals)."""
REFUSING = 10
"""Devices whose runner refuses every record as the incident's device did, ten times as many as on 2026-12-22."""
RATE = 12
"""Refusals per minute and refusing device: the incident's device logged 8,538 in about twelve hours."""
BURST = REFUSING * RATE * 120
"""The refusals of the refusing devices over the last two hours."""

_FAILED = """
WITH t AS (SELECT array_agg(id) AS a FROM hub.task WHERE id <> %(task)s),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.session (<columns>)
SELECT <values>
FROM hub.session x, t, d, generate_series(1, %(count)s) i
WHERE x.id = %(session)s
"""
_FAILED_VALUES = {
    "id": V7,
    "task_id": "t.a[1 + i %% cardinality(t.a)]",
    "device_id": "d.a[1 + i %% cardinality(d.a)]",
    "state": "'failed'",
    "state_reason": "'model_access_unavailable'",
    "first_working_at": "NULL",
    "ended_at": "%(now)s - make_interval(secs => %(offset)s + i %% %(spread)s)",
    "vm_id": "NULL",
}
_DECISIONS = f"""
WITH r AS (SELECT array_agg(id::text ORDER BY id) AS a FROM hub.credential WHERE owner_id = %(owner)s),
  f AS (SELECT s.id, s.org_id, s.device_id, s.ended_at, row_number() OVER (ORDER BY s.id) AS n FROM hub.session s
    WHERE s.state = 'failed' AND s.state_reason = 'model_access_unavailable')
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, reason, candidates, applied,
  decided_at)
SELECT {V7}, f.id, 1, f.org_id, f.device_id, 'start', NULL, 'model_access_unavailable',
  jsonb_build_array(jsonb_build_object('key', r.a[1 + f.n %% cardinality(r.a)], 'source', 'shared', 'eligible', false,
    'reason', 'runner_refused', 'free', NULL, 'measured_at', NULL, 'placements', 0, 'rank', NULL)), true, f.ended_at
FROM f, r
"""
"""Each failed start's decision excluded one of the owner's records as refused by the device's runner."""
_DECISION_LIMITS = f"""
INSERT INTO hub.access_limit (id, access_key, kind, reason, identity, at, until, org_id, session_id, device_id,
  created_at)
SELECT {V7}, o.candidates->0->>'key', 'runner_refused', 'unreadable', '1', o.decided_at - interval '1 second',
  o.decided_at + interval '299 seconds', o.org_id, o.session_id, o.device_id, o.decided_at
FROM hub.access_decision o WHERE o.reason = 'model_access_unavailable' AND o.candidates->0->>'reason' = 'runner_refused'
  AND o.decided_at >= %(since)s
"""
"""The refusal behind each of those decisions in the window (`limits.refuse`): `FAILED_NOW` more refused orders of the
records, each beside the refusals of other devices within its time."""
_RECORDS = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary)
SELECT {V7}, %(owner)s, 'claude_subscription', 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'),
  %(now)s - interval '1 day', %(now)s - interval '1 day', false
FROM generate_series(1, %(count)s)
"""
_AUDIT = """
WITH r AS (SELECT array_agg(id::text) AS a FROM hub.credential WHERE owner_id = %(owner)s),
  d AS (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.device ORDER BY id LIMIT %(devices)s) x)
INSERT INTO hub.audit (seq, at, actor_kind, actor_id, device_id, action, result, target_kind, target_id, detail,
  prev_hash, hash)
SELECT %(head)s + i,
  date_trunc('milliseconds', %(at)s - make_interval(secs => %(count)s - i) * %(span)s / %(count)s), 'device',
  d.a[1 + i %% cardinality(d.a)], d.a[1 + i %% cardinality(d.a)],
  CASE WHEN i %% %(every)s = 0 THEN 'runner.inbound_rejected' ELSE 'runner.alert' END,
  CASE WHEN i %% %(every)s = 0 THEN 'rejected' ELSE 'ok' END, 'credential', r.a[1 + i %% cardinality(r.a)],
  CASE WHEN i %% %(every)s = 0 THEN '{"source": "credential", "code": "wrap_unauthorized"}'::jsonb
    ELSE '{"alert": "x", "value": 1}'::jsonb END,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM r, d, generate_series(1, %(count)s) i
"""
LIMITS = 5_000
"""Refused orders of those records over a week (`runner_refused`, each with the refused version): a refusal needs an
order of the record to a device, so far beyond what the incident produced."""
_LIMITS = f"""
WITH r AS (SELECT array_agg(id::text) AS a FROM hub.credential WHERE owner_id = %(owner)s),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.access_limit (id, access_key, kind, reason, identity, at, until, org_id, session_id, device_id,
  created_at)
SELECT {V7}, r.a[1 + i %% cardinality(r.a)], 'runner_refused', 'unreadable', '1',
  %(now)s - make_interval(secs => i * 12), %(now)s - make_interval(secs => i * 12) + interval '5 minutes', %(org)s,
  {V7}, d.a[1 + i %% cardinality(d.a)], %(now)s
FROM r, d, generate_series(1, %(count)s) i
"""
_OWN_RECORDS = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary)
SELECT {V7}, %(owner)s, k, 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'), %(now)s - interval '1 day',
  %(now)s - interval '1 day', true
FROM unnest(ARRAY['claude_subscription', 'anthropic_api_key']) k
"""
"""The writer's own subscription and API key (Review 1 of #1992 at a5bd2696: `reach._OWN_REFUSED` reads them)."""
OWN_LIMITS = 5_000
"""Refused orders of the writer's own subscription and API key over a week, spread over the devices."""
_OWN_LIMITS = f"""
WITH d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id, created_at)
SELECT {V7}, CASE WHEN i %% 2 = 0 THEN 'own:' ELSE 'apikey:' END || %(owner)s, 'runner_refused', 'unreadable',
  %(now)s - make_interval(secs => i * 120), %(now)s - make_interval(secs => i * 120) + interval '5 minutes', %(org)s,
  {V7}, d.a[1 + i %% cardinality(d.a)], %(now)s
FROM d, generate_series(1, %(count)s) i
"""
_OWN_AUDIT = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.device ORDER BY id LIMIT %(devices)s) x)
INSERT INTO hub.audit (seq, at, actor_kind, actor_id, device_id, action, result, target_kind, target_id, detail,
  prev_hash, hash)
SELECT %(head)s + i,
  date_trunc('milliseconds', %(at)s - make_interval(secs => %(count)s - i) * %(span)s / %(count)s), 'device',
  d.a[1 + i %% cardinality(d.a)], d.a[1 + i %% cardinality(d.a)], 'runner.inbound_rejected', 'rejected', 'credential',
  %(owner)s || CASE WHEN i %% 2 = 0 THEN ':claude_subscription' ELSE ':anthropic_api_key' END,
  '{"source": "credential", "code": "wrap_unauthorized"}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM d, generate_series(1, %(count)s) i
"""
"""The refusals of the writer's own records by the refusing devices at the incident's rate over the last two hours."""
SEEDED_HERE = (*SEEDED, "hub.access_decision", "hub.credential", "hub.audit", "hub.access_limit")


def _seed(desk: Desk, owner: psycopg.Connection[Any], task: str, session: str) -> None:
    """The rows of the module docstring on top of `_estate`, through the test's own owner connection."""
    now = desk.hub.clock()
    values: dict[str, Any] = {"task": task, "session": session, "now": now, "owner": desk.scene.writer.id}
    window = health.START_WINDOW_SECONDS
    with owner.transaction():
        failed = _copied(owner, _FAILED, "session", _FAILED_VALUES)
        owner.execute(failed, {**values, "count": FAILED_NOW, "offset": 0, "spread": window - 60})
        owner.execute(failed, {**values, "count": FAILED_BEFORE, "offset": window + 60, "spread": 7 * 86400})
        owner.execute(_RECORDS, {**values, "count": RECORDS})
        owner.execute(_DECISIONS, values)
        owner.execute(_DECISION_LIMITS, {"since": now - timedelta(seconds=window)})
        owner.execute(_LIMITS, {**values, "org": desk.org, "count": LIMITS})
        found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        head = {"head": int(found[0]), "hash": str(found[1]), "at": max(found[2], now)}
        # a week of rows of every device, half of them refusals, then the burst of the refusing devices
        history = {"count": HISTORY, "span": 7 * 86400, "devices": 100_000, "every": 2}
        # every device connected before the week of rows: every refusal of the week and every refused order is one of
        # its current runner (`reach._ORDERED` reads them all, `reach._REJECTED` those of its window)
        owner.execute("UPDATE hub.device_presence SET connected_at = %s - interval '8 days'", (now,))
        owner.execute(_AUDIT, {**values, **head, **history})
        last = owner.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert last is not None
        burst = {"head": int(last[0]), "hash": str(last[1]), "at": head["at"]}
        owner.execute(_AUDIT, {**values, **burst, "count": BURST, "span": 7200, "devices": REFUSING, "every": 1})
        # the writer's own records and their refusals (`reach._OWN_REFUSED`)
        owner.execute(_OWN_RECORDS, values)
        owner.execute(_OWN_LIMITS, {**values, "org": desk.org, "count": OWN_LIMITS})
        tail = owner.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert tail is not None
        own = {"head": int(tail[0]), "hash": str(tail[1]), "at": head["at"], "count": BURST, "span": 7200}
        owner.execute(_OWN_AUDIT, {**values, **own, "devices": REFUSING})
        owner.execute("ANALYZE hub.session, hub.access_decision, hub.credential, hub.audit, hub.access_limit")


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_subscription_reach_and_the_access_failures_answer_within_100_ms_at_production_volume(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    task, session = _estate(desk, owner)
    _seed(desk, owner, task, session)
    grant_operator(desk, fleet, desk.scene.writer)
    quiet(migrated_db, *SEEDED_HERE)
    now, online = hub.clock(), hub.config.device_online_seconds
    writer = desk.scene.writer.id
    figures: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        candidates = load.refreshed(connection, load.candidates(connection, desk.wg, now, online), locked=False)
        devices = [item.device_id for item in candidates]
        assert len(devices) > 300
        counted = health.failures(connection, now, devices)
        assert sum(counted.values()) == FAILED_NOW  # every failure in the window, none before it
        figures["health.failures (candidates)"] = _slowest(lambda: health.failures(connection, now, devices))
        figures["health.failures (textfile)"] = _slowest(lambda: health.failures(connection, now))
        found = reach.subscriptions(connection, desk.org, writer, auto=True)
        records = reach.Subscriptions(
            tuple(
                (str(row[0]), writer)
                for row in connection.execute(
                    "SELECT id FROM hub.credential WHERE owner_id = %s AND NOT is_primary", (writer,)
                ).fetchall()
            ),
            writer,
            writer,
        )
        assert len(records.released) == RECORDS
        assert (found.own, found.api_key) == (writer, writer)
        own = records.own_keys()
        mine = {
            "devices": devices,
            "since": now - timedelta(seconds=reach.REJECTED_SECONDS),
            "refusals": list(health.DEVICE_REFUSALS),
            "owner": writer,
            "keys": [key for key, _owner, _kind in own],
            "kinds": [kind for _key, _owner, kind in own],
        }
        refusing = {device for device, _key in reach.refusals(connection, reach._OWN_REFUSED, mine)}
        assert len(refusing) > REFUSING  # the refused orders and the burst both count
        figures["reach._OWN_REFUSED"] = _slowest(lambda: reach.refusals(connection, reach._OWN_REFUSED, mine))
        released = {
            "devices": devices,
            "records": [record for record, _owner in records.released],
            "since": mine["since"],
            "refusals": mine["refusals"],
        }
        figures["reach._ORDERED"] = _slowest(lambda: reach.refusals(connection, reach._ORDERED, released))
        figures["reach._REJECTED"] = _slowest(lambda: reach.refusals(connection, reach._REJECTED, released))
        figures["eligibility.owners_by_device"] = _slowest(
            lambda: owners_by_device(connection, devices, records.owners())
        )
        figures["reach.subscriptions"] = _slowest(lambda: reach.subscriptions(connection, desk.org, writer, auto=True))
        figures["reach.preference"] = _slowest(lambda: reach.preference(connection, task, writer))
        figures["reach.lacking"] = _slowest(lambda: reach.lacking(connection, devices, records, now))
        monkeypatch.setattr(reach, "subscriptions", lambda *_args, **_options: records)
        figures["load.with_reach"] = _slowest(
            lambda: load.with_reach(connection, candidates, desk.wg, writer, task=task, now=now)
        )
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    browser = desk.scene.writer.browser
    figures["GET /v1/orgs/{org}/devices"], _client = _at_hub(
        hub_time, lambda: _ok(browser.get(f"/v1/orgs/{desk.org}/devices"))
    )
    figures["GET /v1/platform/fleet"], _client = _at_hub(hub_time, lambda: _ok(browser.get("/v1/platform/fleet")))
    print(
        "\n".join(
            f"E-87 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    assert all(len(values) == TRIES for values in figures.values())
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
