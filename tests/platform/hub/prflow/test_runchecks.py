"""U-HUB-prflow run_checks (ADR-3794; `agent_hub.prflow.runchecks`): one check run of the App for each run started by
`workflow_dispatch` on the head of an open pull request, `in_progress` while the run goes and with its conclusion after.

Against a real PostgreSQL with a fake writer: which runs get one, under which name, what each costs, that none says for
ever that its run goes and none is sent before the hub stored it, and what happens to a failed write. The writer
(`checkrun`) against a fake provider."""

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

from agent_hub import features
from agent_hub.coordinator.writes import RATE_LIMITED, SENT
from agent_hub.crypto.ids import uuid7
from agent_hub.deliveryledger import ledger
from agent_hub.dfx_app import display
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.prflow import checkrun, live, runchecks, store
from agent_hub.prflow.checkrun import CheckWriter
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_dispatch import Provider
from tests.platform.hub.prflow.test_live import HEAD, NEXT, ORG, REPO, Pool, _seed

Connection = psycopg.Connection[Any]
DELIVERED = (
    "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest, received_at)"
    " VALUES (%s, %s, %s, 'workflow_run', '{}', %s, %s, %s, %s)"
)
MIRROR_ID = 70
LOGIN = REPO.split("/", maxsplit=1)[0]
APPROVAL = frozenset({"agent/approval"})
TESTS = "test"
Body = dict[str, Any]


class Stopped(BaseException):
    """The end of the hub's process."""


class Writing:
    """The job's writer: keeps every check run it is given, holds each to the form the provider lets through, and
    answers `outcomes` in turn, then `done` with GitHub's ID of the check run."""

    def __init__(self, *outcomes: str, ready: bool = True, known: bool = True, permitted: bool = True) -> None:
        self.sent: list[tuple[int | None, Body]] = []
        self.outcomes = list(outcomes)
        self.ready, self.scope_known, self.permitted = ready, known, permitted
        self.org = str(ORG).lower()
        self.lost: set[str] = set()
        """The repositories the App lost."""
        self.idents = itertools.count(5001)
        self.stops = False
        """The hub stops after the request went out, before its answer."""

    def available(self) -> bool:
        return self.ready

    def known(self) -> bool:
        return self.scope_known

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def permits(self, org: str, repo: str) -> bool:
        return self.permitted and org == self.org and repo not in self.lost

    def send(self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]) -> tuple[str, int | None]:
        assert (org, repo) == (str(ORG).lower(), REPO)
        assert display.refusal("POST", body, APPROVAL) is None
        self.sent.append((ident, dict(body)))
        if self.stops:
            raise Stopped
        outcome = self.outcomes.pop(0) if self.outcomes else "done"
        return outcome, ident if ident is not None or outcome != "done" else next(self.idents)

    def said(self) -> list[tuple[int | None, str, str | None]]:
        """Each write: the check run it changed, None for a new one, its state and its conclusion."""
        return [(ident, body["status"], body.get("conclusion")) for ident, body in self.sent]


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
    title: str | None = None,
) -> None:
    """The run as the mirror keeps its newest delivery, of `at`; with `title` the delivery is stored as well."""
    seq = 1
    if title is not None:
        body = json.dumps({"workflow_run": {"id": run, "display_title": title}}).encode()
        seq = run
        owner.execute(DELIVERED, (seq, f"invented-{seq}", uuid7(), body, len(body), b"\x00" * 32, at))
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, workflow_name,"
        " check_suite_id, status, conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of,"
        " written_at, source) VALUES (%s, %s, %s, %s, '.github/workflows/due-tests.yml', %s, 1, %s, %s, '{}', %s, %s,"
        " %s, %s, %s, %s, now(), 'delivery') ON CONFLICT (id, attempt, owner) DO UPDATE SET status = EXCLUDED.status,"
        " conclusion = EXCLUDED.conclusion, as_of = EXCLUDED.as_of",
        (run, MIRROR_ID, head, attempt, name, status, conclusion, at, event, LOGIN, b"\x00" * 32, seq, at),
    )


