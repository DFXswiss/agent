"""E-87 / ADR-1191 section 6 for the hub's Ready (WP-29b of ADR-1932, ADR-1939): every new or changed statement of
check H3e of `POST /v1/device/operations`, of auto-merge's Ready in the report route (`readying.ordered`,
`readying.failed`) and of the job `prflow.ready` holds the bound of 100 ms at a volume like production's, in every
single run; the registration route is measured at the hub and its figures printed. The rows are seeded in a fixture
(`fixture_setup`), so only the measured statements count against the hub's statement budget of the test.

Seeded (defaults, `AGENT_HUB_READY_VOLUME_ROWS` sets `ROWS`): `ROWS` links (`hub.pr_link`) and `ROWS` involvements
(`hub.pr_involvement`) - `WG_ROWS` of each in the registering session's workgroup, of another task, the rest in
workgroups of `PER_WG` -, `TIES` of the involvements tied to pull requests (`hub.core_pull_task`), and `INTENTS` intents
(`hub.core_pull_intent`) of the coordinated repository within the last hour - `HEAD_INTENTS` `ready` of mode `hub`
for the measured pull request's head, every `HUB_EVERY`-th one a `ready` of mode `hub` of another head, the others
`live` statuses -, six in seven of them run (`hub.core_pull_intent_run`), and `FACTS` kept facts of other pull requests
of the repository (`hub.core_pull_facts`) beside the fresh facts of the measured one, which the real assessor reads
(`prflow.facts.FactsAssessor`, Review 1 of #1939: no replaced assessor, so its statement `facts._FACTS` is measured).
Measured `RUNS` times each, every run asserted below `BOUND_S`, never a percentile:

- the statements of H3e: the task's own pull request by the hub's records (`readying.OWN`, as H3d reads it, under every
  key epoch), the mark of its links' auto-merge states (`readying.MARK`), and the one read of the device's features
  (`features_of`);
- the statements auto-merge's Ready adds to the report route: `readying.NEWEST` (`failed`) and `readying.COUNT`
  (`ordered`), and the compensation's `readying.READIED_BEFORE` and `readying.SEEN_READY` (`revert`);
- the job's page of pending intents (`prflow.ready._PENDING`, with its cursor);
- the assessor's statement of the hub's facts (`prflow.facts._FACTS`), which H3e, auto-merge's report and the job run,
  and the assessor as a whole (`FactsAssessor.assess`).

`readying.decide`, `readying.ordered`, `readying.failed` and `readying.revert` as a whole and the registration route
(`ROUTE`) - an update that wants no Ready (the comparison), one accepted and one refused by H3e - are measured and
printed, the route not asserted (the registration route's own deferral, `test_dispatch_volume.py`); the hub's
statement budget of the test session (`tests/platform/hub/statement_budget.py`) holds every statement of them to
100 ms all the same.
"""

from __future__ import annotations

import functools
import json
import os
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import hubfacts
from agent_hub.device.features import features_of
from agent_hub.operations import readying
from agent_hub.prflow import facts as prflow_facts
from agent_hub.prflow import live
from agent_hub.prflow import ready as ready_job
from agent_hub.prflow import store as pull_store
from tests.platform.hub.conftest import HubDatabase, admin_params
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_dispatch_volume import BOUND_S, HubTime, figures, timed
from tests.platform.hub.operations.test_readying_register import HEAD, REPO, TYPE, EveryOrg, link, seed, target
from tests.platform.hub.prflow.test_facts import _kept_facts as facts_kept
from tests.platform.hub.quiet import quiet
from tests.platform.hub.statement_budget import fixture_setup

ROWS = int(os.environ.get("AGENT_HUB_READY_VOLUME_ROWS", "1000000"))
WG_ROWS = 100_000
PER_WG = 1_000
TIES = 200_000
INTENTS = 200_000
HEAD_INTENTS = 50
HUB_EVERY = 100
"""Every `HUB_EVERY`-th intent is a `ready` of the mode `hub` (2 000 of `INTENTS` within the hour of
`store.LIVE_WINDOW`, six in seven of them run) - far above production's Ready writes of an hour; the others are the
orchestration's `live` statuses. The job's page steps over the run ones of the window: its time grows with them,
about 1 ms per 1 000 (printed with the figures)."""
SEEDED = ("hub.pr_link", "hub.pr_involvement", "hub.core_pull_task", "hub.core_pull_intent", "hub.core_pull_intent_run")


