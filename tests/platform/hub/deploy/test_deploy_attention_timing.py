"""U-HUB-deploy (attention timing, ADR-1191, ADR-849 section 7): the reads and writes of the attention records of open
deploy requests answer within the maximum in the hub's process, on a real PostgreSQL, at a volume above production's.

Volume (synthetic): 20,000 other organizations with one workgroup each and 100,000 deploy targets in them; 10,000 of
the targets have an open proposal with ten asked people each (100,000 attention records, each person an active member
with an unrevoked access, so the job ends none of them), the other 90,000 an expired one (200,000 entries in all);
100,000 task attention records of other organizations; and in the scene's organization 20,000 task attention records
and 12,000 deploy records of the measured reader, more than the list's `total` counts (`attention.MINE_TOTAL_MAX`),
over 400 workgroups the reader reads beside the scene's own.

Measured around the hub app's whole ASGI stack (`Timer` of `tests/platform/hub/auth/test_approval_passkeys_timing.py`,
ADR-1191 section 2), `CALLS` calls each after the warm ones: `GET /v1/orgs/{org}/deploy-attention` (the first page, a
later one, the last one with `LAST` records left, and the list of a member without a record),
`GET /v1/orgs/{org}/attention/summary` (with the count of the deploy records) and `GET /v1/me/attention/summary` (the
same counters for every org of the caller, the violation V14), the two device writes that derive a target's records
(`POST .../proposals`, `PUT .../status`), and the two member writes that derive them since #1925 (`PUT .../ask` and
`POST .../retire` of a target with an open request). The job `deploy.attention` is held to the same bound per
statement: the three statements of its look for due targets (`attention.due`: `_EXPIRED`, one page of `_OPEN_PAGE`,
the first and one in the middle, and one page of `_LOST_PAGE`) and the derivation of one target whose ten records stand
(`attention.refresh`), each timed `CALLS` times in a transaction rolled back, and so is the one statement of the
previous hub code in place of the pages (`PREVIOUS_OPEN`). Every one of them stays below the maximum, and the suite's
statement guard holds every statement to the same bound.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import attention, entries
from agent_hub.device.tasks import encode_cursor
from agent_hub.http import limits
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.deploy.support import Bench as Desk
from tests.platform.hub.quiet import quiet

CALLS = 200
ORGS = 20_000
TARGETS = 100_000
OPEN = 10_000
ASKED = 10
TASKS = 100_000
OWN_TASKS = 20_000
OWN_DEPLOYS = 12_000
OWN_WORKGROUPS = 400
LAST = 5
PREVIOUS_OPEN = "SELECT DISTINCT target_id FROM hub.deploy_entry WHERE kind = 'proposal' AND not_after > %(now)s"
"""The look of the hub code before #3162, which runs on this schema until the new hub starts and after a step back."""
VOLUME = """
CREATE TEMP TABLE seed_org AS SELECT gen_random_uuid() AS org, gen_random_uuid() AS wg, k
FROM generate_series(1, %(orgs)s) AS k;
INSERT INTO hub.wg (id, org_id, is_default, created_seq) SELECT wg, org, true, 1 FROM seed_org;
CREATE TEMP TABLE seed_target AS SELECT gen_random_uuid() AS id, o.org, o.wg, t AS n
FROM generate_series(1, %(targets)s) AS t JOIN seed_org o ON o.k = 1 + (t %% %(orgs)s);
INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch, header_text,
  ct, sig, created_by, created_at, updated_by, updated_at)
SELECT id, org, wg, 'ssh-ed25519 ' || repeat('A', 68), decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'),
  '{}', 1, 1, '{}', decode(repeat('03', 200), 'hex'), decode(repeat('04', 64), 'hex'), gen_random_uuid(), %(now)s,
  gen_random_uuid(), %(now)s
FROM seed_target;
INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, entry, received_at)
SELECT t.id, s, gen_random_uuid(), t.org, t.wg, 'proposal', md5(t.id::text || s) || md5(s || t.id::text),
  CASE WHEN t.n <= %(open)s AND s = 2 THEN %(now)s + interval '20 hours' ELSE %(now)s - interval '2 hours' END,
  %(entry)s, %(now)s - interval '4 hours'
FROM seed_target t, generate_series(1, 2) s;
CREATE TEMP TABLE seed_person AS SELECT t.id AS target, t.org, t.wg, gen_random_uuid() AS person
FROM seed_target t, generate_series(1, %(asked)s) WHERE t.n <= %(open)s;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) SELECT org, person, 'user', 'member', 1
FROM seed_person;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) SELECT wg, person, 'read', 1 FROM seed_person;
UPDATE hub.deploy_target t SET ask = p.people FROM (SELECT target, array_agg(person) AS people FROM seed_person
GROUP BY target) p WHERE t.id = p.target;
INSERT INTO hub.deploy_attention (target_id, user_id, org_id, wg_id, request, not_after, since)
SELECT p.target, p.person, p.org, p.wg, e.request, e.not_after, %(now)s - interval '4 hours'
FROM seed_person p JOIN hub.deploy_entry e ON e.target_id = p.target AND e.seq = 2;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT gen_random_uuid(), o.org, o.wg, gen_random_uuid(),
  (ARRAY['needs_decision','blocked','working','done'])[1 + i %% 4], 'question',
  %(now)s - make_interval(mins => i %% 5000), 1, 0, 0, %(now)s
FROM generate_series(1, %(tasks)s) AS i JOIN seed_org o ON o.k = 1 + (i %% %(orgs)s);
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, CASE WHEN i %% 10 = 0 THEN %(reader)s ELSE gen_random_uuid() END,
  (ARRAY['needs_decision','blocked','working','done'])[1 + i %% 4], 'question',
  %(now)s - make_interval(mins => i %% 5000), 1, 0, 0, %(now)s
FROM generate_series(1, %(own_tasks)s) AS i;
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT own, %(org)s, false, 1 FROM unnest(%(own_wgs)s::uuid[]) own;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT own, %(reader)s, 'read', 1 FROM unnest(%(own_wgs)s::uuid[]) own;
INSERT INTO hub.deploy_attention (target_id, user_id, org_id, wg_id, request, not_after, since)
SELECT own.target, %(reader)s, %(org)s, (%(own_wgs)s::uuid[])[1 + i %% cardinality(%(own_wgs)s::uuid[])],
  md5(i::text) || md5((i + 1)::text),
  %(now)s + interval '20 hours', %(now)s - make_interval(secs => i::integer)
FROM unnest(%(own_targets)s::uuid[]) WITH ORDINALITY AS own(target, i);
ANALYZE hub.wg, hub.org_member, hub.wg_access, hub.deploy_target, hub.deploy_entry, hub.deploy_attention,
  hub.task_attention
"""
SEEDED = (
    "hub.wg",
    "hub.org_member",
    "hub.wg_access",
    "hub.deploy_target",
    "hub.deploy_entry",
    "hub.deploy_attention",
    "hub.task_attention",
)


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def timed_statement(connection: psycopg.Connection[Any], run: Any) -> list[float]:
    """The durations of `CALLS` runs of `run(connection)`, each in a transaction rolled back, after 20 warm ones."""
    found: list[float] = []
    for index in range(CALLS + 20):
        with connection.transaction(force_rollback=True):
            started = time.perf_counter()
            run(connection)
            took = time.perf_counter() - started
        if index >= 20:
            found.append(took)
    return found


