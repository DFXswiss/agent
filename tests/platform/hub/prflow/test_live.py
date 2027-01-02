"""U-HUB-prflow live (ADR-1661 step 5; `agent_hub.prflow.live`): the hub carries out its recorded GitHub writes.

The writer over the hub's write installation (`GitHubWriter`) is tested against a fake call for every kind of write;
the job's pass against a real PostgreSQL with a fake writer and a fake assessor: at most once per intent (claimed
before the call, never again after a failure behind it), revalidated against the reader's newest row and the
assessment of the head, refusals and errors recorded, nothing while the writer is unavailable or a switch is off, a
key another process holds left alone; the same pass under different organization permissions (`OrgWriters`), with
the cross-organization denials. The writer never reads GitHub (E-93): it writes what the kept data named (`_filled`),
which each kind waits for (`deferred`); which runs that is, is tested in `test_runs.py` and
`tests/platform/hub/ghmirror/test_runs.py`."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.ghmirror import runs as mirror_runs
from agent_hub.mergepolicy import inputs
from agent_hub.prflow import jobs, live, plan, store
from agent_hub.prflow.live import GitHubWriter, OrgWriters, Unconfigured, Write, WriteRefused, state_of
from agent_hub.prflow.plan import Assessment
from agent_hub.prflow.routes import Chain
from tests.platform.hub.conftest import FixedClock, HubDatabase

REPO = "invented-org/invented-core"
HEAD = "a" * 40
NEXT = "b" * 40
NODE = "PR_node"
"""The node ID the central reader keeps for the seeded pull request (`hub.core_pull.node_id`)."""
ORG = UUID("01930000-0000-7000-8000-000000000004")
OTHER_ORG = UUID("01930000-0000-7000-8000-000000000005")
RESTING_ORG = UUID("01930000-0000-7000-8000-000000000006")
"""Two more organizations: each organization's own writer decides where the hub writes for it."""
ALLOWED_AT = datetime.fromisoformat("2026-12-31T10:00:00+00:00")
"""The times of a build of the kept facts (`live._kept_runs`)."""
Pool = ConnectionPool[psycopg.Connection[Any]]


class Fake:
    """A call of the write installation that answers from a table and keeps every call."""

    def __init__(self, answers: Mapping[tuple[str, str], tuple[int, Any]] | None = None) -> None:
        self.answers = dict(answers or {})
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        found = self.answers.get((method, path))
        return (200, {}) if found is None else found


def _write(kind: str, **detail: Any) -> Write:
    return Write(REPO, 7, "feature", HEAD, kind, detail, base="develop")


def _posts(fake: Fake) -> list[str]:
    return [path for method, path, _ in fake.calls if method == "POST"]


@pytest.mark.parametrize(
    ("explanation", "state"),
    [
        ("merge_allowed", "success"),
        ("ready_allowed", "success"),
        ("release_needs_person", "success"),
        ("held:draft_hold:person", "failure"),
        ("review1_defects", "failure"),
        ("light_failed", "failure"),
        ("not_a_route_of_the_chain", "failure"),
        ("conflict", "failure"),
        ("review1_missing", "pending"),
        ("waits_for", "pending"),
        ("earlier_open", "pending"),
        ("assessment_pending", "pending"),
    ],
)
def test_the_status_state_of_an_explanation(explanation: str, state: str) -> None:
    assert state_of(explanation) == state


@pytest.mark.parametrize(
    ("explanation", "public"),
    [
        ("review1_missing", "review1_missing"),
        ("merge_allowed", "merge_allowed"),
        ("earlier_open", "earlier_open"),
        # internal: who holds, who waits and whose account it is stay on agent.dfx.swiss
        ("held:draft_hold:held", "not_merged_yet"),
        ("waits_for", "not_merged_yet"),
        ("not_admin", "not_merged_yet"),
        ("release_needs_person", "not_merged_yet"),
    ],
)
def test_a_status_is_posted_on_the_head_as_success_with_its_explanation(explanation: str, public: str) -> None:
    """Until part 6 retires the guard, every reader counts a commit status as a check: the hub posts `agent/hub` only
    as `success` and explains in the description, so it never holds a pull request."""
    fake = Fake()
    GitHubWriter(fake, {}).write(_write("status", description=explanation))
    assert fake.calls == [
        (
            "POST",
            f"/repos/{REPO}/statuses/{HEAD}",
            {"state": "success", "context": "agent/hub", "description": public},
        )
    ]


@pytest.mark.parametrize(
    ("kind", "mutation"), [("ready", "markPullRequestReadyForReview"), ("draft_hold", "convertPullRequestToDraft")]
)
def test_ready_and_draft_go_through_the_kept_node_of_the_pull_request(kind: str, mutation: str) -> None:
    fake = Fake()
    GitHubWriter(fake, {}).write(_write(kind, node_id=NODE))
    [(method, path, body)] = fake.calls  # the write alone: no read of the node ID
    assert (method, path, body["variables"]) == ("POST", "/graphql", {"id": NODE})
    assert mutation in body["query"]


@pytest.mark.parametrize("node", [None, "", "PR node", 7])
def test_a_lifecycle_write_without_a_node_id_sends_nothing(node: Any) -> None:
    fake = Fake()
    with pytest.raises(WriteRefused, match="no_node_id"):
        GitHubWriter(fake, {}).write(_write("ready", node_id=node))
    assert fake.calls == []


def test_a_graphql_error_is_refused() -> None:
    errors = Fake({("POST", "/graphql"): (200, {"errors": [1]})})
    with pytest.raises(WriteRefused, match="graphql_error"):
        GitHubWriter(errors, {}).write(_write("ready", node_id=NODE))


@pytest.mark.parametrize("kind", ["ci_rerun", "ci_recover"])
def test_the_agent_writer_refuses_preexisting_retry_intents(kind: str) -> None:
    fake = Fake()
    repo = "DFXswiss/Agent"
    writer = GitHubWriter(fake, {repo: ["platform-pr-check.yml"]})
    with pytest.raises(WriteRefused, match="manual_retry"):
        writer.write(dataclasses.replace(_write(kind), repo=repo))
    assert not fake.calls
    writer.write(dataclasses.replace(_write("ci_dispatch"), repo=repo))
    path = f"/repos/{repo}/actions/workflows/platform-pr-check.yml/dispatches"
    assert _posts(fake) == [path]
    # the one retry that is the hub's: the second start of a run that only its time limit ended (`plan.TIME_LIMIT`)
    # and the start of a head without a run, which is no retry (`plan.NO_RUN`)
    limited = dataclasses.replace(_write(kind, reason="time_limit"), repo=repo)
    lost = dataclasses.replace(_write(kind, no_run="true", records="true"), repo=repo)
    if kind == "ci_recover":
        writer.write(limited)
        writer.write(lost)
        assert _posts(fake) == [path] * 3
    else:
        for write in (limited, lost):
            with pytest.raises(WriteRefused, match="manual_retry"):
                writer.write(write)


def test_a_recovery_needs_facts_that_prove_what_it_was_planned_on() -> None:
    """One recorded before the intent kept that time needs the time of its record; no other write asks for a proof."""
    at, second = datetime.fromisoformat("2026-12-31T10:00:00.123456+00:00"), timedelta(seconds=1)
    recorded = at + timedelta(minutes=5)
    marks = {"records": "true", plan.NO_RUN: "true"}

    def proves(until: datetime | None, detail: dict[str, str], kind: str = "ci_recover") -> bool:
        row = (ORG, ORG, 7, HEAD, kind, "k", detail, recorded)
        return live._proves(dataclasses.replace(ALLOWING, proven_at=until), row)

    for needed, detail in ((at, {**marks, plan.PROVEN: at.isoformat()}), (recorded, marks)):
        found = [proves(until, detail) for until in (None, needed - second, needed, needed + second)]
        assert found == [False, False, True, True]
    assert proves(None, {"records": "true"})
    assert proves(None, {"records": "true", "reason": plan.TIME_LIMIT})
    further = {"records": "true", "reason": plan.TIME_LIMIT, plan.PROVEN: at.isoformat()}
    assert [proves(until, further) for until in (None, at - second, at)] == [False, False, True]
    assert proves(None, {"records": "true"}, "ci_dispatch")


@pytest.mark.parametrize("known", [True, False], ids=["after the start before it", "without one"])
def test_a_further_second_start_needs_facts_that_prove_the_whole_wait(
    monkeypatch: pytest.MonkeyPatch, known: bool
) -> None:
    """Whatever time the intent names: until `plan.CI_WAIT_SECONDS` after the start before it, and until the time of its
    record where no start before it is found. No other start asks for it."""
    at, second = datetime.fromisoformat("2026-12-31T10:00:00+00:00"), timedelta(seconds=1)
    recorded = at + timedelta(minutes=12)
    needed = at + timedelta(seconds=plan.CI_WAIT_SECONDS) if known else recorded
    done = SimpleNamespace(restarted_at=at if known else None)
    monkeypatch.setattr(store, "read_done", lambda *_args, **_named: done)
    pull: Any = None

    def waited(until: datetime | None, **detail: str) -> bool:
        row = (ORG, ORG, 7, HEAD, "ci_recover", "k", {"records": "true", **detail}, recorded)
        return live._waited_out(None, pull, row, dataclasses.replace(ALLOWING, proven_at=until))

    named = {"reason": plan.TIME_LIMIT, plan.PROVEN: (at + timedelta(minutes=2)).isoformat()}
    assert [waited(until, **named) for until in (None, needed - second, needed)] == [False, False, True]
    assert waited(None, reason=plan.TIME_LIMIT)
    assert waited(None, **{plan.NO_RUN: "true", plan.PROVEN: at.isoformat()})


@pytest.mark.parametrize("further", [False, True], ids=["the second start", "the further one"])
@pytest.mark.parametrize(
    "kept",
    [None, (None, ALLOWED_AT, ALLOWED_AT), (["passed"], ALLOWED_AT, ALLOWED_AT), ("passed", ALLOWED_AT, ALLOWED_AT)],
    ids=["no facts", "null", "a list", "a text"],
)
def test_without_kept_details_a_second_start_leaves_no_workflow_out(
    kept: tuple[Any, ...] | None, further: bool
) -> None:
    """No facts of the head, or ones whose details are null or no mapping, name no workflow that passed, runs or had its
    second run."""
    assert live._kept_going(kept, further=further) == ()


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover", "ci_rerun", "ci_approve"])
def test_no_workflow_of_a_repository_whose_light_checks_the_platform_runs_is_started(kind: str) -> None:
    """DFXswiss/backend (`light.PLATFORM`): its light checks are the CI controller's own, and no runner takes its
    GitHub jobs, so the writer starts, re-runs or approves none of its runs, also with a list of them and for an intent
    recorded before (Review 2 of #5132: an approval planned before the planner stopped to); it sends nothing."""
    fake = Fake()
    repo = "DFXswiss/Backend"
    writer = GitHubWriter(fake, {repo: ["api-pr.yaml"]})
    with pytest.raises(WriteRefused, match=f"^{live.PLATFORM_CI}$"):
        writer.write(dataclasses.replace(_write(kind), repo=repo, runs=(3,)))
    assert not fake.calls


