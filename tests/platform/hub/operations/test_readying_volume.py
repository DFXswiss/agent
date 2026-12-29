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
`live` statuses -, six in seven of them run (`hub.core_pull_intent_run`), every seventh of the measured head ended
without leaving the hub (`refused:unsent_timeout`), and `FACTS` kept facts of other pull requests
of the repository (`hub.core_pull_facts`) beside the fresh facts of the measured one, which the real assessor reads
(`prflow.facts.FactsAssessor`, Review 1 of #1939: no replaced assessor, so its statement `facts._FACTS` is measured).
Since Review 1 of c1d150c also the reader's rows and change feed and the links' auto-merge states (`feed`): `PULLS`
pull requests with node IDs (`hub.core_pull`), `ROWS` changes of them over a week and `OWN_CHANGES` draft and head
changes of the measured one (`hub.core_pull_change`), `STATES` auto-merge states (`hub.auto_merge_state`) beside one of
each link of the measured pull request. No measured statement reads a table of `SCANNED` by a sequential scan.
Measured `RUNS` times each, every run asserted below `BOUND_S`, never a percentile:

- the statements of H3e: the task's own pull request by the hub's records (`readying.OWN`, as H3d reads it, under every
  key epoch), the mark of its links' auto-merge states (`readying.MARK`), the one read of the device's features
  (`features_of`), and its changed form with the runner version (`features.FEATURES_AND_VERSION`, on `device_pkey`,
  also with its generic plan), which the registration and auto-merge's report read since ADR-1932's amendment of
  2026-12-22 point 3, and `readying.decide` refusing a runner below `GATE_WORK_MINIMUM` with that read, asserted below
  `BOUND_S` in every run;
- the statements auto-merge's Ready adds to the report route: `readying.NEWEST`, `readying.SHOWN` and
  `readying.COUNTS` (`failed`, `attempts`), `readying.COUNT` (`ordered`), and the fallback compensation's
  `readying.READIED_BEFORE`, `readying.REVERT_RECORDED` and `readying.SEEN_READY` (`revert`) - the set-based ones for
  the `REPORT_LINKS` heads of one report (`readying.Looks`, #1939), and the report's Ready reads as a whole;
- the job's page of pending intents (`prflow.ready._PENDING`, with its cursor), its read of stuck claims
  (`prflow.ready.WINDOW`, `prflow.ready.STUCK` of one full slice), the node ID it hands the writer
  (`prflow.ready.NODE`), the draft changes since a compensation was recorded (`prflow.ready.DRAFT_SINCE`), and the
  evidence reads of every compensation (`prflow.ready.RUN_TIMES`, `prflow.ready.OTHER_READY`,
  `prflow.ready.RECORDED_KEYS`, `prflow.ready.WRITTEN_BACK`);
- the assessor's statement of the hub's facts (`prflow.facts._FACTS`), which H3e, auto-merge's report and the job run,
  its form with the review columns while the switch `records_decide` is on (`prflow.facts._FACTS_RECORDED`, the test
  hub's state), and the assessor as a whole (`FactsAssessor.assess`, which reads that form here: the measured pull
  request's reviews are review records of its head, `RECORDED`).

Every statement above, and `readying.revert`, is measured once more with `plan_cache_mode = force_generic_plan`
(prepared, its generic plan; Review 1 of ed870a6), with `OLD_HISTORY` older draft changes and hub Ready intents of the
measured pull request, and asserted below `BOUND_S` in every run as well.

`readying.decide`, `readying.ordered`, `readying.failed` and `readying.revert` as a whole and the registration route
(`ROUTE`) - an update that wants no Ready (the comparison), one accepted and one refused by H3e, and an update of a
runner of version 6 refused `runner_outdated` (with how many runs went over the bound) - are measured and printed, the
route not asserted (the registration route's own deferral, `test_dispatch_volume.py`); the hub's
statement budget of the test session (`tests/platform/hub/statement_budget.py`) holds every statement of them to
100 ms all the same.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules.policy import GATE_WORK_MINIMUM
from agent_hub.device.features import FEATURES_AND_VERSION as VERSIONED
from agent_hub.device.features import features_and_version, features_of
from agent_hub.operations import readying
from agent_hub.prflow import facts as prflow_facts
from agent_hub.prflow import live
from agent_hub.prflow import ready as ready_job
from agent_hub.prflow import store as pull_store
from tests.platform.hub.conftest import HubDatabase, admin_params
from tests.platform.hub.operations import test_dispatch_volume as dispatch_volume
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
SEEDED = (
    "hub.pr_link",
    "hub.pr_involvement",
    "hub.core_pull_task",
    "hub.core_pull_intent",
    "hub.core_pull_intent_run",
    "hub.core_pull",
    "hub.core_pull_change",
    "hub.auto_merge_state",
)
SCANNED = (
    "pr_link",
    "pr_involvement",
    "core_pull_task",
    "core_pull_intent ",
    "core_pull_intent_run",
    "core_pull_facts",
    "core_pull_change",
    "auto_merge_state",
    "core_pull ",
)
"""The tables no measured statement may read by a sequential scan (the trailing space keeps `core_pull_intent` and
`core_pull` apart from the tables they prefix)."""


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
    execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT md5('lost-' || n || o)::uuid, %s, md5('key-' || n) || md5('key2-' || n), o, now()"
        " FROM generate_series(7, %s, 7) AS n, unnest(ARRAY['claimed', 'refused:unsent_timeout']) AS o",
        ops.desk.org, HEAD_INTENTS,
    )  # fmt: skip
    feed(ops, repo)
    for table in SEEDED:
        execute(f"ANALYZE {table}")


PULLS = 50_000
"""Other pull requests of the repository in the reader's rows (`hub.core_pull`), each with its node ID."""
STATES = 200_000
"""Auto-merge states of links (`hub.auto_merge_state`) beside the measured pull request's."""
OWN_CHANGES = 200
"""Draft and head changes of the measured pull request #7, one every ten minutes back from now (about 33 hours)."""
OLD_HISTORY = 2_000
"""Older history of the measured pull request #7 (Review 1 of ed870a6): that many draft changes to false and that many
run hub Ready intents, one in ten of them of `HEAD`, all older than two days by the hub's clock - what a generic plan
would read whole if a bound were only a filter."""
READIED_KEY = hashlib.md5(b"old-key-10").hexdigest() + hashlib.md5(b"old-key2-10").hexdigest()
"""The key of one run hub Ready of `HEAD` of `OLD_HISTORY` (the tenth), whose claim `DRAFT_SINCE` counts from."""
SINCE_HOURS = 24
"""How far back the measured compensation statements look (the hub's run, the intent's record): they walk the
measured pull request's changes of that day."""


def feed(ops: Ops, repo: UUID) -> None:
    """The reader's rows and change feed and the links' auto-merge states (Review 1 of c1d150c): `PULLS` pull requests
    of the repository with their node IDs, `ROWS` changes of them - heads, draft changes both ways, checks, reviews,
    mergeability - over a week, `OWN_CHANGES` draft and head changes of #7, `STATES` auto-merge states of links and
    one of each link of #7, so `SEEN_READY`, `DRAFT_SINCE`, `MARK` and `NODE` are measured on full tables."""
    execute = ops.desk.execute
    clock = ops.hub.clock()  # the hub's time, which every bound of the measured statements counts from
    execute("UPDATE hub.core_pull SET node_id = 'PR_measured' WHERE repo_id = %s AND number = 7", repo)
    execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, node_id)"
        " SELECT md5('pull-' || n)::uuid, %s, %s, 1000 + n, 'Invented change', 'dev-one', n %% 3 = 0, 'open',"
        " 'develop', 'feature-' || n, md5('ph-' || n) || 'abcdefab', now() - make_interval(secs => n), now(), 'draft',"
        " true, false, false, now(), 'reconcile', 'PR_' || n FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, PULLS,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT md5('chg-' || n)::uuid, %s, %s, 1000 + n %% %s, now() - make_interval(secs => n %% 604800),"
        " (ARRAY['head', 'draft', 'ci', 'review', 'mergeable', 'draft'])[1 + n %% 6],"
        " CASE WHEN n %% 2 = 0 THEN 'true' ELSE 'false' END, CASE WHEN n %% 2 = 0 THEN 'false' ELSE 'true' END,"
        " 'read' FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, PULLS, ROWS,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT md5('own-' || n)::uuid, %s, %s, 7, now() - make_interval(mins => 10 * n),"
        " CASE WHEN n %% 3 = 0 THEN 'head' ELSE 'draft' END,"
        " CASE WHEN n %% 2 = 0 THEN 'true' ELSE 'false' END, CASE WHEN n %% 2 = 0 THEN 'false' ELSE 'true' END,"
        " 'read' FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, OWN_CHANGES,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT md5('old-' || n)::uuid, %s, %s, 7, %s::timestamptz - interval '2 days' - make_interval(mins => n),"
        " 'draft', 'true', 'false', 'read' FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, clock, OLD_HISTORY,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT md5('old-int-' || n)::uuid, %s, %s, 7,"
        " CASE WHEN n %% 10 = 0 THEN %s ELSE md5('old-head-' || n) || 'abcdefab' END, 'ready',"
        " md5('old-key-' || n) || md5('old-key2-' || n), 'hub', '{}'::jsonb,"
        " %s::timestamptz - interval '2 days' - make_interval(mins => n) FROM generate_series(1, %s) AS n",
        ops.desk.org, repo, HEAD, clock, OLD_HISTORY,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT md5('old-run-' || n)::uuid, %s, md5('old-key-' || n) || md5('old-key2-' || n), 'done',"
        " %s::timestamptz - interval '2 days' - make_interval(mins => n) FROM generate_series(1, %s) AS n",
        ops.desk.org, clock, OLD_HISTORY,
    )  # fmt: skip
    execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, refusals, updated_at)"
        " SELECT wg_id, epoch, tag, 'waiting', 0, now() FROM hub.pr_link LIMIT %s",
        STATES,
    )
    execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, refusals, updated_at)"
        " SELECT i.wg_id, i.epoch, i.tag, 'waiting', 0, now() FROM hub.core_pull_task ct"
        " JOIN hub.pr_involvement i ON i.id = ct.id WHERE ct.repo_id = %s AND ct.number = 7 ON CONFLICT DO NOTHING",
        repo,
    )


