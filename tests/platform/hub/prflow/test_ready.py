"""U-HUB-prflow ready (WP-29b of ADR-1932, ADR-1939; `agent_hub.prflow.ready`): the hub writes Ready itself.

The job's pass against a real PostgreSQL with a fake writer of the coordinator role (`live.OrgWriters` over a fake
`live.Writer` per organization, ADR-1759 section 7) and fixed facts of the head: each `ready` intent of the mode `hub`
is written at most once (claimed before the call), revalidated against the reader's newest row and the hub's facts
right before, left for the next pass without facts, without the reader's node ID or without a writer of the
organization, and never written for an intent of another mode; a `draft_hold` intent of the mode `hub` (the
compensation of `readying.revert`) is written back to draft the same way."""

from __future__ import annotations

import contextlib
import dataclasses
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.automerge import asked, heads, hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.operations import readying
from agent_hub.prflow import live, ready, ready_writer, store
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_live import HEAD, NEXT, ORG, OTHER_ORG, REPO, _claims, _intent, _runs
from tests.platform.hub.prflow.test_live import _seed as _live_seed
from tests.platform.hub.prflow.test_ready_writer import Client, Provider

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


class Lifecycle:
    """A fake of the coordinator role's writer (`live.GitHubWriter`, its `ready` and `draft_hold` through
    `pull.lifecycle`): records each write, or raises `error`."""

    def __init__(self, error: BaseException | None = None, answered: str | None = "same") -> None:
        self.written: list[live.Write] = []
        self.error = error
        self.answered = answered
        """The head a Ready is answered with: `same` the write's own, else this head (None: an answer without it)."""

    def available(self) -> bool:
        return True

    def write(self, write: live.Write) -> str | None:
        assert write.detail["node_id"] == NODE  # the reader's node ID, never a read of its own
        if self.error is not None:
            raise self.error
        self.written.append(write)
        if write.kind != "ready":
            return None
        return write.head_sha if self.answered == "same" else self.answered


def writers(lifecycle: Lifecycle | None = None, *, org: UUID = ORG) -> tuple[live.OrgWriters, Lifecycle]:
    """The organizations' writers of the pass: `lifecycle` for `org`."""
    found = Lifecycle() if lifecycle is None else lifecycle
    return live.OrgWriters({org: found}), found


@pytest.fixture(autouse=True)
def facts(monkeypatch: pytest.MonkeyPatch) -> Any:
    Fixed.found = CLEAN
    monkeypatch.setattr(ready, "FactsAssessor", Fixed)
    return Fixed


def test_a_hub_ready_is_written_once_for_exactly_its_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    other_mode = _intent(owner, repo, "ready", clock(), mode="live")  # prflow.live's, never this job's
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"done": 1}
    [written] = lifecycle.written
    assert (written.repo, written.number, written.head_sha, written.kind, written.org) == (REPO, 7, HEAD, "ready", ORG)
    assert _runs(owner) == {key: "done"}
    assert _claims(owner) == {key}
    assert other_mode not in _runs(owner)
    assert ready.run_pass(hub_pool, clock(), orgs) == {}
    assert len(lifecycle.written) == 1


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
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"stale": 1}
    assert lifecycle.written == []
    assert _runs(owner) == {key: "stale"}


def test_without_facts_or_a_writer_for_the_organization_it_waits(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """No facts yet, a hold that did not read, or no writer of the coordinator role for the intent's organization
    (another organization's writer never writes for it): the intent waits unclaimed; once the writer is there it is
    written."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    Fixed.found = None
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"deferred": 1}
    for unread in ("unavailable", None):
        Fixed.found = dataclasses.replace(CLEAN, ready_hold=unread)
        assert ready.run_pass(hub_pool, clock(), orgs) == {"deferred": 1}
    Fixed.found = CLEAN
    elsewhere, other = writers(org=OTHER_ORG)
    assert ready.run_pass(hub_pool, clock(), elsewhere) == {"deferred": 1}
    assert (lifecycle.written, other.written, _runs(owner), _claims(owner)) == ([], [], {}, set())
    assert ready.run_pass(hub_pool, clock(), orgs) == {"done": 1}
    assert _runs(owner) == {key: "done"}


def test_a_ready_for_an_account_github_did_not_answer_for_waits(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """ADR-2842: the writer cannot say yet whether it reaches the repository, so the intent waits unclaimed; before,
    it ended as refused for good."""

    class Undecided(Lifecycle):
        decided = False

        def decides(self, repo: str) -> bool:
            assert repo == REPO
            return self.decided

    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    lifecycle = Undecided()
    orgs, _ = writers(lifecycle)
    assert ready.run_pass(hub_pool, clock(), orgs) == {"deferred": 1}
    assert (lifecycle.written, _runs(owner), _claims(owner)) == ([], {}, set())
    lifecycle.decided = True
    assert ready.run_pass(hub_pool, clock(), orgs) == {"done": 1}
    assert _runs(owner) == {key: "done"}


def test_without_any_writer_nothing_is_read(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    """No organization has a writer of the coordinator role (production until the hub's start registers one): the pass
    reads nothing, and Ready fails closed visibly before (`readying.writes_for`: `hub_writer_unavailable`) - never
    through the merge executor's `merge` token."""
    repo = _seed(owner)
    _intent(owner, repo, "ready", clock(), mode="hub")
    assert ready.run_pass(hub_pool, clock(), live.OrgWriters()) == {}
    assert ready.run_pass(hub_pool, clock(), live.Unconfigured()) == {}  # type: ignore[arg-type]
    assert _runs(owner) == {}


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (live.WriteRefused("graphql_error"), "refused:graphql_error"),
        (RuntimeError("lost"), "failed"),
        # nothing was sent: named so, and the planner does not take it for a Ready GitHub was asked for (ADR-2842)
        (live.WriteRefused(live.SCOPE_UNKNOWN, unsent=True), "refused:unsent_scope_unknown"),
    ],
)
def test_a_write_that_raises_is_recorded_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, error: BaseException, outcome: str
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, _ = writers(Lifecycle(error))
    assert ready.run_pass(hub_pool, clock(), orgs) == {outcome: 1}
    assert (_runs(owner), _claims(owner)) == ({key: outcome}, {key})
    # a `failed` Ready may have written: its compensation waits while the reader shows the readied head (never run)
    assert ready.run_pass(hub_pool, clock(), orgs) == ({"deferred": 1} if outcome == "failed" else {})
    assert _runs(owner) == {key: outcome}


