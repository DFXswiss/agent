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
from agent_hub.prflow import checkrun, cistatus, plan, ready_writer, routes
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
    assert (body["status"] == "queued") is (ident is None and "conclusion" not in body)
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
        (repo, ORG, head, json.dumps(kept)),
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
) -> None:
    """The run as the mirror keeps its newest delivery."""
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of, written_at, source)"
        " VALUES (%s, %s, %s, %s, %s, 1, %s, %s, '{}', %s, %s, %s, %s, 1, now(), now(), 'delivery')"
        " ON CONFLICT (id, attempt, owner) DO UPDATE SET status = EXCLUDED.status, conclusion = EXCLUDED.conclusion",
        (run, MIRROR_ID, head, attempt, flow, status, conclusion, at, event, REPO.split("/")[0], b"\x00" * 32),
    )


def _started(
    owner: Connection, repo: UUID, at: datetime, *outcomes: str, head: str = HEAD, kind: str = "ci_dispatch"
) -> None:
    """A start of the light checks the hub recorded, with its outcomes."""
    key = UUID(str(uuid7())).hex * 2
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, %s, %s, 'live', '{\"records\": \"true\"}', %s)",
        (uuid7(), ORG, repo, head, kind, key, at),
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
    pool: Pool, now: datetime, writer: Posting, known: Mapping[str, routes.Chain] | None = None
) -> dict[str, int]:
    return cistatus.run_pass(pool, now, writer, origin=ORIGIN, known=CHAIN if known is None else known)


def _shown(pool: Pool, now: datetime) -> tuple[str, str, str]:
    """What one pass posts: exactly one entry on `HEAD`."""
    writer = Posting()
    assert _pass(pool, now, writer) == {"done": 1}
    [(sha, entry)] = writer.posts
    assert sha == HEAD
    return entry.state, entry.description, entry.url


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
    _run(owner, 901, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {}
    _run(owner, 901, "completed", now, conclusion="success")
    _pass(hub_pool, now, writer)
    assert _pass(hub_pool, now, writer) == {}
    assert writer.posts == [
        (HEAD, Entry("pending", UNLED, PAGE_URL)),  # the same words after Review 1
        (HEAD, Entry("pending", "started, waits for the run", PAGE_URL)),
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
        (task, state, uuid7(), None if state == "on" else "session", None if kept is None else json.dumps(kept)),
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
        (machine.OBSERVE, machine.PERSON_WAIT, cistatus.ON_PLATFORM),
        (machine.OBSERVE, machine.REVIEW_RUNNING, "Review 1 runs"),
    ],
)
def test_each_wait_of_the_coordinator_has_its_words_or_no_entry(
    clock: FixedClock, step: str, wait: str | None, said: str | None
) -> None:
    lead = cistatus.Lead(clock(), mode="on", head=HEAD, step=step, wait=wait)
    found = cistatus.waiting(_head(lead=lead), clock(), PAGE_URL)
    assert (None if found is None else found.description) == said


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
    row += [None, None, None, None, None, None, None, None, 0, None, None, None, [], None, None, False]
    row += ["no_defect", True, None, None, None, None, None]
    monkeypatch.setattr(light, "LIGHT", {REPO: ("ci.yml",)})
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert (found.review1, found.carried) == ("clean", True)
    row[10] = True
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert (found.review1, found.carried) == ("clean", False)
    at = datetime(2026, 12, 28, tzinfo=UTC)
    row[17:20], row[31:33] = [at, at, ["claimed", "refused:limited_github_403"]], [True, True]
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert found.start is not None
    assert (found.start.last, found.start.repeats, found.earlier_start) == (True, False, None)
    row[31] = False  # of an earlier open cycle: the reopened pull request waits for a start of its own
    found = cistatus._eligible(row, CHAIN[REPO])
    assert found is not None
    assert (found.start, found.earlier_start) == (None, at)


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
    assert writer.posts == [(NEXT, Entry("pending", UNLED, PAGE_URL))]
    # a run by hand later counts, and so does one the head's own start explains
    later = now + cistatus.MOVED + timedelta(seconds=1)
    _run(owner, 902, "completed", later, conclusion="failure", head=NEXT)
    _pass(hub_pool, later, writer)
    assert writer.posts[-1] == (NEXT, Entry("failure", "failed: ci.yml", _run_url(902), 902))
    head = _head(start=cistatus.Start(now, now, ("claimed",)), other_start=now)
    own = cistatus.Run(903, "ci.yml", "completed", "failure", now, "workflow_dispatch")
    assert cistatus.of_runs(head, [own]) == Entry("failure", "failed: ci.yml", _run_url(903), 903)
    stray = dataclasses.replace(head, start=None)
    assert cistatus.of_runs(stray, [own]) is None
    for counted in (dataclasses.replace(own, conclusion="success"), dataclasses.replace(own, created_at=None)):
        assert cistatus.of_runs(stray, [counted]) is not None
    # one start sends one run of a workflow: the next one was started by hand, and so was one the page lists by itself
    by_hand = dataclasses.replace(own, id=904, created_at=now + timedelta(seconds=30))
    assert cistatus.of_runs(stray, [by_hand, own]) == Entry("failure", "failed: ci.yml", _run_url(904), 904)
    assert cistatus.of_runs(stray, [dataclasses.replace(own, event="push")]) is not None


