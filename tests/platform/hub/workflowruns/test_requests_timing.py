"""U-HUB-workflowruns (timing, ADR-1191): every route of the starts and re-runs answers each call within the maximum in
the hub's process, on a real PostgreSQL, at a volume far above the real one, and so does every statement of the routes
and of the job `workflowruns.send`.

The estate is `support.Estate` with

- `RUNS` ended runs of `AGENT` over 2,000 branches, every 20th on develop, and `STALE` unfinished ones whose end was
  lost (older than `slots.ENDED_AFTER`, which the slot must pass over by its index);
- `FORKS` unfinished runs of a fork's develop, newer than those, which are never develop's own;
- `OTHERS` runs of another repository;
- `REASONS` reasons of the mirror about runs of `AGENT`: every 40th an open tie, the one after it an open failed
  delivery of a run of another branch, each looked up by its run, every other one closed;
- `REPOSITORIES` more repositories the organization keeps, each with develop, staging and main;
- `PULLS` pull requests of `AGENT` in the reader's and the mirror's table, every tenth open, each linked to a task, and
  `LINKS` links of the one a start names;
- `TAKEN` deliveries the projector took and `WAITING` it has not, just under `target.AHEAD`, which every read of the
  mirror's state looks through; `LATE` of the taken ones and all waiting ones arrived within the time a start looks
  back, every 30th a push of `AGENT` to the branch a start names with a body of 20 kB, all of which that start reads;
- `RUNS_OUTSIDE` runs of a repository the hub does not coordinate, among `REACHED` ones its installation reaches and
  the mirror names, and `GAPS` deliveries the ledger knows the hub missed, all older than the runs a cut list shows, of
  the one webhook the hub expects, beside `FORMER` ones it does not expect any more; GitHub's list named no event of
  every 49th, of each repository and of none, so the partial indexes of the gaps without an event are not empty;
- `REQUESTS` ended requests of the organization, every fourth on develop, and `RECENT` refused ones on develop within
  the last two hours, which the slot's read must pass over;
- `REQUESTS` ended requests outside the list, in their own table.

Measured, `CALLS` calls each, by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`,
`Bench`), every one below the maximum: a start stored, a start refused `run_active` with its audit row in a transaction
of its own, a start on the branch of a pull request, a re-run stored, a request shown with the run it made, the newest
runs of the repository and of develop, and the re-run and the newest runs of a repository outside the list. A
slow call writes the hub's line `hub.slow`, here from the maximum on, with its database, pool, thread and outbound time,
and the test prints the slowest statements of the starts, `COMMIT` among them. Every statement of `slots`, `store`,
`target`, `outside` and `jobs` on these tables and the mirror's position (`ci.POSITION`) is timed one by one on a
connection of the hub's role. The plans of the reads are asserted to go by index, never by a
sequential scan of a seeded table.

The test marked `timing` holds the bound. The test of every run (ADR-3753) makes the same calls and reads the same plans
over the smaller volume `PLANNED` and judges no time."""

from __future__ import annotations

import re
import sys
import time
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.ghmirror import checks, ci
from agent_hub.http import limits, timing
from agent_hub.workflowruns import jobs, outside, slots, store, target
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.merging.support import HEAD, repo_id
from tests.platform.hub.quiet import quiet

from .support import AGENT, APP, FORK, GITHUB, HOOK, IDS, LEAD, OUTSIDE, SECOND, SUITE, Estate