VERBS = {"ci_cancel": "cancel", "ci_rerun": "rerun-failed-jobs", "ci_approve": "approve"}


@pytest.mark.parametrize("kind", sorted(VERBS))
def test_a_write_of_runs_posts_exactly_the_runs_it_names_and_reads_nothing(kind: str) -> None:
    fake = Fake()
    GitHubWriter(fake, {}).write(dataclasses.replace(_write(kind), runs=(3, 6)))
    assert fake.calls == [("POST", f"/repos/{REPO}/actions/runs/{ident}/{VERBS[kind]}", None) for ident in (3, 6)]
    nothing = Fake()
    GitHubWriter(nothing, {}).write(_write(kind))
    assert nothing.calls == []


def test_a_refusal_never_stops_the_other_runs_and_an_ended_run_is_done() -> None:
    write = dataclasses.replace(_write("ci_cancel"), runs=(1, 2, 3, 4))
    cancel = f"/repos/{REPO}/actions/runs/{{}}/cancel"
    fake = Fake(
        {
            ("POST", cancel.format(1)): (409, {}),
            ("POST", cancel.format(2)): (403, {}),
            ("POST", cancel.format(3)): (500, {}),
        }
    )
    with pytest.raises(WriteRefused, match="github_500"):  # the one that passes by itself names the write
        GitHubWriter(fake, {}).write(write)
    assert _posts(fake) == [cancel.format(index) for index in (1, 2, 3, 4)]
    ended = Fake({("POST", cancel.format(1)): (409, {})})
    GitHubWriter(ended, {}).write(write)  # a run that already ended needs nothing more
    files = {REPO: ["pr-check.yml", "static.yml"]}
    dispatch = f"/repos/{REPO}/actions/workflows/{{}}/dispatches"
    refusing = Fake({("POST", dispatch.format("pr-check.yml")): (422, {})})
    with pytest.raises(WriteRefused, match="github_422"):
        GitHubWriter(refusing, files).write(_write("ci_dispatch"))
    assert _posts(refusing) == [dispatch.format("pr-check.yml"), dispatch.format("static.yml")]


def _calls(*answers: Any) -> tuple[list[str], live.Call]:
    """A call that answers or raises `answers` in their order and keeps the paths."""
    asked: list[str] = []
    left = iter(answers)

    def call(_method: str, path: str, _body: Mapping[str, Any] | None) -> tuple[int, Any]:
        asked.append(path)
        found = next(left)
        if isinstance(found, WriteRefused):
            raise found
        return found, {}

    return asked, call


@pytest.mark.parametrize(
    ("answers", "sent", "code", "unsent", "limited", "passes"),
    [
        ((WriteRefused("timeout"), 201, 403), 3, "timeout", False, False, True),
        ((WriteRefused("timeout", unsent=True), 201, 201), 3, "timeout", False, False, True),  # two of three were sent
        ((WriteRefused("timeout", unsent=True),) * 3, 3, "timeout", True, False, True),
        ((WriteRefused("throttled", unsent=True, limited=True),), 1, "throttled", True, True, True),
        ((201, WriteRefused("throttled", unsent=True, limited=True)), 2, "throttled", False, True, True),
        # what passes names the write, also after a refusal that does not: the run behind it is reached later
        ((403, WriteRefused("github_429", limited=True)), 2, "github_429", False, True, True),
        ((403, 502, 201), 3, "github_502", False, False, True),
        ((403, 201, 422), 3, "github_403", False, False, False),
        ((WriteRefused("not_granted"), 201, 201), 3, "not_granted", False, False, False),
    ],
)
def test_a_post_the_provider_refuses_never_stops_the_others_and_only_a_rate_limit_does(
    answers: tuple[Any, ...], sent: int, code: str, *, unsent: bool, limited: bool, passes: bool
) -> None:
    asked, call = _calls(*answers)
    with pytest.raises(WriteRefused, match=f"^{code}$") as raised:
        GitHubWriter(call, {}).write(dataclasses.replace(_write("ci_cancel"), runs=(1, 2, 3)))
    assert (len(asked), raised.value.unsent, raised.value.limited) == (sent, unsent, limited)
    assert raised.value.passes is passes
    assert raised.value.partly is (passes and not unsent)


QUOTA = WriteRefused("github_403", limited=True, declined=True)


@pytest.mark.parametrize(
    ("answers", "code", "declined"),
    [
        ((QUOTA,), "github_403", True),
        ((WriteRefused("timeout", unsent=True), QUOTA), "github_403", True),
        ((201, QUOTA), "github_403", False),  # one workflow started
        ((422, QUOTA), "github_403", False),
        ((WriteRefused("timeout"), QUOTA), "timeout", False),  # one may have started
        ((403, 403), "github_403", False),  # a missing permission
    ],
)
def test_a_start_is_declined_only_where_no_workflow_can_have_started(
    answers: tuple[Any, ...], code: str, *, declined: bool
) -> None:
    _asked, call = _calls(*answers)
    with pytest.raises(WriteRefused, match=f"^{code}$") as raised:
        GitHubWriter(call, {REPO: ("pr-check.yml", "static.yml")}).write(_write("ci_dispatch"))
    assert (raised.value.declined, raised.value.unsent) == (declined, False)


@pytest.mark.parametrize(
    ("refusal", "passes"),
    [
        *((WriteRefused(code), True) for code in sorted(live.PASSING)),
        (WriteRefused("github_500"), True),
        (WriteRefused("github_504"), True),
        (WriteRefused("github_403", limited=True), True),  # GitHub's secondary limit
        (WriteRefused("run_starter", partly=True), True),
        *((WriteRefused(code), False) for code in ("github_403", "github_404", "github_422", "graphql_error")),
        *((WriteRefused(code), False) for code in ("not_granted", "manual_retry", live.PLATFORM_CI, live.NO_LIGHT)),
    ],
)
def test_which_refusals_pass_by_themselves(refusal: WriteRefused, *, passes: bool) -> None:
    assert refusal.passes is passes


def test_a_start_leaves_out_the_workflows_that_begun_and_is_paced_without_them() -> None:
    files = ("pr-check.yml", "static.yml")
    write = dataclasses.replace(_write("ci_dispatch"), workflows=files, begun=("pr-check.yml",))
    fake = Fake()
    GitHubWriter(fake, {REPO: files}).write(write)
    assert _posts(fake) == [f"/repos/{REPO}/actions/workflows/static.yml/dispatches"]
    assert live.requests_of(write) == 1
    nothing = Fake()
    GitHubWriter(nothing, {REPO: files}).write(dataclasses.replace(write, begun=files))
    assert nothing.calls == []


def test_an_approval_names_why_a_held_run_was_left_out_after_the_proven_ones() -> None:
    fake = Fake()
    with pytest.raises(WriteRefused, match="base_history"):
        GitHubWriter(fake, {}).write(dataclasses.replace(_write("ci_approve"), runs=(1,), unproven="base_history"))
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/1/approve"]


def test_a_403_to_an_approval_stays_a_refusal_and_nothing_is_read_after_it() -> None:
    """Next to the guard and the approval gate: GitHub answers `403` to a run another approver released meanwhile."""
    path = f"/repos/{REPO}/actions/runs/1/approve"
    released = Fake({("POST", path): (403, {})})
    with pytest.raises(WriteRefused, match="github_403"):
        GitHubWriter(released, {}).write(dataclasses.replace(_write("ci_approve"), runs=(1,)))
    assert released.calls == [("POST", path, None)]


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
def test_a_dispatch_starts_the_named_light_workflows_for_the_head(kind: str) -> None:
    fake = Fake()
    GitHubWriter(fake, {"Invented-Org/Invented-Core": ["pr-check.yml", "static.yml"]}).write(_write(kind))
    body = {"ref": "feature", "inputs": {"head": HEAD, "pr": "7"}}
    assert fake.calls == [
        ("POST", f"/repos/{REPO}/actions/workflows/pr-check.yml/dispatches", body),
        ("POST", f"/repos/{REPO}/actions/workflows/static.yml/dispatches", body),
    ]
    with pytest.raises(WriteRefused, match="no_light_workflows"):
        GitHubWriter(Fake(), {}).write(_write(kind))


def test_a_refusal_of_github_and_an_unknown_kind_are_refused() -> None:
    refusing = Fake({("POST", f"/repos/{REPO}/statuses/{HEAD}"): (403, {})})
    with pytest.raises(WriteRefused, match="github_403"):
        GitHubWriter(refusing, {}).write(_write("status", description="x"))
    with pytest.raises(WriteRefused, match="unknown_kind"):
        GitHubWriter(Fake(), {}).write(_write("merge_request"))
    assert GitHubWriter(Fake(), {}).available()


def test_the_shipped_writer_writes_for_no_organization() -> None:
    """Access is each organization's decision: until the hub's start registers an organization's writer, the shipped
    writer writes for none, in every environment."""
    writer = live.WRITER[0]
    assert isinstance(writer, OrgWriters)
    assert not writer.available()
    assert writer.writer_of(ORG) is None
    with pytest.raises(WriteRefused, match="org_not_authorized"):
        writer.write(dataclasses.replace(_write("status"), org=ORG))
    with pytest.raises(WriteRefused, match="unconfigured"):
        Unconfigured().write(_write("status"))
    assert not Unconfigured().available()


def test_a_write_goes_only_to_the_writer_of_its_own_organization() -> None:
    ours, theirs, resting = Recording(), Recording(), Unconfigured()
    writers = OrgWriters({ORG: ours, OTHER_ORG: theirs, RESTING_ORG: resting})
    writers.write(dataclasses.replace(_write("status"), org=ORG))
    assert (len(ours.writes), theirs.writes) == (1, [])
    # no organization, an unknown one and one whose writer is not available are refused before any call
    for org in (None, UUID(int=1), RESTING_ORG):
        with pytest.raises(WriteRefused, match="org_not_authorized"):
            writers.write(dataclasses.replace(_write("status"), org=org))
    assert (len(ours.writes), theirs.writes) == (1, [])
    assert [writers.writer_of(org) for org in (ORG, OTHER_ORG, RESTING_ORG)] == [ours, theirs, None]


class Recording:
    """A fake writer that keeps every write and refuses or fails by kind; `then` runs after each write it kept."""

    def __init__(self, refuse: str = "", fail: str = "", then: Any = None) -> None:
        self.writes: list[Write] = []
        self.refuse = refuse
        self.fail = fail
        self.then = then

    def available(self) -> bool:
        return True

    def write(self, write: Write) -> None:
        if write.kind == self.refuse:
            raise WriteRefused("not_now")
        if write.kind == self.fail:
            raise RuntimeError("the call broke")
        self.writes.append(write)
        if self.then is not None:
            self.then()


ALLOWING = Assessment(
    head_sha=HEAD,
    review1="clean",
    review2="clean",
    light="missing",
    ready_allowed=True,
    merge_allowed=False,
    holds=("draft_hold:held",),
)
"""An assessment that allows a start of the light checks and would send a pull request out of draft back."""
RED = dataclasses.replace(ALLOWING, light="failed", holds=(), light_reruns=(1, 2, 3))
"""One that allows a re-run of every run a test keeps (`_kept`)."""
RELEASING = dataclasses.replace(ALLOWING, fork_approval_allowed=True, holds=())
"""One that allows the approval of a fork's held runs."""


