"""U-HUB-coordinator (timing, ADR-1191): the figures of the largest question, `TASKS` tasks over 62 days
(`agent_hub.coordinator.figurestore`), on a real PostgreSQL. Every statement of the job and of the route is judged by
itself: the slowest of each shape stays within the default maximum (`Statements`). The job reads every task and pull
request in transactions of its own, so each of them is timed as well, and the pure computing once; the route shows the
stored answer in every one of `ASKS` requests below the default maximum of an endpoint.

Every merged head was checked again after its merge, which the mirror of GitHub holds beside the runs before it, and has
a second attempt of its light run before the merge and a third one after it; the setting of the repository was saved
often since. So each merge is judged by the mirror and the history of the setting. Every second check run names no
workflow, so the mirror is asked for it. One task has an older pull request with the number of one in the period, whose
heads are as many as one statement reads."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import figures, figurestore, light
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import _now, _on
from tests.platform.hub.coordinator.test_figurestore import GITHUB, _audit, _context, _path
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

REPO = "invented-org/invented-core"
TASKS = 50
PULLS = 3
"""Pull requests of each task, one after the other over the period."""
HEADS = 4
CHECKS = 40
"""Check runs of each head."""
OLDER_HEADS = figurestore.ROWS
"""Changes of the head of the older pull request (`_seed_older`)."""
OTHERS = 200_000
"""Check runs of other heads of the repository, as many rows of the mirror's check runs and workflow runs, and as many
rows of the history of other tables."""
SAVES = 500
"""Saves of the setting of the repository over the period."""
OWNER = "invented-org"
SEEDED = (
    *("core_check", "core_pull", "core_pull_change", "core_pull_task", "core_review", "core_merge_rule", "row_history"),
    *("gh_check_run", "gh_workflow_run", "audit", "session", "github_budget_hour"),
)
IDENTITIES = 20
"""Identities with a row for each of three resources and every hour of the period."""
ASKS = 20
ROUTE_S = 0.5
"""The default maximum of an endpoint."""
READ_S = 1.0
"""One task or pull request in its transaction: several statements, none of them a request, each judged by itself."""
COMPUTE_S = 5.0
"""The pure computing of the whole question, in the job alone."""
LATEST = (
    *(figurestore._LATER, figurestore._LIGHT, figurestore._EARLIER_RUNS, figurestore._EARLIER_STATUSES),
    *(figurestore._HUB, figurestore._FIRST_HOUR, figurestore._ADMIT, figurestore._CHECKS, figurestore._HEADS_OF),
)
"""The statements added last: the test is worth nothing for one of them it does not run."""


class Statements:
    """The slowest time of each statement shape on the hub's connections, as the hub's own timing records it
    (`agent_hub.http.timing.TIMINGS.statement`), from its making to the end of the test."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.slowest: dict[timing.Shape, float] = {}
        self.lock = threading.Lock()
        original = timing.TIMINGS.statement

        def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
            with self.lock:
                self.slowest[shape] = max(seconds, self.slowest.get(shape, 0.0))
            original(owner, shape, seconds, *limit)

        monkeypatch.setitem(vars(timing.TIMINGS), "statement", statement)

    def ranked(self) -> list[str]:
        """Each shape with its slowest time, the slowest first."""
        with self.lock:
            found = sorted(self.slowest.items(), key=lambda item: -item[1])
        return [f"{seconds * 1000:.1f} ms {shape.digest} {shape.text[:100]}" for shape, seconds in found]

    def over(self) -> list[str]:
        """Those of `ranked` above the bound of a statement."""
        with self.lock:
            count = sum(seconds > maximum.DEFAULT_SECONDS for seconds in self.slowest.values())
        return self.ranked()[:count]


def _sha(number: int, head: int) -> str:
    return f"{number * 100 + head:040x}"


