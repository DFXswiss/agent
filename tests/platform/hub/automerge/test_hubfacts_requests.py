"""The counted GitHub requests of one build of the facts (ADR-2032: the hub's own requests; `hubfacts.build_due` with
the real rule modules, a real PostgreSQL and a GitHub that answers a conditional request of an unchanged answer `304`).

One draft with a running check is built four times: first, twice again with nothing changed, and after the delivery that
ends the check. `BEFORE` counts the reads as they were - every list from GitHub, the files of the pull request and every
missing file read by each build -, `AFTER` with the checks of the hub's own rows (`agent_hub.automerge.heldchecks`), the
files of the comparison of two SHAs (`AppRead._pull_files`) and the missing files kept (`AppRead._file`). Both ways give
the same facts at every step. The rest holds the rules of each: which pull request and which rows may answer, and which
answer falls back to GitHub's list."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import heldchecks, hubfacts
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.rules import migrations
from agent_hub.automerge.store import PROTECTED_PATHS
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL, HUB_PR_ORCHESTRATION, Switches
from agent_hub.ghmirror import ci
from agent_hub.prflow import facts as assessments
from agent_hub.prflow import jobs, store
from agent_hub.prflow.routes import Chain
from agent_hub.pulls import derive
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer, carries_code
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_decision import ready
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.ghmirror import test_checks as mirror
from tests.platform.hub.ghmirror.support import Sent
from tests.platform.hub.prflow.test_live import Assessing
from tests.platform.hub.seeding import storing

REPO, HEAD, BASE = parity.REPO, parity.HEAD, parity.BASE
STORED = REPO.lower()
"""The repository's name as the hub stores it, which the builds put into their paths."""
NUMBER = support.NUMBER
OTHER = "e" * 40
FILES = f"/repos/{REPO}/pulls/{NUMBER}/files"
PULL = f"/repos/{REPO}/pulls/{NUMBER}"
COMPARE = f"/repos/{REPO}/compare/{BASE}...{HEAD}"
ROOT = f"/repos/{REPO}/contents"
WORKFLOW = ".github/workflows/ci.yml"
CONFIG = {
    **parity.CONFIG,
    "workflow_approval": {"enabled": True, "workflows": [WORKFLOW]},
    "lifecycle": {
        "enabled": True,
        "auto_ready": False,
        "ignored_workflows": [],
        "required_workflows": [WORKFLOW],
        "required_checks": {WORKFLOW: ["lint"]},
    },
}
FILE = {"filename": "src/app.py", "status": "modified", "sha": OTHER, "additions": 3, "deletions": 1, "changes": 4}
ON = Switches("dev", frozenset({GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL}))
OWNER = {
    "repository": {
        "id": mirror.REPO_ID,
        "name": "app",
        "full_name": REPO,
        "owner": {"login": REPO.partition("/")[0], "id": 70, "type": "Organization"},
        "updated_at": "2026-11-01T00:00:00Z",
    },
    "organization": {"login": REPO.partition("/")[0], "id": 70},
}


def draft(**changes: Any) -> dict[str, Any]:
    return parity.pull(number=NUMBER, draft=True, changed_files=1, additions=3, deletions=1, **changes)


