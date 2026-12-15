"""E-87 / ADR-1191 section 6 for check H4c of `POST /v1/device/operations` (ADR-1259 section 3): the lookup of the
task's links in `hub.pr_link` holds the bound of 100 ms at a volume like production's, and the registration of a
`github.workflow_dispatch` costs no more than the registration of another type.

`hub.pr_link` is seeded with `ROWS` links (default one million) over workgroups of `PER_WG` = 1 000 links each (the
size of the volume data set's workgroup, `scripts/hub_test_volume.py` `COUNTS["pr_links"]`); the registering session's
workgroup holds `PER_WG` of them, `OWN_LINKS` of its own task and the others of another task. Measured, each `RUNS`
times:

- the statement of `agent_hub.operations.dispatch.matched` with 20 tags (the contract's most) and its plan: an index
  scan of the primary key `pr_link_pkey` (with the task's own index where the planner prefers it: a task has few
  links), never a scan of the table;
- a new registration through the route, accepted with the matched tag, and one refused because no tag is a link of the
  task (`decide`: one statement each);
- the repetition of an accepted registration (one statement again);
- for comparison, a new registration of `github.comment`, which has no check H4c.

The route is timed around the request of the in-process client, so it counts more than ADR-1191 section 2 measures
(the client's own signing as well). The statement must stay below `BOUND_S` in every single run, and the 99th
percentile of every route as well; the figures (p50, p99, max) are printed (`pytest -s`) for the pull request.
`AGENT_HUB_DISPATCH_VOLUME_ROWS` sets `ROWS`.
"""

from __future__ import annotations

import os
import statistics
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.operations import dispatch
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_dispatch import body, link

pytestmark = pytest.mark.timing

ROWS = int(os.environ.get("AGENT_HUB_DISPATCH_VOLUME_ROWS", "1000000"))
PER_WG = 1_000
OWN_LINKS = 10
RUNS = 200
BOUND_S = 0.100
OWN = tag("own-pull")
STATEMENT = (
    "SELECT link.tag FROM unnest(%s::text[]) WITH ORDINALITY AS given (tag, position)"
    " JOIN hub.pr_link AS link ON link.wg_id = %s AND link.epoch = %s AND link.tag = given.tag"
    " WHERE link.task_id = %s ORDER BY given.position LIMIT 1"
)


def seed(ops: Ops, task: str, session: str, other: str, other_session: str) -> None:
    """`ROWS` links in workgroups of `PER_WG` (the session's workgroup first: `OWN` and `OWN_LINKS - 1` more of its
    task, the rest of `other`); every other workgroup's links belong to `other` (the task does not change the plan)."""
    wg = ops.scene.sessions[session][1]
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT CASE WHEN n < %s THEN %s::uuid ELSE md5('wg-' || (n / %s))::uuid END, 1,"
        " rpad(md5('tag-' || n), 42, 'x') || 'A', CASE WHEN n < %s THEN %s::uuid ELSE %s::uuid END,"
        " CASE WHEN n < %s THEN %s::uuid ELSE %s::uuid END, now() - make_interval(secs => n)"
        " FROM generate_series(1, %s) AS n",
        PER_WG,
        wg,
        PER_WG,
        OWN_LINKS,
        task,
        other,
        OWN_LINKS,
        session,
        other_session,
        ROWS - 1,
    )
    link(ops, task, OWN, session=session)
    ops.desk.execute("ANALYZE hub.pr_link")


def figures(name: str, seconds: list[float]) -> dict[str, float]:
    ordered = sorted(seconds)
    found = {
        "p50_ms": statistics.median(ordered) * 1000,
        "p99_ms": ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000,
        "max_ms": ordered[-1] * 1000,
    }
    print(f"{name}: rows={ROWS} runs={len(ordered)} " + " ".join(f"{k}={v:.2f}" for k, v in found.items()))
    return found


def timed(run: Callable[[], Any]) -> list[float]:
    found = []
    for _ in range(RUNS):
        start = time.perf_counter()
        run()
        found.append(time.perf_counter() - start)
    return found


def test_check_h4c_holds_the_bound_at_production_volume(ops: Ops) -> None:
    task, session = ops.session()
    other, other_session = ops.session()
    seed(ops, task, session, other, other_session)
    wg = UUID(ops.scene.sessions[session][1])
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link") == [(ROWS,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE wg_id = %s", wg) == [(PER_WG,)]
    others = [tag(f"other-{n}") for n in range(dispatch.MAX_TAGS - 1)]
    facts = dispatch.DispatchFacts(epoch=1, tags=[*others, OWN], workflow="same")

    with ops.hub.pool.connection() as connection:
        plan = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + STATEMENT, (facts.tags, wg, 1, UUID(task))).fetchall()
        text = "\n".join(str(line[0]) for line in plan)
        print(f"plan:\n{text}")
        assert "pr_link_pkey" in text
        assert "Seq Scan on pr_link" not in text
        statement = figures(
            "statement", timed(lambda: dispatch.matched(connection, facts, wg_id=wg, task_id=UUID(task)))
        )
        assert dispatch.matched(connection, facts, wg_id=wg, task_id=UUID(task)) == OWN

    named = {"epoch": 1, "tags": facts.tags, "workflow": "same"}
    accepted: list[dict[str, Any]] = []

    def register_new() -> None:
        found = body(ops, session, named)
        assert ops.register(found).json()["dispatch_pull"] == {"tag": OWN}
        accepted.append(found)

    def register_refused() -> None:
        response = ops.register(body(ops, session, {**named, "tags": others}))
        assert response.json()["dispatch_pull"] == {"refused": "not_own"}

    def register_comment() -> None:
        assert ops.register(ops.request(session, "github.comment")).json() == {"state": "accepted"}

    comment = figures("route github.comment (no H4c)", timed(register_comment))
    route = figures("route accepted", timed(register_new))
    refusal = figures("route refused", timed(register_refused))
    repeated = iter(accepted)
    replay = figures("route repetition", timed(lambda: ops.register(next(repeated))))
    assert statement["max_ms"] < BOUND_S * 1000, statement
    for found in (comment, route, refusal, replay):
        assert found["p99_ms"] < BOUND_S * 1000, found
