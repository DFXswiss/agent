"""U-HUB-prflow run_checks (ADR-3794; `agent_hub.prflow.runchecks`): one check run of the App for each run started by
`workflow_dispatch` on the head of an open pull request, `in_progress` while the run goes and with its conclusion after.

Against a real PostgreSQL with a fake writer and a fake read of GitHub: which runs get one, under which name, what each
costs, that none says for ever that its run goes, and what happens to a failed write. The writer (`checkrun`) against a
fake provider."""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features, github_access
from agent_hub.coordinator.writes import RATE_LIMITED, SENT
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app import display
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.prflow import checkrun, runchecks
from agent_hub.prflow.checkrun import CheckWriter
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_dispatch import Provider
from tests.platform.hub.prflow.test_live import HEAD, NEXT, ORG, REPO, Pool, _seed

Connection = psycopg.Connection[Any]
MIRROR_ID = 70
LOGIN = REPO.split("/", maxsplit=1)[0]
APPROVAL = frozenset({"agent/approval"})
TESTS = "test"
Body = dict[str, Any]


class Writing:
    """The job's writer: keeps every check run it is given, holds each to the form the provider lets through, and
    answers `outcomes` in turn, then `done` with GitHub's ID of the check run."""

    def __init__(self, *outcomes: str, ready: bool = True, known: bool = True, permitted: bool = True) -> None:
        self.sent: list[tuple[int | None, Body]] = []
        self.outcomes = list(outcomes)
        self.ready, self.scope_known, self.permitted = ready, known, permitted
        self.org = str(ORG).lower()
        self.idents = itertools.count(5001)

    def available(self) -> bool:
        return self.ready

    def known(self) -> bool:
        return self.scope_known

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def permits(self, org: str, repo: str) -> bool:
        return self.permitted and org == self.org

    def send(self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]) -> tuple[str, int | None]:
        assert (org, repo) == (str(ORG).lower(), REPO)
        assert display.refusal("POST", body, APPROVAL) is None
        self.sent.append((ident, dict(body)))
        outcome = self.outcomes.pop(0) if self.outcomes else "done"
        return outcome, ident if ident is not None or outcome != "done" else next(self.idents)

    def said(self) -> list[tuple[int | None, str, str | None]]:
        """Each write: the check run it changed, None for a new one, its state and its conclusion."""
        return [(ident, body["status"], body.get("conclusion")) for ident, body in self.sent]


class Asking:
    """The read of a run at GitHub: answers in turn."""

    def __init__(self, *answers: tuple[str, str | None] | GitHubAppError) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, int]] = []

    def __call__(self, repo: str, run: int) -> tuple[str, str | None]:
        self.asked.append((repo, run))
        answer = self.answers.pop(0)
        if isinstance(answer, GitHubAppError):
            raise answer
        return answer


def _run(
    owner: Connection,
    run: int,
    status: str,
    at: datetime,
    *,
    conclusion: str | None = None,
    head: str = HEAD,
    name: str | None = TESTS,
    event: str = "workflow_dispatch",
    attempt: int = 1,
) -> None:
    """The run as the mirror keeps its newest delivery, of `at`."""
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, workflow_name,"
        " check_suite_id, status, conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of,"
        " written_at, source) VALUES (%s, %s, %s, %s, '.github/workflows/due-tests.yml', %s, 1, %s, %s, '{}', %s, %s,"
        " %s, %s, 1, %s, now(), 'delivery') ON CONFLICT (id, attempt, owner) DO UPDATE SET status = EXCLUDED.status,"
        " conclusion = EXCLUDED.conclusion, as_of = EXCLUDED.as_of",
        (run, MIRROR_ID, head, attempt, name, status, conclusion, at, event, LOGIN, b"\x00" * 32, at),
    )


def _delivered(
    owner: Connection, ident: int, name: str, *, status: str = "in_progress", app: int | None = None
) -> None:
    """The mirror's row of a check run on the head."""
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, suite_id, status,"
        " conclusion, owner, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, 'invented', 5,"
        " %s, %s, %s, %s, 1, now(), now(), 'delivery')",
        (
            *(ident, MIRROR_ID, HEAD, name, display.app()[0] if app is None else app, status),
            *("success" if status == "completed" else None, LOGIN, b"\x00" * 32),
        ),
    )