@dataclass
class GitHub:
    """The world of the parity tests behind the reader's App client: an answer equal to the last one of its address
    costs nothing (`304`), unless it carries code, which no client asks for conditionally; every other answer, a
    missing one included, is `counted`."""

    world: parity.World
    counted: list[str] = field(default_factory=list)
    known: dict[tuple[str, str], str] = field(default_factory=dict)
    asked: int = 0
    """Every request, the free ones (`304`) included."""

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.asked += 1
        path = path.replace(f"/repos/{STORED}", f"/repos/{REPO}", 1)
        key = (path, str(sorted((params or {}).items())))
        try:
            try:
                data = self.world.answers[path] if path in self.world.answers else self.world.get(path, params)
                if isinstance(data, Exception):
                    raise data
            except parity.Missing:
                listed = {path, parity._query(path, params)} & self.world.lists.keys()
                if not listed and not path.endswith(("/comments", "/timeline", "/actions/runs", "/check-runs")):
                    raise
                data = self.world.items(path, params, None)
                key_of = {"check-runs": "check_runs", "runs": "workflow_runs"}.get(path.rpartition("/")[2])
                if key_of is not None:  # GitHub names the number of these, and a list without it may lack an entry
                    data = {key_of: data, "total_count": len(data)}
        except parity.Missing:
            self.counted.append(path)
            raise GitHubAppError("not_found", 404) from None
        except parity.Broken:
            self.counted.append(path)
            raise GitHubAppError("unavailable", 502) from None
        text = json.dumps(data, sort_keys=True)
        if carries_code(path) or self.known.get(key) != text:
            self.counted.append(path)
        self.known[key] = text
        return RestAnswer(data)

    def spent(self) -> list[str]:
        found, self.counted = self.counted, []
        return found


