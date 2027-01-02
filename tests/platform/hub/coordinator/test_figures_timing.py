"""U-HUB-coordinator (timing, ADR-1191): the figures of the largest question, `TASKS` tasks over 62 days
(`agent_hub.coordinator.figurestore`), on a real PostgreSQL. Every statement of the job and of the route is judged by
itself: the slowest of each shape stays within the default maximum (`Statements`). The job reads every task and pull
request in transactions of its own, so each of them is timed as well, and the pure computing once; the route shows the
stored answer in every one of `ASKS` requests below the default maximum of an endpoint.

Every merged head was checked again after its merge, which the mirror of GitHub holds beside the runs before it, and has
a second attempt of its light run before the merge and a third one after it; the setting of the repository was saved
often since, as the releases of other pull requests and tasks were, and the hub built the facts of the merged head once
more after the merge. So each merge is judged by the mirror and the history of the setting, the releases and the facts.
The head before the merged one had a clean Review 2, and the merged one a visual review against it. Every second check
run names no workflow, so the mirror is asked for it. One task is read again as one of a repository whose light checks
the platform runs: each merged head has `REPORTS` statuses of their aggregate and as many check runs of its name. The
repository itself was saved often since, and only some saves say whether it was a coordinated one. The facts of the
first pull request were built a last time 30 days after its merge, so the history of all others until then is passed.
One task has an older pull request with the number of one in the period, whose heads are as many as one statement
reads. One more task, no part of the question, has two pull requests whose reads reach their bound (`_seed_wide`): the
time and the size of those reads are printed by themselves."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import selfmerge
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
"""Check runs of other heads of the repository, as many rows of the mirror's check runs, statuses and workflow runs, and
as many rows of the history of other tables."""
SAVES = 500
"""Saves of the setting of the repository over the period, and of the releases of pull requests and of tasks."""
BUILDS = 50_000
"""Earlier facts of other pull requests in the history, each of about 4 KiB, and as many records of them and saves
of the repository."""
REPORTS = 20
"""Statuses of the aggregate at each merged head, and as many check runs of another App with its name."""
WIDE = figurestore.ROWS + 1
"""The rows that make a read reach its bound (`_seed_wide`)."""
WIDE_ID, LATER_ID = 50_000_000, 60_000_000
"""Where the IDs of these rows begin: below those of the checks that ran again after a merge (`_seed_pull`)."""
OWNER = "invented-org"
SEEDED = (
    *("core_check", "core_pull", "core_pull_change", "core_pull_task", "core_review", "core_merge_rule", "row_history"),
    *("gh_check_run", "gh_status", "gh_workflow_run", "audit", "session", "github_budget_hour"),
    *("core_pull_facts", "core_pull_merge_release", "task_merge_release", "pull_record"),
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
    *(figurestore._FACTS, figurestore._VISUAL, figurestore._CONTROLLED),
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


def _sizes(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[int, int]]:
    """The largest answer of each bounded read from now on: its rows, and the characters of their values as text."""
    found: dict[str, tuple[int, int]] = {}
    original = figurestore._Reads.rows

    def rows(self: figurestore._Reads, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        answer = original(self, sql, *params)
        size = len(answer), sum(len(str(value)) for row in answer for value in row)
        found[sql] = max(size, found.get(sql, size))
        return answer

    monkeypatch.setattr(figurestore._Reads, "rows", rows)
    return found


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
    for table, key in (("core_pull_merge_release", "'repo_id', gen_random_uuid(), 'number', n"),
                       ("task_merge_release", "'task_id', gen_random_uuid()")):  # fmt: skip
        owner.execute(
            "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
            f" SELECT '{table}', 'update', jsonb_build_object({key}), jsonb_build_object('released', true, 'set_at',"
            " %s::timestamptz), 'org', %s, %s::timestamptz + n * %s::interval FROM generate_series(1, %s) n",
            (before, ops.desk.org, since, figurestore.PERIOD / SAVES, SAVES),
        )
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
        " SELECT 'core_pull_facts', 'update', jsonb_build_object('repo_id', gen_random_uuid(), 'number', n),"
        " jsonb_build_object('facts', (SELECT jsonb_object_agg('fact ' || k, md5(n || ' ' || k))"
        " FROM generate_series(1, 80) k), 'built_at', %s::timestamptz), 'org', %s,"
        " %s::timestamptz + n * %s::interval FROM generate_series(1, %s) n",
        (before, ops.desk.org, since, figurestore.PERIOD / BUILDS, BUILDS),
    )
    owner.execute(
        "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, as_of, written_at, source,"
        " seq, owner) SELECT 1000000 + n, %s, md5('o' || n / 40) || 'ffffffff', %s, 'success', %s, %s, %s, 'delivery',"
        " 1, %s FROM generate_series(1, %s) n",
        (GITHUB, light.STATUS, light.controller(), since, since, OWNER, OTHERS),
    )


def _seed_merge(ops: Ops, owner: psycopg.Connection[Any], repo: str, task: str, known: tuple[int, datetime]) -> None:
    """What the hub knew of the merged head at the merge: its facts, built once more after it, a release of the pull
    request and of its task that were taken back before it, the visual review, and the aggregate of its light checks."""
    number, merged = known
    head, reviewed, key = _sha(number, HEADS), _sha(number, HEADS - 1), (repo, number)
    built, again = merged - timedelta(minutes=1), merged + timedelta(minutes=2)
    last = merged + timedelta(days=30) if number == 1 else again
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', '{}', true, %s, %s)",
        (*key, ops.desk.org, head, last, last),
    )
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at) VALUES"
        " ('core_pull_facts', 'update', jsonb_build_object('repo_id', %s::text, 'number', %s::integer),"
        " jsonb_build_object('built_at', %s::timestamptz, 'facts', jsonb_build_object('checks', 'success',"
        " 'light_missing', false)), 'org', %s, %s)",
        (*key, built, ops.desk.org, again),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at, pull_node_id)"
        " VALUES (%s, %s, %s, false, %s, %s, 'PR_invented')",
        (*key, ops.desk.org, ops.scene.admin.id, built),
    )
    owner.execute(
        "INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at) VALUES (%s, %s, false, %s, %s)"
        " ON CONFLICT DO NOTHING",
        (task, ops.desk.org, ops.scene.admin.id, built),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)"
        " VALUES (gen_random_uuid(), %s, %s, %s, %s, gen_random_uuid(), 'created', 'operation', %s, %s)",
        (ops.desk.org, *key, task, built - timedelta(hours=HEADS), number),
    )
    owner.execute(
        "WITH r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id,"
        " task_id, at, run, passes, models, blockers, todos, hints) VALUES (gen_random_uuid(), %s, %s, %s, %s,"
        " 'review', %s, gen_random_uuid(), %s, %s, 2, 1, ARRAY['model-one'], 0, 0, 0) RETURNING *)"
        " INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) SELECT gen_random_uuid(), org_id, repo_id, number, id, 2, head_sha, 'no_defect', 0, 'dev-two',"
        " at, at FROM r",
        (ops.desk.org, ops.desk.wg, *key, reviewed, task, built - timedelta(hours=1)),
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
        " visual_base_sha, visual_result, visual_defects, visual_files, visual_digest) VALUES (gen_random_uuid(), %s,"
        " %s, %s, %s, 'visual_review', %s, gen_random_uuid(), %s, %s, %s, 'approved', 0, 2, repeat('e', 64))",
        (ops.desk.org, ops.desk.wg, *key, head, task, built, reviewed),
    )
    owner.execute(
        "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, as_of, written_at, source,"
        " seq, owner) SELECT %s::bigint * 100 + n, %s, %s, %s, 'success', %s, %s, %s, 'delivery', 1, %s"
        " FROM generate_series(1, %s) n",
        (number, GITHUB, head, light.STATUS, light.controller(), built, built, OWNER, REPORTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
        " conclusion, fact_digest, seq, as_of, written_at, source, owner) SELECT 900000000 + %s::bigint * 100 + n, %s,"
        " %s, %s, 1, 15368, 'github-actions', 'completed', 'success', sha256('x'), 1, %s, %s, 'delivery', %s"
        " FROM generate_series(1, %s) n",
        (number, GITHUB, head, light.STATUS, built, built, OWNER, REPORTS),
    )


def _seed(ops: Ops, owner: psycopg.Connection[Any], since: datetime) -> tuple[list[str], str]:
    """The tasks of the question, and the one whose reads reach their bound."""
    repo = str(uuid7())
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, %s, %s, 'ok', 60, false)",
        (repo, ops.desk.org, REPO, GITHUB, since - timedelta(days=1)),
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
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
        " SELECT 'core_repo', 'update', jsonb_build_object('id', %s::text), CASE WHEN mod(n, 100) = 0"
        " THEN jsonb_build_object('coordinated', true) ELSE jsonb_build_object('read_error', 'Invented') END, 'org',"
        " %s, %s::timestamptz + n * %s::interval FROM generate_series(1, %s) n",
        (repo, ops.desk.org, since, figurestore.PERIOD / BUILDS, BUILDS),
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at) SELECT gen_random_uuid(),"
        " %s, %s, %s, 1000 + n, 'notice', lpad(to_hex(n), 40, 'f'), %s FROM generate_series(1, %s) n",
        (ops.desk.org, ops.desk.wg, repo, since, BUILDS),
    )
    tasks = [_on(ops)[0] for _ in range(TASKS)]
    for place, task in enumerate(tasks):
        for pull in range(PULLS):
            created = since + timedelta(days=20 * pull, hours=place)
            _seed_pull(ops, owner, repo, task, (1 + place * PULLS + pull, created))
    _seed_older(ops, owner, tasks[0], since - timedelta(days=1))
    return tasks, _seed_wide(ops, owner, repo, since + timedelta(days=1))


def _seed_wide(ops: Ops, owner: psycopg.Connection[Any], repo: str, created: datetime) -> str:
    """A task with two pull requests whose reads reach their bound. The merged head of the first one has `WIDE` checks
    of which no row names a workflow, so the mirror is asked for each of them, every one in a check suite of its own.
    The checks of the second one, which ran again after the merge, have `WIDE` more runs in the mirror from after it,
    and as many later statuses of the same names, of which none stood at the merge."""
    task, number, merged = _on(ops)[0], TASKS * PULLS + 1, created + timedelta(hours=HEADS + 1)
    for one in (number, number + 1):
        _seed_pull(ops, owner, repo, task, (one, created))
    head, later = _sha(number, HEADS), _sha(number + 1, HEADS)
    ended, suite = merged - timedelta(minutes=20), (number + 1) * 100 + HEADS
    owner.execute("DELETE FROM hub.core_check WHERE repo_id = %s AND head_sha = %s", (repo, head))
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, started_at, completed_at, read_at) SELECT gen_random_uuid(), %s, %s, %s, 'check_run', '',"
        " 'wide ' || n, 'completed', 'success', %s::bigint + n, %s, %s, now() FROM generate_series(1, %s) n",
        (ops.desk.org, repo, head, WIDE_ID, ended - timedelta(minutes=5), ended, WIDE),
    )
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, workflow_name,"
        " check_suite_id, status, conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source,"
        " owner, event) SELECT %s::bigint + n, %s, %s, 1, '.github/workflows/wide.yml', 'wide', %s::bigint + n,"
        " 'completed', 'success', '{}', %s, sha256('x'), 1, %s, %s, 'delivery', %s, 'push'"
        " FROM generate_series(1, %s) n",
        (WIDE_ID, GITHUB, head, WIDE_ID, ended, ended, ended, OWNER, WIDE),
    )
    runs = (
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, status, conclusion, fact_digest,"
        " seq, as_of, written_at, source, owner) SELECT %s::bigint + n, %s, %s, {}, {}, 'completed', 'success',"
        " sha256('x'), 1, %s, %s, 'delivery', %s FROM generate_series(1, %s) n"
    )
    after = merged + timedelta(minutes=1)
    owner.execute(
        runs.format("'wide ' || n", f"{WIDE_ID} + n"),
        (WIDE_ID, GITHUB, head, ended, ended, OWNER, WIDE),
    )
    owner.execute(
        runs.format(f"'check ' || (1 + mod(n, {CHECKS}))", str(suite)),
        (LATER_ID, GITHUB, later, after, after, OWNER, WIDE),
    )
    owner.execute(
        "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, as_of, written_at, source,"
        " seq, owner) SELECT %s::bigint + n, %s, %s, 'check ' || (1 + mod(n, %s)), 'success', 'dev-one', %s, %s,"
        " 'delivery', 1, %s FROM generate_series(1, %s) n",
        (LATER_ID, GITHUB, later, CHECKS, after, after, OWNER, WIDE),
    )
    return task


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
    _seed_merge(ops, owner, repo, task, (number, merged))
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
    tasks, wide = _seed(ops, owner, since)
    monkeypatch.setattr(selfmerge, "_BOUND", [True])  # the setting acts only while the hub merges by itself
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
    assert len(reads) == TASKS * (1 + PULLS)
    with monkeypatch.context() as platform:
        platform.setattr(light, "PLATFORM", {REPO: ("checks",)})
        again = figurestore.read_task(ops.hub.pool, period, UUID(tasks[0]))
    with monkeypatch.context() as bound:
        sizes, alone = _sizes(bound), Statements(bound)
        cut = figurestore.read_task(ops.hub.pool, period, UUID(wide))
    monkeypatch.setattr(figurestore, "transaction", transaction)
    # both reads reached their bound, and no later status was read
    assert [pull.cut for pull in cut.pulls] == [True, True]
    assert sizes[figurestore._CHECKS][0] == sizes[figurestore._EARLIER_RUNS][0] == figurestore.ROWS
    assert sizes[figurestore._EARLIER_STATUSES] == (0, 0)
    for name in ("_CHECKS", "_EARLIER_RUNS"):
        sql = getattr(figurestore, name)
        seconds, (count, characters) = alone.slowest[timing.shape_of(sql)], sizes[sql]
        print(f"\n{name} at its bound: {seconds * 1000:.1f} ms, {count} rows, {characters / 1024:.0f} KiB as text")
    # the facts of the merge prove the aggregate, so each of its merges is judged as well
    assert figures.compute([again], until, {})["all"]["figures"]["permitted"]["count"] == PULLS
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
