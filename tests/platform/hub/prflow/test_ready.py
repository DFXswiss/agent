"""U-HUB-prflow ready (WP-29b of ADR-1932, ADR-1939; `agent_hub.prflow.ready`): the hub writes Ready itself.

The job's pass against a real PostgreSQL with a fake writer and fixed facts of the head: each `ready` intent of the
mode `hub` is written at most once (claimed before the call), revalidated against the reader's newest row and the hub's
facts right before, left for the next pass without facts or without a writer for the organization, and never written
for an intent of another mode."""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.merging import policy
from agent_hub.merging.github_writer import WriterError
from agent_hub.prflow import live, ready, store
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_live import HEAD, NEXT, OTHER_ORG, REPO, _claims, _intent, _runs
from tests.platform.hub.prflow.test_live import _seed as _live_seed

Pool = ConnectionPool[psycopg.Connection[Any]]
CLEAN = Assessment(
    head_sha=HEAD, review1="clean", review2="clean", light="pending", ready_allowed=False, merge_allowed=False
)


class Fixed:
    found: Assessment | None = CLEAN

    def assess(self, connection: Any, pull: Any) -> Assessment | None:
        return None if self.found is None else dataclasses.replace(self.found, head_sha=pull.view.head_sha)


NODE = "PR_node"
"""The node ID the central reader keeps for the seeded pull request (`hub.core_pull.node_id`)."""


def _seed(owner: psycopg.Connection[Any], **kwargs: Any) -> UUID:
    """`test_live._seed` with the node ID the central reader keeps (E-93: the job reads no node ID of GitHub)."""
    repo = _live_seed(owner, **kwargs)
    owner.execute("UPDATE hub.core_pull SET node_id = %s WHERE repo_id = %s", (NODE, repo))
    return repo


class Writer:
    """A fake of `AppWriter`'s Ready: `node` is what `ready_scope` answers (None: scope and token hold, a `Written`
    refusal, or a `WriterError` raised), `outcome`/`code` what `mark_ready` answers."""

    def __init__(self, outcome: str = "ready", code: str | None = None, node: Any = None) -> None:
        self.written: list[policy.Pinned] = []
        self.prepared: list[policy.Pinned] = []
        self.outcome = outcome
        self.code = code
        self.node = node

    def available(self) -> bool:
        return True

    def ready_scope(self, request: policy.Pinned) -> policy.Written | None:
        self.prepared.append(request)
        if isinstance(self.node, BaseException):
            raise self.node
        return cast(policy.Written | None, self.node)

    def mark_ready(self, request: policy.Pinned, node: str) -> policy.Written:
        assert node == NODE
        self.written.append(request)
        return policy.Written(self.outcome, code=self.code)


@pytest.fixture(autouse=True)
def facts(monkeypatch: pytest.MonkeyPatch) -> Any:
    Fixed.found = CLEAN
    monkeypatch.setattr(ready, "FactsAssessor", Fixed)
    policy.set_hand_over(True)
    yield Fixed
    policy.set_hand_over(False)


def test_a_hub_ready_is_written_once_for_exactly_its_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    live = _intent(owner, repo, "ready", clock(), mode="live")  # prflow.live's, never this job's
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"done": 1}
    [written] = writer.written
    assert (written.repo, written.number, written.head_sha) == (REPO, 7, HEAD)
    assert _runs(owner) == {key: "done"}
    assert _claims(owner) == {key}
    assert live not in _runs(owner)
    assert ready.run_pass(hub_pool, clock(), writer) == {}
    assert len(writer.written) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"found": dataclasses.replace(CLEAN, review2="defects")},
        {"found": dataclasses.replace(CLEAN, ready_hold="held")},
        {"found": dataclasses.replace(CLEAN, review2_model_read=False)},
        {"head": NEXT},
        {"draft": False},
    ],
)
def test_a_ready_the_facts_or_the_pull_request_no_longer_allow_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, change: dict[str, Any]
) -> None:
    repo = _seed(owner, head=change.get("head", HEAD))
    if change.get("draft") is False:
        owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    Fixed.found = change.get("found", CLEAN)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"stale": 1}
    assert (writer.written, writer.prepared) == ([], [])  # refused before any read of GitHub
    assert _runs(owner) == {key: "stale"}