def world(*runs: dict[str, Any], flows: tuple[dict[str, Any], ...] = ()) -> parity.World:
    """GitHub with the draft whose head has these check runs and workflow runs (the objects of the deliveries)."""
    found = parity.world()
    found.answers = {
        **{path.replace(f"/pulls/{parity.NUMBER}", f"/pulls/{NUMBER}"): value for path, value in found.answers.items()},
        PULL: draft(),
        f"/repos/{REPO}/commits/{BASE}": {"sha": BASE},
        ROOT: [{"name": name} for name in ("README.md", "src")],
        COMPARE: {"status": "ahead", "files": [{**FILE, "patch": "@@ -1 +1 @@"}]},
    }
    found.lists = {
        path.replace(f"/pulls/{parity.NUMBER}/", f"/pulls/{NUMBER}/"): value for path, value in found.lists.items()
    }
    found.lists[FILES] = [{**FILE, "patch": "@@ -1 +1 @@"}]
    found.lists[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = [item["check_run"] for item in runs]
    found.lists[f"/repos/{REPO}/actions/runs?head_sha={HEAD}"] = [item["workflow_run"] for item in flows]
    found.lists[f"/repos/{REPO}/commits/{HEAD}/statuses"] = []
    found.answers[f"/repos/{REPO}/commits/{HEAD}/status"] = {"sha": HEAD, "statuses": [], "total_count": 0}
    found.files[(".github/pr-guard.json", "main")] = json.dumps(CONFIG)
    return found


class Desk:
    """The stored draft of the world, its mirror and the builds of a reader pass over the App client `GitHub`."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.desk = checkpoints.outbox.desk
        task, session, _identity = ready(checkpoints)
        self.repo = support.core(checkpoints, task, session, tag=TAG).id
        self.desk.execute(
            "UPDATE hub.core_repo SET full_name = %s, github_id = %s WHERE id = %s",
            STORED,
            mirror.REPO_ID,
            str(self.repo),
        )
        self.desk.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = %s", str(self.repo))
        self.context = SimpleNamespace(
            pool=self.desk.hub.pool, clock=self.desk.hub.clock, config=SimpleNamespace(features=ON)
        )

    def deliver(self, *payloads: tuple[str, dict[str, Any]]) -> None:
        """The mirror's rows of these deliveries, stored as a test's own data (`storing`, F-PR2306)."""
        with storing(self.desk.hub.pool) as connection:
            mirror.deliver(
                connection, [Sent(event, {**payload, **OWNER}) for event, payload in payloads], self.context.clock()
            )

    def stored(self, state: str, counts: dict[str, int]) -> None:
        """The reader stored the head's checks now, in a reconciliation without an error."""
        self.desk.execute(
            "UPDATE hub.core_pull SET ci = %s, ci_counts = %s, changed_at = changed_at + interval '1 second'"
            " WHERE repo_id = %s",
            state,
            Jsonb(counts),
            str(self.repo),
        )
        self.reconciled(self.context.clock())

    def reconciled(self, at: datetime) -> None:
        self.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s", at, str(self.repo))

    def build(self, github: GitHub) -> tuple[list[str], dict[str, Any]]:
        """One pass of builds: its counted requests and the facts it kept."""
        org = {self.repo: self.desk.org}
        assert asyncio.run(hubfacts.build_due(self.context, github, org)) == 1  # type: ignore[arg-type]
        [(facts, failure)] = self.desk.rows("SELECT facts, failure FROM hub.core_pull_facts")
        assert failure is None
        return github.spent(), dict(facts)

    def head(self, *, enabled: bool = True) -> heldchecks.Head | None:
        with self.desk.hub.pool.connection() as connection:
            return heldchecks.head_of(connection, self.repo, NUMBER, self.context.clock(), enabled=enabled)


@pytest.fixture
def stored(checkpoints: Checkpoints) -> Desk:
    return Desk(checkpoints)


RUNNING = mirror.run(1, "in_progress", 2)
DONE = mirror.run(1, "completed", 4, conclusion="success")
FLOWING = mirror.workflow_run(1, "in_progress", 2, suite=500)
FLOWED = mirror.workflow_run(1, "completed", 4, conclusion="success", suite=500)


class Older:
    """The builds as they were: every list from GitHub, and the files of the pull request and each missing file read by
    every build."""

    def __init__(self, stored: Desk) -> None:
        self.clock = stored.context.clock
        self.cache = KeptAnswers()

    def build(self, github: GitHub) -> tuple[list[str], dict[str, Any]]:
        read = hubfacts.AppRead(github, self.clock, settled=self.cache)  # type: ignore[arg-type]
        read._pair = lambda *_: None  # type: ignore[method-assign]
        read._file = lambda _path, _query, ask: ask()  # type: ignore[assignment, method-assign]
        built = asyncio.run(hubfacts.build(read, STORED, NUMBER, protected=PROTECTED_PATHS, now=self.clock()))
        return github.spent(), json.loads(json.dumps(built.facts))


BEFORE = (26, 6, 6, 10)
"""The counted requests of the first build, of two rebuilds with nothing changed and of the one after the delivery."""
AFTER = (22, 3, 0, 1)


def test_the_counted_requests_of_a_build(stored: Desk) -> None:
    old, older, new = GitHub(world()), Older(stored), GitHub(world())
    clock, before, after = stored.desk.hub.clock, [], []

    def step(run: dict[str, Any], flow: dict[str, Any]) -> list[str]:
        old.world, new.world = world(run, flows=(flow,)), world(run, flows=(flow,))
        (was, facts), (now, same) = older.build(old), stored.build(new)
        assert same == facts
        before.append(len(was))
        after.append(len(now))
        return now

    stored.deliver(("workflow_run", FLOWING), ("check_run", RUNNING))
    stored.stored("pending", {"pending": 1})
    assert not any(f"/commits/{HEAD}/" in path for path in step(RUNNING, FLOWING))
    for _ in range(2):
        clock.advance(hubfacts.REBUILD_UNMERGEABLE_S + 1)
        stored.reconciled(clock())
        rebuilt = step(RUNNING, FLOWING)
    assert rebuilt == []
    clock.advance(5)
    stored.deliver(("check_run", DONE), ("workflow_run", FLOWED))
    stored.stored("success", {"success": 1})
    # the workflow runs alone: without the ledger nothing shows a lost one
    assert step(DONE, FLOWED) == [f"/repos/{REPO}/actions/runs"]
    assert (tuple(before), tuple(after)) == (BEFORE, AFTER)


# the triage of a pull request no task leads

PLANNED = Switches("dev", frozenset({HUB_PR_ORCHESTRATION}))
"""The switch of the hub's planner, which decides on every pull request."""
FAILED = [{"title": None, "message": "Process completed with exit code 1."}]
CANCELLED = [{"message": "The run was canceled by @dev-one."}, {"message": "The operation was canceled."}]


def red_world(conclusion: str, notes: list[dict[str, Any]]) -> parity.World:
    """GitHub with the draft whose one light run ended red, with these annotations."""
    run = mirror.run(1, "completed", 4, conclusion=conclusion)
    flow = mirror.workflow_run(1, "completed", 4, conclusion=conclusion, suite=500, pulls=(NUMBER,))
    found = world(run, flows=(flow,))
    found.answers[f"/repos/{REPO}/check-runs/1/annotations"] = notes
    return found


def without_a_task(stored: Desk, commit: str) -> None:
    """No open task is linked to the pull request, and a finished measuring run wrote it at `commit`."""
    stored.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now()")
    stored.desk.execute(
        "UPDATE hub.core_pull SET created_at = now() - interval '1 day' WHERE repo_id = %s", str(stored.repo)
    )
    stored.desk.execute(
        "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, lists, night, state, commit_sha, number, created_at,"
        " ended_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, '2026-12-27', 'done', %s, %s, now(), now())",
        stored.desk.org, str(stored.repo), "d" * 40, ["e" * 40, "f" * 40], commit, NUMBER,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("conclusion", "notes", "rerun"), [("failure", FAILED, [[900, 1]]), ("cancelled", CANCELLED, [])]
)
@pytest.mark.parametrize("whose", ["measured", "unled"])
def test_the_planner_re_runs_a_red_run_of_a_pull_request_without_a_task_on_its_built_triage(
    stored: Desk, whose: str, conclusion: str, notes: list[dict[str, Any]], rerun: list[list[int]]
) -> None:
    """From GitHub's answers over the build to the planned intent, for the pull request of a measuring run and, once
    somebody moved its head, for one no task leads (ADR-1921). Red before: only the pull request of a task in the mode
    `coordinator` got a triage, so the planner never re-ran either; one a person cancelled stays as it is."""
    without_a_task(stored, HEAD if whose == "measured" else OTHER)
    stored.context.config = SimpleNamespace(features=PLANNED)
    _spent, kept = stored.build(GitHub(red_world(conclusion, notes)))
    assert kept["triage"] == {"stale": 0, "red": True, "checks": "failure", "rerun": rerun, "going": False}
    now = datetime.now(UTC)
    found = assessments.assessment_of(
        hubfacts.facts_of(hubfacts.Kept(stored.repo, NUMBER, HEAD, kept, True, ()), Conditions()), now, kept
    )
    assert (found.light, found.light_rerunnable) == ("failed", bool(rerun))
    known = {STORED: Chain.of(("develop", "staging", "main"))}
    with stored.desk.hub.pool.connection() as connection:
        pull = store.read_pull(connection, stored.repo, NUMBER)
        assert pull is not None
        assert (pull.measured, pull.unled) == (whose == "measured", True)
        assessor = Assessing(found)
        jobs.decide(connection, stored.repo, NUMBER, now=now, known=known, budget=10, assessor=assessor)
    planned = stored.desk.rows("SELECT kind FROM hub.core_pull_intent WHERE kind <> 'status'")
    assert planned == ([("ci_rerun",)] if rerun else [])


def test_no_triage_is_read_for_a_pull_request_nothing_decides_on(stored: Desk) -> None:
    """Without the planner only the coordinator reads the triage, and no task of this one is in its mode."""
    _spent, kept = stored.build(GitHub(red_world("failure", FAILED)))
    assert kept["red_checks"] is True
    assert "triage" not in kept


# a file a repository does not have


def files_of(github: GitHub, cache: KeptAnswers, path: str, ref: str) -> str | None:
    return asyncio.run(reader(github, cache).file(STORED, path, ref))


def test_a_missing_file_costs_no_second_404() -> None:
    github, cache = GitHub(world()), KeptAnswers()
    for _ in range(5):
        assert files_of(github, cache, "REVIEW.md", BASE) is None
        assert files_of(github, cache, "deep/er/file.json", "develop") is None
    commit = f"/repos/{REPO}/commits/{BASE}"
    # each directory that does not exist costs its own first `404`, then the listing above it answers for it
    parents = [f"{ROOT}/deep/er", f"{ROOT}/deep", ROOT]
    assert github.spent() == [f"{ROOT}/REVIEW.md", commit, f"{ROOT}/deep/er/file.json", *parents]
    # the branch gets the file: the listing names it, and it is read
    github.world.answers[ROOT] = [{"name": "deep"}]
    github.world.answers[f"{ROOT}/deep"] = [{"name": "er"}]
    github.world.answers[f"{ROOT}/deep/er"] = [{"name": "file.json"}]
    github.world.files[("deep/er/file.json", "develop")] = "{}"
    assert files_of(github, cache, "deep/er/file.json", "develop") == "{}"


@pytest.mark.parametrize("listing", [{"name": "x"}, [{"name": 1}], [{"name": "x"}] * hubfacts.LISTING_MAX])
def test_a_listing_that_may_not_name_every_file_asks_for_it(listing: Any) -> None:
    github, cache = GitHub(world()), KeptAnswers()
    github.world.answers[ROOT] = listing
    assert files_of(github, cache, "CONTRIBUTING.md", "develop") is None
    github.spent()
    assert files_of(github, cache, "CONTRIBUTING.md", "develop") is None
    assert github.spent() == [ROOT, f"{ROOT}/CONTRIBUTING.md"]


def test_a_404_of_a_commit_github_does_not_give_is_never_kept() -> None:
    github, cache = GitHub(world()), KeptAnswers()
    for _ in range(2):
        assert files_of(github, cache, "REVIEW.md", OTHER) is None
    assert github.spent().count(f"{ROOT}/REVIEW.md") == 2
    assert not cache


# ------------------------------------------------------------------------------------- which rows may answer


def test_a_current_draft_s_checks_are_answered_from_the_hub_s_rows(stored: Desk) -> None:
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE))
    stored.stored("success", {"success": 1})
    found = stored.head()
    assert found is not None
    assert (found.repo, found.number, found.sha, found.checks.state) == (STORED, NUMBER, HEAD, "success")
    # the reader's counts leave the workflow runs out, so nothing here shows a lost one
    assert found.answer(FLOWS_AT, OF_HEAD) is None
    assert stored.head(enabled=False) is None


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_pull SET draft = false WHERE repo_id = %s",
        "UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s",
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect' WHERE repo_id = %s",
        "UPDATE hub.core_pull SET ci = 'pending' WHERE repo_id = %s",
        "UPDATE hub.core_pull SET ci_counts = '{\"success\": 2}' WHERE repo_id = %s",
        "UPDATE hub.core_pull SET head_sha = repeat('e', 40) WHERE repo_id = %s",
        "UPDATE hub.core_repo SET read_error = 'forbidden' WHERE id = %s",
        "UPDATE hub.core_repo SET reader = 'throttled', reader_reset_at = now(),"
        " reconcile_seconds = NULL WHERE id = %s",
        "UPDATE hub.core_repo SET reconciled_at = NULL WHERE id = %s",
        "UPDATE hub.core_repo SET github_id = NULL WHERE id = %s",
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at) SELECT gen_random_uuid(), r.org_id, gen_random_uuid(),"
        " r.full_name, p.number, 'develop', p.head_sha, 'hub', 'auto_merge', 'key-00001', 'queued', now(), now()"
        " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id WHERE r.id = %s",
    ],
    ids=[
        "ready",
        "closed",
        "reviewed",
        "state-differs",
        "counts-differ",
        "other-head",
        "read-error",
        "throttled",
        "never-reconciled",
        "no-github-id",
        "merge-requested",
    ],
)
def test_any_other_pull_request_or_row_is_read_from_github(stored: Desk, change: str) -> None:
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE))
    stored.stored("success", {"success": 1})
    assert stored.head() is not None
    stored.desk.execute(change, str(stored.repo))
    assert stored.head() is None


