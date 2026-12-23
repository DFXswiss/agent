"""The synchronizer's read by event of the merge state (ADR-2032 S6, `agent_hub.ghmirror.merges`), on a real PostgreSQL,
with a client double that answers GitHub's GraphQL shape: a push queues the open pull requests of its branch, one query
reads a batch, a pair is kept once, an answer `unknown` and a failure are asked again on their delays, a hold leaves the
rows due, the pacing and the budget floor hold every query, a repository outside the scope is never read, and each kept
answer is compared once with the pull reader's answer for the same pair. No read is started by anything but a push."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from agent_doubles.github import webhooks as gh
from agent_hub.crypto.ids import uuid7
from agent_hub.features import GITHUB_MIRROR_READS, Switches
from agent_hub.ghmirror import merge_figures, merges
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer, GraphQLIssue
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghmirror.support import BASE, HEAD, NEXT_HEAD, Connection, Sent, double, stored

ORG = UUID("01a2a000-0000-7000-8000-0000000000e0")
NOW = FIXED_NOW
REPO_ID = 7
"""GitHub's ID of the double's repository (`support.double`)."""
NAME = "Invented-Org/Mirror"
TIP = "e" * 40
"""The base branch's tip GitHub names in its answers (the pull request records `BASE`)."""


def new_id(offset: int) -> UUID:
    return UUID(uuid7(int((NOW + timedelta(milliseconds=offset)).timestamp() * 1000)))


def core_repo(owner: Connection, name: str = NAME, *, unlisted: bool = False) -> UUID:
    repo = new_id(0 if not unlisted else 1)
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at) VALUES (%s, %s, %s, now(), %s)",
        (repo, ORG, name, NOW if unlisted else None),
    )
    return repo


def core_pull(
    owner: Connection,
    repo: UUID,
    number: int,
    *,
    head: str = "feature",
    base: str = "develop",
    state: str = "open",
    mergeable: str | None = None,
    mergeable_head_sha: str | None = None,
    mergeable_base_sha: str | None = None,
) -> None:
    """The pull reader's row of a pull request, with its answer of the merge state for the pair it names."""
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, mergeable,"
        " mergeable_head_sha, mergeable_base_sha, mergeable_current)"
        " VALUES (%s, %s, %s, %s, 'Invented', 'dev-one', false, '{}', %s, %s, %s, %s, %s, %s, 'waiting', true, false,"
        " false, now(), 'reconcile', %s, %s, %s, %s)",
        (
            new_id(10 + number),
            ORG,
            repo,
            number,
            state,
            base,
            head,
            HEAD,
            NOW,
            NOW,
            mergeable,
            mergeable_head_sha,
            mergeable_base_sha,
            mergeable is not None,
        ),
    )


def push(writer: Connection, ref: str, after: str = NEXT_HEAD, at: datetime = NOW) -> int:
    with writer.transaction():
        return stored(writer, Sent("push", gh.push(double(), ref, HEAD, after, 2000)), at)


def node(
    number: int, mergeable: str = "MERGEABLE", *, head: str = HEAD, tip: str | None = TIP, **change: Any
) -> dict[str, Any]:
    parents = change.pop("parents", [tip, head] if mergeable == "MERGEABLE" and tip is not None else None)
    found: dict[str, Any] = {
        "number": number,
        "state": "OPEN",
        "mergeable": mergeable,
        "headRefOid": head,
        "baseRefOid": BASE,
        "baseRef": None if tip is None else {"target": {"oid": tip}},
        "potentialMergeCommit": None if parents is None else {"parents": {"nodes": [{"oid": p} for p in parents]}},
    }
    found.update(change)
    return found


class Guard:
    def __init__(self) -> None:
        self.value = "ok"

    def state(self, now: float) -> str:
        return self.value


