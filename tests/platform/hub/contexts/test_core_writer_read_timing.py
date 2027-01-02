"""ADR-1191: `GET /v1/device/core-writer/{owner}/{name}` answers every single call within the maximum in the hub's
process, and every database statement of it stays within it, on a real PostgreSQL (`agent_hub.pulls.device_writer`), at
a volume above production's (`filled`, ADR-1191 section 6): every index the statement uses has many rows to pass over,
and the open pull requests, which it reads one by one, are many.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The 99th percentile and the median
are printed only as an aid for reports (`docs/platform/hub-call-inventory.md`). Marked `timing`: it runs only in a
measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
from uuid import UUID

import pytest

from agent_hub.http import limits, timing
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
)
from tests.platform.hub.contexts.test_core_writer_read import (
    LOGIN,
    OTHER_APP,
    core,
    covered,
    mirrored,
    path,
    pulled,
    reach,
    record,
    wrote,
)
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

CALLS, WARM = 200, 20
PULLS, OPEN = 5_000, 200
"""The pull requests of the core repository, and how many of them are open."""
COVERED_PULLS, COVERED_OPEN = 10_000, 500
"""The same of a repository outside the core ones."""
WRITES, HOT, APPS, REPOS = 100_000, 50_000, 20, 500
"""The writes of branches the hub keeps, how many of them are of one branch used again and again, the further Apps of
the workgroup, and what the installation reaches."""
GAPS = 20_000
OUTSIDE = "someone-else/tool"
LACKING = "another-owner/tool"
"""A repository the kept answer does not name: the deliveries since that answer are looked through."""
READ_ONLY = "someone-else/repo-1"
DELIVERIES = 6_000
"""The deliveries stored since that answer, more than the statement looks through (`device_writer.TOLD_MAX`)."""
EARLY = UUID("00000000-0001-7000-8000-000000000000")
"""The event of a write long before every other one."""
SEEDED = (
    "hub.core_pull",
    "hub.core_pull_facts",
    "hub.covered_pull",
    "hub.core_head_write",
    "hub.core_branch_place",
    "hub.gh_repo",
    "hub.gh_pull",
    "hub.installation_reach",
    "hub.gh_delivery_gap",
    "hub.github_delivery_raw",
)
_PULLS = """
INSERT INTO hub.{table} SELECT (jsonb_populate_record(p, jsonb_build_object('id', gen_random_uuid(), 'number', 100 + i,
  'head', 'branch-' || i, 'author', 'person-' || i %% 40, 'state', CASE WHEN i <= %s THEN 'open' ELSE 'closed' END,
  'closed_at', CASE WHEN i <= %s THEN NULL ELSE now() END))).*
FROM hub.{table} p, generate_series(1, %s) i WHERE p.repo_id = %s AND p.number = 7
"""
_FACTS = """
INSERT INTO hub.core_pull_facts SELECT (jsonb_populate_record(f, jsonb_build_object('number', 100 + i))).*
FROM hub.core_pull_facts f, generate_series(1, %s) i WHERE f.repo_id = %s AND f.number = 7
"""
_WRITES = """
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)
SELECT (lpad(to_hex((extract(epoch FROM w.at) * 1000)::bigint - i), 12, '0') || '7' || substr(md5(i::text), 1, 3)
  || '8' || substr(md5(i::text), 4, 15))::uuid, w.org_id,
  CASE WHEN i %% 2 = 0 THEN w.task_id ELSE gen_random_uuid() END, w.repo_id,
  CASE WHEN i <= %s THEN 'feature' ELSE 'branch-' || i %% 5000 END, w.head_sha, w.at - i * interval '1 millisecond'
FROM hub.core_head_write w, generate_series(1, %s) i WHERE w.repo_id = %s
"""
"""The operations of earlier writes, by IDs that name their time as the hub makes them (UUIDv7): `HOT` of them wrote
the branch the calls ask for, half of them the asking task's own (Review 2 of #5300)."""