@pytest.mark.parametrize("context", sorted(derive.HUB_STATUSES))
@pytest.mark.parametrize("state", ["pending", "success", "failure"])
def test_the_hub_s_own_statuses_keep_the_rows_answering(stored: Desk, state: str, context: str) -> None:
    """ADR-2915, ADR-1661: the pull reader leaves the hub's own statuses out of its rollup, and so does the mirror's."""
    entry = ("status", mirror.status(71, state, 5, context=context))
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE), entry)
    stored.stored("success", {"success": 1})
    found = stored.head()
    assert found is not None
    assert (found.checks.state, found.checks.counts) == ("success", {"success": 1})
    assert [status.context for status in found.checks.statuses] == [context]


def test_a_check_that_runs_again_is_not_answered_with_its_old_green_result(stored: Desk) -> None:
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE))
    stored.stored("success", {"success": 1})
    assert stored.head() is not None
    # the workflow runs again; its check runs come later, and the reader follows the same deliveries
    stored.deliver(("workflow_run", mirror.workflow_run(2, "in_progress", 6, suite=500)))
    assert stored.head() is None


def test_a_lost_delivery_of_a_check_sends_the_build_to_github(stored: Desk) -> None:
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE))
    stored.stored("success", {"success": 1})
    stored.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at)"
        " VALUES ('app:1', 'lost', 'check_run', 0, 'failed', %s, now())",
        stored.context.clock(),
    )
    assert stored.head() is None


