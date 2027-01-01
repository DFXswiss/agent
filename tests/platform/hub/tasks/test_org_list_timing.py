"""U-HUB-tasks (ADR-1191, contracts/changes/org-tasks-list.md): every request of `GET /v1/orgs/{org}/tasks` answers
within the maximum in the hub's process, on a real PostgreSQL (the test marked `timing`), and the list of one task state
reads its attention records from their index alone (the test of every run, on `PLAN_TASKS` tasks, judging no time).

Volume (synthetic, written as the superuser without the triggers): `TASKS` tasks of the measured organization in
`WORKGROUPS` workgroups, half of them in one and none in the last, and as many tasks of another organization; each task
with its attention record, a main session and its title event, every third with a pull request link. One reader reads
`READABLE` of the workgroups and owns every seventh task, the other reads only one small workgroup, whose tasks are
assigned to that person where they have one: every filter but those of `NO_MATCH` leaves tasks for both, up to tens of
thousands. A third person reads the same `READABLE` workgroups and owns only `FEW_OWN` tasks, spread over them.

Measured around the hub app's whole ASGI stack (`Timer`, ADR-1191 section 2): `CALLS` calls of the first page of 10 and
of 200 tasks per filter, and of the second where the filter leaves one - of 10 tasks always for the reader of many
workgroups -, every single one below the maximum, and so is every other request since the timer is in place, the first
one and the `WARM` ones too; the suite's statement guard holds every statement to the same bound. Two
kinds of pages find few tasks in the whole volume: the own tasks of the third person (`FEW`), and the last page of the
reader of many workgroups (`ENDS`), whose cursor leaves `LAST` tasks while the total still counts the whole list. The
slowest trees of the query language found on this route are four of the filters, one that half of the tasks match, two
that none does and one of 49 different `linkedTasks` that few tasks match; two more hold 24 pairs of such a list and
another clause, and two 15 pairs of such a list or a topic and another clause, which no single test of the lists
decides. Two more hold lists as long as they get, 49 tasks with nearly `links.LIST_MAX` links each: one list or the
other, and 24 pairs of two such lists. All the worst trees are in `test_query_cost.py`. The history of the figures is
in the hub call inventory (`V-PR3275.md`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.attention.derive import SITUATIONS
from agent_hub.device.tasks import encode_cursor
from agent_hub.http import limits
from agent_hub.tasks import query, read
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk

CALLS = 20
WARM = 2
WORKGROUPS = 450
READABLE = 400
TASKS = 100_000
PLAN_TASKS = 10_000
"""Tasks of each organization in the test of every run: enough that the planner chooses the index as at `TASKS`."""
_ID = "('0193{kind}-0000-7000-8000-' || lpad(to_hex({value}), 12, '0'))::uuid"
WG, TASK, SESSION, EVENT, TOPIC, PERSON, LINK = (_ID.replace("{kind}", f"c00{index}") for index in range(7))
VOLUME = f"""
SET session_replication_role = replica;
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT {WG.format(value="g")}, CASE WHEN g <= %(workgroups)s THEN %(org)s::uuid ELSE {WG.format(value="0")} END,
  false, 1
FROM generate_series(1, %(workgroups)s + 1) g;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT {WG.format(value="g")}, person, 'write', 1
FROM generate_series(1, %(readable)s) g, unnest(ARRAY[%(writer)s, %(few)s]::uuid[]) person;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) SELECT {WG.format(value="7")}, %(reader)s, 'read', 1;
CREATE TEMP TABLE seed AS SELECT g, {TASK.format(value="g")} AS id, g <= %(tasks)s AS own, w,
  %(now)s::timestamptz - (g::bigint * 7919 %% (2 * %(tasks)s))
    * CASE WHEN w = 7 THEN interval '1 second' ELSE interval '97 seconds' END AS at,
  (ARRAY['closed','closed','idle','working','closed','idle','failed','closed','scheduling','closed'])[1 + (g / 3) %% 10]
  AS state FROM generate_series(1, 2 * %(tasks)s) g CROSS JOIN LATERAL (SELECT CASE WHEN g > %(tasks)s
  THEN %(workgroups)s + 1 WHEN g %% 2 = 0 THEN 1 ELSE 1 + (g / 2) %% (%(workgroups)s - 1) END AS w) placed;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at, number,
  status, urgency, assignee_id, topic_id, status_at, rank)