@pytest.mark.parametrize("code", ["timeout", "throttled", "GitHub-Down " + "x" * 60])
def test_a_ready_that_never_left_the_hub_is_recorded_as_such_and_needs_no_compensation(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, code: str
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, _ = writers(Lifecycle(live.WriteRefused(code, unsent=True)))
    [(outcome, count)] = ready.run_pass(hub_pool, clock(), orgs).items()
    assert (outcome.startswith("refused:unsent_"), count) == (True, 1)
    assert readying.passes(outcome)
    assert not ready.unclear(outcome)
    assert (_runs(owner), _claims(owner)) == ({key: outcome}, {key})
    assert ready.run_pass(hub_pool, clock(), orgs) == {}  # neither the same Ready again nor a draft for it


@pytest.mark.parametrize("code", ["github_500", "github_502", "timeout", "unreachable", "invalid_answer"])
def test_a_ready_whose_result_is_unknown_keeps_its_compensation_and_is_no_attempt(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, code: str
) -> None:
    """GitHub may have carried it out, so it is compensated; it failed for a reason that passes by itself, so it uses
    up none of the head's attempts (red before: a timeout after the POST recorded no compensation, and each counted)."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, _ = writers(Lifecycle(live.WriteRefused(code)))
    assert ready.run_pass(hub_pool, clock(), orgs) == {f"refused:{code}": 1}
    assert readying.passes(_runs(owner)[key])
    assert readying.attempts(owner, repo, 7, HEAD) == 0
    kinds = owner.execute("SELECT kind FROM hub.core_pull_intent WHERE detail ->> 'unclear' = 'true'").fetchall()
    assert kinds == [("draft_hold",)]


def test_a_ready_github_declined_for_its_rate_limit_is_no_attempt_and_needs_no_compensation(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """GitHub's own rate limit carries nothing out: named `refused:limited_<code>`, whatever the status was."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, _ = writers(Lifecycle(live.WriteRefused("github_403", declined=True)))
    assert ready.run_pass(hub_pool, clock(), orgs) == {"refused:limited_github_403": 1}
    assert _runs(owner) == {key: "refused:limited_github_403"}
    assert readying.attempts(owner, repo, 7, HEAD) == 0
    assert owner.execute("SELECT 1 FROM hub.core_pull_intent WHERE kind = 'draft_hold'").fetchall() == []


@pytest.mark.parametrize("outcome", ["done", "stale", "failed", "refused:github_403", "refused:graphql_error"])
def test_a_clear_end_or_one_nobody_named_is_an_attempt(outcome: str) -> None:
    assert not readying.passes(outcome)


def test_a_ready_waits_unclaimed_while_its_writer_waits_out_a_rate_limit(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    class Paused(Lifecycle):
        limited = True

        def paused(self) -> bool:
            return self.limited

    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    paused = Paused()
    orgs, _ = writers(paused)
    assert ready.run_pass(hub_pool, clock(), orgs) == {"deferred": 1}
    assert (_runs(owner), _claims(owner), paused.written) == ({}, set(), [])
    paused.limited = False
    assert ready.run_pass(hub_pool, clock(), orgs) == {"done": 1}
    assert _runs(owner) == {key: "done"}


@pytest.mark.parametrize(
    ("error", "outcome", "compensated"),
    [
        (DfxAppError("throttled", unsent=True), "refused:unsent_throttled", False),  # held by the rate guard
        (DfxAppError("timeout"), "refused:timeout", True),  # sent, and no answer in time
    ],
)
def test_the_ready_only_writer_claims_during_a_rate_limit_and_a_sent_timeout_is_compensated(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    *,
    error: DfxAppError,
    outcome: str,
    compensated: bool,
) -> None:
    """It has no `paused`, unlike the full writer, so the Ready is claimed; neither end is an attempt of the head, and
    only the one GitHub may have carried out is compensated."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    provider: Any = Provider(Client(error=error), tenant=str(ORG))
    seen = SimpleNamespace(decides=lambda _repo: True, reaches=lambda _repo: True)
    scope: Any = SimpleNamespace(decides=seen.decides, seen=lambda: seen)
    orgs = live.OrgWriters({ORG: ready_writer.ReadyWriter(str(ORG), lambda: scope, lambda: provider)})
    assert ready.run_pass(hub_pool, clock(), orgs) == {outcome: 1}
    assert (_runs(owner), _claims(owner)) == ({key: outcome}, {key})
    assert readying.attempts(owner, repo, 7, HEAD) == 0
    reverts = owner.execute("SELECT 1 FROM hub.core_pull_intent WHERE kind = 'draft_hold'").fetchall()
    assert len(reverts) == int(compensated)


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
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"deferred": ready.LIMIT + 5, "done": 1}
    assert _runs(owner) == {newer: "done"}
    assert [written.repo for written in lifecycle.written] == ["invented-org/invented-other"]


@pytest.mark.parametrize(("actor", "outcome"), [(4242, "done"), (77, "stale"), (None, "stale")])
def test_the_job_reads_the_hold_for_the_account_the_session_acts_as(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, actor: int | None, outcome: str
) -> None:
    """ADR-1905 section 1: the job revalidates a session's intent for the account the session acts as (`detail.actor`,
    `readying.record`), whose own draft events hold nothing; for another account, or an intent without one, a
    person's hold refuses (`stale`)."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    detail = {"origin": "session"} if actor is None else {"origin": "session", "actor": actor}
    owner.execute("UPDATE hub.core_pull_intent SET detail = %s WHERE key = %s", (json.dumps(detail), key))
    Fixed.found = dataclasses.replace(CLEAN, ready_hold={"state": "held", "holder": 4242, "else": "none"})
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {outcome: 1}
    assert _runs(owner) == {key: outcome}
    assert len(lifecycle.written) == (1 if outcome == "done" else 0)


def _created(owner: psycopg.Connection[Any], repo: UUID, role: str) -> tuple[UUID, UUID]:
    """A linked task whose person has `role` in the organization created the seeded pull request: its person and its
    workgroup."""
    person, wg, task, tie = uuid7(), uuid7(), uuid7(), uuid7()
    owner.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', %s, 0)",
        (ORG, person, role),
    )
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', now(), now(), now())",
        (task, ORG, wg, person),
    )
    tag = "T" * 42 + "A"
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        (wg, tag, task, uuid7()),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, now(), now())",
        (tie, wg, tag, task, uuid7(), "A" * 379),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, 7, %s, %s, 'created', 'operation', now())",
        (tie, ORG, repo, task, tie),
    )
    return UUID(str(person)), UUID(str(wg))


def _ordered(owner: psycopg.Connection[Any], wg: UUID, person: UUID, *, ended: bool = False) -> None:
    """A merge order for the pull requests of `person` into `develop` of `REPO`, open or `ended`."""
    owner.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at, ended_by,"
        " ended_at) VALUES (%s, %s, %s, %s, %s, 'develop', %s, now(), %s, CASE WHEN %s THEN now() END)",
        (uuid7(), ORG, wg, person, REPO, person, person if ended else None, ended),
    )


def _origin(owner: psycopg.Connection[Any], key: str, origin: str) -> None:
    owner.execute("UPDATE hub.core_pull_intent SET detail = %s WHERE key = %s", (json.dumps({"origin": origin}), key))


@pytest.mark.parametrize(
    ("asked", "outcome"),
    [
        (("auto_merge", "admin", None), "done"),
        (("auto_merge", "member", None), "stale"),
        (("auto_merge", None, None), "stale"),
        (("auto_merge", "member", "open"), "done"),
        (("auto_merge", "member", "ended"), "stale"),
        (("auto_merge", "member", "other"), "stale"),
        (("session", "member", None), "done"),
    ],
)
def test_the_hubs_own_ready_needs_an_admin_or_an_order_when_it_is_written(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    asked: tuple[str, str | None, str | None],
    outcome: str,
) -> None:
    """Review 2 of #2786: a Ready auto-merge recorded was written also after its person had lost the admin role or the
    merge order had ended. A Ready a session asked for depends on neither. `asked`: the intent's origin, the role of
    the person whose task created the pull request (None: no such task) and the merge order."""
    origin, role, order = asked
    repo = _seed(owner)
    if role is not None:
        person, wg = _created(owner, repo, role)
        if order is not None:
            _ordered(owner, wg, uuid4() if order == "other" else person, ended=order == "ended")
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    _origin(owner, key, origin)
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {outcome: 1}
    assert _runs(owner) == {key: outcome}
    assert len(lifecycle.written) == (1 if outcome == "done" else 0)


def test_a_role_taken_between_the_first_look_and_the_claim_ends_the_ready(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim asks again under its lock: a role that was taken after the first look (step 0) counts."""
    repo = _seed(owner)
    person, _wg = _created(owner, repo, "admin")
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    _origin(owner, key, "auto_merge")
    prepared = ready._prepared

    def demoted(*args: Any) -> str | None:
        found = prepared(*args)
        owner.execute("UPDATE hub.org_member SET role = 'member' WHERE principal_id = %s", (person,))
        return found

    monkeypatch.setattr(ready, "_prepared", demoted)
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"stale": 1}
    assert (_runs(owner), _claims(owner), lifecycle.written) == ({key: "stale"}, set(), [])


def test_an_old_read_the_ready_finds_first_is_asked_for_after_its_commit(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4556 (ADR-1153; KONZEPT E-105): the repositories whose newest read the hub's Ready found too old
    (`heads.expire`), at its first look and at its claim, are asked for once each transaction committed."""
    repo = _seed(owner)
    _created(owner, repo, "admin")
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    _origin(owner, key, "auto_merge")
    monkeypatch.setattr(heads, "expire", lambda *_args: [repo])
    told: list[tuple[list[UUID], bool]] = []

    def repos(ids: list[UUID]) -> None:
        told.append((list(ids), key in _claims(owner)))  # another connection: it sees what is committed alone

    monkeypatch.setattr(asked, "repos", repos)
    orgs, _lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"done": 1}
    assert told == [([repo], False), ([repo], True)]


# --- the compensation back to draft (`readying.revert`, Review 1 of #1939) -----------------------------------------


def test_a_compensation_sets_the_newer_head_back_to_draft_through_the_lifecycle_writer(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `draft_hold` intent of the mode `hub` for a head out of draft is written as the coordinator role's
    `draft_hold` (`convertPullRequestToDraft`) once the facts of the new head name the hub's own write (Review 1 of
    53ec47b); without facts of the new head it waits. A head the reader still shows a draft waits (`deferred`, Review 1
    of 5e62e4d); a closed pull request is `stale`."""
    repo = _seed(owner, head=NEXT)
    owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    _change(owner, repo, "true", clock() - timedelta(seconds=1))  # a draft change before the intent changes nothing
    key, ended = _race(owner, repo, clock())
    Fixed.found = None  # no facts of the new head yet: it waits
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, ended, orgs) == {"deferred": 1}
    Fixed.found = _readied_by("hub", ended)  # the timeline names the readied Ready's own write
    assert ready.run_pass(hub_pool, ended, orgs) == {"done": 1}
    [written] = lifecycle.written
    assert (written.kind, written.head_sha) == ("draft_hold", NEXT)
    assert _runs(owner)[key] == "done"
    owner.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = %s", (repo,))
    again, _ = _race(owner, repo, clock() + timedelta(seconds=1))
    assert ready.run_pass(hub_pool, ended, orgs) == {"deferred": 1}
    assert again not in _runs(owner)
    owner.execute("UPDATE hub.core_pull SET draft = false, state = 'closed' WHERE repo_id = %s", (repo,))
    assert ready.run_pass(hub_pool, clock(), orgs) == {"stale": 1}
    assert _runs(owner)[again] == "stale"


def _race(owner: psycopg.Connection[Any], repo: UUID, at: datetime) -> tuple[str, datetime]:
    """The hub's Ready of `HEAD` claimed at `at` and written three seconds later, which GitHub answered for `NEXT`, and
    the job's compensation of it recorded at the end of that write (`ready._reverted`); its key and that time."""
    readied = _intent(owner, repo, "ready", at, mode="hub")
    ended = at + timedelta(seconds=3)
    for outcome, ran in ((live.CLAIMED, at), ("done", ended)):
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), ORG, readied, outcome, ran),
        )
    key, detail = ready.compensation(REPO, 7, HEAD, readied)
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'draft_hold', %s, 'hub', %s, %s)",
        (uuid4(), ORG, repo, NEXT, key, json.dumps(detail), ended),
    )
    return key, ended