def test_without_facts_or_a_writer_for_the_organization_it_waits(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    Fixed.found = None
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"deferred": 1}
    # a person's hold that did not read yet (or facts built before the Ready rule's hold) waits as well: never
    # written, never stale
    for unread in ("unavailable", None):
        Fixed.found = dataclasses.replace(CLEAN, ready_hold=unread)
        assert ready.run_pass(hub_pool, clock(), writer) == {"deferred": 1}
    policy.set_hand_over(False)
    Fixed.found = CLEAN
    assert ready.run_pass(hub_pool, clock(), writer) == {"deferred": 1}
    assert (writer.written, _runs(owner), _claims(owner)) == ([], {}, set())
    # Review 1 of #1939: a deferred intent costs no read of GitHub (the App's quota the merge executor shares)
    assert writer.prepared == []
    policy.set_hand_over(True)
    assert ready.run_pass(hub_pool, clock(), writer) == {"done": 1}
    assert _runs(owner) == {key: "done"}
    assert len(writer.prepared) == 1


def test_a_refusal_of_github_is_recorded_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer("refused", "graphql_error")
    assert ready.run_pass(hub_pool, clock(), writer) == {"refused:graphql_error": 1}
    assert _runs(owner) == {key: "refused:graphql_error"}
    assert ready.run_pass(hub_pool, clock(), writer) == {}
    assert ready.run_pass(hub_pool, clock(), policy.Unconfigured()) == {}


def test_deferred_intents_never_starve_a_newer_one(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More than `LIMIT` intents wait for facts of their head (deferred, no row): the pass reads on with a cursor of
    `recorded_at` and `id`, so the newer intent of another pull request is written in the same pass."""
    waiting = _seed(owner)
    other = _seed(owner, name="invented-org/invented-other")

    class PerRepo:
        def assess(self, connection: Any, pull: Any) -> Assessment | None:
            if pull.repo_id == waiting:
                return None
            return dataclasses.replace(CLEAN, head_sha=pull.view.head_sha)

    monkeypatch.setattr(ready, "FactsAssessor", PerRepo)
    for _ in range(ready.LIMIT + 5):
        _intent(owner, waiting, "ready", clock(), mode="hub")
    newer = _intent(owner, other, "ready", clock(), mode="hub")
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"deferred": ready.LIMIT + 5, "done": 1}
    assert _runs(owner) == {newer: "done"}
    assert [written.repo for written in writer.written] == ["invented-org/invented-other"]


@pytest.mark.parametrize("missing", ["scope_unknown", "token_throttled", "http_502", "timeout"])
def test_what_the_write_needs_is_resolved_before_the_claim(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, missing: str
) -> None:
    """Review 2 of #1939: the scope, the token and the node ID are resolved before anything is claimed; while one is
    missing for now the intent stays unclaimed for the next pass - never a final refusal of a Ready nothing was sent
    for."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    waiting = Writer(node=WriterError(missing))
    assert ready.run_pass(hub_pool, clock(), waiting) == {"deferred": 1}
    assert (_runs(owner), _claims(owner), waiting.written) == ({}, set(), [])
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"done": 1}
    assert _runs(owner) == {key: "done"}


