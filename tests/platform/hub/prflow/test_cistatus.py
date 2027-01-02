"""U-HUB-prflow ci_status (ADR-2915, ADR-3794; `agent_hub.prflow.cistatus`): the state of the light checks as one check
run on the head of each open pull request whose light checks the hub starts.

Against a real PostgreSQL with a fake writer: what the entry says before a run, while it goes and after it ended, also
red, cancelled or without a result; a new head, a carried review and a head that moves during the run; a run started by
hand and a run the pull request started; who gets an entry; what is posted once, tried again or left for the next pass;
what of it GitHub gets as a check run, and how a head from before ADR-3794 keeps its commit status.
The writer (`StatusWriter`) against a fake provider."""

from __future__ import annotations

import ast
import dataclasses
import itertools
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light, machine
from agent_hub.coordinator import store as coordinator
from agent_hub.coordinator.writes import RATE_LIMITED, SENT
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app import display, provider
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.prflow import checkrun, cistatus, live, plan, ready_writer, routes
from agent_hub.prflow.cistatus import Entry, StatusWriter
from agent_hub.pulls import derive
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_dispatch import Provider
from tests.platform.hub.prflow.test_facts import record_reviews
from tests.platform.hub.prflow.test_live import HEAD, NEXT, ORG, REPO, Pool, _seed

ORIGIN = "https://hub.invented.example"
PAGE_URL = f"{ORIGIN}/github/{REPO}/pull/7"
CHAIN = {REPO: routes.Chain.of(["develop", "main"])}
MIRROR_ID = 70
FLOW = ".github/workflows/ci.yml"
OTHER_FLOW = ".github/workflows/static.yml"
Connection = psycopg.Connection[Any]
UNLED = "the start is due"
"""A pull request no task leads: the entry names the start, never the missing task (#3317)."""


CONCLUDED = {conclusion: state for state, conclusion in cistatus.CONCLUSIONS.items()}


def _entry(body: Mapping[str, Any]) -> Entry:
    """The entry a check run says, read back from what GitHub gets."""
    assert body["name"] == cistatus.CONTEXT
    assert body["output"]["title"] == body["output"]["summary"]
    run = re.fullmatch(r"https://github\.com/[^/]+/[^/]+/actions/runs/(\d+)", body["details_url"])
    ident = None if run is None else int(run[1])
    assert (body["status"] == "in_progress") is (body["output"]["title"].partition("; ")[0] == cistatus.RUNS)
    assert ("conclusion" in body) is (body["status"] == "completed")
    state = CONCLUDED[body["conclusion"]] if body["status"] == "completed" else "pending"
    return Entry(state, body["output"]["title"], body["details_url"], ident)


class Posting:
    """The job's writer: keeps every post and answers `outcomes` in turn, then `done`. `changed` holds the ID each check
    run was written to, None for a new one; `statuses` counts the posts of a commit status."""

    def __init__(self, *outcomes: str, ready: bool = True, known: bool = True, permitted: bool = True) -> None:
        self.posts: list[tuple[str, Entry]] = []
        self.changed: list[int | None] = []
        self.statuses = 0
        self.outcomes = list(outcomes)
        self.ready, self.scope_known, self.permitted = ready, known, permitted
        self.org = str(ORG).lower()

    def available(self) -> bool:
        return self.ready

    def known(self) -> bool:
        return self.scope_known

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def permits(self, org: str, repo: str) -> bool:
        return self.permitted and org == self.org

    def post(self, org: str, repo: str, sha: str, entry: Entry) -> str:
        assert (org, repo) == (str(ORG).lower(), REPO)
        assert not entry.runs  # a commit status never says that something runs (ADR-3794)
        self.posts.append((sha, entry))
        self.statuses += 1
        return self.outcomes.pop(0) if self.outcomes else "done"

    def send(self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]) -> tuple[str, int | None]:
        assert (org, repo) == (str(ORG).lower(), REPO)
        assert display.refusal("POST", body, frozenset({"agent/approval"})) is None
        self.posts.append((body["head_sha"], _entry(body)))
        self.changed.append(ident)
        outcome = self.outcomes.pop(0) if self.outcomes else "done"
        return outcome, ident if ident is not None or outcome != "done" else next(IDENTS)


IDENTS = itertools.count(5001)
"""GitHub's IDs of the check runs the fake creates."""


def _run_url(run: int) -> str:
    return f"https://github.com/{REPO}/actions/runs/{run}"


def _facts(owner: Connection, repo: UUID, *, head: str = HEAD, flows: tuple[str, ...] = (FLOW,), **facts: Any) -> None:
    """The kept facts of the pull request 7, with the trusted light workflows, all required."""
    lifecycle = facts.pop("lifecycle", {"required_workflows": list(flows), "light_workflows": list(flows)})
    kept = {"fork": False, "merge_policy": {"config": {"lifecycle": lifecycle}}, **facts}
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now(), now())"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (repo, ORG, head, json.dumps({"heavy_rows_v2": "success", **kept})),
    )


def _mirrored(owner: Connection) -> None:
    login = REPO.split("/", maxsplit=1)[0]
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, 70, %s, %s, false, false, false, 'develop', %s,"
        " 1, now(), now(), 'delivery')",
        (MIRROR_ID, login, login, REPO, b"\x00" * 32),
    )


def _run(
    owner: Connection,
    run: int,
    status: str,
    at: datetime,
    *,
    conclusion: str | None = None,
    head: str = HEAD,
    flow: str = FLOW,
    event: str | None = "workflow_dispatch",
    attempt: int = 1,
    branch: str | None = "feature",
    title: str | None = None,
) -> None:
    """The run as the mirror keeps its newest delivery; with a `title` that delivery is stored as well."""
    seq = 1
    if title is not None:
        seq = run * 10 + attempt
        body = json.dumps({"action": status, "workflow_run": {"id": run, "display_title": title}}).encode()
        owner.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest,"
            " received_at) VALUES (%s, %s, %s, 'workflow_run', '{}', %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (seq, f"invented-{seq}", uuid7(), body, len(body), b"\x00" * 32, at),
        )
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of, written_at, source,"
        " head_branch) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, '{}', %s, %s, %s, %s, %s, now(), now(), 'delivery',"
        " %s)"
        " ON CONFLICT (id, attempt, owner) DO UPDATE SET status = EXCLUDED.status, conclusion = EXCLUDED.conclusion",
        (
            *(run, MIRROR_ID, head, attempt, flow, status, conclusion, at, event, REPO.split("/")[0], b"\x00" * 32),
            *(seq, branch),
        ),
    )


def _started(
    owner: Connection,
    repo: UUID,
    at: datetime,
    *outcomes: str,
    head: str = HEAD,
    kind: str = "ci_dispatch",
    number: int = 7,
) -> None:
    """A start of the light checks the hub recorded, with its outcomes."""
    key = UUID(str(uuid7())).hex * 2
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'live', '{\"records\": \"true\"}', %s)",
        (uuid7(), ORG, repo, number, head, kind, key, at),
    )
    for outcome in outcomes:
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid7(), ORG, key, outcome, at),
        )


def _reviewed(owner: Connection, repo: UUID, result: str = "no_defect", *, head: str = HEAD) -> None:
    owner.execute(
        "UPDATE hub.core_pull SET review1_result = %s, review1_on_head = true, review1_head_sha = %s"
        " WHERE repo_id = %s",
        (result, head, repo),
    )
    record_reviews(owner, repo, head=head, results=(result,))


def _push(owner: Connection, repo: UUID, head: str) -> None:
    """A new head of the pull request, whose review columns the reader then derives for it."""
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, review1_on_head = false WHERE repo_id = %s", (head, repo))


def _second(owner: Connection) -> None:
    """The pull request 8 at `NEXT`, else as the pull request 7."""
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, 8, title, author, draft, state, base, 'other', %s, created_at, now(), class, counted, merge_ready,"
        " release, now(), written_by FROM hub.core_pull",
        (uuid7(), NEXT),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, 8, org_id, %s, base_ref, facts, true, now(), now() FROM hub.core_pull_facts",
        (NEXT,),
    )


def _pass(
    pool: Pool,
    now: datetime,
    writer: Posting,
    known: Mapping[str, routes.Chain] | None = None,
    pace: live.Pace | None = None,
) -> dict[str, int]:
    return cistatus.run_pass(pool, now, writer, origin=ORIGIN, known=CHAIN if known is None else known, pace=pace)


def _shown(pool: Pool, now: datetime) -> tuple[str, str, str]:
    """What one pass posts: exactly one entry on `HEAD`."""
    writer = Posting()
    assert _pass(pool, now, writer) == {"done": 1}
    [(sha, entry)] = writer.posts
    assert sha == HEAD
    return entry.state, entry.description, entry.url


@pytest.fixture(autouse=True)
def _none_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """No head waits since another test."""
    monkeypatch.setattr(cistatus, "_DUE", {})


@pytest.fixture
def repo(owner: Connection) -> UUID:
    """An open draft on `develop` whose one light workflow the trusted file names, and its repository in the mirror; no
    task leads it, and it was opened long ago."""
    found = _seed(owner)
    owner.execute("UPDATE hub.core_pull SET created_at = '2026-11-01T00:00:00Z'")
    _facts(owner, found)
    _mirrored(owner)
    return found


def test_the_entry_waits_runs_and_ends_with_its_run_and_each_state_is_posted_once(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting()
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {}  # nothing changed, nothing is asked of GitHub
    _reviewed(owner, repo)
    _pass(hub_pool, now, writer)
    _started(owner, repo, now, "claimed", "done")
    _pass(hub_pool, now, writer)
    _run(owner, 901, "queued", now)
    _pass(hub_pool, now, writer)
    assert _pass(hub_pool, now, writer) == {}
    _run(owner, 901, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {}
    _run(owner, 901, "completed", now, conclusion="success")
    _pass(hub_pool, now, writer)
    assert _pass(hub_pool, now, writer) == {}
    assert writer.posts == [
        (HEAD, Entry("pending", UNLED, PAGE_URL)),  # the same words after Review 1
        (HEAD, Entry("pending", "started, waits for the run", PAGE_URL)),
        (HEAD, Entry("pending", cistatus.QUEUED, _run_url(901), 901)),
        (HEAD, Entry("pending", "runs", _run_url(901), 901)),
        (HEAD, Entry("success", "passed", _run_url(901), 901)),
    ]


def test_a_run_that_ends_red_is_a_failure_and_a_new_attempt_of_it_runs_again(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _run(owner, 901, "in_progress", clock())
    assert _shown(hub_pool, clock()) == ("pending", "runs", _run_url(901))
    _run(owner, 901, "completed", clock(), conclusion="failure")
    assert _shown(hub_pool, clock()) == ("failure", "failed: ci.yml", _run_url(901))
    _run(owner, 901, "in_progress", clock(), attempt=2)
    assert _shown(hub_pool, clock()) == ("pending", "runs", _run_url(901))


@pytest.mark.parametrize(
    "end",
    [
        ("timed_out", "failure", "failed: ci.yml"),
        ("startup_failure", "failure", "failed: ci.yml"),
        ("cancelled", "error", "ended without a result (cancelled): ci.yml"),
        ("skipped", "error", "ended without a result (skipped): ci.yml"),
        ("neutral", "error", "ended without a result (neutral): ci.yml"),
        ("stale", "error", "ended without a result (stale): ci.yml"),
        ("action_required", "error", "ended without a result (action_required): ci.yml"),
        (None, "error", "ended without a result (unknown): ci.yml"),
    ],
)
def test_no_end_but_success_is_green(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, end: tuple[str | None, str, str]
) -> None:
    conclusion, state, said = end
    _run(owner, 901, "completed", clock(), conclusion=conclusion)
    assert _shown(hub_pool, clock()) == (state, said, _run_url(901))


def test_a_merge_blocker_of_review_1_is_the_author_s_work_and_only_corrects_an_entry_that_is_there(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    task = _task(owner, repo)
    _reviewed(owner, repo, "defects")
    _coordinated(owner, task, _kept_state(clock, step=machine.FIXING, wait_reason=machine.FIX_RUNNING))
    assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute(
        "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description, target_url,"
        " posted_at) VALUES (%s, %s, %s, 7, '{ci.yml}', 'pending', 'Review 1 runs since 10:41 UTC', %s, now())",
        (repo, HEAD, ORG, PAGE_URL),
    )
    assert _shown(hub_pool, clock()) == ("pending", "not started: Review 1 found a merge blocker", PAGE_URL)


def _task(owner: Connection, repo: UUID, *, role: str | None = "created", state: str = "idle") -> UUID:
    """A task with a link to the pull request 7: of an operation with `role`, or by the title (None)."""
    task, now = UUID(str(uuid7())), datetime.now(UTC)
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (task, ORG, uuid7(), uuid7(), state, now, now, now, now if state == "closed" else None),
    )
    source, operation = ("title", None) if role is None else ("operation", uuid7())
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s)",
        (uuid7(), ORG, repo, task, operation, role, source, now),
    )
    return task


def _coordinated(owner: Connection, task: UUID, kept: dict[str, Any] | None, *, state: str = "on") -> None:
    """The mode `coordinator` of the task with its driver state."""
    owner.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, reason, driver_state)"
        " VALUES (%s, 'coordinator', 1, %s, %s, 'web', now(), %s, %s) ON CONFLICT (task_id, mode) DO UPDATE"
        " SET state = EXCLUDED.state, reason = EXCLUDED.reason, driver_state = EXCLUDED.driver_state",
        (
            task,
            state,
            uuid7(),
            None if state == "on" else "session",
            None if kept is None else json.dumps({"heavy_rows_v2": "success", **kept}),
        ),
    )


