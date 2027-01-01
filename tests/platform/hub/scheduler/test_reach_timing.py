"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6), task 01a29cae: the statements the subscription reach
of the placement (`agent_hub.scheduler.reach`, `load.with_reach`) and the start failures without a model access
(`agent_hub.scheduler.health`, `DEVICE_ACCESS`) add, and the two device lists that now count the start failures of
every listed device, each single call within the maximum at a volume far beyond production's.

The estate: the one of `test_runner_version_timing.py` (`DEVICES` online devices, 100,000 tasks, 500,000 ended and
20,000 resting main sessions) and on top `FAILED_NOW` sessions that failed without a model access in the window and
`FAILED_BEFORE` before it, each with an access decision that excluded a subscription for a reason of the device,
`RECORDS` subscription records of the session owner, `HISTORY` audit rows of the devices without an organization over a
week - half of them `runner.inbound_rejected` of those records, half other rows of the devices -, and the refusals of
`REFUSING` devices at the incident's rate over the last two hours (`BURST`), and `LIMITS` refused orders of the
records over a week; every device connected before that week, so every refusal counts as one of its current runner.
Since #4866 also `PLACED` placed VMs that started and were given up in the window, each of another resting session,
every `UNANSWERED_EVERY`-th inside a start without an answer and each session with `REQUESTS_BEFORE` older such
starts, so `health.failures` is measured with the rows of `health.PLACED_SQL` and its probe with a history. The
writer also holds an own subscription and an own API key, with `OWN_LIMITS` refused orders of them over a week and the
refusals of their fetches by the refusing devices at the incident's rate (`reach._OWN_REFUSED`, measured on its own).
The second program's subscriptions stand at the same volume (`_program`): the organization holds `RECORDS` further
records and a primary one, every device holds its credential key and opens further records, the writer holds an own one,
and each kind of refusal is there as often as for the first program; every figure of the reach is taken for both.
Measured (the slowest of `TRIES` calls each): the start failures of every candidate (`health.failures` with the
devices), of every device (the textfile, `health.failures` without), the owners each candidate opens
(`eligibility.owners_by_device`), the subscriptions a session may run on (`reach.subscriptions`), whether it needs one
(`reach.walked`), the devices that open none (`reach.lacking`), the whole check (`load.with_reach`), and the two
HTTP calls `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` at the hub (`HubTime`).

#2397 adds a session of the writer's private organization over the same candidates (`_admin_private`): the writer an
active admin of `ADMIN_ORGS` organizations that release `ADMIN_RELEASED` subscriptions each - the volume bound
`shared.ADMIN_PRIVATE_LIMIT` - and every candidate acting in each of them, so the one rule serves every candidate.
Measured as well: the rule per device (`shared.admin_orgs_by_device`, one statement over every candidate with the
count of the volume bound), what such a session may run on by device (`reach.subscriptions`), the devices that
open none of it (`reach.lacking`) and the whole check with the switch on (`load.with_reach`). Its rows are seeded after
the figures above are taken, so those keep timing the estate they always timed. Each admin organization also holds one
further record of the second program's subscription and every candidate opens such records (`model.program_records`),
so a task pinned to it reads them as well (`reach._records`, Review 2 of #2397 at 008f614); the releases and
those records are the volume bound together.

#3664 adds the operator's pool over the same candidates (`_pool_measured`), seeded last for the same reason: every
second candidate is a platform device, the verified platform log grants the organization the pool, and the writer, an
operator, puts the `RECORDS` further subscriptions of the first program into it that the refusals above name. Measured
as well: the platform state the placement reads (`orgs.logs.platform_state`), the platform devices among the candidates
(`reach._PLATFORM_DEVICES`, its plan printed), the rule with the pool (`shared.released_in`), what a session may run on
by device (`reach.subscriptions`), the devices that open none of it (`reach.lacking`) and the whole check
(`load.with_reach`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.device.features import ADMIN_PRIVATE, PROGRAM_RECORDS
from agent_hub.http import maximum
from agent_hub.models import limits
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import health, load, reach, settings
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_reach import PROGRAM, SECOND, crossing
from tests.platform.hub.scheduler.test_runner_version_timing import (
    SEEDED,
    TRIES,
    V7,
    HubTime,
    _at_hub,
    _checkpoint,
    _copied,
    _estate,
    _ok,
    _slowest,
)
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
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

PLACED = 3000
"""Placed VMs that started and that their source gave up in the window, each of another session: the ends of placed
test VMs of half an hour at a hundred a minute (2026-12-31 had about six test runs a minute)."""
UNANSWERED_EVERY = 10
"""Every tenth of them was given up inside a start that got no answer (`health.PLACED_SQL`); the others ended as a test
run ends."""
REQUESTS_BEFORE = 100
"""Earlier failed starts of each of those sessions, all older than `health.REQUEST_SPAN_SECONDS` before the VM's start:
the history the probe of `health.PLACED_SQL` must not read."""
REQUESTS_INSIDE = 5
"""Failed starts of each of those sessions inside that span that ended before the VM started: what the probe reads of
a session that asked several times and finds no match in."""
_PLACED_STARTS = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device),
  s AS (SELECT x.id, row_number() OVER (ORDER BY x.id) AS i FROM
    (SELECT id FROM hub.session WHERE state <> 'failed' AND id <> %(session)s ORDER BY id LIMIT %(count)s) x)
INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at, retry_at,
  closed_at, disk_mib)