@pytest.mark.parametrize(("conclusion", "state"), [("failure", "failure"), ("cancelled", "error")])
def test_a_later_run_that_is_not_green_never_hides_behind_an_earlier_green_one(
    clock: FixedClock, conclusion: str, state: str
) -> None:
    """Also within the two minutes after a start of another head, where the first run that fails is left out."""
    now = clock()
    green = cistatus.Run(901, "ci.yml", "completed", "success", now + timedelta(seconds=5), "workflow_dispatch")
    later = cistatus.Run(902, "ci.yml", "completed", conclusion, now + timedelta(seconds=60), "workflow_dispatch")
    for before in (green, dataclasses.replace(green, created_at=now - timedelta(minutes=5))):
        found = cistatus.of_runs(_head(other_start=now), [later, before])
        assert found is not None
        assert (found.state, found.run_id) == (state, 902)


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
    "case",  # the repository, the outcome of the newest start, the last minute the entry still waits (None: never)
    [
        ("DFXswiss/agent", "refused:github_403", None),  # its retries are a person's: nothing follows
        ("DFXswiss/agent", "failed", 10),  # a run may still come
        ("DFXswiss/agent", "done", 10),
        ("DFXswiss/agent", "refused:unsent_throttled", 35),  # planned again after at most 30 minutes
        ("DFXswiss/agent", "refused:limited_github_403", 35),
        ("DFXswiss/app", "refused:github_403", 15),  # one recovery follows after 10 minutes
        ("DFXswiss/app", "done", 15),
    ],
)
def test_the_entry_ends_once_no_start_follows(clock: FixedClock, case: tuple[str, str, int | None]) -> None:
    """Three merged heads kept `pending` for good on 2026-12-27."""
    (name, outcome, last), now = case, clock()
    head = _head(repo=name, review1="clean", start=cistatus.Start(now, now, ("claimed", outcome)))

    def shown(minutes: float, found: cistatus.Head = head) -> Entry:
        entry = cistatus.waiting(found, now + timedelta(minutes=minutes), PAGE_URL)
        assert entry is not None
        return entry

    if last is not None:
        assert shown(last).state == "pending"
    after = 0 if last is None else last + 0.1
    said = cistatus._start(head, now + timedelta(minutes=after))
    assert shown(after) == Entry("error", said, PAGE_URL)
    # a hold keeps the planner from the next start, a `stale` one is planned again, a newer one waits
    assert shown(99, dataclasses.replace(head, held=True)).state == "pending"
    for start in (cistatus.Start(now, now, ("stale",)), cistatus.Start(now, None, ())):
        assert shown(99, dataclasses.replace(head, start=start)).state == "pending"


@pytest.mark.parametrize("outcome", ["refused:github_403", "done"])
def test_a_workflow_whose_start_was_refused_ends_the_entry_of_the_other_one(clock: FixedClock, outcome: str) -> None:
    """GitHub accepted the first workflow of the start and refused the second one. The kept refusal does not name its
    workflow, so the run of either one may still come for ten minutes."""
    now, late = clock(), clock() + timedelta(minutes=10.1)
    start = cistatus.Start(now, now, ("claimed", outcome))
    head = _head(repo="DFXswiss/agent", review1="clean", workflows=("ci.yml", "static.yml"), start=start)
    states = []
    for at in (now, now + timedelta(minutes=10), late):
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


@pytest.mark.parametrize("code", ["not_found", "cross_tenant", "permission_missing", "platform_ci"])
def test_a_start_refused_before_any_request_ends_the_entry_of_several_workflows_at_once(
    clock: FixedClock, code: str
) -> None:
    now = clock()
    start = cistatus.Start(now, now, ("claimed", f"refused:{code}"))
    head = _head(repo="DFXswiss/agent", review1="clean", workflows=("ci.yml", "static.yml"), start=start)
    entry = cistatus.desired(head, [], now, PAGE_URL)
    assert entry == Entry("error", f"not started: the start was refused ({code})", PAGE_URL)