RUNS, STALE, FORKS, OTHERS, REQUESTS, RECENT = 300_000, 5_000, 5_000, 100_000, 100_000, 500
REASONS, REPOSITORIES, PULLS, LINKS, TAKEN, WAITING = 20_000, 2_000, 10_000, 50, 50_000, target.AHEAD - 1
LATE = 2_250
RUNS_OUTSIDE, REACHED, GAPS = 100_000, 2_000, 100_000
FORMER = 2_000
PULL = 7
"""The pull request a start names, on the branch `feature`."""
CALLS = 100
PLANNED = {
    "RUNS": 20_000,
    "STALE": 500,
    "FORKS": 500,
    "OTHERS": 5_000,
    "REQUESTS": 8_000,
    "RECENT": 50,
    "REASONS": 4_000,
    "REPOSITORIES": 500,
    "PULLS": 2_000,
    "LINKS": 10,
    "TAKEN": 8_000,
    "LATE": 1_100,
    "RUNS_OUTSIDE": 20_000,
    "REACHED": 1_000,
    "GAPS": 8_000,
    "CALLS": 2,
}
"""The volume and the calls of the test of every run; `WAITING` stays, it lies just under a bound of the hub."""
REPOSITORY = ("(repository_id = ", "(owner = ")
BRANCH = (*REPOSITORY, "(head_repository_id = ", "(head_branch = ")
KEYS: dict[str, tuple[str, tuple[str, ...]]] = {
    "RUNS": ("gh_workflow_run_open", (*REPOSITORY, "(as_of > ")),  # never the whole primary key
    "STARTED": ("gh_workflow_run_branch", (*BRANCH, "(created_at >= ", "(created_at < ")),
    "NEWEST_OF_BRANCH": ("gh_workflow_run_branch", (*BRANCH, "(created_at IS NOT NULL)")),
    "NEWEST": ("gh_workflow_run_newest", (*REPOSITORY, "(created_at IS NOT NULL)")),
    "REQUESTS": ("workflow_run_request_branch", ("(org_id = ", "(repo = ", "(branch = ", "(created_at > ")),
}
"""The index each of these statements enters and the condition on every leading column of it the statement filters on. A
condition missing there is only a filter: the statement then reads rows of other organizations, repositories, owners,
branches or times, or runs without a creation time, and drops them."""
RUN = (
    "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, workflow_file, status, conclusion,"
    " linked_numbers, created_at, head_branch, head_repository_id, fact_digest, as_of, written_at, source)"
)
VOLUME = f"""
INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, seq, opened_at, closed_at,
  closed_seq, head_sha)
SELECT gen_random_uuid(), 'workflow_run', (1000000 + n) * {checks.ATTEMPTS} + 1, %(agent)s, 'dfxswiss',
  CASE WHEN n %% 40 = 0 THEN 'tie' ELSE 'failed' END, n, %(now)s - interval '1 hour',
  CASE WHEN n %% 40 < 2 THEN NULL ELSE %(now)s END, CASE WHEN n %% 40 < 2 THEN NULL ELSE n + 1 END,
  lpad(to_hex(n), 40, '0')
  FROM generate_series(1, %(reasons)s) n;
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
SELECT gen_random_uuid(), %(org)s, 'dfxswiss/more-' || n, %(now)s, 'ok', 60 FROM generate_series(1, %(repositories)s) n;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)
SELECT gen_random_uuid(), r.org_id, r.id, b.name, %(now)s, '{LEAD}'
  FROM hub.core_repo r, unnest(ARRAY['develop', 'staging', 'main']) b (name) WHERE r.full_name LIKE 'dfxswiss/more-%%';
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), %(org)s, %(repo)s, 100 + n, 'Invented change', 'dev-one', false,
  CASE WHEN n %% 10 = 0 THEN 'open' ELSE 'merged' END, 'develop', 'branch-' || n, lpad(to_hex(n), 40, '0'), %(now)s,
  %(now)s, CASE WHEN n %% 10 = 0 THEN NULL ELSE %(now)s END, CASE WHEN n %% 10 = 0 THEN NULL ELSE %(now)s END,
  'waiting', true, false, false, %(now)s, 'reconcile' FROM generate_series(1, %(pulls)s) n;
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha, head_repository_id,
  base_ref, base_sha, label_ids, labels, created_at, merged_at, closed_at, auto_merge, declared_switches, text_digest,
  fact_digest, as_of, written_at, source)
SELECT 9000000 + n, 'dfxswiss', %(agent)s, 100 + n, CASE WHEN n %% 10 = 0 THEN 'open' ELSE 'closed' END, n %% 10 <> 0,
  false, 'branch-' || n, lpad(to_hex(n), 40, '0'), %(agent)s, 'develop', '{LEAD}', '{{}}', '{{}}', %(now)s,
  CASE WHEN n %% 10 = 0 THEN NULL ELSE %(now)s END, CASE WHEN n %% 10 = 0 THEN NULL ELSE %(now)s END, false, '{{}}',
  sha256('a'), sha256('b'), %(now)s, %(now)s, 'read' FROM generate_series(1, %(pulls)s) n;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT gen_random_uuid(), %(org)s, %(repo)s, CASE WHEN n > %(pulls)s THEN {PULL} ELSE 100 + n END, %(task)s, 'title',
  %(now)s - n * interval '1 second' FROM generate_series(1, %(pulls)s + %(links)s) n;
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at)
SELECT n, 'volume-' || n, gen_random_uuid(), CASE WHEN n %% 3 = 0 THEN 'pull_request' WHEN n %% 30 = 1 THEN 'push'
  ELSE 'check_run' END, 'completed', 'dfxswiss', CASE WHEN n %% 3 = 0 THEN '{APP}' ELSE '{AGENT}' END, '{{}}', b.body,
  octet_length(b.body), sha256('a'),
  CASE WHEN n > %(taken)s - %(late)s THEN %(now)s + interval '1 day' ELSE %(now)s - interval '1 hour' END
  FROM generate_series(1, %(taken)s + %(waiting)s) n,
  LATERAL (SELECT CASE WHEN n %% 30 = 1 THEN
  convert_to(json_build_object('ref', 'refs/heads/feature', 'after', '{HEAD}',
  'text', repeat(md5(n::text), 625))::text, 'UTF8')
  ELSE '\\x7b7d'::bytea END) b (body);
UPDATE hub.gh_position SET seq = %(taken)s, checks_since = 0, checks_through = %(taken)s WHERE name = 'projector';
{RUN} SELECT 1000000 + n, 'dfxswiss', %(agent)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/{SUITE}', 'completed',
  'failure', '{{}}', %(now)s - interval '1 hour' - n * interval '10 seconds',
  CASE WHEN n %% 20 = 0 THEN 'develop' ELSE 'feature-' || n %% 2000 END, %(agent)s, sha256('a'),
  %(now)s - interval '1 hour' - n * interval '10 seconds', %(now)s, 'read' FROM generate_series(1, %(runs)s) n;
{RUN} SELECT 2000000 + n, 'dfxswiss', %(agent)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/{SUITE}', 'queued',
  NULL, '{{}}', %(now)s - interval '80 hours' - n * interval '10 seconds', 'develop', %(agent)s, sha256('a'),
  %(now)s - interval '80 hours' - n * interval '10 seconds', %(now)s, 'read' FROM generate_series(1, %(stale)s) n;
{RUN} SELECT 4000000 + n, 'dfxswiss', %(agent)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/{SUITE}', 'queued',
  NULL, '{{}}', %(now)s - n * interval '1 second', 'develop', {FORK}, sha256('a'), %(now)s - n * interval '1 second',
  %(now)s, 'read' FROM generate_series(1, %(forks)s) n;
{RUN} SELECT 3000000 + n, 'dfxswiss', %(app)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/pr.yml', 'in_progress',
  NULL, '{{}}', %(now)s - n * interval '1 second', 'develop', %(app)s, sha256('a'), %(now)s - n * interval '1 second',
  %(now)s, 'read' FROM generate_series(1, %(others)s) n;
{RUN} SELECT 5000000 + n, 'dfxswiss', %(outside)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/release.yaml',
  'completed', 'failure', '{{}}', %(now)s - n * interval '10 seconds',
  CASE WHEN n %% 20 = 0 THEN 'develop' ELSE 'feature-' || n %% 2000 END, %(outside)s, sha256('a'),
  %(now)s - n * interval '10 seconds', %(now)s, 'read' FROM generate_series(1, %(runs_outside)s) n;
INSERT INTO hub.installation_reach (org_id, repos, read_at)
SELECT %(org)s, array_agg('dfxswiss/reached-' || lpad(n::text, 5, '0') ORDER BY n) || '{OUTSIDE}'::text, %(now)s
  FROM generate_series(1, %(reached)s) n;
INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,
  fact_digest, seq, as_of, written_at, source)
SELECT CASE WHEN n = 0 THEN %(outside)s ELSE 700000 + n END, 'dfxswiss', 70, 'dfxswiss',
  CASE WHEN n = 0 THEN '{OUTSIDE}' ELSE 'dfxswiss/reached-' || lpad(n::text, 5, '0') END, false, false, false,
  'develop', sha256('a'), 1, %(now)s, %(now)s, 'delivery' FROM generate_series(0, %(reached)s) n;
INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at, first_floor)
SELECT CASE WHEN n = 0 THEN '{HOOK}' ELSE 'app:former-' || n END, 'app', %(now)s, %(now)s,
  %(now)s + CASE WHEN n = 0 THEN interval '1 day' ELSE interval '-60 days' END, %(now)s - interval '90 days'
  FROM generate_series(0, {FORMER}) n;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  repository_id)
SELECT '{HOOK}', 'gap-' || n, CASE WHEN n %% 49 = 0 THEN NULL WHEN n %% 2 = 0 THEN 'workflow_run' ELSE 'check_run' END,
  500, 'failed',
  %(now)s - interval '1 day' - n * interval '1 minute', %(now)s,
  CASE WHEN n %% 5 = 0 THEN NULL WHEN n %% 5 < 3 THEN %(outside)s ELSE %(agent)s END
  FROM generate_series(1, %(gaps)s) n;
SET agent_hub.restoring = 'on';
INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy, actor_id,
  idempotency_key, state, reason, created_at, claimed_at, ended_at)
SELECT gen_random_uuid(), %(org)s, '{AGENT}', 'start', '{SUITE}', CASE WHEN n %% 4 = 0 THEN 'develop' ELSE 'main' END,
  '{LEAD}', true, %(user)s, 'volume-' || n, 'sent', NULL, %(now)s - interval '3 hours' - n * interval '1 minute',
  %(now)s - interval '3 hours', %(now)s - interval '3 hours' FROM generate_series(1, %(requests)s) n;
INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy, actor_id,
  idempotency_key, state, reason, created_at, ended_at)
SELECT gen_random_uuid(), %(org)s, '{AGENT}', 'start', '{SUITE}', 'develop', '{LEAD}', true, %(user)s, 'recent-' || n,
  'refused', 'runs_unknown', %(now)s - n * interval '5 seconds', %(now)s FROM generate_series(1, %(recent)s) n;
INSERT INTO hub.workflow_run_outside (id, org_id, repo, workflow, branch, head_sha, run_id, run_attempt, failed_only,
  actor_id, idempotency_key, state, created_at, claimed_at, ended_at)
SELECT gen_random_uuid(), %(org)s, '{OUTSIDE}', 'release.yaml', 'develop', '{LEAD}', 5000000 + n, 1, true, %(user)s,
  'beyond-' || n, 'sent', %(now)s - interval '3 hours' - n * interval '1 minute', %(now)s - interval '3 hours',
  %(now)s - interval '3 hours' FROM generate_series(1, %(requests)s) n;
RESET agent_hub.restoring
"""
"""The requests are written as a restore writes them, without a lock per key (the trigger `workflow_run_key`)."""
FREE = (
    "UPDATE hub.workflow_run_request SET state = 'refused', reason = 'expired', ended_at = now(), claimed_at = NULL"
    " WHERE state = 'queued'"
)
SEEDED = (
    "hub.workflow_run_outside",
    "hub.gh_workflow_run",
    "hub.workflow_run_request",
    "hub.gh_sync_reason",
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.gh_pull",
    "hub.core_pull_task",
    "hub.github_delivery_raw",
    "hub.gh_repo",
    "hub.gh_delivery_gap",
    "hub.gh_hook_health",
)