class Assessing:
    """A fake assessor that answers `assessment` (for the head it names, or for the pull request's head) or fails."""

    def __init__(self, assessment: Assessment | None = ALLOWING, *, own_head: bool = True, fail: bool = False) -> None:
        self.assessment = assessment
        self.own_head = own_head
        self.fail = fail
        self.asked = 0

    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        self.asked += 1
        if self.fail:
            connection.execute("SELECT 1 / 0")
        if self.assessment is None or not self.own_head:
            return self.assessment
        return dataclasses.replace(self.assessment, head_sha=pull.view.head_sha)


def _seed(
    owner: psycopg.Connection[Any],
    *,
    state: str = "open",
    head: str = HEAD,
    name: str = REPO,
    org: UUID = ORG,
    draft: bool = True,
) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        (repo, org, name),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, node_id) VALUES (%s, %s,"
        " %s, 7, 'Invented change', 'dev-one', %s, %s, 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile', %s)",
        (uuid7(), org, repo, draft, state, head, NODE),
    )
    return repo


def _intent(
    owner: psycopg.Connection[Any],
    repo: UUID,
    kind: str,
    at: datetime,
    *,
    head: str = HEAD,
    mode: str = "live",
    org: UUID = ORG,
    reason: str | None = None,
    records: bool = False,
    cycle: str | None = None,
) -> str:
    key = UUID(str(uuid7())).hex * 2
    marks = {"reason": reason, "records": "true" if records else None, "cycle": cycle}
    detail = {"description": "review1_missing", **{name: mark for name, mark in marks.items() if mark is not None}}
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
        " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, %s)",
        (uuid7(), org, repo, head, kind, key, mode, json.dumps(detail), at),
    )
    return key


EARLIER = timedelta(seconds=live.GATE_SECONDS)
"""How long ago an unmarked `ci_dispatch` was recorded that no longer waits for the CI gate (`live._gated`)."""


def _kept(monkeypatch: pytest.MonkeyPatch, *runs: mirror_runs.Run, **changes: Any) -> None:
    """What the mirror answers of the seeded pull request and the runs of its head (`ghmirror.runs.pull_runs`)."""
    found = mirror_runs.PullRuns(
        repository_id=70,
        state="open",
        head_ref="feature",
        head_sha=HEAD,
        head_repository_id=80,
        base_ref="develop",
        base_sha="c" * 40,
        created_at=RUN_AT - timedelta(hours=1),
        changed_at=None,
        shared=False,
        beside=False,
        past=False,
        runs=runs,
    )._replace(**changes)
    monkeypatch.setattr(mirror_runs, "pull_runs", lambda *_args, **_kwargs: found)


RUN_AT = datetime.fromisoformat("2026-11-21T10:00:00+00:00")


def _run(ident: int, status: str, conclusion: str | None = None, **changes: Any) -> mirror_runs.Run:
    """A run of the head of the seeded pull request's fork, linked to it, as the mirror keeps it."""
    return mirror_runs.Run(
        id=ident,
        attempt=1,
        workflow_file=".github/workflows/pr-check.yml",
        status=status,
        conclusion=conclusion,
        linked_numbers=(7,),
        created_at=RUN_AT,
        event="pull_request",
        head_branch="feature",
        head_repository_id=80,
        linked_head_sha=HEAD,
        linked_base_sha="c" * 40,
    )._replace(**changes)


def _trusted(owner: psycopg.Connection[Any], repo: UUID, *files: str) -> None:
    """The light workflows the repository's trusted file names, as kept with the facts (`dispatch._TRUSTED`)."""
    paths = [f".github/workflows/{name}" for name in files]
    named = {inputs.KEY: {"config": {"lifecycle": {inputs.LIGHT_WORKFLOWS: paths}}}}
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now(), now())",
        (repo, ORG, HEAD, json.dumps({"heavy_rows_v2": "success", **named})),
    )


def _runs(owner: psycopg.Connection[Any]) -> dict[str, str]:
    """The outcome of every intent that has one."""
    rows = owner.execute("SELECT key, outcome FROM hub.core_pull_intent_run WHERE outcome <> 'claimed'")
    return {str(row[0]): str(row[1]) for row in rows}


def _org(writer: live.Writer) -> OrgWriters:
    """`writer` as the registered writer of `ORG`, the organization of every seeded pull request."""
    return OrgWriters({ORG: writer})


def _claims(owner: psycopg.Connection[Any]) -> set[str]:
    rows = owner.execute("SELECT key FROM hub.core_pull_intent_run WHERE outcome = 'claimed'")
    return {str(row[0]) for row in rows}


def test_a_pass_carries_out_each_write_once(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    status = _intent(owner, repo, "status", clock())
    start = _intent(owner, repo, "ci_recover", clock())
    ready = _intent(owner, repo, "ready", clock())  # recorded `live` by an older hub: `prflow.ready` alone writes one
    review = _intent(owner, repo, "review_1", clock())
    old = _intent(owner, repo, "status", clock() - live.LIVE_WINDOW - timedelta(minutes=1))
    shadow = _intent(owner, repo, "status", clock() - timedelta(minutes=1), mode="shadow")
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 2}
    assert [write.kind for write in writer.writes] == ["ci_recover", "status"]  # the status goes last
    assert _runs(owner) == {status: "done", start: "done"}
    assert _claims(owner) == {status, start}  # each claimed before its call
    assert ready not in _runs(owner)
    assert review not in _runs(owner)
    assert old not in _runs(owner)
    assert shadow not in _runs(owner)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {}
    assert len(writer.writes) == 2


def test_a_write_whose_outcome_could_not_be_recorded_is_never_written_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """The GitHub call happened, then the transaction of its outcome failed (the database refused the insert): the
    claim committed before the call keeps the write from being repeated by every later pass of the window, and counts
    as carried out at its time."""
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    key = _intent(owner, repo, "ci_dispatch", clock() - EARLIER)
    table = sql.SQL("hub.core_pull_intent_run")
    role = sql.Identifier(migrated_db.writer_role)

    def refuse_the_outcome() -> None:
        owner.execute(sql.SQL("REVOKE INSERT ON {} FROM {}").format(table, role))

    writer = Recording(then=refuse_the_outcome)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"error": 1}
    assert [write.kind for write in writer.writes] == ["ci_dispatch"]
    assert (_claims(owner), _runs(owner)) == ({key}, {})
    owner.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(table, role))
    writer.then = None
    last = live.LIVE_WINDOW - EARLIER - timedelta(seconds=1)
    for later in (clock(), clock() + timedelta(seconds=30), clock() + last):
        assert live.run_pass(hub_pool, later, _org(writer), Assessing()) == {}
    assert len(writer.writes) == 1
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert store.read_done(owner, pull, clock()).dispatched_at == clock()


def test_a_moved_or_closed_pull_request_makes_its_writes_stale_but_cancels_its_old_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner, head=NEXT)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch, _run(1, "in_progress"), _run(2, "completed", "success"), _run(3, "queued"), head_sha=NEXT)
    status = _intent(owner, repo, "status", clock())
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1, "stale": 1}
    assert _runs(owner) == {status: "stale", cancel: "done"}
    assert [write.runs for write in writer.writes] == [(1, 3)]
    assert _claims(owner) == {cancel}  # a stale intent is recorded without a claim
    closed = _seed(owner, state="closed", name="invented-org/closed")
    ended = _intent(owner, closed, "status", clock())
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 1}
    assert _runs(owner)[ended] == "stale"


def test_a_cancellation_of_the_head_the_open_pull_request_is_at_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `ci_cancel` made for a head the pull request left never cancels the runs once the branch is back at it."""
    repo = _seed(owner)
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({cancel: "stale"}, [])


@pytest.mark.parametrize(
    ("kind", "refusing"),
    [
        ("ci_dispatch", dataclasses.replace(ALLOWING, review1="defects")),
        ("ci_dispatch", dataclasses.replace(ALLOWING, light="pending")),
        ("ci_recover", dataclasses.replace(ALLOWING, review1="defects")),
        ("ci_recover", dataclasses.replace(ALLOWING, light="passed")),
        ("ci_rerun", dataclasses.replace(RED, light="missing")),
        ("ci_rerun", dataclasses.replace(RED, light="passed")),
        ("ci_rerun", dataclasses.replace(RED, light_rerunnable=False)),
        ("ci_rerun", dataclasses.replace(RED, review1="missing")),
        ("ci_rerun", dataclasses.replace(RED, review1="defects")),
        ("ci_rerun", dataclasses.replace(RED, holds=("draft_hold:held",))),
        ("ci_approve", dataclasses.replace(RELEASING, fork_approval_allowed=False)),
        ("ci_approve", dataclasses.replace(RELEASING, holds=("draft_hold:held",))),
    ],
)
def test_a_write_the_assessment_no_longer_allows_is_stale(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    kind: str,
    refusing: Assessment,
) -> None:
    """The assessment moved since the plan (a person held the head, a Review 1 found defects, the light checks came, a
    re-run turned green): the write it was decided on is not made, although the mirror has a run for it."""
    repo = _seed(owner, draft=False)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch, _run(1, "completed", "action_required" if kind == "ci_approve" else "failure"))
    key = _intent(owner, repo, kind, clock() - EARLIER)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(refusing)) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({key: "stale"}, [])


def test_a_rerun_the_assessment_still_allows_is_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    heavy = _run(2, "completed", "failure", workflow_file=".github/workflows/heavy-suite.yml")
    _kept(monkeypatch, _run(1, "completed", "failure"), heavy, _run(3, "completed", "failure", attempt=2))
    key = _intent(owner, repo, "ci_rerun", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(RED)) == {"done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({key: "done"}, ["ci_rerun"])
    assert writer.writes[0].runs == (1,)  # neither a heavy suite nor a run someone re-ran already


def test_an_approval_the_assessment_still_allows_is_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `ci_approve` is rechecked on the fresh assessment right before the approval (`RECHECK`)."""
    repo = _seed(owner)
    _kept(monkeypatch, _run(1, "completed", "action_required"), _run(2, "completed", "success"))
    key = _intent(owner, repo, "ci_approve", clock())
    writer = Recording()
    assessor = Assessing(RELEASING)
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({key: "done"}, ["ci_approve"])
    assert assessor.asked == 1
    assert (writer.writes[0].runs, writer.writes[0].unproven) == ((1,), None)
    assert writer.writes[0].base == "develop"  # the base of the reader's row the assessment was made for


def test_a_recovery_the_assessment_still_allows_is_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `ci_recover` is rechecked like the dispatch it repeats: a clean Review 1 and still no light check run."""
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    key = _intent(owner, repo, "ci_recover", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({key: "done"}, ["ci_recover"])


LIMITED = dataclasses.replace(ALLOWING, light="failed", light_timed_out=True)


def _led(owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The pull request's responsible task is of a workgroup whose setting is on: the hub leads it (`store.Pull.leads`),
    as it did when it planned the second start after a time limit (`plan.TIME_LIMIT`)."""
    task, wg = uuid7(), uuid7()
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        (task, ORG, wg, uuid7(), now, now, now),
    )
    owner.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE repo_id = %s", (task, repo))
    owner.execute(
        "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, true, %s, %s)",
        (wg, ORG, uuid7(), now),
    )