SELECT id, CASE WHEN own THEN %(org)s::uuid ELSE {WG.format(value="0")} END, {WG.format(value="w")},
  CASE WHEN g <= 40000 AND g %% 2999 = 1 THEN %(few)s::uuid WHEN g %% 7 = 0 THEN %(writer)s::uuid
    ELSE {PERSON.format(value="g %% 1000")} END, state,
  at - interval '5 hours', at, at, CASE WHEN state = 'closed' THEN at END, 1000 + g,
  CASE state WHEN 'closed' THEN 'completed' WHEN 'scheduling' THEN 'todo' ELSE 'inProgress' END,
  (ARRAY['low', 'normal', 'high', 'urgent'])[1 + g %% 4],
  CASE WHEN g %% 3 = 0 THEN NULL WHEN w = 7 THEN %(reader)s::uuid ELSE {PERSON.format(value="g * 7 %% 1000")} END,
  CASE WHEN g %% 4 = 0 THEN NULL ELSE {TOPIC.format(value="g %% 40")} END, at, lpad(g::text, 8, '0') || '1'
FROM seed ORDER BY at;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT t.id, t.org_id, t.wg_id, t.owner_id,
  CASE t.state WHEN 'closed' THEN 'done' WHEN 'working' THEN 'working' WHEN 'failed' THEN 'blocked' ELSE
    'needs_decision' END,
  CASE t.state WHEN 'closed' THEN 'closed' WHEN 'working' THEN 'working' WHEN 'failed' THEN
    (ARRAY['session_failed', 'quota_wait'])[1 + (t.number / 2) %% 2] ELSE
    (ARRAY['merge', 'question'])[1 + (t.number / 2) %% 2] END,
  t.state_at, 1, 0, 0, t.state_at FROM hub.task t JOIN seed s ON s.id = t.id;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at, ended_at)
SELECT {SESSION.format(value="s.g")}, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'stopped', t.created_at, t.created_at,
  t.state_at FROM hub.task t JOIN seed s ON s.id = t.id ORDER BY t.created_at;
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind, kind,
  ref, epoch, ts, lh, header_text, ct, sig, size, received_at)
SELECT t.wg_id, 1000 + s.g, {EVENT.format(value="s.g")}, 'wg', t.org_id, t.wg_id, t.id, NULL, t.owner_id, 'user',
  'task.meta', 's' || s.g, 1, t.created_at, 0, repeat('h', 300), decode(repeat('01', 200), 'hex'),
  decode(repeat('01', 64), 'hex'), 500, t.created_at FROM hub.task t JOIN seed s ON s.id = t.id;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed, outcome, outcome_at,
  outcome_seen_at)
SELECT t.wg_id, 1, md5(t.number::text), t.id, {SESSION.format(value="s.g")}, t.created_at, repeat('A', 379),
  CASE WHEN t.state = 'closed' THEN 'merged' END, t.closed_at, t.closed_at
FROM hub.task t JOIN seed s ON s.id = t.id WHERE s.g %% 3 = 0;
INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)
SELECT {LINK.format(value="n")}, %(org)s, {TASK.format(value="13 + 898 * n")},
  {TASK.format(value="13 + 898 * (n + 1)")}, 'blocks', %(writer)s, %(now)s
FROM generate_series(0, (%(tasks)s - 13) / 898 - 1) n;
INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)
SELECT {LINK.format(value="1000 * (n + 1) + g")}, %(org)s, {TASK.format(value="13 + 898 * (50 + n)")},
  {TASK.format(value="50000 + 1000 * n + g")}, 'relates', %(writer)s, %(now)s