SELECT s.id, d.a[1 + s.i %% cardinality(d.a)], lpad(to_hex(s.i), 16, '0'), 1, 2048, 'work', t.at, t.at, t.at, t.at,
  15360
FROM s, d, LATERAL (SELECT %(now)s::timestamptz - make_interval(secs => 60 + s.i %% %(spread)s) AS at) t
"""
"""One closed work VM start per session, spread over the window; the ticket is the number of the start."""
_PLACED = f"""
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device)
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  reason, created_at, expires_at, started_at, ended_at)
SELECT {V7}, w.seq, x.id, x.task_id, w.caller, d.a[1 + (n.i + 1) % cardinality(d.a)], 1, 2048, 15360, 'cancelled',
  '{health.GIVEN_UP}', w.created_at, w.created_at, w.created_at, w.created_at + interval '30 seconds'
FROM hub.work_start w JOIN hub.session x ON x.id = w.session_id, d,
  LATERAL (SELECT ('x' || w.ticket)::bit(64)::bigint AS i) n
"""
"""The placement of each of those starts on the next device: it started there and its source gave it up."""
_REQUESTS = f"""
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, error_code,
  created_at, decided_at, finished_at)
SELECT {V7}, x.org_id, x.wg_id, x.task_id, x.id, p.source, x.owner_id, 'test.run', 'failed',
  '{health.PLACED_UNANSWERED}', t.at, t.at, t.at + interval '5 minutes'
FROM hub.work_placement p JOIN hub.work_start w ON w.seq = p.work_start JOIN hub.session x ON x.id = p.session_id,
  generate_series(1, %(count)s) g,
  LATERAL (SELECT p.started_at - make_interval(secs => %(before)s + g * %(every)s) AS at) t