@pytest.mark.parametrize(("assessment", "sent"), [(LIMITED, "time_limit"), (ALLOWING, None)], ids=["limited", "lost"])
def test_the_second_start_after_a_time_limit_and_the_recovery_of_a_lost_start_never_both_go_out(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, assessment: Assessment, sent: str | None
) -> None:
    """Both wait for one head of a pull request the hub leads: each is written only for its own reason, so the head
    gets exactly one start."""
    repo = _seed(owner)
    _led(owner, repo, clock())
    _trusted(owner, repo, "pr-check.yml")
    keys = {reason: _intent(owner, repo, "ci_recover", clock(), reason=reason) for reason in (None, "time_limit")}
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(assessment)) == {"done": 1, "stale": 1}
    assert [write.detail.get("reason") for write in writer.writes] == [sent]
    assert _runs(owner) == {key: "done" if reason == sent else "stale" for reason, key in keys.items()}


def test_only_a_light_run_its_time_limit_ended_after_a_clean_review_1_is_started_once_more() -> None:
    assert live._time_limited(LIMITED)
    assert not live._time_limited(dataclasses.replace(LIMITED, light_timed_out=False))
    assert not live._time_limited(dataclasses.replace(LIMITED, review1="defects"))
    assert not live._time_limited(dataclasses.replace(LIMITED, light="pending"))
    # the further one of a head (`plan.PROVEN`) also needs that no lost workflow was started once more yet
    first = live._restart_check({"reason": plan.TIME_LIMIT})
    further = live._restart_check({"reason": plan.TIME_LIMIT, plan.PROVEN: "2026-12-31T10:00:00+00:00"})
    assert (first(LIMITED), further(LIMITED)) == (True, False)
    assert further(dataclasses.replace(LIMITED, light_first_loss=True))
    assert not further(dataclasses.replace(LIMITED, light_first_loss=True, light_timed_out=False))


@pytest.mark.parametrize(
    "assessor",
    [Assessing(None), Assessing(dataclasses.replace(ALLOWING, head_sha=NEXT), own_head=False), Assessing(fail=True)],
    ids=["no_assessment", "another_head", "assessor_failed"],
)
def test_without_an_assessment_of_the_head_a_write_waits_for_the_next_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, assessor: Assessing
) -> None:
    """A write decided on the assessment is never given up because the hub had none at that moment: nothing is
    recorded, the next pass tries it again, and with an assessment that allows it, it is written."""
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    start = _intent(owner, repo, "ci_recover", clock())
    status = _intent(owner, repo, "status", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"deferred": 1, "done": 1}
    assert (_runs(owner), _claims(owner)) == ({status: "done"}, {status})
    assert assessor.asked == 1  # the status needs no assessment
    assert live.run_pass(hub_pool, clock() + timedelta(seconds=30), _org(writer), assessor) == {"deferred": 1}
    assert live.run_pass(hub_pool, clock() + timedelta(seconds=60), _org(writer), Assessing()) == {"done": 1}
    assert _runs(owner) == {status: "done", start: "done"}
    assert [write.kind for write in writer.writes] == ["status", "ci_recover"]


def test_deferred_intents_never_starve_a_newer_write_of_the_same_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full page of `ci_recover` intents without an assessment (a reader throttled for the whole repository) is read
    past in the same pass: the newer start behind it is written at once."""
    waiting = _seed(owner)
    for seconds in range(live.LIVE_LIMIT):
        _intent(owner, waiting, "ci_recover", clock() - timedelta(minutes=50) + timedelta(seconds=seconds))
    repo = _seed(owner, name="invented-org/newer")
    _trusted(owner, repo, "pr-check.yml")
    start = _intent(owner, repo, "ci_recover", clock())
    answers = Assessing()
    monkeypatch.setattr(answers, "assess", lambda _, pull: None if pull.repo_id == waiting else ALLOWING)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), answers) == {"deferred": live.LIVE_LIMIT, "done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({start: "done"}, ["ci_recover"])


def test_a_pass_ends_after_its_limit_of_outcomes_or_of_pages(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner, draft=False)
    names = (REPO, "invented-org/second", "invented-org/third")
    seeded = [repo, *(_seed(owner, name=name) for name in names[1:])]
    statuses = [_intent(owner, one, "status", clock() - timedelta(seconds=10 - n)) for n, one in enumerate(seeded)]
    monkeypatch.setattr(live, "LIVE_LIMIT", 2)
    writer = Recording()
    # a full page that got its outcomes ends the pass; the rest is the next pass's
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 2}
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1}
    assert set(_runs(owner)) == set(statuses)
    # pages of deferred intents end after `PAGES`
    for n in range(3):
        _intent(owner, repo, "ci_recover", clock() - timedelta(seconds=5 - n))
    monkeypatch.setattr(live, "LIVE_LIMIT", 1)
    monkeypatch.setattr(live, "PAGES", 2)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(None)) == {"deferred": 2}


def test_a_write_deferred_until_its_window_ends_is_never_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    start = _intent(owner, repo, "ci_recover", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(None)) == {"deferred": 1}
    late = clock() + live.LIVE_WINDOW + timedelta(seconds=1)
    assert live.run_pass(hub_pool, late, _org(writer), Assessing()) == {}
    assert (_runs(owner), writer.writes) == ({}, [])
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    # it never ran, so it counts from its record, as a write that did not happen
    assert store.read_done(owner, pull, late).keys == frozenset({start})


def test_a_write_of_a_repository_no_longer_listed_or_coordinated_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    unlisted = _seed(owner)
    owner.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", (unlisted,))
    first = _intent(owner, unlisted, "status", clock())
    uncoordinated = _seed(owner, name="invented-org/uncoordinated")
    owner.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", (uncoordinated,))
    second = _intent(owner, uncoordinated, "status", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 2}
    assert (_runs(owner), writer.writes) == ({first: "stale", second: "stale"}, [])


def test_a_write_another_process_claimed_after_the_pending_read_is_not_written_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    taken = live._claim

    def other_process_first(connection: Any, row: Any, now: Any, assessor: Any, **kwargs: Any) -> Any:
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
            " VALUES (%s, %s, %s, 'claimed', now())",
            (uuid7(), ORG, key),
        )
        return taken(connection, row, now, assessor, **kwargs)

    monkeypatch.setattr(live, "_claim", other_process_first)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"locked": 1}
    assert (_claims(owner), _runs(owner), writer.writes) == ({key}, {}, [])


def test_a_refusal_of_github_is_recorded_once_with_its_status(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    refusing = Fake({("POST", f"/repos/{REPO}/statuses/{HEAD}"): (403, {})})
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(refusing, {}))) == {"refused:github_403": 1}
    assert _runs(owner) == {key: "refused:github_403"}
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(refusing, {}))) == {}
    assert len(refusing.calls) == 1


def test_a_refusal_and_an_error_are_recorded_and_the_pass_goes_on(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    refused = _intent(owner, repo, "ci_recover", clock())
    failed = _intent(owner, repo, "ci_dispatch", clock() - EARLIER)
    done = _intent(owner, repo, "status", clock())
    assert live.run_pass(hub_pool, clock(), _org(Recording(refuse="ci_recover", fail="ci_dispatch")), Assessing()) == {
        "done": 1,
        "failed": 1,
        "refused:not_now": 1,
    }
    assert _runs(owner) == {refused: "refused:not_now", failed: "failed", done: "done"}


def test_an_unknown_pull_request_makes_its_write_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    owner.execute("UPDATE hub.core_pull SET number = 8 WHERE repo_id = %s", (repo,))
    assert live.run_pass(hub_pool, clock(), _org(Recording()), Assessing()) == {"stale": 1}
    assert _runs(owner) == {key: "stale"}


def test_a_key_another_process_holds_is_left_alone(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    with migrated_db.connect(migrated_db.owner_role) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key))
        assert live.run_pass(hub_pool, clock(), _org(Recording()), Assessing()) == {"locked": 1}
    assert (_claims(owner), _runs(owner)) == (set(), {})


def test_nothing_runs_without_a_writer_or_with_a_switch_off(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    _intent(owner, repo, "status", clock())
    start = _intent(owner, repo, "ci_recover", clock())
    assert live.run_pass(hub_pool, clock(), _org(Unconfigured())) == {}
    # a single writer that is no `OrgWriters` writes for no organization, however available it is
    assert live.run_pass(hub_pool, clock(), Recording(), Assessing()) == {}  # type: ignore[arg-type]
    assert _runs(owner) == {}
    writer = Recording()
    monkeypatch.setattr(live, "WRITER", [_org(writer)])
    monkeypatch.setattr(live, "PACE", [live.Pace()])
    assessor = Assessing()
    monkeypatch.setattr(jobs, "ASSESSOR", [assessor])
    for switches in (
        features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION})),
        features.Switches("dev", frozenset({features.HUB_PR_LIVE})),
    ):
        context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=switches))
        assert live.sweep(context) == {}
    assert writer.writes == []
    # the environment decides nothing: the writer the hub's start registered does (the owner's clarification of
    # 2026-12-19), so a hub of DEV with a writer of its own isolated organization works like any other
    both = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=both))
    assert live.sweep(context) == {"done": 2}  # the job asks the shadow job's assessor
    assert (assessor.asked, _runs(owner)[start]) == (1, "done")


@pytest.mark.parametrize(
    ("authorized", "outcomes"),
    [
        (frozenset(), {}),
        (frozenset({ORG}), {"done": 1, "refused:org_not_authorized": 1}),
        (frozenset({OTHER_ORG}), {"done": 1, "refused:org_not_authorized": 1}),
        (frozenset({ORG, OTHER_ORG}), {"done": 2}),
    ],
)
def test_the_same_pass_writes_for_exactly_the_organizations_with_a_writer(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    authorized: frozenset[UUID],
    outcomes: dict[str, int],
) -> None:
    """The same code under different organization permissions: each organization's intents are written only through
    its own writer, and an organization without one is refused, never written through another organization's."""
    ours = _seed(owner)
    theirs = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    keys = {
        ORG: _intent(owner, ours, "status", clock()),
        OTHER_ORG: _intent(owner, theirs, "status", clock(), org=OTHER_ORG),
    }
    recording = {org: Recording() for org in (ORG, OTHER_ORG)}
    writers = OrgWriters({org: recording[org] for org in authorized})
    assert live.run_pass(hub_pool, clock(), writers, Assessing()) == outcomes
    for org, writer in recording.items():
        assert [(write.org, write.repo) for write in writer.writes] == (
            [(org, REPO if org == ORG else "invented-org/invented-other")] if org in authorized else []
        )
    expected = {keys[org]: "done" if org in authorized else "refused:org_not_authorized" for org in keys}
    assert _runs(owner) == (expected if authorized else {})