def test_an_old_reconciliation_confirms_nothing(stored: Desk) -> None:
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE))
    stored.stored("success", {"success": 1})
    stored.desk.hub.clock.advance(heldchecks.RECONCILED_S)
    assert stored.head() is not None
    stored.desk.hub.clock.advance(1)
    assert stored.head() is None


RUN = ci.Run(1, 777, "invented-ci", "lint", 500, "completed", "success")
STATUS = ci.Status(70, "agent/hub", "success", "hub[bot]")
FLOW = ci.WorkflowRun(900, 2, WORKFLOW, 500, "completed", "success", (NUMBER,), datetime(2026, 12, 15, 10, tzinfo=UTC))
RUNS_AT, STATUS_AT, STATUSES_AT = (f"/repos/{STORED}/commits/{HEAD}/{n}" for n in ("check-runs", "status", "statuses"))
FLOWS_AT = f"/repos/{STORED}/actions/runs"
ALL: heldchecks.Query = (("filter", "all"),)
OF_HEAD: heldchecks.Query = (("head_sha", HEAD),)
PAGE: heldchecks.Query = (("per_page", "100"),)


def held(*, flows: bool = True, **lists: Any) -> heldchecks.Head:
    checks = {"runs": (RUN,), "statuses": (STATUS,), "workflow_runs": (FLOW,), **lists}
    return heldchecks.Head(STORED, NUMBER, HEAD, ci.HeadChecks("success", **checks), flows=flows)