WHERE ('x' || w.ticket)::bit(64)::bigint %% %(nth)s = 0
"""
"""Failed starts without an answer of the sessions of every `nth` placement, `count` each, the first `before` +
`every` seconds before the VM started and each ended five minutes after it was made."""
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
  is_primary, owner_kind)
SELECT {V7}, %(owner)s, %(kind)s, 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'),
  %(now)s - interval '1 day', %(now)s - interval '1 day', false, %(owner_kind)s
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
  is_primary, owner_kind)
SELECT {V7}, %(owner)s, k, 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'), %(now)s - interval '1 day',
  %(now)s - interval '1 day', true, %(owner_kind)s
FROM unnest(%(kinds)s::text[]) k
"""
"""The primary records of an owner: the writer's own subscription and API key (Review 1 of #1992 at
a5bd2696: `reach._OWN_REFUSED` reads them), and those of the second program."""
OWN_LIMITS = 5_000
"""Refused orders of the writer's own subscription and API key over a week, spread over the devices."""
_OWN_LIMITS = f"""
WITH d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id, created_at)
SELECT {V7}, (%(keys)s::text[])[1 + i %% cardinality(%(keys)s::text[])], 'runner_refused', 'unreadable',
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
  (%(targets)s::text[])[1 + i %% cardinality(%(targets)s::text[])],
  '{"source": "credential", "code": "wrap_unauthorized"}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM d, generate_series(1, %(count)s) i
"""
"""The refusals of primary records (`<owner>:<kind>`) by the refusing devices at the incident's rate over the last two
hours."""
_KEY = """
INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)
SELECT 'cred', %(org)s, 1, w.device_id, '\\x00', %(admin)s, decode(repeat('00', 64), 'hex'), %(now)s
FROM hub.wg_device w WHERE w.wg_id = %(wg)s AND w.unassigned_seq IS NULL ON CONFLICT DO NOTHING
"""
"""Every candidate holds the organization's credential key, so it opens the organization's records."""
_EPOCH = """
INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %(org)s, 1, %(now)s)
ON CONFLICT DO NOTHING
"""
ADMIN_ORGS = 3
"""#2397: the organizations the writer is an active admin of beside its private organization (`_admin_private`)."""
ADMIN_RELEASED = (shared.ADMIN_PRIVATE_LIMIT - ADMIN_ORGS) // ADMIN_ORGS
"""Further subscriptions of the writer released for each of them: with the one further record of the second program
each of them holds (`_ADMIN_PROGRAM`) together the volume bound (`shared.ADMIN_PRIVATE_LIMIT`), the most a private
organization that is not withheld reaches."""
PROGRAM_KIND = PROGRAM.credential_kind
"""The credential kind of the second program's subscription."""
_ADMIN_ORGS = """
INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)
SELECT x.o, x.o = %(private)s, x.w, %(writer)s, %(now)s, 0, 'h' FROM unnest(%(orgs)s::uuid[], %(wgs)s::uuid[]) x(o, w)
"""
_ADMIN_WGS = """
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT x.w, x.o, true, 0 FROM unnest(%(orgs)s::uuid[], %(wgs)s::uuid[]) x(o, w)
"""
_ADMIN_MEMBERS = """
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT o, %(writer)s, 'user', 'admin', 0 FROM unnest(%(orgs)s::uuid[]) o
UNION ALL SELECT o, w.device_id, 'device', 'device', 0 FROM unnest(%(admin)s::uuid[]) o
  CROSS JOIN hub.wg_device w WHERE w.wg_id = %(wg)s AND w.unassigned_seq IS NULL
"""
_ADMIN_ASSIGNED = """
INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq)
SELECT a, w.device_id, 0 FROM unnest(%(admin_wgs)s::uuid[]) a
  CROSS JOIN hub.wg_device w WHERE w.wg_id = %(wg)s AND w.unassigned_seq IS NULL
"""
_ADMIN_FEATURE = """
UPDATE hub.device SET features = features || %(features)s::text[]
WHERE id IN (SELECT device_id FROM hub.wg_device WHERE wg_id = %(wg)s AND unassigned_seq IS NULL)
"""
_ADMIN_RELEASES = f"""
WITH n AS MATERIALIZED (
    SELECT {V7} AS id, o FROM unnest(%(admin)s::text[]) o, generate_series(1, %(count)s)),
  c AS (
    INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
      is_primary)
    SELECT n.id, %(writer)s, 'claude_subscription', 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'),
      %(now)s - interval '1 day', %(now)s - interval '1 day', false FROM n RETURNING id)
INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)
SELECT c.id, %(writer)s, false, jsonb_build_array(n.o), %(now)s FROM c JOIN n ON n.id = c.id
"""
"""`ADMIN_RELEASED` further subscriptions of the writer per admin organization, each released for that one."""
_ADMIN_PROGRAM = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,
  created_at, is_primary)
SELECT {V7}, o, %(program)s, 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'), %(now)s - interval '1 day', 'org',
  %(now)s - interval '1 day', false FROM unnest(%(admin)s::uuid[]) o