def test_an_intent_for_a_repository_of_another_organization_is_never_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Cross-organization denial: an intent recorded for one organization whose repository belongs to another is
    refused before any writer is asked, even when both organizations have a writer."""
    theirs = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    key = _intent(owner, theirs, "status", clock())  # recorded for ORG
    ours, others = Recording(), Recording()
    writers = OrgWriters({ORG: ours, OTHER_ORG: others})
    assert live.run_pass(hub_pool, clock(), writers, Assessing()) == {live.FOREIGN: 1}
    assert (ours.writes, others.writes, _runs(owner)) == ([], [], {key: live.FOREIGN})
    assert _claims(owner) == set()


def test_the_shipped_assessor_of_a_pass_is_the_hub_s_own_facts(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Without facts of the head the hub's own assessor answers nothing, so a recovery waits and is not written."""
    repo = _seed(owner)
    _intent(owner, repo, "ci_recover", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer)) == {"deferred": 1}
    assert (_runs(owner), writer.writes) == ({}, [])


def test_the_run_table_refuses_rows_out_of_form_and_a_second_outcome(owner: psycopg.Connection[Any]) -> None:
    insert = "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, now())"
    for outcome in ("claimed", "refused:github_422"):
        owner.execute(insert, (uuid7(), ORG, "d" * 64, outcome))
    for key, outcome in (("x" * 64, "done"), ("c" * 64, "refused:Not-Now"), ("c" * 64, "maybe")):
        with pytest.raises(psycopg.errors.CheckViolation):
            owner.execute(insert, (uuid7(), ORG, key, outcome))
    # one claim and one outcome per key at most
    for outcome in ("claimed", "done"):
        with pytest.raises(psycopg.errors.UniqueViolation):
            owner.execute(insert, (uuid7(), ORG, "d" * 64, outcome))


# --- what a write names comes from kept data only (E-93) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "assessment"),
    [
        ("ci_cancel", ALLOWING),
        ("ci_rerun", RED),
        ("ci_approve", RELEASING),
    ],
)
def test_a_write_of_runs_waits_while_the_mirror_does_not_answer(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, kind: str, assessment: Assessment
) -> None:
    """With the mirror's switches off, or without its row of the pull request, nothing is guessed."""
    repo = _seed(owner, head=NEXT if kind == "ci_cancel" else HEAD)
    _trusted(owner, repo, "pr-check.yml")
    _intent(owner, repo, kind, clock())
    writer = Recording()
    for mirror in (False, True):
        found = live.run_pass(hub_pool, clock(), _org(writer), Assessing(assessment), mirror=mirror)
        assert found == {"deferred": 1}
    assert (_runs(owner), _claims(owner), writer.writes) == ({}, set(), [])


@pytest.mark.parametrize("kind", ["ci_rerun", "ci_approve"])
def test_a_write_of_runs_waits_while_the_mirror_holds_none_of_the_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch)
    _intent(owner, repo, kind, clock())
    assessor = Assessing(dataclasses.replace(RED, fork_approval_allowed=True))
    assert live.run_pass(hub_pool, clock(), _org(Recording()), assessor) == {"deferred": 1}


def test_a_rerun_waits_until_the_light_runs_have_ended_and_then_takes_every_red_one(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One red job makes the head red while its run still goes: the head's one re-run is not used up for nothing."""
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml", "static.yml")
    key = _intent(owner, repo, "ci_rerun", clock())
    static = {"workflow_file": ".github/workflows/static.yml"}
    writer = Recording()
    for others in ((), (_run(2, "completed", "failure", **static),)):
        _kept(monkeypatch, _run(1, "in_progress"), *others)
        assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(RED)) == {"deferred": 1}
    assert (_runs(owner), _claims(owner), writer.writes) == ({}, set(), [])
    _kept(monkeypatch, _run(1, "completed", "failure"), _run(2, "completed", "failure", **static))
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(RED)) == {"done": 1}
    assert (_runs(owner), [write.runs for write in writer.writes]) == ({key: "done"}, [(1, 2)])


APPROVING = Assessing(RELEASING)


def _unlinked(ident: int = 1) -> mirror_runs.Run:
    """A held run that names no pull request, as GitHub mostly answers for a fork."""
    return _run(ident, "completed", "action_required", linked_numbers=(), linked_head_sha=None, linked_base_sha=None)


def _branch(owner: psycopg.Connection[Any], repo: UUID, *, pushed: str, linear_since: datetime | None) -> None:
    owner.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci, ci_counts, pushed_sha,"
        " linear_since) VALUES (%s, %s, %s, 'develop', now(), %s, 'none', '{}', %s, %s)",
        (uuid7(), ORG, repo, HEAD, pushed, linear_since),
    )


@pytest.mark.parametrize(
    ("pushed", "since", "outcome", "sent"),
    [
        (HEAD, -1, "done", 1),
        (HEAD, 1, "refused:base_history", 0),  # the chain of pushes began after the run
        (HEAD, None, "refused:base_history", 0),
        (None, None, "refused:base_history", 0),  # no row of the base
        (NEXT, -1, "deferred", 0),  # the reader keeps another head than the newest delivered push left
    ],
)
def test_an_unlinked_run_is_approved_only_when_the_base_was_not_rewritten_since(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pushed: str | None,
    since: int | None,
    outcome: str,
    sent: int,
) -> None:
    repo = _seed(owner)
    _kept(monkeypatch, _unlinked())
    if pushed is not None:
        _branch(owner, repo, pushed=pushed, linear_since=None if since is None else RUN_AT + timedelta(minutes=since))
    _intent(owner, repo, "ci_approve", clock())
    fake = Fake()
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(fake, {})), APPROVING) == {outcome: 1}
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/1/approve"] * sent


@pytest.mark.parametrize("changes", [{"head_sha": NEXT}, {"base_ref": "main"}, {"state": "closed"}])
def test_an_approval_waits_while_the_mirror_and_the_reader_disagree(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
) -> None:
    """The write names the head and the base of the reader's row, for which the head was assessed."""
    repo = _seed(owner)
    _kept(monkeypatch, _run(1, "completed", "action_required"), **changes)
    _intent(owner, repo, "ci_approve", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), APPROVING) == {"deferred": 1}
    assert (_runs(owner), writer.writes) == ({}, [])


def _reopened(owner: psycopg.Connection[Any], repo: UUID, at: datetime) -> None:
    """The reader saw the pull request closed and opened again at the same head (`View.cycle`)."""
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, 'reopened', 'open', 'reconcile')",
        (uuid7(), ORG, repo, at),
    )


def test_an_approval_of_an_earlier_open_cycle_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closed and reopened at the same commit after the plan: the new cycle gets an approval of its own."""
    repo = _seed(owner)
    _kept(monkeypatch, _run(1, "completed", "action_required"))
    planned = _intent(owner, repo, "ci_approve", clock(), cycle="0")
    _reopened(owner, repo, clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), APPROVING) == {"stale": 1}
    assert (_runs(owner), _claims(owner), writer.writes) == ({planned: "stale"}, set(), [])
    _intent(owner, repo, "ci_approve", clock(), cycle="1")
    assert live.run_pass(hub_pool, clock(), _org(writer), APPROVING) == {"done": 1}


def test_after_a_reopening_at_the_same_commit_only_the_linked_run_of_the_new_cycle_is_approved(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both runs name this pull request, its head and its base; the first one was made before the reopening."""
    repo = _seed(owner)
    reopened = RUN_AT + timedelta(minutes=5)
    _reopened(owner, repo, reopened)
    again = _run(2, "completed", "action_required", created_at=reopened + timedelta(seconds=2))
    _kept(monkeypatch, _run(1, "completed", "action_required"), again, changed_at=reopened)
    _intent(owner, repo, "ci_approve", clock(), cycle="1")
    fake = Fake()
    writer = _org(GitHubWriter(fake, {}))
    assert live.run_pass(hub_pool, clock(), writer, APPROVING) == {"refused:run_before_cycle": 1}
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/2/approve"]


# --- one owner of the re-run of a red head ---------------------------------------------------------------------------


def _driven(owner: psycopg.Connection[Any], repo: UUID, state: Mapping[str, Any], now: datetime) -> UUID:
    """A task with the working mode `coordinator` and the driver state `state`, linked to the pull request."""
    task = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        (task, ORG, uuid7(), uuid7(), now, now, now),
    )
    owner.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        " VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s, %s)",
        (task, uuid7(), now, json.dumps(state)),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, 7, %s, 'title', %s)",
        (uuid7(), ORG, repo, task, now),
    )
    return task


ORDERED = {"head": HEAD, "reran": [[1, 1]]}
"""The part of a driver state that says a session got the job `rerun` of the head (`machine.ordered_rerun`)."""


@pytest.mark.parametrize(
    ("state", "outcome"),
    [
        (ORDERED, "stale"),
        ({"head": NEXT, "reran": [], "others": {"invented-org/other#6": ORDERED}}, "stale"),
        ({**ORDERED, "rerun_since": "2026-11-21T10:00:00.000Z"}, "done"),  # the coordinator left it to the hub
        ({**ORDERED, "head": NEXT}, "done"),  # the job of an earlier head
        ({"head": HEAD, "reran": []}, "done"),
    ],
)
def test_a_red_head_whose_re_run_the_coordinator_ordered_is_not_re_run_by_the_hub_too(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    state: dict[str, Any],
    outcome: str,
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch, _run(1, "completed", "failure"))
    _driven(owner, repo, state, clock())
    key = _intent(owner, repo, "ci_rerun", clock())
    fake = Fake()
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(fake, {})), Assessing(RED)) == {outcome: 1}
    assert (_runs(owner), len(fake.calls)) == ({key: outcome}, int(outcome == "done"))


def test_a_re_run_waits_while_a_decision_of_the_coordinator_holds_its_state(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    migrated_db: HubDatabase,
) -> None:
    """Of a decision that may order the job and the claim only one can come first: the hub waits for the decision."""
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch, _run(1, "completed", "failure"))
    task = _driven(owner, repo, {"head": HEAD, "reran": []}, clock())
    _intent(owner, repo, "ci_rerun", clock())
    writer = Recording()
    with migrated_db.connect(migrated_db.owner_role) as deciding, deciding.transaction():
        deciding.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s FOR UPDATE", (task,))
        assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(RED)) == {"deferred": 1}
        deciding.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", (json.dumps(ORDERED), task))
    assert (_claims(owner), writer.writes) == (set(), [])
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(RED)) == {"stale": 1}
    assert writer.writes == []