class Client:
    """The read client's double: each `graphql` answers the pull requests of `answers` by number (a number without an
    answer is a pull request GitHub does not have), or raises `error`; it records every query's variables."""

    def __init__(self, answers: Mapping[int, dict[str, Any]] | None = None) -> None:
        self.answers: dict[int, dict[str, Any]] = dict(answers or {})
        self.asked: list[dict[str, Any]] = []
        self.error: GitHubAppError | None = None
        self.repository: Any = REPO_ID
        self.guard = Guard()

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        assert "rateLimit" in query
        asked = dict(variables or {})
        self.asked.append(asked)
        if self.error is not None:
            raise self.error
        if self.repository is None:
            return GraphQLAnswer({"repository": None}, (GraphQLIssue("NOT_FOUND", ("repository",)),))
        numbers = [asked[f"n{index}"] for index in range(len(asked) - 2)]
        part = {f"p{index}": self.answers.get(number) for index, number in enumerate(numbers)}
        return GraphQLAnswer({"rateLimit": {"remaining": 4000}, "repository": {"databaseId": self.repository, **part}})


class Ticks:
    """The monotonic clock of the pacing: 100 seconds per call unless held."""

    def __init__(self) -> None:
        self.now = 0.0
        self.step = 100.0

    def __call__(self) -> float:
        self.now += self.step
        return self.now


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Client:
    found = Client()
    monkeypatch.setattr(merges, "STATE", merges._State(app=found, made=True, pacing=merges.Pacing(clock=Ticks())))
    return found


def context(pool: ConnectionPool[Any], clock: FixedClock, *, on: bool = True) -> SimpleNamespace:
    features = Switches("local", frozenset({GITHUB_MIRROR_READS}) if on else frozenset())
    return SimpleNamespace(pool=pool, clock=clock, config=SimpleNamespace(features=features, dfx_app=None))


def started(pool: ConnectionPool[Any], clock: FixedClock) -> None:
    """The first pass: the walk starts at the newest stored delivery."""
    merges.run(context(pool, clock))


def queue(writer: Connection) -> dict[int, tuple[Any, ...]]:
    rows = writer.execute(
        "SELECT number, cause, outcome, unknown, failures, due_at, error FROM hub.gh_merge_read ORDER BY number"
    ).fetchall()
    return {int(row[0]): tuple(row[1:]) for row in rows}


def kept(writer: Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in writer.execute(
            "SELECT number, head_sha, base_sha, recorded_base_sha, mergeable, compare_cause FROM hub.gh_pull_merge"
            " ORDER BY number, head_sha, base_sha"
        ).fetchall()
    ]


def totals(writer: Connection) -> dict[tuple[str, str], int]:
    return {(str(k), str(n)): int(c) for k, n, c in writer.execute("SELECT kind, name, count FROM hub.gh_sync_total")}


def days(writer: Connection) -> dict[tuple[str, str], int]:
    rows = writer.execute("SELECT kind, name, sum(count) FROM hub.gh_sync_count GROUP BY kind, name").fetchall()
    return {(str(k), str(n)): int(c) for k, n, c in rows}