def _delivered(
    owner: Connection,
    ident: int,
    name: str,
    *,
    status: str = "in_progress",
    app: int | None = None,
    sent_for: str | None = "901:1",
    conclusion: str = "success",
) -> None:
    """The mirror's row of a check run on the head, with the delivery that names the run and the attempt it was sent for
    in `external_id`."""
    check = {"id": ident, "name": name, "external_id": sent_for or "", "output": {"title": 'an "external_id"'}}
    body = json.dumps({"action": "created", "check_run": check}).encode()
    owner.execute(DELIVERED, (ident, f"invented-{ident}", uuid7(), body, len(body), b"\x00" * 32, "2026-12-28T12:00Z"))
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, suite_id, status,"
        " conclusion, owner, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, 'invented', 5,"
        " %s, %s, %s, %s, %s, now(), now(), 'delivery')",
        (
            *(ident, MIRROR_ID, HEAD, name, display.app()[0] if app is None else app, status),
            *(conclusion if status == "completed" else None, LOGIN, b"\x00" * 32, ident),
        ),
    )


def _kept(owner: Connection) -> list[tuple[Any, ...]]:
    return owner.execute(
        "SELECT run_id, attempt, check_run_id, state, conclusion FROM hub.core_run_check ORDER BY run_id"
    ).fetchall()


@pytest.fixture(autouse=True)
def _nothing_tried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runchecks, "_TRIED", {})
    monkeypatch.setattr(runchecks, "_LATE_AFTER", [store.FIRST])
    monkeypatch.setattr(runchecks, "_SCANNED", [runchecks._START])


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


def _pass(pool: Pool, now: datetime, writer: Writing, pace: live.Pace | None = None) -> dict[str, int]:
    return runchecks.run_pass(pool, now, writer, pace)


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