def member_writes(bench: Desk, target: str, state: dict[str, Any]) -> tuple[Any, Any, Any]:
    """The two member writes that derive a target's records: the ask call, the retire call and the retire reset."""
    scene = bench.desk.scene
    people = ([scene.reader.id, scene.writer.id], [scene.reader.id])
    state["version"] = 1

    def ask() -> Any:
        """A change of the people to ask of the target with its open request: each call drops or adds one person, so
        every call deletes or inserts a record (an added person was told before and is not told again)."""
        answer = ok(
            scene.writer.browser.put(
                f"/v1/deploy-targets/{target}/ask",
                json={"ask": people[state["version"] % 2], "expected_version": state["version"]},
            )
        )
        state["version"] = answer["version"]
        return answer

    def retire() -> Any:
        return ok(scene.writer.browser.post(f"/v1/deploy-targets/{state['retire']}/retire", json={}))

    def retire_reset() -> None:
        """A fresh target of the scene with an open request and two records, which the measured call retires."""
        fresh, its_device = bench.created(scene.writer, ask=[scene.reader.id, scene.writer.id])
        proposal, _ = bench.proposal(fresh, its_device)
        ok(bench.post_entry("proposal", its_device, fresh, proposal), 201)
        state["retire"] = fresh
        state["retired"] = state.get("retired", 0) + 1

    return ask, retire, retire_reset