FACTS = 200_000
"""Kept facts of other pull requests of the repository beside the measured one's (`hub.core_pull_facts`)."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
RECORDED = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    f" passes, models, blockers, todos, hints) SELECT {V7}, %s, %s, %s, 7, 'review', %s, {V7}, {V7}, now(), k, 1,"
    " ARRAY['model-a'], 0, 0, 0 FROM generate_series(1, 2) k",
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author, at,"
    f" read_at) SELECT {V7}, x.org_id, x.repo_id, x.number, x.id, x.run, x.head_sha, 'no_defect', 0, 'dev-one', x.at,"
    " x.at FROM hub.pull_record x WHERE x.repo_id = %s AND x.number = 7 AND x.kind = 'review'",
    "UPDATE hub.core_pull SET review1_count = 1, review1_result = 'no_defect', review1_head_sha = head_sha,"
    " review1_on_head = true, review2_count = 1, review2_result = 'no_defect', review2_head_sha = head_sha,"
    " review2_on_head = true WHERE repo_id = %s AND number = 7",
)
"""A defect-free review record of each run at exactly `HEAD` of the measured pull request #7 with its review row and the
pull request's review columns, as `agent_hub.records.store.decide_review` and the reader write them: the test hub has
the switch `records_decide` on, so the real assessor (`FactsAssessor`, `facts._FACTS_RECORDED`) counts a review of
the coordinated repository only by such a record, and without them it refuses Ready `review1_missing`."""


def fresh(ops: Ops, repo: UUID) -> None:
    """`FACTS` kept facts of other pull requests and the fresh facts of the measured pull request #7 at `HEAD`, built
    after the reader's newest change, which allow Ready (Review 1 and Review 2 clean by their records, `RECORDED`, no
    person's hold, the Review 2 model decided)."""
    records, rows, columns = RECORDED
    ops.desk.execute(records, ops.desk.org, ops.desk.org, repo, HEAD)
    ops.desk.execute(rows, repo)
    ops.desk.execute(columns, repo)
    kept = {
        **facts_kept(),
        hubfacts.READY_HOLD: {"state": "none", "holder": None, "else": "none"},
        hubfacts.REVIEW2_MODEL_READ: True,
    }
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, 100000 + n, %s, md5('facts-' || n) || 'abcdefab', 'develop',"
        " '{\"heavy_rows\": \"success\"}'::jsonb, true,"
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
    ops.desk.execute("ANALYZE hub.core_pull_facts, hub.pull_record, hub.core_review, hub.core_pull")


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
        quiet(migrated_db, *SEEDED, "hub.core_pull_facts", "hub.pull_record", "hub.core_review")
        # the seed's dirty pages are written out before anything is measured (Review 1 of #1939): otherwise the
        # kernel's writeback of hundreds of megabytes runs under the measured statements, and a durable COMMIT of
        # the route waits behind it (the flush stall of V17, #1959); the route's own COMMIT stays measured
        with psycopg.connect(**{**admin_params(), "dbname": migrated_db.name}, autocommit=True) as admin:
            admin.execute("CHECKPOINT")
    return task, session, repo, wg