def test_the_hub_says_when_it_re_ran_a_head_itself(owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    """`reran_at`: the newest claim of a re-run that may have reached GitHub, whatever its outcome."""
    repo = _seed(owner)
    assert live.reran_at(owner, repo, 7, HEAD) is None
    _intent(owner, repo, "ci_rerun", clock())  # planned, not carried out
    _ran(owner, _intent(owner, repo, "ci_dispatch", clock()), "done", clock())
    _ran(owner, _intent(owner, repo, "ci_rerun", clock()), "refused:unsent_timeout", clock())
    owner.execute(live._RUN, (uuid7(), ORG, _intent(owner, repo, "ci_rerun", clock()), "stale", clock()))
    assert live.reran_at(owner, repo, 7, HEAD) is None
    _ran(owner, _intent(owner, repo, "ci_rerun", clock()), "refused:again_timeout", clock())
    owner.execute(live._RUN, (uuid7(), ORG, _intent(owner, repo, "ci_rerun", clock()), "claimed", clock() + EARLIER))
    assert live.reran_at(owner, repo, 7, HEAD) == clock() + EARLIER
    assert live.reran_at(owner, repo, 7, NEXT) is None


def test_the_hub_says_when_it_carried_out_a_second_start_of_lost_light_runs(
    owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """`restarted`: the newest claim of a start that may have reached GitHub, and how many there were."""
    repo = _seed(owner)

    def start(outcome: str | None, at: datetime, *, records: bool = True, **marks: Any) -> None:
        named = {"reason": "time_limit", "cycle": "0", **marks}
        key = _intent(owner, repo, "ci_recover", at, records=records, **named)
        if outcome is not None:
            _ran(owner, key, outcome, at)

    later = clock() + timedelta(minutes=9)
    start(None, later)  # planned, not carried out
    start("refused:unsent_timeout", later)
    start("refused:limited_until", later)
    start("done", later, records=False)  # one the comments asked for
    start("done", later, reason=None)  # a recovery of a start that brought no run
    start("done", later, cycle="1")
    start("done", later, head=NEXT)
    assert live.restarted(owner, repo, 7, HEAD) == (None, 0)
    start("done", clock())
    assert live.restarted(owner, repo, 7, HEAD) == (clock(), 1)
    start("refused:again_timeout", clock() + timedelta(minutes=2))
    assert live.restarted(owner, repo, 7, HEAD) == (clock() + timedelta(minutes=2), 2)
    _reopened(owner, repo, clock())
    assert live.restarted(owner, repo, 7, HEAD) == (later, 1)  # the one of the cycle that is open now


def test_a_second_start_beyond_the_tries_of_the_rate_limit_counts_for_both_as_carried_out(
    owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Red on the old state: the planner waited for the run of such a start, and the coordinator knew of none."""
    repo = _seed(owner)
    last = clock()
    for number in range(1, plan.LIMITED_TRIES + 2):
        last = clock() + timedelta(minutes=number)
        key = _intent(owner, repo, "ci_recover", last, records=True, reason="time_limit", cycle="0")
        _ran(owner, key, "refused:limited_until", last)
        pull = store.read_pull(owner, repo, 7)
        assert pull is not None
        done = store.read_done(owner, pull, last, records=True, live=True)
        expected = (last, 1) if number > plan.LIMITED_TRIES else (None, 0)
        assert (done.restarted_at, done.restarts) == expected
        assert live.restarted(owner, repo, 7, HEAD) == expected


def test_the_hub_owns_the_re_run_only_with_both_switches_and_a_registered_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    assert not live.reruns(both, ORG)  # the shipped writer registers no organization
    monkeypatch.setattr(live, "WRITER", [_org(Resting())])
    assert live.reruns(both, ORG)  # registered, not ready: its writes wait and none is lost
    assert not live.reruns(both, OTHER_ORG)
    for on in (frozenset(), frozenset({features.HUB_PR_ORCHESTRATION}), frozenset({features.HUB_PR_LIVE})):
        assert not live.reruns(features.Switches("dev", on), ORG)
    assert not live.reruns(None, ORG)


# --- the CI gate, and a writer that is not ready ---------------------------------------------------------------------


def test_an_unmarked_start_waits_for_the_ci_gate_and_is_dropped_once_the_light_checks_came(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """While the records do not decide, the CI gate starts the light checks on the Review 1 comment: the hub writes its
    own start only when they are still missing `GATE_SECONDS` later."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_dispatch", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"deferred": 1}
    running = Assessing(dataclasses.replace(ALLOWING, light="pending"))
    assert live.run_pass(hub_pool, clock() + EARLIER, _org(writer), running) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({key: "stale"}, [])


class Resting(Recording):
    """A registered writer that is not ready until `ready` is set."""

    ready = False

    def available(self) -> bool:
        return self.ready


def test_a_recorded_write_waits_unclaimed_for_its_registered_writer(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Right after a restart the provider is not verified yet: the write is carried out once it is."""
    repo = _seed(owner)
    other = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    key = _intent(owner, repo, "status", clock())
    theirs = _intent(owner, other, "status", clock(), org=OTHER_ORG)
    resting = Resting()
    writers = OrgWriters({ORG: resting, OTHER_ORG: Recording()})
    assert (writers.registered(ORG), writers.waits(ORG), writers.waits(OTHER_ORG)) == (True, True, False)
    assert not writers.waits(RESTING_ORG)  # an organization without a writer is refused, never waited for
    assert live.run_pass(hub_pool, clock(), writers, Assessing()) == {"deferred": 1, "done": 1}
    assert (_runs(owner), _claims(owner)) == ({theirs: "done"}, {theirs})
    resting.ready = True
    assert live.run_pass(hub_pool, clock(), writers, Assessing()) == {"done": 1}
    assert _runs(owner) == {theirs: "done", key: "done"}


# --- a hold never undoes a person's Ready ----------------------------------------------------------------------------


def test_a_hold_an_older_hub_recorded_for_the_writer_is_never_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 2 of #3240: after the hub judged a bot's Ready, a person returned the pull request to draft and marked it
    Ready. The kept facts do not show it yet, so the assessment still sends the pull request back, and GitHub takes no
    condition with the write: the hold is neither claimed nor written, and the person's Ready stands."""
    repo = _seed(owner, draft=False)
    _intent(owner, repo, "draft_hold", clock())
    writer = Recording()
    assessor = Assessing(dataclasses.replace(ALLOWING, send_back=True))
    for seconds in (0, 30):
        assert live.run_pass(hub_pool, clock() + timedelta(seconds=seconds), _org(writer), assessor) == {}
    assert (_claims(owner), _runs(owner), writer.writes) == (set(), {}, [])


# --- the light workflows a write names --------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["ci_cancel", "ci_rerun", "ci_dispatch", "ci_recover"])
def test_a_write_waits_visibly_while_the_hub_knows_no_light_workflow(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    repo = _seed(owner, head=NEXT if kind == "ci_cancel" else HEAD)
    going = () if kind == "ci_rerun" else (_run(1, "in_progress"),)  # a re-run waits for it (`runs.going`)
    _kept(monkeypatch, *going, _run(2, "completed", "failure"))
    _intent(owner, repo, kind, clock() - EARLIER)
    assessor = Assessing(RED if kind == "ci_rerun" else ALLOWING)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"held:no_light_workflows": 1}
    assert (_runs(owner), _claims(owner), writer.writes) == ({}, set(), [])
    _trusted(owner, repo, "pr-check.yml")
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"done": 1}
    assert writer.writes[0].workflows == ("pr-check.yml",)


def test_the_trusted_file_goes_before_the_hub_s_own_list_for_a_rerun(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner, name="dfxswiss/app")
    own = _run(1, "completed", "failure", workflow_file=".github/workflows/pr.yml")
    _kept(monkeypatch, own, _run(2, "completed", "failure"))
    assessor = Assessing(RED)
    writer = Recording()
    _intent(owner, repo, "ci_rerun", clock() - timedelta(minutes=1))
    live.run_pass(hub_pool, clock(), _org(writer), assessor)
    _trusted(owner, repo, "pr-check.yml")
    _intent(owner, repo, "ci_rerun", clock())
    live.run_pass(hub_pool, clock(), _org(writer), assessor)
    assert [write.runs for write in writer.writes] == [(1,), (2,)]


def test_a_cancellation_beside_another_pull_request_of_the_commit_is_refused_with_its_reason(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner, head=NEXT)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch, _run(1, "in_progress"), head_sha=NEXT, beside=True)
    _intent(owner, repo, "ci_cancel", clock())
    fake = Fake()
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(fake, {})), Assessing()) == {"refused:head_shared": 1}
    assert fake.calls == []


# --- the pace ---------------------------------------------------------------------------------------------------------


def test_the_pace_gives_a_burst_and_then_one_request_per_step_and_a_write_s_rest_is_owed() -> None:
    pace = live.Pace(burst=3, seconds=10)
    assert pace.room(RUN_AT)
    pace.spend(5)  # a write that starts may send all its requests
    assert not pace.room(RUN_AT + timedelta(seconds=29))
    assert pace.room(RUN_AT + timedelta(seconds=30))
    pace.spend(1)
    assert not pace.room(RUN_AT + timedelta(seconds=20))  # a clock that steps back earns nothing
    assert pace.room(RUN_AT + timedelta(hours=1))
    pace.spend(3)
    assert not pace.room(RUN_AT + timedelta(hours=1))  # never more than the burst at once


def test_the_named_bound_of_an_hour_holds() -> None:
    """The figure of the module docstring and ADR-1661: 380 requests in any hour, one request each."""
    pace, sent = live.Pace(), 0
    for second in range(0, 3600, 30):
        while pace.room(RUN_AT + timedelta(seconds=second)):
            pace.spend(1)
            sent += 1
    assert live.PACE_BURST <= sent <= 380
    assert live.PACE_BURST + 3600 / live.PACE_SECONDS == 380


def test_a_write_is_paced_by_what_it_names() -> None:
    assert live.requests_of(_write("status")) == 1
    assert live.requests_of(dataclasses.replace(_write("ci_cancel"), runs=(1, 2, 3))) == 3
    assert live.requests_of(_write("ci_cancel")) == 0
    assert live.requests_of(dataclasses.replace(_write("ci_dispatch"), workflows=("a.yml", "b.yml"))) == 2


def test_the_status_goes_last_and_what_finds_no_room_waits_without_a_record(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repos = [_seed(owner, name=f"invented-org/paced-{n}") for n in range(4)]
    for repo in repos:
        _intent(owner, repo, "status", clock() - timedelta(minutes=1))
    _trusted(owner, repos[3], "pr-check.yml")
    _intent(owner, repos[3], "ci_recover", clock())
    pace, writer = live.Pace(burst=live.STATUS_KEEP + 2, seconds=10), Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(), pace=pace) == {"done": 2, "paced": 3}
    assert [write.kind for write in writer.writes] == ["ci_recover", "status"]
    assert len(_claims(owner)) == 2
    later = clock() + timedelta(seconds=20)
    assert live.run_pass(hub_pool, later, _org(writer), Assessing(), pace=pace) == {"done": 2, "paced": 1}


def test_an_outdated_status_is_never_posted(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    repo = _seed(owner)
    older = _intent(owner, repo, "status", clock() - timedelta(minutes=2))
    newest = _intent(owner, repo, "status", clock() - timedelta(minutes=1))
    _intent(owner, repo, "status", clock(), head=NEXT)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1, "stale": 2}
    assert (_runs(owner)[older], _runs(owner)[newest], len(writer.writes)) == ("stale", "done", 1)