def test_the_first_pass_starts_at_the_newest_delivery_and_reads_no_older_push(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    push(writer, "refs/heads/feature")
    started(hub_pool, FixedClock(NOW))
    assert queue(writer) == {}
    assert client.asked == []
    newest = writer.execute("SELECT max(seq) FROM hub.github_delivery_raw").fetchone()[0]
    assert writer.execute("SELECT seq FROM hub.gh_sync_position").fetchone()[0] == newest


def test_a_push_queues_each_open_pull_request_of_its_head_or_base_once(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)  # head feature, base develop
    core_pull(owner, repo, 13, head="other")  # base develop
    core_pull(owner, repo, 14, head="feature", state="closed")
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.answers = {12: node(12), 13: node(13)}
    push(writer, "refs/heads/feature")
    push(writer, "refs/heads/feature", after="f" * 40)  # a second push before the read: still one read
    push(writer, "refs/heads/develop")
    with writer.transaction():
        assert merges.walk(writer, NOW) == 4  # 12 twice by its head, then 12 and 13 by their base
    assert {number: row[0] for number, row in queue(writer).items()} == {12: "base", 13: "base"}
    merges.run(context(hub_pool, clock))
    assert len(client.asked) == 1  # both of one repository in one query
    assert client.asked[0]["owner"] == "Invented-Org" and client.asked[0]["name"] == "Mirror"
    assert days(writer)[("push", "queued")] == 4
    assert days(writer)[("read", "query")] == 1


def test_a_tag_a_deletion_and_an_unlisted_repository_queue_nothing(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner, unlisted=True)
    core_pull(owner, repo, 12)
    started(hub_pool, FixedClock(NOW))
    push(writer, "refs/tags/v1")
    push(writer, "refs/heads/feature", after="0" * 40)
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, FixedClock(NOW)))
    assert queue(writer) == {}
    assert client.asked == []
    assert days(writer)[("push", "ignored")] == 3