def _change(owner: psycopg.Connection[Any], repo: UUID, to: str, at: datetime) -> None:
    """One draft change of the seeded pull request as the reader records it (`hub.core_pull_change`)."""
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, 'draft', %s, %s, 'read')",
        (uuid4(), ORG, repo, at, "false" if to == "true" else "true", to),
    )


CASES = {
    "races_own_ready_after_record": "done",
    "reader_catches_up_after_its_reconciliation": "done",
    "second_ready_stale_later": "done",
    "second_ready_without_a_run": "done",
    "draft_at_record": "stale",
    "ready_again_after_a_draft": "stale",
    "a_ready_later_than_the_claim": "stale",
    "own_reviews": "stale",
    "own_reviews_of_another_head": "deferred",
    "defects": "done",
    "without_evidence": "deferred",
    "a_persons_ready": "stale",
}
"""Each case of the compensation's revalidation and its outcome."""


@pytest.mark.parametrize("case", list(CASES))
def test_a_compensation_never_undoes_a_ready_of_a_person_or_a_reviewed_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of c1d150c, 5e62e4d and ed870a6: a `draft_hold` of the mode `hub` waits up to `store.LIVE_WINDOW`. The
    reader records the newer head leaving draft through the hub's own Ready at its own read time, after the compensation
    was recorded and as late as its reconciliation (300 s): that change - the first to false after the readied Ready's
    claim, without an upper bound - is the race's own and is written back to draft (`done`). A change to true, also one
    a later Ready follows (a person or a session took it back to draft and marked it ready again), or the new head's
    own clean reviews make it `stale`; reviews that are not clean set the unreviewed head back to draft once the kept
    timeline names the readied Ready's own write (Review 1 of 53ec47b) - facts of another head, or a fact that does not
    name it yet, wait; a person's Ready is `stale`."""
    repo = _seed(owner, head=NEXT)
    owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    key, ended = _race(owner, repo, clock())
    # the facts of the newer head with defects, whose timeline names the coordinator role's App within the write
    by = {"without_evidence": None, "a_persons_ready": "person"}.get(case, "hub")
    Fixed.found = dataclasses.replace(_readied_by(by, ended), review2="defects")
    if case == "races_own_ready_after_record":
        _change(owner, repo, "false", ended + timedelta(seconds=5))  # the reader catches up through its own write
    elif case == "reader_catches_up_after_its_reconciliation":
        _change(owner, repo, "false", ended + timedelta(seconds=300))  # far beyond `readying.CLAIM_WINDOW`
    elif case in ("second_ready_stale_later", "second_ready_without_a_run"):
        # Review 1 of 2c4f3cb: a session's Ready of the same head accepted while auto-merge's wrote; it ends stale
        # later or never runs - the compensation still counts from the claim of the Ready that wrote
        second = _intent(owner, repo, "ready", clock() + timedelta(seconds=1), mode="hub")
        if case == "second_ready_stale_later":
            owner.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (uuid4(), ORG, second, "stale", ended + timedelta(seconds=10)),
            )
        else:  # held by another process for the whole pass: it never gets a run row before the compensation
            owner.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (live.LOCK, second))
        _change(owner, repo, "false", ended + timedelta(seconds=5))
    elif case == "draft_at_record":
        _change(owner, repo, "true", ended)
    elif case == "ready_again_after_a_draft":
        _change(owner, repo, "false", ended + timedelta(seconds=5))
        _change(owner, repo, "true", ended + timedelta(seconds=20))
        _change(owner, repo, "false", ended + timedelta(seconds=30))
    elif case == "a_ready_later_than_the_claim":
        _change(owner, repo, "false", ended + timedelta(seconds=5))
        _change(owner, repo, "true", ended + readying.CLAIM_WINDOW)  # a later Ready needs a draft first
        _change(owner, repo, "false", ended + readying.CLAIM_WINDOW + timedelta(seconds=1))
    elif case == "own_reviews":
        Fixed.found = CLEAN
    elif case == "own_reviews_of_another_head":

        class Elsewhere(Fixed):
            def assess(self, connection: Any, pull: Any) -> Assessment | None:
                return CLEAN  # reviews of the readied head (HEAD), not of the new one

        monkeypatch.setattr(ready, "FactsAssessor", Elsewhere)
    outcome = CASES[case]
    orgs, lifecycle = writers()
    held = {"locked": 1} if case == "second_ready_without_a_run" else {}
    assert ready.run_pass(hub_pool, ended, orgs) == {outcome: 1, **held}
    if held:
        owner.execute("SELECT pg_advisory_unlock_all()")
    assert _runs(owner).get(key) == (None if outcome == "deferred" else outcome)
    assert [write.kind for write in lifecycle.written] == (["draft_hold"] if outcome == "done" else [])