def _seed_others(ops: Ops, owner: psycopg.Connection[Any], since: datetime) -> None:
    """What the statements have to pass over: the mirror's runs of other heads, the history of other tables, and the
    setting of the repository with its saves."""
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, status, conclusion, fact_digest,"
        " seq, as_of, written_at, source, owner) SELECT 1000000 + n, %s, md5('o' || n / 40) || 'ffffffff',"
        " 'check ' || mod(n, 40), 1000000 + n / 40, 'completed', 'success', sha256('x'), 1, %s, %s, 'delivery', %s"
        " FROM generate_series(1, %s) n",
        (GITHUB, since, since, OWNER, OTHERS),
    )
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, workflow_name,"
        " check_suite_id, status, conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source,"
        " owner, event) SELECT 1000000 + n, %s, md5('o' || n / 4) || 'ffffffff', 1, '.github/workflows/ci.yml', 'ci',"
        " 1000000 + n, 'completed', 'success', '{}', %s, sha256('x'), 1, %s, %s, 'delivery', %s, 'workflow_dispatch'"
        " FROM generate_series(1, %s) n",
        (GITHUB, since, since, since, OWNER, OTHERS),
    )
    before = since - timedelta(days=1)
    owner.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
        " VALUES (%s, %s, 'develop', 'both', 'all', now())",
        (ops.desk.org, REPO),
    )
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
        " SELECT 'core_merge_rule', 'update', jsonb_build_object('org_id', %s::text, 'repo', %s::text, 'base',"
        " 'develop'), jsonb_build_object('merge_after', 'review1', 'set_at', %s::timestamptz), 'org', %s,"
        " %s::timestamptz + n * %s::interval FROM generate_series(1, %s) n",
        (ops.desk.org, REPO, before, ops.desk.org, since, figurestore.PERIOD / SAVES, SAVES),
    )
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
        " SELECT 'core_pull', 'update', jsonb_build_object('id', n), jsonb_build_object('title', 'Invented'), 'org',"
        " %s, %s::timestamptz + n * %s::interval FROM generate_series(1, %s) n",
        (ops.desk.org, since, figurestore.PERIOD / OTHERS, OTHERS),
    )


def _seed(ops: Ops, owner: psycopg.Connection[Any], since: datetime) -> list[str]:
    repo = str(uuid7())
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, %s, now(), 'ok', 60, false)",
        (repo, ops.desk.org, REPO, GITHUB),
    )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, started_at, completed_at, read_at) SELECT gen_random_uuid(), %s, %s,"
        " md5('o' || n / 40) || 'ffffffff', 'check_run', 'ci', 'check ' || mod(n, 40), 'completed', 'success', n,"
        " %s, %s, now() FROM generate_series(1, %s) n",
        (ops.desk.org, repo, since, since, OTHERS),
    )
    owner.execute(
        "INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, held_write,"
        " held_read, held_background, longest_write, longest_read, longest_background) SELECT 'installation:' || i, r,"
        " h, 5000, 0, 1, 1, 1, 5, 6, 7 FROM generate_series(1, %s) i, unnest(ARRAY['core', 'graphql', 'search']) r,"
        " generate_series(date_trunc('hour', %s::timestamptz, 'UTC'), %s, interval '1 hour') h",
        (IDENTITIES, since, since + figurestore.PERIOD),
    )
    _seed_others(ops, owner, since)
    tasks = [_on(ops)[0] for _ in range(TASKS)]
    for place, task in enumerate(tasks):
        for pull in range(PULLS):
            created = since + timedelta(days=20 * pull, hours=place)
            _seed_pull(ops, owner, repo, task, (1 + place * PULLS + pull, created))
    _seed_older(ops, owner, tasks[0], since - timedelta(days=1))
    return tasks