def edge_pages(bench: Desk, values: dict[str, Any]) -> dict[str, Any]:
    """The list's calls that find few records in the whole volume, each with its rows and its total checked: the last
    page of the measured reader (`VOLUME` lets the record of the n-th own target wait n seconds, the longest first), and
    the list of a member no request asks. Both stand before the writes, which add records of these two people."""
    scene, path = bench.desk.scene, f"/v1/orgs/{values['org']}/deploy-attention"
    cursor = encode_cursor(values["now"] - timedelta(seconds=LAST + 1), values["own_targets"][LAST])

    def last_page() -> Any:
        found = ok(scene.reader.browser.get(path, params={"limit": "100", "before": cursor}))
        assert (len(found["items"]), found["next_before"]) == (LAST, None)
        assert found["total"] == attention.MINE_TOTAL_MAX + 1  # the total counts the whole list
        return found

    def nothing() -> Any:
        found = ok(scene.writer.browser.get(path, params={"limit": "100"}))
        assert (found["items"], found["next_before"], found["total"]) == ([], None, 0)
        return found

    return {
        "GET /v1/orgs/{org}/deploy-attention (the last page)": last_page,
        "GET /v1/orgs/{org}/deploy-attention (without a record)": nothing,
    }


@pytest.mark.timing
def test_the_deploy_attention_reads_and_writes_stay_below_the_maximum(
    bench: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    for kind in entries.PER_HOUR:
        monkeypatch.setitem(entries.PER_HOUR, kind, 10_000_000)
    hub, scene = bench.hub, bench.desk.scene
    target, device = bench.created(scene.writer, ask=[scene.reader.id, scene.writer.id])
    sample, _ = bench.proposal(target, device)
    values = {
        "now": hub.clock(),
        "orgs": ORGS,
        "targets": TARGETS,
        "open": OPEN,
        "asked": ASKED,
        "tasks": TASKS,
        "own_tasks": OWN_TASKS,
        "own_wgs": [uuid7() for _ in range(OWN_WORKGROUPS)],
        "own_targets": [uuid7() for _ in range(OWN_DEPLOYS)],
        "org": scene.org,
        "wg": bench.wg,
        "reader": scene.reader.id,
        "entry": canonical(sample).decode("ascii"),
    }
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    timed = Bench(timer)
    state: dict[str, Any] = {}
    org = scene.org

    def later_page() -> Any:
        first = ok(scene.reader.browser.get(f"/v1/orgs/{org}/deploy-attention", params={"limit": "50"}))
        assert first["total"] == attention.MINE_TOTAL_MAX + 1  # the measured count runs to its bound
        state["cursor"] = first["next_before"]

    def entry_reset(kind: str) -> Any:
        def reset() -> None:
            state[kind] = bench.proposal(target, device)[0] if kind == "proposal" else bench.status(target, device)

        return reset

    ask, retire, retire_reset = member_writes(bench, target, state)
    timed.routes = {
        **edge_pages(bench, values),
        "GET /v1/orgs/{org}/deploy-attention": lambda: ok(
            scene.reader.browser.get(f"/v1/orgs/{org}/deploy-attention", params={"limit": "100"})
        ),
        "GET /v1/orgs/{org}/deploy-attention (a later page)": lambda: ok(
            scene.reader.browser.get(
                f"/v1/orgs/{org}/deploy-attention", params={"limit": "100", "before": state["cursor"]}
            )
        ),
        "GET /v1/orgs/{org}/attention/summary": lambda: ok(
            scene.reader.browser.get(f"/v1/orgs/{org}/attention/summary")
        ),
        "GET /v1/me/attention/summary": lambda: ok(scene.reader.browser.get("/v1/me/attention/summary")),
        "POST /v1/deploy-targets/{id}/proposals": lambda: ok(
            bench.post_entry("proposal", device, target, state["proposal"]), 201
        ),
        "PUT /v1/deploy-targets/{id}/status": lambda: ok(
            bench.post_entry("status", device, target, state["status"]), 201
        ),
        "PUT /v1/deploy-targets/{id}/ask": ask,
        "POST /v1/deploy-targets/{id}/retire": retire,
    }
    timed.resets = {
        "GET /v1/orgs/{org}/deploy-attention (a later page)": later_page,
        "POST /v1/deploy-targets/{id}/proposals": entry_reset("proposal"),
        "PUT /v1/deploy-targets/{id}/status": entry_reset("status"),
        "POST /v1/deploy-targets/{id}/retire": retire_reset,
    }
    measured = {name: timed.measure(name, calls=CALLS) for name in timed.routes}
    # the job `deploy.attention`: its look for due targets, and one target whose ten records stand
    standing = owner.execute(
        "SELECT target_id FROM hub.deploy_attention WHERE org_id <> %s GROUP BY target_id LIMIT 1", (org,)
    ).fetchone()
    assert standing is not None
    middle = owner.execute(
        "SELECT target_id, user_id FROM hub.deploy_attention ORDER BY target_id, user_id OFFSET %s LIMIT 1",
        (OPEN * ASKED // 2,),
    ).fetchone()
    assert middle is not None
    halfway = owner.execute(
        "SELECT not_after, target_id FROM hub.deploy_entry WHERE kind = 'proposal' AND not_after > %s"
        " ORDER BY not_after, target_id OFFSET %s LIMIT 1",
        (hub.clock(), OPEN // 2),
    ).fetchone()
    assert halfway is not None
    with hub.pool.connection() as connection:
        started = time.perf_counter()
        found = attention.due(connection, hub.clock())
        print("ms the whole look of one pass (every page, not one statement)", (time.perf_counter() - started) * 1000)
        # the open targets, the scene's own and the retired ones of the retire call (whose proposals `_OPEN_PAGE`
        # still names; their derivation finds no open request), none of them to end
        assert len(found) == OPEN + 1 + state["retired"]
        now = {"now": hub.clock()}
        measured["job deploy.attention: the expired records (_EXPIRED)"] = timed_statement(
            connection, lambda c: c.execute(attention._EXPIRED, now).fetchall()
        )
        for name, cursor in (("the first", (now["now"], attention._LAST)), ("a middle", halfway)):
            measured[f"job deploy.attention: {name} page of the open proposals (_OPEN_PAGE)"] = timed_statement(
                connection,
                lambda c, cursor=cursor: c.execute(attention._OPEN_PAGE, (*cursor, attention.OPEN_PAGE)).fetchall(),
            )
        measured["job deploy.attention: the open proposals in one statement (PREVIOUS_OPEN)"] = timed_statement(
            connection, lambda c: c.execute(PREVIOUS_OPEN, now).fetchall()
        )
        measured["job deploy.attention: one page of the access look (_LOST_PAGE)"] = timed_statement(
            connection, lambda c: c.execute(attention._LOST_PAGE, (*middle, attention.LOST_PAGE)).fetchall()
        )
        measured["job deploy.attention: one target with ten standing records (refresh)"] = timed_statement(
            connection, lambda c: attention.refresh(c, UUID(str(standing[0])), hub.clock())
        )
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}


HISTORY = 300_000
LONG_HISTORY = """
INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, deployed, entry, received_at)
SELECT %(with_proposal)s, 1, gen_random_uuid(), %(org)s, %(wg)s, 'proposal', %(request)s, %(now)s + interval '20 hours',
  NULL, '{}', %(now)s;
INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, deployed, entry, received_at)
SELECT t.target, s + t.first, gen_random_uuid(), %(org)s, %(wg)s, 'status', NULL, NULL, '', '{}', %(now)s
FROM (VALUES (%(with_proposal)s::uuid, 1), (%(without)s::uuid, 0)) AS t(target, first),
  generate_series(1, %(history)s) AS s;
ANALYZE hub.deploy_entry
"""


@pytest.mark.timing
def test_a_target_with_a_long_status_history_finds_its_open_request_by_index(
    bench: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The look for a target's open request (`attention.open_request`: `_NEWEST_PROPOSAL` and `_DEPLOYED`), which every
    status append, ask, retirement and the job run, reads one range of `deploy_entry_proposal` and of
    `deploy_entry_deployed`, not the target's history: a target with `HISTORY` statuses after its newest proposal and
    one with `HISTORY` statuses and no proposal stay below the maximum per statement, and the plans use the two
    indexes."""
    hub, scene = bench.hub, bench.desk.scene
    with_proposal, without = uuid7(), uuid7()
    request = "ab" * 32
    values = {
        "with_proposal": with_proposal,
        "without": without,
        "org": scene.org,
        "wg": bench.wg,
        "request": request,
        "now": hub.clock(),
        "history": HISTORY,
    }
    for statement in LONG_HISTORY.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, "hub.deploy_entry")
    for sql, index in (
        (attention._NEWEST_PROPOSAL, "deploy_entry_proposal"),
        (attention._DEPLOYED, "deploy_entry_deployed"),
    ):
        params = (with_proposal,) if sql is attention._NEWEST_PROPOSAL else (with_proposal, 1, request)
        plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + sql, params).fetchall())
        assert index in plan, plan
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        for name, target in (("after its newest proposal", with_proposal), ("without a proposal", without)):
            measured[f"_NEWEST_PROPOSAL, {HISTORY} statuses {name}"] = timed_statement(
                connection, lambda c, target=target: c.execute(attention._NEWEST_PROPOSAL, (target,)).fetchone()
            )
        measured[f"_DEPLOYED, {HISTORY} statuses after the proposal, none naming it"] = timed_statement(
            connection, lambda c: c.execute(attention._DEPLOYED, (with_proposal, 1, request)).fetchone()
        )
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