def test_a_pull_request_that_will_never_be_written_is_refused_without_a_claim(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Outside the organization's known scope, or a pull request GitHub does not know: refused at once, nothing
    claimed or sent; auto-merge then tells the task and wants the Ready again (`readying.failed`)."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer(node=policy.Written("refused", code="not_found"))
    assert ready.run_pass(hub_pool, clock(), writer) == {"refused:not_found": 1}
    assert (_runs(owner), _claims(owner), writer.written) == ({key: "refused:not_found"}, set(), [])


def test_a_write_whose_answer_did_not_come_is_recorded_after_its_claim(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer("unclear", "timeout")
    assert ready.run_pass(hub_pool, clock(), writer) == {"refused:timeout": 1}
    assert (_runs(owner), _claims(owner)) == ({key: "refused:timeout"}, {key})


@pytest.mark.parametrize(("actor", "outcome"), [(4242, "done"), (77, "stale"), (None, "stale")])
def test_the_job_reads_the_hold_for_the_account_the_session_acts_as(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, actor: int | None, outcome: str
) -> None:
    """ADR-1905 section 1, restored by Review 2 of #1939: the job revalidates a session's intent for the account the
    session acts as (`detail.actor`, `readying.record`), whose own draft events hold nothing; for another account, or
    an intent without one, a person's hold refuses (`stale`)."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    detail = {"origin": "session"} if actor is None else {"origin": "session", "actor": actor}
    owner.execute("UPDATE hub.core_pull_intent SET detail = %s WHERE key = %s", (json.dumps(detail), key))
    Fixed.found = dataclasses.replace(CLEAN, ready_hold={"state": "held", "holder": 4242, "else": "none"})
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {outcome: 1}
    assert _runs(owner) == {key: outcome}
    assert len(writer.written) == (1 if outcome == "done" else 0)


# --- every path of the job (A38 rule 2, Review 1 of #1939) ---------------------------------------------------------


def _row(owner: psycopg.Connection[Any], clock: FixedClock) -> tuple[Any, ...]:
    """The one pending intent as the job's page reads it (`ready._PENDING`)."""
    start = clock() - store.LIVE_WINDOW
    rows = owner.execute(ready._PENDING, (start, start, UUID(int=0), ready.LIMIT)).fetchall()
    assert len(rows) == 1
    return tuple(rows[0])


def test_an_assessor_that_fails_defers_the_intent(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Failing:
        def assess(self, connection: Any, pull: Any) -> Assessment | None:
            raise RuntimeError("the reader's facts do not read")

    monkeypatch.setattr(ready, "FactsAssessor", Failing)
    repo = _seed(owner)
    _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {live.DEFERRED: 1}
    assert (writer.prepared, _runs(owner)) == ([], {})


def test_the_claim_of_an_intent_that_ran_or_has_no_pull_request(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """`_claim`: an intent that already ran is left (another process had it); one whose pull request the reader no
    longer keeps is recorded `stale`; one the row allows but step 0 did not resolve waits for the next pass."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    row = _row(owner, clock)
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, row, clock(), None) == (live.DEFERRED, None)
    gone = (row[0], UUID(int=1), *row[2:])
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, gone, clock(), NODE) == ("stale", None)
    assert _runs(owner) == {key: "stale"}
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, row, clock(), NODE) == (None, None)


def test_an_intent_for_a_pull_request_of_another_organization_is_foreign(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    theirs = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    key = _intent(owner, theirs, "ready", clock(), mode="hub")  # recorded for ORG
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {live.FOREIGN: 1}
    assert (writer.prepared, writer.written, _runs(owner)) == ([], [], {key: live.FOREIGN})


class Raising(Writer):
    def __init__(self, error: BaseException, *, at: str = "mark_ready") -> None:
        super().__init__()
        self.error, self.at = error, at

    def ready_scope(self, request: policy.Pinned) -> policy.Written | None:
        if self.at == "ready_scope":
            raise self.error
        return super().ready_scope(request)

    def mark_ready(self, request: policy.Pinned, node: str) -> policy.Written:
        raise self.error


@pytest.mark.parametrize(
    ("error", "outcome"), [(WriterError("http_502"), "refused:http_502"), (RuntimeError("lost"), "failed")]
)
def test_a_write_that_raises_is_recorded_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, error: BaseException, outcome: str
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    assert ready.run_pass(hub_pool, clock(), Raising(error)) == {outcome: 1}
    assert _runs(owner) == {key: outcome}


def test_an_error_of_one_intent_never_stops_the_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """An error the writer does not name before the claim is counted `error`; nothing is claimed or recorded."""
    repo = _seed(owner)
    _intent(owner, repo, "ready", clock(), mode="hub")
    assert ready.run_pass(hub_pool, clock(), Raising(RuntimeError("broken"), at="ready_scope")) == {"error": 1}
    assert (_runs(owner), _claims(owner)) == ({}, set())


def test_a_pass_reads_at_most_its_pages(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While every intent of a full page waits, the pass reads the next page, and ends after `PAGES`."""
    monkeypatch.setattr(ready, "LIMIT", 1)
    monkeypatch.setattr(ready, "PAGES", 2)
    Fixed.found = None  # no facts yet: every intent waits
    repo = _seed(owner)
    for _ in range(3):
        _intent(owner, repo, "ready", clock(), mode="hub")
    assert ready.run_pass(hub_pool, clock(), Writer()) == {live.DEFERRED: 2}


def test_the_job_passes_with_the_merge_executors_writer(hub_pool: Pool, clock: FixedClock) -> None:
    """`sweep`: one pass with `policy.writer()`; unwired, it reads nothing."""
    assert ready.sweep(SimpleNamespace(pool=hub_pool, clock=clock)) == {}
    assert len(ready.JOBS) == 1


def test_an_intent_whose_node_id_the_reader_has_not_read_waits(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """E-93 (Review 1 of #1939): the node ID is the central reader's; while its row names none the intent waits, and
    the writer is not asked."""
    repo = _seed(owner)
    owner.execute("UPDATE hub.core_pull SET node_id = NULL WHERE repo_id = %s", (repo,))
    _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {live.DEFERRED: 1}
    assert (writer.prepared, _runs(owner)) == ([], {})