CLIENT = frozenset(
    {
        *("_repo_parts", "role", "_client", "_scope", "_installation_on", "_grant", "_token", "_current_further"),
        *("_fresh", "verify"),
    }
)
"""The functions of the provider that make the client of a start, before its first request."""


def test_every_lasting_refusal_of_the_client_of_a_start_is_known() -> None:
    """Read from the provider's code, so a new refusal there is not forgotten here."""
    tree = ast.parse(Path(provider.__file__).read_text(encoding="utf-8"))
    makers = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in CLIENT]
    assert {node.name for node in makers} == CLIENT
    refusals = [
        call.args[0]
        for maker in makers
        for call in ast.walk(maker)
        if isinstance(call, ast.Call) and call.args and ast.unparse(call.func) in ("DfxAppError", "self._refuse")
    ]
    codes = {
        text.value
        for refusal in refusals
        for text in ast.walk(refusal)
        if isinstance(text, ast.Constant) and isinstance(text.value, str)
    }
    # a start has no authorization of a person, and GitHub answers `unauthorized` to a request itself as well
    others = {"authorization_missing", "authorization_mismatch", "unauthorized"}
    assert codes - ready_writer.TRANSIENT - others == cistatus.NO_CLIENT


@pytest.mark.parametrize(("name", "minutes"), [("DFXswiss/agent", 0), ("DFXswiss/app", 15.1)])
def test_the_last_refusal_by_the_rate_limit_ends_as_a_start_that_no_attempt_follows(
    clock: FixedClock, name: str, minutes: float
) -> None:
    """Red before: it counted as one that is planned again, so the entry waited 35 minutes for nothing."""
    now = clock()
    start = cistatus.Start(now, now, ("claimed", "refused:limited_github_403"), last=True)
    workflows = ("ci.yml", "static.yml")
    head = _head(repo=name, review1="clean", workflows=workflows, start=start)
    entry = cistatus.desired(head, [], now + timedelta(minutes=minutes), PAGE_URL)
    assert entry == Entry("error", "not started: the start was refused (limited_github_403)", PAGE_URL)
    if minutes:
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


def test_a_run_of_the_head_s_start_before_a_reopening_is_not_taken_for_a_stray_one(clock: FixedClock) -> None:
    now = clock()
    red = cistatus.Run(901, "ci.yml", "completed", "failure", now, "workflow_dispatch")
    assert cistatus.of_runs(_head(other_start=now), [red]) is None
    found = cistatus.of_runs(_head(other_start=now, earlier_start=now), [red])
    assert found == Entry("failure", "failed: ci.yml", _run_url(901), 901)


def _behind_row(kept: Entry, *starts: Any) -> list[Any]:
    """A row of `cistatus.BEHIND`: `starts` are when the head's own start ran, when that of another head did, with its
    outcomes, and the workflows that ran on that other head."""
    row = [ORG, uuid7(), 7, REPO, HEAD, ["ci.yml"], MIRROR_ID, "invented-org", kept.state, kept.description, kept.url]
    return [*row, kept.run_id, 0, None, None, 7, *starts, "check_run", None]


def test_a_head_left_behind_leaves_out_what_it_left_out_while_it_was_open(clock: FixedClock) -> None:
    """Red before: once the pull request ended, the refused run of the head before turned the entry red."""
    now = clock()
    waits, sent = Entry("pending", UNLED, PAGE_URL), ["claimed", "done"]
    red = cistatus.Run(901, "ci.yml", "completed", "failure", now + timedelta(seconds=3), "workflow_dispatch")
    failed = Entry("failure", "failed: ci.yml", _run_url(901), 901)

    def shown(kept: Entry, *starts: Any, runs: tuple[cistatus.Run, ...] = (red,)) -> Entry | None:
        head = cistatus._left(_behind_row(kept, *starts))
        assert head is not None
        return cistatus.desired(head, runs, now, PAGE_URL)

    assert shown(waits, None, now, sent, []) == Entry("error", cistatus.UNRUN, PAGE_URL)
    ended = Entry("error", cistatus.UNRUN, PAGE_URL)
    assert shown(ended, None, now, sent, []) == ended
    # its own start explains the run, the other one ran on its own head, or it surely started none
    assert shown(waits, now, now, sent, []) == failed
    assert shown(waits, None, now, sent, [FLOW]) == failed
    assert shown(waits, None, now, ["claimed", "refused:github_422"], []) == failed
    assert shown(waits, None, None, None, []) == failed
    # an entry that links the run of the other head ends, and one whose run the mirror lost stays as it is
    runs = Entry("pending", "runs", _run_url(901), 901)
    assert shown(runs, None, now, sent, []) == ended
    assert shown(runs, None, now, sent, [], runs=()) is None
    assert shown(runs, None, now, sent, [], runs=(dataclasses.replace(red, id=902),)) is None