def test_an_answer_is_kept_once_per_pair_of_head_and_base_tip(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.answers = {12: node(12, "CONFLICTING", tip=TIP)}
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    assert kept(writer) == [(12, HEAD, TIP, BASE, "conflicting", None)]
    assert queue(writer)[12][1:3] == ("answered", 0)
    push(writer, "refs/heads/develop")  # the same pair read again: no second row, counted kept
    merges.run(context(hub_pool, clock))
    client.answers = {12: node(12, "MERGEABLE")}
    push(writer, "refs/heads/develop")  # the same pair answered otherwise: the first answer stays, counted changed
    merges.run(context(hub_pool, clock))
    assert kept(writer) == [(12, HEAD, TIP, BASE, "conflicting", None)]
    assert (days(writer)[("read", "answered")], days(writer)[("read", "kept")]) == (1, 1)
    assert days(writer)[("read", "changed")] == 1


def test_a_mergeable_answer_of_another_pair_is_no_answer_and_unknown_is_asked_on_its_delays(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    # GitHub still names the test merge of the old base: not computed for this tip yet
    client.answers = {12: node(12, "MERGEABLE", parents=[BASE, HEAD])}
    push(writer, "refs/heads/develop")
    merges.run(context(hub_pool, clock))
    asks = [len(client.asked)]
    for delay in merges.UNKNOWN_DELAYS:
        clock.advance(delay - 1)
        merges.run(context(hub_pool, clock))  # not due yet: nothing is asked
        assert len(client.asked) == asks[-1]
        clock.advance(1)
        merges.run(context(hub_pool, clock))
        asks.append(len(client.asked))
    assert asks == [1, 2, 3, 4, 5, 6]
    assert queue(writer)[12][1:4] == ("unknown", 5, 0)
    assert queue(writer)[12][4] is None  # closed: nothing due
    assert kept(writer) == []
    assert (days(writer)[("read", "unknown_again")], days(writer)[("read", "unknown")]) == (5, 1)
    clock.advance(600)
    merges.run(context(hub_pool, clock))
    assert len(client.asked) == 6  # no timer reads it again; only a push does


def test_a_failed_read_is_asked_again_and_then_closed_with_its_code(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.error = GitHubAppError("unavailable", 502)
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    for delay in merges.FAILURE_DELAYS:
        clock.advance(delay)
        merges.run(context(hub_pool, clock))
    assert len(client.asked) == 4
    assert queue(writer)[12][1:] == ("failed", 0, 3, None, "unavailable")
    assert (days(writer)[("read", "failed_again")], days(writer)[("read", "failed")]) == (3, 1)


def test_a_repository_github_does_not_answer_fails_with_its_code(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.repository = None
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    assert queue(writer)[12][1] == "failed" and queue(writer)[12][5] == "not_found"


def test_a_hold_ends_the_pass_and_leaves_the_rows_due(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.error = GitHubAppError("rate_limited", 403, reset_at=0.0)
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    assert queue(writer)[12][1] is None and queue(writer)[12][4] is not None  # still due, no outcome
    client.error = None
    client.answers = {12: node(12)}
    merges.run(context(hub_pool, clock))
    assert queue(writer)[12][1] == "answered"


def test_no_query_below_the_budget_floor_or_beyond_the_pacing(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    for number in range(1, 701):  # seven queries' worth of one branch
        core_pull(owner, repo, number, head=f"h{number}")
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.answers = {number: node(number) for number in range(1, 701)}
    client.guard.value = "slow"
    push(writer, "refs/heads/develop")
    merges.run(context(hub_pool, clock))
    assert client.asked == []  # below 1 000 remaining points this background read yields
    client.guard.value = "ok"
    ticks = merges.STATE.pacing.clock
    assert isinstance(ticks, Ticks)
    ticks.step = 0.0  # every query of this pass at the same instant
    merges.run(context(hub_pool, clock))
    assert len(client.asked) == merges.QUERIES_MAX  # DUE_MAX rows in five queries of at most PULLS_MAX
    assert all(len(asked) - 2 <= merges.PULLS_MAX for asked in client.asked)
    merges.run(context(hub_pool, clock))  # 200 rows still due, in the same ten seconds: no sixth query
    assert len(client.asked) == merges.QUERIES_MAX
    ticks.now += merges.WINDOW_SECONDS
    merges.run(context(hub_pool, clock))
    assert len(client.asked) == merges.QUERIES_MAX + 2  # the window passed: the last 200 rows in two queries
    assert sum(1 for row in queue(writer).values() if row[1] == "answered") == 700


def test_the_pacing_admits_five_queries_in_ten_seconds() -> None:
    now = [0.0]
    pacing = merges.Pacing(clock=lambda: now[0])
    for _ in range(merges.QUERIES_MAX):
        assert pacing.admits()
        pacing.took()
    assert not pacing.admits()
    now[0] = merges.WINDOW_SECONDS - 0.001
    assert not pacing.admits()
    now[0] = merges.WINDOW_SECONDS
    assert pacing.admits()


class Scope:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed

    def refresh_installed(self) -> frozenset[str]:
        return frozenset()

    def refresh(self, connection: Any) -> frozenset[str]:
        return frozenset()

    def permits(self, org_id: Any, repo: str | None) -> bool:
        return self.allowed


def test_a_repository_outside_the_scope_is_never_read(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    merges.STATE.scope = Scope(False)  # type: ignore[assignment]
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    assert client.asked == []
    assert queue(writer)[12][1] == "out_of_scope"


def test_a_newer_push_keeps_its_round_due(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.answers = {12: node(12)}
    push(writer, "refs/heads/feature")
    with writer.transaction():
        merges.walk(writer, NOW)
    with writer.transaction():
        due = merges.due_rows(writer, NOW)
    push(writer, "refs/heads/develop")  # a newer round opens while the read of the older one is out
    with writer.transaction():
        merges.walk(writer, NOW)
    result = merges.result_of(due[0], merges.parse_answer(node(12)), REPO_ID)
    with writer.transaction():
        merges.settle(writer, [result], NOW, merges.Counts())
    row = queue(writer)[12]
    assert row[0] == "base" and row[1] is None and row[4] is not None  # the newer round stays due


@pytest.mark.parametrize(
    ("reader", "cause"),
    [
        ({"mergeable": "conflict", "mergeable_head_sha": HEAD, "mergeable_base_sha": BASE}, "equal"),
        ({"mergeable": "clean", "mergeable_head_sha": HEAD, "mergeable_base_sha": BASE}, "differs"),
        ({"mergeable": "clean", "mergeable_head_sha": NEXT_HEAD, "mergeable_base_sha": BASE}, "other_pair"),
        ({}, "core_unanswered"),
    ],
)
def test_each_kept_answer_is_compared_once_after_its_settling_time(
    hub_pool: ConnectionPool[Any],
    writer: Connection,
    owner: Connection,
    client: Client,
    reader: dict[str, Any],
    cause: str,
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12, **reader)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.answers = {12: node(12, "CONFLICTING")}
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    clock.advance(merges.SETTLE_SECONDS - 1)
    merges.run(context(hub_pool, clock))
    assert kept(writer)[0][5] is None  # a difference of seconds is not compared yet
    clock.advance(1)
    merges.run(context(hub_pool, clock))
    clock.advance(merges.SETTLE_SECONDS)
    merges.run(context(hub_pool, clock))
    assert kept(writer)[0][5] == cause
    assert days(writer)[("compare", cause)] == 1


def test_an_answer_of_a_pull_request_the_reader_does_not_hold_is_core_missing() -> None:
    assert merges.compare_cause("mergeable", HEAD, BASE, False, None, None, None) == "core_missing"


def test_every_count_moves_its_day_and_its_total_alike(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    core_pull(owner, repo, 13, head="gone-one")
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.answers = {12: node(12)}  # 13: GitHub has no such pull request
    push(writer, "refs/heads/develop")
    merges.run(context(hub_pool, clock))
    clock.advance(merges.SETTLE_SECONDS + 86_400)  # the comparison counts on the next day
    merges.run(context(hub_pool, clock))
    assert days(writer) == totals(writer)
    assert days(writer)[("read", "gone")] == 1
    assert writer.execute("SELECT count(DISTINCT day) FROM hub.gh_sync_count").fetchone()[0] == 2
    names = {(kind, name) for kind, names in merges.NAMES.items() for name in names}
    assert set(totals(writer)) <= names


def test_the_job_reads_and_writes_nothing_while_switched_off(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    push(writer, "refs/heads/feature")
    merges.run_job(context(hub_pool, FixedClock(NOW), on=False))
    assert writer.execute("SELECT moved_at FROM hub.gh_sync_position").fetchone()[0] is None
    assert queue(writer) == {} and client.asked == [] and totals(writer) == {}


def test_a_second_hub_process_takes_no_pass_while_one_holds_the_lock(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    with hub_pool.connection() as other:
        assert other.execute(merges.LOCK).fetchone()[0]
        try:
            assert merges.run(context(hub_pool, FixedClock(NOW))) == 0
            assert writer.execute("SELECT moved_at FROM hub.gh_sync_position").fetchone()[0] is None
        finally:
            other.execute(merges.UNLOCK)


def test_no_row_holds_a_text_a_patch_or_a_file(owner: Connection) -> None:
    """Commit IDs, numbers, states and codes only (E-67): every text column of the five tables is bounded by a CHECK of
    a closed list, a commit ID, a code or the repository's name."""
    rows = owner.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'hub'"
        " AND table_name IN ('gh_merge_read', 'gh_pull_merge', 'gh_sync_position', 'gh_sync_count', 'gh_sync_total')"
        " AND data_type IN ('text', 'bytea', 'jsonb', 'json')"
    ).fetchall()
    texts = {(str(t), str(c)) for t, c in rows}
    assert texts == {
        ("gh_merge_read", "full_name"),
        ("gh_merge_read", "cause"),
        ("gh_merge_read", "outcome"),
        ("gh_merge_read", "error"),
        ("gh_merge_read", "head_sha"),
        ("gh_merge_read", "base_sha"),
        ("gh_pull_merge", "head_sha"),
        ("gh_pull_merge", "base_sha"),
        ("gh_pull_merge", "recorded_base_sha"),
        ("gh_pull_merge", "mergeable"),
        ("gh_pull_merge", "source"),
        ("gh_pull_merge", "compare_cause"),
        ("gh_sync_position", "name"),
        ("gh_sync_count", "kind"),
        ("gh_sync_count", "name"),
        ("gh_sync_total", "kind"),
        ("gh_sync_total", "name"),
    }
    checked = owner.execute(
        "SELECT count(*) FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid WHERE c.contype = 'c'"
        " AND t.relname IN ('gh_merge_read', 'gh_pull_merge') AND pg_get_constraintdef(c.oid) LIKE '%%sha%%'"
    ).fetchone()[0]
    assert checked >= 5


def test_the_figures_read_the_totals_the_position_and_the_oldest_due_read(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, client: Client
) -> None:
    repo = core_repo(owner)
    core_pull(owner, repo, 12)
    clock = FixedClock(NOW)
    started(hub_pool, clock)
    client.guard.value = "slow"  # the read waits: one due row
    push(writer, "refs/heads/feature")
    merges.run(context(hub_pool, clock))
    push(writer, "refs/heads/feature")  # stored, not walked yet
    found = merge_figures.measure(writer, NOW + timedelta(seconds=30))
    assert (found.behind, found.due_seconds) == (1, 30.0)
    assert ("push", "queued", 1) in found.events
    lines = merge_figures.lines(found)
    assert 'agent_hub_github_mirror_merge_events_total{kind="push",name="queued"} 1' in lines
    assert "agent_hub_github_mirror_merge_due_seconds 30.0" in lines
    assert merge_figures.lines(None) == []


def test_the_query_asks_rate_limit_and_at_most_a_hundred_pull_requests() -> None:
    query = merges.merge_query(3)
    assert "rateLimit { remaining resetAt }" in query
    assert "$n2: Int!" in query and "p2: pullRequest(number: $n2)" in query and "$n3" not in query
    assert "markPullRequestReadyForReview".casefold() not in query.casefold()
    for wrong in (0, merges.PULLS_MAX + 1):
        with pytest.raises(ValueError):
            merges.merge_query(wrong)


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (None, "gone"),
        (node(1, state="MERGED"), "closed"),
        (node(1, "CONFLICTING", tip=None), "unknown"),
        (node(1, "CONFLICTING"), "conflicting"),
        (node(1, "MERGEABLE"), "mergeable"),
        (node(1, "MERGEABLE", parents=[HEAD, TIP][::-1]), "mergeable"),
        (node(1, "MERGEABLE", parents=[BASE, HEAD]), "unknown"),
        (node(1, "MERGEABLE", parents=[TIP, HEAD, BASE]), "unknown"),
        (node(1, "MERGEABLE", parents=None), "unknown"),
        (node(1, "UNKNOWN"), "unknown"),
    ],
)
def test_the_decision_of_an_answer(answer: dict[str, Any] | None, outcome: str) -> None:
    assert merges.decide(merges.parse_answer(answer)) == outcome


@pytest.mark.parametrize(
    "broken",
    [{"number": "1"}, {"headRefOid": "nope"}, {"baseRef": {"target": None}}, {"potentialMergeCommit": {"parents": 3}}],
)
def test_an_answer_out_of_form_is_refused(broken: dict[str, Any]) -> None:
    with pytest.raises(merges.AnswerInvalid):
        merges.parse_answer({**node(1), **broken})


@pytest.mark.parametrize(
    ("body", "branch"),
    [
        (b'{"ref": "refs/heads/develop", "after": "' + b"a" * 40 + b'"}', "develop"),
        (b'{"ref": "refs/heads/release/1.2", "after": "' + b"a" * 40 + b'"}', "release/1.2"),
        (b'{"ref": "refs/tags/v1", "after": "' + b"a" * 40 + b'"}', None),
        (b'{"ref": "refs/heads/x", "deleted": true, "after": "' + b"0" * 40 + b'"}', None),
        (b'{"ref": "refs/heads/"}', None),
        (b"[1]", None),
        (b"no json", None),
    ],
)
def test_the_branch_of_a_push(body: bytes, branch: str | None) -> None:
    assert merges.push_of(body) == branch