def test_the_rows_answer_in_github_s_form() -> None:
    head = held(statuses=(STATUS, STATUS._replace(id=69, state="pending")))
    [run] = head.answer(RUNS_AT, ())
    assert (run["id"], run["name"], run["app"], run["check_suite"]) == (
        1,
        "lint",
        {"id": 777, "slug": "invented-ci"},
        {"id": 500},
    )
    assert head.answer(RUNS_AT, (("check_name", "lint"), *ALL)) == [run]
    assert head.answer(RUNS_AT, (("check_name", "other"), *ALL)) == []
    newest = {"id": 70, "context": "agent/hub", "state": "success"}
    assert head.answer(STATUS_AT, PAGE) == {"sha": HEAD, "statuses": [newest], "total_count": 1}
    assert [item["state"] for item in head.answer(STATUSES_AT, ())] == ["success", "pending"]
    [flow] = head.answer(FLOWS_AT, OF_HEAD)
    assert (flow["path"], flow["run_attempt"], flow["created_at"]) == (WORKFLOW, 2, "2026-12-15T10:00:00Z")
    assert flow["pull_requests"] == [{"number": NUMBER}]


@pytest.mark.parametrize(
    ("head", "path", "query"),
    [
        (held(), "/repos/other/app/actions/runs", OF_HEAD),
        (held(), FLOWS_AT, (("head_sha", OTHER),)),
        (held(flows=False), FLOWS_AT, OF_HEAD),
        (held(flows=False, workflow_runs=()), FLOWS_AT, OF_HEAD),
        (held(workflow_runs=(FLOW._replace(created_at=None),)), FLOWS_AT, OF_HEAD),
        (held(workflow_runs=(FLOW._replace(workflow_file=None),)), FLOWS_AT, OF_HEAD),
        (held(), RUNS_AT.replace(HEAD, OTHER), ()),
        (held(), f"/repos/{STORED}/commits/{HEAD}", ()),
        (held(), RUNS_AT, (("check_name", "lint"),)),
        (held(), RUNS_AT, (("app_id", "1"), *ALL)),
        (held(runs=(RUN._replace(id=2), RUN)), RUNS_AT, ()),
        (held(), STATUS_AT, ()),
        (held(statuses=tuple(STATUS._replace(context=str(n)) for n in range(101))), STATUS_AT, PAGE),
        (held(), STATUSES_AT, PAGE),
        (held(statuses=(STATUS._replace(creator_login=None),)), STATUSES_AT, ()),
    ],
)
def test_what_the_rows_do_not_answer_exactly_is_read_from_github(
    head: heldchecks.Head, path: str, query: heldchecks.Query
) -> None:
    assert head.answer(path, query) is None