_PLACES = """
INSERT INTO hub.core_branch_place (repo_id, name, org_id, present, at)
SELECT r.id, CASE WHEN i = 0 THEN 'feature' ELSE 'branch-' || i END, r.org_id, i = 0, now()
FROM hub.core_repo r, generate_series(0, %s) i WHERE r.id = %s
"""
_MIRROR = """
INSERT INTO hub.gh_pull SELECT (jsonb_populate_record(p, jsonb_build_object('id', 10000 + i, 'number', 100 + i,
  'head_ref', 'branch-' || i))).* FROM hub.gh_pull p, generate_series(1, %s) i WHERE p.repository_id = 70
"""
_GAPS = """
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, repository_id)
SELECT 'app:agent', 'gap-' || i, 'push', 502, 'failed', now() - interval '1 year', now(),
  CASE WHEN i %% 2 = 0 THEN 70 END
FROM generate_series(1, %s) i
"""
"""The lost pushes of the core repository and of none (`GAPS`), all from before the kept places."""
_DELIVERIES = """
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at)
SELECT i, 'd-' || i, gen_random_uuid(), 'push', NULL, 'someone-else', 'someone-else/repo-' || i %% 500,
  jsonb_build_object('user-agent', repeat('x', 600)), b.body, octet_length(b.body), sha256(b.body),
  now() - interval '30 seconds' + i * interval '1 millisecond'
FROM generate_series(1, %s) i, LATERAL (SELECT convert_to(string_agg(md5(i || '-' || n), ''), 'UTF8') AS body
  FROM generate_series(1, 50) n) b
"""
"""Deliveries of 1600 bytes, which stand in the row itself: larger ones are kept beside it and cost the read less."""


def _filled(ops: Ops, repo_id: str, outside: str) -> None:  # noqa: F811
    """A volume above production's in every table the statement reads (`SEEDED`)."""
    for table, open_, every, found in (
        ("core_pull", OPEN, PULLS, repo_id),
        ("covered_pull", COVERED_OPEN, COVERED_PULLS, outside),
    ):
        ops.desk.execute(_PULLS.format(table=table), open_, open_, every, found)
    ops.desk.execute(_FACTS, PULLS, repo_id)
    ops.desk.execute(_WRITES, HOT, WRITES, repo_id)
    ops.desk.execute(_PLACES, WRITES, repo_id)
    mirrored(ops, 70)
    ops.desk.execute(_MIRROR, COVERED_PULLS)
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE id = %s", repo_id)
    ops.desk.execute(_GAPS, GAPS)
    for index in range(APPS):
        record(ops, app=OTHER_APP + index, slug=f"other-app-{index}")
    reach(ops, *(f"someone-else/repo-{index}" for index in range(REPOS)), OUTSIDE, REPO.lower())
    ops.desk.execute(_DELIVERIES, DELIVERIES)


@pytest.fixture
def filled(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    migrated_db: HubDatabase,
) -> tuple[str, str]:
    """The scene at its volume as marked fixture setup (`tests/platform/hub/statement_budget.py`), vacuumed and analyzed
    before the first measured call (`quiet`); the record that writes and the session that asks."""
    with statement_budget.fixture_setup("filled"):
        repo_id = core(ops, core_org)
        writer = record(ops)
        pulled(ops, repo_id, fork=True, author=LOGIN)
        task, session = ops.session()
        wrote(ops, repo_id, task)
        _filled(ops, repo_id, covered(ops, author=LOGIN))
    quiet(migrated_db, *SEEDED)
    return writer, session


@pytest.mark.timing
def test_the_account_that_writes_and_each_statement_stay_below_100_ms(
    ops: Ops,  # noqa: F811
    filled: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    writer, session = filled
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)
    asked = [
        path(session, act="pull", branch="feature"),
        path(session, branch="feature", login=LOGIN.removesuffix("[bot]"), fork=1, wrote=EARLY),
        path(session, act="change", number=7),
        path(session, OUTSIDE, branch="feature", login="another"),
        path(session, OUTSIDE, act="pull", branch="branch-1", login="person-1", here=1),
        path(session, OUTSIDE, act="change", number=7),
        path(session, LACKING, branch="feature", login="another"),
    ]
    # one the installation may only read: the deliveries since the answer are looked through for it as well
    ops.desk.execute(
        "UPDATE hub.installation_reach SET read_only = %s, writable = array_remove(writable, %s)",
        [READ_ONLY],
        READ_ONLY,
    )
    asked.append(path(session, READ_ONLY, branch="feature", login="another"))
    account = {"identity": writer, "login": LOGIN, "installed": True}

    def call(target: str) -> float:
        before = len(timer.seen)
        response = client.get(target)
        assert response.status_code == 200, response.text
        assert response.json()["writer"] == (None if target in asked[-2:] else account)
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for index in range(WARM):
        call(asked[index % len(asked)])
    gc.collect()
    durations = [call(asked[index % len(asked)]) for index in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-writer" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