def volume(ops: Ops, repo: UUID, wg: str, other: str, other_session: str) -> None:
    """The rows of the module docstring."""
    execute = ops.desk.execute
    execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT CASE WHEN n < %s THEN %s::uuid ELSE md5('wg-' || (n / %s))::uuid END, 1,"
        " rpad(md5('tag-' || n), 42, 'x') || 'A', %s, %s, now() - make_interval(secs => n)"
        " FROM generate_series(1, %s) AS n",
        WG_ROWS, wg, PER_WG, other, other_session, ROWS,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT md5('inv-' || n)::uuid, CASE WHEN n < %s THEN %s::uuid ELSE md5('wg-' || (n / %s))::uuid END, 1,"
        " rpad(md5('tag-' || n), 42, 'x') || 'A', %s, %s, 'created', repeat('A', 379),"
        " now() - make_interval(secs => n), now() FROM generate_series(1, %s) AS n",
        WG_ROWS, wg, PER_WG, other, other_session, ROWS,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT md5('inv-' || n)::uuid, %s, %s, 1000 + n %% 50000, %s, 'title', now() - make_interval(secs => n)"
        " FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, other, TIES,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT md5('int-' || n)::uuid, %s, %s, CASE WHEN n <= %s THEN 7 ELSE 1000 + n %% 50000 END,"
        " CASE WHEN n <= %s THEN %s ELSE md5('head-' || n) || 'abcdefab' END,"
        " CASE WHEN n <= %s OR n %% %s = 0 THEN 'ready' ELSE 'status' END, md5('key-' || n) || md5('key2-' || n),"
        " CASE WHEN n <= %s OR n %% %s = 0 THEN 'hub' ELSE 'live' END, '{}'::jsonb,"
        " now() - make_interval(secs => n %% 3500)"
        " FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, HEAD_INTENTS, HEAD_INTENTS, HEAD, HEAD_INTENTS, HUB_EVERY, HEAD_INTENTS, HUB_EVERY, INTENTS,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT md5('run-' || n)::uuid, %s, md5('key-' || n) || md5('key2-' || n), 'done', now()"
        " FROM generate_series(1, %s) AS n WHERE n %% 7 <> 0",
        ops.desk.org, INTENTS,
    )  # fmt: skip
    for table in SEEDED:
        execute(f"ANALYZE {table}")


FACTS = 200_000
"""Kept facts of other pull requests of the repository beside the measured one's (`hub.core_pull_facts`)."""


def fresh(ops: Ops, repo: UUID) -> None:
    """`FACTS` kept facts of other pull requests and the fresh facts of the measured pull request #7 at `HEAD`, built
    after the reader's newest change, which allow Ready (Review 1 and Review 2 clean, no person's hold, the Review 2
    model decided)."""
    kept = {
        **facts_kept(),
        hubfacts.READY_HOLD: {"state": "none", "holder": None, "else": "none"},
        hubfacts.REVIEW2_MODEL_READ: True,
    }
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, 100000 + n, %s, md5('facts-' || n) || 'abcdefab', 'develop', '{}'::jsonb, true,"
        " now() - make_interval(secs => n %% 3500), now() - make_interval(secs => n %% 3500)"
        " FROM generate_series(1, %s) AS n",
        repo, ops.desk.org, FACTS,
    )  # fmt: skip
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now() + interval '1 second',"
        " now() + interval '1 second')",
        repo, ops.desk.org, HEAD, json.dumps(kept),
    )  # fmt: skip
    ops.desk.execute("ANALYZE hub.core_pull_facts")


def plan(connection: Any, statement: str, params: tuple[Any, ...]) -> str:
    rows = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + statement, params).fetchall()
    text = "\n".join(str(row[0]) for row in rows)
    print(f"plan:\n{text}")
    return text


@pytest.fixture
def seeded(ops: Ops, migrated_db: HubDatabase) -> tuple[str, str, UUID, str]:
    """The task, its session, the pull request's repository and the workgroup, with the rows of the module docstring
    (fixture setup of the statement budget)."""
    with fixture_setup("seeded"):
        task, session = ops.session()
        other, other_session = ops.session()
        link(ops, task, session)
        repo = seed(ops, task, session)
        wg = ops.scene.sessions[session][1]
        volume(ops, repo, wg, other, other_session)
        fresh(ops, repo)
        quiet(migrated_db, *SEEDED, "hub.core_pull_facts")
        # the seed's dirty pages are written out before anything is measured (Review 1 of #1939): otherwise the
        # kernel's writeback of hundreds of megabytes runs under the measured statements, and a durable COMMIT of
        # the route waits behind it (the flush stall of V17, #1959); the route's own COMMIT stays measured
        with psycopg.connect(**{**admin_params(), "dbname": migrated_db.name}, autocommit=True) as admin:
            admin.execute("CHECKPOINT")
    return task, session, repo, wg