def test_two_runs_of_one_name_are_all_named_where_all_are_asked() -> None:
    assert [run["id"] for run in held(runs=(RUN._replace(id=2), RUN)).answer(RUNS_AT, ALL)] == [2, 1]


# ------------------------------------------------------------------------------------- one read over a stand-in


def reader(github: GitHub, cache: KeptAnswers | None = None) -> hubfacts.AppRead:
    return hubfacts.AppRead(github, lambda: parity.NOW, settled=cache)  # type: ignore[arg-type]


def ask(read: hubfacts.AppRead, *paths: str, key: str | None = None) -> list[Any]:
    async def run() -> list[Any]:
        await read.get(f"/repos/{STORED}/pulls/{NUMBER}")
        return [await read.items(path, key=key, max_pages=30) for path in paths]

    return asyncio.run(run())


@pytest.mark.parametrize(
    ("answer", "from_rows"),
    [(draft(), True), (draft() | {"draft": False}, False), (draft() | {"head": {"sha": OTHER}}, False)],
    ids=["draft", "ready", "moved"],
)
def test_the_rows_answer_only_while_github_names_the_same_draft(answer: dict[str, Any], from_rows: bool) -> None:
    github = GitHub(world(DONE))
    github.world.answers[PULL] = answer
    read = reader(github)
    token = hubfacts.HELD.set(held())
    try:
        ask(read, RUNS_AT, key="check_runs")
    finally:
        hubfacts.HELD.reset(token)
    assert (read.held, len(github.spent())) == ((1, 1) if from_rows else (0, 2))
    assert not any(key[1] == RUNS_AT for key in read.memo) or not from_rows  # never in the memo other builds share


LISTED = f"/repos/{STORED}/pulls/{NUMBER}/files"
FACTS = {**FILE, migrations.REQUIREMENTS_ONLY: False}