def _kept(owner: Connection) -> list[tuple[Any, ...]]:
    return owner.execute(
        "SELECT run_id, attempt, check_run_id, state, conclusion FROM hub.core_run_check ORDER BY run_id"
    ).fetchall()


@pytest.fixture
def repo(owner: Connection) -> UUID:
    """An open pull request on `develop` and its repository in the mirror."""
    found = _seed(owner)
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, 70, %s, %s, false, false, false, 'develop', %s,"
        " 1, now(), now(), 'delivery')",
        (MIRROR_ID, LOGIN, LOGIN, REPO, b"\x00" * 32),
    )
    return found


def _pass(pool: Pool, now: datetime, writer: Writing, ask: Asking | None = None) -> dict[str, int]:
    return runchecks.run_pass(pool, now, writer, ask)


def test_a_run_shows_as_running_and_then_with_its_conclusion_in_two_writes(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer, url = clock(), Writing(), f"https://github.com/{REPO}/actions/runs/901"
    _run(owner, 901, "queued", now)
    assert _pass(hub_pool, now, writer) == {}  # a queued run would cost a third write
    _run(owner, 901, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {}  # nothing is asked of GitHub while it goes
    _run(owner, 901, "completed", now + timedelta(minutes=9), conclusion="failure")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {}
    started = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    ended = (now + timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
    common = {"name": TESTS, "head_sha": HEAD, "details_url": url, "external_id": "901:1"}
    summary = f"The run on GitHub Actions: {url}"
    assert writer.sent == [
        (
            None,
            common
            | {"status": "in_progress", "started_at": started, "output": {"title": "running", "summary": summary}},
        ),
        (
            5001,
            common
            | {
                "status": "completed",
                "conclusion": "failure",
                "completed_at": ended,
                "output": {"title": "failed", "summary": summary},
            },
        ),
    ]
    assert _kept(owner) == [(901, 1, 5001, "completed", "failure")]


def test_a_run_first_seen_after_its_end_gets_the_one_write_with_its_result(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    writer = Writing()
    _run(owner, 901, "completed", clock(), conclusion="success")
    assert _pass(hub_pool, clock(), writer) == {"done": 1}
    assert writer.said() == [(None, "completed", "success")]
    assert "started_at" in writer.sent[0][1]


@pytest.mark.parametrize(
    "end",
    [
        ("success", "success"),
        ("timed_out", "timed_out"),
        ("neutral", "neutral"),
        ("action_required", "action_required"),
        ("startup_failure", "failure"),
        ("stale", "cancelled"),
        (None, "cancelled"),
    ],
)
def test_each_conclusion_of_a_run_is_one_an_app_may_set(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, end: tuple[str | None, str]
) -> None:
    (conclusion, said), writer = end, Writing()
    _run(owner, 901, "completed", clock(), conclusion=conclusion)
    _pass(hub_pool, clock(), writer)
    assert writer.said() == [(None, "completed", said)]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.gh_workflow_run SET event = 'push'",
        "UPDATE hub.gh_workflow_run SET event = 'pull_request'",
        "UPDATE hub.gh_workflow_run SET status = 'completed', conclusion = 'skipped'",
        "UPDATE hub.gh_workflow_run SET as_of = as_of - interval '25 hours'",
        "UPDATE hub.gh_workflow_run SET owner = 'someone-else'",
        f"UPDATE hub.gh_workflow_run SET head_sha = '{NEXT}'",
        "UPDATE hub.core_pull SET state = 'closed', closed_at = now()",
        "UPDATE hub.core_repo SET unlisted_at = now()",
        "UPDATE hub.core_repo SET coordinated = false",
        "DELETE FROM hub.gh_repo",
    ],
)
def test_which_runs_get_no_check_run(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, change: str
) -> None:
    writer = Writing()
    _run(owner, 901, "in_progress", clock())
    owner.execute(change)
    assert _pass(hub_pool, clock(), writer) == {}
    assert writer.sent == []


@pytest.mark.parametrize(
    "names",
    [
        ("due tests", "due tests"),
        (None, "due-tests"),  # a row from before the mirror kept the name: the workflow's file
        ("agent/approval", "run of agent/approval"),
        ("release gate", "run of release gate"),
        ("Quality Gate", "run of Quality Gate"),  # required by the trusted lifecycle
        ("agent/light-checks", "run of agent/light-checks"),
    ],
)
def test_a_run_shows_under_its_workflow_s_name_but_never_under_a_verdict_s(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, names: tuple[str | None, str]
) -> None:
    workflow, name = names
    lifecycle = {"required_checks": {"develop": ["quality gate"]}}
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now(), now())",
        (repo, ORG, HEAD, json.dumps({"merge_policy": {"config": {"lifecycle": lifecycle}}})),
    )
    writer = Writing()
    _run(owner, 901, "in_progress", clock(), name=workflow)
    _pass(hub_pool, clock(), writer)
    assert [body["name"] for _, body in writer.sent] == [name]