def test_a_second_push_after_the_race_is_set_back_to_draft_at_the_readers_current_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 1 of ed870a6: the hub's Ready of `HEAD` reached `NEXT`, and before the compensation runs a second push
    brings `LATER`. `LATER` is as unreviewed as `NEXT`, so the compensation follows the reader's current head: it waits
    while the reader shows `NEXT` a draft, and is written against `LATER` once the reader shows it out of draft - never
    `stale` for another head. The task's later Ready of `LATER` needs a change to true first (case above)."""
    later_head = "c" * 40
    repo = _seed(owner, head=NEXT)
    key, ended = _race(owner, repo, clock())
    Fixed.found = _readied_by("hub", ended)  # unreviewed; the timeline names the readied Ready's own write
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, ended, orgs) == {"deferred": 1}  # the reader shows NEXT still a draft
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (later_head, repo))
    _change(owner, repo, "false", ended + timedelta(seconds=40))  # the race's own, read late
    assert ready.run_pass(hub_pool, ended, orgs) == {"done": 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", later_head)]
    assert _runs(owner)[key] == "done"


@pytest.mark.parametrize("answered", [NEXT, HEAD, None])
def test_a_ready_github_answers_for_another_head_is_compensated_by_the_job_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, answered: str | None
) -> None:
    """Review 1 of 8340779: `markPullRequestReadyForReview` takes no expected head, so a push between the revalidation
    and the write marks the newer head ready. GitHub's answer names the head it marked (`live._READY`); when it is
    another head than the intent's, the job records one `draft_hold` intent of the mode `hub` for exactly that head in
    the outcome's transaction, keyed for that Ready (`ready.compensation`, the key of `readying.revert`), for any pull
    request - no auto-merge link is involved here. The outcome is stamped at the end of the write. The answer of the
    intent's own head records nothing; an answer without a head (Review 1 of 3879e59) records the compensation of a
    Ready that does not say whether it reached the newer head (`detail.unclear`, keyed for that Ready), which follows
    the reader's rules of an unclear outcome."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, _ = writers(Lifecycle(answered=answered))
    ended = clock() + timedelta(seconds=3)
    assert ready.run_pass(hub_pool, clock(), orgs, lambda: ended) == {"done": 1}
    assert owner.execute(
        "SELECT ran_at FROM hub.core_pull_intent_run WHERE key = %s AND outcome = 'done'", (key,)
    ).fetchone() == (ended,)
    reverts = owner.execute(
        "SELECT head_sha, mode, key, detail, recorded_at FROM hub.core_pull_intent WHERE kind = 'draft_hold'"
    ).fetchall()
    if answered is None:
        unsure, unsure_detail = ready.compensation(REPO, 7, HEAD, key, unclear=True)
        assert reverts == [(HEAD, "hub", unsure, unsure_detail, ended)]
        return
    if answered != NEXT:
        assert reverts == []
        return
    expected, detail = ready.compensation(REPO, 7, HEAD, key)
    assert reverts == [(NEXT, "hub", expected, detail, ended)]
    # no clean reviews of the newer head; its timeline names the readied Ready's own write (Review 1 of 53ec47b)
    Fixed.found = _readied_by("hub", ended)
    again, lifecycle = writers()
    later = ended + timedelta(seconds=10)
    # Review 1 of 5e62e4d: the reader is behind - it still shows the readied head, then the newer head a draft (the
    # push's delivery came first): the compensation waits, it is never recorded stale for that
    assert ready.run_pass(hub_pool, later, again) == {"deferred": 1}
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (NEXT, repo))
    assert ready.run_pass(hub_pool, later, again) == {"deferred": 1}
    assert expected not in _runs(owner)
    # the reader catches up through its own write: the newer head out of draft, its change recorded at the reader's
    # time after the compensation - the race's own, which never cancels it
    owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    _change(owner, repo, "false", later)
    assert ready.run_pass(hub_pool, later, again) == {"done": 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", NEXT)]
    assert _runs(owner)[expected] == "done"


def test_a_second_ready_of_the_same_head_that_races_again_is_compensated_as_well(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 1 of 9514847: the clear compensation is keyed per Ready, not per readied head. R1 of `HEAD` races to
    `NEXT1` and its compensation C1 sets `NEXT1` back to draft; the session brings `HEAD` back and asks Ready again
    (R2 of `HEAD`), and a push during R2's write makes GitHub answer `NEXT2`. R2 records its own compensation C2 for
    `NEXT2` (a key per Ready: C1's key never swallows it), the fallback answers `open` from C2 - never `reverted` from
    C1 - and, once C2 is written, `reverted`; a further pass and look record no second row for R2."""
    first, second = "1" * 40, "2" * 40
    repo = _seed(owner)
    r1 = _intent(owner, repo, "ready", clock(), mode="hub")
    racing, _ = writers(Lifecycle(answered=first))
    assert ready.run_pass(hub_pool, clock(), racing) == {"done": 1}
    c1, _ = ready.compensation(REPO, 7, HEAD, r1)
    owner.execute(  # C1 set NEXT1 back to draft; the session brought HEAD back as a draft
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'done', %s)",
        (uuid4(), ORG, c1, clock() + timedelta(seconds=10)),
    )
    at = clock() + timedelta(seconds=60)
    r2 = _intent(owner, repo, "ready", at, mode="hub")
    again, _ = writers(Lifecycle(answered=second))
    ended = at + timedelta(seconds=3)
    assert ready.run_pass(hub_pool, at, again, lambda: ended) == {"done": 1}
    c2, detail = ready.compensation(REPO, 7, HEAD, r2)
    assert c2 != c1
    reverts = owner.execute(
        "SELECT head_sha, key, detail FROM hub.core_pull_intent WHERE kind = 'draft_hold' ORDER BY recorded_at"
    ).fetchall()
    assert reverts == [(first, c1, ready.compensation(REPO, 7, HEAD, r1)[1]), (second, c2, detail)]
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (second, repo))
    _head_change(owner, repo, HEAD, second, ended + timedelta(seconds=1))
    _change(owner, repo, "false", ended + timedelta(seconds=2))  # the race's own
    readied = hubfacts.head_key(repo, 7, HEAD)
    look = ended + timedelta(seconds=5)
    with hub_pool.connection() as connection:
        assert readying.revert(connection, repo, 7, second, readied=readied, now=look) == readying.OPEN
    Fixed.found = _readied_by("hub", ended)  # NEXT2 is unreviewed; the timeline names R2's own write
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, look, orgs) == {"done": 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", second)]
    assert _runs(owner)[c2] == "done"
    with hub_pool.connection() as connection:
        assert readying.revert(connection, repo, 7, second, readied=readied, now=look) == readying.REVERTED
    assert ready.run_pass(hub_pool, look, orgs) == {}
    counted = owner.execute("SELECT count(*) FROM hub.core_pull_intent WHERE key = %s", (c2,)).fetchone()
    assert counted == (1,)


@pytest.mark.parametrize("gap", [1, 20])
def test_a_ready_answered_with_a_newer_head_after_another_hub_ready_is_never_compensated(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, gap: int
) -> None:
    """Review 1 of 53ec47b, scenario 1: auto-merge's Ready R2 of `HEAD` writes `HEAD` (answered `HEAD`); the session
    pushes `NEXT`; the session's Ready R1 of `HEAD`, claimed `gap` seconds later while the reader still shows `HEAD` a
    draft, is answered `NEXT` - `markPullRequestReadyForReview` succeeds on a pull request already out of draft and
    answers its head. The job records R1's compensation C1 from the answer, but the kept timeline names the App's
    `ready_for_review` of R2's write, before R1's own write (or within `CLOCK_SKEW_LIMIT` of its claim, when another hub
    Ready ran then: `OTHER_READY`): C1 ends `stale`, nothing is written back, and the fallback answers `settled`."""
    repo = _seed(owner)
    start = clock()
    r1 = _intent(owner, repo, "ready", start, mode="hub")  # the session's, not run yet
    r2 = _intent(owner, repo, "ready", start, mode="hub")  # auto-merge's
    for outcome, seconds in ((live.CLAIMED, 1), ("done", 2)):
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), ORG, r2, outcome, start + timedelta(seconds=seconds)),
        )
    claimed = start + timedelta(seconds=2 + gap)
    ended = claimed + timedelta(seconds=2)
    racing, _ = writers(Lifecycle(answered=NEXT))
    assert ready.run_pass(hub_pool, claimed, racing, lambda: ended) == {"done": 1}
    c1, _ = ready.compensation(REPO, 7, HEAD, r1)
    assert owner.execute("SELECT count(*) FROM hub.core_pull_intent WHERE key = %s", (c1,)).fetchone() == (1,)
    read = ended + timedelta(seconds=5)  # the reader reads R2's Ready and the push together
    _head_change(owner, repo, HEAD, NEXT, read)
    _change(owner, repo, "false", read)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    Fixed.found = _readied_by("hub", start + timedelta(seconds=2))  # the App's event is R2's write
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, read, orgs) == {"stale": 1}
    assert _runs(owner)[c1] == "stale"
    assert lifecycle.written == []
    with hub_pool.connection() as connection:
        found = readying.revert(connection, repo, 7, NEXT, readied=hubfacts.head_key(repo, 7, HEAD), now=read)
    assert found == readying.SETTLED


def _told(connection: Any, repo: UUID, state: Any, now: datetime) -> tuple[Any, list[Any]]:
    """One report of auto-merge's link that marks `HEAD` readied while its head is `NEXT` (`automerge.store._reverted`):
    the state after it and the events it told."""
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    decision = automerge_store.Decision(state, [])
    automerge_store._reverted(connection, decision, hubfacts.Kept(repo, 7, NEXT, {}, True, ()), now)
    return decision.state, decision.events