def _kept_state(clock: FixedClock, *, head: str = HEAD, number: int = 7, **change: Any) -> dict[str, Any]:
    """The coordinator's state of the pull request, in the form it stores itself."""
    return machine.State(repo=REPO, number=number, head=head, since=clock(), **change).json(clock())


def _waits_for_person(owner: Connection) -> None:
    """The hub keeps that every pull request waits for a person (`agent_hub.personwaits`)."""
    owner.execute(
        "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) SELECT id, org_id, 'dev-two', now()"
        " FROM hub.core_pull"
    )


def test_a_head_its_own_task_works_on_gets_no_entry_until_it_waits_for_something_else(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The owner's decision of 2026-12-27; GitHub deletes no status, so an entry that is there is only corrected."""
    now, task = clock(), _task(owner, repo)
    assert _pass(hub_pool, now, Posting()) == {}  # not in the mode yet: the hub takes it with its next pass
    works = _kept_state(clock, step=machine.OBSERVE, wait_reason=machine.WORK_RUNNING)
    _coordinated(owner, task, works)
    owner.execute("UPDATE hub.core_pull SET labels = '{waits-for:dev-two}'")  # a label says nothing
    _waits_for_person(owner)
    assert _pass(hub_pool, now, Posting()) == {}
    assert owner.execute("SELECT count(*) FROM hub.core_head_light").fetchone() == (0,)
    _coordinated(owner, task, {**works, "wait_reason": machine.MERGE_UNKNOWN})
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    owner.execute("UPDATE hub.pull_person_wait SET ended_at = now(), ended_by = gen_random_uuid()")
    assert _shown(hub_pool, now)[1] == "not started: no clean Review 1 yet"
    _coordinated(owner, task, works)
    assert _pass(hub_pool, now, Posting()) == {}
    _coordinated(owner, task, works, state="off")
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    _push(owner, repo, NEXT)
    _coordinated(owner, task, works)
    assert _pass(hub_pool, now, Posting()) == {}  # the next head starts without any


def test_only_an_open_task_with_a_link_of_its_own_leads_and_a_new_pull_request_has_time_for_it(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    _task(owner, repo, state="closed")
    _task(owner, repo, role="read")
    owner.execute("UPDATE hub.core_pull SET created_at = %s", (now,))
    assert _pass(hub_pool, now + cistatus.SETTLE - timedelta(seconds=1), Posting()) == {}
    assert _shown(hub_pool, now + cistatus.SETTLE)[1] == UNLED


def test_a_conflict_is_the_author_s_work_also_after_review_1(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    task = _task(owner, repo)
    _reviewed(owner, repo)
    _coordinated(owner, task, _kept_state(clock, step=machine.CONFLICT, wait_reason=machine.FIX_RUNNING))
    owner.execute(
        "UPDATE hub.core_pull SET mergeable = 'conflict', mergeable_current = true, mergeable_head_sha = head_sha"
    )
    assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute("UPDATE hub.core_pull SET mergeable = 'clean'")
    assert _shown(hub_pool, clock())[1] == "the start is due"
    owner.execute("UPDATE hub.core_pull SET mergeable = 'conflict'")
    assert _shown(hub_pool, clock())[1] == "not started: conflict with the base branch"


def test_the_task_in_the_mode_leads_before_a_newer_one_without_it(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Also with the state kept beside the task's newest pull request, and by the title alone."""
    first = _task(owner, repo, role=None)
    kept = _kept_state(clock, step=machine.OBSERVE, wait_reason=machine.REVIEW_RUNNING)
    newest = _kept_state(clock, number=9, step=machine.OBSERVE, wait_reason=machine.TURN_OPEN)
    _coordinated(owner, first, {**newest, "others": {f"{REPO}#7": kept}})
    _coordinated(owner, _task(owner, repo), None, state="off")
    assert _shown(hub_pool, clock())[1] == "Review 1 runs"


def test_a_task_that_handed_the_pull_request_back_works_on_it_itself_and_hides_no_task_that_drives_it(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    drives, handed = _task(owner, repo), _task(owner, repo)
    owner.execute("UPDATE hub.core_pull SET responsible_task = %s", (handed,))
    # the state it kept of the pull request before it handed it back says nothing any more
    before = _kept_state(clock, step=machine.ASKED, wait_reason=machine.PERSON_ASKED)
    back = {f"{coordinator.HANDED}1:invented": _kept_state(clock, step=machine.HANDED_BACK)}
    _coordinated(owner, handed, {**before, "others": back})
    assert _pass(hub_pool, clock(), Posting()) == {}
    _coordinated(owner, drives, _kept_state(clock, step=machine.OBSERVE, wait_reason=machine.REVIEW_RUNNING))
    assert _shown(hub_pool, clock())[1] == "Review 1 runs"


@pytest.mark.parametrize("step", [machine.QUICK, machine.FIXING, machine.CONFLICT, machine.OBSERVE])
def test_a_wait_for_a_person_shows_once_no_session_of_the_task_works(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, step: str
) -> None:
    """The coordinator keeps the step of the last job, and names the wait for a person also during a turn."""
    task = _task(owner, repo, state="working")
    _waits_for_person(owner)
    _coordinated(owner, task, _kept_state(clock, step=step, wait_reason=machine.PERSON_WAIT))
    assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute("UPDATE hub.task SET state = 'idle'")
    assert _shown(hub_pool, clock())[1] == cistatus.ON_PLATFORM
    owner.execute("UPDATE hub.task SET state = 'working'")
    assert _pass(hub_pool, clock(), Posting()) == {}  # the entry that is there stays true and costs no request


def test_an_entry_never_turns_into_a_wait_for_a_person_while_the_task_works(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Review 2 of #3297: the entry of a merge blocker the session is fixing keeps saying so beside the wait."""
    task = _task(owner, repo, state="working")
    _reviewed(owner, repo, "defects")
    _coordinated(owner, task, _kept_state(clock, step=machine.FIXING, wait_reason=machine.PERSON_WAIT))
    owner.execute(
        "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description, target_url,"
        " posted_at) VALUES (%s, %s, %s, 7, '{ci.yml}', 'pending', %s, %s, now())",
        (repo, HEAD, ORG, "not started: Review 1 found a merge blocker", PAGE_URL),
    )
    _waits_for_person(owner)
    assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute("UPDATE hub.task SET state = 'idle'")
    assert _shown(hub_pool, clock())[1] == cistatus.ON_PLATFORM


@pytest.mark.parametrize("mode", ["never", "off", "handed back"])
def test_a_kept_wait_shows_only_after_the_work_also_without_the_coordinator(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, mode: str
) -> None:
    task = _task(owner, repo, state="working")
    if mode == "off":
        _coordinated(owner, task, None, state="off")
    elif mode == "handed back":
        back = {f"{coordinator.HANDED}1:invented": _kept_state(clock, step=machine.HANDED_BACK)}
        _coordinated(owner, task, {**_kept_state(clock, number=9, step=machine.OBSERVE), "others": back})
    _waits_for_person(owner)
    assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute("UPDATE hub.task SET state = 'idle'")
    assert _shown(hub_pool, clock())[1] == cistatus.ON_PLATFORM
    owner.execute("UPDATE hub.task SET state = 'working'")
    assert _pass(hub_pool, clock(), Posting()) == {}  # the entry that is there stays


def test_a_running_review_1_is_named_with_the_time_its_job_reached_the_session_and_posted_once(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    task, at = _task(owner, repo), datetime(2026, 12, 27, 10, 41, 58, tzinfo=UTC)
    order = machine.Order(id=UUID(str(uuid7())), kind=machine.REVIEW_1, head=HEAD, at=at, run=1)
    _coordinated(owner, task, _kept_state(clock, step=machine.REVIEW_1, order=order))
    assert _shown(hub_pool, clock())[1] == "Review 1 ordered at 10:41 UTC"
    ran = dataclasses.replace(order, delivered_at=at + timedelta(minutes=2))
    for wait in (machine.TURN_OPEN, None):
        _coordinated(owner, task, _kept_state(clock, step=machine.REVIEW_1, order=ran, wait_reason=wait))
        writer = Posting()
        _pass(hub_pool, clock() + timedelta(minutes=30), writer)
        said = [entry.description for _, entry in writer.posts]
        assert said == (["Review 1 runs since 10:43 UTC"] if wait else [])  # the turn that ends changes nothing
    _push(owner, repo, NEXT)
    assert _pass(hub_pool, clock(), Posting()) == {}  # that state is of the head before


@pytest.mark.parametrize(
    ("step", "wait", "said"),
    [
        *(
            (machine.OBSERVE, wait, None)
            for wait in (
                "turn_open",
                "work_running",
                "quick_running",
                "fix_running",
                "auto_fix",
                "other_job",
                "change_unread",
                "carry_pending",
                "no_change_yet",
                "merge_unknown",
                "silent",
                None,
            )
        ),
        *((step, None, None) for step in ("quick_checks", "fixing", "conflict")),
        (machine.ASKED, machine.TURN_OPEN, None),
        (machine.ASKED, None, cistatus.ON_PLATFORM),
        (machine.OBSERVE, machine.PERSON_ASKED, cistatus.ON_PLATFORM),
        (machine.OBSERVE, machine.SESSION_ASKED, cistatus.ON_PLATFORM),
        (machine.OBSERVE, machine.PERSON_WAIT, cistatus.ON_PLATFORM),
        (machine.OBSERVE, machine.REVIEW_RUNNING, "Review 1 runs"),
        *(
            (step, wait, said)
            for step in (machine.OBSERVE, machine.REVIEW_1)
            for wait, said in (
                ("review_waits_device", "Review 1 waits for a free device"),
                ("review_refused", "Review 1 was refused by a limit and comes again"),
            )
        ),
    ],
)
def test_each_wait_of_the_coordinator_has_its_words_or_no_entry(
    clock: FixedClock, step: str, wait: str | None, said: str | None
) -> None:
    lead = cistatus.Lead(clock(), mode="on", head=HEAD, step=step, wait=wait)
    found = cistatus.waiting(_head(lead=lead), clock(), PAGE_URL)
    assert (None if found is None else found.description) == said


@pytest.mark.parametrize("wait", [machine.REVIEW_WAITS_DEVICE, machine.REVIEW_REFUSED])
def test_a_review_1_that_does_not_run_is_never_said_to_run(clock: FixedClock, wait: str) -> None:
    """Red on the old state: its job had reached the session, so the entry said "Review 1 runs since"."""
    lead = cistatus.Lead(
        clock(), mode="on", head=HEAD, step=machine.REVIEW_1, wait=wait, job=machine.REVIEW_1, delivered_at=clock()
    )
    found = cistatus.waiting(_head(lead=lead), clock(), PAGE_URL)
    assert found is not None
    assert (found.state, found.description) == ("pending", cistatus.REVIEW_WAITS[wait])
    # the same wait of Review 2 says nothing of Review 1, which is clean
    second = dataclasses.replace(lead, step=machine.REVIEW_2, job=machine.REVIEW_2)
    assert cistatus.waiting(_head(lead=second, review1="clean", conflict=True), clock(), PAGE_URL) is None


def test_a_head_whose_leader_or_order_is_not_known_gets_no_entry(clock: FixedClock) -> None:
    untimed = cistatus.Lead(clock(), mode="on", head=HEAD, step=machine.REVIEW_1, job=machine.REVIEW_1)
    for lead in (None, untimed):
        assert cistatus.waiting(_head(lead=lead), clock(), PAGE_URL) is None


def test_one_pass_reads_no_more_than_its_pages(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cistatus, "PAGE", 1)
    monkeypatch.setattr(cistatus, "PAGES", 1)
    _second(owner)
    assert _shown(hub_pool, clock())[2] == PAGE_URL
    monkeypatch.setattr(cistatus, "PAGES", 2)
    writer = Posting()
    _pass(hub_pool, clock(), writer)
    assert [sha for sha, _ in writer.posts] == [NEXT]


def test_the_true_reason_of_a_reviewed_head_without_a_run(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    _reviewed(owner, repo)
    _facts(owner, repo, draft_hold="held", draft_held_at="2999-01-01T00:00:00Z")
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    _facts(owner, repo)
    _started(owner, repo, now, "claimed", "refused:http_422")
    assert _shown(hub_pool, now)[1] == "not started: the start was refused (http_422)"
    _started(owner, repo, now + timedelta(seconds=1), "claimed", "failed", kind="ci_recover")
    assert _shown(hub_pool, now)[1] == "the start is not confirmed, GitHub shows no run (failed)"
    _started(owner, repo, now + timedelta(seconds=2), "claimed", "stale")
    assert _shown(hub_pool, now)[1] == "the start is due"
    _started(owner, repo, now + timedelta(seconds=3), "claimed", "done")
    assert _shown(hub_pool, now)[1] == "started, waits for the run"
    late = now + cistatus.NO_RUN + timedelta(seconds=4)
    assert _shown(hub_pool, late)[1] == "started by the hub, but GitHub shows no run"


def test_a_head_no_task_leads_shows_the_start_it_gets_without_a_review(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """ADR-1921, amendment of 2026-12-27, point 7 (`prflow.unled`)."""
    now = clock()
    assert _shown(hub_pool, now)[1] == "the start is due"
    _facts(owner, repo, draft_hold="held", draft_held_at="2999-01-01T00:00:00Z")
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    _facts(owner, repo)
    _started(owner, repo, now, "claimed", "refused:http_422")
    assert _shown(hub_pool, now)[1] == "not started: the start was refused (http_422)"
    _started(owner, repo, now + timedelta(seconds=1), "claimed", "done")
    assert _shown(hub_pool, now)[1] == "started, waits for the run"
    owner.execute(
        "UPDATE hub.core_pull SET mergeable = 'conflict', mergeable_current = true, mergeable_head_sha = head_sha"
    )
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM  # no start comes before the conflict is resolved
    owner.execute("UPDATE hub.core_pull SET mergeable = 'clean'")
    _reviewed(owner, repo, "defects")
    assert _pass(hub_pool, now, Posting()) == {}  # nor past a merge blocker: the words stay


def test_a_new_head_starts_again_and_takes_over_no_result(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _reviewed(owner, repo)
    _run(owner, 901, "completed", clock(), conclusion="success")
    assert _shown(hub_pool, clock())[0] == "success"
    _push(owner, repo, NEXT)
    writer = Posting()
    _pass(hub_pool, clock(), writer)
    assert writer.posts == [(NEXT, Entry("pending", UNLED, PAGE_URL))]


def test_a_carried_review_is_named_and_the_head_still_needs_its_own_run(clock: FixedClock) -> None:
    head = _head(review1="clean", carried=True)
    start = cistatus.Start(clock(), clock(), ("claimed", "done"))
    said = [cistatus.waiting(found, clock(), PAGE_URL) for found in (head, dataclasses.replace(head, start=start))]
    assert said == [
        Entry("pending", "Review 1 carried over from the reviewed head; the start is due", PAGE_URL),
        Entry("pending", "Review 1 carried over from the reviewed head; started, waits for the run", PAGE_URL),
    ]


def test_a_carried_review_is_read_from_the_review_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    """The baseline carry (ADR-1525) keeps Review 1 for a head the reader has no review of."""
    row = [ORG, uuid7(), 7, REPO, None, HEAD, "develop", "feature", [], False, False, None, None, None, False, 70, "x"]
    row += [None, None, None, None, None, None, None, 0, None, None, False, False, None, None, None]
    row += ["no_defect", True, None, None, None, None, None, False]
    monkeypatch.setattr(light, "LIGHT", {REPO: ("ci.yml",)})
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert (found.review1, found.carried) == ("clean", True)
    row[10] = True
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert (found.review1, found.carried) == ("clean", False)
    at = datetime(2026, 12, 28, tzinfo=UTC)
    row[17:20], row[26:28] = [at, at, ["claimed", "refused:limited_github_403"]], [True, True]
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert found.start is not None
    assert (found.start.last, found.start.repeats) == (True, False)
    row[26] = False  # of an earlier open cycle: the reopened pull request waits for a start of its own
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert found.start is None


@pytest.mark.parametrize(
    ("reviews", "rows_only", "review1", "carried"),
    [
        ([None, False, None, False, None, None, None], False, "missing", False),
        ([None, False, None, False, None, None, None], None, "missing", False),
        ([None, False, None, False, None, None, None], True, "clean", False),  # owed none: no review is carried
        (["defects", True, None, False, None, None, None], True, "defects", False),  # given all the same: it holds
        (["no_defect", True, None, None, None, None, None], True, "clean", True),  # a review that is there, as before
    ],
    ids=["another head", "unread", "rows alone", "rows alone with a blocker", "rows alone, reviewed"],
)
def test_a_head_of_result_rows_alone_reads_as_reviewed_unless_its_review_1_names_a_blocker(
    monkeypatch: pytest.MonkeyPatch, reviews: list[Any], review1: str, *, rows_only: bool | None, carried: bool
) -> None:
    """`_eligible`: the last column of the row (`result_rows.KEPT`) stands for the Review 1 nobody gives, so the head is
    due for the start of its light checks; only exactly true does, and a Review 1 with a merge blocker stays.

    Red on the old state: the review columns alone decided, so such a head read as `missing`."""
    row = [ORG, uuid7(), 7, REPO, None, HEAD, "develop", "feature", [], False, False, None, None, None, False, 70, "x"]
    row += [None, None, None, None, None, None, None, 0, None, None, False, False, None, None, None]
    row += [*reviews, rows_only]
    monkeypatch.setattr(light, "LIGHT", {REPO: ("ci.yml",)})
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert (found.review1, found.carried, found.due) == (review1, carried, review1 == "clean")


def test_the_entry_of_a_head_of_result_rows_alone_names_its_start_and_no_review(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The statement of the heads reads the kept fact with the facts it joins anyway: a head whose whole change is
    result rows of test runs names the start of its light checks, by the facts of exactly its head against its base
    whose build did not fail; every other head waits as before.

    Red on the old state: the entry stayed on the wait for a review that nobody gives."""
    now, task = clock(), _task(owner, repo)
    works = _kept_state(clock, step=machine.OBSERVE, wait_reason=machine.WORK_RUNNING)
    _coordinated(owner, task, works, state="off")
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    _facts(owner, repo, rows_only=True)
    assert _shown(hub_pool, now)[1] == "the start is due"
    _facts(owner, repo, head=NEXT, rows_only=True)  # the facts of another head say nothing of this one
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    _facts(owner, repo, rows_only=True)
    assert _shown(hub_pool, now)[1] == "the start is due"
    owner.execute("UPDATE hub.core_pull_facts SET failure = 'moved'")  # a failed build keeps the facts from before
    assert _shown(hub_pool, now)[1] == cistatus.ON_PLATFORM
    owner.execute("UPDATE hub.core_pull_facts SET failure = NULL, base_ref = 'staging'")  # built for another base
    assert _pass(hub_pool, now, Posting()) == {}
    owner.execute("UPDATE hub.core_pull_facts SET base_ref = 'develop'")
    assert _shown(hub_pool, now)[1] == "the start is due"


OWN_ROW: dict[str, Any] = {"check_details": {"ignores": [["hub/pull request flow", "ignore_own_task"]]}}
"""The kept facts of #3760 and #3762 on 2026-12-28: the pull request ignores a row for its own task."""


def test_the_entry_names_a_refused_row_and_its_reason_in_every_state(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: "the start is due" and later "passed", while nothing said why the head is not merged. The state stays
    the one of the light checks, and the words go once the row is accepted."""
    now, named = clock(), "; ignore_own_task: hub/pull request flow"
    _reviewed(owner, repo)
    _facts(owner, repo, **OWN_ROW)
    assert _shown(hub_pool, now) == ("pending", f"the start is due{named}", PAGE_URL)
    assert _pass(hub_pool, now, Posting()) == {}  # posted once
    _started(owner, repo, now, "claimed", "done")
    assert _shown(hub_pool, now)[:2] == ("pending", f"started, waits for the run{named}")
    _run(owner, 901, "completed", now, conclusion="success")
    assert _shown(hub_pool, now) == ("success", f"passed{named}", _run_url(901))
    _facts(owner, repo)
    assert _shown(hub_pool, now)[:2] == ("success", "passed")


def test_a_refused_row_is_named_at_once_where_the_head_would_have_no_entry(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Before Review 1 while the task works, and where the page lists the runs by itself; facts of an earlier head and
    an entry that did not read name nothing."""
    task = _task(owner, repo)
    _coordinated(owner, task, _kept_state(clock, step=machine.QUICK, wait_reason=machine.QUICK_RUNNING))
    _facts(owner, repo, head=NEXT, **OWN_ROW)
    assert _pass(hub_pool, clock(), Posting()) == {}
    _facts(owner, repo, check_details={"ignores": [["a.csv", "ignore_unread"]]})
    assert _pass(hub_pool, clock(), Posting()) == {}
    _facts(owner, repo, **OWN_ROW)
    said = "not started: no clean Review 1 yet; ignore_own_task: hub/pull request flow"
    assert _shown(hub_pool, clock()) == ("pending", said, PAGE_URL)
    owner.execute("DELETE FROM hub.core_head_light")
    _run(owner, 901, "completed", clock(), conclusion="success", event="pull_request")
    assert _shown(hub_pool, clock())[:2] == ("success", "passed; ignore_own_task: hub/pull request flow")


def test_a_long_row_is_cut_and_the_reason_and_the_number_of_the_others_stay() -> None:
    rows = [("r" * 300, "ignore_task_closed"), ("b", "ignore_unnamed"), ("c", "ignore_too_far")]
    said = cistatus._with_refused(Entry("failure", "f" * 140, PAGE_URL), rows).description
    assert len(said) == cistatus.DESCRIPTION_MAX
    assert "; ignore_task_closed: r" in said
    assert said.endswith("r… (+2 more)")


def test_a_head_that_moves_during_the_run_leaves_the_run_to_its_own_entry(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    _push(owner, repo, NEXT)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "completed", now, conclusion="cancelled")
    _pass(hub_pool, now, writer)
    assert writer.posts == [
        (HEAD, Entry("pending", "runs", _run_url(901), 901)),
        (NEXT, Entry("pending", UNLED, PAGE_URL)),
        (HEAD, Entry("error", "ended without a result (cancelled): ci.yml", _run_url(901), 901)),
    ]
    assert _pass(hub_pool, now, writer) == {}


def test_a_start_of_the_head_before_that_ran_on_the_next_one_says_nothing_about_it(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The dispatch names the branch: sent for `HEAD`, it runs on `NEXT`, where its first step refuses the head."""
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    _run(owner, 901, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    _pass(hub_pool, now, writer)
    waits = Entry("pending", "waits for the run of ci.yml", _run_url(901), 901)
    assert writer.posts == [(NEXT, waits)]
    # one start makes one run: a second red one in those two minutes proves that one of them is the head's
    _run(owner, 902, "completed", now + timedelta(seconds=9), conclusion="failure", head=NEXT)
    _pass(hub_pool, now, writer)
    assert writer.posts[-1] == (NEXT, Entry("failure", "failed: ci.yml", _run_url(902), 902))
    # and one by hand later counts by itself
    later = now + cistatus.MOVED + timedelta(seconds=1)
    _run(owner, 903, "completed", later, conclusion="failure", head=NEXT)
    _pass(hub_pool, later, writer)
    assert writer.posts[-1] == (NEXT, Entry("failure", "failed: ci.yml", _run_url(903), 903))


@pytest.mark.parametrize("named", [HEAD, NEXT])
def test_a_title_that_names_the_commit_decides_alone_whose_run_it_is(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, named: str
) -> None:
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    at, title = now + timedelta(seconds=3), f'platform-pr-check "light" for {named}'
    _run(owner, 901, "completed", at, conclusion="failure", head=NEXT, title=title)
    _pass(hub_pool, now, writer)
    failed, waits = Entry("failure", "failed: ci.yml", _run_url(901), 901), Entry("pending", UNLED, PAGE_URL)
    assert writer.posts == [(NEXT, failed if named == NEXT else waits)]


def _dispatched(run: int, conclusion: str | None, at: datetime | None, **change: Any) -> cistatus.Run:
    """A run of a start or by hand that ended, or still goes without a `conclusion`."""
    status = "in_progress" if conclusion is None else "completed"
    return cistatus.Run(run, "ci.yml", status, conclusion, at, "workflow_dispatch", "feature", **change)


def test_whose_run_it_is(clock: FixedClock) -> None:
    """The rule in the order of the module docstring."""
    now, stray = clock(), frozenset({"a"})
    red = _dispatched(901, "failure", now, strays=stray)
    assert cistatus.own(red, HEAD) is None
    assert cistatus.own(dataclasses.replace(red, strays=frozenset()), HEAD) is True
    assert cistatus.own(dataclasses.replace(red, names=HEAD), HEAD) is True
    assert cistatus.own(dataclasses.replace(red, names=NEXT), HEAD) is False
    # no dispatch made it, or an attempt of it succeeded
    assert cistatus.own(dataclasses.replace(red, event="push", names=NEXT), HEAD) is True
    assert cistatus.own(dataclasses.replace(red, succeeded=True, names=NEXT), HEAD) is True
    # without its time nothing tells which starts may have made it
    assert cistatus.own(_dispatched(901, "failure", None), HEAD) is None
    assert cistatus.of_runs(_head(), [_dispatched(901, "failure", None)]) == Entry(
        "pending", "waits for the run of ci.yml", _run_url(901), 901
    )


def test_a_run_whose_starts_ran_nothing_is_not_in_doubt_and_a_title_with_one_commit_is_read(clock: FixedClock) -> None:
    """`_traced` with the answers of its two statements."""
    now = clock()
    runs = [dataclasses.replace(_dispatched(number, "failure", now), names=None) for number in range(901, 907)]
    titles = {901: HEAD, 902: f"{HEAD} {NEXT}", 903: HEAD[1:], 904: HEAD + "a", 905: "light", 906: "light"}
    outcomes = {902: ["claimed", "done"], 903: ["claimed", "stale"], 904: ["claimed", "refused:limited_github_403"]}
    outcomes[905] = ["claimed"]
    asked: list[Any] = []

    def execute(statement: str, params: Mapping[str, Any]) -> Any:
        asked.append((statement, params["ids"]))
        if statement == cistatus._TITLES:
            told = [(run, f'"display_title":"for {title}","x":"{NEXT}"'.encode()) for run, title in titles.items()]
            return SimpleNamespace(fetchall=lambda: told)
        return SimpleNamespace(fetchall=lambda: [(run, f"start {run}", now, ends) for run, ends in outcomes.items()])

    found = cistatus._traced(SimpleNamespace(execute=execute), [(_head(), run, run.id) for run in runs])
    assert asked == [(cistatus._TITLES, list(range(901, 907))), (cistatus._STRAYS, list(range(902, 907)))]
    assert [run.names for _, run in found] == [HEAD, None, None, None, None, None]
    assert [cistatus.own(run, HEAD) for _, run in found] == [True, None, True, True, None, True]


def test_a_run_in_doubt_is_claimed_only_where_every_possible_answer_says_the_same(clock: FixedClock) -> None:
    now, one, two = clock(), frozenset({"a"}), frozenset({"a", "b"})

    def shown(*runs: cistatus.Run) -> tuple[str, int | None]:
        entry = cistatus.of_runs(_head(), runs)
        assert entry is not None
        return entry.state, entry.run_id

    def at(run: int, conclusion: str | None, strays: frozenset[str] = frozenset()) -> cistatus.Run:
        return _dispatched(run, conclusion, now + timedelta(seconds=run - 900), strays=strays)

    assert shown(at(901, "failure", one)) == ("pending", 901)
    assert shown(at(901, "failure", one), at(902, "timed_out", one)) == ("failure", 902)
    assert shown(at(901, "failure", two), at(902, "failure", one)) == ("pending", 902)
    assert shown(at(901, "failure", one), at(902, None, one)) == ("pending", 902)
    assert shown(at(901, None, one), at(902, "failure", one), at(903, "failure", one)) == ("failure", 903)
    # beside a run that is surely the head's
    assert shown(at(901, "success"), at(902, "failure", one), at(903, "failure", one)) == ("failure", 903)
    assert shown(at(901, "failure"), at(902, "failure", one)) == ("failure", 901)
    assert shown(at(901, "success"), at(902, "failure", one)) == ("pending", 902)
    assert shown(at(901, "failure", one), at(902, "success")) == ("success", 902)


@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_a_later_run_that_is_not_green_never_hides_behind_an_earlier_green_one(
    clock: FixedClock, conclusion: str
) -> None:
    """Also one in doubt: the entry then claims neither."""
    now = clock()
    green = _dispatched(901, "success", now + timedelta(seconds=5))
    later = _dispatched(902, conclusion, now + timedelta(seconds=60))
    found = cistatus.of_runs(_head(), [later, green])
    assert found is not None
    assert (found.state, found.run_id) == ("failure" if conclusion == "failure" else "error", 902)
    doubted = dataclasses.replace(later, strays=frozenset({"a"}))
    waits = Entry("pending", "waits for the run of ci.yml", _run_url(902), 902)
    assert cistatus.of_runs(_head(), [doubted, green]) == waits
    ended = Entry("error", "ended without a result: ci.yml", _run_url(902), 902)
    assert cistatus.of_runs(_head(left=True), [doubted, green]) == ended


def test_a_run_by_hand_that_is_run_again_and_fails_shows_its_failure(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The second attempt keeps the number and the time of the green first one, right after a start of another head."""
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    at = now + timedelta(seconds=30)
    _run(owner, 901, "completed", at, conclusion="success", head=NEXT)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "completed", at, conclusion="failure", head=NEXT, attempt=2)
    _pass(hub_pool, now, writer)
    assert writer.posts == [
        (NEXT, Entry("success", "passed", _run_url(901), 901)),
        (NEXT, Entry("failure", "failed: ci.yml", _run_url(901), 901)),
    ]


@pytest.mark.parametrize(
    ("outcome", "unclear"),
    [
        ("failed", True),
        ("refused:timeout", True),
        ("refused:github_502", True),
        ("refused:github_422", False),
        ("refused:unsent_timeout", False),
        ("refused:limited_github_403", False),
    ],
)
def test_only_a_start_github_surely_did_not_take_is_called_refused(
    clock: FixedClock, outcome: str, unclear: bool
) -> None:
    now = clock()
    head = _head(review1="clean", start=cistatus.Start(now, now, ("claimed", outcome)))
    found = cistatus.waiting(head, now, PAGE_URL)
    assert found is not None
    assert found.description.startswith(
        "the start is not confirmed" if unclear else "not started: the start was refused"
    )


@pytest.mark.parametrize(
    "case",  # the repository, the outcome of the newest start, the last minute the entry still waits
    [
        # one recovery follows after 10 minutes, also where a retry of a run is a person's
        ("DFXswiss/agent", "refused:github_403", 15),
        ("DFXswiss/agent", "failed", 15),
        ("DFXswiss/agent", "done", 15),
        ("DFXswiss/agent", "refused:unsent_throttled", 35),  # planned again after at most 30 minutes
        ("DFXswiss/agent", "refused:limited_github_403", 35),
        ("DFXswiss/app", "refused:github_403", 15),
        ("DFXswiss/app", "done", 15),
    ],
)
def test_the_entry_ends_once_no_start_follows(clock: FixedClock, case: tuple[str, str, int]) -> None:
    """Three merged heads kept `pending` for good on 2026-12-27."""
    (name, outcome, last), now = case, clock()
    head = _head(repo=name, review1="clean", start=cistatus.Start(now, now, ("claimed", outcome)))

    def shown(minutes: float, found: cistatus.Head = head) -> Entry:
        entry = cistatus.waiting(found, now + timedelta(minutes=minutes), PAGE_URL)
        assert entry is not None
        return entry

    assert shown(last).state == "pending"
    after = last + 0.1
    said = cistatus._start(head, now + timedelta(minutes=after))
    assert shown(after) == Entry("error", said, PAGE_URL)
    # a hold keeps the planner from the next start, a `stale` one is planned again, a newer one waits
    assert shown(99, dataclasses.replace(head, held=True)).state == "pending"
    for start in (cistatus.Start(now, now, ("stale",)), cistatus.Start(now, None, ())):
        assert shown(99, dataclasses.replace(head, start=start)).state == "pending"


@pytest.mark.parametrize("outcome", ["refused:github_403", "done"])
def test_a_workflow_whose_start_was_refused_ends_the_entry_of_the_other_one(clock: FixedClock, outcome: str) -> None:
    """GitHub accepted the first workflow of the start and refused the second one. The kept refusal does not name its
    workflow, so the run of either one or the recovery may still come for fifteen minutes."""
    now, late = clock(), clock() + timedelta(minutes=15.1)
    start = cistatus.Start(now, now, ("claimed", outcome))
    head = _head(repo="DFXswiss/agent", review1="clean", workflows=("ci.yml", "static.yml"), start=start)
    states = []
    for at in (now, now + timedelta(minutes=15), late):
        entry = cistatus.desired(head, [], at, PAGE_URL)
        assert entry is not None
        states.append(entry.state)
    assert states == ["pending", "pending", "error"]
    green = cistatus.Run(901, "ci.yml", "completed", "success", now, "workflow_dispatch")
    url = "https://github.com/DFXswiss/agent/actions/runs/901"
    waits = Entry("pending", "waits for the run of static.yml", url, 901)
    assert cistatus.desired(head, [green], now, PAGE_URL) == waits
    ended = Entry("error", "ended without a result: static.yml", url, 901)
    assert cistatus.desired(head, [green], late, PAGE_URL) == ended


@pytest.mark.parametrize(
    "code", ["not_found", "cross_tenant", "permission_missing", "platform_ci", "head_read_unverified"]
)
def test_a_start_refused_before_any_request_ends_the_entry_of_several_workflows_once_no_recovery_follows(
    clock: FixedClock, code: str
) -> None:
    now, late = clock(), clock() + timedelta(minutes=15.1)
    start = cistatus.Start(now, now, ("claimed", f"refused:{code}"))
    head = _head(repo="DFXswiss/agent", review1="clean", workflows=("ci.yml", "static.yml"), start=start)
    said = f"not started: the start was refused ({code})"
    assert cistatus.desired(head, [], now, PAGE_URL) == Entry("pending", said, PAGE_URL)
    assert cistatus.desired(head, [], late, PAGE_URL) == Entry("error", said, PAGE_URL)


CLIENT = frozenset(
    {
        *("_repo_parts", "role", "_client", "_scope", "_installation_on", "_grant", "_token", "_current_further"),
        *("_fresh", "verify", "_granted_now", "_current_head", "verify_head_read", "_head_checked", "_named"),
    }
)
"""The functions of the provider that make the client of a start, before its first request, with those whose refusal
`_current_head` keeps and gives again."""


def _texts(refusal: ast.expr) -> set[str]:
    """The codes an expression names; `_named` begins its own with the use, which for a start is the head read."""
    if isinstance(refusal, ast.JoinedStr):
        return {"head_read" + "".join(str(part.value) for part in refusal.values if isinstance(part, ast.Constant))}
    return {node.value for node in ast.walk(refusal) if isinstance(node, ast.Constant) and isinstance(node.value, str)}


def test_every_lasting_refusal_of_the_client_of_a_start_is_known() -> None:
    """Read from the provider's code, so a new refusal there is not forgotten here."""
    tree = ast.parse(Path(provider.__file__).read_text(encoding="utf-8"))
    makers = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in CLIENT]
    assert {node.name for node in makers} == CLIENT
    refusing = ("DfxAppError", "self._refuse", "self._refuse_head")
    codes = {
        code
        for maker in makers
        for call in ast.walk(maker)
        if isinstance(call, ast.Call) and call.args and ast.unparse(call.func) in refusing
        for code in _texts(call.args[0])
    }
    # a start has no authorization of a person, and GitHub answers `unauthorized` to a request itself as well
    others = {"authorization_missing", "authorization_mismatch", "unauthorized"}
    assert codes - ready_writer.TRANSIENT - others == cistatus.NO_CLIENT


@pytest.mark.parametrize("name", ["DFXswiss/agent", "DFXswiss/app"])
def test_the_last_refusal_by_the_rate_limit_ends_as_a_start_that_no_attempt_follows(
    clock: FixedClock, name: str
) -> None:
    """Red before: it counted as one that is planned again, so the entry waited 35 minutes for nothing."""
    now = clock()
    start = cistatus.Start(now, now, ("claimed", "refused:limited_github_403"), last=True)
    workflows = ("ci.yml", "static.yml")
    head = _head(repo=name, review1="clean", workflows=workflows, start=start)
    entry = cistatus.desired(head, [], now + timedelta(minutes=15.1), PAGE_URL)
    assert entry == Entry("error", "not started: the start was refused (limited_github_403)", PAGE_URL)
    entry = cistatus.desired(head, [], now + timedelta(minutes=15), PAGE_URL)
    assert entry is not None
    assert entry.state == "pending"  # its one recovery may still come
    again = dataclasses.replace(head, start=dataclasses.replace(start, last=False))
    entry = cistatus.desired(again, [], now + timedelta(minutes=35), PAGE_URL)
    assert entry is not None
    assert entry.state == "pending"


def test_a_start_that_was_never_sent_ends_the_entry_only_once_no_attempt_follows(clock: FixedClock) -> None:
    now, late = clock(), clock() + timedelta(hours=2)
    for start in (cistatus.Start(now, None, ()), cistatus.Start(now, now, ("stale",))):
        head = _head(repo="DFXswiss/agent", review1="clean", start=start)
        assert cistatus.desired(head, [], late, PAGE_URL) == Entry("pending", "the start is due", PAGE_URL)
        given_up = dataclasses.replace(head, start=dataclasses.replace(start, last=True))
        said = "not started: the hub could not send the start"
        assert cistatus.desired(given_up, [], late, PAGE_URL) == Entry("error", said, PAGE_URL)


def test_an_entry_that_ended_without_a_run_keeps_its_words_until_a_run_shows(clock: FixedClock) -> None:
    now = clock()
    for kept in (
        Entry("error", cistatus.UNRUN, PAGE_URL),
        Entry("error", "not started: the start was refused (github_403)", PAGE_URL),
    ):
        head = _head(left=True, kept=kept)
        assert cistatus.desired(head, [], now, PAGE_URL) == kept
        green = cistatus.Run(901, "ci.yml", "completed", "success", now, "workflow_dispatch")
        assert cistatus.desired(head, [green], now, PAGE_URL) == Entry("success", "passed", _run_url(901), 901)
    noted = _head(left=True, noted=True)  # its first entry never came
    assert cistatus.desired(noted, [], now, PAGE_URL) == Entry("error", cistatus.UNRUN, PAGE_URL)


def _behind_row(kept: Entry) -> list[Any]:
    """A row of `cistatus.BEHIND`."""
    row = [ORG, uuid7(), 7, REPO, HEAD, ["ci.yml"], MIRROR_ID, "invented-org", kept.state, kept.description, kept.url]
    return [*row, kept.run_id, 0, None, None, 7, False, "check_run", None]


def test_a_head_left_behind_leaves_out_what_it_left_out_while_it_was_open(clock: FixedClock) -> None:
    now = clock()
    waits, runs = Entry("pending", UNLED, PAGE_URL), Entry("pending", "runs", _run_url(901), 901)
    ended, failed = Entry("error", cistatus.UNRUN, PAGE_URL), Entry("failure", "failed: ci.yml", _run_url(901), 901)
    red = _dispatched(901, "failure", now + timedelta(seconds=3))
    foreign, doubted = dataclasses.replace(red, names=NEXT), dataclasses.replace(red, strays=frozenset({"a"}))

    def shown(kept: Entry, *found: cistatus.Run) -> Entry | None:
        head = cistatus._left(_behind_row(kept))
        assert head is not None
        return cistatus.desired(head, found, now, PAGE_URL)

    for kept in (waits, ended, runs):
        assert shown(kept, foreign) == ended
        assert shown(kept, red) == failed
        assert shown(kept, doubted) == Entry("error", "ended without a result: ci.yml", _run_url(901), 901)
    # an entry whose run the mirror lost stays as it is
    assert shown(runs) is None
    assert shown(runs, dataclasses.replace(foreign, id=902)) is None


@pytest.mark.parametrize("ran", [False, True])
def test_a_start_of_the_head_before_says_nothing_about_a_pull_request_that_ended(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, ran: bool
) -> None:
    """Sent for `HEAD`, it runs on `NEXT` and is refused there, before or after the entry ended without a run."""
    now, writer = clock(), Posting()

    def refused() -> None:
        at = now + timedelta(seconds=3)
        _run(owner, 901, "completed", at, conclusion="failure", head=NEXT, title=f"platform-pr-check for {HEAD}")

    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    if ran:
        refused()
    _pass(hub_pool, now, writer)
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    _pass(hub_pool, late, writer)
    refused()
    assert _pass(hub_pool, late, writer) == {}
    ended = Entry("error", cistatus.UNRUN, PAGE_URL)
    assert writer.posts == [(NEXT, Entry("pending", UNLED, PAGE_URL)), (NEXT, ended)]
    # its own run counts, whenever it arrives
    _run(owner, 902, "completed", now, conclusion="failure", head=NEXT, title=f"platform-pr-check for {NEXT}")
    _pass(hub_pool, late, writer)
    assert writer.posts[-1] == (NEXT, Entry("failure", "failed: ci.yml", _run_url(902), 902))


@pytest.mark.parametrize("case", [(7, False), (8, False), (7, True), (8, True)])
def test_the_run_of_one_pull_request_shows_whichever_of_two_with_its_commit_closes_first(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, case: tuple[int, bool]
) -> None:
    """The pull request 7 started a run on `HEAD` that really fails; 8 sent a start for `NEXT`, moved to `HEAD`, and
    its own run was refused there. Red before: once 8 closed first, its start hid the failure of 7's run."""
    (first, titled), now, writer = case, clock(), Posting()
    _second(owner)
    _started(owner, repo, now, "claimed", "done")
    _run(owner, 901, "in_progress", now, title=f"check for {HEAD}" if titled else None)
    assert _pass(hub_pool, now, writer) == {"done": 2}
    _started(owner, repo, now, "claimed", "done", head=NEXT, number=8)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE number = 8", (HEAD,))
    for number in (7, 8):
        closed = now if number == first else now + timedelta(seconds=20)
        owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE number = %s", (closed, number))
    _run(owner, 901, "completed", now, conclusion="failure", title=f"check for {HEAD}" if titled else None)
    if titled:  # without a title the refused run of 8 is in doubt, and nothing is claimed beside it
        at = now + timedelta(seconds=9)
        _run(owner, 902, "completed", at, conclusion="failure", branch="other", title=f"check for {NEXT}")
    _pass(hub_pool, now + cistatus.NO_RUN + timedelta(seconds=20), writer)
    assert writer.posts[-1] == (HEAD, Entry("failure", "failed: ci.yml", _run_url(901), 901))


@pytest.mark.parametrize("case", [((), False), ((), True), (("claimed", "stale"), False), (("claimed", "stale"), True)])
def test_a_start_of_the_head_that_was_never_sent_does_not_make_a_foreign_run_its_own(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, case: tuple[tuple[str, ...], bool]
) -> None:
    """Red before: such a start of `HEAD` counted as one that explains the run of `NEXT`'s start on it."""
    (outcomes, ended), now, writer = case, clock(), Posting()
    _started(owner, repo, now - timedelta(minutes=30), *outcomes)
    _pass(hub_pool, now, writer)
    _started(owner, repo, now, "claimed", "done", head=NEXT)
    _run(owner, 901, "completed", now + timedelta(seconds=3), conclusion="failure")
    if ended:
        _ended(owner, now)
        now += cistatus.NO_RUN
    _pass(hub_pool, now, writer)
    assert "failure" not in [entry.state for _, entry in writer.posts]
    said = ("error", "ended without a result: ci.yml") if ended else ("pending", "waits for the run of ci.yml")
    assert writer.posts[-1] == (HEAD, Entry(*said, _run_url(901), 901))


def test_a_run_by_hand_before_a_push_and_a_return_never_brings_the_failure_of_the_run_in_between(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The entry of `HEAD` is older than the start of `NEXT`, whose run lands on `HEAD` again; then the head is pushed
    over. Red before: the time of that entry was taken for the time the head was left."""
    now, writer = clock(), Posting()
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    now += timedelta(minutes=5)
    _started(owner, repo, now, "claimed", "done", head=NEXT)
    _run(owner, 902, "completed", now + timedelta(seconds=9), conclusion="failure")
    _push(owner, repo, "3" * 40)
    _run(owner, 901, "completed", now, conclusion="cancelled")
    _pass(hub_pool, now, writer)
    said = [entry for sha, entry in writer.posts if sha == HEAD]
    ended = Entry("error", "ended without a result: ci.yml", _run_url(902), 902)
    assert said == [Entry("pending", "runs", _run_url(901), 901), ended]


def test_the_first_write_of_a_head_that_failed_is_tried_again_after_the_pull_request_ended(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: it left a row without a state, which no scan of the heads left behind read."""
    now = clock()
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, Posting("held:unreachable")) == {"held:unreachable": 1}
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    assert _pass(hub_pool, late, Posting("held:unreachable")) == {"held:unreachable": 1}
    assert _pass(hub_pool, late, Posting()) == {}  # not before its time
    late += timedelta(seconds=60)
    assert _shown(hub_pool, late) == ("success", "passed", _run_url(901))
    assert _pass(hub_pool, late, Posting()) == {}


def test_a_head_pushed_over_while_its_run_goes_ends_with_that_run_alone(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The run of `HEAD`'s start lands on `NEXT` before one by hand there; a third head's start changes nothing."""
    now, writer, third = clock(), Posting(), "3" * 40
    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    later = now + timedelta(minutes=3)
    _run(owner, 902, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    _run(owner, 901, "in_progress", later, head=NEXT)
    _pass(hub_pool, later, writer)
    assert writer.posts == [(NEXT, Entry("pending", "runs", _run_url(901), 901))]
    _push(owner, repo, third)
    _started(owner, repo, now + timedelta(minutes=5), "claimed", "done", head=third)
    _run(owner, 901, "completed", later, conclusion="cancelled", head=NEXT)
    _pass(hub_pool, now + timedelta(minutes=5), writer)
    ended = Entry("error", "ended without a result (cancelled): ci.yml", _run_url(901), 901)
    assert [entry for sha, entry in writer.posts if sha == NEXT][1:] == [ended]


def test_a_failed_write_of_a_pull_request_that_ended_is_tried_again(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: the entry stayed red for good when the write of the green second attempt failed before the merge."""
    now = clock()
    _run(owner, 901, "completed", now, conclusion="failure")
    assert _shown(hub_pool, now)[0] == "failure"
    _run(owner, 901, "completed", now, conclusion="success", attempt=2)
    assert _pass(hub_pool, now, Posting("held:unreachable")) == {"held:unreachable": 1}
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    assert _shown(hub_pool, late) == ("success", "passed", _run_url(901))
    assert _pass(hub_pool, late, Posting()) == {}


def test_every_page_of_the_heads_left_behind_is_read(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three heads pushed over at one time, a page of one: the first two still go, and the last one's end is posted."""
    now, heads = clock(), [f"{number:040x}" for number in (1, 2, 3)]
    for number, head in enumerate(heads, start=901):
        _push(owner, repo, head)
        _run(owner, number, "in_progress", now, head=head)
        assert _pass(hub_pool, now, Posting()) == {"done": 1}
    _ended(owner, now)
    _run(owner, 903, "completed", now, conclusion="success", head=heads[2])
    monkeypatch.setattr(cistatus, "PAGE", 1)
    writer = Posting()
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.posts == [(heads[2], Entry("success", "passed", _run_url(903), 903))]


def _ended(owner: Connection, now: datetime) -> None:
    owner.execute("UPDATE hub.core_pull SET state = 'merged', closed_at = %s", (now,))


@pytest.mark.parametrize("flows", [(FLOW,), (FLOW, OTHER_FLOW)])
def test_a_run_that_arrives_after_the_entry_ended_takes_its_place_for_a_day(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, flows: tuple[str, ...]
) -> None:
    """Red before: only a waiting entry was followed. With two workflows the run of one of them is there."""
    now = clock()
    _facts(owner, repo, flows=flows)
    if len(flows) > 1:
        _run(owner, 900, "completed", now, conclusion="success", flow=OTHER_FLOW)
    assert _shown(hub_pool, now)[0] == "pending"
    _ended(owner, now)
    late = now + timedelta(minutes=10)
    assert _shown(hub_pool, late)[0] == "error"
    assert _pass(hub_pool, late, Posting()) == {}
    _run(owner, 901, "completed", now, conclusion="failure")
    assert _pass(hub_pool, now + cistatus.FOLLOW + timedelta(seconds=1), Posting()) == {}
    shown = _shown(hub_pool, now + cistatus.FOLLOW - timedelta(seconds=1))
    assert shown == ("failure", "failed: ci.yml", _run_url(901))


def test_every_page_of_the_pull_requests_that_ended_is_read(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two that closed at one time, a page of one: the run of the second one still takes the place of its entry."""
    now = clock()
    _second(owner)
    assert _pass(hub_pool, now, Posting()) == {"done": 2}
    _ended(owner, now)
    late = now + timedelta(minutes=10)
    assert _pass(hub_pool, late, Posting()) == {"done": 2}
    _run(owner, 902, "completed", now, conclusion="success", head=NEXT)
    monkeypatch.setattr(cistatus, "PAGE", 1)
    writer = Posting()
    assert _pass(hub_pool, late, writer) == {"done": 1}
    assert writer.posts == [(NEXT, Entry("success", "passed", _run_url(902), 902))]


def test_no_number_of_ended_entries_keeps_a_waiting_one_or_a_late_run_from_its_turn(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two that closed at one time, and a pass that reads one row of each scan. Red before: the first one stayed in the
    query once its end was posted, and every pass began with it, so the second one waited for good."""
    now, writer = clock(), Posting()
    _second(owner)
    assert _pass(hub_pool, now, Posting()) == {"done": 2}
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    monkeypatch.setattr(cistatus, "PAGE", 1)
    monkeypatch.setattr(cistatus, "PAGES", 1)
    monkeypatch.setattr(cistatus, "_AFTER", {})
    for _ in range(4):
        _pass(hub_pool, late, writer)
    second = PAGE_URL.removesuffix("7") + "8"
    said = [(HEAD, Entry("error", cistatus.UNRUN, PAGE_URL)), (NEXT, Entry("error", cistatus.UNRUN, second))]
    assert writer.posts == said
    for run, head in ((901, HEAD), (902, NEXT)):
        _run(owner, run, "completed", now, conclusion="success", head=head)
    for _ in range(3):
        _pass(hub_pool, late, writer)
    green = {(sha, entry.state, entry.run_id) for sha, entry in writer.posts[2:]}
    assert (len(writer.posts), green) == (4, {(HEAD, "success", 901), (NEXT, "success", 902)})


@pytest.mark.parametrize("pages", [1, 2])
def test_a_scan_longer_than_a_pass_goes_on_in_the_next_one(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, pages: int
) -> None:
    """Three rows of one time that stay in every scan, a page of one: each pass goes on after the row the one before
    ended with, and begins anew behind the last. Red before: every pass read the same first rows."""
    now, repo = clock(), UUID(str(uuid7()))
    rows = []
    for number in (1, 2, 3):
        row = _behind_row(Entry("error", cistatus.UNRUN, PAGE_URL))
        row[1], row[4], row[14], row[15] = repo, f"{number:040x}", now - timedelta(hours=1), number
        rows.append(row)
    monkeypatch.setattr(cistatus, "PAGE", 1)
    monkeypatch.setattr(cistatus, "PAGES", pages)
    monkeypatch.setattr(cistatus, "_AFTER", {})
    seen: dict[str, list[int]] = {}

    def behind(_pool: Any, statement: str, params: Mapping[str, Any]) -> tuple[Any, list[Any]]:
        assert params["at"] >= params["since"]
        after = (params["at"], params["repo"], params["number"], params["head"])
        page = [row for row in rows if (row[14], row[1], row[15], row[4]) > after][: params["limit"]]
        seen.setdefault(statement, []).extend(row[15] for row in page)
        return page, [(cistatus._left(row), []) for row in page]

    monkeypatch.setattr(cistatus, "_behind", behind)
    for _ in range(8 // pages):
        list(cistatus._past_heads(None, now))
    assert seen == {statement: [1, 2, 3, 1, 2, 3] for statement in cistatus.BEHIND}
    list(cistatus._past_heads(None, now))
    list(cistatus._past_heads(None, now + timedelta(days=2)))  # the kept position is older than what is followed


def test_the_read_tells_the_last_refusal_by_the_rate_limit_from_one_that_is_repeated(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Counted as `store._lost_limited` counts: the starts of both kinds, of this head, cycle and reason alone."""
    now, refused = clock(), ("claimed", "refused:limited_github_403")
    _reviewed(owner, repo)
    for tried in range(plan.LIMITED_TRIES):
        kind = "ci_recover" if tried % 2 else "ci_dispatch"
        _started(owner, repo, now + timedelta(seconds=tried), *refused, kind=kind)
    _started(owner, repo, now, *refused, head=NEXT)
    late = now + timedelta(minutes=16)
    assert _shown(hub_pool, late)[0] == "pending"
    _started(owner, repo, now + timedelta(seconds=plan.LIMITED_TRIES), *refused)
    assert _shown(hub_pool, late)[0] == "error"


def test_the_read_ends_a_start_that_was_never_sent_once_the_question_was_asked(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    _reviewed(owner, repo)
    _started(owner, repo, now)
    late = now + timedelta(minutes=70)
    assert _shown(hub_pool, late)[:2] == ("pending", "the start is due")
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'ask', %s, 'shadow', %s, %s)",
        (uuid7(), ORG, repo, HEAD, "e" * 64, json.dumps({"reason": "ci_lost"}), now + timedelta(minutes=61)),
    )
    assert _shown(hub_pool, late)[:2] == ("error", "not started: the hub could not send the start")


def test_a_reopened_pull_request_waits_for_a_start_of_its_own(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: the refused start of the cycle before kept its `error` at the same head."""
    now = clock()
    _reviewed(owner, repo)
    _started(owner, repo, now, "claimed", "refused:github_422")
    late = now + timedelta(minutes=16)
    assert _shown(hub_pool, late)[0] == "error"
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, 'reopened', 'open', 'reconcile')",
        (uuid7(), ORG, repo, late),
    )
    assert _shown(hub_pool, late)[:2] == ("pending", "the start is due")


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_pull_request_that_ended_without_a_run_ends_its_entry_once(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, state: str
) -> None:
    now = clock()
    assert _shown(hub_pool, now)[0] == "pending"
    owner.execute("UPDATE hub.core_pull SET state = %s, closed_at = %s", (state, now))
    assert _pass(hub_pool, now + timedelta(minutes=9), Posting()) == {}  # a run just started may still show
    late = now + timedelta(minutes=10)
    assert _shown(hub_pool, late) == ("error", cistatus.UNRUN, PAGE_URL)
    assert _pass(hub_pool, late, Posting()) == {}


def test_a_run_of_a_pull_request_that_ended_takes_the_place_of_its_waiting_entry(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    _shown(hub_pool, now)
    owner.execute("UPDATE hub.core_pull SET state = 'merged', closed_at = %s", (now,))
    _run(owner, 901, "in_progress", now)
    assert _shown(hub_pool, now + timedelta(minutes=10)) == ("pending", "runs", _run_url(901))


@pytest.mark.parametrize("outcome", ["failed", "refused:github_502"])
def test_a_failed_start_of_the_head_before_that_may_have_reached_github_leaves_its_run_out(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, outcome: str
) -> None:
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", outcome)
    _push(owner, repo, NEXT)
    _run(owner, 901, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    _pass(hub_pool, now, writer)
    assert [(sha, entry.state, entry.run_id) for sha, entry in writer.posts] == [(NEXT, "pending", 901)]


@pytest.mark.parametrize(
    "case",  # the outcome of the start, the light workflows, whether the run shows
    [
        ("stale", 2, True),
        ("refused:unsent_throttled", 2, True),
        ("refused:limited_github_403", 2, True),  # GitHub accepted none of its requests
        ("refused:manual_retry", 2, True),
        ("refused:not_found", 2, True),
        ("refused:throttled", 1, True),
        ("refused:github_422", 1, True),
        ("refused:github_422", 2, False),  # the other workflow may have started
        ("refused:throttled", 2, False),
        ("refused:timeout", 1, False),
    ],
)
def test_a_start_of_the_head_before_leaves_a_run_out_only_where_it_may_have_started_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, case: tuple[str, int, bool]
) -> None:
    """A person starts the run by hand and it fails; `prflow.dispatch` and `prflow.live` record these outcomes."""
    (outcome, flows, shows), now, writer = case, clock(), Posting()
    _facts(owner, repo, flows=(FLOW, OTHER_FLOW)[:flows])
    _started(owner, repo, now, "claimed", outcome)
    _push(owner, repo, NEXT)
    _run(owner, 901, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    _pass(hub_pool, now, writer)
    missing = ("ci.yml", "static.yml")[:flows]
    waits = Entry("pending", f"waits for the run of {', '.join(missing)}", _run_url(901), 901)
    failed = Entry("failure", "failed: ci.yml", _run_url(901), 901)
    assert writer.posts == [(NEXT, failed if shows else waits)]


def test_a_run_by_hand_right_after_a_start_of_the_head_before_shows_once_it_succeeded(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The run on the head before may be one by hand as well, so it does not prove whose the next one is."""
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _run(owner, 901, "completed", now + timedelta(seconds=2), conclusion="failure")
    _push(owner, repo, NEXT)
    _run(owner, 902, "in_progress", now + timedelta(seconds=40), head=NEXT)
    _pass(hub_pool, now, writer)
    _run(owner, 902, "completed", now + timedelta(seconds=40), conclusion="success", head=NEXT)
    _pass(hub_pool, now, writer)
    waits = Entry("pending", "waits for the run of ci.yml", _run_url(902), 902)
    assert writer.posts == [(NEXT, waits), (NEXT, Entry("success", "passed", _run_url(902), 902))]


def test_a_run_by_hand_shows_in_the_same_entry_also_without_a_review(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    assert _shown(hub_pool, clock())[1] == UNLED
    _run(owner, 901, "in_progress", clock())
    assert _shown(hub_pool, clock()) == ("pending", "runs", _run_url(901))
    # a newer run by hand takes the place of an ended one
    _run(owner, 901, "completed", clock(), conclusion="failure")
    _run(owner, 902, "in_progress", clock() + timedelta(minutes=5))
    assert _shown(hub_pool, clock()) == ("pending", "runs", _run_url(902))
    # a run that skipped every job decides nothing beside one that ran
    _run(owner, 902, "completed", clock() + timedelta(minutes=5), conclusion="success")
    _run(owner, 903, "completed", clock() + timedelta(minutes=9), conclusion="skipped")
    assert _shown(hub_pool, clock()) == ("success", "passed", _run_url(902))


@pytest.mark.parametrize("event", sorted(cistatus.LISTED))
def test_a_run_the_pull_request_started_gets_no_second_entry(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, event: str
) -> None:
    writer = Posting()
    _run(owner, 901, "in_progress", clock(), event=event)
    assert _pass(hub_pool, clock(), writer) == {}
    _run(owner, 902, "in_progress", clock() + timedelta(minutes=1))  # and one by hand after it
    assert _pass(hub_pool, clock(), writer) == {"done": 1}
    assert writer.posts == [(HEAD, Entry("pending", "runs", _run_url(902), 902))]


def test_an_entry_written_before_follows_a_run_the_pull_request_started(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    assert _shown(hub_pool, clock())[0] == "pending"
    _run(owner, 901, "completed", clock(), conclusion="success", event="pull_request")
    assert _shown(hub_pool, clock()) == ("success", "passed", _run_url(901))


def test_a_run_of_another_workflow_of_another_owner_or_of_another_head_says_nothing(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _run(owner, 901, "completed", clock(), conclusion="success", flow=".github/workflows/heavy.yml")
    _run(owner, 902, "completed", clock(), conclusion="success", head=NEXT)
    _run(owner, 903, "completed", clock(), conclusion="success")
    owner.execute("UPDATE hub.gh_workflow_run SET owner = 'forger' WHERE id = 903")
    assert _shown(hub_pool, clock())[1] == UNLED


def test_two_light_workflows_are_green_only_together(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _facts(owner, repo, flows=(FLOW, OTHER_FLOW))
    _run(owner, 901, "completed", clock(), conclusion="success")
    assert _shown(hub_pool, clock()) == ("pending", "waits for the run of static.yml", _run_url(901))
    _run(owner, 902, "in_progress", clock(), flow=OTHER_FLOW)
    assert _shown(hub_pool, clock()) == ("pending", "runs", _run_url(902))
    _run(owner, 902, "completed", clock(), flow=OTHER_FLOW, conclusion="success")
    assert _shown(hub_pool, clock()) == ("success", "passed", _run_url(902))
    _run(owner, 901, "completed", clock(), conclusion="failure")
    assert _shown(hub_pool, clock()) == ("failure", "failed: ci.yml", _run_url(901))


def test_a_head_left_behind_with_a_workflow_that_never_ran_ends_without_a_result(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _facts(owner, repo, flows=(FLOW, OTHER_FLOW))
    _run(owner, 901, "completed", clock(), conclusion="success")
    _shown(hub_pool, clock())
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = now()")
    assert _shown(hub_pool, clock()) == ("error", "ended without a result: static.yml", _run_url(901))


def test_an_entry_with_a_run_is_not_taken_back_when_the_mirror_holds_the_run_no_more(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _run(owner, 901, "completed", clock(), conclusion="success")
    _shown(hub_pool, clock())
    owner.execute("DELETE FROM hub.gh_workflow_run")
    assert _pass(hub_pool, clock(), Posting()) == {}


def test_a_head_left_behind_is_followed_for_a_day_and_only_while_the_mirror_names_its_repository(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _run(owner, 901, "in_progress", clock())
    _shown(hub_pool, clock())
    owner.execute("UPDATE hub.core_pull SET state = 'merged', closed_at = now()")
    _run(owner, 901, "completed", clock(), conclusion="success")
    assert _pass(hub_pool, clock() + cistatus.FOLLOW, Posting()) == {}
    owner.execute("DELETE FROM hub.gh_repo")
    assert _pass(hub_pool, clock(), Posting()) == {}
    _mirrored(owner)
    assert _shown(hub_pool, clock()) == ("success", "passed", _run_url(901))


NO_LIGHT = {"required_workflows": [FLOW]}
NOT_REQUIRED = {"required_workflows": [], "light_workflows": [FLOW]}


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_pull SET base = 'main'",  # a direct step into a later branch
        "UPDATE hub.core_pull SET head = 'Develop', base = 'main'",  # a release
        "UPDATE hub.core_pull SET state = 'closed', closed_at = now()",
        "UPDATE hub.core_repo SET unlisted_at = now()",
        "UPDATE hub.core_repo SET coordinated = false",
        "UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, '{fork}', 'true')",
        "UPDATE hub.core_pull_facts SET facts = facts - 'fork'",  # not known yet
        "DELETE FROM hub.gh_repo",
        f"UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, '{{merge_policy,config,lifecycle}}', '{json.dumps(NO_LIGHT)}')",  # noqa: E501
        f"UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, '{{merge_policy,config,lifecycle}}', '{json.dumps(NOT_REQUIRED)}')",  # noqa: E501
    ],
)
def test_who_gets_no_entry(hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, change: str) -> None:
    owner.execute(change)
    writer = Posting()
    assert _pass(hub_pool, clock(), writer) == {}
    assert writer.posts == []


def test_a_repository_without_a_chain_or_whose_light_checks_the_platform_runs_gets_no_entry(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _pass(hub_pool, clock(), Posting(), {}) == {}
    with monkeypatch.context() as patch:
        patch.setattr(light, "PLATFORM", frozenset({REPO}))
        assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute("UPDATE hub.core_repo SET alias = 'invented'")
    assert _pass(hub_pool, clock(), Posting(), {"alias:invented": CHAIN[REPO]}) == {"done": 1}


def test_the_mirror_of_the_pull_request_decides_whether_it_is_a_fork_s(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Before the first build of the facts the light list alone names the workflows, and the mirror the head's home."""
    owner.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
        " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_digest, fact_digest, seq, as_of, written_at, source) VALUES (1, %s, %s, 7, 'open', false, true,"
        " 'feature', %s, 8, 'develop', %s, '{}', '{}', now(), false, '{}', %s, %s, 1, now(), now(), 'delivery')",
        (REPO.split("/")[0], MIRROR_ID, HEAD, NEXT, b"\x00" * 32, b"\x00" * 32),
    )
    assert _pass(hub_pool, clock(), Posting()) == {}
    owner.execute("UPDATE hub.gh_pull SET head_repository_id = repository_id")
    assert _shown(hub_pool, clock())[1] == UNLED


@pytest.mark.parametrize("lifecycle", [None, "text", {}, {"required_workflows": None}])
def test_a_trusted_file_out_of_form_says_nothing_against_an_entry(lifecycle: object) -> None:
    assert cistatus._required(lifecycle, "develop", ()) is True


def test_two_pull_requests_with_one_head_share_the_entry_of_the_lower_number(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cistatus, "PAGE", 1)  # each on a page of its own
    monkeypatch.setattr(light, "LIGHT", {REPO: ("ci.yml",)})
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, 8, title, author, draft, state, base, 'other', head_sha, created_at, now(), class, counted,"
        " merge_ready, release, now(), written_by FROM hub.core_pull",
        (uuid7(),),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, 8, org_id, head_sha, base_ref, facts, true, now(), now()"
        " FROM hub.core_pull_facts"
    )
    assert _shown(hub_pool, clock())[2] == PAGE_URL
    assert _pass(hub_pool, clock(), Posting()) == {}
    # the refused row of the higher number is named too, with its pull request. Red before: nothing said it
    refused = json.dumps(OWN_ROW)
    owner.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE number = 8", (refused,))
    said = _shown(hub_pool, clock())
    assert (said[1], said[2]) == (f"{UNLED}; ignore_own_task: #8 hub/pull request flow", PAGE_URL)
    owner.execute("UPDATE hub.core_pull_facts SET facts = facts || %s", (refused,))
    assert _shown(hub_pool, clock())[1] == f"{UNLED}; ignore_own_task: #7 hub/pull request flow (+1 more)"


def test_a_refused_row_that_changes_is_told_also_when_the_mirror_holds_the_run_no_more(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Review 2 of #3780. Red before: the entry kept its first words for ever."""
    _facts(owner, repo, **OWN_ROW)
    _run(owner, 901, "completed", clock(), conclusion="success")
    assert _shown(hub_pool, clock())[1] == "passed; ignore_own_task: hub/pull request flow"
    owner.execute("DELETE FROM hub.gh_workflow_run")
    assert _pass(hub_pool, clock(), Posting()) == {}
    _facts(owner, repo, check_details={"ignores": [["web", "ignore_task_closed"]]})
    assert _shown(hub_pool, clock()) == ("success", "passed; ignore_task_closed: web", _run_url(901))
    _facts(owner, repo)
    assert _shown(hub_pool, clock()) == ("success", "passed", _run_url(901))


def test_a_row_is_shown_on_one_line() -> None:
    said = cistatus._with_refused(Entry("pending", "waits", PAGE_URL), [("a\nb\u2028c", "ignore_unnamed")]).description
    assert said == "waits; ignore_unnamed: a b c"


def test_a_failed_write_is_tried_again_later_and_later(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    writer = Posting("held:permission_missing", "unclear:http_502", "refused:http_422")
    for wait, outcome in ((30, "held:permission_missing"), (60, "unclear:http_502"), (120, "refused:http_422")):
        assert _pass(hub_pool, now, writer) == {outcome: 1}
        assert _pass(hub_pool, now + timedelta(seconds=wait - 1), writer) == {}
        now += timedelta(seconds=wait)
    found = owner.execute("SELECT state, tries, failure FROM hub.core_head_light").fetchall()
    assert found == [("pending", 3, "refused:http_422")]  # GitHub may have taken the second one
    owner.execute("UPDATE hub.core_head_light SET tries = 50")
    assert _pass(hub_pool, now, Posting("held:unreachable")) == {"held:unreachable": 1}
    assert owner.execute("SELECT next_at FROM hub.core_head_light").fetchone() == (now + cistatus.RETRY_MAX,)
    assert _pass(hub_pool, now + cistatus.RETRY_MAX, writer) == {"done": 1}
    found = owner.execute("SELECT state, tries, next_at, failure FROM hub.core_head_light").fetchall()
    assert found == [("pending", 0, None, None)]


def test_after_an_unclear_write_the_current_entry_is_posted_again_although_it_is_the_last_one_kept(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The run is run again and fails again; GitHub took "runs" in between, but its answer was lost."""
    now, failed = clock(), Entry("failure", "failed: ci.yml", _run_url(901), 901)
    writer = Posting("done", "unclear:timeout")
    _run(owner, 901, "completed", now, conclusion="failure")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    _run(owner, 901, "in_progress", now, attempt=2)
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    _run(owner, 901, "completed", now, conclusion="failure", attempt=2)
    later = now + cistatus.RETRY_FIRST
    assert _pass(hub_pool, later, writer) == {"done": 1}
    assert _pass(hub_pool, later, writer) == {}
    assert writer.posts == [(HEAD, failed), (HEAD, Entry("pending", "runs", _run_url(901), 901)), (HEAD, failed)]


def test_an_entry_github_may_have_taken_follows_a_run_the_pull_request_started(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The first write is refused before GitHub, or its answer is lost; then every light workflow runs by itself."""
    now = clock()
    for outcome, posted in (("held:unreachable", {}), ("unclear:timeout", {"done": 1})):
        owner.execute("DELETE FROM hub.gh_workflow_run")
        assert _pass(hub_pool, now, Posting(outcome)) == {outcome: 1}
        _run(owner, 901, "completed", now, conclusion="success", event="pull_request")
        now += cistatus.RETRY_MAX
        writer = Posting()
        assert _pass(hub_pool, now, writer) == posted
    assert writer.posts == [(HEAD, Entry("success", "passed", _run_url(901), 901))]


def test_a_head_left_behind_is_followed_when_github_may_say_that_its_run_goes(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The answers to "runs" and to the first try of the end are lost, and the pull request moves on in between."""
    now, writer = clock(), Posting("done", "unclear:timeout", "unclear:http_502")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    _run(owner, 901, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = now()")
    _run(owner, 901, "completed", now, conclusion="failure")
    now += cistatus.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {"unclear:http_502": 1}
    now += cistatus.RETRY_MAX
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {}
    runs, failed = Entry("pending", "runs", _run_url(901), 901), Entry("failure", "failed: ci.yml", _run_url(901), 901)
    assert [entry for _, entry in writer.posts[1:]] == [runs, failed, failed]


@pytest.mark.parametrize("why", [RATE_LIMITED, cistatus.LATER])
def test_the_first_entry_of_a_head_without_a_turn_still_comes_after_the_pull_request_ended(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, why: str
) -> None:
    """Red before: the rate limit, or a pass without room, left no row, so no scan of the ended ones found the head."""
    now, pace = clock(), live.Pace()
    _run(owner, 901, "completed", now, conclusion="success")
    if why == cistatus.LATER:
        pace.hold(now + live.HOLD)
    assert _pass(hub_pool, now, Posting(RATE_LIMITED), pace=pace) == {why: 1}
    found = owner.execute("SELECT state, tries, next_at, failure FROM hub.core_head_light").fetchall()
    assert found == [(None, 0, None, why)]  # not the head's own failure: no try is used up, no wait begins
    assert _pass(hub_pool, now, Posting(), pace=pace) == {"later": 1}  # the hold of the pass before
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    assert _shown(hub_pool, late) == ("success", "passed", _run_url(901))
    assert _pass(hub_pool, late, Posting()) == {}


@pytest.mark.parametrize("why", [RATE_LIMITED, cistatus.LATER, "held:unreachable"])
def test_the_first_entry_of_a_head_that_ended_without_a_run_says_so(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, why: str
) -> None:
    """Review 2 of #3766: the scan of the ended ones found the head, which then got no entry at all."""
    now, pace = clock(), live.Pace()
    if why == cistatus.LATER:
        pace.hold(now + live.HOLD)
    refused = why if why != cistatus.LATER else RATE_LIMITED
    assert _pass(hub_pool, now, Posting(refused), pace=pace) == {why: 1}
    assert owner.execute("SELECT state FROM hub.core_head_light").fetchall() == [(None,)]
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    assert _pass(hub_pool, late - timedelta(seconds=1), Posting()) == {}
    assert _shown(hub_pool, late) == ("error", cistatus.UNRUN, PAGE_URL)
    assert _pass(hub_pool, late, Posting()) == {}
    _run(owner, 901, "completed", now, conclusion="success")  # and a late run still takes its place
    assert _shown(hub_pool, late) == ("success", "passed", _run_url(901))


def test_the_rate_limit_neither_uses_up_a_try_of_an_open_head_nor_lengthens_its_wait(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    assert _pass(hub_pool, now, Posting("held:unreachable")) == {"held:unreachable": 1}
    now += cistatus.RETRY_FIRST
    assert _pass(hub_pool, now, Posting(RATE_LIMITED)) == {RATE_LIMITED: 1}
    assert owner.execute("SELECT tries FROM hub.core_head_light").fetchall() == [(1,)]
    assert _pass(hub_pool, now, Posting("held:unreachable")) == {"held:unreachable": 1}  # at once, but for the hold
    assert owner.execute("SELECT next_at FROM hub.core_head_light").fetchone() == (now + 2 * cistatus.RETRY_FIRST,)


def test_the_rate_limit_ends_the_pass_and_only_notes_the_heads(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, 6, title, author, draft, state, base, 'other', %s, created_at, now(), class, counted, merge_ready,"
        " release, now(), written_by FROM hub.core_pull",
        (uuid7(), NEXT),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, 6, org_id, %s, base_ref, facts, true, now(), now() FROM hub.core_pull_facts",
        (NEXT,),
    )
    _run(owner, 901, "in_progress", clock())
    writer = Posting(RATE_LIMITED)
    assert _pass(hub_pool, clock(), writer) == {RATE_LIMITED: 1}
    assert [sha for sha, _ in writer.posts] == [HEAD]  # the run before the wait, whatever the numbers
    kept = "SELECT head_sha, state, tries, next_at, failure FROM hub.core_head_light"
    noted = {(HEAD, None, 0, None, RATE_LIMITED), (NEXT, None, 0, None, cistatus.LATER)}
    assert set(owner.execute(kept).fetchall()) == noted
    one = live.Pace(burst=live.ENTRY_KEEP + 1)
    assert _pass(hub_pool, clock(), writer, pace=one) == {"done": 1, "later": 1}
    assert _pass(hub_pool, clock(), writer) == {"done": 1}
    assert [sha for sha, _ in writer.posts] == [HEAD, HEAD, NEXT]


def test_nothing_is_written_without_a_writer_its_scope_or_while_the_mirror_is_rebuilt(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    other = Posting()
    other.org = str(uuid7())
    for writer in (Posting(ready=False), Posting(known=False), Posting(permitted=False), other):
        assert _pass(hub_pool, clock(), writer) == {}
        assert writer.posts == []
    owner.execute(
        "UPDATE hub.gh_position SET clearing = true, clear_table = 'gh_pull', cleared_through = 0, replay_until = 3"
        " WHERE name = 'projector'"
    )
    assert _pass(hub_pool, clock(), Posting()) == {"rebuilding": 1}
    owner.execute("DELETE FROM hub.gh_position")
    assert _pass(hub_pool, clock(), Posting()) == {"rebuilding": 1}


def test_the_job_runs_where_the_hub_starts_the_checks_and_keeps_the_mirror(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Posting()
    monkeypatch.setattr(cistatus, "WRITER", [writer])
    monkeypatch.setattr(live, "PACE", [live.Pace()])
    monkeypatch.setattr("agent_hub.prflow.jobs.chains", lambda: CHAIN)
    needed = {
        features.HUB_PR_ORCHESTRATION,
        features.RECORDS_DECIDE,
        features.GITHUB_MIRROR,
        features.GITHUB_MIRROR_CHECKS_MODEL,
    }

    def swept(names: set[str]) -> dict[str, int]:
        config = SimpleNamespace(
            features=features.Switches("dev", frozenset(names)), public=SimpleNamespace(origin=ORIGIN)
        )
        return cistatus.sweep(SimpleNamespace(pool=hub_pool, clock=clock, config=config))

    for missing in needed:
        assert swept(needed - {missing}) == {}
    assert writer.posts == []
    assert swept(needed) == {"done": 1}
    [job] = cistatus.JOBS
    assert (job.name, job.interval_seconds <= 20) == ("prflow.ci_status", True)


def test_the_shipped_writer_is_the_coordination_executor_s() -> None:
    assert isinstance(cistatus.WRITER[0], StatusWriter)
    assert not cistatus.WRITER[0].available()  # no provider outside production


ENTRY = Entry("success", "passed", _run_url(901), 901)
STATUS_PATH = f"/repos/{REPO}/statuses/{HEAD}"


def _written(answer: Any, refuse: DfxAppError | None = None) -> tuple[str, Provider]:
    provider = Provider({STATUS_PATH: answer}, refuse)
    source: Any = lambda: provider  # noqa: E731 - the fake stands for the shared provider (`shared.current`)
    return StatusWriter(source, lambda: None).post(str(ORG), REPO, HEAD, ENTRY), provider


def test_the_write_is_one_status_of_the_coordinator_role() -> None:
    outcome, provider = _written(201)
    assert outcome == "done"
    assert provider.clients == [("coordinator", "status.hub", REPO, str(ORG))]
    body = {
        "state": "success",
        "context": "agent/light-checks",
        "description": "passed",
        "target_url": _run_url(901),
    }
    assert provider.calls == [("POST", STATUS_PATH, body)]


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (422, "refused:http_422"),
        (404, "refused:http_404"),
        (502, "unclear:http_502"),
        (DfxAppError("rate_limited"), RATE_LIMITED),
        (DfxAppError("throttled"), RATE_LIMITED),
        (DfxAppError("permission_missing"), "held:permission_missing"),
    ],
)
def test_a_write_that_did_not_get_through_is_named_by_its_code(answer: Any, outcome: str) -> None:
    assert _written(answer)[0] == outcome


def test_a_write_without_a_usable_answer_is_unclear_and_one_without_a_provider_is_held() -> None:
    code = sorted(SENT - checkrun.LIMITED)[0]
    assert _written(DfxAppError(code))[0] == f"unclear:{code}"
    assert _written(DfxAppError(code, unsent=True))[0] == f"held:{code}"  # no connection was made
    none: Any = lambda: None  # noqa: E731 - no provider in this process
    assert StatusWriter(none, lambda: None).post(str(ORG), REPO, HEAD, ENTRY) == "held:no_provider"


def test_the_entry_is_one_context_everywhere_and_no_check_of_the_head() -> None:
    """The hub, the runner and the command line tool leave out the same context (ADR-2915 decision 6)."""
    from agent_cli import pr_lifecycle  # noqa: PLC0415 - the tool's own copy
    from agent_runner.github import merge  # noqa: PLC0415 - the device's own copy

    assert cistatus.CONTEXT == derive.LIGHT_STATUS == checks.LIGHT_STATUS == merge.LIGHT_STATUS
    assert pr_lifecycle.LIGHT_STATUS == cistatus.CONTEXT
    assert checks.HUB_STATUSES == merge.HUB_STATUSES == {"agent/hub", "agent/light-checks"}
    assert cistatus.CONTEXT not in {"agent/approval", "agent/ci", "agent/hub", "agent/migrations"}
    assert checks.checks_state([], [{"context": cistatus.CONTEXT, "state": "pending"}]) == "none"


def test_the_check_run_waits_runs_and_ends_as_one_and_a_new_attempt_gets_a_new_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """ADR-3794: only a check run in progress is drawn as running, and one that ended never changes back."""
    now, writer = clock(), Posting()
    _pass(hub_pool, now, writer)
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    [(form, ident)] = owner.execute("SELECT form, check_run_id FROM hub.core_head_light").fetchall()
    assert form == "check_run"
    _run(owner, 901, "completed", now, conclusion="failure")
    _pass(hub_pool, now, writer)
    _run(owner, 901, "in_progress", now, attempt=2)
    _pass(hub_pool, now, writer)
    assert writer.changed == [None, ident, ident, None]
    assert writer.statuses == 0
    [(newer,)] = owner.execute("SELECT check_run_id FROM hub.core_head_light").fetchall()
    assert newer != ident


@pytest.mark.parametrize(
    ("entry", "status", "conclusion"),
    [
        (Entry("pending", UNLED, PAGE_URL), "queued", None),
        (Entry("pending", "runs", _run_url(901), 901), "in_progress", None),
        (Entry("pending", "runs; ignore_own_task: hub/one", _run_url(901), 901), "in_progress", None),
        (Entry("pending", cistatus.QUEUED, _run_url(901), 901), "queued", None),
        (Entry("pending", "waits for the run of static.yml", _run_url(901), 901), "queued", None),
        (Entry("success", "passed", _run_url(901), 901), "completed", "success"),
        (Entry("failure", "failed: ci.yml", _run_url(901), 901), "completed", "failure"),
        (Entry("error", cistatus.UNRUN, PAGE_URL), "completed", "cancelled"),
    ],
)
def test_only_an_entry_that_runs_is_in_progress(entry: Entry, status: str, conclusion: str | None) -> None:
    body = entry.body(HEAD)
    assert (body["status"], body.get("conclusion")) == (status, conclusion)
    assert display.refusal("POST", body, frozenset({"agent/approval"})) is None


def test_a_run_that_goes_is_told_before_a_queued_one_and_the_linked_one_stays_linked(clock: FixedClock) -> None:
    """ADR-3794: with several light workflows one that goes makes the entry run, and a second one that begins costs no
    write."""
    now, flows = clock(), ("ci.yml", "static.yml")

    def run(ident: int, workflow: str, status: str) -> cistatus.Run:
        return cistatus.Run(ident, workflow, status, None, now + timedelta(seconds=ident), "push")

    def shown(kept: Entry | None, first: str, second: str) -> Entry | None:
        head = _head(workflows=flows, kept=kept)
        return cistatus.of_runs(head, [run(901, "ci.yml", first), run(902, "static.yml", second)])

    queued = Entry("pending", cistatus.QUEUED, _run_url(901), 901)
    goes = Entry("pending", "runs", _run_url(902), 902)
    for status in ("queued", "requested", "waiting", "pending"):
        assert shown(None, status, status) == queued
        assert shown(queued, status, "in_progress") == goes
    assert shown(goes, "in_progress", "in_progress") == goes
    assert shown(None, "in_progress", "in_progress") == Entry("pending", "runs", _run_url(901), 901)


def test_a_queued_run_whose_entry_got_no_answer_is_followed_when_the_pull_request_moves_on(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting("done", "unclear:timeout")
    _pass(hub_pool, now, writer)
    _run(owner, 901, "queued", now)
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    _push(owner, repo, NEXT)
    _run(owner, 901, "completed", now, conclusion="cancelled")
    _pass(hub_pool, now + cistatus.RETRY_FIRST, writer)
    ended = Entry("error", "ended without a result (cancelled): ci.yml", _run_url(901), 901)
    assert [entry for sha, entry in writer.posts if sha == HEAD][-1] == ended


def test_a_head_from_before_the_check_runs_keeps_its_status_and_never_says_there_that_something_runs(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting()
    owner.execute(
        "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description, target_url,"
        " posted_at) VALUES (%s, %s, %s, 7, '{ci.yml}', 'pending', 'no clean Review 1 yet', %s, now())",
        (repo, HEAD, ORG, PAGE_URL),
    )
    _pass(hub_pool, now, writer)
    for status in ("queued", "in_progress"):  # neither costs this head a write
        _run(owner, 901, status, now)
        assert _pass(hub_pool, now, writer) == {}
    _run(owner, 901, "completed", now, conclusion="success")
    _pass(hub_pool, now, writer)
    assert [entry.state for _, entry in writer.posts] == ["pending", "success"]
    assert (writer.statuses, writer.changed) == (2, [])
    _push(owner, repo, NEXT)
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert (writer.statuses, writer.changed) == (2, [None])  # the next head has a check run


def _made(owner: Connection, ident: int, *, status: str = "queued", app: int | None = None) -> None:
    """The delivery of a check run of the App with the name of the entry."""
    found = display.app()[0] if app is None else app
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, suite_id, status,"
        " conclusion, owner, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s,"
        " 'invented', 5, %s, %s, %s, %s, 1, now(), now(), 'delivery')",
        (
            *(ident, MIRROR_ID, HEAD, cistatus.CONTEXT, found, status),
            *("success" if status == "completed" else None, REPO.split("/", maxsplit=1)[0], b"\x00" * 32),
        ),
    )


def test_the_check_run_of_a_creation_without_an_answer_is_found_in_the_mirror(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting("unclear:timeout")
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    _made(owner, 41, status="completed")  # one that ended is not the one that waits
    _made(owner, 42)
    _made(owner, 43, app=15368)
    now += cistatus.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.changed == [None, 42]


def test_the_first_check_run_of_a_hub_that_stopped_before_its_answer_is_found(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-3794: a creation is stored before it is sent, so no second check run follows it."""
    now, stopped, writer = clock(), Posting(), Posting()

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt  # the end of the process after the request went out

    monkeypatch.setattr(stopped, "send", stop)
    with pytest.raises(KeyboardInterrupt):
        _pass(hub_pool, now, stopped)
    kept = owner.execute("SELECT state, check_run_id, tries, failure FROM hub.core_head_light").fetchall()
    assert kept == [("pending", None, 1, checkrun.SENDING)]
    _made(owner, 42)
    assert _pass(hub_pool, now + cistatus.RETRY_FIRST, writer) == {"done": 1}
    assert writer.changed == [42]


@pytest.mark.parametrize("outcome", ["held:unreachable", "refused:http_403", RATE_LIMITED])
def test_a_check_run_github_did_not_take_leaves_the_entry_before(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, outcome: str
) -> None:
    now, writer = clock(), Posting(outcome, "done", outcome)
    shown = "SELECT state, description, run_id, check_run_id, form FROM hub.core_head_light"
    assert _pass(hub_pool, now, writer) == {outcome: 1}
    assert owner.execute(shown).fetchall() == [(None, None, None, None, "check_run")]
    now += live.HOLD
    _run(owner, 901, "completed", now, conclusion="failure")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    before = owner.execute(shown).fetchall()
    _run(owner, 901, "in_progress", now, attempt=2)
    assert _pass(hub_pool, now, writer) == {outcome: 1}
    assert owner.execute(shown).fetchall() == before
    assert before[0][0] == "failure"
    [(failure,)] = owner.execute("SELECT failure FROM hub.core_head_light").fetchall()
    assert failure == outcome
    now += cistatus.RETRY_MAX
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.changed == [None] * 4


def test_a_check_run_github_changes_no_more_is_followed_by_a_new_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting("done", "refused:http_404")
    _pass(hub_pool, now, writer)
    _run(owner, 901, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {"refused:http_404": 1}
    assert _pass(hub_pool, now + cistatus.RETRY_FIRST, writer) == {"done": 1}
    first, second, third = writer.changed
    assert (first, third) == (None, None)
    assert second is not None


def _head(**change: Any) -> cistatus.Head:
    values: dict[str, Any] = {
        "org_id": ORG,
        "repo_id": UUID(str(uuid7())),
        "number": 7,
        "repo": REPO,
        "sha": HEAD,
        "workflows": ("ci.yml",),
        "mirror": (MIRROR_ID, "invented-org"),
        "kept": None,
        "tries": 0,
        "next_at": None,
        **change,
    }
    return cistatus.Head(**values)