FROM generate_series(0, 48) n, generate_series(1, 998) g;
DROP TABLE seed;
SET session_replication_role = origin
"""
BIG, SMALL = "0193c000-0000-7000-8000-000000000001", "0193c000-0000-7000-8000-000000000007"
"""The workgroup with half of the tasks, which only the reader of many reads, and the one the other reader reads."""
FEW_OWN = 14
FEW: dict[str, tuple[dict[str, Any], int]] = {
    "mine": ({}, FEW_OWN),
    "mine, done": ({"work_state": "done"}, 8),
    "mine, in progress": ({"status": "inProgress"}, 3),
    "mine, failed and urgent": ({"state": "failed", "urgency": "urgent"}, 0),
}
"""The lists of the person who owns `FEW_OWN` of the tasks, with how many tasks each leaves."""
LAST = 5
ENDS: dict[str, tuple[dict[str, Any], str]] = {
    "all": ({}, "true"),
    "mine": ({"mine": "1"}, "t.owner_id = w.user_id"),
    "done": ({"work_state": "done"}, "t.state = 'closed'"),
}
"""The lists whose last page is measured, each with the condition of its tasks in the volume."""
NO_MATCH = (
    "no match",
    "a tree without a match",
    "either of two without a match",
    "one of 15 pairs of a list or a topic, and low",
)
"""The filters that leave nothing: a topic no task has, a tree over the attention record, one that joins another field
to it with `or`, and pairs of which no task has both halves."""
SEEDED = (
    "hub.wg",
    "hub.wg_access",
    "hub.task",
    "hub.task_attention",
    "hub.session",
    "hub.event",
    "hub.pr_link",
    "hub.task_link",
)


def seed(database: HubDatabase, values: dict[str, Any]) -> None:
    """Write the volume (module docstring) as the superuser of the test server."""
    with database.admin() as admin:
        for statement in VOLUME.split(";"):
            admin.execute(statement, values if "%" in statement else None)


def volume_of(desk: Desk, tasks: int) -> dict[str, Any]:
    """The values of `VOLUME` for the persons of `desk` with `tasks` tasks in each of the two organizations."""
    return {
        "org": desk.org,
        "writer": desk.scene.writer.id,
        "reader": desk.scene.reader.id,
        "few": desk.scene.admin.id,
        "now": desk.hub.clock(),
        "workgroups": WORKGROUPS,
        "readable": READABLE,
        "tasks": tasks,
    }


def _filters(wg: str) -> dict[str, dict[str, Any]]:
    """The filters the start page and the tasks page set, alone and together; `wg` is a workgroup the caller reads."""
    still_open = json.dumps({"where": {"field": "status", "op": "in", "values": ["todo", "inProgress"]}})
    slowest = json.dumps({"where": {"and": [{"field": "situation", "op": "empty"}] * query.MAX_LEAVES}})
    others = {"field": "situation", "op": "not_in", "values": list(SITUATIONS)}
    unmatched = json.dumps({"where": {"or": [others] * query.MAX_LEAVES}}, separators=(",", ":"))
    nobody = {"field": "topic", "op": "=", "value": "0193c004-0000-7000-8000-00000000ffff"}
    either = json.dumps({"where": {"or": [others, nobody]}})
    # the tasks of the small workgroup, each linked to the next one (`VOLUME`)
    linked = [
        {"field": "task", "op": "in", "list": {"fn": "linkedTasks", "args": [{"number": 1013 + 898 * n}]}}
        for n in range(query.MAX_LEAVES - 1)
    ]
    lists = json.dumps({"where": {"or": [*linked, others]}}, separators=(",", ":"))
    urgent = {"field": "priority", "op": "=", "value": "urgent"}
    pairs = [{"and": [leaf, urgent]} for leaf in linked[: query.MAX_LEAVES // 2 - 1]]
    in_pairs = json.dumps({"where": {"or": [others, *pairs]}}, separators=(",", ":"))
    outside = [{"or": [{**leaf, "op": "not_in"}, urgent]} for leaf in linked[: query.MAX_LEAVES // 2 - 1]]
    in_none = json.dumps({"where": {"and": outside}}, separators=(",", ":"))
    low = {"field": "priority", "op": "=", "value": "low"}  # no task of the volume has a topic and this priority
    either_way = [
        {"or": [leaf, {"field": "topic", "op": "=", "value": f"0193c004-0000-7000-8000-{n:012x}"}]}
        for n, leaf in enumerate(linked[: query.MAX_LEAVES // 3 - 1])
    ]
    of_low, of_others = (
        json.dumps({"where": {"or": [others, *({"and": [one, clause]} for one in either_way)]}}, separators=(",", ":"))
        for clause in (low, {**low, "op": "!="})
    )
    # the tasks with 998 links each to tasks of all workgroups, no two of them to the same one: a pair of them
    # leaves only the tasks linked to both in the row of the small workgroup (`VOLUME`)
    long = [
        {"field": "task", "op": "in", "list": {"fn": "linkedTasks", "args": [{"number": 1013 + 898 * (50 + n)}]}}
        for n in range(query.MAX_LEAVES - 1)
    ]
    long_lists = json.dumps({"where": {"or": [*long, others]}}, separators=(",", ":"))
    both = [{"and": long[n : n + 2]} for n in range(0, query.MAX_LEAVES - 2, 2)]
    in_both = json.dumps({"where": {"or": [others, *both]}}, separators=(",", ":"))
    return {
        "all": {},
        "mine": {"mine": "1"},
        "mine, open": {"mine": "1", "query": still_open},
        "mine, waiting": {"mine": "1", "overview": "waiting"},
        "open": {"query": still_open},
        "waiting": {"overview": "waiting"},
        "merge": {"work_state": "merge"},
        "working": {"work_state": "working"},
        "no agent": {"work_state": "noagent"},
        "done": {"work_state": "done"},
        "finished today": {"done_today": "UTC"},
        "paused": {"situation": "paused"},
        "failed": {"state": "failed"},
        "todo and urgent": {"status": "todo", "urgency": "urgent"},
        "without a person": {"assignee": "none"},
        "a topic": {"topic": "0193c004-0000-7000-8000-000000000003"},
        "no match": {"topic": "0193c004-0000-7000-8000-00000000ffff"},
        "one workgroup": {"wg": [wg]},
        "the slowest tree": {"query": slowest},
        "a tree without a match": {"query": unmatched},
        "either of two without a match": {"query": either},
        "one of 49 lists of few tasks": {"query": lists},
        "one of 24 pairs of a list and a clause": {"query": in_pairs},
        "in none of 24 lists, or urgent": {"query": in_none},
        "one of 15 pairs of a list or a topic, and low": {"query": of_low},
        "one of 15 pairs of a list or a topic, and not low": {"query": of_others},
        "one of 49 long lists": {"query": long_lists},
        "one of 24 pairs of two long lists": {"query": in_both},
    }


def near_the_end(desk: Desk, condition: str) -> str:
    """The cursor that leaves the `LAST` tasks with the oldest activity of a list of the reader of many workgroups."""
    found = desk.rows(
        "SELECT t.last_activity_at, t.id FROM hub.task t JOIN hub.wg_access w ON w.wg_id = t.wg_id"
        f" AND w.user_id = %s WHERE t.org_id = %s AND {condition}"
        f" ORDER BY t.last_activity_at, t.id LIMIT 1 OFFSET {LAST}",
        desk.scene.writer.id,
        desk.org,
    )
    return encode_cursor(*found[0])


class Planned:
    """A connection that keeps the plan of every statement run through it."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.plans: list[str] = []

    def execute(self, statement: str, params: Any = None, **options: Any) -> Any:
        plan = self.connection.execute(f"EXPLAIN {statement}", params, prepare=False).fetchall()
        self.plans.append("\n".join(row[0] for row in plan))
        return self.connection.execute(statement, params, **options)