def test_the_files_of_a_pull_request_are_read_once_per_base_and_head_without_their_code() -> None:
    github, cache = GitHub(world()), KeptAnswers()
    for _ in range(3):
        assert ask(reader(github, cache), LISTED) == [[FACTS]]
    assert github.spent() == [PULL, COMPARE]
    assert "@@" not in str(list(cache.values()))
    # another head is another pair: a push never meets the list of the head before it
    github.world.answers[PULL] = draft() | {"head": {"sha": OTHER, "ref": "x", "repo": {"full_name": REPO}}}
    github.world.answers[COMPARE.replace(HEAD, OTHER)] = {"files": [{**FILE, "filename": "src/new.py"}]}
    assert ask(reader(github, cache), LISTED)[0][0]["filename"] == "src/new.py"


def test_what_a_patch_says_of_a_migration_is_kept_without_the_patch() -> None:
    patch = "@@ -1 +1 @@\n--- requires: 20260101000000_a\n+-- requires: 20260101000001_b"
    github, cache = GitHub(world()), KeptAnswers()
    github.world.answers[COMPARE] = {"files": [{**FILE, "patch": patch}]}
    asyncio.run(reader(github, cache).get(COMPARE.replace(REPO, STORED)))  # read by another rule before
    for _ in range(2):
        [files] = ask(reader(github, cache), LISTED)
        assert migrations.changes_of(files) == migrations.changes_of([{**FILE, "patch": patch}])
        assert files[0][migrations.REQUIREMENTS_ONLY] is True
    assert github.spent().count(COMPARE) == 1  # what its patches said was read before they were left out


@pytest.mark.parametrize(
    ("compared", "again"),
    [
        ({"files": [{**FILE, "additions": 9}]}, 0),
        ({"files": []}, 0),
        ({"files": "cut"}, 0),
        (None, 0),
        (parity.Broken(), 1),
    ],
    ids=["other-lines", "other-count", "no-list", "not-found", "unavailable"],
)
def test_a_comparison_that_does_not_fit_leaves_github_s_own_list(compared: Any, again: int) -> None:
    github, cache = GitHub(world()), KeptAnswers()
    if compared is None:
        del github.world.answers[COMPARE]
    else:
        github.world.answers[COMPARE] = compared
    assert ask(reader(github, cache), LISTED)[0][0]["patch"]
    github.spent()
    assert ask(reader(github, cache), LISTED)[0][0]["patch"]
    assert github.spent() == [*[COMPARE] * again, FILES]  # a pair that did not fit is asked once


@pytest.mark.parametrize(
    "change",
    [
        {"head": {"sha": HEAD, "ref": "x", "repo": {"full_name": "dev-one/app"}}},
        {"head": {"sha": HEAD, "ref": "x", "repo": None}},
        {"changed_files": hubfacts.COMPARE_FILES},
        {"changed_files": hubfacts.COMPARE_FILES + 1},
        {"changed_files": None},
        {"base": {"ref": "develop", "repo": {"full_name": REPO}}},
    ],
    ids=["fork", "fork-gone", "full-page", "many", "unknown-count", "no-base"],
)
def test_no_comparison_is_asked_for_a_fork_or_a_long_list(change: dict[str, Any]) -> None:
    github = GitHub(world())
    github.world.answers[PULL] = draft() | change
    ask(reader(github, KeptAnswers()), LISTED)
    assert COMPARE not in github.spent()


def test_a_hold_of_the_budget_ends_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    github = GitHub(world())
    read = reader(github, KeptAnswers())

    async def held_back(*_: Any) -> Any:
        raise GitHubAppError("throttled")

    monkeypatch.setattr(read, "_compared", held_back)
    with pytest.raises(GitHubAppError, match="throttled"):
        ask(read, LISTED)
    assert FILES not in github.spent()