@pytest.mark.timing
def test_the_hubs_ready_holds_the_bound_at_production_volume(
    ops: Ops, seeded: tuple[str, str, UUID, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])  # the coordinator role's writer of every organization
    task, session, repo, wg = seeded
    try:
        statements: dict[str, tuple[str, Any]] = {
            "OWN": (readying.OWN, {"org": UUID(ops.desk.org), "repo": REPO, "number": 7, "task": UUID(task)}),
            "MARK": (readying.MARK, {"head": "h" * 43, "repo": repo, "number": 7, "task": UUID(task)}),
            "NEWEST": (readying.NEWEST, (repo, 7, HEAD)),
            "COUNT": (readying.COUNT, (repo, 7, HEAD)),
            "COORDINATED": (readying.COORDINATED, (UUID(ops.desk.org), REPO)),
            "PENDING": (ready_job._PENDING, (ops.hub.clock() - pull_store.LIVE_WINDOW,) * 2 + (UUID(int=0), 50)),
            "FACTS": (prflow_facts._FACTS, (repo, 7)),
            "READIED_BEFORE": (readying.READIED_BEFORE, (repo, 7, HEAD)),
            "SEEN_READY": (readying.SEEN_READY, {"repo": repo, "number": 7, "ran": ops.hub.clock()}),
        }
        over: list[str] = []
        with ops.hub.pool.connection() as connection:
            for name, (statement, params) in statements.items():
                text = plan(connection, statement, params)
                for table in ("pr_link", "pr_involvement", "core_pull_task", "core_pull_intent ", "core_pull_facts"):
                    assert f"Seq Scan on {table}" not in text, (name, text)
                run: Callable[[], Any] = functools.partial(connection.execute, statement, params)
                found = figures(f"statement {name}", timed(run))
                over += [f"{name}: run {i + 1} took {ms:.2f} ms" for i, ms in enumerate(found["all_ms"]) if ms >= 100]
            device = ops.device.id
            found = figures("statement features_of", timed(lambda: features_of(connection, device)))
            over += [f"features_of: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]
            pull = pull_store.read_pull(connection, repo, 7)
            assert pull is not None
            assessed = prflow_facts.FactsAssessor().assess(connection, pull)
            assert assessed is not None, "the measured pull request's facts are not fresh"
            assert readying.refusal_of(assessed) is None, readying.refusal_of(assessed)
            found = figures(
                "FactsAssessor.assess (real)", timed(lambda: prflow_facts.FactsAssessor().assess(connection, pull))
            )
            over += [f"assess: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]
            facts = readying.ReadyFacts.model_validate(target())

            def decided() -> None:
                found = readying.decide(
                    connection, TYPE, facts, org=UUID(ops.desk.org), wg_id=UUID(wg), task_id=UUID(task)
                )
                assert found is not None, found
                assert found.pull is not None, found

            figures("readying.decide (accepted, every statement of H3e)", timed(decided))
            now = ops.hub.clock()
            figures("readying.failed", timed(lambda: readying.failed(connection, repo, 7, HEAD, now)))
            figures("readying.revert", timed(lambda: readying.revert(connection, repo, 7, HEAD, now=now)))
            figures(
                "readying.ordered (records)",
                timed(lambda: readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now)),
            )
            connection.rollback()
        hub_time = HubTime(ops.hub.app.middleware_stack)
        monkeypatch.setattr(ops.hub.app, "middleware_stack", hub_time)
        cases: dict[str, Callable[[], Any]] = {
            "route update without Ready (no H3e)": lambda: ops.register(ops.request(session, TYPE)),
            "route Ready accepted (H3e)": lambda: ops.register(ops.request(session, TYPE, ready_target=target())),
            "route Ready refused not_own (H3e)": lambda: ops.register(
                ops.request(session, TYPE, ready_target={**target(), "number": 8})
            ),
        }
        for name, run in cases.items():
            timed(run)
            figures(f"{name} at the hub", hub_time.take())
        assert not over, f"over {BOUND_S * 1000:.0f} ms at {ROWS} rows: {', '.join(over)}"
    finally:
        monkeypatch.undo()  # the writers of the organizations as before