@pytest.mark.parametrize(("gap", "second"), [(0, NEXT), (10, NEXT), (10, None)])
def test_two_readies_of_the_head_that_both_race_are_written_back_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, gap: int, second: str | None
) -> None:
    """Review 1 of 5b8c774 and of fe143f6: two hub Readies of `HEAD` (auto-merge's and a session's), in the same pass or
    `gap` seconds apart; R1 is answered `NEXT` by the race (its clear compensation C1), R2 is answered `NEXT` as well
    (clear C2) or without a head (`second` None: its unclear compensation C2). A Ready of the same head that ended
    `done` with a compensation under either key is not known to have written the reviewed head, so it is no
    legitimate Ready against the other one's evidence (`OTHER_READY` with `RECORDED_KEYS`); the first compensation
    writes `NEXT` back to draft, and the second ends `stale` (`WRITTEN_BACK`, or R1's App event before R2's own write):
    exactly one `draft_hold` is written, the fallback answers `reverted`, and auto-merge tells `ready_reverted`
    once."""
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    repo = _seed(owner)
    start = clock()
    r1 = _intent(owner, repo, "ready", start, mode="hub")
    racing, _ = writers(Lifecycle(answered=NEXT))
    first_end = start + timedelta(seconds=2)
    if gap:
        assert ready.run_pass(hub_pool, start, racing, lambda: first_end) == {"done": 1}
    r2 = _intent(owner, repo, "ready", start + timedelta(seconds=gap), mode="hub")
    second_end = start + timedelta(seconds=gap + 2)
    # with a gap, C1 waits in the second pass: the reader still shows the readied head
    expected = {"done": 1, "deferred": 1} if gap else {"done": 2}
    answering = racing if gap == 0 else writers(Lifecycle(answered=second))[0]
    assert ready.run_pass(hub_pool, start + timedelta(seconds=gap), answering, lambda: second_end) == expected
    c1 = ready.compensation(REPO, 7, HEAD, r1)[0]
    c2 = ready.compensation(REPO, 7, HEAD, r2, unclear=second is None)[0]
    keys = owner.execute("SELECT key FROM hub.core_pull_intent WHERE kind = 'draft_hold'").fetchall()
    assert sorted(row[0] for row in keys) == sorted([c1, c2])
    read = second_end + timedelta(seconds=3)
    _head_change(owner, repo, HEAD, NEXT, read)
    _change(owner, repo, "false", read)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    state: Any = automerge_store.State(
        "waiting", reason="draft", head_key=hubfacts.head_key(repo, 7, NEXT), readied=hubfacts.head_key(repo, 7, HEAD)
    )
    state = dataclasses.replace(state, head_sha=NEXT)
    with hub_pool.connection() as connection:
        state, told = _told(connection, repo, state, read)
    assert (state.readied, told) == (hubfacts.head_key(repo, 7, HEAD), [])  # open: the compensations have not run
    Fixed.found = _readied_by("hub", first_end)  # the App's event of R1's own write
    orgs, lifecycle = writers()
    look = read + timedelta(seconds=5)
    assert ready.run_pass(hub_pool, look, orgs) == {"done": 1, "stale": 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", NEXT)]
    assert sorted(_runs(owner)[key] for key in (c1, c2)) == ["done", "stale"]
    with hub_pool.connection() as connection:
        found = readying.revert(connection, repo, 7, NEXT, readied=hubfacts.head_key(repo, 7, HEAD), now=look)
        assert found == readying.REVERTED
        state, told = _told(connection, repo, state, look)
        assert told == [(automerge_store.NOT_READY, None, automerge_store.READY_REVERTED, None)]
        assert state.readied is None
        assert _told(connection, repo, state, look)[1] == []  # told once


def test_a_ready_answered_with_a_newer_head_never_undoes_a_persons_ready(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 1 of 53ec47b, scenario 2: the hub's Ready R1 of `HEAD` is pending; the session pushes `NEXT` and a person
    marks it ready before the reader reads either; R1 is then claimed (the reader still shows `HEAD` a draft) and
    answered `NEXT`. The job records C1 from the answer, but the kept timeline names the person's `ready_for_review`:
    C1 ends `stale`, the person's Ready stays, and the fallback answers `settled`."""
    repo = _seed(owner)
    start = clock()
    r1 = _intent(owner, repo, "ready", start, mode="hub")
    persons = start + timedelta(seconds=5)  # the person's Ready of NEXT at GitHub
    claimed = start + timedelta(seconds=10)
    ended = claimed + timedelta(seconds=2)
    racing, _ = writers(Lifecycle(answered=NEXT))
    assert ready.run_pass(hub_pool, claimed, racing, lambda: ended) == {"done": 1}
    c1, _ = ready.compensation(REPO, 7, HEAD, r1)
    read = ended + timedelta(seconds=3)  # one read of the push and of the person's Ready, after R1's claim
    _head_change(owner, repo, HEAD, NEXT, read)
    _change(owner, repo, "false", read)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    Fixed.found = _readied_by("person", persons)
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, read, orgs) == {"stale": 1}
    assert _runs(owner)[c1] == "stale"
    assert lifecycle.written == []
    with hub_pool.connection() as connection:
        found = readying.revert(connection, repo, 7, NEXT, readied=hubfacts.head_key(repo, 7, HEAD), now=read)
    assert found == readying.SETTLED


def _head_change(owner: psycopg.Connection[Any], repo: UUID, old: str, new: str, at: datetime) -> None:
    """One head change of the seeded pull request as the reader records it (`hub.core_pull_change`)."""
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, 'head', %s, %s, 'read')",
        (uuid4(), ORG, repo, at, old, new),
    )


@pytest.mark.parametrize(
    ("error", "later"),
    [
        (RuntimeError("read timed out after the POST"), "race"),
        (live.WriteRefused("github_502"), "race"),
        (live.WriteRefused("github_502"), "ready_then_push"),
        (live.WriteRefused("timeout"), "race"),
        (live.WriteRefused("timeout"), "ready_then_push"),
        (live.WriteRefused("github_403"), None),
        (live.WriteRefused("graphql_error"), None),
        (None, "race"),  # answered 2xx without its head (Review 1 of 3879e59)
        (None, "ready_then_push"),
        (None, "race_read_late"),  # the reader records the race's own change 300 s after the write
        (RuntimeError("timeout before the POST"), "persons_ready"),  # never wrote; a person marks the newer head
        (None, "race_without_evidence"),  # the facts of the newer head do not name who readied it yet
        (None, "race_in_claims_second"),  # GitHub's created_at in the claim's own whole second (Review 1 of 0ba7ad6)
    ],
)
def test_a_ready_whose_outcome_does_not_say_whether_it_wrote_is_compensated_by_the_job(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, error: BaseException | None, later: str | None
) -> None:
    """Review 1 of 72ab7f8 (ADR-1298): the job's own Ready ends `failed` or unclear (`refused:github_5xx`,
    `refused:timeout`), after which GitHub may have carried it out without naming the head. The job records a
    compensation of that Ready (`detail.unclear`, for every pull request - no auto-merge link here).
    While the reader shows the readied head it waits; when the reader shows a newer head out of draft by the race it is
    written back to draft; when the reader saw the readied head leave draft before the newer head (the Ready wrote, the
    push came later) it is `stale`. A clear refusal (4xx, `graphql_error`) records nothing."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, _ = writers(Lifecycle(error, answered=None))  # no head in the answer of a write that went through
    ended = clock() + timedelta(seconds=3)
    outcome = "done" if error is None else "failed" if isinstance(error, RuntimeError) else f"refused:{error}"
    assert ready.run_pass(hub_pool, clock(), orgs, lambda: ended) == {outcome: 1}
    reverts = owner.execute(
        "SELECT head_sha, mode, key, detail, recorded_at FROM hub.core_pull_intent WHERE kind = 'draft_hold'"
    ).fetchall()
    if later is None:
        assert reverts == []
        return
    expected, detail = ready.compensation(REPO, 7, HEAD, key, unclear=True)
    assert reverts == [(HEAD, "hub", expected, detail, ended)]
    # no clean reviews of the newer head; the kept timeline fact names who took it out of draft (Review 1 of f98a351)
    by = {"persons_ready": "person", "race_without_evidence": None}.get(later, "hub")
    seen_at = {"persons_ready": ended + timedelta(seconds=30), "race_in_claims_second": clock()}.get(later, ended)
    Fixed.found = _readied_by(by, seen_at)
    again, lifecycle = writers()
    after = ended + timedelta(seconds=10)
    assert ready.run_pass(hub_pool, after, again) == {"deferred": 1}  # the reader shows the readied head
    if later == "ready_then_push":
        _change(owner, repo, "false", ended + timedelta(seconds=1))  # the Ready wrote at the readied head
    _head_change(owner, repo, HEAD, NEXT, ended + timedelta(seconds=2))
    raced = later in ("race", "race_read_late", "race_without_evidence", "race_in_claims_second")
    if raced:  # the race's own, read at once or 300 s late (no lag ends the job's compensation)
        _change(owner, repo, "false", ended + timedelta(seconds=300 if later == "race_read_late" else 3))
    if later == "persons_ready":  # the Ready never wrote; a person marks the newer head ready
        _change(owner, repo, "false", ended + timedelta(seconds=30))
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    outcomes = {"race": "done", "race_read_late": "done", "race_in_claims_second": "done"}
    found = {**outcomes, "race_without_evidence": "deferred"}.get(str(later), "stale")
    assert ready.run_pass(hub_pool, after, again) == {found: 1}
    if found != "deferred":
        assert _runs(owner)[expected] == found
    written = [("draft_hold", NEXT)] if found == "done" else []
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == written


def test_the_hubs_later_ready_of_a_reviewed_head_is_no_evidence_for_an_unclear_one(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 1 of 0ba7ad6: the hub's Ready of `HEAD` ends `failed` and never wrote; the session pushes `NEXT`, which
    gets clean reviews, and the hub readies it legitimately (another hub Ready, claimed and written after the first
    one's claim); then the session pushes a third head before its facts are rebuilt. The third head's facts name the
    App as who took the pull request out of draft - its event is the later Ready's, not the readied one's - so the
    compensation ends `stale` and nothing is written (`ready.OTHER_READY`)."""
    third = "c" * 40
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    ended = clock() + timedelta(seconds=3)
    failing, _ = writers(Lifecycle(RuntimeError("timeout before the POST")))
    assert ready.run_pass(hub_pool, clock(), failing, lambda: ended) == {"failed": 1}
    expected, _ = ready.compensation(REPO, 7, HEAD, key, unclear=True)
    later = _intent(owner, repo, "ready", ended + timedelta(seconds=5), head=NEXT, mode="hub")
    for outcome, seconds in ((live.CLAIMED, 6), ("done", 7)):
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), ORG, later, outcome, ended + timedelta(seconds=seconds)),
        )
    _head_change(owner, repo, HEAD, NEXT, ended + timedelta(seconds=2))
    _change(owner, repo, "false", ended + timedelta(seconds=7))  # the hub's legitimate Ready of NEXT
    _head_change(owner, repo, NEXT, third, ended + timedelta(seconds=20))
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (third, repo))
    Fixed.found = _readied_by("hub", ended + timedelta(seconds=7))  # the App's event, within the first's window
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, ended + timedelta(seconds=30), orgs) == {"stale": 1}
    assert _runs(owner)[expected] == "stale"
    assert lifecycle.written == []