def test_a_status_is_outdated_once_a_newer_one_was_planned_while_the_switch_was_off(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Off and on again within the hour: the old text is never written over the newer explanation of the head."""
    repo = _seed(owner)
    old = _intent(owner, repo, "status", clock() - timedelta(minutes=9))
    _intent(owner, repo, "status", clock() - timedelta(minutes=5), mode="shadow")
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({old: "stale"}, [])


class Refusing(Recording):
    """A writer that refuses the first `times` writes with `refusal`."""

    def __init__(self, refusal: WriteRefused, times: int = 1) -> None:
        super().__init__()
        self.refusal = refusal
        self.times = times

    def write(self, write: Write) -> None:
        if self.times:
            self.times -= 1
            raise self.refusal
        super().write(write)


@pytest.mark.parametrize(
    ("refusal", "outcome"),
    [
        (WriteRefused("throttled", unsent=True, limited=True), "refused:unsent_throttled"),
        (WriteRefused("timeout", unsent=True), "refused:unsent_timeout"),
        (WriteRefused("github_429", limited=True), "refused:again_github_429"),
    ],
)
def test_the_pass_ends_at_a_rate_limit_or_an_unsent_write_and_that_write_is_planned_again(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    refusal: WriteRefused,
    outcome: str,
) -> None:
    first, second = _seed(owner), _seed(owner, name="invented-org/second")
    spent = _intent(owner, first, "status", clock() - timedelta(minutes=1))
    waiting = _intent(owner, second, "status", clock())
    writer, pace = Refusing(refusal), live.Pace()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(), pace=pace) == {outcome: 1, "paced": 1}
    assert (_runs(owner), _claims(owner), writer.writes) == ({spent: outcome}, {spent}, [])
    soon = clock() + live.HOLD - timedelta(seconds=1)
    assert live.run_pass(hub_pool, soon, _org(writer), Assessing(), pace=pace) == {"paced": 1}
    assert live.run_pass(hub_pool, clock() + live.HOLD, _org(writer), Assessing(), pace=pace) == {"done": 1}
    assert _runs(owner) == {spent: outcome, waiting: "done"}  # the claim stays: the intent itself is never run again
    pull = store.read_pull(owner, first, 7)
    assert pull is not None
    done = store.read_done(owner, pull, clock(), live=True)
    assert (done.lost, done.status, done.status_writes) == (frozenset({spent}), None, 1)


class Undecided(Recording):
    """A writer whose installation's scope does not decide on the repositories `undecided` yet (`Scope.decides`)."""

    undecided: frozenset[str] = frozenset()

    def decides(self, repo: str) -> bool:
        return repo not in self.undecided


def test_a_write_to_an_account_github_did_not_answer_for_waits_without_a_record_and_holds_no_other(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """ADR-2842: before, it was claimed and refused unsent, which ended the pass and held every write for `HOLD`."""
    other = "another-org/site"
    waiting = _intent(owner, _seed(owner, name=other), "status", clock() - timedelta(minutes=1))
    going = _intent(owner, _seed(owner), "status", clock())
    writer, pace = Undecided(), live.Pace()
    writer.undecided = frozenset({other})
    first = live.run_pass(hub_pool, clock(), _org(writer), Assessing(), pace=pace)
    assert first == {"held:scope_unknown": 1, "done": 1}
    assert (_claims(owner), _runs(owner)) == ({going}, {going: "done"})
    writer.undecided = frozenset()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(), pace=pace) == {"done": 1}
    assert _runs(owner) == {going: "done", waiting: "done"}


def test_an_answer_that_stops_deciding_after_the_claim_loses_that_write_alone(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    spent = _intent(owner, _seed(owner, name="another-org/site"), "status", clock() - timedelta(minutes=1))
    going = _intent(owner, _seed(owner), "status", clock())
    writer = Refusing(WriteRefused(live.SCOPE_UNKNOWN, unsent=True))
    lost = "refused:unsent_scope_unknown"  # planned again under a new key (`store.read_done`)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(), pace=live.Pace()) == {lost: 1, "done": 1}
    assert _runs(owner) == {spent: lost, going: "done"}


# --- a write that may have reached GitHub ----------------------------------------------------------------------------


def _ran(owner: psycopg.Connection[Any], key: str, outcome: str, at: datetime) -> None:
    """The claim and the outcome of `key`, both at `at`."""
    for found in ("claimed", outcome):
        owner.execute(live._RUN, (uuid7(), ORG, key, found, at))


def _done(owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> Any:
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    return store.read_done(owner, pull, now, live=True)


@pytest.mark.parametrize("code", ["timeout", "github_502"])
def test_a_write_whose_result_is_unknown_is_planned_again_a_few_times_after_a_wait(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, code: str
) -> None:
    """Each attempt is an intent of its own that runs once; the one after `AGAIN_TRIES` in a row is spent."""
    repo = _seed(owner)
    keys: list[str] = []
    writer = Refusing(WriteRefused(code), times=plan.AGAIN_TRIES + 1)
    for attempt in range(1, plan.AGAIN_TRIES + 2):
        keys.append(_intent(owner, repo, "status", clock()))
        assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {f"refused:again_{code}": 1}
        assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {}  # never the same key again
        done = _done(owner, repo, clock())
        lost = frozenset(keys[: plan.AGAIN_TRIES])
        assert (done.lost, done.unsent) == (lost, frozenset())
        until = done.waits.get((HEAD, "status"))
        if attempt <= plan.AGAIN_TRIES:
            assert (until, done.status) == (clock() + plan.unsent_wait(attempt), None)
        else:
            assert (until, done.status) == (None, "review1_missing")  # spent like any other refusal
        clock.advance(60)
    # while the hub does not write, and for a write that was carried out in between, nothing is carried over
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert store.read_done(owner, pull, clock()).lost == frozenset()
    _ran(owner, _intent(owner, repo, "status", clock()), "done", clock())
    clock.advance(1)
    anew = _intent(owner, repo, "status", clock())
    _ran(owner, anew, "refused:again_timeout", clock())
    assert anew in _done(owner, repo, clock()).lost


def test_a_refusal_that_does_not_pass_is_spent_at_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    refused = _org(Refusing(WriteRefused("github_403")))
    assert live.run_pass(hub_pool, clock(), refused, Assessing()) == {"refused:github_403": 1}
    done = _done(owner, repo, clock())
    assert (_runs(owner), done.lost, done.waits) == ({key: "refused:github_403"}, frozenset(), {})


@pytest.mark.parametrize(
    ("kind", "assessment", "state", "left"),
    [
        ("ci_cancel", ALLOWING, ("in_progress", None), ("completed", "cancelled")),
        ("ci_rerun", RED, ("completed", "failure"), ("queued", None)),
        ("ci_approve", RELEASING, ("completed", "action_required"), ("queued", None)),
    ],
)
def test_a_write_sent_in_part_goes_on_with_the_runs_it_did_not_reach(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    kind: str,
    assessment: Assessment,
    state: tuple[str, str | None],
    left: tuple[str, str | None],
) -> None:
    """The next attempt waits until the mirror knows what the last one did, and then names only the run whose request
    GitHub did not take."""
    head = NEXT if kind == "ci_cancel" else HEAD
    repo = _seed(owner, head=head)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch, _run(1, *state), _run(2, *state), head_sha=head)
    key = _intent(owner, repo, kind, clock())
    path = f"/repos/{REPO}/actions/runs/{{}}/{VERBS[kind]}"
    down = Fake({("POST", path.format(2)): (502, {})})
    assessing = Assessing(assessment)
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(down, {})), assessing) == {"refused:again_github_502": 1}
    assert _posts(down) == [path.format(1), path.format(2)]
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    moved = dataclasses.replace(pull, view=dataclasses.replace(pull.view, previous_head=HEAD, head_sha=NEXT))
    done = store.read_done(owner, moved if kind == "ci_cancel" else pull, clock(), live=True)
    assert (key in done.lost, (HEAD, kind) in done.waits, done.rerun_at) == (True, True, None)
    _intent(owner, repo, kind, clock())
    up = Fake()
    writer = _org(GitHubWriter(up, {}))
    attempt = 2 if kind == "ci_rerun" else 1
    _kept(monkeypatch, _run(1, *left, attempt=attempt), _run(2, *state), head_sha=head)
    soon = clock() + timedelta(seconds=120)
    assert live.run_pass(hub_pool, soon, writer, assessing) == {"deferred": 1}
    assert live.run_pass(hub_pool, soon + timedelta(seconds=1), writer, assessing) == {"done": 1}
    assert _posts(up) == [path.format(2)]