@pytest.mark.parametrize("ran", [False, True])
def test_a_start_of_the_head_before_says_nothing_about_a_pull_request_that_ended(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, ran: bool
) -> None:
    """Sent for `HEAD`, it runs on `NEXT` and is refused there, before or after the entry ended without a run."""
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    if ran:
        _run(owner, 901, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    _pass(hub_pool, now, writer)
    _ended(owner, now)
    late = now + cistatus.NO_RUN
    _pass(hub_pool, late, writer)
    _run(owner, 901, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    assert _pass(hub_pool, late, writer) == {}
    ended = Entry("error", cistatus.UNRUN, PAGE_URL)
    assert writer.posts == [(NEXT, Entry("pending", UNLED, PAGE_URL)), (NEXT, ended)]
    # a run of its own start counts, also when that start is known only now
    _started(owner, repo, now, "claimed", "done", head=NEXT)
    _pass(hub_pool, late, writer)
    assert writer.posts[-1] == (NEXT, Entry("failure", "failed: ci.yml", _run_url(901), 901))


def test_a_head_pushed_over_while_its_run_goes_ends_with_that_run_alone(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The run of `HEAD`'s start lands on `NEXT` after a run by hand there; a third head's start changes nothing."""
    now, writer, third = clock(), Posting(), "3" * 40
    _started(owner, repo, now, "claimed", "done")
    _push(owner, repo, NEXT)
    _run(owner, 901, "in_progress", now - timedelta(minutes=1), head=NEXT)
    _run(owner, 902, "completed", now + timedelta(seconds=3), conclusion="failure", head=NEXT)
    _pass(hub_pool, now, writer)
    assert writer.posts == [(NEXT, Entry("pending", "runs", _run_url(901), 901))]
    _push(owner, repo, third)
    _started(owner, repo, now + timedelta(minutes=5), "claimed", "done", head=third)
    _run(owner, 901, "completed", now - timedelta(minutes=1), conclusion="cancelled", head=NEXT)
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
        row = _behind_row(Entry("error", cistatus.UNRUN, PAGE_URL), None, None, None, [])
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
    assert [(sha, entry.state, entry.run_id) for sha, entry in writer.posts] == [(NEXT, "pending", None)]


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
    failed, waits = Entry("failure", "failed: ci.yml", _run_url(901), 901), Entry("pending", UNLED, PAGE_URL)
    assert writer.posts == [(NEXT, failed if shows else waits)]


def test_a_run_by_hand_right_after_a_start_that_ran_on_its_own_head_shows(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Posting()
    _started(owner, repo, now, "claimed", "done")
    _run(owner, 901, "completed", now + timedelta(seconds=2), conclusion="failure")
    _push(owner, repo, NEXT)
    _run(owner, 902, "in_progress", now + timedelta(seconds=40), head=NEXT)
    _pass(hub_pool, now, writer)
    assert writer.posts == [(NEXT, Entry("pending", "runs", _run_url(902), 902))]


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


def test_the_rate_limit_ends_the_pass_and_keeps_nothing(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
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
    assert owner.execute("SELECT count(*) FROM hub.core_head_light").fetchone() == (0,)
    monkeypatch.setattr(cistatus, "POSTS", 1)
    assert _pass(hub_pool, clock(), writer) == {"done": 1, "later": 1}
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
        (Entry("success", "passed", _run_url(901), 901), "completed", "success"),
        (Entry("failure", "failed: ci.yml", _run_url(901), 901), "completed", "failure"),
        (Entry("error", cistatus.UNRUN, PAGE_URL), "completed", "cancelled"),
    ],
)
def test_only_an_entry_that_runs_is_in_progress(entry: Entry, status: str, conclusion: str | None) -> None:
    body = entry.body(HEAD)
    assert (body["status"], body.get("conclusion")) == (status, conclusion)
    assert display.refusal("POST", body, frozenset({"agent/approval"})) is None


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
    _run(owner, 901, "in_progress", now)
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