REPORT_LINKS = 50
"""The heads one report reads at once (`readying.Looks`): the measured pull request's and `REPORT_LINKS - 1` other pull
requests of the repository at their seeded heads, as many as a report of `reasons_timing.CANDIDATES` links names."""


def report_heads(repo: UUID, head: str) -> tuple[list[UUID], list[int], list[str]]:
    """The arrays of `readying._HEADS` for one report: the measured pull request #7 at `head`, then other pull
    requests of the seed (`volume`: number `1000 + n` at head `md5('ph-' || n) || 'abcdefab'`)."""
    others = range(1, REPORT_LINKS)
    numbers = [7] + [1000 + n for n in others]
    heads = [head] + [hashlib.md5(f"ph-{n}".encode()).hexdigest() + "abcdefab" for n in others]
    return [repo] * REPORT_LINKS, numbers, heads


def looks_figures(connection: Any, repo: UUID, now: Any) -> list[str]:
    """One report's Ready reads of `REPORT_LINKS` marked heads as a whole (`readying.Looks`): `failed` of each at its
    head, and `revert` of each for a newer head than the one marked readied; the runs over the bound."""

    def looked() -> None:
        repos, numbers, heads = report_heads(repo, HEAD)
        marked = list(zip(repos, numbers, heads, strict=True))
        looks = readying.Looks(heads=marked, marks=[(r, n, "c" * 40, hubfacts.head_key(r, n, h)) for r, n, h in marked])
        for head in looks.heads:
            looks.failed(connection, head, now)
        for mark in looks.marks:
            looks.revert(connection, mark, now)

    found = figures(f"readying.Looks ({REPORT_LINKS} marked heads, failed and revert)", timed(looked))
    return [f"Looks: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]


def revert(connection: Any, repo: UUID, now: Any) -> str:
    """`readying.revert` for a newer head than the measured `HEAD`, whose hub Readies the link marks readied: it reads
    every Ready of the pull request in the window and picks the marked head's (`READIED_BEFORE`)."""
    return readying.revert(connection, repo, 7, "c" * 40, readied=hubfacts.head_key(repo, 7, HEAD), now=now)


def generic_plans(connection: Any, statements: dict[str, tuple[str, Any]], repo: UUID, at: Any) -> list[str]:
    """Every statement and `readying.revert` once more with their generic plans (Review 1 of ed870a6): the hub's
    statements run prepared, and PostgreSQL may switch a prepared statement to its generic plan, which knows no
    parameter value, so no bound of the pull request's history may be a mere filter (`OLD_HISTORY`). The runs over the
    bound."""
    over: list[str] = []
    connection.execute("SET plan_cache_mode = force_generic_plan")
    try:
        for name, (statement, params) in statements.items():
            generic: Callable[[], Any] = functools.partial(connection.execute, statement, params, prepare=True)
            found = figures(f"generic statement {name}", timed(generic))
            over += [f"generic {name}: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]
        found = figures("generic readying.revert", timed(lambda: revert(connection, repo, at)))
        over += [f"generic revert: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]
    finally:
        connection.execute("RESET plan_cache_mode")
    return over


def versioned_figures(connection: Any, ops: Ops, device: Any, owner: tuple[str, str]) -> list[str]:
    """The changed statement of the registration and of auto-merge's report (ADR-1932, amendment of 2026-12-22 point
    3): the features and the runner version of the device in one probe of `device_pkey`, with its custom and its generic
    plan, and `readying.decide` refusing a runner below `GATE_WORK_MINIMUM` after that read; the runs over the bound."""
    task, wg = owner
    text = plan(connection, VERSIONED, (device,))
    assert "using device_pkey" in text, text
    found = figures("statement features_and_version", timed(lambda: features_and_version(connection, device)))
    over = [f"features_and_version: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]
    generic = functools.partial(connection.execute, VERSIONED, (device,), prepare=True)
    connection.execute("SET plan_cache_mode = force_generic_plan")
    try:
        found = figures("generic statement features_and_version", timed(generic))
    finally:
        connection.execute("RESET plan_cache_mode")
    over += [f"generic features_and_version: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]

    def outdated() -> None:
        # the registration's one read of the device, then H3e for a runner of version 6 (the fixture's device reports
        # the release's version; the refused route of `outdated_route` reports 6 itself)
        features, _version = features_and_version(connection, device)
        found = readying.decide(
            connection,
            TYPE,
            None,
            org=UUID(ops.desk.org),
            wg_id=UUID(wg),
            task_id=UUID(task),
            announced=lambda: readying.FEATURE in features,
            version=lambda: GATE_WORK_MINIMUM - 1,
        )
        assert found == readying.Decision(code=readying.RUNNER_OUTDATED), found

    found = figures("readying.decide (runner_outdated, with features_and_version)", timed(outdated))
    return over + [f"decide runner_outdated: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]


def outdated_route(ops: Ops, session: str, hub_time: HubTime) -> None:
    """The registration route refused `runner_outdated` for a runner of version 6 (ADR-1932, amendment of 2026-12-22
    point 3), measured at the hub; its figures and how many runs went over the bound are printed (module docstring)."""
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", GATE_WORK_MINIMUM - 1, ops.device.id)

    def refused() -> None:
        answer = ops.register(ops.request(session, TYPE, ready_target=None)).json()
        assert answer["state"] == "rejected", answer
        assert answer["error_code"] in (readying.RUNNER_OUTDATED, "params_invalid"), answer

    timed(refused)
    found = figures("route update refused runner_outdated (H3e, runner 6) at the hub", hub_time.take())
    over = [ms for ms in found["all_ms"] if ms >= BOUND_S * 1000]
    print(f"route runner_outdated over {BOUND_S * 1000:.0f} ms: {len(over)} of {len(found['all_ms'])}")


def stuck_slice(ops: Ops) -> tuple[tuple[Any, ...], list[list[Any]]]:
    """The parameters of `ready_job.WINDOW` for the first slice of the window of stuck claims, and that slice, full at
    this volume, as `ready._stuck` hands it to `ready_job.STUCK`."""
    start = ops.hub.clock() - pull_store.LIVE_WINDOW - readying.CLAIM_WINDOW
    window = (start, start, UUID(int=0), ready_job.SLICE)
    with ops.hub.pool.connection() as connection:
        rows = connection.execute(ready_job.WINDOW, window).fetchall()
    assert len(rows) == ready_job.SLICE
    return window, [list(column) for column in zip(*rows, strict=True)]


@pytest.mark.timing
def test_the_hubs_ready_holds_the_bound_at_production_volume(
    ops: Ops, seeded: tuple[str, str, UUID, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])  # the coordinator role's writer of every organization
    # the printed figures name this module's `ROWS` (`AGENT_HUB_READY_VOLUME_ROWS`), not the dispatch test's, and the
    # seed holds that many links (Review 1 of 72ab7f8: the figure lines printed the dispatch module's default)
    monkeypatch.setattr(dispatch_volume, "ROWS", ROWS)
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link")[0][0] >= ROWS
    task, session, repo, wg = seeded
    since = ops.hub.clock() - timedelta(hours=SINCE_HOURS)
    window, sliced = stuck_slice(ops)
    try:
        statements: dict[str, tuple[str, Any]] = {
            "OWN": (readying.OWN, {"org": UUID(ops.desk.org), "repo": REPO, "number": 7, "task": UUID(task)}),
            "MARK": (
                readying.MARK,
                {"head": hubfacts.head_key(repo, 7, HEAD), "repo": repo, "number": 7, "task": UUID(task)},
            ),
            "NEWEST": (readying.NEWEST, report_heads(repo, HEAD)),
            "COUNT": (readying.COUNT, (repo, 7, HEAD)),
            "COUNTS": (readying.COUNTS, report_heads(repo, HEAD)),
            "SHOWN": (readying.SHOWN, report_heads(repo, HEAD)[:2]),
            "COORDINATED": (readying.COORDINATED, (UUID(ops.desk.org), REPO)),
            "PENDING": (ready_job._PENDING, (ops.hub.clock() - pull_store.LIVE_WINDOW,) * 2 + (UUID(int=0), 50)),
            "FACTS": (prflow_facts._FACTS, (repo, 7)),
            "FACTS_RECORDED": (prflow_facts._FACTS_RECORDED, (repo, 7)),
            "READIED_BEFORE": (
                readying.READIED_BEFORE,
                (
                    *report_heads(repo, "c" * 40),
                    ops.hub.clock() - 2 * pull_store.LIVE_WINDOW,
                    ops.hub.clock() - readying.CLAIM_WINDOW,
                ),
            ),
            "SEEN_READY": (
                readying.SEEN_READY,
                {"repo": repo, "number": 7, "start": since, "until": since + readying.CLAIM_WINDOW},
            ),
            "REVERT_RECORDED": (
                readying.REVERT_RECORDED,
                (
                    UUID(ops.desk.org),
                    [
                        ready_job.compensation(REPO, 7, HEAD, READIED_KEY)[0],
                        ready_job.compensation(REPO, 7, HEAD, READIED_KEY, unclear=True)[0],
                    ],
                ),
            ),
            "DRAFT_SINCE": (
                ready_job.DRAFT_SINCE,
                {"repo": repo, "number": 7, "org": UUID(ops.desk.org), "readied_key": READIED_KEY, "since": since},
            ),
            "NODE": (ready_job.NODE, (repo, 7)),
            "RUN_TIMES": (ready_job.RUN_TIMES, (UUID(ops.desk.org), READIED_KEY)),
            "OTHER_READY": (
                ready_job.OTHER_READY,
                (since, repo, 7, since - pull_store.LIVE_WINDOW, READIED_KEY, HEAD),
            ),
            "RECORDED_KEYS": (
                ready_job.RECORDED_KEYS,
                (
                    UUID(ops.desk.org),
                    [ready_job.compensation(REPO, 7, HEAD, f"{n:064x}")[0] for n in range(readying.MAX_ATTEMPTS)]
                    + [READIED_KEY],
                ),
            ),
            "WRITTEN_BACK": (
                ready_job.WRITTEN_BACK,
                (since, repo, 7, since - pull_store.LIVE_WINDOW, ready_job.compensation(REPO, 7, HEAD, READIED_KEY)[0]),
            ),
            "WINDOW": (ready_job.WINDOW, window),
            "STUCK": (ready_job.STUCK, (*sliced, ops.hub.clock() - readying.CLAIM_WINDOW, ready_job.LIMIT)),
        }
        over: list[str] = []
        with ops.hub.pool.connection() as connection:
            for name, (statement, params) in statements.items():
                text = plan(connection, statement, params)
                for table in SCANNED:
                    assert f"Seq Scan on {table}" not in text, (name, text)
                run: Callable[[], Any] = functools.partial(connection.execute, statement, params)
                found = figures(f"statement {name}", timed(run))
                over += [f"{name}: run {i + 1} took {ms:.2f} ms" for i, ms in enumerate(found["all_ms"]) if ms >= 100]
            over += generic_plans(connection, statements, repo, ops.hub.clock())
            device = ops.device.id
            found = figures("statement features_of", timed(lambda: features_of(connection, device)))
            over += [f"features_of: {ms:.2f} ms" for ms in found["all_ms"] if ms >= BOUND_S * 1000]
            over += versioned_figures(connection, ops, device, (task, wg))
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
            figures("readying.revert", timed(lambda: revert(connection, repo, now)))
            over += looks_figures(connection, repo, now)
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
        outdated_route(ops, session, hub_time)
        assert not over, f"over {BOUND_S * 1000:.0f} ms at {ROWS} rows: {', '.join(over)}"
    finally:
        monkeypatch.undo()  # the writers of the organizations as before