def test_a_run_whose_end_never_arrives_is_closed_after_a_bound_and_never_as_passed(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """The owner's rule of ADR-3794: a check run never says for ever that its run goes; the job reads the database alone
    (E-93)."""
    now, writer = clock(), Writing()
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    assert _pass(hub_pool, now + runchecks.NO_END - timedelta(seconds=1), writer) == {}
    assert _pass(hub_pool, now + runchecks.NO_END, writer) == {"done": 1}
    ident, body = writer.sent[-1]
    assert (ident, body["status"], body["conclusion"]) == (5001, "completed", "cancelled")
    assert body["output"]["title"] == "no end arrived"
    assert "completed_at" not in body
    assert _pass(hub_pool, now + timedelta(days=30), writer) == {}
    # GitHub sends a lost delivery again for three days: the bound waits for the last of them
    assert timedelta(seconds=ledger.WINDOW_SECONDS) < runchecks.NO_END


def test_news_of_a_run_and_a_failed_write_do_not_change_when_its_end_is_given_up(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout", "unclear:timeout", "unclear:timeout")
    _run(owner, 901, "in_progress", now)
    for after in (timedelta(0), timedelta(days=1), timedelta(days=2)):
        assert _pass(hub_pool, now + after, writer) == {"unclear:timeout": 1}
    _run(owner, 901, "in_progress", now + timedelta(days=2))  # a delivery that says that it goes
    assert _pass(hub_pool, now + timedelta(days=5), writer) == {"done": 1}
    assert _pass(hub_pool, now + timedelta(days=6) - timedelta(seconds=1), writer) == {}
    assert _pass(hub_pool, now + timedelta(days=6), writer) == {"done": 1}
    assert writer.said()[-1] == (5001, "completed", "cancelled")


def test_a_creation_github_never_confirmed_is_given_up_without_a_write(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    assert _pass(hub_pool, now + runchecks.NO_END, writer) == {}
    assert _kept(owner) == [(901, 1, None, "completed", "cancelled")]
    assert len(writer.sent) == 1


def test_an_end_that_arrives_after_the_bound_still_shows(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    now += runchecks.NO_END
    _pass(hub_pool, now, writer)
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said()[-1] == (None, "completed", "success")
    assert _pass(hub_pool, now, writer) == {}


@pytest.mark.parametrize(
    "moved",
    [
        None,
        "UPDATE hub.core_pull SET state = 'merged', closed_at = now()",
        f"UPDATE hub.core_pull SET head_sha = '{NEXT}'",
    ],
)
def test_a_late_end_shows_with_its_old_time_and_on_a_commit_left_behind(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, moved: str | None
) -> None:
    """ADR-3794 point 3. Red before: only an end younger than a day on an open head was seen, and a delivery GitHub
    sends again carries the time of the event."""
    begun, writer = clock(), Writing()
    _run(owner, 901, "in_progress", begun)
    _pass(hub_pool, begun, writer)
    now = begun + runchecks.NO_END
    _pass(hub_pool, now, writer)
    if moved is not None:
        owner.execute(moved)
    _run(owner, 901, "completed", begun + timedelta(minutes=9), conclusion="failure")
    now += timedelta(minutes=1)
    assert _pass(hub_pool, now, writer) == {"done": 1}
    ident, body = writer.sent[-1]
    assert (ident, body["name"], body["head_sha"]) == (None, TESTS, HEAD)
    assert (body["status"], body["conclusion"]) == ("completed", "failure")
    assert _kept(owner) == [(901, 1, 5002, "completed", "failure")]
    assert _pass(hub_pool, now + timedelta(days=1), writer) == {}


@pytest.mark.parametrize("attempt", [1, 2])
def test_a_late_end_whose_write_failed_is_sent_again(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, attempt: int
) -> None:
    """Also the end of a later attempt, and one a stopped hub had sent, whose check run is found."""
    begun, writer = clock(), Writing("done", "done", "held:unreachable", RATE_LIMITED, "unclear:timeout")
    _run(owner, 901, "in_progress", begun)
    _pass(hub_pool, begun, writer)
    now = begun + runchecks.NO_END
    _pass(hub_pool, now, writer)
    owner.execute("UPDATE hub.core_pull SET state = 'merged', closed_at = now()")
    _run(owner, 901, "completed", begun, conclusion="success", attempt=attempt)
    for outcome in ("held:unreachable", RATE_LIMITED, "unclear:timeout"):
        assert _pass(hub_pool, now, writer) == {outcome: 1}
        now += runchecks.RETRY_MAX
    _delivered(owner, 42, TESTS, status="completed", sent_for=f"901:{attempt}")
    assert _pass(hub_pool, now, writer) == {}
    assert _kept(owner) == [(901, attempt, 42, "completed", "success")]


def test_every_late_end_is_found_by_windows_of_the_check_runs(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass looks through `LATE_SCAN` check runs and the next one goes on behind them, whatever stands there."""
    begun, writer = clock(), Writing()
    for run in range(901, 906):
        _run(owner, run, "in_progress", begun)
    _pass(hub_pool, begun, writer)
    now = begun + runchecks.NO_END
    _pass(hub_pool, now, writer)
    monkeypatch.setattr(runchecks, "LATE_SCAN", 2)
    monkeypatch.setattr(runchecks, "_LATE_AFTER", [store.FIRST])
    _run(owner, 905, "completed", begun, conclusion="success")
    assert [_pass(hub_pool, now, writer) for _ in range(3)] == [{}, {}, {"done": 1}]
    _run(owner, 901, "completed", begun, conclusion="failure")
    assert _pass(hub_pool, now, writer) == {"done": 1}  # begun anew
    assert [(ended, body) for _, ended, body in writer.said()[-2:]] == [
        ("completed", "success"),
        ("completed", "failure"),
    ]


def test_the_check_runs_of_a_repository_the_app_lost_hold_up_no_other(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: a full page of the oldest rows, none of which may be written, was read again by every pass."""
    now, writer = clock(), Writing()
    monkeypatch.setattr(runchecks, "PAGE", 3)
    lost = f"{LOGIN}/lost"
    other = _seed(owner, name=lost, head=NEXT)
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (71, %s, 70, %s, %s, false, false, false, 'develop', %s,"
        " 1, now(), now(), 'delivery')",
        (LOGIN, LOGIN, lost, b"\x00" * 32),
    )
    for run in range(801, 807):
        owner.execute(
            "INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state,"
            " posted_at) VALUES (%s, %s, %s, %s, 1, 'test', %s, 'in_progress', %s)",
            (other, run, ORG, NEXT, run, now - timedelta(days=30)),
        )
    writer.lost.add(lost)
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said() == [(None, "in_progress", None), (5001, "completed", "success")]
    kept = "SELECT count(*) FROM hub.core_run_check WHERE repo_id = %s AND state = 'in_progress'"
    assert owner.execute(kept, (other,)).fetchone() == (6,)


def test_a_hub_that_stops_between_the_request_and_its_answer_leaves_no_check_run_behind(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, stopped = clock(), Writing()
    stopped.stops = True
    _run(owner, 901, "in_progress", now)
    with pytest.raises(Stopped):
        _pass(hub_pool, now, stopped)
    assert len(stopped.sent) == 1
    assert _kept(owner) == [(901, 1, None, "in_progress", None)]  # stored before the request
    _delivered(owner, 42, TESTS)
    writer = Writing()
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {}  # its own check run is found: no second one
    assert _kept(owner) == [(901, 1, 42, "in_progress", None)]
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said() == [(42, "completed", "success")]


def test_the_check_run_of_a_stopped_hub_is_closed_also_on_a_commit_left_behind(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, stopped, writer = clock(), Writing(), Writing()
    stopped.stops = True
    _run(owner, 901, "in_progress", now)
    with pytest.raises(Stopped):
        _pass(hub_pool, now, stopped)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s", (NEXT,))
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {}  # not in the mirror yet, and no new one on a commit left behind
    _delivered(owner, 42, TESTS)
    _run(owner, 901, "completed", now, conclusion="failure")
    now += runchecks.RETRY_MAX
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said() == [(42, "completed", "failure")]


def test_a_stopped_hub_s_result_is_not_sent_twice(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, stopped, writer = clock(), Writing(), Writing()
    stopped.stops = True
    _run(owner, 901, "completed", now, conclusion="success")
    with pytest.raises(Stopped):
        _pass(hub_pool, now, stopped)
    _delivered(owner, 42, TESTS, status="completed")
    assert _pass(hub_pool, now + runchecks.RETRY_FIRST, writer) == {}
    assert _kept(owner) == [(901, 1, 42, "completed", "success")]


@pytest.mark.parametrize("outcome", ["held:unreachable", "refused:http_403", RATE_LIMITED])
def test_a_creation_github_did_not_take_leaves_what_was_stored_before(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, outcome: str
) -> None:
    now, writer = clock(), Writing("done", "done", outcome, "unclear:timeout", outcome)
    _run(owner, 901, "completed", now, conclusion="failure")
    _pass(hub_pool, now, writer)
    before = _kept(owner)
    _run(owner, 902, "in_progress", now)
    _pass(hub_pool, now, writer)
    _run(owner, 901, "in_progress", now, attempt=2)
    assert _pass(hub_pool, now, writer) == {outcome: 1}
    assert _kept(owner)[:1] == before == [(901, 1, 5001, "completed", "failure")]
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    now += runchecks.RETRY_MAX
    assert _pass(hub_pool, now, writer) == {outcome: 1}
    # the creation without an answer may still be there, so its doubt stays
    assert _kept(owner)[:1] == [(901, 2, None, "in_progress", None)]
    _delivered(owner, 42, TESTS)
    assert _pass(hub_pool, now + runchecks.RETRY_MAX, writer) == {}
    assert _kept(owner)[:1] == [(901, 2, 42, "in_progress", None)]


def test_a_found_check_run_whose_change_failed_is_not_followed_by_a_second_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout", "held:unreachable")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    _delivered(owner, 42, TESTS)
    _run(owner, 901, "completed", now, conclusion="success")
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {"held:unreachable": 1}
    assert _pass(hub_pool, now + runchecks.RETRY_MAX, writer) == {"done": 1}
    assert [ident for ident, _, _ in writer.said()] == [None, 42, 42]


OTHER_HEAD = "f" * 40


@pytest.mark.usefixtures("repo")
@pytest.mark.parametrize(
    ("run", "shown"),
    [
        ((f"platform-pr-check for {OTHER_HEAD}", "completed", "failure"), False),
        ((f"platform-pr-check for {OTHER_HEAD}", "in_progress", None), False),
        ((f"platform-pr-check for {OTHER_HEAD}", "completed", "success"), True),  # a refused run never succeeds
        ((f"platform-pr-check for {HEAD}", "completed", "failure"), True),
        ((f"from {OTHER_HEAD} to {HEAD}", "completed", "failure"), True),  # it names no one commit
        (("due tests", "completed", "failure"), True),
    ],
)
def test_a_run_a_start_of_another_head_sent_here_is_not_shown(
    hub_pool: Pool, owner: Connection, clock: FixedClock, run: tuple[str, str, str | None], shown: bool
) -> None:
    (title, status, conclusion), writer = run, Writing()
    _run(owner, 901, status, clock(), conclusion=conclusion, title=title)
    assert _pass(hub_pool, clock(), writer) == ({"done": 1} if shown else {})


def test_the_writes_share_one_budget_and_the_ends_go_first(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    _run(owner, 902, "in_progress", now)
    _pass(hub_pool, now, writer)
    _run(owner, 900, "completed", now, conclusion="success")
    _run(owner, 901, "in_progress", now)
    _run(owner, 902, "completed", now, conclusion="failure")
    pace = live.Pace(burst=live.ENTRY_KEEP + 2, seconds=10)
    assert _pass(hub_pool, now, writer, pace) == {"done": 2, "later": 1}
    assert writer.said()[1:] == [(5001, "completed", "failure"), (None, "in_progress", None)]
    assert _pass(hub_pool, now + timedelta(seconds=9), writer, pace) == {"later": 1}
    assert _pass(hub_pool, now + timedelta(seconds=10), writer, pace) == {"done": 1}
    assert writer.said()[-1] == (None, "completed", "success")
    assert not pace.room(now + timedelta(seconds=10), live.ENTRY_KEEP)


def test_an_hour_of_writes_stays_below_github_s_limit(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """GitHub allows 80 content-creating requests a minute and 500 an hour, of all the hub's writes together."""
    now, writer, pace = clock(), Writing(), live.Pace()
    for run in range(1000, 1420):
        _run(owner, run, "in_progress", now)
    for second in range(0, 3600, 300):
        _pass(hub_pool, now + timedelta(seconds=second), writer, pace)
        if second == 0:
            assert len(writer.sent) <= live.PACE_BURST - live.ENTRY_KEEP < 80
    assert len(writer.sent) <= live.PACE_BURST + 3600 / live.PACE_SECONDS < 500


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


def test_the_check_run_of_an_earlier_attempt_is_not_taken_for_the_result_of_a_later_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: the failed check run of attempt 1 was taken for the one of attempt 3, which passed and was never
    sent."""
    now, writer = clock(), Writing("unclear:timeout")
    _delivered(owner, 41, TESTS, status="completed", conclusion="failure")
    _delivered(owner, 40, TESTS, sent_for="902:3")  # another run of the same workflow
    _run(owner, 901, "completed", now, conclusion="success", attempt=3)
    assert _pass(hub_pool, now, writer) == {"unclear:timeout": 1}
    assert _pass(hub_pool, now + runchecks.RETRY_FIRST, writer) == {"done": 1}
    assert writer.said() == [(None, "completed", "success")] * 2
    assert _kept(owner) == [(901, 3, 5001, "completed", "success")]


def test_an_unfinished_check_run_of_the_run_is_ended_and_not_taken_as_ended(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("unclear:timeout")
    _run(owner, 901, "completed", now, conclusion="success", attempt=2)
    _pass(hub_pool, now, writer)
    _delivered(owner, 42, TESTS)
    assert _pass(hub_pool, now + runchecks.RETRY_FIRST, writer) == {"done": 1}
    assert writer.said()[-1] == (42, "completed", "success")


def test_a_creation_whose_delivery_comes_after_the_second_one_is_closed_with_the_result(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: nothing named the first check run, so it said "running" until GitHub ended it after 14 days."""
    now, writer = clock(), Writing("unclear:timeout")
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    now += runchecks.RETRY_FIRST
    assert _pass(hub_pool, now, writer) == {"done": 1}  # not in the mirror yet, so a second one is made
    _delivered(owner, 42, TESTS)
    _delivered(owner, 5001, TESTS)
    _delivered(owner, 43, "agent/approval")  # no display, so never touched
    _delivered(owner, 44, TESTS, app=15368)
    assert _pass(hub_pool, now + runchecks.SETTLED, writer) == {}  # it says the truth while the run goes
    _run(owner, 901, "completed", now, conclusion="failure")
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {}
    now += runchecks.SETTLED
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert writer.said()[-2:] == [(5001, "completed", "failure"), (42, "completed", "failure")]
    assert _pass(hub_pool, now, writer) == {}  # until the delivery of its end arrives
    assert _pass(hub_pool, now + runchecks.TRIED_FOR, writer) == {"done": 1}


def test_a_late_entry_of_the_light_checks_is_closed_with_their_result(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    owner.execute(
        "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description, target_url,"
        " run_id, posted_at, form, check_run_id) VALUES (%s, %s, %s, 7, '{ci.yml}', 'error', 'cancelled',"
        " 'https://hub.invented.example/p', 901, %s, 'check_run', 50)",
        (repo, HEAD, ORG, now - runchecks.SETTLED),
    )
    for shown in (49, 50):
        _delivered(owner, shown, "agent/light-checks", sent_for=None)
    assert _pass(hub_pool, now, writer) == {"done": 1}
    [(ident, body)] = writer.sent
    assert (ident, body["conclusion"], body["output"]["title"]) == (49, "cancelled", "cancelled")


def test_the_strays_take_only_what_is_left_of_the_budget(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing()
    _run(owner, 901, "completed", now, conclusion="success")
    _pass(hub_pool, now, writer)
    for ident in (41, 42):
        _delivered(owner, ident, TESTS)
    now += runchecks.SETTLED
    assert _pass(hub_pool, now, Writing(permitted=False)) == {}
    pace = live.Pace()
    assert pace.room(now)
    pace.spend(live.PACE_BURST - live.ENTRY_KEEP)
    assert _pass(hub_pool, now, writer, pace) == {}
    pace = live.Pace()
    assert _pass(hub_pool, now, Writing(RATE_LIMITED), pace) == {RATE_LIMITED: 1}
    assert not pace.room(now)
    assert _pass(hub_pool, now, writer) == {"done": 2}


def test_the_look_for_strays_goes_on_in_the_next_pass_and_begins_again_behind_the_last_one(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One pass looks through `SCAN` check runs at most: entries that wait for good never keep a stray from its turn."""
    monkeypatch.setattr(runchecks, "SCAN", 2)
    now, writer = clock(), Writing()
    _run(owner, 901, "completed", now, conclusion="success")
    _pass(hub_pool, now, writer)
    for ident in (41, 42, 43, 44):
        _delivered(owner, ident, "agent/light-checks", status="queued", sent_for=None)
    for ident in (45, 46):
        _delivered(owner, ident, TESTS)
    now += runchecks.SETTLED
    assert [_pass(hub_pool, now, writer) for _ in range(2)] == [{}, {}]
    # a pass without room for all it found goes on after the one it closed
    assert _pass(hub_pool, now, writer, _room_for_one(now)) == {"done": 1}
    assert _pass(hub_pool, now, writer) == {"done": 1}
    assert [ident for ident, _ in writer.sent[1:]] == [45, 46]
    assert runchecks._SCANNED == [runchecks._START]  # behind the last one
    assert _pass(hub_pool, now, writer) == {}


def _room_for_one(now: datetime) -> live.Pace:
    """A budget that is used up after one more write."""
    pace = live.Pace()
    assert pace.room(now)
    pace.spend(live.PACE_BURST - live.ENTRY_KEEP - 1)
    return pace


def test_strays_that_stay_never_keep_a_later_one_from_its_turn(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: a pass that ran out of budget began again at the same place, and once `TRIED_FOR` was over the first
    strays, whose writes fail, took the budget again, so the later ones were never tried."""
    now, writer = clock(), Writing()
    _run(owner, 901, "completed", now, conclusion="success")
    _pass(hub_pool, now, writer)
    for ident in (41, 42, 43, 44):
        _delivered(owner, ident, TESTS)
    now += runchecks.SETTLED
    failed = "held:unreachable"
    writer.outcomes = [failed, failed, RATE_LIMITED, *[failed] * 4]
    outcomes = []
    for _ in range(7):
        outcomes.append(_pass(hub_pool, now, writer, _room_for_one(now)))
        now += runchecks.TRIED_FOR * 0.6  # the one before the last may be tried again
    # the one GitHub's rate limit refused is the next one's turn again, and behind the last one the first one's
    assert [ident for ident, _ in writer.sent[1:]] == [41, 42, 43, 43, 44, 41, 42]
    assert outcomes == [{failed: 1}, {failed: 1}, {RATE_LIMITED: 1}, *[{failed: 1}] * 4]


def test_a_run_of_another_branch_on_the_same_commit_is_not_shown(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    """Red before: a start on a helper branch, refused there, showed as failed on the pull request."""
    now, writer = clock(), Writing()
    _run(owner, 901, "completed", now, conclusion="failure")
    owner.execute("UPDATE hub.gh_workflow_run SET head_branch = 'helper'")
    assert _pass(hub_pool, now, writer) == {}
    owner.execute("UPDATE hub.gh_workflow_run SET head_branch = (SELECT head FROM hub.core_pull LIMIT 1)")
    assert _pass(hub_pool, now, writer) == {"done": 1}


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


def test_the_rate_limit_ends_the_pass_and_holds_the_budget(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now = clock()
    for run in (901, 902):
        _run(owner, run, "in_progress", now)
    writer, pace = Writing(RATE_LIMITED), live.Pace()
    assert _pass(hub_pool, now, writer, pace) == {RATE_LIMITED: 1}
    assert len(writer.sent) == 1
    assert _kept(owner) == [(901, 1, None, None, None)]  # GitHub shows nothing of it, and no try was used up
    assert owner.execute("SELECT tries, next_at, failure FROM hub.core_run_check").fetchall() == [(0, None, None)]
    assert _pass(hub_pool, now + live.HOLD - timedelta(seconds=1), writer, pace) == {"later": 2}
    assert _pass(hub_pool, now + live.HOLD, writer, pace) == {"done": 2}


def test_the_rate_limit_at_an_end_changes_nothing_that_is_stored(
    hub_pool: Pool, owner: Connection, clock: FixedClock, repo: UUID
) -> None:
    now, writer = clock(), Writing("done", RATE_LIMITED)
    _run(owner, 901, "in_progress", now)
    _pass(hub_pool, now, writer)
    before = _kept(owner)
    _run(owner, 901, "completed", now, conclusion="success")
    assert _pass(hub_pool, now, writer) == {RATE_LIMITED: 1}
    assert _kept(owner) == before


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
    monkeypatch.setattr(live, "PACE", [live.Pace()])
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
    assert not live.PACE[0].room(clock(), live.PACE_BURST - 1)  # the write is booked in the budget all jobs share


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
        (201, {"id": 2**63 - 1}, None, ("done", 2**63 - 1)),
        (201, {"id": 2**63}, None, ("unclear:no_id", None)),
        (200, {"id": 2**63}, 7, ("done", 7)),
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
