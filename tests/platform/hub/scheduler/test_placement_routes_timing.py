"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): the two calls that place a new main session in the
request - `POST /v1/tasks` and `POST /v1/tasks/{task}/prompts` when it creates a main session ([V6] of
`docs/platform/hub-call-inventory.md`) - at a volume like production's, so a change of the placement
(`agent_hub.scheduler.load.decide`) can be measured before and after (task 01a29cae, Review 1 of #1992 at 7b2fefb2).

The estate: the one of `test_runner_version_timing.py` (`DEVICES` online devices assigned to the workgroup, 100,000
tasks, 500,000 ended and 20,000 resting main sessions), and the writer's own subscription and API key with
`OWN_LIMITS` refused orders of them over a week and `REFUSALS` refusals of their fetches over the last two hours by
`REFUSING` devices (the rows the subscription reach of the placement reads, `agent_hub.scheduler.reach`). Only tables
and columns the hub had before #1992 are written, so the file runs on the base unchanged.

Measured at the hub as ADR-1191 section 2 says (`HubTime`), `TRIES` calls each: `POST /v1/tasks` (a new task and its
main session, placed in the request), then for each of those tasks, its main session ended, a follow-up
`POST /v1/tasks/{task}/prompts` (a new main session, placed in the request). Printed per call; the test fails on a
call over 100 ms, the first call of each route included (the slowest: it meets the caches the seed and `quiet` left
cold, V7 of `docs/platform/hub-call-inventory/V7.md`).

Counted as well, independent of the machine: each call reads the disk reservations of the candidates once
(`diskroom.RESERVED_SQL`, after the placement lock in `load.refreshed`); the placement read them twice before V7's
repair, the first time for nothing."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.scheduler import diskroom
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES, V7, HubTime, _at_hub, _estate, _ok
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every request within 100 ms, each single one."""
STATEMENTS = 25
"""The statements printed behind the two calls, those with the most time in all first."""
OWN_LIMITS = 5_000
REFUSING = 10
REFUSALS = REFUSING * 12 * 120
"""The refusals of the own records by `REFUSING` devices at the incident's rate (12 a minute each) over two hours."""
_OWN = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary)
SELECT {V7}, %(owner)s, k, 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'), %(now)s - interval '1 day',
  %(now)s - interval '1 day', true
FROM unnest(ARRAY['claude_subscription', 'anthropic_api_key']) k
ON CONFLICT DO NOTHING
"""
_LIMITS = f"""
WITH d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id, created_at)
SELECT {V7}, CASE WHEN i %% 2 = 0 THEN 'own:' ELSE 'apikey:' END || %(owner)s, 'runner_refused', 'unreadable',
  %(now)s - make_interval(secs => i * 120), %(now)s - make_interval(secs => i * 120) + interval '5 minutes', %(org)s,
  {V7}, d.a[1 + i %% cardinality(d.a)], %(now)s
FROM d, generate_series(1, %(count)s) i
"""
_REFUSALS = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.device ORDER BY id LIMIT %(devices)s) x)
INSERT INTO hub.audit (seq, at, actor_kind, actor_id, device_id, action, result, target_kind, target_id, detail,
  prev_hash, hash)
SELECT %(head)s + i,
  date_trunc('milliseconds', %(at)s - make_interval(secs => %(count)s - i) * 7200 / %(count)s), 'device',
  d.a[1 + i %% cardinality(d.a)], d.a[1 + i %% cardinality(d.a)], 'runner.inbound_rejected', 'rejected', 'credential',
  %(owner)s || CASE WHEN i %% 2 = 0 THEN ':claude_subscription' ELSE ':anthropic_api_key' END,
  '{"source": "credential", "code": "wrap_unauthorized"}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM d, generate_series(1, %(count)s) i
"""
_ENDED = "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s AND state <> 'stopped'"
CREATE = "POST /v1/tasks"
PROMPT = "POST /v1/tasks/{task}/prompts"
"""The owners of the two routes' statements in the hub's own timing (`agent_hub.http.timing.Owner.name`)."""


def _reservation_reads(owner: str) -> int:
    """How many times the hub's statements of `owner` read the disk reservations so far (`diskroom.RESERVED_SQL`)."""
    shape = timing.shape_of(diskroom.RESERVED_SQL)
    return sum(
        item.count
        for item in timing.TIMINGS.snapshot().statements
        if item.owner == owner and item.shape.digest == shape.digest
    )


def _seed(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The writer's own records and their refusals (module docstring), through the test's own owner connection."""
    now = desk.hub.clock()
    values: dict[str, Any] = {"now": now, "owner": desk.scene.writer.id, "org": desk.org}
    with owner.transaction():
        owner.execute(_OWN, values)
        owner.execute(_LIMITS, {**values, "count": OWN_LIMITS})
        found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        head = {"head": int(found[0]), "hash": str(found[1]), "at": max(found[2], now)}
        owner.execute(_REFUSALS, {**values, **head, "count": REFUSALS, "devices": REFUSING})
        owner.execute("ANALYZE hub.credential, hub.access_limit, hub.audit")


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_calls_that_place_a_main_session_answer_within_100_ms_at_production_volume(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    _estate(desk, owner)
    _seed(desk, owner)
    quiet(migrated_db, *SEEDED, "hub.credential", "hub.access_limit", "hub.audit")
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    writer = desk.scene.writer
    tasks: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        tasks.append(response.json()["task"]["task_id"])

    figures: dict[str, list[float]] = {}
    reads = {CREATE: _reservation_reads(CREATE), PROMPT: _reservation_reads(PROMPT)}
    figures["POST /v1/tasks"], _client = _at_hub(hub_time, created)
    reads[CREATE] = _reservation_reads(CREATE) - reads[CREATE]
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND device_id IS NOT NULL", tasks
    )
    assert placed[0][0] == TRIES, "every new task's main session is placed in the request"
    for task in tasks:
        desk.execute(_ENDED, hub.clock(), task)
    remaining = iter(tasks)

    def prompted() -> None:
        _ok(desk.prompt(writer, next(remaining)))

    figures["POST /v1/tasks/{task}/prompts (new main session)"], _client = _at_hub(hub_time, prompted)
    reads[PROMPT] = _reservation_reads(PROMPT) - reads[PROMPT]
    created_again = desk.rows(
        "SELECT count(DISTINCT task_id) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND state <> 'stopped'", tasks
    )
    assert created_again[0][0] == TRIES, "every follow-up created a main session"
    print(
        "\n".join(
            f"E-87 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    # the statements behind the two calls with the most time, from the hub's own timing (`agent_hub.http.timing`)
    shown = sorted(
        (item for item in timing.TIMINGS.snapshot().statements if "/v1/tasks" in item.owner),
        key=lambda item: -item.seconds,
    )
    for item in shown[:STATEMENTS]:
        print(
            f"E-87 statement {item.owner}: {item.count} runs, {item.seconds * 1000:.1f} ms in all, slowest"
            f" {item.largest * 1000:.1f} ms: {item.shape.digest} {item.shape.text[:100]}"
        )
    print(f"E-87 disk reservation reads per {TRIES} calls: {reads}")
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
    # one read of the disk reservations per placement, after its lock (V7): the read before it was replaced unread
    assert reads == {CREATE: TRIES, PROMPT: TRIES}, reads
