"""U-HUB-release (docs/platform/pull-request-records.md, "How a release gate learns the result"): the job
`release.records` writes the result of each finished review of a release a person started as one commit status on
exactly its head (`agent_hub.release.record_status`), through the operation `status.release` of DFX Agent's App.

Which results are written and which are not, that a result GitHub did not take is sent again and one it took never, that
a returned head and a second review get their status, what the status says, and what the operation may write at all."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from agent_hub.coordinator import machine
from agent_hub.dfx_app import identity, provider
from agent_hub.dfx_app.provider import DfxAppError, ScopedClient
from agent_hub.release import jobs, record_status
from agent_hub.release.record_status import CONTEXTS, Result, StatusWriter
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import repo_id, set_pull
from tests.platform.hub.release.support import HEAD, NUMBER
from tests.platform.hub.release.test_release_reviews import MINUTE, NEXT, RELEASE, SECURITY, Page, second_pull

ORIGIN = "https://agent.example.org"
STORED = "dfxswiss/agent"
PASS, FAIL = "success", "failure"


@pytest.fixture(autouse=True)
def nothing_waits() -> Iterator[None]:
    record_status._WAITING.clear()
    yield
    record_status._WAITING.clear()


@pytest.fixture
def page(checkpoints: Checkpoints) -> Page:
    return Page.opened(checkpoints)


class Writer:
    """A double of `StatusWriter`: it keeps what it is asked to write and answers `outcome`, or raises it."""

    def __init__(self, page: Page, outcome: str | Exception = machine.DONE_WRITE) -> None:
        self.org = str(page.desk.org)
        self.outcome = outcome
        self.ready = self.scope = self.reaches = True
        self.sent: list[tuple[str, str, str]] = []
        self.bodies: list[dict[str, str]] = []

    def available(self) -> bool:
        return self.ready

    def known(self) -> bool:
        return self.scope

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def permits(self, org: str, repo: str) -> bool:
        assert (org, repo) == (self.org, STORED)
        return self.reaches

    def status(self, result: Result, body: dict[str, str]) -> str:
        self.sent.append((result.head, body["context"], body["state"]))
        self.bodies.append(body)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def run(page: Page, writer: Any) -> dict[str, int]:
    hub = page.desk.hub
    return record_status.run_pass(hub.pool, hub.clock(), writer, ORIGIN)


def posted(page: Page) -> list[bool]:
    """Per review, in the order of their start, whether its status is written."""
    return [
        bool(found)
        for (found,) in page.desk.rows(
            "SELECT posted_at IS NOT NULL FROM hub.release_review_run ORDER BY created_at, task_id"
        )
    ]


def belongs(page: Page, task: str, number: int) -> None:
    """The review is one of the release pull request `number`: one pull request of a head is open at a time."""
    page.desk.execute("UPDATE hub.release_review_run SET number = %s WHERE task_id = %s", number, task)


# ---------------------------------------------------------------------------------------------------- what is written


def test_the_result_of_each_review_is_written_once_on_its_head(page: Page) -> None:
    writer = Writer(page)
    _task, release = page.start(RELEASE)
    _task, security = page.start(SECURITY)
    assert run(page, writer) == {}  # both run: no result
    page.result(release)
    page.result(security, SECURITY, findings=2)
    before = page.read()
    assert run(page, writer) == {machine.DONE_WRITE: 2}
    assert writer.sent == [(HEAD, CONTEXTS[RELEASE], PASS), (HEAD, CONTEXTS[SECURITY], FAIL)]
    assert posted(page) == [True, True]
    assert page.read() == before  # the page shows when the result came, not when it was written
    assert run(page, writer) == {}
    assert len(writer.sent) == 2


def test_the_status_says_passed_or_failed_and_nothing_of_the_findings(page: Page) -> None:
    writer = Writer(page)
    _task, session = page.start(SECURITY)
    page.result(session, SECURITY, findings=7)
    run(page, writer)
    assert writer.bodies == [
        {
            "context": "release record / Cloudflare security review",
            "state": "failure",
            "description": "Failed, recorded by DFX Agent.",
            "target_url": f"{ORIGIN}/github/{STORED}/pull/{NUMBER}",
        }
    ]


def test_a_second_review_of_the_head_writes_its_result_after_the_first(page: Page) -> None:
    """Also when the first was never written: only the newest result of a head counts."""
    writer = Writer(page)
    _task, first = page.start()
    page.result(first, findings=1)
    run(page, writer)
    page.desk.hub.clock.advance(MINUTE)
    _task, second = page.start()
    assert run(page, writer) == {}  # it runs: the failure stands
    page.result(second)
    run(page, writer)
    assert [state for _head, _context, state in writer.sent] == [FAIL, PASS]
    page.desk.execute("UPDATE hub.release_review_run SET posted_at = NULL")
    run(page, writer)
    assert [state for _head, _context, state in writer.sent] == [FAIL, PASS, PASS]
    assert posted(page) == [False, True]


def test_a_result_of_another_head_waits_until_the_pull_request_returns_to_it(page: Page) -> None:
    writer = Writer(page)
    _task, session = page.start()
    page.head(NEXT)
    page.result(session)
    assert run(page, writer) == {}
    page.head(HEAD)
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    assert writer.sent == [(HEAD, CONTEXTS[RELEASE], PASS)]


def test_the_newest_review_of_the_commit_decides_whichever_pull_request_it_is_of(page: Page) -> None:
    """Two release pull requests of the same head: the pass of the first never reached GitHub, the newer failure of the
    second did. The first opens again: its older pass is not written over the failure."""
    writer = Writer(page)
    second_pull(page)
    first, older = page.start()
    belongs(page, first, NUMBER + 1)
    page.desk.hub.clock.advance(MINUTE)
    second, newer = page.start()  # before the first passed: after it the commit takes no other review
    page.result(older, number=NUMBER + 1)
    page.result(newer, findings=1)
    set_pull(page.checkpoints, NUMBER + 1, state="closed")
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    assert writer.sent == [(HEAD, CONTEXTS[RELEASE], FAIL)]
    belongs(page, first, NUMBER)
    belongs(page, second, NUMBER + 1)
    assert run(page, writer) == {}
    page.desk.execute("UPDATE hub.release_review_run SET posted_at = NULL")
    assert run(page, writer) == {machine.DONE_WRITE: 1}  # the newest of the commit, also of the other pull request
    assert [state for _head, _context, state in writer.sent] == [FAIL, FAIL]
    assert posted(page) == [False, True]
    # the link shows the page with this result, not the one of the open pull request
    assert [body["target_url"].rpartition("/")[2] for body in writer.bodies] == [str(NUMBER), str(NUMBER + 1)]


def test_a_failure_that_comes_after_a_later_started_pass_is_written_over_it(page: Page) -> None:
    """Two release pull requests of the same head: the review of the first starts first and fails after the review of
    the second passed."""
    writer = Writer(page)
    first, slow = page.start()
    belongs(page, first, NUMBER + 1)
    page.desk.hub.clock.advance(MINUTE)
    second, quick = page.start()
    page.result(quick)
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    belongs(page, second, NUMBER + 1)
    belongs(page, first, NUMBER)
    page.desk.hub.clock.advance(MINUTE)
    page.result(slow, findings=1)
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    assert [state for _head, _context, state in writer.sent] == [PASS, FAIL]
    assert run(page, writer) == {}


def test_a_pass_that_was_started_before_a_failure_never_takes_it_away(page: Page) -> None:
    """Two release pull requests of the same head: the review of the first starts first and passes after the review of
    the second failed. Nobody reviewed the commit again after the failure, so it stands until somebody does."""
    writer = Writer(page)
    first, slow = page.start()
    belongs(page, first, NUMBER + 1)
    page.desk.hub.clock.advance(MINUTE)
    second, quick = page.start()
    page.result(quick, findings=1)
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    belongs(page, second, NUMBER + 1)
    belongs(page, first, NUMBER)
    page.desk.hub.clock.advance(MINUTE)
    page.result(slow)
    assert run(page, writer) == {}
    belongs(page, first, NUMBER + 1)
    belongs(page, second, NUMBER)
    page.desk.hub.clock.advance(MINUTE)
    _again, session = page.start()
    page.result(session)
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    assert [state for _head, _context, state in writer.sent] == [FAIL, PASS]


def test_two_open_pull_requests_of_one_head_get_one_status(page: Page) -> None:
    """The result is due once per open pull request, and GitHub takes one: it is of the commit."""
    writer = Writer(page)
    second_pull(page)
    _task, session = page.start()
    page.result(session)
    assert len(record_status._due(page.desk.hub.pool, writer)) == 2
    assert run(page, writer) == {machine.DONE_WRITE: 1, record_status.SUPERSEDED: 1}
    assert writer.sent == [(HEAD, CONTEXTS[RELEASE], PASS)]
    assert posted(page) == [True]
    assert run(page, writer) == {}
    assert record_status._WAITING == {}


@pytest.mark.parametrize("change", [{"state": "closed"}, {"state": "merged"}, {"base": "staging"}, {"release": False}])
def test_nothing_is_written_on_what_is_no_open_release(page: Page, change: dict[str, Any]) -> None:
    writer = Writer(page)
    _task, session = page.start()
    page.result(session)
    set_pull(page.checkpoints, NUMBER, **change)
    assert run(page, writer) == {}
    assert posted(page) == [False]


@pytest.mark.parametrize("change", ["coordinated = false", "unlisted_at = now()"])
def test_nothing_is_written_in_a_repository_the_hub_does_not_coordinate(page: Page, change: str) -> None:
    writer = Writer(page)
    _task, session = page.start()
    page.result(session)
    page.desk.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", repo_id(page.checkpoints))
    assert run(page, writer) == {}


def test_nothing_is_written_for_an_organization_the_writer_does_not_act_for(page: Page) -> None:
    writer = Writer(page)
    _task, session = page.start()
    page.result(session)
    writer.org = "01a2a311-0000-7000-8000-0000000000bb"
    assert run(page, writer) == {}


# ------------------------------------------------------------------------------------------------- until it is written


@pytest.mark.parametrize("lost", ["ready", "scope"])
def test_a_writer_that_is_not_ready_leaves_every_result_due(page: Page, lost: str) -> None:
    writer = Writer(page)
    _task, session = page.start()
    page.result(session)
    setattr(writer, lost, False)
    assert run(page, writer) == {}
    setattr(writer, lost, True)
    assert run(page, writer) == {machine.DONE_WRITE: 1}


def test_a_status_github_did_not_take_is_sent_again_after_growing_waits(page: Page) -> None:
    writer = Writer(page, "unclear:timeout")
    clock = page.desk.hub.clock
    _task, session = page.start()
    page.result(session)
    assert run(page, writer) == {"unclear:timeout": 1}
    assert posted(page) == [False]
    for wait in (30, 60, 120, 240, 480, 900, 900):
        clock.advance(wait - 1)
        assert run(page, writer) == {}, wait
        clock.advance(1)
        assert run(page, writer) == {"unclear:timeout": 1}, wait
    writer.outcome = machine.DONE_WRITE
    record_status._WAITING.clear()  # a restart of the hub sends at once
    assert run(page, writer) == {machine.DONE_WRITE: 1}
    assert posted(page) == [True]


def test_a_wait_ends_with_the_result_it_was_for(page: Page) -> None:
    writer = Writer(page, "refused:http_403")
    _task, session = page.start()
    page.result(session)
    run(page, writer)
    assert len(record_status._WAITING) == 1
    set_pull(page.checkpoints, NUMBER, state="closed")
    assert run(page, writer) == {}
    assert record_status._WAITING == {}


def test_one_failure_never_stops_the_other_result(page: Page) -> None:
    class Once(Writer):
        def status(self, result: Result, body: dict[str, str]) -> str:
            super().status(result, body)
            if result.type == RELEASE:
                raise RuntimeError("broken")
            return machine.DONE_WRITE

    _task, release = page.start(RELEASE)
    _task, security = page.start(SECURITY)
    page.result(release)
    page.result(security, SECURITY)
    assert run(page, Once(page)) == {"failed": 1, machine.DONE_WRITE: 1}
    assert posted(page) == [False, True]


@pytest.mark.parametrize("change", ["head", "newer"])
def test_a_result_that_is_no_longer_due_when_its_turn_comes_is_not_sent(page: Page, change: str) -> None:
    """While the first status of a pass is written, the head moves, or a newer review of the second type passes and
    another process of the hub writes it: the older failure is not sent after it."""

    class Slow(Writer):
        def status(self, result: Result, body: dict[str, str]) -> str:
            if result.type == RELEASE and change == "head":
                page.head(NEXT)
            elif result.type == RELEASE:
                page.desk.hub.clock.advance(MINUTE)
                _task, newer = page.start(SECURITY)
                page.result(newer, SECURITY)
                page.desk.execute(
                    "UPDATE hub.release_review_run SET posted_at = now() WHERE type = %s AND state = 'passed'", SECURITY
                )
            return super().status(result, body)

    _task, release = page.start(RELEASE)
    _task, security = page.start(SECURITY)
    page.result(release)
    page.result(security, SECURITY, findings=1)
    writer = Slow(page)
    assert run(page, writer) == {machine.DONE_WRITE: 1, record_status.SUPERSEDED: 1}
    assert writer.sent == [(HEAD, CONTEXTS[RELEASE], PASS)]
    assert record_status._WAITING == {}


def test_a_repository_outside_the_scope_is_never_written(page: Page) -> None:
    writer = Writer(page)
    writer.reaches = False
    _task, session = page.start()
    page.result(session)
    assert run(page, writer) == {"refused:not_found": 1}
    assert writer.sent == []


def test_the_job_runs_with_the_hubs_address(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    writer = Writer(page)
    monkeypatch.setattr(record_status, "WRITER", [writer])
    _task, session = page.start()
    page.result(session)
    [job] = [job for job in jobs.JOBS if job.name == "release.records"]
    hub = page.desk.hub
    config = SimpleNamespace(public=SimpleNamespace(origin="https://hub.example.org"))
    assert job.run(SimpleNamespace(pool=hub.pool, clock=hub.clock, config=config)) == {machine.DONE_WRITE: 1}
    assert writer.bodies[0]["target_url"].startswith("https://hub.example.org/github/")


# -------------------------------------------------------------------------------------------------------- the writer


class Source:
    """A provider double: its scoped client answers `status`, or it refuses with `error` at `at`."""

    def __init__(self, status: int = 201, error: DfxAppError | None = None, at: str = "request") -> None:
        self.answer, self.error, self.at = status, error, at
        self.sent: list[tuple[str, str, Any]] = []

    def role(self, name: str) -> Source:
        assert name == "coordinator"
        return self

    def client(self, operation: str, repo: str, *, tenant: str) -> Source:
        assert (operation, repo, tenant) == ("status.release", STORED, "org")
        if self.error is not None and self.at == "client":
            raise self.error
        return self

    def request(self, method: str, path: str, *, json: Any) -> Any:
        if self.error is not None:
            raise self.error
        self.sent.append((method, path, json))
        return SimpleNamespace(status=self.answer)


@pytest.mark.parametrize(
    ("source", "outcome"),
    [
        (Source(), machine.DONE_WRITE),
        (Source(200), "refused:http_200"),
        (Source(422), "refused:http_422"),
        (Source(502), "unclear:http_502"),
        (Source(error=DfxAppError("timeout")), "unclear:timeout"),
        (Source(error=DfxAppError("rate_limited", 403)), "refused:rate_limited"),
        (Source(error=DfxAppError("permission_missing"), at="client"), "refused:permission_missing"),
        (None, "refused:no_provider"),
    ],
)
def test_the_writer_sends_one_status_and_names_the_outcome(source: Source | None, outcome: str) -> None:
    writer = StatusWriter(source=lambda: source)  # type: ignore[arg-type,return-value]
    result = Result(uuid4(), "org", STORED, NUMBER, RELEASE, HEAD, "passed")
    body = result.body(ORIGIN)
    assert writer.status(result, body) == outcome
    if source is not None and source.error is None:
        assert source.sent == [("POST", f"/repos/{STORED}/statuses/{HEAD}", body)]


def client(operation: str) -> ScopedClient:
    app = SimpleNamespace(approval_names=frozenset({"agent/approval"}))
    found = identity.load().operations[operation]
    return ScopedClient(app, found, STORED, None, None)  # type: ignore[arg-type]


def status(**change: Any) -> dict[str, Any]:
    body = Result(uuid4(), "org", STORED, NUMBER, RELEASE, HEAD, "passed").body(ORIGIN)
    return {**body, **change}


def test_the_operation_writes_the_two_results_of_a_release_and_nothing_else() -> None:
    assert set(CONTEXTS.values()) == provider.RELEASE_CONTEXTS
    release = client("status.release")
    for context in CONTEXTS.values():
        for state in (PASS, FAIL):
            release._check_write("POST", f"statuses/{HEAD}", status(context=context, state=state))
    short = status()
    del short["description"]
    for body in (
        status(context="release gate"),
        status(context="agent/approval"),
        status(context="Release Record / Release Review"),
        status(state="pending"),
        status(state="error"),
        status(description=None),
        status(sha=HEAD),
        short,
        None,
    ):
        with pytest.raises(DfxAppError, match="body_refused"):
            release._check_write("POST", f"statuses/{HEAD}", body)
    for method, rest in (("POST", "statuses/main"), ("POST", "check-runs"), ("PUT", f"statuses/{HEAD}")):
        with pytest.raises(DfxAppError, match="path_refused"):
            release._check_write(method, rest, status())


@pytest.mark.parametrize("context", [*CONTEXTS.values(), " RELEASE RECORD / release review "])
def test_no_other_status_of_the_hub_is_named_like_a_result_of_a_release(context: str) -> None:
    with pytest.raises(DfxAppError, match="release_forgery"):
        client("status.hub")._check_write("POST", f"statuses/{HEAD}", {"state": PASS, "context": context})
    client("status.hub")._check_write("POST", f"statuses/{HEAD}", {"state": PASS, "context": "agent/hub"})