@pytest.mark.parametrize("retried", ["refused:graphql_error", "failed"])
def test_a_retry_of_the_readied_head_is_no_other_ready(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, retried: str
) -> None:
    """Review 1 of 463c859: the hub's Ready of `HEAD` races to `NEXT` and ends `failed` (an unclear compensation); a
    retry of the same head - auto-merge's next attempt after `readying.failed`, or H3e and auto-merge on one head - is
    claimed seconds later and ends without the write. It readies no other head, so it is no other Ready
    (`ready.OTHER_READY` takes only another head's): the kept fact names the App within the readied Ready's write, and
    the unreviewed `NEXT` is written back to draft (ADR-1298)."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    ended = clock() + timedelta(seconds=3)
    failing, _ = writers(Lifecycle(RuntimeError("read timed out after the POST")))
    assert ready.run_pass(hub_pool, clock(), failing, lambda: ended) == {"failed": 1}
    expected, _ = ready.compensation(REPO, 7, HEAD, key, unclear=True)
    retry = _intent(owner, repo, "ready", ended + timedelta(seconds=4), mode="hub")  # the same head
    for outcome, seconds in ((live.CLAIMED, 5), (retried, 6)):
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), ORG, retry, outcome, ended + timedelta(seconds=seconds)),
        )
    _head_change(owner, repo, HEAD, NEXT, ended + timedelta(seconds=2))
    _change(owner, repo, "false", ended + timedelta(seconds=3))  # the race's own
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    Fixed.found = _readied_by("hub", ended)  # the App's event within the readied Ready's own write
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, ended + timedelta(seconds=30), orgs) == {"done": 1}
    assert _runs(owner)[expected] == "done"
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", NEXT)]


def test_a_retry_of_the_readied_head_that_wrote_is_another_ready(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 1 of c8ead03, defect 1: the hub's Ready of `HEAD` ends `failed` (an unclear compensation); a retry of the
    same head ends `done` with GitHub answering `HEAD` - a legitimate Ready of the reviewed head. Then the session
    pushes `NEXT`, and the reader records the head and the draft change in one read. The App's event and that draft
    change are the retry's, not the readied Ready's (`ready.OTHER_READY` counts a retry of the readied head once it
    ended `done`): the compensation ends `stale` and nothing is written."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    ended = clock() + timedelta(seconds=3)
    failing, _ = writers(Lifecycle(RuntimeError("read timed out after the POST")))
    assert ready.run_pass(hub_pool, clock(), failing, lambda: ended) == {"failed": 1}
    expected, _ = ready.compensation(REPO, 7, HEAD, key, unclear=True)
    retry = _intent(owner, repo, "ready", ended + timedelta(seconds=4), mode="hub")  # the same head
    for outcome, seconds in ((live.CLAIMED, 5), ("done", 6)):
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), ORG, retry, outcome, ended + timedelta(seconds=seconds)),
        )
    read = ended + timedelta(seconds=20)  # one read of the push and of the retry's draft change
    _head_change(owner, repo, HEAD, NEXT, read)
    _change(owner, repo, "false", read)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    Fixed.found = _readied_by("hub", ended + timedelta(seconds=6))  # the retry's write, within the first's window
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, ended + timedelta(seconds=30), orgs) == {"stale": 1}
    assert _runs(owner)[expected] == "stale"
    assert lifecycle.written == []


def test_the_evidence_of_the_hubs_own_write(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    """Review 1 of f98a351: an unclear compensation writes back only when the kept timeline fact of the current head
    names the coordinator role's App as who took the pull request out of draft last, at or after the readied Ready's
    claim (`ready._hub_wrote`); a fact that does not read waits; a person, another bot or app, an event before the
    claim or a time out of form is `stale`."""
    repo = _seed(owner, head=NEXT)
    _race(owner, repo, clock())  # the readied Ready claimed at `clock()`
    readied = owner.execute("SELECT key FROM hub.core_pull_intent WHERE kind = 'ready'").fetchone()
    assert readied is not None
    row = (ORG, repo, 7, NEXT, "draft_hold", "k", {"readied_key": readied[0], "unclear": True}, clock(), uuid4())
    # the claim is `clock()` (with milliseconds), the readied Ready's newest run row three seconds later (`_race`)
    in_its_second = _github_time(clock())  # GitHub's whole second of the claim: before it by milliseconds
    skewed = _github_time(clock() - ready.CLOCK_SKEW_LIMIT)
    too_early = _github_time(clock() - ready.CLOCK_SKEW_LIMIT - timedelta(seconds=2))
    in_window = _github_time(clock() + timedelta(seconds=3) + readying.CLAIM_WINDOW)
    too_late = _github_time(clock() + timedelta(seconds=4) + readying.CLAIM_WINDOW)
    cases: list[tuple[object, str | None]] = [
        ("unread", live.DEFERRED),
        ({"state": "none"}, live.DEFERRED),  # built before the fact names it
        ({"state": "none", "ready": None}, live.DEFERRED),  # the timeline names no Ready, or did not read
        ({"ready": {"by": "hub", "at": in_its_second}}, None),
        ({"ready": {"by": "hub", "at": skewed}}, None),
        ({"ready": {"by": "hub", "at": in_window}}, None),
        ({"ready": {"by": "hub", "at": too_early}}, "stale"),
        ({"ready": {"by": "hub", "at": too_late}}, "stale"),  # a later write, not the readied Ready's own
        ({"ready": {"by": "person", "at": in_its_second}}, "stale"),
        ({"ready": {"by": "other", "at": in_its_second}}, "stale"),
        ({"ready": {"by": "hub", "at": "not a time"}}, "stale"),
        ({"ready": {"by": "hub", "at": "2026-12-21T10:00:00"}}, "stale"),  # no zone
        ({"ready": "hub"}, "stale"),
    ]
    with hub_pool.connection() as connection:
        assert [ready._hub_wrote(connection, row, fact, REPO) for fact, _ in cases] == [found for _, found in cases]


def _github_time(at: datetime) -> str:
    """A time as GitHub's REST timeline writes `created_at`: whole seconds, UTC, `Z`."""
    return at.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _readied_by(by: str | None, at: datetime) -> Assessment:
    """Facts of the current head without clean reviews whose kept timeline fact names who took the pull request out of
    draft last (`draft_hold.ready_hold`'s `ready`): `hub` (the coordinator role's App), `person`, or None (a fact built
    before the change, which does not name it yet)."""
    ready = None if by is None else {"by": by, "at": _github_time(at)}
    hold = {"state": "none", "holder": None, "else": "none", "ready": ready}
    return dataclasses.replace(CLEAN, review2="missing", ready_hold=hold)


@pytest.mark.parametrize("case", ["race", "ready_then_push", "lock_held"])
def test_a_claim_without_an_outcome_is_closed_and_compensated_by_the_job(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, case: str
) -> None:
    """Review of 5be361f (ADR-1298 without exceptions): a hub Ready was claimed and never got an outcome - the hub
    stopped, perhaps after the write - on a pull request no auto-merge link watches. A later pass finds the claim older
    than `readying.CLAIM_WINDOW` (`ready.STUCK`), closes it `failed` under its advisory lock and records the
    compensation of an unclear Ready, which follows the reader's rules: after a race to a newer head it is written back
    to draft in the same pass; when the Ready wrote at the readied head before a later push it is `stale`. While the
    lock is held - a process is still writing (`ready._held_write`) - nothing is closed or recorded."""
    repo = _seed(owner)
    claimed = clock()
    key = _intent(owner, repo, "ready", claimed, mode="hub")
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'claimed', %s)",
        (uuid4(), ORG, key, claimed),
    )
    if case == "ready_then_push":
        _change(owner, repo, "false", claimed + timedelta(seconds=1))  # the Ready wrote at the readied head
    _head_change(owner, repo, HEAD, NEXT, claimed + timedelta(seconds=2))
    if case == "race":
        _change(owner, repo, "false", claimed + timedelta(seconds=3))  # the race's own
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    Fixed.found = _readied_by("hub", claimed + timedelta(seconds=3))  # the timeline names the hub's own write
    later = claimed + readying.CLAIM_WINDOW + timedelta(seconds=10)
    orgs, lifecycle = writers()
    if case == "lock_held":
        owner.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (live.LOCK, key))
        try:
            assert ready.run_pass(hub_pool, later, orgs) == {"locked": 1}
        finally:
            owner.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (live.LOCK, key))
        assert _runs(owner) == {}
        assert owner.execute("SELECT count(*) FROM hub.core_pull_intent WHERE kind = 'draft_hold'").fetchone() == (0,)
        assert lifecycle.written == []
        return
    found = "done" if case == "race" else "stale"
    assert ready.run_pass(hub_pool, later, orgs) == {ready.UNSETTLED: 1, found: 1}
    expected, _ = ready.compensation(REPO, 7, HEAD, key, unclear=True)
    assert _runs(owner) == {key: "failed", expected: found}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == (
        [("draft_hold", NEXT)] if case == "race" else []
    )
    assert ready.run_pass(hub_pool, later, orgs) == {}  # closed once