def seed(estate: Estate, owner: psycopg.Connection[Any], database: HubDatabase, now: datetime) -> None:
    """The volume of the module docstring, with its statistics, as a served table has them."""
    task, repo = estate.pull(PULL, name=AGENT), repo_id(estate.checkpoints, name=AGENT)
    owner.execute("UPDATE hub.core_pull SET read_at = %s", (now + timedelta(days=1),))  # the clock moves with each call
    values = {"agent": GITHUB[AGENT], "app": GITHUB[APP], "now": now, "org": estate.org, "user": estate.scene.admin.id}
    values |= {"task": task, "repo": repo}
    counts = {"runs": RUNS, "stale": STALE, "forks": FORKS, "others": OTHERS, "requests": REQUESTS, "recent": RECENT}
    counts |= {"reasons": REASONS, "repositories": REPOSITORIES, "pulls": PULLS, "links": LINKS}
    counts |= {"taken": TAKEN, "waiting": WAITING, "late": LATE}
    counts |= {"outside": IDS[OUTSIDE], "runs_outside": RUNS_OUTSIDE, "reached": REACHED, "gaps": GAPS}
    for statement in VOLUME.split(";\n"):
        owner.execute(statement, values | counts)
    quiet(database, *SEEDED)


def prepare(
    estate: Estate, owner: psycopg.Connection[Any], database: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> Bench:
    """Seed the volume, one shown request with its run, and put the timer around the app (module docstring). The volume
    gets its statistics before the first request reads it."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    monkeypatch.setattr(timing, "SLOW_SECONDS", BOUND_SECONDS)
    now, admin = estate.hub.clock(), estate.scene.admin
    seed(estate, owner, database, now)
    shown = estate.start(admin, branch="staging")[1]["id"]
    owner.execute(
        "UPDATE hub.workflow_run_request SET state = 'sent', claimed_at = %s, ended_at = %s WHERE id = %s",
        (now, now, shown),
    )
    made, active = estate.run(branch="staging", ago=timedelta(0)), estate.run(branch="main", status="in_progress")
    failed = estate.run()
    again = estate.rerun(admin, 5_000_040, repo=OUTSIDE)[1]["id"]
    owner.execute(
        "UPDATE hub.workflow_run_outside SET state = 'sent', claimed_at = %s, ended_at = %s WHERE id = %s",
        (now, now, again),
    )

    def started() -> None:
        assert ok(_post({"action": "start", "workflow": SUITE, "branch": "develop"}))["state"] == "queued"

    def on_a_pull() -> None:
        body = ok(_post({"action": "start", "workflow": "platform-static.yml", "branch": "feature"}))
        assert (body["state"], body["number"]) == ("queued", PULL)

    def refused() -> None:
        answer = _post({"action": "start", "workflow": SUITE, "branch": "main"})
        assert answer.json()["detail"] == {"reason": "run_active", "run_id": active}, answer.text

    def reran() -> None:
        assert ok(_post({"action": "rerun", "run_id": failed}))["run_id"] == failed

    def reran_outside() -> None:
        body = ok(_post({"action": "rerun", "repo": OUTSIDE, "run_id": 5_000_020}))
        assert (body["outside"], body["branch"]) == (True, "develop")

    def _post(body: dict[str, Any]) -> Any:
        estate.hub.clock.advance(1)  # no two signed requests carry the same time
        key = f"timing-{estate.hub.clock().timestamp():.0f}"
        sent = {"repo": AGENT, "idempotency_key": key, **body}
        return admin.browser.post(f"/v1/orgs/{estate.org}/workflow-run-requests", json=sent, extensions=NOT_CONTRACT)

    def request() -> None:
        estate.hub.clock.advance(1)
        assert ok(admin.browser.get(f"/v1/orgs/{estate.org}/workflow-run-requests/{shown}"))["run"]["id"] == made

    def listed(current: bool, **query: str) -> Any:
        def call() -> None:
            estate.hub.clock.advance(1)
            path = f"/v1/orgs/{estate.org}/workflow-runs"
            body = ok(admin.browser.get(path, params={"repo": AGENT, **query}, extensions=NOT_CONTRACT))
            assert (len(body["runs"]), body["cut"], body["current"]) == (store.SHOWN, True, current)

        return call

    def shown_outside() -> None:
        estate.hub.clock.advance(1)
        body = ok(admin.browser.get(f"/v1/orgs/{estate.org}/workflow-run-requests/{again}"))
        assert (body["outside"], body["state"], body["run"]) == (True, "sent", None)

    timer = Timer(estate.hub.app.middleware_stack)
    monkeypatch.setattr(estate.hub.app, "middleware_stack", timer)
    bench = Bench(estate.checkpoints, timer)
    path = "/v1/orgs/{org}/workflow-run"
    bench.routes = {
        f"POST {path}-requests (start)": started,
        f"POST {path}-requests (start, pull request)": on_a_pull,
        f"POST {path}-requests (run_active)": refused,
        f"POST {path}-requests (rerun)": reran,
        f"GET {path}-requests/{{request}}": request,
        # a failed delivery of a run of another branch may hide one of the whole list, none of develop's
        f"GET {path}s": listed(False),
        f"GET {path}s (branch)": listed(True, branch="develop"),
        f"POST {path}-requests (rerun, outside)": reran_outside,
        f"GET {path}-requests/{{request}} (outside)": shown_outside,
        f"GET {path}s (outside)": listed(True, repo=OUTSIDE),
        f"GET {path}s (outside, branch)": listed(True, repo=OUTSIDE, branch="develop"),
    }
    bench.resets = dict.fromkeys(bench.routes, lambda: owner.execute(FREE))
    return bench


def slowest(route: str, count: int = 5) -> list[tuple[str, int, float]]:
    """The statements of the requests of `route` with the longest single run: text, count and that run in ms."""
    found = [item for item in timing.TIMINGS.snapshot().statements if item.owner.endswith(route)]
    found.sort(key=lambda item: item.largest, reverse=True)
    return [(item.shape.text, item.count, round(item.largest * 1000, 1)) for item in found[:count]]


def reopened(owner: psycopg.Connection[Any], now: datetime, table: str) -> tuple[Any, Any]:
    """A request that waits and one whose claim is older than `jobs.STUCK`: the rows the job's statements change."""
    found = owner.execute(f"SELECT id FROM {table} WHERE state = 'sent' LIMIT 2").fetchall()
    queued, claimed = found[0][0], found[1][0]
    reopen = f"UPDATE {table} SET state = %s, claimed_at = %s, ended_at = NULL WHERE id = %s"
    owner.execute(reopen, ("queued", None, queued))
    owner.execute(reopen, ("claimed", now - 2 * jobs.STUCK, claimed))
    return queued, claimed


def statements(estate: Estate, owner: psycopg.Connection[Any], now: datetime) -> dict[str, tuple[str, Any]]:
    """The statements of the routes and the job on the seeded tables, with the parameters these give them."""
    of = {"github": GITHUB[AGENT], "owner": "dfxswiss", "branch": "develop"}
    asked = {"org": estate.org, "repo": AGENT, "branch": "develop", "without": slots.NOBODY, "file": SUITE}
    files = [slots.PATH + SUITE, slots.PATH + SECOND]
    run = {"run": 1_000_500, "attempt": 0}
    queued, claimed = reopened(owner, now, jobs.TABLES[False])
    waiting, taken = reopened(owner, now, jobs.TABLES[True])
    repo = repo_id(estate.checkpoints, name=AGENT)
    pull = {**of, "branch": "feature", "repo": repo, "name": AGENT, "limit": target.PULLS_MAX}
    mirrored = {**pull, "ahead": target.AHEAD, "now": now, "late": now - timedelta(seconds=ci.LAG_SECONDS)}
    kept = "SELECT read_at FROM hub.core_pull WHERE repo_id = %s AND number = %s"
    read = owner.execute(kept, (repo, PULL)).fetchone()
    assert read is not None
    pushes = {"since": read[0] - target.GRACE, "look": target.LOOK, "name": AGENT, "ref": "refs/heads/feature"}
    pushes["bytes"] = target.PUSH_BYTES
    beyond = {"org": estate.org, "repo": OUTSIDE, "owner": "dfxswiss", "github": IDS[OUTSIDE], "run": 5_000_040}
    # the webhook compared a moment ago, one compared long ago and one without a row
    listed = {"github": IDS[OUTSIDE], "compared": now, "hooks": [HOOK, "app:former-7", "app:never"]}
    settle = {"now": now, "before": now - jobs.STUCK, "limit": jobs.LIMIT, "rerun": "rerun"}
    page = {"after": jobs.FIRST[0], "last": jobs.FIRST[1], "open": now - store.OPEN_FOR, "limit": jobs.LIMIT}
    return {
        "POSITION": (ci.POSITION, None),
        "REPOSITORY": (target.REPOSITORY, (estate.org, AGENT)),
        "BRANCH": (target.BRANCH, (repo, "develop")),
        **{f"PULLS records={records}": (sql, mirrored) for records, sql in target.PULLS.items()},
        "PUSHES": (target.PUSHES, pushes),
        "NUMBERS": (target.NUMBERS, pull),
        "WORKGROUPS": (target.WORKGROUPS, (repo, PULL, target.WORKGROUPS_MAX)),
        "STARTED": (
            slots.STARTED,
            {**of, "since": now - timedelta(minutes=5), "until": now, "file": slots.PATH + SUITE},
        ),
        "MADE": (slots.MADE, {**of, "made": run["run"]}),
        "UNSETTLED": (slots.UNSETTLED, {**of, "since": now - slots.ENDED_AFTER}),
        "RERUN": (slots.RERUN, {**of, **run}),
        "REQUESTS": (
            slots.REQUESTS,
            {**asked, "since": now - slots.REQUESTS_SINCE, "heavy": True, "limit": slots.REQUESTS_MAX},
        ),
        "RUNS": (slots.RUNS, {**of, "since": now - slots.ENDED_AFTER, "files": files}),
        "KEPT": (store.KEPT, (AGENT, run["run"], "dfxswiss", GITHUB[AGENT])),
        "RUN_BRANCH": (target.RUN_BRANCH, (run["run"], "dfxswiss", GITHUB[AGENT], GITHUB[AGENT])),
        "NEWEST": (store.NEWEST, {**of, "limit": store.SHOWN + 1}),
        "NEWEST_OF_BRANCH": (store.NEWEST_OF_BRANCH, {**of, "limit": store.SHOWN + 1}),
        "REACHED": (outside.REACHED, beyond),
        "RUN outside": (outside.RUN, beyond),
        "WHOLE": (outside.WHOLE, {**listed, "since": now - timedelta(hours=1)}),
        "WHOLE, ever": (outside.WHOLE, {**listed, "since": outside.EVER}),
        "REPEATED": (store.REPEATED, {"org": estate.org, "user": estate.scene.admin.id, "key": "volume-77"}),
        "ONE": (store.ONE, {"id": queued, "org": estate.org}),
        "QUEUED": (jobs.QUEUED, {**page, "orgs": [], "repos": []}),
        "QUEUED past a waiting repository": (jobs.QUEUED, {**page, "orgs": [estate.org], "repos": [AGENT]}),
        "HELD": (jobs.HELD[False], (queued,)),
        "HELD outside": (jobs.HELD[True], (waiting,)),
        "CLAIM": (jobs.CLAIM, (now, LEAD, queued)),
        "CLAIM outside": (jobs.CLAIM_OUTSIDE, (now, 1, waiting)),
        "RELEASE": (jobs.RELEASE[False], (claimed,)),
        "RELEASE outside": (jobs.RELEASE[True], (taken,)),
        "END": (jobs.END, ("sent", None, 1_000_500, now, claimed, "claimed")),
        "END outside": (jobs.END_OUTSIDE, ("sent", None, now, taken, "claimed")),
        "SETTLE": (jobs.SETTLE[False], settle),
        "SETTLE outside": (jobs.SETTLE[True], settle),
    }


def _entered(plan: str) -> dict[str, str]:
    """The indexes `plan` scans, each with the conditions it enters them by. The line below every scan is its
    `Index Cond`: a walk of a whole index, which is no sequential scan either, fails."""
    lines = plan.splitlines()
    found = {}
    for number, line in enumerate(lines):
        scan = re.search(r"Index (?:Only )?Scan (?:Backward )?(?:using|on) (\w+)", line)
        if scan is not None:
            assert lines[number + 1 : number + 2] != [], plan
            assert lines[number + 1].strip().startswith("Index Cond: "), plan
            found[scan[1]] = lines[number + 1].strip()
    return found


def _measured(
    estate: Estate, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> dict[str, list[float]]:
    """The seconds of every call of each route and each statement, judged by their answers and their plans."""
    bench = prepare(estate, owner, migrated_db, monkeypatch)
    quiet(migrated_db, *SEEDED)
    took: dict[str, list[float]] = {}
    for name in bench.routes:
        durations = bench.measure(name, calls=CALLS)
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        took[name] = durations
    print("slowest statements of the starts", slowest("/workflow-run-requests"))
    with estate.hub.pool.connection() as connection:
        for name, (sql, params) in statements(estate, owner, estate.hub.clock()).items():
            plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + sql, params).fetchall())
            print(f"plan {name}\n{plan}")
            scanned = {f"hub.{table}" for table in re.findall(r"Seq Scan on (\w+)", plan)}
            assert not scanned & set(SEEDED), (name, plan)
            entered = _entered(plan)
            index, conditions = KEYS.get(name, ("", ()))
            assert [part for part in conditions if part not in entered.get(index, "")] == [], (name, plan)
            taken = []
            for _ in range(CALLS):
                with connection.transaction(force_rollback=True):
                    begun = time.perf_counter()
                    connection.execute(sql, params)
                    taken.append(time.perf_counter() - begun)
            print("ms max", name, round(max(taken) * 1000, 1))
            took[name] = taken
    return took


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_every_route_answers_and_no_statement_reads_a_seeded_table_whole(
    estate: Estate, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, few in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, few)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    _measured(estate, owner, migrated_db, monkeypatch)


@pytest.mark.timing
def test_every_route_and_statement_stays_below_the_maximum(
    estate: Estate, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    took = _measured(estate, owner, migrated_db, monkeypatch)
    slow = {name: [round(value * 1000, 1) for value in all_ if value >= BOUND_SECONDS] for name, all_ in took.items()}
    assert not any(slow.values()), {name: found for name, found in slow.items() if found}