def test_a_repeated_run_keeps_its_check_run_while_it_goes_and_gets_a_new_one_after_its_end(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "completed", now, conclusion="cancelled")
    _run(owner, 901, "in_progress", now, attempt=2)
    assert _pass(hub_pool, now, writer) == {}  # the check run says already that the run goes
    _run(owner, 901, "completed", now, conclusion="failure", attempt=2)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "in_progress", now, attempt=3)
    _pass(hub_pool, now, writer)
    assert writer.said() == [
        (None, "in_progress", None),
        (5001, "completed", "failure"),
        (None, "in_progress", None),
    ]
    assert _kept(owner) == [(901, 3, 5002, "in_progress", None)]


def test_a_check_run_is_closed_also_after_the_pull_request_moved_on(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = now()")
    _run(owner, 901, "completed", now, conclusion="cancelled")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said()[-1] == (5001, "completed", "cancelled")


def test_a_run_whose_end_never_arrived_is_closed_with_its_real_state(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The owner's rule of ADR-3794: a check run never says for ever that its run goes."""
    now, writer = clock(), Writing()
    _run(owner, 901, "in_progress", now)
    ask = Asking(("in_progress", None), GitHubAppError("unreachable"), ("completed", "success"))
    _pass(hub_pool, now, writer, ask)
    assert _pass(hub_pool, now + timedelta(minutes=59), writer, ask) == {}
    assert ask.asked == []
    at = now
    for wait in (1, 2, 4):  # each question after twice the time, also after a read that failed
        at += timedelta(hours=wait)
        assert _pass(hub_pool, at - timedelta(seconds=1), writer, ask) == {}
        counted = _pass(hub_pool, at, writer, ask)
    assert counted == {"done": 1}
    assert ask.asked == [(REPO, 901)] * 3
    assert writer.said() == [(None, "in_progress", None), (5001, "completed", "success")]
    assert "completed_at" not in writer.sent[-1][1]  # GitHub names no time the hub knows
    assert _pass(hub_pool, at + timedelta(days=30), writer, ask) == {}


def test_the_longest_wait_for_the_next_question_is_bounded(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, Writing())
    owner.execute("UPDATE hub.core_run_check SET asks = 40")
    _pass(hub_pool, now + runchecks.ASK_FIRST, Writing(), Asking(("in_progress", None)))
    [(ask_at, asks)] = owner.execute("SELECT ask_at, asks FROM hub.core_run_check").fetchall()
    assert (ask_at, asks) == (now + runchecks.ASK_FIRST + runchecks.ASK_MAX, 41)


def test_one_pass_asks_little_of_github_and_nothing_while_its_rate_limit_holds(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    for run in (901, 902, 903):
        _run(owner, run, "in_progress", now)
    _pass(hub_pool, now, writer)
    later = now + runchecks.ASK_FIRST
    held = Asking(GitHubAppError("rate_limited"))
    assert _pass(hub_pool, later, writer, held) == {}
    assert len(held.asked) == 1
    assert _pass(hub_pool, later, writer) == {}  # no read may be spent: the budget is low
    ask = Asking(*[("completed", "success")] * 3)
    assert _pass(hub_pool, later, writer, ask) == {"done": runchecks.ASKS}
    assert len(ask.asked) == runchecks.ASKS


def test_one_pass_writes_no_more_than_its_share_and_starts_first(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    _run(owner, 900, "completed", now, conclusion="success")
    for run in range(901, 901 + runchecks.POSTS):
        _run(owner, run, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {"done": runchecks.POSTS, "later": 1}
    assert {status for _, status, _ in writer.said()} == {"in_progress"}
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said()[-1] == (None, "completed", "success")


def test_the_pages_of_the_open_pull_requests_are_all_read_and_a_shared_head_once(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runchecks, "PAGE", 1)
    for number, head in ((8, NEXT), (9, HEAD)):
        owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
            " repo_id, %s, title, author, draft, state, base, 'other', %s, created_at, now(), class, counted,"
            " merge_ready, release, now(), written_by FROM hub.core_pull WHERE number = 7",
            (uuid7(), number, head),
        )
    _run(owner, 901, "in_progress", clock())
    _run(owner, 902, "in_progress", clock(), head=NEXT)
    writer = Writing()
    assert _pass(hub_pool, clock(), writer) == {"done": 2}
    assert {body["head_sha"] for _, body in writer.sent} == {HEAD, NEXT}
    monkeypatch.setattr(runchecks, "PAGES", 1)
    _run(owner, 903, "in_progress", clock(), head=NEXT)
    assert _pass(hub_pool, clock(), writer) == {}


def test_a_failed_write_is_tried_again_later_and_later(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("held:unreachable", "refused:http_403")
    _run(owner, 901, "in_progress", now)
    for wait, outcome in ((30, "held:unreachable"), (60, "refused:http_403")):
        assert _pass(hub_pool, now, writer) == {outcome: 1}
        assert _kept(owner) == [(901, 1, None, None, None)]  # GitHub shows nothing of it
        assert _pass(hub_pool, now + timedelta(seconds=wait - 1), writer) == {}
        now += timedelta(seconds=wait)
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _kept(owner) == [(901, 1, 5001, "in_progress", None)]


def test_the_check_run_of_a_creation_without_an_answer_is_found_and_closed(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout")
    _run(owner, 901, "in_progress", now)
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    _delivered(owner, 41, TESTS, app=15368)  # the check run of a job with the same name is not it
    _delivered(owner, 42, TESTS)
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {}  # it says already that the run goes: no second write
    assert _kept(owner) == [(901, 1, 42, "in_progress", None)]
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said()[-1] == (42, "completed", "success")


def test_a_lost_creation_whose_run_ended_is_closed_at_once(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    _delivered(owner, 42, TESTS)
    _run(owner, 901, "completed", now, conclusion="failure")
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = now()")
    assert _pass(hub_pool, now + runchecks.RETRY_FIRST, writer) == {"done": 1}
    assert writer.said()[-1] == (42, "completed", "failure")


def test_a_lost_creation_that_github_never_took_is_sent_again_only_on_the_head(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout", "unclear:timeout")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    owner.execute("UPDATE hub.core_pull SET head_sha = %s", (NEXT,))
    now += runchecks.RETRY_MAX
    assert _pass(hub_pool, now, writer) == {}
    assert _kept(owner) == [(901, 1, None, "in_progress", None)]  # its delivery may still arrive
    _run(owner, 901, "completed", now, conclusion="success")
    now += runchecks.RETRY_MAX
    assert _pass(hub_pool, now, writer) == {}
    assert _kept(owner) == [(901, 1, None, "completed", "success")]
    assert len(writer.sent) == 2


def test_a_lost_end_that_github_took_is_not_sent_twice(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:http_502")
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {"unclear:http_502": 1}
    _delivered(owner, 42, TESTS, status="completed")
    assert _pass(hub_pool, now + runchecks.RETRY_FIRST, writer) == {}
    assert _kept(owner) == [(901, 1, 42, "completed", "success")]


def test_a_check_run_github_changes_no_more_is_followed_by_a_new_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("done", "refused:http_404")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {"refused:http_404": 1}
    assert _pass(hub_pool, now + runchecks.RETRY_FIRST, writer) == {"done": 1}
    assert writer.said() == [
        (None, "in_progress", None),
        (5001, "completed", "success"),
        (None, "completed", "success"),
    ]


def test_the_rate_limit_ends_the_pass_and_keeps_nothing(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    for run in (901, 902):
        _run(owner, run, "in_progress", clock())
    writer = Writing(RATE_LIMITED)
    assert _pass(hub_pool, clock(), writer) == {RATE_LIMITED: 1}
    assert (len(writer.sent), _kept(owner)) == (1, [])


def test_nothing_is_written_without_a_writer_its_scope_or_while_the_mirror_is_rebuilt(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    _run(owner, 901, "in_progress", clock())
    other = Writing()
    other.org = str(uuid7())
    for writer in (Writing(ready=False), Writing(known=False), Writing(permitted=False), other):
        assert _pass(hub_pool, clock(), writer) == {}
        assert writer.sent == []
    owner.execute(
        "UPDATE hub.gh_position SET clearing = true, clear_table = 'gh_pull', cleared_through = 0, replay_until = 3"
        " WHERE name = 'projector'"
    )
    assert _pass(hub_pool, clock(), Writing()) == {"rebuilding": 1}


def test_the_job_runs_where_the_hub_keeps_the_mirror(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Writing()
    monkeypatch.setattr(runchecks, "WRITER", [writer])
    monkeypatch.setattr(github_access, "client_of", lambda _context: None)
    _run(owner, 901, "in_progress", clock())
    needed = {features.GITHUB_MIRROR, features.GITHUB_MIRROR_CHECKS_MODEL}

    def swept(names: set[str]) -> dict[str, int]:
        config = SimpleNamespace(features=features.Switches("dev", frozenset(names)))
        return runchecks.sweep(SimpleNamespace(pool=hub_pool, clock=clock, config=config))

    for missing in needed:
        assert swept(needed - {missing}) == {}
    assert writer.sent == []
    assert swept(needed) == {"done": 1}
    [job] = runchecks.JOBS
    assert (job.name, job.interval_seconds) == ("prflow.run_checks", 15.0)
    assert runchecks.POSTS * 60 / job.interval_seconds + 60 < 80  # beside the entry of the light checks


class Reading:
    """The hub's central read client: its budget and one answer."""

    def __init__(self, answer: Any, state: str = "ok") -> None:
        self.answer = answer
        self.guard = SimpleNamespace(state=lambda _now: state)
        self.paths: list[tuple[str, bool]] = []

    async def rest(self, path: str, *, keep: bool) -> Any:
        self.paths.append((path, keep))
        if isinstance(self.answer, GitHubAppError):
            raise self.answer
        return SimpleNamespace(data=self.answer)


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({"status": "completed", "conclusion": "failure"}, ("completed", "failure")),
        ({"status": "in_progress", "conclusion": None}, ("in_progress", None)),
        (GitHubAppError("not_found"), ("completed", "cancelled")),  # a run GitHub has no more
    ],
)
def test_the_real_state_of_a_run_is_read_through_the_central_client(
    clock: FixedClock, answer: Any, state: tuple[str, str | None]
) -> None:
    app = Reading(answer)
    ask = runchecks._ask_of(app, clock())
    assert ask is not None
    assert ask(REPO, 901) == state
    assert app.paths == [(f"/repos/{REPO}/actions/runs/901", False)]


@pytest.mark.parametrize("answer", [None, {}, {"status": 3}, GitHubAppError("unreachable")])
def test_an_answer_that_names_no_state_is_an_error(clock: FixedClock, answer: Any) -> None:
    ask = runchecks._ask_of(Reading(answer), clock())
    assert ask is not None
    with pytest.raises(GitHubAppError):
        ask(REPO, 901)


def test_no_read_is_spent_without_a_client_or_while_its_budget_is_low(clock: FixedClock) -> None:
    assert runchecks._ask_of(None, clock()) is None
    assert runchecks._ask_of(Reading({}, state="slow"), clock()) is None


# --- the writer -----------------------------------------------------------------------------------------------------

PATH = f"/repos/{REPO}/check-runs"
SHOWN: Body = {
    "name": TESTS,
    "head_sha": HEAD,
    "status": "in_progress",
    "details_url": f"https://github.com/{REPO}/actions/runs/901",
    "output": {"title": "running", "summary": "running"},
}


def _writer(provider: Provider | None) -> CheckWriter:
    source: Any = lambda: provider  # noqa: E731 - the fake stands for the shared provider (`shared.current`)
    return CheckWriter(source, lambda: None)


class Answers(Provider):
    """The provider whose client answers one check run request."""

    def __init__(self, answer: Any, data: Any = None) -> None:
        super().__init__()
        self.answer, self.data = answer, data

    def role(self, role: str) -> Any:
        def request(method: str, path: str, *, json: Any) -> Any:
            self.calls.append((method, path, json))
            if isinstance(self.answer, DfxAppError):
                raise self.answer
            return SimpleNamespace(status=self.answer, data=self.data)

        def client(operation: str, repo: str, *, tenant: str) -> Any:
            self.clients.append((role, operation, repo, tenant))
            return SimpleNamespace(request=request)

        return SimpleNamespace(client=client)


def test_a_check_run_is_created_on_its_commit_and_changed_by_its_id() -> None:
    provider = Answers(201, {"id": 5001})
    assert _writer(provider).send(str(ORG), REPO, None, SHOWN) == ("done", 5001)
    assert provider.clients == [("coordinator", "run.display", REPO, str(ORG))]
    assert provider.calls == [("POST", PATH, SHOWN)]
    provider = Answers(200, {"id": 5001})
    assert _writer(provider).send(str(ORG), REPO, 5001, SHOWN) == ("done", 5001)
    [(method, path, body)] = provider.calls
    assert (method, path) == ("PATCH", f"{PATH}/5001")
    assert body == {key: value for key, value in SHOWN.items() if key != "head_sha"}
    assert display.refusal("PATCH", body, APPROVAL) is None


@pytest.mark.parametrize(
    ("answer", "data", "ident", "outcome"),
    [
        (201, None, None, ("unclear:no_id", None)),
        (201, {"id": True}, None, ("unclear:no_id", None)),
        (200, None, 7, ("done", 7)),
        (404, None, 7, ("refused:http_404", 7)),
        (422, None, None, ("refused:http_422", None)),
        (502, None, 7, ("unclear:http_502", 7)),
        (DfxAppError("rate_limited"), None, None, (RATE_LIMITED, None)),
        (DfxAppError("provider_busy"), None, 7, (RATE_LIMITED, 7)),
        (DfxAppError("permission_missing"), None, None, ("held:permission_missing", None)),
    ],
)
def test_the_outcome_of_a_write_names_what_happened(
    answer: Any, data: Any, ident: int | None, outcome: tuple[str, int | None]
) -> None:
    assert _writer(Answers(answer, data)).send(str(ORG), REPO, ident, SHOWN) == outcome


def test_a_write_without_a_usable_answer_is_unclear_and_one_without_a_provider_is_held() -> None:
    lost = sorted(SENT - checkrun.LIMITED)[0]
    assert _writer(Answers(DfxAppError(lost))).send(str(ORG), REPO, None, SHOWN) == (f"unclear:{lost}", None)
    unsent = DfxAppError(lost, unsent=True)
    assert _writer(Answers(unsent)).send(str(ORG), REPO, None, SHOWN) == (f"held:{lost}", None)
    assert _writer(None).send(str(ORG), REPO, 7, SHOWN) == ("held:no_provider", 7)


def test_the_shipped_writer_has_no_provider_outside_production() -> None:
    assert isinstance(runchecks.WRITER[0], CheckWriter)
    assert not runchecks.WRITER[0].available()