def _seed_older(ops: Ops, owner: psycopg.Connection[Any], task: str, created: datetime) -> None:
    """A pull request of the task in another repository from before the period with the number of its first one there,
    and `OLDER_HEADS` changes of its head."""
    repo, head = str(uuid7()), "md5('older' || {}) || 'ffffffff'"
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-other', now(), 'ok', 60, false)",
        (repo, ops.desk.org),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (gen_random_uuid(), %s, %s, 1, 'Older change', 'dev-one', true, 'open', 'develop', 'older',"
        f" {head.format('%s::integer')}, %s, %s, 'draft', true, false, false, now(), 'reconcile')",
        (ops.desk.org, repo, OLDER_HEADS, created, created),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (gen_random_uuid(), %s, %s, 1, %s, 'title', %s)",
        (ops.desk.org, repo, task, created),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, 1, %s::timestamptz + n * interval '1 second', 'head',"
        f" {head.format('n - 1')}, {head.format('n')}, 'reconcile' FROM generate_series(1, %s) n",
        (ops.desk.org, repo, created, OLDER_HEADS),
    )


def _seed_pull(ops: Ops, owner: psycopg.Connection[Any], repo: str, task: str, known: tuple[int, datetime]) -> None:
    """A merged pull request with `HEADS` heads an hour apart; each has `CHECKS` checks, a light run of two attempts, a
    Review 1, and a job that was delivered and ordered again at once. The checks and the light run of the merged head
    ran again after the merge: of the checks `hub.core_check` keeps only those runs, the mirror the ones before too. It
    has no Review 2, which the setting of its repository permitted then."""
    number, created = known
    merged = created + timedelta(hours=HEADS + 1)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (gen_random_uuid(), %s, %s, %s, 'Invented change', 'dev-one', true, 'merged', 'develop', 'feature',"
        " %s, %s, %s, %s, %s, 'draft', true, false, false, now(), 'reconcile')",
        (ops.desk.org, repo, number, _sha(number, HEADS), created, merged, merged, merged),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (gen_random_uuid(), %s, %s, %s, %s, 'title', %s)",
        (ops.desk.org, repo, number, task, created),
    )
    for head in range(1, HEADS + 1):
        arrived, sha = created + timedelta(hours=head), _sha(number, head)
        owner.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (gen_random_uuid(), %s, %s, %s, %s, 'head', %s, %s, 'reconcile')",
            (ops.desk.org, repo, number, arrived, _sha(number, head - 1), sha),
        )
        run, seen = number * 100 + head, arrived + timedelta(minutes=5)
        # the attempts of the light run and the check runs, each with when they were last seen: the newest of each last
        attempts, runs = [(1, seen), (2, seen)], [(run + 100_000, seen)]
        if head == HEADS:
            attempts.append((3, merged + timedelta(minutes=15)))
            runs.append((run + 1_000_000, merged + timedelta(minutes=15)))
        first_id, ended = runs[-1]
        owner.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
            " github_id, started_at, completed_at, read_at) SELECT gen_random_uuid(), %s, %s, %s, 'check_run',"
            " CASE WHEN mod(n, 2) = 0 THEN '' ELSE 'ci' END, 'check ' || n, 'completed', 'success',"
            " %s::bigint * 100 + n, %s, %s, now() FROM generate_series(1, %s) n",
            (ops.desk.org, repo, sha, first_id, ended - timedelta(minutes=5), ended, CHECKS),
        )
        for attempt, at in attempts:
            owner.execute(
                "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, workflow_name,"
                " check_suite_id, status, conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at,"
                " source, owner, event) VALUES (%s, %s, %s, %s, '.github/workflows/ci.yml', 'ci', %s, 'completed',"
                " 'success', '{}', %s, sha256('x'), 1, %s, %s, 'delivery', %s, 'workflow_dispatch')",
                (run, GITHUB, sha, attempt, run, arrived, at, at, OWNER),
            )
        for base, at in runs:
            owner.execute(
                "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, status, conclusion,"
                " fact_digest, seq, as_of, written_at, source, owner) SELECT %s::bigint * 100 + n, %s, %s,"
                " 'check ' || n, %s, 'completed', 'success', sha256('x'), 1, %s, %s, 'delivery', %s"
                " FROM generate_series(1, %s) n",
                (base, GITHUB, sha, run, at, at, OWNER, CHECKS),
            )
        owner.execute(
            "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects,"
            " author, at, read_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, 1, %s, %s, %s, 'dev-two', %s, %s)",
            (ops.desk.org, repo, number, run, sha, *(("no_defect", 0) if head == HEADS else ("defects", 2)),
             arrived + timedelta(minutes=30), arrived + timedelta(minutes=30)),
        )  # fmt: skip
        row = {"mode": "coordinator", "step": "review_1", "number": number}
        _audit(ops, task, arrived, "task.mode_driver", **row, job="review_1", head=sha)
        _audit(ops, task, arrived + timedelta(minutes=1), "task.mode_driver", **row, device=True)
        _audit(ops, task, arrived + timedelta(minutes=2), "task.mode_driver", **row, job="review_1", head=sha)