def reads_the_records_from_the_index(database: HubDatabase, desk: Desk) -> None:
    """The list of one task state takes the attention records from `task_attention_org_reason` alone: read from the
    table, its first call fetched up to 22 MB from the disk and took up to 542 ms (`V-PR3275.md`)."""
    readable = [row[0] for row in desk.rows("SELECT wg_id FROM hub.wg_access WHERE user_id = %s", desk.scene.writer.id)]
    ticket = read.TicketFilter(work_state="merge")
    with database.admin() as admin:
        planned = Planned(admin)
        read.list_org_tasks(
            cast(Any, planned), UUID(str(desk.org)), readable, state=None, before=None, limit=10, ticket=ticket
        )
    assert "Index Only Scan using task_attention_org_reason" in planned.plans[0], planned.plans[0]


def test_the_list_of_one_task_state_reads_the_attention_records_from_their_index_alone(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    seed(migrated_db, volume_of(desk, PLAN_TASKS))
    quiet(migrated_db, *SEEDED)  # its VACUUM is what lets the index answer without the table
    reads_the_records_from_the_index(migrated_db, desk)


@pytest.mark.timing
def test_every_page_of_the_organization_s_list_answers_within_the_maximum(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    writer, reader = desk.scene.writer, desk.scene.reader
    seed(migrated_db, volume_of(desk, TASKS))
    quiet(migrated_db, *SEEDED)
    path = f"/v1/orgs/{desk.org}/tasks"
    timer = Timer(desk.hub.app.middleware_stack)  # before the first request at this volume
    monkeypatch.setattr(desk.hub.app, "middleware_stack", timer)
    bench = Bench(timer)
    asked_for: list[str] = []

    def get(actor: Actor, params: dict[str, Any], **more: Any) -> Any:
        asked_for.append(str(params)[:200])
        return ok(actor.browser.get(path, params=params, **more))

    # the total of the reader of many workgroups is over its bound, that of the other reader exact
    small = desk.rows("SELECT count(*) FROM hub.task WHERE wg_id = %s", SMALL)[0][0]
    assert get(writer, {})["total"] == read.ORG_TOTAL_MAX + 1
    assert 0 < get(reader, {})["total"] == small < 200

    def call(actor: Actor, params: dict[str, Any]) -> Callable[[], Any]:
        # without the test client's own check of the contract: it takes 0.4 s for 200 rows, outside the timer
        return lambda: get(actor, params, extensions={"contract": False})

    for who, actor, wg in (("many", writer, BIG), ("one", reader, SMALL)):
        for name, params in _filters(wg).items():
            for limit in ("10", "200"):
                asked = {**params, "limit": limit}
                bench.routes[f"{who}: {name}, {limit}"] = call(actor, asked)
                first = get(actor, asked)
                following = first["next_before"]
                assert (first["total"] == 0) == (name in NO_MATCH), (who, name)  # the filter reaches tasks
                if following is None:
                    assert (who, limit) != ("many", "10") or first["total"] <= 10, name
                else:
                    bench.routes[f"{who}: {name}, {limit}, next page"] = call(actor, {**asked, "before": following})
    for name, (params, left) in FEW.items():
        few = call(desk.scene.admin, {**params, "mine": "1", "limit": "200"})
        body = few()
        assert (len(body["tasks"]), body["total"], body["next_before"]) == (left, left, None), name
        bench.routes[f"few: {name}"] = few
    for name, (params, condition) in ENDS.items():
        end = call(writer, {**params, "limit": "10", "before": near_the_end(desk, condition)})
        body = end()
        assert (len(body["tasks"]), body["next_before"]) == (LAST, None), name
        assert body["total"] == get(writer, params)["total"] > 1000, name  # the whole list
        bench.routes[f"many: {name}, last page"] = end
    measured = {name: bench.measure(name, calls=CALLS, warm=WARM) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    # every request, also the first ones and the `WARM` ones (ADR-1191 section 1)
    late = [
        f"request {place}: {seconds * 1000:.1f} ms, {params}"
        for place, (seconds, params) in enumerate(zip(timer.seen, asked_for, strict=True), 1)
        if seconds >= BOUND_SECONDS
    ]
    assert not late, late
    reads_the_records_from_the_index(migrated_db, desk)  # last: before the requests it would warm the first of them