def test_a_claim_at_the_end_of_the_window_is_closed_as_well(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 1 of 3879e59: the pending page claims an intent up to `store.LIVE_WINDOW` after its record, and such a
    claim is stuck only `readying.CLAIM_WINDOW` later. `ready.STUCK` reads the Readies of `store.LIVE_WINDOW` plus
    `readying.CLAIM_WINDOW`, so a claim made 59 minutes after the record and left without an outcome is closed and
    compensated (the race reached a newer head), not forgotten."""
    repo = _seed(owner)
    recorded = clock()
    key = _intent(owner, repo, "ready", recorded, mode="hub")
    claimed = recorded + timedelta(minutes=59)
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'claimed', %s)",
        (uuid4(), ORG, key, claimed),
    )
    _head_change(owner, repo, HEAD, NEXT, claimed + timedelta(seconds=1))
    _change(owner, repo, "false", claimed + timedelta(seconds=2))  # the race's own
    owner.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false WHERE repo_id = %s", (NEXT, repo))
    Fixed.found = _readied_by("hub", claimed + timedelta(seconds=2))  # the timeline names the hub's own write
    orgs, lifecycle = writers()
    later = claimed + readying.CLAIM_WINDOW + timedelta(seconds=10)
    assert later - recorded > store.LIVE_WINDOW  # the Ready's record is already outside the pending page's window
    assert ready.run_pass(hub_pool, later, orgs) == {ready.UNSETTLED: 1, "done": 1}
    assert _runs(owner)[key] == "failed"
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", NEXT)]


@pytest.mark.parametrize("case", [(50, [1, 4, 5]), (2, [1, 4])])
def test_the_stuck_claims_are_found_in_every_slice_of_the_window(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, list[int]],
) -> None:
    """The window is read in slices of `ready.SLICE` Readies, so no statement grows with the Readies of the hour
    (ADR-1191): stuck claims of every slice are found once and oldest first, also behind Readies that ended and where
    a slice ends between Readies recorded at the same time, and at most `ready.LIMIT` of them."""
    limit, found = case
    monkeypatch.setattr(ready, "SLICE", 2)
    monkeypatch.setattr(ready, "LIMIT", limit)
    repo = _seed(owner)
    claimed = clock()
    keys = []
    for n in range(6):  # 0 to 3 are recorded at the same time; 1, 4 and 5 have no outcome
        head = f"{n:x}" * 40
        keys.append(_intent(owner, repo, "ready", claimed + timedelta(seconds=max(0, n - 3)), mode="hub", head=head))
    same = owner.execute(
        "SELECT key FROM hub.core_pull_intent WHERE recorded_at = %s ORDER BY id", (claimed,)
    ).fetchall()
    order = [str(row[0]) for row in same] + keys[4:]
    for n, key in enumerate(order):
        for outcome in ("claimed",) if n in (1, 4, 5) else ("claimed", "done"):
            owner.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (uuid4(), ORG, key, outcome, claimed),
            )
    later = claimed + readying.CLAIM_WINDOW + timedelta(seconds=10)
    assert [row[5] for row in ready._stuck(hub_pool, later, readying.CLAIM_WINDOW)] == [order[n] for n in found]


def test_an_unlock_that_fails_never_loses_the_writes_result(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of 3879e59: the held connection breaks while GitHub answers, so its unlock raises. The error is logged
    and never replaces the write's result: the Ready that reached a newer head is recorded `done` and its compensation
    recorded; the lock ends with the broken backend."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    monkeypatch.setattr(ready, "_FREE", "SELECT no_such_function(%s, %s)")  # the unlock raises
    orgs, _ = writers(Lifecycle(answered=NEXT))
    assert ready.run_pass(hub_pool, clock(), orgs) == {"done": 1}
    expected, _ = ready.compensation(REPO, 7, HEAD, key)
    assert _runs(owner) == {key: "done"}
    assert owner.execute("SELECT count(*) FROM hub.core_pull_intent WHERE key = %s", (expected,)).fetchone() == (1,)


def test_the_lifecycle_writer_answers_the_head_github_marked_ready() -> None:
    """`live.GitHubWriter` asks the Ready's own answer for the head (`pullRequest.headRefOid`, no read of its own,
    E-93) and returns it; an answer without it, or out of form, is None; a `draft_hold` answers None."""
    answers: list[Any] = [
        {"data": {"markPullRequestReadyForReview": {"pullRequest": {"headRefOid": NEXT, "isDraft": False}}}},
        {"data": {"markPullRequestReadyForReview": {"pullRequest": {"headRefOid": "not-a-head"}}}},
        {"data": {}},
        {"data": {"convertPullRequestToDraft": {"clientMutationId": None}}},
    ]

    def call(method: str, path: str, body: Any) -> tuple[int, Any]:
        assert "headRefOid" in body["query"] or "convertPullRequestToDraft" in body["query"]
        return 200, answers.pop(0)

    writer = live.GitHubWriter(call, {})
    found = [
        writer.write(live.Write(REPO, 7, "feature", HEAD, kind, {"node_id": NODE}, org=ORG))
        for kind in ("ready", "ready", "ready", "draft_hold")
    ]
    assert found == [NEXT, None, None, None]


@pytest.mark.parametrize(
    ("said", "state"),
    [
        ({"isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}, "clean"),
        ({"isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "UNSTABLE"}, "unstable"),
        ({"isDraft": False, "mergeable": "UNKNOWN", "mergeStateStatus": "UNKNOWN"}, None),
        ({"isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "UNKNOWN"}, None),
        ({"isDraft": False, "mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}, None),
        ({"isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}, None),
        ({}, None),
    ],
)
def test_the_answer_of_a_ready_names_the_merge_state_github_computed(said: dict[str, Any], state: str | None) -> None:
    """ADR-3487 point 7: the Ready asks for it, and only one of a mergeable head out of draft is a state."""
    asked: list[str] = []

    def call(_method: str, _path: str, body: Any) -> tuple[int, Any]:
        asked.append(body["query"])
        return 200, {"data": {"markPullRequestReadyForReview": {"pullRequest": {"headRefOid": HEAD, **said}}}}

    found = live.GitHubWriter(call, {}).write(live.Write(REPO, 7, "feature", HEAD, "ready", {"node_id": NODE}, org=ORG))
    assert isinstance(found, live.Marked)
    assert (found, found.state) == (HEAD, state)
    assert "mergeable mergeStateStatus" in asked[0]


@pytest.mark.parametrize(("marked", "refused"), [({"pullRequest": None}, False), (None, True)])
def test_a_ready_carried_out_is_unclear_and_not_refused_when_github_cannot_answer_a_field(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, *, marked: Any, refused: bool
) -> None:
    """GitHub leaves the pull request out of an answer with a field it could not compute, although it is out of draft
    by then: the Ready is `done` without its head, which records the compensation. One it refused answers null."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    answer = {"data": {"markPullRequestReadyForReview": marked}, "errors": [{"type": "FORBIDDEN"}]}
    orgs = live.OrgWriters({ORG: live.GitHubWriter(lambda *_: (200, answer), {})})
    outcome = "refused:graphql_error" if refused else "done"
    assert ready.run_pass(hub_pool, clock(), orgs) == {outcome: 1}
    assert _runs(owner) == {key: outcome}
    kinds = owner.execute("SELECT kind FROM hub.core_pull_intent WHERE detail ->> 'unclear' = 'true'").fetchall()
    assert kinds == ([] if refused else [("draft_hold",)])


def test_the_lifecycle_writer_takes_the_readers_node_id() -> None:
    """`live.GitHubWriter` writes the hub's Ready and its compensation with the node ID the write names (the central
    reader's, E-93) and reads none of its own; a write without one is refused before any call."""
    calls: list[tuple[str, str, Any]] = []

    def call(method: str, path: str, body: Any) -> tuple[int, Any]:
        calls.append((method, path, body))
        return 200, {"data": {}}

    writer = live.GitHubWriter(call, {})
    for kind in ("ready", "draft_hold"):
        writer.write(live.Write(REPO, 7, "feature", HEAD, kind, {"node_id": NODE}, org=ORG))
    assert [(method, body["variables"]["id"]) for method, _path, body in calls] == [("POST", NODE), ("POST", NODE)]
    assert "markPullRequestReadyForReview" in calls[0][2]["query"]
    assert "convertPullRequestToDraft" in calls[1][2]["query"]
    calls.clear()
    with pytest.raises(live.WriteRefused, match="no_node_id"):
        writer.write(live.Write(REPO, 7, "feature", HEAD, "ready", {}, org=ORG))
    assert calls == []