@pytest.mark.timing
def test_the_largest_question_stays_within_its_bounds(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    until = _now(ops).replace(microsecond=0) - timedelta(hours=1)
    since = until - figurestore.PERIOD
    tasks = _seed(ops, owner, since)
    monkeypatch.setattr(light, "LIGHT", {REPO: ("ci.yml",)})
    monkeypatch.setattr(light, "RUNS", {REPO: ("ci",)})
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))

    reads: list[float] = []
    statements = Statements(monkeypatch)

    class Timed:
        """A transaction of the job from its begin to its commit."""

        def __init__(self, pool: Any) -> None:
            self.inner = transaction(pool)
            self.begun = 0.0

        def __enter__(self) -> Any:
            self.begun = time.perf_counter()
            return self.inner.__enter__()

        def __exit__(self, *raised: Any) -> Any:
            left = self.inner.__exit__(*raised)
            reads.append(time.perf_counter() - self.begun)
            return left

    period = figurestore.Period(UUID(ops.desk.wg), since, until)
    monkeypatch.setattr(figurestore, "transaction", Timed)
    found = [figurestore.read_task(ops.hub.pool, period, UUID(task)) for task in tasks]
    monkeypatch.setattr(figurestore, "transaction", transaction)
    assert len(reads) == TASKS * (1 + PULLS)
    assert [len(older.heads) for task in found for older in task.outside] == [OLDER_HEADS + 1]  # every one was read
    begun = time.perf_counter()
    shown = figures.compute(found, until, {})
    computed = time.perf_counter() - begun
    assert (shown["all"]["tasks"], shown["all"]["pulls"]) == (TASKS, TASKS * PULLS)
    assert shown["items_left_out"] > 0  # the answer the route shows is as long as one can be
    # each merge was judged by the setting, the checks and the light run of its time
    assert shown["all"]["figures"]["permitted"]["count"] == TASKS * PULLS

    # a platform admin's answer runs two statements more: over the hours of the whole period, and for the first one kept
    asker = ops.scene.reader
    ops.desk.execute("INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 1)", asker.id)
    body = {"tasks": tasks, "since": format_time(since), "until": format_time(until)}
    assert asker.browser.post(_path(ops), json=body).json()["state"] == "computing"
    assert figurestore.run_pass(_context(ops)) == 1
    stack = ops.hub.app.middleware_stack
    assert stack is not None  # built by the requests of the scene
    hub_time = HubTime(stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", hub_time)
    for _ in range(ASKS):
        answer = asker.browser.post(_path(ops), json=body).json()
        assert answer["state"] == "computed"
        assert answer["figures"]["hub"]["github_waits"]["count"] > IDENTITIES
    print(f"\n{TASKS} tasks, {TASKS * PULLS} pull requests: {len(reads)} transactions, {sum(reads):.2f} s together,"
          f" max {max(reads) * 1000:.1f} ms; computing {computed * 1000:.1f} ms;"
          f" route max {max(hub_time.seconds) * 1000:.1f} ms over {ASKS} requests; the slowest statements:",
          *statements.ranked()[:10], sep="\n")  # fmt: skip
    assert len(hub_time.seconds) == ASKS
    assert {timing.shape_of(sql) for sql in LATEST} <= set(statements.slowest)
    assert statements.over() == []
    assert max(reads) < READ_S
    assert computed < COMPUTE_S
    assert max(hub_time.seconds) < ROUTE_S