def test_a_repeated_approval_keeps_every_proof(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base was rewritten after the first attempt: the second one approves nothing."""
    repo = _seed(owner)
    _branch(owner, repo, pushed=HEAD, linear_since=RUN_AT - timedelta(minutes=1))
    _kept(monkeypatch, _unlinked())
    _intent(owner, repo, "ci_approve", clock())
    path = f"/repos/{REPO}/actions/runs/1/approve"
    down = _org(GitHubWriter(Fake({("POST", path): (503, {})}), {}))
    assert live.run_pass(hub_pool, clock(), down, APPROVING) == {"refused:again_github_503": 1}
    owner.execute("UPDATE hub.core_branch SET linear_since = %s", (clock(),))
    _intent(owner, repo, "ci_approve", clock())
    up, later = Fake(), clock() + timedelta(seconds=121)
    assert live.run_pass(hub_pool, later, _org(GitHubWriter(up, {})), APPROVING) == {"refused:base_history": 1}
    assert up.calls == []
    refusing = Assessing(ALLOWING)  # the reviews of the head no longer allow it
    _intent(owner, repo, "ci_approve", clock())
    assert live.run_pass(hub_pool, later, _org(GitHubWriter(up, {})), refusing) == {"stale": 1}


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
@pytest.mark.parametrize(
    ("seen", "sent"),
    [
        ((), ("pr-check.yml", "static.yml")),  # the mirror shows that nothing started
        (("pr-check.yml",), ("static.yml",)),
        (("pr-check.yml", "static.yml"), ()),
    ],
)
def test_a_start_whose_result_is_unknown_is_repeated_only_where_the_mirror_shows_no_run(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    kind: str,
    seen: tuple[str, ...],
    sent: tuple[str, ...],
) -> None:
    files = ("pr-check.yml", "static.yml")
    repo = _seed(owner)
    _trusted(owner, repo, *files)
    begun = clock() - EARLIER
    _ran(owner, _intent(owner, repo, kind, begun), "refused:again_timeout", clock())
    # an older run of another start, a held run of the fork's event and one beside: none is this start's
    others = (
        _dispatched(8, begun - timedelta(hours=1)),
        _run(9, "completed", "success", created_at=clock()),
    )
    started = [
        _dispatched(ident, clock() + timedelta(seconds=2))._replace(workflow_file=f".github/workflows/{name}")
        for ident, name in enumerate(seen, start=1)
    ]
    _kept(monkeypatch, *others, *started)
    key = _intent(owner, repo, kind, begun)
    writer = Recording()
    assert live.run_pass(hub_pool, clock() + timedelta(seconds=120), _org(writer), Assessing()) == {"deferred": 1}
    later = clock() + timedelta(seconds=121)
    fake = Fake()
    call = GitHubWriter(fake, {REPO: files})
    with monkeypatch.context() as silent:
        silent.setattr(mirror_runs, "pull_runs", lambda *_args, **_kwargs: None)
        assert live.run_pass(hub_pool, later, _org(call), Assessing()) == {"deferred": 1}  # nothing is proven
    assert live.run_pass(hub_pool, later, _org(call), Assessing()) == {"done": 1}
    assert _posts(fake) == [f"/repos/{REPO}/actions/workflows/{name}/dispatches" for name in sent]
    # carried out: the normal wait for the light checks follows, whether or not this attempt sent anything
    done = _done(owner, repo, later)
    assert (_runs(owner)[key], done.dispatched_at) == ("done", later)


def test_a_recovery_counts_the_unclear_dispatch_of_its_head_and_open_cycle(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It sends the same requests as the dispatch, so it starts only what the mirror shows no run of."""
    files = ("pr-check.yml", "static.yml")
    repo = _seed(owner)
    _reopened(owner, repo, clock())
    _trusted(owner, repo, *files)
    _ran(owner, _intent(owner, repo, "ci_dispatch", clock(), cycle="1"), "refused:again_timeout", clock())
    _kept(monkeypatch, _dispatched(1, clock() + timedelta(seconds=2)))
    key = _intent(owner, repo, "ci_recover", clock(), cycle="1")
    fake = Fake()
    writer = _org(GitHubWriter(fake, {REPO: files}))
    soon, later = clock() + timedelta(seconds=120), clock() + timedelta(seconds=121)
    assert live.run_pass(hub_pool, soon, writer, Assessing()) == {"deferred": 1}
    with monkeypatch.context() as silent:
        silent.setattr(mirror_runs, "pull_runs", lambda *_args, **_kwargs: None)
        assert live.run_pass(hub_pool, later, writer, Assessing()) == {"deferred": 1}
    assert (fake.calls, key in _claims(owner)) == ([], False)
    assert live.run_pass(hub_pool, later, writer, Assessing()) == {"done": 1}
    assert _posts(fake) == [f"/repos/{REPO}/actions/workflows/static.yml/dispatches"]


@pytest.mark.parametrize(("head", "cycle"), [(HEAD, "0"), (NEXT, "1")], ids=["cycle", "head"])
def test_a_recovery_counts_no_unclear_dispatch_of_another_cycle_or_head(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    head: str,
    cycle: str,
) -> None:
    repo = _seed(owner)
    _reopened(owner, repo, clock())
    _trusted(owner, repo, "pr-check.yml")
    unclear = _intent(owner, repo, "ci_dispatch", clock(), head=head, cycle=cycle)
    _ran(owner, unclear, "refused:again_timeout", clock())
    _kept(monkeypatch, _dispatched(1, clock()))
    _intent(owner, repo, "ci_recover", clock(), cycle="1")
    fake = Fake()
    writer = _org(GitHubWriter(fake, {REPO: ("pr-check.yml",)}))
    assert live.run_pass(hub_pool, clock(), writer, Assessing()) == {"done": 1}
    assert _posts(fake) == [f"/repos/{REPO}/actions/workflows/pr-check.yml/dispatches"]


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
def test_a_pending_retry_of_a_start_is_stale_once_the_pull_request_was_reopened(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Closed and reopened at the same commit while the retry waits: the planner plans the dispatch of the new cycle,
    and that one alone is sent."""
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    owner.execute("UPDATE hub.core_pull_facts SET facts = facts || '{\"fork\": false}' WHERE repo_id = %s", (repo,))
    _kept(monkeypatch)  # the mirror shows no run, so nothing but the cycle holds the retry back
    unclear = _intent(owner, repo, kind, clock() - EARLIER, cycle="0")
    _ran(owner, unclear, "refused:again_timeout", clock())
    retry = _intent(owner, repo, kind, clock(), cycle="0")
    _reopened(owner, repo, clock())
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    missing = dataclasses.replace(ALLOWING, holds=())
    chain = Chain.of(["develop", "staging", "main"])
    planned = plan.plan(pull.view, missing, chain, _done(owner, repo, clock()), now=clock(), budget=10)
    starts = [intent for intent in planned.intents if intent.kind in live.START_KINDS]
    assert [(start.kind, start.detail["cycle"]) for start in starts] == [("ci_dispatch", "1")]
    store.record_new(owner, pull, starts, clock(), store.LIVE)
    fake = Fake()
    writer = _org(GitHubWriter(fake, {REPO: ("pr-check.yml",)}))
    later = clock() + timedelta(seconds=121)
    found = live.run_pass(hub_pool, later, writer, Assessing(missing))
    assert _posts(fake) == [f"/repos/{REPO}/actions/workflows/pr-check.yml/dispatches"]
    assert found == {"stale": 1, "done": 1}
    assert _runs(owner) == {unclear: "refused:again_timeout", retry: "stale", starts[0].key: "done"}
    assert _claims(owner) == {unclear, starts[0].key}  # refused before its claim


def test_a_start_that_may_be_repeated_starts_no_wait_for_its_run_and_names_no_recovery(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    _trusted(owner, repo, "pr-check.yml")
    _kept(monkeypatch)  # the mirror shows no run, so the recovery sends its request once it knows that
    later = clock() + timedelta(seconds=121)
    for kind, now in (("ci_dispatch", clock()), ("ci_recover", later)):
        _intent(owner, repo, kind, clock() - EARLIER)
        assert live.run_pass(hub_pool, now, _org(Refusing(WriteRefused("timeout"))), Assessing()) == {
            "refused:again_timeout": 1
        }
    done = _done(owner, repo, later)
    assert (done.dispatched_at, done.recovered, len(done.lost)) == (None, False, 2)


@pytest.mark.parametrize("refusal", [WriteRefused("timeout"), WriteRefused("github_429", limited=True)])
def test_a_marked_start_is_never_repeated_by_this_rule(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, refusal: WriteRefused
) -> None:
    """`prflow.dispatch` carries it out through `live._one`, and its recovery follows a rule of its own."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_dispatch", clock(), records=True)
    row = (ORG, repo, 7, HEAD, "ci_dispatch", key, {"records": "true"}, clock(), uuid7())
    found = live._one(hub_pool, row, clock(), _org(Refusing(refusal)), Assessing())
    assert (found, _runs(owner)) == (f"refused:{refusal.code}", {key: f"refused:{refusal.code}"})
    assert _done(owner, repo, clock()).lost == frozenset()


def test_each_intent_is_judged_and_recorded_at_its_own_time(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two slow writes: the second intent is judged after the first one's call, and one whose window ended meanwhile is
    left to the planner, which counts it as lost."""
    seen: list[datetime] = []
    judged = live._revalidated

    def keeping(connection: Any, row: Any, assessor: Any, now: datetime, **kwargs: Any) -> Any:
        seen.append(now)
        return judged(connection, row, assessor, now, **kwargs)

    monkeypatch.setattr(live, "_revalidated", keeping)
    start = clock()
    repos = [_seed(owner, name=f"invented-org/slow-{n}") for n in range(3)]
    ages = (55, 50, 10)
    seeded = zip(repos, ages, strict=True)
    keys = [_intent(owner, repo, "status", start - timedelta(minutes=age)) for repo, age in seeded]
    writer = Recording(then=lambda: clock.advance(600))
    assert live.run_pass(hub_pool, start, _org(writer), Assessing(), clock=clock) == {"done": 2}
    assert seen == [start, start + timedelta(minutes=10)]
    assert _runs(owner) == {keys[0]: "done", keys[2]: "done"}
    times = owner.execute(
        "SELECT outcome, ran_at FROM hub.core_pull_intent_run WHERE key = %s ORDER BY outcome", (keys[0],)
    ).fetchall()
    assert times == [("claimed", start), ("done", start + timedelta(minutes=10))]


def test_a_pass_handles_at_most_its_limit_over_all_kinds(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = [_seed(owner, name=f"invented-org/many-{n}") for n in range(3)]
    for repo in repos:
        _trusted(owner, repo, "pr-check.yml")
        _intent(owner, repo, "ci_recover", clock())
        _intent(owner, repo, "status", clock())
    monkeypatch.setattr(live, "LIVE_LIMIT", 4)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 4}
    assert [write.kind for write in writer.writes] == ["ci_recover"] * 3 + ["status"]


@pytest.mark.parametrize(
    ("held", "outcome", "sent"),
    [
        ([_run(1, "completed", "success", event="push")], "deferred", None),  # nothing of the fork is held yet
        ([_run(1, "completed", "success")], "done", ()),  # a person released it already
        ([_run(1, "completed", "action_required")], "done", (1,)),
    ],
)
def test_an_approval_with_nothing_held_waits_and_a_lost_one_is_planned_again(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    held: list[mirror_runs.Run],
    outcome: str,
    sent: tuple[int, ...] | None,
) -> None:
    repo = _seed(owner)
    _kept(monkeypatch, *held)
    key = _intent(owner, repo, "ci_approve", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), APPROVING) == {outcome: 1}
    assert [write.runs for write in writer.writes] == ([] if sent is None else [sent])
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    late = clock() + live.LIVE_WINDOW
    assert store.read_done(owner, pull, late, live=True).lost == (frozenset({key}) if sent is None else frozenset())


def _dispatched(ident: int, at: datetime) -> mirror_runs.Run:
    """A going light run of the event `workflow_dispatch`."""
    unlinked: dict[str, Any] = {"linked_numbers": (), "linked_head_sha": None, "linked_base_sha": None}
    return _run(ident, "in_progress", event="workflow_dispatch", created_at=at, **unlinked)


def test_a_cancellation_leaves_every_dispatched_run_also_beside_a_recorded_start_of_the_hub(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person may start the same workflow in the same seconds as the hub, and nothing kept tells the two runs apart:
    the refusal is recorded and no run is stopped."""
    begun = clock() - timedelta(minutes=20)
    for name, started in (("hub", True), ("person", False)):
        repo = _seed(owner, head=NEXT, name=f"invented-org/{name}")
        _trusted(owner, repo, "pr-check.yml")
        if started:
            _ran(owner, _intent(owner, repo, "ci_dispatch", begun), "done", begun)
        _kept(monkeypatch, _dispatched(1, begun + timedelta(seconds=3)), head_sha=NEXT)
        cancel = _intent(owner, repo, "ci_cancel", clock())
        fake = Fake()
        found = live.run_pass(hub_pool, clock(), _org(GitHubWriter(fake, {})), Assessing())
        assert (found, fake.calls) == ({"refused:run_starter": 1}, [])
        assert _runs(owner)[cancel] == "refused:run_starter"


class Limited(Recording):
    """A writer whose provider holds every request once GitHub answered a rate limit."""

    limited = False

    def paused(self) -> bool:
        return self.limited

    def write(self, write: Write) -> None:
        self.limited = True
        raise WriteRefused("github_429")  # a writer that names no limit: the provider's guard still holds the rest


def test_after_a_rate_limit_the_writes_behind_the_one_it_answered_wait_unclaimed(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    first, second = _seed(owner), _seed(owner, name="invented-org/second")
    limited = _intent(owner, first, "status", clock() - timedelta(minutes=1))
    waiting = _intent(owner, second, "status", clock())
    writer = Limited()
    found = live.run_pass(hub_pool, clock(), _org(writer), Assessing())
    assert found == {"deferred": 1, "refused:again_github_429": 1}
    assert _claims(owner) == {limited}
    assert live.run_pass(hub_pool, clock(), _org(Recording()), Assessing()) == {"done": 1}
    assert _runs(owner) == {limited: "refused:again_github_429", waiting: "done"}