# --- every path of the job (A38 rule 2) ---------------------------------------------------------------------------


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
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {live.DEFERRED: 1}
    assert (lifecycle.written, _runs(owner)) == ([], {})


def test_the_claim_of_an_intent_that_ran_waits_or_has_no_pull_request(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """`_claim`: one the row allows but whose facts are missing waits; one whose pull request the reader no longer
    keeps is recorded `stale`; one that already ran is left (another process had it)."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    row = _row(owner, clock)
    orgs, _ = writers()
    Fixed.found = None
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, row, clock(), orgs, []) == (live.DEFERRED, None)
    Fixed.found = dataclasses.replace(CLEAN, review1="missing")
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, row, clock(), orgs, []) == ("stale", None)
    gone = (row[0], UUID(int=1), *row[2:])
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, gone, clock(), orgs, []) == (None, None)  # its key ran: left
    assert _runs(owner) == {key: "stale"}


def test_an_intent_for_a_pull_request_of_another_organization_is_foreign(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    theirs = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    key = _intent(owner, theirs, "ready", clock(), mode="hub")  # recorded for ORG
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {live.FOREIGN: 1}
    assert (lifecycle.written, _runs(owner)) == ([], {key: live.FOREIGN})


def test_an_intent_without_its_pull_request_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    row = _row(owner, clock)
    gone = (row[0], UUID(int=1), *row[2:])
    orgs, _ = writers()
    with transaction(hub_pool) as connection:
        assert ready._claim(connection, gone, clock(), orgs, []) == ("stale", None)
    assert _runs(owner) == {key: "stale"}


def test_an_error_of_one_intent_never_stops_the_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error before the claim is counted `error`; nothing is claimed or recorded."""
    repo = _seed(owner)
    _intent(owner, repo, "ready", clock(), mode="hub")

    def broken(*_args: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(ready, "_prepared", broken)
    orgs, _ = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {"error": 1}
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
    orgs, _ = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {live.DEFERRED: 2}


def test_the_job_passes_with_the_coordinator_roles_writers(
    hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`sweep`: one pass with `live.WRITER` (the coordinator role's writers the hub's start registers); without any
    it reads nothing."""
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters()])
    assert ready.sweep(SimpleNamespace(pool=hub_pool, clock=clock)) == {}
    assert len(ready.JOBS) == 1


class _Answers:
    """A connection of the unit paths below: each statement answers the next of `rows` (`fetchone` its first row,
    `fetchall` all of them); `transaction()` is a savepoint that does nothing."""

    def __init__(self, *rows: list[Any]) -> None:
        self.rows = list(rows)
        self.executed: list[str] = []

    def execute(self, sql: str, params: Any = None) -> Any:
        self.executed.append(sql)
        found = self.rows.pop(0) if self.rows else []
        return SimpleNamespace(fetchone=lambda: found[0] if found else None, fetchall=lambda: found, rowcount=1)

    def transaction(self) -> Any:
        return contextlib.nullcontext()


def _unit_row(*, kind: str = "ready", detail: Any = None) -> tuple[Any, ...]:
    """An intent row in the form of `ready._PENDING` for the unit paths."""
    found = {} if detail is None else detail
    return (ORG, UUID(int=5), 7, HEAD, kind, "unit-key", found, datetime(2026, 1, 1, tzinfo=UTC), UUID(int=6))


def _in(connection: _Answers, monkeypatch: pytest.MonkeyPatch) -> None:
    """`ready.transaction` of `connection` (the job's own transactions, without a pool)."""
    monkeypatch.setattr(ready, "transaction", lambda _pool: contextlib.nullcontext(connection))


def test_an_unclear_compensation_whose_ready_has_no_run_row_asks_nothing() -> None:
    """`_seen`: a compensation of an unclear Ready whose run rows are gone (`RUN_TIMES` answers no claim) is no evidence
    of someone else's Ready, so the reader is not asked."""
    asked: list[Any] = []

    def seen_ready(*args: Any, **kwargs: Any) -> bool:
        asked.append(args)
        return True

    row = _unit_row(kind="draft_hold", detail={"unclear": True, "readied_key": "k"})
    assert ready._seen(_Answers([(None, None)]), row, seen_ready) is False
    assert ready._seen(_Answers([]), row, seen_ready) is False  # no row at all
    assert asked == []


def test_a_compensation_whose_assessor_fails_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_reviewed`: an assessor that raises defers the compensation (a savepoint keeps the claim's transaction)."""

    class Failing:
        def assess(self, connection: Any, pull: Any) -> Assessment | None:
            raise RuntimeError("the reader's facts do not read")

    monkeypatch.setattr(ready, "FactsAssessor", Failing)
    monkeypatch.setattr(ready, "_changed", lambda *_args: False)
    monkeypatch.setattr(ready, "_seen", lambda *_args: False)
    pull = SimpleNamespace(repo_id=UUID(int=5), view=SimpleNamespace(number=7, head_sha=NEXT))
    row = _unit_row(kind="draft_hold", detail={"readied_head": HEAD})
    assert ready._reviewed(_Answers(), pull, row) == live.DEFERRED  # type: ignore[arg-type]


def test_the_claim_of_a_compensation_the_reader_is_behind_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_claim`: under the lock, a compensation whose race the reader has not caught up with (`_behind`) waits and
    records nothing."""
    monkeypatch.setattr(store, "read_pull", lambda *_args: None)
    monkeypatch.setattr(ready, "_behind", lambda *_args: True)
    connection = _Answers([(True,)], [])
    orgs, _ = writers()
    row = _unit_row(kind="draft_hold")
    assert ready._claim(connection, row, datetime(2026, 1, 1, tzinfo=UTC), orgs, []) == (live.DEFERRED, None)
    assert len(connection.executed) == 2  # the lock and the run probe, no run row


def test_a_stuck_claim_another_process_settled_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_unsettled`: a claim that got its outcome meanwhile is left (None) and nothing is recorded."""
    connection = _Answers([(True,)], [(1,)])
    _in(connection, monkeypatch)
    assert ready._unsettled(None, _unit_row(), datetime(2026, 1, 1, tzinfo=UTC)) is None
    assert len(connection.executed) == 2


def test_a_stuck_claim_of_a_pull_request_the_reader_no_longer_keeps_is_closed_without_a_compensation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_unsettled`: without the reader's row the claim is closed `failed`, and no compensation is recorded (no pull
    request to write back)."""
    connection = _Answers([(True,)], [], [])
    _in(connection, monkeypatch)
    monkeypatch.setattr(store, "read_pull", lambda *_args: None)
    reverted: list[Any] = []
    monkeypatch.setattr(ready, "_reverted", lambda *args, **kwargs: reverted.append(args))
    assert ready._unsettled(None, _unit_row(), datetime(2026, 1, 1, tzinfo=UTC)) == ready.UNSETTLED
    assert (connection.executed[2], reverted) == (live._RUN, [])


@pytest.mark.parametrize(("settled", "counted"), [("raise", {"error": 1}), (None, {})])
def test_a_pass_counts_a_stuck_claim_that_fails_and_skips_one_settled_meanwhile(
    monkeypatch: pytest.MonkeyPatch, settled: str | None, counted: dict[str, int]
) -> None:
    """`run_pass`: closing a stuck claim that raises is counted `error` and never stops the pass; one another process
    settled meanwhile (`_unsettled` None) is not counted."""
    window = [(ORG, "unit-key", datetime(2026, 1, 1, tzinfo=UTC), UUID(int=6))]
    connection = _Answers(window, [_unit_row()], [])  # `WINDOW` and `STUCK` find one, the pending page none
    _in(connection, monkeypatch)

    def unsettled(*_args: Any) -> str | None:
        if settled == "raise":
            raise RuntimeError("broken")
        return None

    monkeypatch.setattr(ready, "_unsettled", unsettled)
    orgs, _ = writers()
    assert ready.run_pass(None, datetime(2026, 1, 1, tzinfo=UTC), orgs) == counted


def test_an_intent_whose_node_id_the_reader_has_not_read_waits(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """E-93: the node ID is the central reader's; while its row names none the intent waits, and nothing is
    written."""
    repo = _seed(owner)
    owner.execute("UPDATE hub.core_pull SET node_id = NULL WHERE repo_id = %s", (repo,))
    _intent(owner, repo, "ready", clock(), mode="hub")
    orgs, lifecycle = writers()
    assert ready.run_pass(hub_pool, clock(), orgs) == {live.DEFERRED: 1}
    assert (lifecycle.written, _runs(owner)) == ([], {})