"""
"""One further record of the second program's subscription per admin organization (ADR-1882): what the placement
counts on a device whose runner opens such records (`reach._records`, Review 2 of #2397 at 008f614)."""
SEEDED_HERE = (
    *SEEDED,
    "hub.access_decision",
    "hub.credential",
    "hub.audit",
    "hub.access_limit",
    "hub.work_start",
    "hub.work_placement",
    "hub.operation",
)
ADMIN_SEEDED = (
    "hub.org",
    "hub.org_member",
    "hub.device",
    "hub.wg",
    "hub.wg_device",
    "hub.credential",
    "hub.subscription_use",
)
"""The tables `_admin_private` writes to, analysed before its figures are taken."""
_POOL_DEVICES = "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = ANY(%(platform)s::uuid[])"
_POOL_RELEASES = """
INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)
SELECT c.id, c.owner_id, true, '[]'::jsonb, %(now)s FROM hub.credential c
WHERE c.owner_id = %(writer)s AND c.kind = 'claude_subscription' AND NOT c.is_primary
  AND NOT EXISTS (SELECT 1 FROM hub.subscription_use u WHERE u.credential_id = c.id)
"""
"""The writer's further subscriptions of `_seed` (`RECORDS`; those of `_admin_private` have a use) in the operator's
pool."""
POOL_SEEDED = ("hub.device", "hub.subscription_use", "hub.platform_entry")
"""The tables `_pool_measured` writes to, analysed before its figures are taken."""


def _seed(desk: Desk, owner: psycopg.Connection[Any], task: str, session: str) -> None:
    """The rows of the module docstring on top of `_estate`, through the test's own owner connection, in three steps
    with a checkpoint between them: written at once they left 55 MB free on the disk of a test VM's database (#3004)."""
    now = desk.hub.clock()
    values: dict[str, Any] = {"task": task, "session": session, "now": now, "owner": desk.scene.writer.id}
    window = health.START_WINDOW_SECONDS
    with owner.transaction():
        failed = _copied(owner, _FAILED, "session", _FAILED_VALUES)
        owner.execute(failed, {**values, "count": FAILED_NOW, "offset": 0, "spread": window - 60})
        owner.execute(failed, {**values, "count": FAILED_BEFORE, "offset": window + 60, "spread": 7 * 86400})
        first = {"kind": reach.OWN_SUBSCRIPTION, "owner_kind": "user"}
        owner.execute(_RECORDS, {**values, **first, "count": RECORDS})
        owner.execute(_DECISIONS, values)
        owner.execute(_DECISION_LIMITS, {"since": now - timedelta(seconds=window)})
        owner.execute(_LIMITS, {**values, "org": desk.org, "count": LIMITS})
        # the placed VMs given up in the window, the starts without an answer among them and the older ones (#4866)
        owner.execute(_PLACED_STARTS, {**values, "count": PLACED, "spread": window - 120})
        owner.execute(_PLACED)
        span = health.REQUEST_SPAN_SECONDS
        owner.execute(_REQUESTS, {"count": REQUESTS_BEFORE, "before": span, "every": 600, "nth": 1})
        # inside the span, but ended before the VM started: read by the probe and no match
        owner.execute(_REQUESTS, {"count": REQUESTS_INSIDE, "before": 600, "every": 600, "nth": 1})
        owner.execute(_REQUESTS, {"count": 1, "before": 0, "every": 20, "nth": UNANSWERED_EVERY})
    _checkpoint()
    with owner.transaction():
        found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        head = {"head": int(found[0]), "hash": str(found[1]), "at": max(found[2], now)}
        # a week of rows of every device, half of them refusals, then the burst of the refusing devices
        history = {"count": HISTORY, "span": 7 * 86400, "devices": 100_000, "every": 2}
        # every device connected before the week of rows: every refusal of the week and every refused order is one of
        # its current runner (`reach._ORDERED` reads them all, `reach._REJECTED` those of its window)
        owner.execute("UPDATE hub.device_presence SET connected_at = %s - interval '8 days'", (now,))
        owner.execute(_AUDIT, {**values, **head, **history})
    _checkpoint()
    with owner.transaction():
        _burst(owner, _AUDIT, {**values, "at": head["at"], "every": 1})
        # the writer's own records and their refusals (`reach._OWN_REFUSED`)
        kinds = [reach.OWN_SUBSCRIPTION, reach.OWN_API_KEY]
        owner.execute(_OWN_RECORDS, {**values, "kinds": kinds, "owner_kind": "user"})
        keys = [limits.own_key(desk.scene.writer.id), limits.own_api_key(desk.scene.writer.id)]
        owner.execute(_OWN_LIMITS, {**values, "org": desk.org, "count": OWN_LIMITS, "keys": keys})
        targets = [f"{desk.scene.writer.id}:{kind}" for kind in kinds]
        _burst(owner, _OWN_AUDIT, {**values, "at": head["at"], "targets": targets})
        _program(desk, owner, {**values, "at": head["at"]})
        owner.execute(
            "ANALYZE hub.session, hub.access_decision, hub.credential, hub.audit, hub.access_limit, hub.work_start,"
            " hub.work_placement, hub.operation"
        )


def _burst(owner: psycopg.Connection[Any], statement: str, values: dict[str, Any]) -> None:
    """`BURST` refusals of the refusing devices over the last two hours, after the newest row of the chain."""
    last = owner.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert last is not None
    head = {"head": int(last[0]), "hash": str(last[1]), "count": BURST, "span": 7200, "devices": REFUSING}
    owner.execute(statement, {**values, **head})


def _program(desk: Desk, owner: psycopg.Connection[Any], values: dict[str, Any]) -> None:
    """The second program's subscriptions at the volume of the first one's (module docstring): the organization's
    records and the writer's own one, with the refusals of their orders and of their fetches."""
    writer = desk.scene.writer.id
    held = {**values, "owner": desk.org, "org": desk.org, "kind": PROGRAM_KIND, "owner_kind": "org"}
    owner.execute(_EPOCH, held)
    owner.execute(_KEY, {**held, "admin": desk.scene.admin.id, "wg": desk.wg})
    owner.execute(_ADMIN_FEATURE, {"features": [PROGRAM_RECORDS], "wg": desk.wg})
    owner.execute(_RECORDS, {**held, "count": RECORDS})
    owner.execute(_OWN_RECORDS, {**held, "kinds": [PROGRAM_KIND]})
    owner.execute(_LIMITS, {**held, "count": LIMITS})
    _burst(owner, _AUDIT, {**held, "every": 1})
    owner.execute(_OWN_RECORDS, {**values, "kinds": [PROGRAM_KIND], "owner_kind": "user"})
    keys = [limits.own_key(writer, PROGRAM.family)]
    owner.execute(_OWN_LIMITS, {**values, "org": desk.org, "count": OWN_LIMITS, "keys": keys})
    _burst(owner, _OWN_AUDIT, {**values, "targets": [f"{desk.org}:{PROGRAM_KIND}", f"{writer}:{PROGRAM_KIND}"]})


def _admin_private(desk: Desk, owner: psycopg.Connection[Any]) -> tuple[str, str]:
    """#2397: the writer's private organization (private, the writer its only user member) with a workgroup, and
    `ADMIN_ORGS` organizations the writer is an active admin of, each releasing `ADMIN_RELEASED` further subscriptions
    of the writer; every device of the scene's workgroup acts in each of them with an assigned workgroup and admits such
    orders (`model.admin_private`), so the one rule serves every candidate (`shared.admin_orgs_by_device`). Through the
    test's own owner connection. `(private organization, its workgroup)`."""
    private, private_wg = new_id(), new_id()
    admin = [new_id() for _ in range(ADMIN_ORGS)]
    admin_wgs = [new_id() for _ in admin]
    values: dict[str, Any] = {
        "private": private,
        "writer": desk.scene.writer.id,
        "now": desk.hub.clock(),
        "orgs": [private, *admin],
        "wgs": [private_wg, *admin_wgs],
        "admin": admin,
        "admin_wgs": admin_wgs,
        "wg": desk.wg,
        "features": [ADMIN_PRIVATE],
        "count": ADMIN_RELEASED,
        "program": PROGRAM_KIND,
    }
    seeds = (_ADMIN_ORGS, _ADMIN_WGS, _ADMIN_MEMBERS, _ADMIN_ASSIGNED, _ADMIN_FEATURE, _ADMIN_RELEASES, _ADMIN_PROGRAM)
    with owner.transaction():
        for statement in seeds:
            owner.execute(statement, values)
    return private, private_wg


def _admin_figures(
    desk: Desk, connection: psycopg.Connection[Any], candidates: list[Any], private: str, private_wg: str
) -> dict[str, list[float]]:
    """#2397: the reach of a new session of the writer's private organization over `candidates`, each serving the
    admin organizations at the volume bound (`_admin_private`), judged by the one rule per device; each figure the
    `TRIES` calls of `_slowest`. The whole check runs with the hub's configuration bound (the switch
    `admin_private_accesses` on, as the routes bind it)."""
    writer, now, walk = desk.scene.writer.id, desk.hub.clock(), reach.Walk(reach.AUTO)
    devices = [item.device_id for item in candidates]
    served = shared.admin_orgs_by_device(connection, private, writer, devices, on=True)
    assert len(served) == len(devices)  # every candidate serves them, none is withheld
    found = reach.subscriptions(connection, private, writer, walk, devices, now=now, private=True)
    assert found.served is not None
    assert len(found.released) == ADMIN_ORGS * ADMIN_RELEASED
    assert len(reach.lacking(connection, devices, found, now)) < len(devices)
    assert reach.walked(connection, None, writer).reaches()  # `load.with_reach` below judges the session
    pinned = reach.subscriptions(connection, private, writer, SECOND, devices, now=now, private=True)
    assert len(pinned.released) == ADMIN_ORGS  # each admin organization's further record, none withheld
    assert all(pinned.counts(device, record) for device in devices for record, _org in pinned.released)
    union = sorted({org for orgs in served.values() for org in orgs})
    figures = {
        "shared.withheld_sets": _slowest(lambda: shared.withheld_sets(connection, private, [tuple(union)])),
        "shared.released_in (private and its admin organizations)": _slowest(
            lambda: shared.released_in(connection, [private, *union], None, kinds=shared.KINDS, private=private)
        ),
        "shared.admin_orgs_by_device": _slowest(
            lambda: shared.admin_orgs_by_device(connection, private, writer, devices, on=True)
        ),
        "reach.subscriptions (admin's private organization)": _slowest(
            lambda: reach.subscriptions(connection, private, writer, walk, devices, now=now, private=True)
        ),
        "reach.lacking (admin's private organization)": _slowest(
            lambda: reach.lacking(connection, devices, found, now)
        ),
        "reach.subscriptions (admin's private organization, second program)": _slowest(
            lambda: reach.subscriptions(connection, private, writer, SECOND, devices, now=now, private=True)
        ),
        "reach.lacking (admin's private organization, second program)": _slowest(
            lambda: reach.lacking(connection, devices, pinned, now)
        ),
    }
    settings.bind(desk.hub.config)
    try:
        figures["load.with_reach (admin's private organization)"] = _slowest(
            lambda: load.with_reach(connection, candidates, private_wg, writer, task=None, now=now)
        )
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(reach, "walked", lambda *_args, **_options: SECOND)
            figures["load.with_reach (admin's private organization, second program)"] = _slowest(
                lambda: load.with_reach(connection, candidates, private_wg, writer, task=None, now=now)
            )
    finally:
        settings.unbind()
    return figures


def _admin_measured(
    desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase, candidates: list[Any]
) -> dict[str, list[float]]:
    """#2397: seeds `_admin_private` once the other figures are taken (its rows would change the plans of the statements
    those figures time), quiets its tables and takes `_admin_figures` on a fresh connection of the hub's pool."""
    private, private_wg = _admin_private(desk, owner)
    quiet(database, *ADMIN_SEEDED)
    with desk.hub.pool.connection() as connection:
        return _admin_figures(desk, connection, candidates, private, private_wg)


def _pool_figures(
    desk: Desk, connection: psycopg.Connection[Any], candidates: list[Any], platform: Sequence[str]
) -> dict[str, list[float]]:
    """#3664: the reach of a new session of the writer over `candidates`, of which the devices `platform` are platform
    devices, with the operator's pool granted and filled (`_pool_measured`); each figure the `TRIES` calls of
    `_slowest`. The whole check runs with the hub's configuration bound, by which it reads the platform state."""
    writer, now, walk = desk.scene.writer.id, desk.hub.clock(), reach.Walk(reach.AUTO)
    root, devices = desk.hub.config.platform_root_key, [item.device_id for item in candidates]
    state = platform_state(connection, root)
    assert state is not None
    assert state.operator_subscribed(desk.org)
    found = reach.subscriptions(connection, desk.org, writer, walk, devices, now=now, platform=state)
    assert len(found.released) == RECORDS
    # each of them on the platform devices alone
    assert {device for device in devices if found.counts(device, found.released[0][0])} == set(platform)
    plan = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {reach._PLATFORM_DEVICES}", (devices,)).fetchall()
    print("\n".join(["reach._PLATFORM_DEVICES:", *(str(line[0])[:200] for line in plan)]))
    figures = {
        "orgs.logs.platform_state": _slowest(lambda: platform_state(connection, root)),
        "reach._PLATFORM_DEVICES": _slowest(lambda: connection.execute(reach._PLATFORM_DEVICES, (devices,)).fetchall()),
        "shared.released_in (operator's pool)": _slowest(
            lambda: shared.released_in(connection, [desk.org], state, kinds=shared.KINDS, private=desk.org)
        ),
        "reach.subscriptions (operator's pool)": _slowest(
            lambda: reach.subscriptions(connection, desk.org, writer, walk, devices, now=now, platform=state)
        ),
        "reach.lacking (operator's pool)": _slowest(lambda: reach.lacking(connection, devices, found, now)),
    }
    settings.bind(desk.hub.config)
    try:
        figures["load.with_reach (operator's pool)"] = _slowest(
            lambda: load.with_reach(connection, candidates, desk.wg, writer, task=None, now=now)
        )
    finally:
        settings.unbind()
    return figures


def _pool_measured(
    desk: Desk, fleet: Fleet, owner: psycopg.Connection[Any], database: HubDatabase, candidates: list[Any]
) -> dict[str, list[float]]:
    """#3664: every second candidate made a platform device and the writer's records put into the operator's pool
    through the test's own owner connection, the pool granted by an entry of the platform log (the writer is an operator
    since `grant_operator`), all after the other figures; then `_pool_figures` on a connection of the hub's pool."""
    platform = [item.device_id for item in candidates[::2]]
    values: dict[str, Any] = {"platform": platform, "writer": desk.scene.writer.id, "now": desk.hub.clock()}
    with owner.transaction():
        assert owner.execute(_POOL_DEVICES, values).rowcount == len(platform)
        assert owner.execute(_POOL_RELEASES, values).rowcount == RECORDS
    fleet.platform.post({"type": "org_operator_subscriptions", "org": desk.org, "granted": True})
    quiet(database, *POOL_SEEDED)
    with desk.hub.pool.connection() as connection:
        return _pool_figures(desk, connection, candidates, platform)


def _reach_figures(
    desk: Desk, connection: psycopg.Connection[Any], devices: Sequence[str], found: reach.Subscriptions, name: str
) -> dict[str, list[float]]:
    """The reads of the devices that open none of `found`, the subscriptions of one program (`name`) at the volume of
    the module docstring: each statement on its own, then the whole judgment (`reach.lacking`)."""
    now = desk.hub.clock()
    own, targets = found.own_keys(), found.targets()
    mine = {
        "devices": devices,
        "since": now - timedelta(seconds=reach.REJECTED_SECONDS),
        "refusals": list(health.DEVICE_REFUSALS),
        "owner": desk.scene.writer.id,
        "keys": [key for key, _owner, _kind in own],
        "kinds": [kind for _key, _owner, kind in own],
    }
    released = {
        "devices": devices,
        "targets": [target for target, _record in targets],
        "records": [record for _target, record in targets],
        "since": mine["since"],
        "refusals": mine["refusals"],
    }
    for statement, params in ((reach._OWN_REFUSED, mine), (reach._ORDERED, released)):
        # the refused orders count, and of the own records the burst as well
        assert len({device for device, _key in reach.refusals(connection, statement, params)}) > REFUSING
    rejected = reach.refusals(connection, reach._REJECTED, released)
    # the burst, and for the first program's records the week of rows as well (`_AUDIT`)
    assert len({device for device, _record in rejected}) >= REFUSING
    assert {record for _device, record in rejected} == {record for record, _owner in found.released}
    return {
        f"reach._OWN_REFUSED ({name})": _slowest(lambda: reach.refusals(connection, reach._OWN_REFUSED, mine)),
        f"reach._ORDERED ({name})": _slowest(lambda: reach.refusals(connection, reach._ORDERED, released)),
        f"reach._REJECTED ({name})": _slowest(lambda: reach.refusals(connection, reach._REJECTED, released)),
        f"eligibility.owners_by_device ({name})": _slowest(
            lambda: owners_by_device(connection, devices, found.owners())
        ),
        f"reach.lacking ({name})": _slowest(lambda: reach.lacking(connection, devices, found, now)),
    }


def _counted_by_index(connection: Any, now: Any, devices: list[str]) -> None:
    """The count holds every failure in the window, none before it, and every placed VM given up inside a start
    without an answer, and the probe of each placement of `health.PLACED_SQL` reads the partial index of the failed
    starts without an answer. The placements themselves are all of the window here, so the planner may read their
    table whole."""
    counted = health.failures(connection, now, devices)
    assert sum(counted.values()) == FAILED_NOW + PLACED // UNANSWERED_EVERY
    chosen = "= ANY(%(devices)s::uuid[])"
    statement = health.FAILURES_SQL.format(
        sessions=f"f.device_id {chosen}", operations=f"o.device_id {chosen}", placements=f"p.target {chosen}"
    )
    asked = {**health.params(now), "devices": sorted(devices)}
    plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {statement}", asked).fetchall())
    assert "operation_placed_unanswered" in plan, plan


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_subscription_reach_and_the_access_failures_answer_within_the_maximum_at_production_volume(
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
    crossing(desk)  # the writer's own subscription bars nothing, so every record is read
    quiet(migrated_db, *SEEDED_HERE)
    now, online, writer = hub.clock(), hub.config.device_online_seconds, desk.scene.writer.id
    figures: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        candidates = load.refreshed(connection, load.candidates(connection, desk.wg, now, online), locked=False)
        devices = [item.device_id for item in candidates]
        assert len(devices) > 300
        _counted_by_index(connection, now, devices)
        figures["health.failures (candidates)"] = _slowest(lambda: health.failures(connection, now, devices))
        figures["health.failures (textfile)"] = _slowest(lambda: health.failures(connection, now))
        auto = reach.Walk(reach.AUTO)
        found = reach.subscriptions(connection, desk.org, writer, auto, devices, now=now)
        assert (found.own, found.api_key) == (writer, writer)
        rows = connection.execute(
            "SELECT id FROM hub.credential WHERE owner_id = %s AND NOT is_primary", (writer,)
        ).fetchall()
        records = reach.Subscriptions(tuple((str(row[0]), writer) for row in rows), writer, writer)
        assert len(records.released) == RECORDS
        program = reach.subscriptions(connection, desk.org, writer, SECOND, devices, now=now)
        assert (len(program.released), program.own) == (RECORDS + 1, writer)
        assert all(program.counts(device, record) for device in devices for record, _owner in program.released)
        figures.update(_reach_figures(desk, connection, devices, records, "first program"))
        figures.update(_reach_figures(desk, connection, devices, program, "second program"))
        figures["reach.subscriptions (first program)"] = _slowest(
            lambda: reach.subscriptions(connection, desk.org, writer, auto, devices, now=now)
        )
        figures["reach.subscriptions (second program)"] = _slowest(
            lambda: reach.subscriptions(connection, desk.org, writer, SECOND, devices, now=now)
        )
        figures["reach.walked"] = _slowest(lambda: reach.walked(connection, task, writer))
        with monkeypatch.context() as patched:
            patched.setattr(reach, "walked", lambda *_args, **_options: SECOND)
            figures["load.with_reach (second program)"] = _slowest(
                lambda: load.with_reach(connection, candidates, desk.wg, writer, task=task, now=now)
            )
            patched.undo()
            patched.setattr(reach, "subscriptions", lambda *_args, **_options: records)
            figures["load.with_reach (first program)"] = _slowest(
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
    built(browser)  # the stored answer of the estate (`agent_hub.platform.fleet_store`)
    figures["GET /v1/platform/fleet"], _client = _at_hub(hub_time, lambda: _ok(browser.get("/v1/platform/fleet")))
    # #2397 and #3664, each seeded after the figures before it so their statements read the estate they always read
    figures.update(
        _admin_measured(desk, owner, migrated_db, candidates)
        | _pool_measured(desk, fleet, owner, migrated_db, candidates)
    )
    print(
        "\n".join(
            f"E-87 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    assert all(len(values) == TRIES for values in figures.values())
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
