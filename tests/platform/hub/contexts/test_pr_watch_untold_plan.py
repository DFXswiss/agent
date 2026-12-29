"""U-HUB-contexts (ADR-608, ADR-1191): how the server plans the scan of the untold audits (`agent_hub.contexts.watch`).

The test works on the database alone and starts no hub. So it stands apart from `test_pr_watch_bound.py`, whose mark
`without_auto_fix` sets the switches of every test's hub: pytest lists no test of a file in which one takes none.
"""

from __future__ import annotations

from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.conftest import HubDatabase

SCANNED, AUDITS, EXECUTIONS = 200, 6, 16
"""The links of the scan below, the untold audits of each, and the executions on one connection: the first five are
planned for their values, from the sixth the statement is prepared on the server, which may then keep one plan."""
AUDITED = f"""
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', now() - make_interval(mins => k)), 'hub',
  '{hub_watch.AUDIT}', 'ok', %(org)s::uuid, l.task_id, 'pr_link', l.tag,
  jsonb_build_object('epoch', 1 + k %% 2, 'event', '{hub_watch.UNTOLD_EVENT}', 'reason', 'r' || k),
  md5(l.tag || 'p' || k) || md5(l.tag || 'q' || k), md5(l.tag || 'h' || k) || md5(l.tag || 'j' || k)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s,
  unnest(%(tasks)s::uuid[], %(tags)s::text[]) AS l(task_id, tag) CROSS JOIN generate_series(1, {AUDITS}) k
"""
"""`AUDITS` untold audits of each pair as `untold_link` writes them, each with an epoch and a reason of its own, after
the chain's newest row (after 1 in an empty chain: only the row 1 goes without `prev_hash`)."""


def test_the_scan_of_the_untold_audits_looks_up_each_link_in_a_generic_plan(migrated_db: HubDatabase) -> None:
    """`watch._LAST_AUDITED` (ADR-1191, Review 2 of #1725): also once the server keeps one generic plan for the
    prepared statement it looks up each pair of task and link in the partial index `audit_untold`. Its earlier shape,
    `task_id = ANY(...) AND target_id = ANY(...)`, left the links to a filter compared element by element there. Every
    execution answers every link's newest audit per epoch and reason."""
    links = sorted((str(uuid7()), f"untold-plan-{index:05d}") for index in range(SCANNED))
    tasks, tags = [task for task, _tag in links], [tag for _task, tag in links]
    with migrated_db.admin() as admin:
        admin.execute(AUDITED, {"org": uuid7(), "tasks": tasks, "tags": tags})
        admin.execute("VACUUM ANALYZE hub.audit")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        for _ in range(EXECUTIONS):
            assert len(connection.execute(hub_watch._LAST_AUDITED, (tasks, tags)).fetchall()) == SCANNED * AUDITS
        # the connection prepared nothing but the statement: exactly one row
        [(custom, generic)] = connection.execute(
            "SELECT custom_plans, generic_plans FROM pg_catalog.pg_prepared_statements"
        ).fetchall()
        numbered = hub_watch._LAST_AUDITED.replace("%s::uuid[]", "$1::uuid[]").replace("%s::text[]", "$2::text[]")
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN (GENERIC_PLAN) {numbered}").fetchall())
    assert generic > 0, f"the server kept no generic plan ({custom} custom plans)"
    assert "audit_untold" in plan, plan
    assert "Index Cond: ((task_id = l.task_id) AND (target_id = l.target_id))" in plan, plan
    assert "ANY" not in plan, plan
